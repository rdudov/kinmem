"""Profiles for tests live in an in-memory reference store."""

import sqlite3

from kinmem import SQLiteProfileStore


def profile_store(profile=None, *, user="u", assistant="demo", db=None):
    """A store on `db` (a new in-memory database by default), holding `profile` for `user`."""
    store = SQLiteProfileStore(db or sqlite3.connect(":memory:"), assistant)
    if profile is not None:
        store.create_profile(user, profile)
    return store
