"""What a run must never do: lose a paid answer, leave an orphan verdict, or hide a failure."""

import asyncio
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from bench import judge as judging
from bench.dataset import Message, Question, UserData
from bench.llm import stub_config
from bench.run import Runner, parse_args
from bench.systems import MemoryBlock

USER = UserData("main", [Message("p1", datetime(2026, 1, 1, tzinfo=timezone.utc), "user", "I moved to Leeds.")], [])
QUESTION = Question("v1", "CR", "C1", datetime(2026, 2, 1, tzinfo=timezone.utc), "Where do I live?",
                    "Leeds", (), ("p1",))


def runner(tmp_path, **config):
    args = parse_args(["--run-id", "t", "--results-dir", str(tmp_path / "results"),
                       "--cache", str(tmp_path / "cache.sqlite")])
    return Runner(args, {**stub_config(), **config})


async def finish(run, verdicts):
    """One probe through the answer and judging path, with scripted verdicts per role."""
    calls = []

    async def judge(client, protocol, q, answer, evidence, role="judge", max_tokens=0):
        calls.append(role)
        return verdicts[role]

    judging_judge, judging.judge = judging.judge, judge
    try:
        await run.finish(USER, "ours", QUESTION, MemoryBlock("memory"), 1.0, [], {m.id: m for m in USER.messages})
    finally:
        judging.judge = judging_judge
    return calls


def rows(run, table):
    return list(run.db.execute(f"SELECT user, system, qid FROM {table}"))


UNPARSABLE = {"score": None, "abstained": None, "hallucination": None, "rationale": "judge error", "raw": ""}
GOOD = {"score": 1.0, "abstained": False, "hallucination": False, "rationale": "ok", "raw": "{}"}


def test_a_failing_first_judge_costs_no_second_verdict_and_leaves_no_row(tmp_path):
    run = runner(tmp_path)
    calls = asyncio.run(finish(run, {"judge": UNPARSABLE}))
    assert calls == ["judge"], "the second judge must not be paid for a verdict that cannot be stored"
    assert rows(run, "results") == [] and rows(run, "judge2") == []
    assert [r[0] for r in run.db.execute("SELECT stage FROM failures")] == ["judge"]


def test_a_failing_second_judge_leaves_no_answer_without_its_verdicts(tmp_path):
    run = runner(tmp_path)
    asyncio.run(finish(run, {"judge": GOOD, "judge2": UNPARSABLE}))
    assert rows(run, "results") == [] and rows(run, "judge2") == []
    assert [r[0] for r in run.db.execute("SELECT stage FROM failures")] == ["judge2"]


def test_a_rerun_completes_the_cell_the_failure_left_open(tmp_path):
    run = runner(tmp_path)
    asyncio.run(finish(run, {"judge": UNPARSABLE}))
    asyncio.run(finish(run, {"judge": GOOD, "judge2": GOOD}))
    assert rows(run, "results") == [("main", "ours", "v1")] == rows(run, "judge2")
    assert run.db.execute("SELECT answer, score FROM results").fetchone()[1] == 1.0


def test_both_verdicts_and_the_answer_commit_together(tmp_path):
    run = runner(tmp_path)
    asyncio.run(finish(run, {"judge": GOOD, "judge2": GOOD}))
    # Read through a second connection: only a committed row is visible there.
    other = sqlite3.connect(str(run.dir / "results.sqlite"))
    assert other.execute("SELECT count(*) FROM results").fetchone() == (1,)
    assert other.execute("SELECT count(*) FROM judge2").fetchone() == (1,)
    other.close()
