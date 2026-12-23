"""Reference ProfileStore on the standard library's sqlite3.

Keep profiles in the database that holds the conversation log and the batch queue, and
pass the log's connection here. `publish` then writes the profile in the transaction that
acknowledges the batch, so a profile change and its acknowledgment commit or roll back
together.

Requires SQLite 3.26.0 or later (``MIN_SQLITE_VERSION``), the oldest version the test
suite runs against. The statements use no newer SQL features and no JSON functions.

Schema (created if missing):

    kinmem_profiles(assistant_id, user_id, version, profile)        one row per user
    kinmem_archive_topics(assistant_id, user_id, topic_id, topic)   topics moved out of the profile
    kinmem_compacted_events(id, assistant_id, user_id, entry)       originals replaced by compaction

All JSON is stored as UTF-8 text. A profile starts at a random 62-bit version and each write
adds 1, so a profile deleted and created again does not reuse the version a running handle
still holds (the chance of a repeat is about one in 2**62).
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager

from .contracts import ProfileConflict

MIN_SQLITE_VERSION = (3, 26, 0)

SCHEMA = """
CREATE TABLE IF NOT EXISTS kinmem_profiles(
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    profile TEXT NOT NULL,
    PRIMARY KEY (assistant_id, user_id)
);
CREATE TABLE IF NOT EXISTS kinmem_archive_topics(
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    PRIMARY KEY (assistant_id, user_id, topic_id)
);
CREATE TABLE IF NOT EXISTS kinmem_compacted_events(
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    entry TEXT NOT NULL
);
"""


def _dump(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class SQLiteProfileStore:
    """Profiles of one assistant in a host-owned sqlite3 connection.

    A write joins the transaction already open on the connection and commits on its own
    without one. Connections with ``autocommit=False`` (Python 3.12+) are refused.
    """

    def __init__(self, connection: sqlite3.Connection, assistant_id: str) -> None:
        if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
            raise RuntimeError(f"SQLite {'.'.join(map(str, MIN_SQLITE_VERSION))} or later is required, "
                               f"found {sqlite3.sqlite_version}")
        if getattr(connection, "autocommit", None) is False:
            # Compaction writes outside any host transaction and would stay uncommitted.
            raise ValueError("Use the default transaction control or autocommit=True")
        self.db = connection
        self.assistant_id = str(assistant_id)
        with self._write():
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    self.db.execute(statement)

    @contextmanager
    def _write(self):
        # A savepoint nests inside an open transaction and is a transaction of its own otherwise.
        self.db.execute("SAVEPOINT kinmem_write")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK TO kinmem_write")
            self.db.execute("RELEASE kinmem_write")
            raise
        self.db.execute("RELEASE kinmem_write")

    def create_profile(self, user_id: str, profile: dict) -> None:
        """Store `profile` as the user's first profile. An existing profile is never replaced (sqlite3.IntegrityError).

        Only stores the JSON: it calls no model and reads no history. For a user who already
        has a conversation, `kinmem.ProfileBootstrap` builds the first profile from the whole
        log (and calls this); see its docstring for the number of model calls and the time.
        """
        with self._write():
            self.db.execute("INSERT INTO kinmem_profiles(assistant_id, user_id, version, profile) VALUES (?,?,?,?)",
                            (self.assistant_id, str(user_id), secrets.randbits(62), _dump(profile)))

    def load_profile(self, user_id: str):
        row = self.db.execute("SELECT profile, version FROM kinmem_profiles WHERE assistant_id=? AND user_id=?",
                              (self.assistant_id, str(user_id))).fetchone()
        return None if row is None else (json.loads(row[0]), row[1])

    def save_profile(self, user_id, profile, version, *, topics=None, compacted=None) -> None:
        key = (self.assistant_id, str(user_id))
        with self._write():
            changed = self.db.execute(
                "UPDATE kinmem_profiles SET profile=?, version=version+1 "
                "WHERE assistant_id=? AND user_id=? AND version=?", (_dump(profile), *key, version))
            if changed.rowcount != 1:
                raise ProfileConflict
            for topic_id, topic in (topics or {}).items():
                added = self.db.execute(
                    "INSERT OR IGNORE INTO kinmem_archive_topics(assistant_id, user_id, topic_id, topic) "
                    "VALUES (?,?,?,?)", (*key, topic_id, _dump(topic)))
                if added.rowcount != 1 and self.load_topics(user_id, [topic_id])[topic_id] != topic:
                    raise ValueError("archive ID collision")
            self.db.executemany(
                "INSERT INTO kinmem_compacted_events(assistant_id, user_id, entry) VALUES (?,?,?)",
                [(*key, _dump(entry)) for entry in compacted or ()])

    def load_topics(self, user_id, topic_ids):
        topics = {}
        for topic_id in dict.fromkeys(topic_ids):
            row = self.db.execute(
                "SELECT topic FROM kinmem_archive_topics WHERE assistant_id=? AND user_id=? AND topic_id=?",
                (self.assistant_id, str(user_id), topic_id)).fetchone()
            if row is not None:
                topics[topic_id] = json.loads(row[0])
        return topics
