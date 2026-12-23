"""docs/schema/sqlite.sql: runs on a host chat table and matches the reference stores' tables."""

import sqlite3
from pathlib import Path

from kinmem import SQLiteConversationLog, SQLiteProfileStore

TEMPLATE = Path(__file__).resolve().parents[1] / "docs" / "schema" / "sqlite.sql"


def columns(db, table):
    return [(name, kind, notnull, default, pk) for _, name, kind, notnull, default, pk
            in db.execute(f"PRAGMA table_info({table})")]


def migrated():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, assistant_id TEXT NOT NULL, user_id TEXT NOT NULL, "
               "timestamp TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL)")
    db.execute("INSERT INTO messages(assistant_id, user_id, timestamp, role, content) "
               "VALUES ('bot', 'u1', '2026-04-01', 'user', 'hello')")
    db.executescript(TEMPLATE.read_text(encoding="utf-8"))
    return db


def test_template_adds_the_message_columns_of_the_reference_log():
    db = migrated()
    reference = sqlite3.connect(":memory:")
    SQLiteConversationLog(reference, "bot")
    assert columns(db, "messages") == columns(reference, "kinmem_messages")
    assert db.execute("SELECT memory_context_only, reply_to, aggregate_id, keywords FROM messages").fetchall() \
        == [(0, None, None, "")]


def test_template_tables_are_the_reference_tables():
    db = migrated()
    reference = sqlite3.connect(":memory:")
    SQLiteConversationLog(reference, "bot")
    SQLiteProfileStore(reference, "bot")
    for table in ("kinmem_summaries", "kinmem_batches", "kinmem_profiles", "kinmem_archive_topics",
                  "kinmem_compacted_events"):
        assert columns(db, table) == columns(reference, table), table


def test_profile_store_opens_on_the_migrated_database():
    db = migrated()
    store = SQLiteProfileStore(db, "bot")
    profile = {"core_ids": [], "records": [], "tracks": []}
    store.create_profile("u1", profile)
    loaded, version = store.load_profile("u1")
    assert loaded == profile and isinstance(version, int)


def indexes(db, table):
    return sorted(tuple(column for _, _, column in db.execute(f"PRAGMA index_info({name})"))
                  for _, name, *_ in db.execute(f"PRAGMA index_list({table})") if not name.startswith("sqlite_"))


def test_template_indexes_the_messages_as_the_reference_log_does():
    reference = sqlite3.connect(":memory:")
    SQLiteConversationLog(reference, "bot")
    assert indexes(migrated(), "messages") == indexes(reference, "kinmem_messages")
