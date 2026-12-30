"""Exercise amendments through the same writer and SQLite path as other edits."""

import json
import sqlite3
from contextlib import closing

import pytest

from kinmem import MemorySettings, ModelReply, QueryMemoryStores, QueryMemorySynthesizer
from kinmem.profile_rows import EVENTS_SHOWN, _near

from conftest import chat_log


ORIGINAL = "The field station recorded " + "é" * 166
ADDITION = " A second reading confirmed " + "x" * 68
DATE = "2026-03-01"
BEFORE = {
    "id": "survey-first",
    "date": "2026-02-01",
    "event": ORIGINAL,
    "source_ids": ["db:10", "db:11"],
}


class Writer:
    def __init__(self, build_edits):
        self.build_edits = build_edits
        self.calls = []

    async def complete(self, call):
        self.calls.append(call.purpose)
        if call.purpose == "memory_profile_select":
            return ModelReply('{"rows":[]}')
        assert call.purpose == "memory_profile_update"
        request = json.loads(call.prompt)
        return ModelReply(json.dumps({"edits": self.build_edits(request)}))


def prepared_log(path=":memory:", *, timeline=(BEFORE,), records=(), extra_tracks=(), row_handles=None):
    log = chat_log(path)
    record = {
        "id": "intro", "subject": "Observer", "field": "Name", "value": "Survey volunteer",
        "status": "current", "dates": ["2026-01-01"], "source_ids": ["db:9"],
    }
    log.profiles.create_profile("u", {
        "records": [record, *records], "core_ids": ["intro"],
        "tracks": [{"id": "survey", "title": "Field survey", "state": "active", "timeline": list(timeline)},
                   *extra_tracks],
        "row_handles": row_handles or {},
    })
    for text in ("A confirmed reading", "A supporting field note"):
        log.append("u", "user", text, timestamp=DATE)
    log.save_l1_batch("u", "Survey notes", log.get_messages_without_aggregate("u"),
                      None, False, update_memory=True, previous_originals=[])
    return log


def amendment(request, *, value=ORIGINAL + ADDITION):
    event = request["memory_store"]["tracks"][0]["rows"][0]
    return {
        "action": "edit_record", "target": event[0], "text": value,
        "sources": [message["id"] for message in request["new_messages"]],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("corrected_on", [None, "2026-02-12"])
async def test_exact_shown_event_addendum_survives_reopen(tmp_path, corrected_on):
    assert (len(ORIGINAL), len(ORIGINAL + ADDITION)) == (193, 289)
    initial = BEFORE if corrected_on is None else {**BEFORE, "corrected_on": corrected_on}
    path = tmp_path / "events.sqlite"
    log = prepared_log(path, timeline=[initial])
    prior, version = log.profiles.load_profile("u")
    writer = Writer(lambda request: [amendment(request)])
    store = QueryMemoryStores(writer, log.profiles).for_user("u")
    result = await store.drain_query_memory("u", log)
    assert [(item.status, item.reason) for item in result.outcomes] == [("written", None)]
    log.db.close()

    log = chat_log(path)
    try:
        payload, current_version = log.profiles.load_profile("u")
        assert current_version != version
        assert payload["records"] == prior["records"]
        assert payload["tracks"][0]["timeline"] == [{
            **initial, "event": ORIGINAL + ADDITION, "source_ids": ["db:10", "db:11", "db:1", "db:2"],
        }]
        fresh = QueryMemoryStores(writer, log.profiles).for_user("u")
        assert fresh.tracks["survey"]["timeline"] == payload["tracks"][0]["timeline"]
        assert (await fresh.drain_query_memory("u", log)).outcomes == ()
        assert writer.calls == ["memory_profile_update"]
    finally:
        log.db.close()


def edit_card(request):
    return {
        "action": "edit_record", "target": request["memory_store"]["records"][0][0],
        "text": "Survey volunteer and note keeper",
        "sources": [request["new_messages"][0]["id"]],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("length", "reason"), [(500, None), (501, "text")])
async def test_exact_addendum_character_limit(length, reason):
    log = prepared_log()
    with closing(log.db):
        prior = log.profiles.load_profile("u")
        value = ORIGINAL + " " + "é" * (length - len(ORIGINAL) - 1)
        writer = Writer(lambda request: [amendment(request, value=value)])
        result = await QueryMemoryStores(writer, log.profiles).for_user("u").drain_query_memory("u", log)
        if reason:
            assert result.outcomes[0].reason == f"invalid_edit:{reason}"
            assert log.profiles.load_profile("u") == prior
        else:
            assert result.outcomes[0].status == "written"
            assert log.profiles.load_profile("u")[0]["tracks"][0]["timeline"][0]["event"] == value


@pytest.mark.asyncio
@pytest.mark.parametrize(("case", "reason"), [
    ("unknown", "unknown_record"),
    ("raw_id", "unknown_record"),
    ("one_letter_off", "unknown_record"),
    ("unknown_source", "source"),
    ("wrong_operation", "unknown_record"),
    ("changed_prefix", "text"),
    ("whitespace_suffix", "text"),
    ("duplicate_target", "target"),
    ("removal", "removal_without_correction"),
    ("overlong_new_event", "text"),
    ("unknown_operation_after_addendum", "operation"),
])
async def test_bad_plan_never_publishes_any_edit(case, reason):
    def plan(request):
        edit = amendment(request)
        edits = [edit_card(request), edit]
        if case == "unknown":
            edit["target"] = "missing-target"
        elif case == "raw_id":
            edit["target"] = BEFORE["id"]
        elif case == "one_letter_off":
            edit["target"] = next(alias for alias in _near(edit["target"]) if alias != edit["target"])
        elif case == "unknown_source":
            edit["sources"] = ["no-such-source"]
        elif case == "wrong_operation":
            edit["action"] = "change_record"
        elif case == "changed_prefix":
            edit["text"] = "X" + edit["text"][1:]
        elif case == "whitespace_suffix":
            edit["text"] = ORIGINAL + " \n"
        elif case == "duplicate_target":
            edits.append({**edit, "action": "correct_event", "text": "A verified correction"})
        elif case == "removal":
            edits.append({"action": "remove_event", "target": request["memory_store"]["tracks"][0]["rows"][1][0],
                          "sources": edit["sources"]})
        elif case == "overlong_new_event":
            edits.append({"action": "append_event", "target": request["memory_store"]["tracks"][0]["id"],
                          "text": "A" * 251, "sources": edit["sources"]})
        else:
            edits.append({**edit, "action": "drop_history"})
        return edits

    log = prepared_log(timeline=[BEFORE, {**BEFORE, "id": "survey-later"}])
    with closing(log.db):
        prior = log.profiles.load_profile("u")
        writer = Writer(plan)
        result = await QueryMemoryStores(writer, log.profiles).for_user("u").drain_query_memory("u", log)
        assert [(item.status, item.reason) for item in result.outcomes] == [("deferred", f"invalid_edit:{reason}")]
        assert result.queue.pending == 1
        assert log.profiles.load_profile("u") == prior
        assert writer.calls == ["memory_profile_update"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("case", "reason"), [
    ("hidden", "unknown_record"),
    ("duplicate_event_id", "target"),
    ("hidden_duplicate_event_id", "target"),
    ("card_id_collision", "target"),
    ("shown_handle_collision", "target"),
])
async def test_event_reference_requires_unambiguous_visibility(case, reason):
    neighbors = [{**BEFORE, "id": f"survey-{index}", "event": "A later reading"}
                 for index in range(EVENTS_SHOWN)]
    collision = {
        "id": BEFORE["id"], "subject": "Observer", "field": "Role", "value": "Survey volunteer",
        "status": "current", "dates": [DATE], "source_ids": ["db:9"],
    }
    timeline = [BEFORE]
    if case == "duplicate_event_id":
        timeline.append({**BEFORE, "event": "A different reading"})
    if case in {"hidden", "hidden_duplicate_event_id"}:
        timeline.extend(neighbors)
    if case == "hidden_duplicate_event_id":
        timeline.append(BEFORE)
    log = prepared_log(
        timeline=timeline, records=[collision] if case == "card_id_collision" else [],
        row_handles={"intro": "babab", BEFORE["id"]: "babab"} if case == "shown_handle_collision" else None,
    )

    def plan(request):
        rows = request["memory_store"]["tracks"][0]["rows"]
        if case == "hidden":
            assert len(rows) == EVENTS_SHOWN and all(row[2] != ORIGINAL for row in rows)
            return [{**amendment(request), "target": BEFORE["id"]}]
        if case == "hidden_duplicate_event_id":
            assert sum(row[2] == ORIGINAL for row in rows) == 1
            return [{**amendment(request), "target": rows[-1][0]}]
        return [amendment(request)]

    with closing(log.db):
        prior = log.profiles.load_profile("u")
        writer = Writer(plan)
        store = QueryMemoryStores(writer, log.profiles, settings=MemorySettings(
            profile_row_selection=case in {"hidden", "hidden_duplicate_event_id"},
        )).for_user("u")
        result = await store.drain_query_memory("u", log)
        assert result.outcomes[0].reason == f"invalid_edit:{reason}"
        assert log.profiles.load_profile("u") == prior


@pytest.mark.asyncio
async def test_existing_card_and_correction_operations_still_write():
    def plan(request):
        correction = {**amendment(request), "action": "correct_event", "text": "The reading was corrected"}
        return [edit_card(request), correction]

    log = prepared_log()
    with closing(log.db):
        writer = Writer(plan)
        result = await QueryMemoryStores(writer, log.profiles).for_user("u").drain_query_memory("u", log)
        assert result.outcomes[0].status == "written"
        payload = log.profiles.load_profile("u")[0]
        assert payload["records"][0]["value"] == "Survey volunteer and note keeper"
        assert payload["records"][0]["source_ids"] == ["db:9", "db:1"]
        assert "corrected_on" not in payload["records"][0]
        assert payload["tracks"][0]["timeline"] == [{
            **BEFORE, "event": "The reading was corrected", "corrected_on": DATE,
            "source_ids": ["db:10", "db:11", "db:1", "db:2"],
        }]


@pytest.mark.asyncio
async def test_addendum_and_queue_acknowledgment_roll_back_together():
    log = prepared_log()
    with closing(log.db):
        prior = log.profiles.load_profile("u")
        writer = Writer(lambda request: [edit_card(request), amendment(request)])
        store = QueryMemoryStores(writer, log.profiles).for_user("u")
        finish = log.finish_query_memory_batch

        def interrupt(user, batch, rows, publish, **options):
            def interrupted_publish():
                publish()
                applied = log.profiles.load_profile("u")[0]
                assert applied["tracks"][0]["timeline"][0]["event"] == ORIGINAL + ADDITION
                raise sqlite3.OperationalError("Simulated interruption before acknowledgment")
            return finish(user, batch, rows, interrupted_publish, **options)

        log.finish_query_memory_batch = interrupt
        with pytest.raises(sqlite3.OperationalError, match="Simulated interruption"):
            await store.drain_query_memory("u", log)
        assert store.query_memory_queue("u", log).pending == 1
        assert log.profiles.load_profile("u") == prior
        log.finish_query_memory_batch = finish
        assert (await store.drain_query_memory("u", log)).outcomes[0].status == "written"
        assert not (await store.drain_query_memory("u", log)).outcomes
        assert writer.calls == ["memory_profile_update"] * 2


@pytest.mark.asyncio
async def test_addendum_obeys_active_profile_byte_budget():
    log = prepared_log()
    with closing(log.db):
        profile, version = log.profiles.load_profile("u")
        limit = QueryMemorySynthesizer.MAX_ACTIVE_STORE_BYTES
        writer = Writer(lambda request: [amendment(request)])
        stores = QueryMemoryStores(writer, log.profiles)
        store = stores.for_user("u")
        profile["records"][0]["value"] += "x" * (limit - store._active_bytes(profile) - 20)
        log.profiles.save_profile("u", profile, version)
        prior = log.profiles.load_profile("u")
        assert store._active_bytes(profile) == limit - 20
        result = await store.drain_query_memory("u", log)
        assert result.outcomes[0].reason == "profile_capacity"
        assert result.queue.pending == 1
        assert log.profiles.load_profile("u") == prior
