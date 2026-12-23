"""What a run must never do: lose a paid answer, leave an orphan verdict, or hide a failure."""

import asyncio
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from bench import judge as judging
from bench.dataset import Message, Question, UserData
from bench.llm import BudgetExceeded, Completion, LLMClient, stub_config, supersede_usage, tags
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


class CountingBackend:
    """Replays scripted replies and counts the requests that reached it."""

    def __init__(self, *replies, tokens=(23, 8)):
        self.replies, self.requests, self.tokens = list(replies), 0, tokens
        self.model, self.cfg = "scripted", {"backend": "stub"}

    async def call(self, messages, max_tokens, temperature, json_schema):
        self.requests += 1
        text = self.replies[min(self.requests, len(self.replies)) - 1]
        return text, self.model, self.tokens[0], self.tokens[1], False


def budget_client(tmp_path, backend, *, max_calls, retries):
    """A client whose `answer` role is the scripted backend, with the given budget and retries."""
    config = stub_config()
    config["llm"] = {**config["llm"], "retries": retries}
    config["roles"]["answer"] = {**config["roles"]["answer"], "max_calls": max_calls}
    client = LLMClient(config, tmp_path / "cache.sqlite", usage_db=tmp_path / "usage.sqlite")
    client.backends["answer"] = backend
    return client


def restored_calls(tmp_path, role="answer"):
    """What a new process makes of the used budget after reopening the usage log."""
    fresh = LLMClient(stub_config(), tmp_path / "cache-reopen.sqlite", usage_db=tmp_path / "usage.sqlite")
    used = fresh.real_calls.get(role, 0)
    fresh.usage.close()
    return used


def ask(client, text, **kw):
    return asyncio.run(client.complete("answer", [{"role": "user", "content": text}], **kw))


def uncached_rows(client):
    return list(client.usage.execute("SELECT ok, input_tokens, output_tokens FROM usage WHERE cached=0"))


def test_one_answered_request_spends_exactly_one_call_of_the_budget(tmp_path):
    backend = CountingBackend("Leeds")
    client = budget_client(tmp_path, backend, max_calls=1, retries=1)
    assert ask(client, "where?").text == "Leeds"
    assert backend.requests == 1
    assert client.real_calls["answer"] == 1
    client.usage.close()
    assert restored_calls(tmp_path) == 1, "the log must restore the same used share"


def test_an_empty_reply_is_not_re_sampled_past_the_exhausted_budget(tmp_path):
    # KM2051-R4: the budget used to be checked once per `complete`, so a re-sampled empty reply
    # made a second paid request with no call left, and the process counter stayed below what
    # reopening the log restored.
    backend = CountingBackend("", "Leeds")
    client = budget_client(tmp_path, backend, max_calls=1, retries=1)
    with pytest.raises(BudgetExceeded):
        ask(client, "where?")
    assert backend.requests == 1, "the empty reply already spent the only call of the budget"
    assert client.real_calls["answer"] == 1
    assert uncached_rows(client) == [(0, 23, 8)], "the empty reply is on record with its tokens"
    client.usage.close()
    assert restored_calls(tmp_path) == 1


def test_a_re_sampled_reply_within_the_budget_is_counted_as_its_own_request(tmp_path):
    backend = CountingBackend("", "Leeds")
    client = budget_client(tmp_path, backend, max_calls=2, retries=1)
    assert ask(client, "where?").text == "Leeds"
    assert backend.requests == 2, "the empty reply is re-sampled while the budget allows it"
    assert client.real_calls["answer"] == 2
    assert uncached_rows(client) == [(0, 23, 8), (1, 23, 8)], "one row per request, failure included"
    client.usage.close()
    assert restored_calls(tmp_path) == 2


# KM2051-R5: one request, one row, written before the request is sent. Every path a call takes
# through the harness is checked here against the same invariant: the number of requests the
# provider saw equals the number of `cached=0` rows, in the process and after reopening the log.


def logged_requests(path, role="answer"):
    """Rows of requests sent to a provider, as a new process reads them from the usage log."""
    db = sqlite3.connect(str(path))
    try:
        return list(db.execute("SELECT ok, error IS NOT NULL FROM usage WHERE cached=0 AND role=?"
                               " ORDER BY id", (role,)))
    finally:
        db.close()


class BlockingBackend(CountingBackend):
    """Counts a request the moment it is sent and then never answers it, like a run cut short."""

    def __init__(self):
        super().__init__("never")
        self.sent = asyncio.Event()

    async def call(self, messages, max_tokens, temperature, json_schema):
        self.requests += 1
        self.sent.set()
        await asyncio.Event().wait()


def test_a_request_cut_short_is_on_record_and_keeps_its_call_spent(tmp_path):
    # The process ends between the send and the reply: the row is already committed, so a new
    # process counts the request instead of handing its share of the budget out a second time.
    backend = BlockingBackend()
    client = budget_client(tmp_path, backend, max_calls=1, retries=0)

    async def cut_short():
        task = asyncio.ensure_future(client.complete("answer", [{"role": "user", "content": "where?"}]))
        await backend.sent.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cut_short())
    assert backend.requests == 1
    client.usage.close()
    assert logged_requests(tmp_path / "usage.sqlite") == [(0, 1)], "the sent request is on record"
    assert restored_calls(tmp_path) == 1, "its call stays spent"


def test_a_parallel_stop_at_the_budget_leaves_nothing_for_a_resume_to_spend_again(tmp_path):
    # KM2051-R5: a parallel group used to stop at `max_calls` while the requests already sent were
    # still waiting for their replies. They left no row, so `--resume` restored a lower used share
    # and spent the freed part of the budget on new requests.
    backend = BlockingBackend()
    client = budget_client(tmp_path, backend, max_calls=2, retries=0)

    async def group():
        asks = [client.complete("answer", [{"role": "user", "content": f"q{i}"}]) for i in range(3)]
        with pytest.raises(BudgetExceeded):
            await asyncio.gather(*asks)
        for task in asyncio.all_tasks() - {asyncio.current_task()}:
            task.cancel()

    asyncio.run(group())
    assert backend.requests == 2, "the third question is refused before anything leaves the machine"
    assert client.real_calls["answer"] == 2
    client.usage.close()
    assert logged_requests(tmp_path / "usage.sqlite") == [(0, 1), (0, 1)], "both sent requests on record"
    assert restored_calls(tmp_path) == 2

    # the resumed run: the same log, the same budget, nothing left to spend
    resumed = budget_client(tmp_path, backend, max_calls=2, retries=0)
    with pytest.raises(BudgetExceeded):
        ask(resumed, "q0")
    assert backend.requests == 2, "a resume must not send a request the stopped run already paid for"
    resumed.usage.close()


class FailingFirstBackend(CountingBackend):
    """Fails its first request with the given exception and answers the next one."""

    def __init__(self, exc, reply):
        super().__init__(reply)
        self.exc = exc

    async def call(self, messages, max_tokens, temperature, json_schema):
        self.requests += 1
        if self.requests == 1:
            raise self.exc
        return self.replies[-1], self.model, self.tokens[0], self.tokens[1], False


def http_error(status):
    request = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"{status}", request=request, response=response)


def test_a_transport_error_spends_its_call_and_leaves_exactly_one_row(tmp_path):
    backend = FailingFirstBackend(http_error(500), "Leeds")
    client = budget_client(tmp_path, backend, max_calls=2, retries=1)
    assert ask(client, "where?").text == "Leeds"
    assert backend.requests == 2
    client.usage.close()
    assert logged_requests(tmp_path / "usage.sqlite") == [(0, 1), (1, 0)], "the failure and the answer"
    assert restored_calls(tmp_path) == 2


def test_a_refused_request_the_provider_will_retry_still_leaves_its_own_row(tmp_path):
    # A quota refusal waits on the clock instead of spending a retry, but the request was sent.
    backend = FailingFirstBackend(http_error(429), "Leeds")
    config = stub_config()
    config["llm"] = {**config["llm"], "retries": 0, "quota_wait_seconds": 0}
    config["roles"]["answer"] = {**config["roles"]["answer"], "max_calls": 2}
    client = LLMClient(config, tmp_path / "cache.sqlite", usage_db=tmp_path / "usage.sqlite")
    client.backends["answer"] = backend
    assert ask(client, "where?").text == "Leeds"
    assert backend.requests == 2
    client.usage.close()
    assert logged_requests(tmp_path / "usage.sqlite") == [(0, 1), (1, 0)]
    assert restored_calls(tmp_path) == 2


def test_a_cache_hit_sends_nothing_and_spends_nothing(tmp_path):
    backend = CountingBackend("Leeds")
    client = budget_client(tmp_path, backend, max_calls=1, retries=0)
    assert ask(client, "where?").text == "Leeds"
    assert ask(client, "where?").cached is True, "the second question is served from the cache"
    assert backend.requests == 1
    assert client.real_calls["answer"] == 1
    client.usage.close()
    assert restored_calls(tmp_path) == 1, "a cache hit is not a request"


def _old_snapshot(src):
    """A checkpoint snapshot as the host before kinmem_messages wrote it: whole memory, old tables."""
    src.mkdir(parents=True)
    db = sqlite3.connect(src / "host.sqlite")
    db.executescript("CREATE TABLE messages(id INTEGER PRIMARY KEY, role TEXT, content TEXT);"
                     "CREATE TABLE summaries(id INTEGER PRIMARY KEY, content TEXT);"
                     "CREATE TABLE batches(id INTEGER PRIMARY KEY, token TEXT);")
    db.close()
    (src / "queue_state.json").write_text('{"profile": true, "pending": 0, "incomplete": false}')


def test_resume_refuses_an_old_format_snapshot_before_touching_the_run(tmp_path):
    from bench.run import main
    results = tmp_path / "results"
    src = results / "t" / "snapshots" / "main" / "ours" / "C1"
    _old_snapshot(src)
    before = (src / "host.sqlite").read_bytes()
    with pytest.raises(SystemExit) as stop:
        main(["--config", "stub", "--systems", "ours", "--resume", "--run-id", "t",
              "--results-dir", str(results), "--cache", str(tmp_path / "cache.sqlite")])
    message = str(stop.value.code)
    assert "kinmem_messages (missing)" in message and "without --resume" in message
    assert not (results / "t" / "results.sqlite").exists()
    assert not (tmp_path / "cache.sqlite").exists()
    assert (src / "host.sqlite").read_bytes() == before


def test_a_fresh_snapshot_passes_the_format_check(tmp_path):
    from bench.host import ChatLog
    from bench.run import refuse_incompatible_snapshots
    from bench.systems.ours import Ours
    run_dir = tmp_path / "results" / "t"
    src = run_dir / "snapshots" / "main" / "ours" / "C1"
    src.mkdir(parents=True)
    live = ChatLog(tmp_path / "work.sqlite")
    live.add("user", "I moved to Leeds.", datetime(2026, 1, 1, tzinfo=timezone.utc))
    live.snapshot(src / "host.sqlite")
    (src / "queue_state.json").write_text('{"profile": true, "pending": 0, "incomplete": false}')
    refuse_incompatible_snapshots(run_dir, [USER])   # no SystemExit
    assert Ours.snapshot_incompatible(src) is None and Ours.snapshot_usable(src) is None
