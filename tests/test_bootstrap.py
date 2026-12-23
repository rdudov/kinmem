"""Initial load: a first profile from a long history already in the log (stub models)."""

import json
from collections import Counter

import pytest

from kinmem import BootstrapSettings, ContextCompressor, ModelReply, ProfileBootstrap, QueryMemoryStores

from conftest import chat_log

USER = "u"
FIRST = "My name is Ada and I grew up in Lisbon."


class Crash(Exception):
    pass


class StubGateway:
    """Scripted SERVICE replies built from the request; records every request."""

    def __init__(self, crash_on_discovery=None, unusable=None, empty_discovery=None):
        self.calls = []
        self.crash_on_discovery = crash_on_discovery
        # (purpose, n): every reply to the n-th distinct request of that purpose is not JSON.
        self.unusable = unusable
        self.empty_discovery = empty_discovery     # n: the n-th discovery request finds nothing
        self.requests = {}

    async def complete(self, call):
        self.calls.append(call)
        if call.purpose == "context_compression_l1":
            return ModelReply("[2026-01-01] summary")
        seen = self.requests.setdefault(call.purpose, [])
        if call.prompt not in seen:
            seen.append(call.prompt)
        if self.unusable == (call.purpose, seen.index(call.prompt) + 1):
            return ModelReply("Sorry, the answer was cut off: {\"facts\": [")
        data = json.loads(call.prompt)
        if call.purpose == "memory_backfill_discovery" and self.empty_discovery == seen.index(call.prompt) + 1:
            return ModelReply('{"facts": [], "events": []}')
        if call.purpose == "memory_backfill_discovery":
            if sum(c.purpose == call.purpose for c in self.calls) == self.crash_on_discovery:
                self.crashed = call
                raise Crash
            first = data["messages"][0]
            return ModelReply(json.dumps({
                "facts": [{"section": "identity" if first["id"] == "db:1" else "hobbies", "subject": "User",
                           "field": "said", "value": first["text"][:200], "status": "stable",
                           "date": first["date"], "source_ids": [first["id"]]}],
                "events": [{"topic": "chat", "date": first["date"], "event": "talked about " + first["id"],
                            "source_ids": [first["id"]]}]}))
        if call.purpose == "memory_backfill_records":
            return ModelReply(json.dumps({"records": [
                {"subject": f["subject"], "field": f["field"], "value": f["value"], "status": f["status"],
                 "core": data["section"] == "identity", "facts": [f["n"]]} for f in data["facts"]]}))
        if call.purpose == "memory_backfill_tracks":
            return ModelReply(json.dumps({"tracks": [{"title": "Our chats", "kind": "other", "state": "active",
                                                      "aliases": [], "why_important": "x",
                                                      "topics": [t["topic"] for t in data["topics"]]}]}))
        raise AssertionError(call.purpose)


def history(log, exchanges=250):
    for n in range(exchanges):
        day = f"2026-01-{1 + n // 10:02}"
        log.append(USER, "user", FIRST if n == 0 else f"Day note {n}: " + "a quiet evening walk " * 3,
                   timestamp=f"{day}T10:{n % 60:02}:00")
        log.append(USER, "assistant", "Noted. " + "reply text " * 10, timestamp=f"{day}T10:{n % 60:02}:30")


def setup(gateway, log=None):
    log = log or chat_log()
    stores = QueryMemoryStores(gateway, log.profiles)
    compressor = ContextCompressor(log, gateway, log.assistant_id, memory_stores=stores)
    return log, stores, compressor


SETTINGS = BootstrapSettings(batch_chars=3_000)


async def test_a_long_history_becomes_a_profile_with_the_planned_calls():
    gateway = StubGateway()
    log, stores, compressor = setup(gateway)
    history(log)
    bootstrap = ProfileBootstrap(compressor, log.profiles, settings=SETTINGS)
    plan = bootstrap.plan(USER)
    assert not gateway.calls                                   # planning calls no model
    assert plan.backlog_messages == 500 and plan.user_messages == 250

    profile = await bootstrap.run(USER)

    calls = Counter(call.purpose for call in gateway.calls)
    assert calls["context_compression_l1"] == plan.summary_calls > 10
    assert calls["memory_backfill_discovery"] == plan.discovery_calls > 5
    assert calls["memory_backfill_records"] <= plan.merge_calls
    assert calls["memory_backfill_tracks"] == plan.story_calls == 1
    assert sum(calls.values()) <= plan.model_calls
    assert {call.model_class for call in gateway.calls if call.purpose.startswith("memory_backfill")} == {"service"}
    # The first message of the history is in the stored profile, as a core record with its source.
    first = next(r for r in profile["records"] if r["value"] == FIRST)
    assert first["source_ids"] == ["db:1"] and first["id"] in profile["core_ids"]
    assert log.profiles.load_profile(USER)[0] == profile and stores.for_user(USER) is not None
    # The backlog is summarized without writer batches; ordinary compression keeps the newest turns.
    assert log.next_query_memory_batch(USER) is None
    left = log.get_messages_without_aggregate(USER)
    assert 0 < len(left) <= 4 * 15 and not ProfileBootstrap(compressor, log.profiles).plan(USER).summary_calls
    assert plan.seconds(10.0) == 10.0 * (plan.summary_calls + -(-plan.discovery_calls // 4)
                                         + plan.merge_calls + 1)


async def test_an_interrupted_load_continues_without_repeating_a_request():
    gateway = StubGateway(crash_on_discovery=3)
    log, _stores, compressor = setup(gateway)
    history(log)
    saved = {}
    plan = ProfileBootstrap(compressor, log.profiles, settings=SETTINGS).plan(USER)

    def save(progress):
        saved.clear()
        saved.update(json.loads(json.dumps(progress)))      # what a host would persist

    with pytest.raises(Crash):
        await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS, save_progress=save).run(USER)
    assert log.profiles.load_profile(USER) is None and saved["replies"]
    first_run = list(gateway.calls)

    gateway.calls, gateway.crash_on_discovery = [], None
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS, progress=saved,
                                     save_progress=save).run(USER)
    assert profile is not None

    def requests(calls):
        return [(c.purpose, c.prompt) for c in calls]

    answered = [r for r in requests(first_run) if r != requests([gateway.crashed])[0]]   # all but the crashed
    repeated = set(answered) & set(requests(gateway.calls))
    assert not repeated, [(p, q[:80]) for p, q in repeated]
    both = Counter(c.purpose for c in first_run + gateway.calls)
    assert both["context_compression_l1"] == plan.summary_calls
    assert both["memory_backfill_discovery"] == plan.discovery_calls + 1   # + the crashed one


async def test_an_existing_profile_is_never_replaced():
    gateway = StubGateway()
    log, _stores, compressor = setup(gateway)
    history(log, 20)
    await ProfileBootstrap(compressor, log.profiles).run(USER)
    with pytest.raises(ValueError):
        await ProfileBootstrap(compressor, log.profiles).run(USER)


async def test_a_short_history_needs_no_summaries_and_an_empty_log_no_calls():
    gateway = StubGateway()
    log, _stores, compressor = setup(gateway)
    assert ProfileBootstrap(compressor, log.profiles).plan(USER).model_calls == 0
    assert await ProfileBootstrap(compressor, log.profiles).run(USER) is None and not gateway.calls
    history(log, 12)
    plan = ProfileBootstrap(compressor, log.profiles).plan(USER)
    assert (plan.summary_calls, plan.discovery_calls, plan.story_calls) == (0, 1, 1)


@pytest.mark.parametrize("unusable", [("memory_backfill_discovery", 3), ("memory_backfill_records", 2),
                                      ("memory_backfill_tracks", 1)])
async def test_a_step_without_a_usable_reply_stores_no_profile_and_the_next_run_completes_it(unusable):
    clean_gateway = StubGateway()
    clean_log, _stores, clean_compressor = setup(clean_gateway)
    history(clean_log)
    expected = await ProfileBootstrap(clean_compressor, clean_log.profiles, settings=SETTINGS).run(USER)

    gateway = StubGateway(unusable=unusable)
    log, _stores, compressor = setup(gateway)
    history(log)
    saved = {}
    with pytest.raises(RuntimeError, match=unusable[0]):
        await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS,
                               save_progress=lambda p: saved.update(json.loads(json.dumps(p)))).run(USER)
    assert log.profiles.load_profile(USER) is None and saved["replies"]
    failed = [c for c in gateway.calls if c.purpose == unusable[0]
              and c.prompt == gateway.requests[unusable[0]][unusable[1] - 1]]
    assert len(failed) == 2                                    # asked once more, then stopped

    first_run, gateway.calls, gateway.unusable = list(gateway.calls), [], None
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS, progress=saved).run(USER)
    assert profile == expected and log.profiles.load_profile(USER)[0] == profile
    answered = {(c.purpose, c.prompt) for c in first_run} - {(c.purpose, c.prompt) for c in failed}
    assert not answered & {(c.purpose, c.prompt) for c in gateway.calls}
    assert (failed[0].purpose, failed[0].prompt) in {(c.purpose, c.prompt) for c in gateway.calls}


async def test_a_discovery_batch_with_nothing_in_it_is_a_valid_reply():
    gateway = StubGateway(empty_discovery=3)
    log, _stores, compressor = setup(gateway)
    history(log)
    saved = {}
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS,
                                     save_progress=lambda p: saved.update(json.loads(json.dumps(p)))).run(USER)
    assert profile is not None and log.profiles.load_profile(USER)[0] == profile
    assert {"facts": [], "events": []} in saved["replies"].values()
