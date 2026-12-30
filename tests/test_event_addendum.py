"""Structured additions through the public writer and SQLite transaction."""

import json
import sqlite3
from contextlib import closing

import pytest

from kinmem import MemorySettings, ModelReply, QueryMemoryStores, QueryMemorySynthesizer
from kinmem.profile_eviction import topic_id
from kinmem.profile_rows import EVENTS_SHOWN

from conftest import chat_log


EARLIER = "The Saturday survey starts at the north gate."
DETAIL = " The survey team will bring its own radios."
OTHER_EVENT = "The same team will hold a training session at the north gate on Monday."
DATE = "2026-03-01"


class Writer:
    def __init__(self, build_edits, *, verified=False):
        self.build_edits = build_edits
        self.verified = verified
        self.calls = []

    async def complete(self, call):
        self.calls.append(call.purpose)
        if call.purpose == "memory_profile_select":
            return ModelReply('{"rows":[]}')
        assert call.purpose == "memory_profile_update"
        request = json.loads(call.prompt)
        content = json.dumps({"edits": self.build_edits(request)})
        return ModelReply(content, verified_profile_write=True) if self.verified else ModelReply(content)


def source(row):
    return f"db:{row['id']}"


def seed(log, user="u", *, corrected=False, timeline=None):
    intro = log.append(user, "user", "I am a survey volunteer.", timestamp="2026-01-01")
    original = log.append(user, "user", EARLIER, timestamp="2026-02-01")
    event = {"id": "survey-first", "date": "2026-02-01", "event": EARLIER, "source_ids": [source(original)]}
    if corrected:
        event["corrected_on"] = "2026-02-12"
    log.profiles.create_profile(user, {
        "core_ids": ["intro"],
        "records": [{"id": "intro", "subject": "Observer", "field": "Role", "value": intro["content"],
                     "status": "current", "dates": ["2026-01-01"], "source_ids": [source(intro)]}],
        "tracks": [{"id": "survey", "title": "Field survey", "state": "active",
                    "timeline": [event, *(timeline(event) if timeline else [])]}],
    })
    return event, original


def enqueue(log, user="u", *texts):
    rows = [log.append(user, "user", text, timestamp=DATE) for text in texts]
    log.save_l1_batch(user, "Field notes", rows, None, False, update_memory=True, previous_originals=[])
    return rows


def addition(request, text=EARLIER + DETAIL):
    return {"action": "edit_record", "target": request["memory_store"]["tracks"][0]["rows"][0][0],
            "text": text, "sources": [request["new_messages"][0]["id"]]}


@pytest.mark.parametrize("corrected", [False, True])
async def test_one_event_gets_details_and_a_distinct_event_keeps_its_own_row(tmp_path, corrected):
    def plan(request):
        return [addition(request), {"action": "append_event", "target": request["memory_store"]["tracks"][0]["id"],
                                    "text": OTHER_EVENT, "sources": [request["new_messages"][1]["id"]]}]

    path = tmp_path / "events.sqlite"
    writer = Writer(plan)
    log = chat_log(path)
    with closing(log.db):
        event, original = seed(log, corrected=corrected)
        seed(log, "other")
        other = log.profiles.load_profile("other")
        detail, training = enqueue(log, "u", DETAIL.strip(), OTHER_EVENT)
        other_original, = enqueue(log, "other", "My survey will use a different gate.")
        profile = QueryMemoryStores(writer, log.profiles).for_user("u")
        with pytest.raises(PermissionError):
            await profile.drain_query_memory("other", log)
        assert await profile.update_from_compression("u", log) is None

    log = chat_log(path)
    with closing(log.db):
        payload, version = log.profiles.load_profile("u")
        extended, separate = payload["tracks"][0]["timeline"]
        assert extended == {**event, "event": EARLIER + DETAIL, "source_ids": [source(original), source(detail)]}
        assert separate == {"id": f"survey-e{training['id']}-2", "date": DATE,
                            "event": OTHER_EVENT, "source_ids": [source(training)]}
        assert log.profiles.load_profile("other") == other
        assert log.query_memory_queue("other").pending == 1
        ids = [row["id"] for row in (original, detail, training)]
        assert [row["content"] for row in log.get_messages_by_ids("u", ids)] == [
            EARLIER, DETAIL.strip(), OTHER_EVENT,
        ]
        assert not log.get_messages_by_ids("u", [other_original["id"]])
        fresh = QueryMemoryStores(writer, log.profiles).for_user("u")
        assert (await fresh.drain_query_memory("u", log)).outcomes == ()
        assert log.profiles.load_profile("u") == (payload, version)
        assert writer.calls == ["memory_profile_update"]


@pytest.mark.parametrize(("problem", "reason"), [
    ("raw", "unknown_record"), ("typo", "unknown_record"), ("foreign", "source"),
    ("source_typo", "source"), ("conflict", "target"), ("rewrite", "text"),
    ("no_addition", "text"), ("hidden", "unknown_record"), ("duplicate_id", "target"),
])
async def test_invalid_addendum_leaves_the_whole_plan_unpublished(problem, reason):
    def neighbors(event):
        if problem == "hidden":
            return [{**event, "id": f"survey-{n}", "event": "A later reading"} for n in range(EVENTS_SHOWN)]
        if problem == "duplicate_id":
            return [{**event, "event": "A distinct event"}]
        return []

    log = chat_log()
    with closing(log.db):
        event, _ = seed(log, timeline=neighbors)
        foreign = log.append("other", "user", "Another person's field note.", timestamp=DATE)
        enqueue(log, "u", DETAIL.strip())
        prior = log.profiles.load_profile("u")

        def typo(handle):
            return ("b" if handle[0] != "b" else "d") + handle[1:]

        def plan(request):
            edit = addition(request)
            companion_edit = {"action": "edit_record", "target": request["memory_store"]["records"][0][0],
                              "text": "Updated role", "sources": list(edit["sources"])}
            if problem in {"raw", "hidden"}:
                edit["target"] = event["id"]
            elif problem == "typo":
                edit["target"] = typo(edit["target"])
            elif problem == "foreign":
                edit["sources"] = [source(foreign)]
            elif problem == "source_typo":
                edit["sources"] = [typo(edit["sources"][0])]
            elif problem == "conflict":
                return [companion_edit, edit, {**edit, "action": "correct_event"}]
            elif problem == "rewrite":
                edit["text"] = OTHER_EVENT
            elif problem == "no_addition":
                edit["text"] = EARLIER + "  "
            return [companion_edit, edit]

        writer = Writer(plan)
        handle = QueryMemoryStores(writer, log.profiles, settings=MemorySettings(
            profile_row_selection=problem == "hidden",
        )).for_user("u")
        result = await handle.drain_query_memory("u", log)
        assert [(item.status, item.reason) for item in result.outcomes] == [("deferred", f"invalid_edit:{reason}")]
        assert result.queue.pending == 1
        assert log.profiles.load_profile("u") == prior


@pytest.mark.parametrize(("length", "verified", "reason"), [
    (500, False, None), (501, False, "text"), (900, True, None), (2100, True, "text_not_readable"),
])
async def test_addendum_respects_writer_and_reader_budgets(length, verified, reason):
    log = chat_log()
    with closing(log.db):
        event, original = seed(log, corrected=True)
        detail, = enqueue(log, "u", DETAIL.strip())
        prior = log.profiles.load_profile("u")
        value = EARLIER + " " + "é" * (length - len(EARLIER) - 1)
        writer = Writer(lambda request: [addition(request, value)], verified=verified)
        result = await QueryMemoryStores(writer, log.profiles).for_user("u").drain_query_memory("u", log)
        if reason:
            assert (result.outcomes[0].reason, result.queue.pending) == (f"invalid_edit:{reason}", 1)
            assert log.profiles.load_profile("u") == prior
        else:
            assert result.outcomes[0].status == "written"
            assert log.profiles.load_profile("u")[0]["tracks"][0]["timeline"] == [
                {**event, "event": value, "source_ids": [source(original), source(detail)]},
            ]

            class Reader:
                async def complete(self, call):
                    assert call.purpose == "memory_query_select"
                    return ModelReply('{"histories":[{"track_id":"survey","event_ids":["survey-first"]}]}')

            read = await QueryMemorySynthesizer(log.profiles, "u", Reader()).synthesize("What happened?", "u")
            assert read.path == "synthesized" and read.context.count(value) == 1
            assert any(value in read.context[span["start"]:span["end"]] and
                       span["source_ids"] == [original["id"], detail["id"]] for span in read.provenance)
        assert writer.calls == ["memory_profile_update"]


@pytest.mark.parametrize(("case", "reason"), [
    ("capacity", "profile_capacity"), ("inexact_plan", "invalid_edit:unconfirmed_reference"),
])
async def test_verified_oversized_plan_has_no_alternate_write_path(case, reason):
    def plan(request):
        edit = addition(request, EARLIER + " ó" * 280)
        if case == "inexact_plan":
            return [edit, {"action": "edit_record", "target": "intro", "text": "Updated role",
                           "sources": edit["sources"]}]
        return [edit]

    log = chat_log()
    with closing(log.db):
        seed(log)
        enqueue(log, "u", DETAIL.strip())
        writer = Writer(plan, verified=True)
        handle = QueryMemoryStores(writer, log.profiles).for_user("u")
        if case == "capacity":
            payload, version = log.profiles.load_profile("u")
            spare = handle.MAX_ACTIVE_STORE_BYTES - handle._active_bytes(payload) - 100
            payload["records"][0]["value"] += "x" * spare
            log.profiles.save_profile("u", payload, version)
        before = log.profiles.load_profile("u")
        result = await handle.drain_query_memory("u", log)
        assert (result.outcomes[0].reason, result.queue.pending) == (reason, 1)
        assert log.profiles.load_profile("u") == before
        assert writer.calls == ["memory_profile_update"]


async def test_addendum_restores_selected_archived_event_with_original_provenance():
    log = chat_log()
    with closing(log.db):
        event, original = seed(log)
        detail, = enqueue(log, "u", DETAIL.strip())
        payload, version = log.profiles.load_profile("u")
        topic = {"records": [], "tracks": payload.pop("tracks")}
        key = topic_id(topic)
        payload["archive_topics"] = [{"id": key, "title": "Field survey", "dates": [event["date"]]}]
        log.profiles.save_profile("u", payload, version, topics={key: topic})

        class Gateway(Writer):
            async def complete(self, call):
                if call.purpose == "memory_archive_lookup":
                    self.calls.append(call.purpose)
                    return ModelReply(json.dumps({"archive_topic_ids": [key]}))
                return await super().complete(call)

        writer = Gateway(lambda request: [addition(request)])
        result = await QueryMemoryStores(writer, log.profiles).for_user("u").drain_query_memory("u", log)
        updated, _ = log.profiles.load_profile("u")
        assert result.outcomes[0].status == "written"
        assert updated["archive_topics"] == []
        assert updated["tracks"][0]["timeline"] == [
            {**event, "event": EARLIER + DETAIL, "source_ids": [source(original), source(detail)]},
        ]
        assert log.profiles.load_topics("u", [key]) == {key: topic}
        assert writer.calls == ["memory_archive_lookup", "memory_profile_update"]


async def test_addendum_and_queue_acknowledgment_recover_together(tmp_path):
    path = tmp_path / "transaction.sqlite"
    writer = Writer(lambda request: [addition(request)])
    log = chat_log(path)
    with closing(log.db):
        event, original = seed(log)
        detail, = enqueue(log, "u", DETAIL.strip())
        before = log.profiles.load_profile("u")
        finish = log.finish_query_memory_batch

        def interrupt(user, batch, rows, publish, **options):
            def interrupted_publish():
                publish()
                applied = log.profiles.load_profile("u")[0]
                assert applied["tracks"][0]["timeline"][0]["event"] == EARLIER + DETAIL
                raise sqlite3.OperationalError("Simulated interruption before acknowledgment")
            return finish(user, batch, rows, interrupted_publish, **options)

        log.finish_query_memory_batch = interrupt
        handle = QueryMemoryStores(writer, log.profiles).for_user("u")
        with pytest.raises(sqlite3.OperationalError, match="Simulated interruption"):
            await handle.drain_query_memory("u", log)

    log = chat_log(path)
    with closing(log.db):
        assert log.profiles.load_profile("u") == before
        handle = QueryMemoryStores(writer, log.profiles).for_user("u")
        assert handle.query_memory_queue("u", log).pending == 1
        applied = await handle.drain_query_memory("u", log)
        assert [(item.status, item.failures) for item in applied.outcomes] == [("written", 0)]
        assert not (await handle.drain_query_memory("u", log)).outcomes
        assert log.profiles.load_profile("u")[0]["tracks"][0]["timeline"] == [
            {**event, "event": EARLIER + DETAIL, "source_ids": [source(original), source(detail)]},
        ]
        assert writer.calls == ["memory_profile_update"] * 2
