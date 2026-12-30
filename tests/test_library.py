"""Run the library against a gateway built from its public contract."""

import ast
import hashlib
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

import pytest

import kinmem
from kinmem import (MODEL_CLASSES, READER, SERVICE, STRONG, WRITER, ContextCompressor, MemorySettings, ModelReply,
                              QueryMemoryStores, QueryMemorySynthesizer, WindowSettings)
from kinmem.window import filter_history_by_limits

from conftest import chat_log, profile_store

SRC = Path(kinmem.__file__).parent


class Gateway:
    """A host gateway written from contracts.py only: answers by purpose, records calls."""

    def __init__(self, replies):
        self.replies, self.calls = dict(replies), []

    async def complete(self, call):
        self.calls.append(call)
        reply = self.replies.get(call.purpose, "")
        return ModelReply(reply() if callable(reply) else reply, len(self.calls))


def store(**extra):
    return profile_store({
        "core_ids": ["core"],
        "records": [
            {"id": "core", "subject": "Anna", "field": "name", "value": "Anna", "status": "current",
             "dates": ["2026-01-01"], "source_ids": ["db:1"]},
            {"id": "r2", "subject": "Anna", "field": "cat", "value": "cat called Basil", "status": "current",
             "dates": ["2026-01-02"], "source_ids": ["db:2"]},
        ],
        "tracks": [{"id": "t1", "title": "Boat repairs", "state": "active", "aliases": [], "timeline": [
            {"id": "t1-e1", "date": "2026-01-03", "event": "Bought paint.", "source_ids": ["db:3"]}]}],
        **extra,
    })


def test_no_host_imports_and_no_environment_reads():
    for path in SRC.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                if isinstance(node, ast.ImportFrom) and node.level:
                    continue
                assert all(n.split(".")[0] in sys.stdlib_module_names | {"kinmem"} for n in names), path.name
            if isinstance(node, ast.Attribute) and node.attr in {"getenv", "environ"}:
                pytest.fail(f"{path.name} reads the environment")
            if isinstance(node, ast.ImportFrom) and node.level and (node.module or "").startswith("providers"):
                pytest.fail(f"{path.name} imports the optional providers package")


def test_importing_the_core_loads_no_provider_code_or_http_client():
    import subprocess
    code = "import kinmem, sys; print(sorted(m for m in sys.modules if m.startswith(('kinmem.providers', 'aiohttp'))))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_only_the_provider_factory_reads_the_environment():
    readers = set()
    for path in (SRC / "providers").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(isinstance(node, ast.Attribute) and node.attr in {"getenv", "environ"} for node in ast.walk(tree)):
            readers.add(path.name)
    assert readers == {"gateway.py"}


@pytest.mark.asyncio
async def test_reader_with_the_contract_gateway():
    selection = json.dumps({"record_ids": ["r2"], "histories": [{"track_id": "t1", "event_ids": ["t1-e1"]}]})
    gateway = Gateway({"memory_query_select": selection, "memory_raw_compact": "The cat was ill (db:7)."})
    events = []
    synth = QueryMemorySynthesizer(store(), "u", gateway,
                                   today=lambda: date(2030, 5, 6), events=lambda *a, **k: events.append(a))
    hit = {"id": 7, "timestamp": "2026-01-05T10:00:00", "role": "user", "content": "the cat was ill",
           "full_content": "the cat was ill for a week"}
    result = await synth.synthesize("How is the cat?", "u", raw_fragments=[hit], recent_fragments=[])
    assert result.path == "synthesized" and result.fallback_reason is None
    assert "cat called Basil" in result.context and "Bought paint." in result.context and "(db:7)" in result.context
    select, raw = gateway.calls
    assert (select.model_class, raw.model_class) == (SERVICE, READER)
    assert "Today is 2030-05-06." in select.system_prompt
    assert raw.max_tokens == 5_096 and select.json_schema is not None and raw.json_schema is None
    assert raw.system_prompt == QueryMemorySynthesizer.RAW_HISTORY_SELECTION_PROMPT
    assert [e[0] for e in events] == ["memory.raw_input", "memory.synthesis"]
    assert {7} <= {i for span in result.provenance for i in span["source_ids"]}


@pytest.mark.asyncio
async def test_reader_keeps_whole_rows_and_provenance_near_context_limit():
    events = [
        {"id": f"event-{number}", "date": "2026-03-01",
         "event": f"Beginning of event {number}. " + "Detail. " * 120 + f" End {number}.",
         "source_ids": [f"db:{number + 10}"]}
        for number in range(8)
    ]
    backing = store(tracks=[{"id": "story", "title": "Long observations", "state": "active", "timeline": events}])
    selection = {"record_ids": ["r2"],
                 "histories": [{"track_id": "story", "event_ids": [row["id"] for row in events]}]}
    synth = QueryMemorySynthesizer(backing, "u", Gateway({"memory_query_select": json.dumps(selection)}))
    result = await synth.synthesize("What happened?", "u")

    assert result.path == "synthesized" and not result.fallback_reason
    assert "cat called Basil" in result.context
    assert len(result.context) <= synth.MAX_CONTEXT_CHARS
    included = [row for row in events if row["event"] in result.context]
    assert 0 < len(included) < len(events)
    assert result.context.count("Beginning of event") == len(included)
    event_sources = {source for span in result.provenance for source in span["source_ids"] if source >= 10}
    assert event_sources == {int(row["source_ids"][0][3:]) for row in included}


@pytest.mark.asyncio
async def test_reader_failures_follow_the_table():
    synth = QueryMemorySynthesizer(store(), "u", Gateway({}))
    assert (await synth.synthesize("?", "u")).path == "raw"       # empty selector reply
    gateway = Gateway({"memory_query_select": '{"record_ids":[],"histories":[]}', "memory_raw_compact": ""})
    synth = QueryMemorySynthesizer(store(), "u", gateway)
    hit = {"id": 7, "timestamp": "2026-01-05", "role": "user", "content": "x", "full_content": "x"}
    result = await synth.synthesize("?", "u", raw_fragments=[hit], recent_fragments=[])
    assert result.fallback_reason == "raw_compaction:ValueError"
    assert gateway.calls[-1].model_class == READER


@pytest.mark.asyncio
@pytest.mark.parametrize("select", [True, False])
async def test_writer_with_and_without_row_selection(select):
    def writer_reply():
        request = json.loads(gateway.calls[-1].prompt)
        assert list(request)[0] == "memory_store"          # the profile first: shared cache prefix
        handle = next(t["id"] for t in request["memory_store"]["tracks"] if t["title"] == "Boat repairs")
        source = request["new_messages"][0]["id"]
        return json.dumps({"edits": [{"action": "append_event", "target": handle, "text": "Painted the boat.",
                                      "sources": [source]}]}, ensure_ascii=False)

    gateway = Gateway({"memory_profile_select": '{"rows": ["T1"]}', "memory_profile_update": writer_reply})
    log = chat_log()
    log.profiles.create_profile("u", store().load_profile("u")[0])
    source = log.append("u", "user", "Painted the boat.", timestamp="2026-02-01")
    log.save_l1_batch("u", "Boat maintenance", [source], None, False, update_memory=True, previous_originals=[])
    synth = QueryMemorySynthesizer(log.profiles, "u", gateway, settings=MemorySettings(profile_row_selection=select))
    result = await synth.drain_query_memory("u", log)
    payload, _ = log.profiles.load_profile("u")
    assert result.outcomes[0].status == "written"
    track, = [t for t in payload["tracks"] if t["id"] == "t1"]
    assert track["timeline"][-1]["event"] == "Painted the boat."
    assert [c.purpose for c in gateway.calls] == (["memory_profile_select"] if select else []) + ["memory_profile_update"]
    assert all(c.model_class == WRITER for c in gateway.calls)
    writer = gateway.calls[-1]
    assert (writer.max_tokens, writer.timeout, writer.temperature, writer.json_schema) == (12_000, 120, 0.0, None)
    assert payload.get("archive_topics", []) == []
    log.db.close()


def test_stores_keep_users_apart():
    stores = QueryMemoryStores(Gateway({}), store())
    assert stores.for_user("u") is not None and stores.for_user("b") is None
    assert stores.for_user("u").settings == MemorySettings()


@pytest.mark.asyncio
async def test_l1_goes_through_the_gateway():
    class Log:
        assistant_id = "a"

        def __init__(self):
            self.saved = []

        def save_l1_batch(self, user_id, content, new, latest, extend, *, update_memory, previous_originals):
            self.saved.append((content, [m["id"] for m in new], update_memory))
            return 1

    gateway, log = Gateway({"context_compression_l1": " [01.02] — conversation "}), Log()
    compressor = ContextCompressor(log, gateway, "a")
    rows = [{"id": 5, "role": "user", "content": "hello", "timestamp": "2026-02-01T10:00:00"}]
    assert await compressor._create_level1_aggregate("u", rows, None) == 1
    call, = gateway.calls
    assert (call.model_class, call.max_tokens, call.temperature, call.json_schema) == (WRITER, 6096, None, None)
    assert log.saved == [("[01.02] — conversation", [5], False)]


def test_the_default_configuration_is_the_measured_route():
    """docs/MODELS.md "What the defaults already fix": no switch is needed to get it."""
    assert MODEL_CLASSES == {SERVICE, WRITER, READER, STRONG}
    assert asdict(MemorySettings()) == {"raw_history_input_tokens": 100_000, "profile_row_selection": False,
                                         "max_failures": 3}


@pytest.mark.asyncio
async def test_prepare_context_returns_the_host_window_unchanged():
    """The host formats its own messages; ContextSource has no private hook."""
    from kinmem.contracts import ContextSource

    methods = [name for name, value in vars(ContextSource).items() if callable(value) and not name.startswith("__")]
    assert methods and not [name for name in methods if name.startswith("_")]
    text = "hello"
    source = {"id": 1, "user_id": "u", "assistant_id": "a", "sha256": hashlib.sha256(text.encode()).hexdigest()}
    row = {"role": "user", "content": text, "_memory_source": source}

    class Source:
        def get_conversation_history(self, user_id, *, before_message=None):
            return [row]

        def context_window(self, user_id, current_message, history):
            return history, "summary"

    class Log:
        def get_messages_without_aggregate(self, user_id):
            return []

    visible, summary = await ContextCompressor(Log(), Gateway({}), "a").prepare_context("u", Source(), "next")
    assert visible == [row] and visible[0] is row and summary == "summary"


def test_window_policy_takes_the_limits_from_the_host():
    history = []
    for n in range(20):
        history += [{"role": "user", "content": "u" * 100}, {"role": "assistant", "content": "a" * 100}]
    settings = WindowSettings(min_pairs=2, max_pairs=3, max_chars=10_000)
    kept = filter_history_by_limits(history, min_pairs=settings.min_pairs, max_pairs=settings.max_pairs,
                                    max_chars=settings.max_chars)
    assert len(kept) == 6
    assert len(filter_history_by_limits(history, 250, min_pairs=1, max_pairs=15, max_chars=0)) == 2


def test_fallback_retrieval_handles_unicode_and_ignores_assistant_text():
    from kinmem.profile_rows import keyword_rows

    token = "".join(map(chr, range(0x0430, 0x0435)))
    messages = {"new_messages": [
        {"role": "user", "text": token.upper()},
        {"role": "assistant", "text": "Unrelated"},
    ]}
    records = {"a": {"value": token}, "b": {"value": "Unrelated"}}
    assert keyword_rows(messages, records, {}, []) == ["a"]


def test_writer_rejects_reserved_boundaries():
    from kinmem.profile_updates import apply_edits
    from kinmem.text import MEMORY_END, MEMORY_START

    for boundary in (MEMORY_START, MEMORY_END):
        edit = {"action": "add_record", "subject": "User", "field": "note",
                "text": f"prefix {boundary} suffix", "sources": ["db:1"]}
        with pytest.raises(ValueError, match="reserved_boundary"):
            apply_edits({"edits": [edit]}, {"core": {}}, {}, ["core"], {"db:1": "2026-03-01"}, 200)


def test_writer_preserves_complete_unicode_sources_within_byte_budget():
    from kinmem.profile_updates import update_input

    text = chr(0x1F310) * 4_000
    row = {"role": "user", "timestamp": "2026-02-01", "memory_context_only": False, "reply_to": None}
    messages, evidence = update_input([{**row, "id": 1, "content": text}, {**row, "id": 2, "content": text + "!"}])
    assert evidence == {"db:1": "2026-02-01"}
    assert messages["new_messages"][0]["text"] == text
    assert not messages["new_messages"][1]["evidence"]


def test_attachment_markers_alone_are_never_evidence():
    from kinmem.profile_updates import update_input

    block = "[FILE CONTENT note.txt]\nprivate data\n[END FILE note.txt]"
    row = {"role": "user", "timestamp": "2026-02-01", "memory_context_only": False, "reply_to": None}
    messages, evidence = update_input([
        {**row, "id": 1, "content": f"{block}\n{block}"},
        {**row, "id": 2, "content": f"My note\n{block}"},
        {**row, "id": 3, "content": "My note\n[FILE CONTENT note.txt]\nprivate data"},
    ])
    assert evidence == {"db:2": "2026-02-01"}
    assert "private data" not in json.dumps(messages)
    assert "My note" in messages["new_messages"][1]["text"]
