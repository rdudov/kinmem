"""What a run must never do: lose a paid answer, leave an orphan verdict, or hide a failure."""

import asyncio
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from bench import judge as judging
from bench.dataset import Message, Question, UserData
from bench.llm import Completion, LLMClient, stub_config, supersede_usage, tags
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


class ScriptedJudgeClient:
    """A judge client that replays scripted replies; the first one is served as a cache hit."""

    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []
        self.backends = {"judge": object()}

    async def complete(self, role, messages, *, max_tokens=0, temperature=0.0, json_schema=None,
                       purpose=None, no_cache=False, trace=None):
        self.asked.append(no_cache)
        text = self.replies[min(len(self.asked), len(self.replies)) - 1]
        return Completion(text, "scripted", 1, 1, 1.0, cached=not no_cache)


def judged(*replies) -> tuple[dict, list]:
    client = ScriptedJudgeClient(*replies)
    verdict = asyncio.run(judging.judge(client, "pierre", QUESTION, "Leeds"))
    return verdict, client.asked


def test_a_cached_verdict_off_the_scale_is_asked_again_so_the_cell_can_be_recovered():
    # KM2051-R2: valid JSON, but 0.7 is not a point on the rubric, so it yields no verdict. Before
    # the fix only unparsable text went past the cache and such a cell could never be resumed.
    verdict, asked = judged('{"score": 0.7, "rationale": "off the scale"}',
                            '{"score": 1, "rationale": "ok", "abstained": false, "hallucination": false}')
    assert asked == [False, True], "the cached reply must be asked again without the cache"
    assert verdict["score"] == 1.0 and verdict["abstained"] is False


def test_a_cached_verdict_on_the_scale_is_reused():
    verdict, asked = judged('{"score": 0.5, "rationale": "partly"}', '{"score": 1, "rationale": "never asked"}')
    assert asked == [False], "a usable cached verdict must not be paid for twice"
    assert verdict["score"] == 0.5


def test_a_cached_reply_that_does_not_parse_is_still_asked_again():
    verdict, asked = judged("no json here", '{"score": 0, "rationale": "ok"}')
    assert asked == [False, True]
    assert verdict["score"] == 0.0


def test_a_fresh_reply_without_a_valid_verdict_is_not_asked_twice():
    # Not a cache hit: asking the same model again would just pay for the same answer. The cell is
    # recorded as a failure by the caller and retried on a rerun.
    client = ScriptedJudgeClient('{"score": 0.7}')
    client.complete = partial_no_cache(client)
    verdict = asyncio.run(judging.judge(client, "pierre", QUESTION, "Leeds"))
    assert client.asked == [False] and verdict["score"] is None


def partial_no_cache(client):
    """Same client, but every reply comes back uncached."""
    async def complete(role, messages, **kw):
        client.asked.append(kw.get("no_cache", False))
        return Completion(client.replies[0], "scripted", 1, 1, 1.0, cached=False)
    return complete


def usage_rows(db):
    return list(db.execute("SELECT role, qid, cached, superseded FROM usage ORDER BY id"))


def test_the_calls_of_a_discarded_attempt_survive_the_rerun_that_replaces_them(tmp_path):
    # KM2051-R3: a rerun used to DELETE the usage of the cell it redoes, so a finished run could no
    # longer say what it actually spent, and a new process restored the used call budget as zero.
    run = runner(tmp_path)
    with tags(system="no_memory", user="main", qid="v1", phase="answer"):
        run.client._log("answer", "a-model", False, True, 123, 7, 10.0)
    asyncio.run(run.run_system(USER, [QUESTION], "no_memory"))
    rows = usage_rows(run.db)
    assert ("answer", "v1", 0, 1) in rows, "the request that was really made must stay on record"
    assert [r for r in rows if r[3] == 0], "the rerun's own calls are the logical slice"
    run.client.usage.close()

    fresh = LLMClient(stub_config(), tmp_path / "cache2.sqlite", usage_db=run.dir / "results.sqlite")
    assert fresh.real_calls.get("answer", 0) >= 1, "a superseded call still used the role's budget"
    fresh.usage.close()


def test_the_report_counts_only_the_calls_whose_work_the_run_kept(tmp_path):
    run = runner(tmp_path)
    with tags(system="no_memory", user="main", qid="v1", phase="answer"):
        run.client._log("answer", "a-model", False, True, 123, 7, 10.0)
    supersede_usage(run.db, "qid=?", ("v1",))
    kept = [dict(r) for r in run.db.execute("SELECT * FROM usage WHERE superseded=0")]
    assert kept == []
    assert run.db.execute("SELECT count(*) FROM usage").fetchone() == (1,)
