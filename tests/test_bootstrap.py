"""Initial load: a first profile from a long history already in the log (stub models)."""

import json
from collections import Counter

import pytest

from kinmem import BootstrapSettings, ContextCompressor, ModelReply, ProfileBootstrap, QueryMemoryStores
from kinmem.bootstrap import REPLY_SHAPES

from conftest import chat_log

USER = "u"
FIRST = "My name is Ada and I grew up in Lisbon."


class Crash(Exception):
    pass


class StubGateway:
    """Scripted SERVICE replies built from the request; records every request."""

    def __init__(self, crash_on_discovery=None, unusable=None, empty_discovery=None,
                 bad_reply="Sorry, the answer was cut off: {\"facts\": [", mutate=None):
        self.calls = []
        self.crash_on_discovery = crash_on_discovery
        # (purpose, n): every reply to the n-th distinct request of that purpose is not JSON.
        self.unusable = unusable
        self.empty_discovery = empty_discovery     # n: the n-th discovery request finds nothing
        self.bad_reply = bad_reply                 # the text of an unusable reply
        self.requests = {}
        # (purpose, n, change): every reply to the n-th distinct request of that purpose is changed.
        self.mutate = mutate
        self.answers = {}

    async def complete(self, call):
        reply = await self.reply(call)
        if self.mutate and self.mutate[:2] == (call.purpose, self.requests[call.purpose].index(call.prompt) + 1):
            payload = json.loads(reply.content)
            self.mutate[2](payload)
            reply = ModelReply(json.dumps(payload))
        self.answers[(call.purpose, call.prompt)] = reply.content
        return reply

    def answer(self, purpose, prompt):
        return self.answers[(purpose, prompt)]

    async def reply(self, call):
        self.calls.append(call)
        if call.purpose == "context_compression_l1":
            self.requests.setdefault(call.purpose, []).append(call.prompt)
            return ModelReply("[2026-01-01] summary")
        seen = self.requests.setdefault(call.purpose, [])
        if call.prompt not in seen:
            seen.append(call.prompt)
        if self.unusable == (call.purpose, seen.index(call.prompt) + 1):
            return ModelReply(self.bad_reply)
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


ATTACHMENT = "[FILE CONTENT notes.txt]\nquarterly figures\n[END FILE notes.txt]"


# Every way a reply of the right JSON syntax can miss its step's shape (KM2082-R2: `{}`).
WRONG_SHAPES = [
    ("memory_backfill_discovery", 1, "{}"),
    ("memory_backfill_discovery", 1, '{"facts": []}'),
    ("memory_backfill_discovery", 1, '{"facts": {}, "events": []}'),
    ("memory_backfill_discovery", 1, '{"facts": ["Ada"], "events": []}'),
    ("memory_backfill_discovery", 1, '{"facts": [{"section": "identity", "source_ids": "db:1"}], "events": []}'),
    ("memory_backfill_records", 1, "{}"),
    ("memory_backfill_records", 1, '{"records": null}'),
    ("memory_backfill_records", 1, '{"records": [{"value": "Ada", "facts": 0}]}'),
    ("memory_backfill_tracks", 1, "{}"),
    ("memory_backfill_tracks", 1, '{"tracks": [{"title": "x", "topics": "chat"}]}'),
    ("memory_backfill_tracks", 1, '{"tracks": [{"title": "x", "topics": [{"topic": "chat"}]}]}'),
]


@pytest.mark.parametrize("purpose, n, reply", WRONG_SHAPES)
async def test_a_reply_of_the_wrong_shape_is_asked_again_and_never_kept(purpose, n, reply):
    clean_log, _stores, clean_compressor = setup(StubGateway())
    history(clean_log)
    expected = await ProfileBootstrap(clean_compressor, clean_log.profiles, settings=SETTINGS).run(USER)

    gateway = StubGateway(unusable=(purpose, n), bad_reply=reply)
    log, _stores, compressor = setup(gateway)
    history(log)
    saved = {}
    with pytest.raises(RuntimeError, match=purpose):
        await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS,
                               save_progress=lambda p: saved.update(json.loads(json.dumps(p)))).run(USER)
    assert log.profiles.load_profile(USER) is None
    assert json.loads(reply) not in saved.get("replies", {}).values()
    assert sum(c.purpose == purpose and c.prompt == gateway.requests[purpose][n - 1] for c in gateway.calls) == 2

    gateway.unusable = None
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS, progress=saved).run(USER)
    assert profile == expected                    # the first fact of the history is in it
    assert any(r["source_ids"] == ["db:1"] for r in profile["records"])


async def test_a_wrong_shape_reply_answered_well_on_the_retry_completes_the_load():
    gateway = StubGateway()
    log, _stores, compressor = setup(gateway)
    history(log)
    answers = iter(["{}"])
    complete = gateway.complete

    async def first_discovery_empty_object(call):
        if call.purpose == "memory_backfill_discovery" and json.loads(call.prompt)["messages"][0]["id"] == "db:1":
            reply = next(answers, None)
            if reply is not None:
                gateway.calls.append(call)
                return ModelReply(reply)
        return await complete(call)

    gateway.complete = first_discovery_empty_object
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS).run(USER)
    first = next(r for r in profile["records"] if r["value"] == FIRST)
    assert first["source_ids"] == ["db:1"] and first["id"] in profile["core_ids"]


async def test_a_saved_reply_of_the_wrong_shape_is_asked_again():
    # A progress saved before replies were checked may hold `{}`; reusing it would drop the start.
    log, _stores, compressor = setup(StubGateway())
    history(log)
    saved = {}
    expected = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS,
                                      save_progress=lambda p: saved.update(json.loads(json.dumps(p)))).run(USER)
    gateway = StubGateway()
    log, _stores, compressor = setup(gateway)
    history(log)
    for key, reply in saved["replies"].items():     # one reply of each step, the first fact's path
        if "facts" in reply and reply["facts"][0]["source_ids"] == ["db:1"]:
            saved["replies"][key] = {}
        elif any(record["core"] for record in reply.get("records", [])):
            saved["replies"][key] = {"records": "r001"}
        elif "tracks" in reply:
            saved["replies"][key] = {"tracks": {}}
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS, progress=saved).run(USER)
    assert profile == expected
    assert Counter(c.purpose for c in gateway.calls if c.purpose.startswith("memory_backfill")) == Counter(
        {"memory_backfill_discovery": 1, "memory_backfill_records": 1, "memory_backfill_tracks": 1})


async def test_a_message_with_an_attachment_keeps_its_text_in_the_load():
    # KM2082-R3: the reader's selection leaves out a row with a file block; the load does not.
    gateway = StubGateway()
    log, _stores, compressor = setup(gateway)
    log.append(USER, "user", FIRST + "\n" + ATTACHMENT, timestamp="2026-01-01T10:00:00")
    log.append(USER, "assistant", "Nice to meet you.", timestamp="2026-01-01T10:00:30")
    log.append(USER, "user", ATTACHMENT, timestamp="2026-01-01T10:01:00")          # nothing authored
    log.append(USER, "assistant", "Got the file.", timestamp="2026-01-01T10:01:30")
    log.append(USER, "user", "I play chess on Sundays.", timestamp="2026-01-02T10:00:00")
    log.append(USER, "assistant", "Fun.", timestamp="2026-01-02T10:00:30")
    assert [row["id"] for row in log.get_recent_messages(USER, 10)] == [6, 5, 4, 2]   # reader unchanged

    bootstrap = ProfileBootstrap(compressor, log.profiles, settings=BootstrapSettings(batch_chars=10))
    assert bootstrap.plan(USER).user_messages == 2 and bootstrap.plan(USER).discovery_calls == 2
    profile = await bootstrap.run(USER)

    sent = [json.loads(c.prompt)["messages"] for c in gateway.calls if c.purpose == "memory_backfill_discovery"]
    assert sorted(m["id"] for batch in sent for m in batch) == ["db:1", "db:5"]
    first = next(m for batch in sent for m in batch if m["id"] == "db:1")
    assert first["text"] == FIRST + "\n\n[attachment omitted]" and "quarterly" not in first["text"]
    record = next(r for r in profile["records"] if r["source_ids"] == ["db:1"])
    assert record["value"].startswith(FIRST) and record["id"] in profile["core_ids"]


async def test_the_load_reads_summarized_and_unsummarized_messages_alike():
    gateway = StubGateway()
    log, _stores, compressor = setup(gateway)
    history(log)
    log.append(USER, "user", "Late note with a file\n" + ATTACHMENT, timestamp="2026-02-01T10:00:00")
    bootstrap = ProfileBootstrap(compressor, log.profiles, settings=SETTINGS)
    before = bootstrap._user_messages(USER)
    await bootstrap.run(USER)                       # summarizes the backlog
    assert bootstrap._user_messages(USER) == before
    assert [m["id"] for m in before] == [f"db:{2 * n + 1}" for n in range(250)] + ["db:501"]


# KM2080-R3: one case for every required field of every item of every step in REPLY_SHAPES, and
# for every optional one given with the wrong type: the field left out, null, of the wrong type,
# and for a list, with an element of the wrong type. Each change is made to the first item of
# the step's first request, the one that carries the first message of the history.
def _wrong_type(kind):
    return "db:1" if isinstance(kind, list) else {"text": "x"}


def _shape_cases():
    for purpose, lists in REPLY_SHAPES.items():
        for key, shape in lists.items():
            for name, kind in shape.required.items():
                yield purpose, key, name, "left out", None
                yield purpose, key, name, "null", None
                yield purpose, key, name, "wrong type", _wrong_type(kind)
                if isinstance(kind, list):
                    yield purpose, key, name, "wrong element", [{"text": "x"}]
            for name, kind in shape.optional.items():
                yield purpose, key, name, "wrong type", _wrong_type(kind)
                if isinstance(kind, list):
                    yield purpose, key, name, "wrong element", [{"text": "x"}]


SHAPE_CASES = list(_shape_cases())


def _break(key, name, how, value):
    def change(payload):
        item = payload[key][0]
        if how == "left out":
            del item[name]
        else:
            item[name] = value
    return change


def test_every_required_field_of_every_step_has_a_case():
    required = {(p, k, n) for p, lists in REPLY_SHAPES.items() for k, s in lists.items() for n in s.required}
    assert {(p, k, n) for p, k, n, how, _ in SHAPE_CASES if how == "null"} == required
    assert {"source_ids", "facts", "topics"} <= {n for _p, _k, n in required}


async def _clean_load(exchanges=20):
    gateway = StubGateway()
    log, _stores, compressor = setup(gateway)
    history(log, exchanges)
    saved = {}
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS,
                                     save_progress=lambda p: saved.update(json.loads(json.dumps(p)))).run(USER)
    assert profile is not None and any(r["source_ids"] == ["db:1"] for r in profile["records"])
    assert profile["tracks"]
    return profile, saved, gateway


@pytest.mark.parametrize("purpose, key, name, how, value", SHAPE_CASES,
                         ids=[f"{p[16:]}-{k}.{n}-{h}" for p, k, n, h, _ in SHAPE_CASES])
async def test_a_fresh_reply_missing_a_required_field_is_asked_again_and_never_kept(purpose, key, name, how,
                                                                                     value):
    expected, _saved, _gateway = await _clean_load()
    gateway = StubGateway(mutate=(purpose, 1, _break(key, name, how, value)))
    log, _stores, compressor = setup(gateway)
    history(log, 20)
    saved = {}
    with pytest.raises(RuntimeError, match=purpose):
        await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS,
                               save_progress=lambda p: saved.update(json.loads(json.dumps(p)))).run(USER)
    assert log.profiles.load_profile(USER) is None
    first = gateway.requests[purpose][0]
    assert sum(c.purpose == purpose and c.prompt == first for c in gateway.calls) == 2
    kept = list(saved.get("replies", {}).values())
    assert all(reply != json.loads(gateway.answer(purpose, first)) for reply in kept)
    received = {(c.purpose, c.prompt) for c in gateway.calls if c.purpose.startswith("memory_backfill")}

    first_run, gateway.calls, gateway.mutate = received, [], None
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS, progress=saved).run(USER)
    assert profile == expected and log.profiles.load_profile(USER)[0] == profile
    again = {(c.purpose, c.prompt) for c in gateway.calls}
    assert again & first_run == {(purpose, first)}            # only the unusable request is sent again
    assert len(kept) == len(first_run) - 1                    # every other reply was kept


@pytest.mark.parametrize("purpose, key, name, how, value", SHAPE_CASES,
                         ids=[f"{p[16:]}-{k}.{n}-{h}" for p, k, n, h, _ in SHAPE_CASES])
async def test_a_saved_reply_missing_a_required_field_is_asked_again(purpose, key, name, how, value):
    expected, saved, clean = await _clean_load()
    first = clean.requests[purpose][0]
    # The saved reply to that request (a progress from before the check, or edited by hand).
    reply = next(r for r in saved["replies"].values() if r == json.loads(clean.answer(purpose, first)))
    _break(key, name, how, value)(reply)

    gateway = StubGateway()
    log, _stores, compressor = setup(gateway)
    history(log, 20)
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS, progress=saved).run(USER)
    assert profile == expected
    asked = [(c.purpose, c.prompt) for c in gateway.calls if c.purpose.startswith("memory_backfill")]
    assert asked == [(purpose, first)]


@pytest.mark.parametrize("change", [
    lambda p: p.update(facts=[], events=[]) if "facts" in p else None,
    lambda p: [track.pop("aliases") for track in p.get("tracks", [])],
    lambda p: [track.update(aliases=None) for track in p.get("tracks", [])],
    lambda p: [item.update(source_ids=[]) for item in p.get("events", [])],
], ids=["empty lists", "aliases left out", "aliases null", "an event without sources"])
async def test_explicitly_empty_and_optional_fields_are_a_usable_reply(change):
    gateway = StubGateway()
    complete = gateway.complete

    async def changed(call):
        reply = await complete(call)
        if not call.purpose.startswith("memory_backfill") or (
                call.purpose == "memory_backfill_discovery" and json.loads(call.prompt)["messages"][0]["id"] == "db:1"):
            return reply                                      # the first message keeps its fact
        payload = json.loads(reply.content)
        change(payload)
        return ModelReply(json.dumps(payload))

    gateway.complete = changed
    log, _stores, compressor = setup(gateway)
    history(log)
    profile = await ProfileBootstrap(compressor, log.profiles, settings=SETTINGS).run(USER)
    assert profile is not None and any(r["source_ids"] == ["db:1"] for r in profile["records"])
    assert not [c for c in gateway.calls if c.purpose.startswith("memory_backfill")
                and sum(d.prompt == c.prompt for d in gateway.calls) > 1]     # nothing asked twice
