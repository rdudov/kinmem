"""The reference log's writes are atomic in every connection mode it accepts; its lookups read bounded ranges."""

import sqlite3
import sys

import pytest

from kinmem import SQLiteConversationLog, SQLiteProfileStore

MODES = {"default": {}, "isolation_level_none": {"isolation_level": None}}
if sys.version_info >= (3, 12):
    MODES["autocommit_true"] = {"autocommit": True}
modes = pytest.mark.parametrize("mode", MODES.values(), ids=MODES.keys())


def summarize(log, n):
    log.append("u", "user", f"Note {n}")
    return log.save_l1_batch("u", f"Summary {n}", log.get_messages_without_aggregate("u"), None, False,
                             update_memory=True, previous_originals=[])


def counts(db):
    return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("kinmem_messages", "kinmem_summaries", "kinmem_batches", "kinmem_profiles")}


@modes
def test_ordinary_batches_follow_one_another_and_survive_reopening(tmp_path, mode):
    path = tmp_path / "chat.db"
    db = sqlite3.connect(path, **mode)
    log, store = SQLiteConversationLog(db, "demo"), SQLiteProfileStore(db, "demo")
    store.create_profile("u", {"records": []})
    for n in range(2):
        summarize(log, n)
        batch, rows = log.next_query_memory_batch("u")
        _, version = store.load_profile("u")
        assert log.finish_query_memory_batch("u", batch, rows,
                                             lambda: store.save_profile("u", {"records": [], "step": n}, version))
        assert not db.in_transaction
    db.close()   # no commit here: what is not committed by kinmem is lost

    reopened = sqlite3.connect(path)
    assert counts(reopened) == {"kinmem_messages": 2, "kinmem_summaries": 2, "kinmem_batches": 0, "kinmem_profiles": 1}
    assert SQLiteProfileStore(reopened, "demo").load_profile("u")[0]["step"] == 1
    assert reopened.execute("SELECT COUNT(*) FROM kinmem_messages WHERE aggregate_id IS NULL").fetchone() == (0,)


@modes
def test_a_stale_batch_rolls_back_whole(tmp_path, mode):
    path = tmp_path / "chat.db"
    db = sqlite3.connect(path, **mode)
    log = SQLiteConversationLog(db, "demo")
    SQLiteProfileStore(db, "demo")
    first = log.append("u", "user", "One source")
    row, = log.get_messages_without_aggregate("u")
    with pytest.raises(RuntimeError, match="stale"):
        log.save_l1_batch("u", "Summary", [row, {**row, "id": 999}], None, False, update_memory=True,
                          previous_originals=[])
    assert not db.in_transaction
    db.close()

    reopened = sqlite3.connect(path)
    assert counts(reopened) == {"kinmem_messages": 1, "kinmem_summaries": 0, "kinmem_batches": 0, "kinmem_profiles": 0}
    assert reopened.execute("SELECT aggregate_id FROM kinmem_messages WHERE id=?", (first["id"],)).fetchone() == (None,)


@modes
def test_a_failed_publish_keeps_the_batch_and_the_old_profile(tmp_path, mode):
    path = tmp_path / "chat.db"
    db = sqlite3.connect(path, **mode)
    log, store = SQLiteConversationLog(db, "demo"), SQLiteProfileStore(db, "demo")
    store.create_profile("u", {"records": [], "step": "old"})
    summarize(log, 0)
    batch, rows = log.next_query_memory_batch("u")
    _, version = store.load_profile("u")

    def publish():
        store.save_profile("u", {"records": [], "step": "new"}, version)
        raise OSError("disk full")

    with pytest.raises(OSError):
        log.finish_query_memory_batch("u", batch, rows, publish)
    assert not db.in_transaction
    db.close()

    reopened = sqlite3.connect(path)
    assert counts(reopened)["kinmem_batches"] == 1
    assert SQLiteProfileStore(reopened, "demo").load_profile("u")[0]["step"] == "old"


@modes
def test_a_write_inside_the_callers_transaction_commits_and_rolls_back_with_it(mode):
    db = sqlite3.connect(":memory:", **mode)
    log = SQLiteConversationLog(db, "demo")
    db.execute("BEGIN")
    log.append("u", "user", "Kept only if the caller commits")
    assert db.in_transaction
    db.execute("ROLLBACK")
    assert counts_of(db) == 0
    db.execute("BEGIN")
    log.append("u", "user", "Committed by the caller")
    db.execute("COMMIT")
    assert counts_of(db) == 1


def counts_of(db):
    return db.execute("SELECT COUNT(*) FROM kinmem_messages").fetchone()[0]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="autocommit attribute is Python 3.12+")
def test_a_connection_that_always_holds_a_transaction_is_refused():
    with pytest.raises(ValueError):
        SQLiteConversationLog(sqlite3.connect(":memory:", autocommit=False), "demo")


# -- a failed COMMIT -----------------------------------------------------------------------------
# A second connection holding a read transaction makes the writer's COMMIT fail with
# `database is locked` (rollback journal, zero busy timeout). Each write path must leave the
# connection outside a transaction with nothing of the failed write kept, and the next ordinary
# write must commit and survive reopening.

def _ready(tmp_path, mode):
    path = tmp_path / "chat.db"
    db = sqlite3.connect(path, timeout=0, **mode)
    log, store = SQLiteConversationLog(db, "demo"), SQLiteProfileStore(db, "demo")
    store.create_profile("u", {"records": [], "step": "old"})
    summarize(log, 0)
    return path, db, log, store


def _finish(log, store):
    batch, rows = log.next_query_memory_batch("u")
    _, version = store.load_profile("u")
    log.finish_query_memory_batch("u", batch, rows,
                                  lambda: store.save_profile("u", {"records": [], "step": "new"}, version))


def _summarize_note(log, store):
    row, = log.get_messages_without_aggregate("u")
    return log.save_l1_batch("u", "Summary 1", [row], None, False, update_memory=True, previous_originals=[])


# Each write, with what must be committed before the reader takes its lock and the statements
# the write must reach before its own COMMIT fails.
WRITES = {
    "append": (None, lambda log, store: log.append("u", "user", "Write whose commit fails"),
               ["INSERT INTO kinmem_messages"]),
    "save_l1_batch": (lambda log, store: log.append("u", "user", "Note 1"), _summarize_note,
                      ["INSERT INTO kinmem_summaries", "UPDATE kinmem_messages", "INSERT INTO kinmem_batches"]),
    "save_message_keywords": (None, lambda log, store: log.save_message_keywords("u", 1, "failed keywords"),
                              ["UPDATE kinmem_messages"]),
    "defer_query_memory_batch": (None, lambda log, store: log.defer_query_memory_batch(
        "u", log.next_query_memory_batch("u")[0]["token"]), ["UPDATE kinmem_batches"]),
    "finish_query_memory_batch": (None, _finish, ["UPDATE kinmem_profiles", "DELETE FROM kinmem_batches"]),
    "save_profile": (None, lambda log, store: store.save_profile("u", {"records": [], "step": "new"},
                                                                 store.load_profile("u")[1]),
                     ["UPDATE kinmem_profiles"]),
    "create_profile": (None, lambda log, store: store.create_profile("v", {"records": []}),
                       ["INSERT INTO kinmem_profiles"]),
}


def dump(db):
    return {table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("kinmem_messages", "kinmem_summaries", "kinmem_batches", "kinmem_profiles")}


@modes
@pytest.mark.parametrize("setup, write, reaches", WRITES.values(), ids=WRITES.keys())
def test_a_failed_commit_rolls_back_and_the_next_write_survives_reopening(tmp_path, mode, setup, write, reaches):
    path, db, log, store = _ready(tmp_path, mode)
    if setup:
        setup(log, store)
    before = dump(db)
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM kinmem_messages").fetchone()   # holds a shared lock
    statements = []
    db.set_trace_callback(statements.append)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        write(log, store)
    db.set_trace_callback(None)
    # The lock failed this write's own COMMIT, after its writes, and the helper rolled it back.
    assert statements[-2:] == ["COMMIT", "ROLLBACK"]
    begin = max(i for i, sql in enumerate(statements) if sql.startswith("BEGIN"))
    body = [" ".join(sql.split()) for sql in statements[begin + 1:-2]]
    assert all(any(sql.startswith(prefix) for sql in body) for prefix in reaches), body
    assert not db.in_transaction
    reader.execute("ROLLBACK")
    reader.close()

    after = log.append("u", "user", "Normal write after the reader released")
    assert not db.in_transaction
    db.close()   # no commit here: what kinmem did not commit is lost

    reopened = sqlite3.connect(path)
    kept = dump(reopened)
    assert kept["kinmem_messages"][-1][0] == after["id"]
    assert {**kept, "kinmem_messages": kept["kinmem_messages"][:-1]} == before


@modes
def test_a_failed_write_inside_the_callers_transaction_leaves_it_open(mode):
    db = sqlite3.connect(":memory:", **mode)
    log, store = SQLiteConversationLog(db, "demo"), SQLiteProfileStore(db, "demo")
    db.execute("BEGIN")
    log.append("u", "user", "Kept if the caller commits")
    store.create_profile("u", {"records": []})
    with pytest.raises(sqlite3.IntegrityError):
        store.create_profile("u", {"records": ["replaced"]})
    assert db.in_transaction
    db.execute("COMMIT")
    assert counts_of(db) == 1
    assert store.load_profile("u")[0] == {"records": []}


def steps(db, call):
    """SQLite virtual-machine steps the call executes: the work of its query, whatever the clock says."""
    count = [0]
    def tick():
        count[0] += 1
    db.set_progress_handler(tick, 1)
    try:
        return call(), count[0]
    finally:
        db.set_progress_handler(None, 0)


def test_the_messages_before_one_cost_the_same_on_any_history_length():
    work = {}
    for length in (200, 4000):
        db = sqlite3.connect(":memory:")
        log = SQLiteConversationLog(db, "bot")
        for n in range(length):   # two users interleaved; the oldest message of u is the target
            for user in ("u", "v"):
                log.append(user, "user", f"{user} {n}")
        ids = [row[0] for row in db.execute("SELECT id FROM kinmem_messages WHERE user_id='u' ORDER BY id")]
        for name, target in (("old", ids[10]), ("new", ids[-1])):
            rows, work[length, name] = steps(db, lambda: log.get_messages_before("u", target, 4))
            assert [row["id"] for row in rows] == ids[ids.index(target) - 4:ids.index(target)][::-1]
    assert work[200, "old"] == work[4000, "old"] and work[200, "new"] == work[4000, "new"]


def test_opening_old_sqlite_queue_keeps_existing_failure_count_and_retry(tmp_path):
    from kinmem.sqlite_log import SCHEMA

    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA.split("CREATE INDEX IF NOT EXISTS kinmem_batches_fifo", 1)[0])
    db.execute("INSERT INTO kinmem_batches(assistant_id,user_id,token,sources,failures,retry_at) "
               "VALUES('demo','u','old-token','{\"new\":[],\"previous\":[]}',2,1234)")
    db.commit()
    db.close()

    db = sqlite3.connect(path)
    log = SQLiteConversationLog(db, "demo", clock=lambda: 1234)
    state = log.query_memory_queue("u")
    assert state.pending == 1 and state.retry_at == 1234 and state.pause is None
    batch, _ = log.next_query_memory_batch("u")
    assert batch["failures"] == 2 and batch["token"] == "old-token"
    assert log.query_memory_queue("someone-else").pending == 0
    db.close()
