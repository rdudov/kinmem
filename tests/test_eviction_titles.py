"""Only archive blocks the model was shown for naming, even near the index limit."""

import json

import pytest

from kinmem import WRITER, ModelReply
from kinmem.profile_eviction import INDEX_BYTES, TITLE_CHARS, build_blocks, packed, plan_eviction

FILLER = "An earlier conversation about a past event. " * 88   # ~4 KB: one row per block


class Gateway:
    def __init__(self, rank, name):
        self.rank, self.name, self.calls = rank, name, []

    async def complete(self, call):
        self.calls.append(call)
        reply = self.rank if call.purpose == "memory_profile_eviction" else self.name
        return ModelReply(reply(call) if callable(reply) else reply, len(self.calls))


def name_blocks(call):
    """Name every block in the request."""
    blocks = json.loads(call.prompt)["blocks"]
    return json.dumps({"titles": [{"block": b["block"], "title": f"Topic {b['block']} from the model"} for b in blocks]},
                      ensure_ascii=False)


def order_blocks(call):
    ids = [line.split(" ", 1)[0].strip("[]:") for line in call.prompt.splitlines()]
    return json.dumps({"order": ids})


def profile(n=4):
    records = {f"r{i}": {"id": f"r{i}", "subject": f"episode {i}", "field": f"old episode {i}", "value": FILLER,
                         "status": "current", "dates": [f"2026-0{i + 1}-01"], "source_ids": [f"db:{i + 1}"]}
               for i in range(n)}
    return (records, {}, []), (dict(records), {})


def index_with_room(room):
    """Index entries whose packed size leaves `room` bytes under INDEX_BYTES."""
    index, n = [], 0
    while True:
        entry = {"id": f"a-{n:032d}", "title": "é" * 90, "dates": ["2025-01-01"]}
        if len(packed([*index, entry])) > INDEX_BYTES - room:
            break
        index.append(entry)
        n += 1
    gap = INDEX_BYTES - room - len(packed(index))
    for entry in index:
        extra = min(gap, TITLE_CHARS - len(entry["title"]))
        entry["title"] += "x" * extra
        gap -= extra
        if gap == 0:
            break
    assert len(packed(index)) == INDEX_BYTES - room
    return index


async def plan(gateway, index, needed=10**9):
    proposal, original = profile()
    reports = []
    topics, planned = await plan_eviction(gateway, "u", proposal, original, index, needed, 4,
                                          report=lambda **fields: reports.append(fields))
    return topics, planned, reports


@pytest.mark.asyncio
async def test_every_moved_block_is_named_by_the_model():
    gateway = Gateway(order_blocks, name_blocks)
    topics, planned, (report,) = await plan(gateway, [])
    assert topics and all(t["title"].endswith("from the model") for t in topics)
    assert [c.purpose for c in gateway.calls] == ["memory_profile_eviction", "memory_profile_eviction_titles"]
    assert all(c.model_class == WRITER for c in gateway.calls)
    assert report["order"] == "model" and report["titles"] == "model"
    assert report["planned"] == len(topics) and report["titled_by_code"] == 0


@pytest.mark.asyncio
async def test_nearly_full_index_moves_nothing_the_model_did_not_name():
    """The index can fit a short title but has too little space for a full placeholder."""
    gateway = Gateway(order_blocks, name_blocks)
    topics, planned, (report,) = await plan(gateway, index_with_room(150))
    shown = json.loads(gateway.calls[-1].prompt)["blocks"]
    assert shown == []
    assert topics == [] and planned == {}
    assert report["planned"] == 0


@pytest.mark.asyncio
async def test_actual_title_bytes_cannot_overflow_the_archive_index():
    def title(call):
        block, = json.loads(call.prompt)["blocks"]
        return json.dumps({"titles": [{"block": block["block"], "title": chr(0x1F310) * TITLE_CHARS}]})

    gateway = Gateway(order_blocks, title)
    topics, planned, (report,) = await plan(gateway, index_with_room(350))
    assert report["shown"] == 1
    assert not topics and not planned
    assert report["planned"] == 0


@pytest.mark.asyncio
async def test_a_shown_block_the_model_skipped_is_counted_as_code_titled():
    def names_first(call):
        first = json.loads(call.prompt)["blocks"][0]["block"]
        return json.dumps({"titles": [{"block": first, "title": "One topic from the model"}]}, ensure_ascii=False)

    gateway = Gateway(order_blocks, names_first)
    topics, _, (report,) = await plan(gateway, [])
    shown = len(json.loads(gateway.calls[-1].prompt)["blocks"])
    assert len(topics) == shown and topics[0]["title"] == "One topic from the model"
    assert all(t["title"].startswith("Archive:") for t in topics[1:])
    assert report["titles"] == "model"
    assert (report["titled_by_model"], report["titled_by_code"]) == (1, shown - 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "invalid JSON", '{"titles": "x"}'])
async def test_unusable_titles_reply_falls_back_to_code_titles_and_says_so(bad):
    gateway = Gateway(order_blocks, bad)
    topics, _, (report,) = await plan(gateway, [])
    assert topics and all(t["title"].startswith("Archive:") for t in topics)
    assert report["titles"] == "code" and report["titled_by_code"] == len(topics) and report["titled_by_model"] == 0


@pytest.mark.asyncio
async def test_unusable_order_reply_falls_back_to_age_order_and_says_so():
    gateway = Gateway("", name_blocks)
    topics, _, (report,) = await plan(gateway, [])
    assert topics and report["order"] == "code" and report["titles"] == "model"


@pytest.mark.asyncio
async def test_writer_update_that_evicts_reports_who_named_the_topics(tmp_path):
    """Through the synthesizer: the event names the model, the archive carries the model's titles."""
    from kinmem import QueryMemorySynthesizer

    class Small(QueryMemorySynthesizer):   # limits change only by subclassing
        MAX_ACTIVE_STORE_BYTES = 16_000

    (records, _, _), _ = profile()
    records["core"] = {"id": "core", "subject": "Anna", "field": "name", "value": "Anna", "status": "current",
                       "dates": ["2026-01-01"], "source_ids": ["db:90"]}
    path = tmp_path / "store.json"
    path.write_text(json.dumps({"user_name": "Anna", "core_ids": ["core"], "records": list(records.values()),
                                "tracks": []}, ensure_ascii=False))

    def writer(call):
        source = json.loads(call.prompt)["new_messages"][0]["id"]
        return json.dumps({"edits": [{"action": "add_record", "subject": "Anna", "field": "city",
                                      "text": "Lives in Leeds.", "sources": [source]}]}, ensure_ascii=False)

    class Writer(Gateway):
        async def complete(self, call):
            if call.purpose == "memory_profile_update":
                self.calls.append(call)
                return ModelReply(writer(call), len(self.calls))
            return await super().complete(call)

    events = []
    gateway = Writer(order_blocks, name_blocks)
    synth = Small(str(path), gateway, events=lambda *a, **f: events.append((a, f)))
    messages = {"new_messages": [{"id": "db:100", "date": "2026-07-01", "role": "user", "evidence": True,
                                  "reply_to": None, "text": "I live in Leeds."}], "previous_messages": []}
    proposal, payload, entries = await synth._prepare_profile_update("u", "tok", messages, {"db:100": "2026-07-01"})
    assert entries and payload["archive_topics"]
    assert all(t["title"].endswith("from the model") for t in payload["archive_topics"])
    titles_call, = [c for c in gateway.calls if c.purpose == "memory_profile_eviction_titles"]
    assert "Omit the user's own name (Anna)." in titles_call.system_prompt
    (stage, fields), = [(a, f) for a, f in events if a[0] == "memory.eviction"]
    assert stage == ("memory.eviction", "planned")
    assert fields["eviction_order"] == fields["eviction_titles"] == "model"
    assert fields["eviction_titled_by_code"] == 0 and fields["eviction_planned"] >= len(entries)

    # Persist the selected topic, then recover a specific card through a fresh reader.
    with synth._locked_store():
        synth._write_profile_update(proposal, payload, entries)
    key = payload["archive_topics"][0]["id"]
    card = entries[key]["records"][0]
    assert card["id"] not in {row["id"] for row in json.loads(path.read_bytes())["records"]}

    class Reader:
        async def complete(self, call):
            if call.purpose == "memory_query_select":
                return ModelReply(json.dumps({"archive_topic_ids": [key], "record_ids": [], "histories": []}))
            assert call.purpose == "memory_archive_select"
            assert card in json.loads(call.prompt)["records"]
            return ModelReply(json.dumps({"record_ids": [card["id"]], "histories": []}))

    result = await Small(str(path), Reader()).synthesize("Earlier episode?", "u")
    assert result.path == "synthesized" and result.fallback_reason is None
    assert card["field"] in result.context
    assert any(span["source_ids"] == [int(card["source_ids"][0][3:])]
               and card["field"] in result.context[span["start"]:span["end"]] for span in result.provenance)


@pytest.mark.asyncio
@pytest.mark.parametrize("user_name", ["Anna", None])
async def test_a_frequent_partner_keeps_their_name_in_archive_titles(user_name):
    """Only the name the host stored is omitted; frequency in the profile says nothing about identity."""
    records = {f"r{i}": {"id": f"r{i}", "subject": "Maria", "field": f"concert {i}", "value": FILLER,
                         "status": "current", "dates": [f"2026-0{i + 1}-01"], "source_ids": [f"db:{i + 1}"]}
               for i in range(8)}

    def name_after_partner(call):
        blocks = json.loads(call.prompt)["blocks"]
        return json.dumps({"titles": [{"block": b["block"], "title": f"Maria's concert {b['block']}"}
                                      for b in blocks]})

    gateway = Gateway(order_blocks, name_after_partner)
    topics, _ = await plan_eviction(gateway, "u", (records, {}, []), (dict(records), {}), [], 10**9, 4,
                                    user_name=user_name)
    naming, = [c for c in gateway.calls if c.purpose == "memory_profile_eviction_titles"]
    assert "Maria" not in naming.system_prompt
    expected = "Omit the user's own name (Anna)." if user_name else "Omit the user's own name."
    assert expected in naming.system_prompt
    assert topics and all(t["title"].startswith("Maria's concert") for t in topics)


def test_blocks_use_source_ids_and_whole_structured_labels():
    def card(subject, source):
        return {"subject": subject, "source_ids": [f"db:{source}"], "value": "Same body."}

    records = {
        "a": card("River Club", 1),
        "b": card("River School", 2),
        "c": card("Harbor", 1),
        "d": card("Harbor", 90),
    }
    tracks = {"t": {"title": "Project", "aliases": ["river school"],
                    "timeline": [{"source_ids": ["db:3"]}]}}
    blocks = build_blocks(records, tracks)
    topics = [block["topic"] for block in blocks]
    assert len(topics) == 2
    assert {"records": [records[k] for k in ("a", "c", "d")], "tracks": []} in topics
    assert {"records": [records["b"]], "tracks": [tracks["t"]]} in topics
