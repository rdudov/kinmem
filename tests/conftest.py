"""Profiles and logs for tests live in in-memory reference stores."""

import sqlite3

from kinmem import SQLiteConversationLog, SQLiteProfileStore


def profile_store(profile=None, *, user="u", assistant="demo", db=None):
    """A store on `db` (a new in-memory database by default), holding `profile` for `user`."""
    store = SQLiteProfileStore(db or sqlite3.connect(":memory:"), assistant)
    if profile is not None:
        store.create_profile(user, profile)
    return store


class ChatLog(SQLiteConversationLog):
    """The reference log with its profiles on the same connection, as examples/sqlite_chat.py opens them."""

    def __init__(self, database=":memory:", assistant="demo"):
        super().__init__(sqlite3.connect(database), assistant)
        self.profiles = SQLiteProfileStore(self.db, assistant)

    def rows(self, sql, *args):
        return self._rows(sql, *args)


def chat_log(database=":memory:", assistant="demo"):
    return ChatLog(database, assistant)
