"""The one transaction rule of the reference SQLite log and profile store."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager


@contextmanager
def transaction(db: sqlite3.Connection, begin: str = "BEGIN"):
    """Run one kinmem write atomically in any accepted connection mode.

    Inside a transaction the caller holds, the write is a savepoint. It is released on success
    and rolled back on any error. The caller's transaction stays open either way and commits or
    rolls back the write with its own. Otherwise the write is a transaction of its own (`begin`).
    On any error, including a failed COMMIT such as ``database is locked``, it is rolled back.
    The connection then holds no transaction, and the next write starts and commits its own.
    """
    # Explicit statements, because `with connection` neither begins with isolation_level=None
    # nor commits with autocommit=True.
    if db.in_transaction:
        db.execute("SAVEPOINT kinmem")
        try:
            yield
            db.execute("RELEASE kinmem")
        except BaseException:
            if db.in_transaction:   # unless SQLite has already rolled back the caller's transaction
                db.execute("ROLLBACK TO kinmem")
                db.execute("RELEASE kinmem")
            raise
        return
    db.execute(begin)
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:   # a failed COMMIT leaves the transaction open
            db.execute("ROLLBACK")
        raise
