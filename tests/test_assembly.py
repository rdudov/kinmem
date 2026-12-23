"""The reply context: window, summaries, the built-in search of the user's own log, the memory block."""

import hashlib
import json
import sqlite3
from datetime import date

import pytest

from kinmem import (SERVICE, ContextAssembler, ContextCompressor, ContextSettings, ModelReply, QueryMemoryStores,
                    SQLiteConversationLog, SQLiteProfileStore)
from kinmem.search import KEYWORDS_SCHEMA, search_phrases
from kinmem.text import FILE_START

PROFILE = {"core_ids": ["name"], "records": [
    {"id": "name", "subject": "User", "field": "name", "value": "Sam", "status": "current",
     "dates": ["2026-01-01"], "source_ids": ["db:1"]}]}


class Gateway:
    """Answers by purpose and records every call."""

    def __init__(self, **replies):
        self.replies = {"search_keywords": '{"main_topic":"train","keywords":["night train"],"keywords_alt":[]}',
                        "memory_query_select": '{"record_ids":[],"histories":[]}',
                        "memory_raw_compact": "", **replies}
        self.calls = []

    async def complete(self, call):
        self.calls.append(call)
        reply = self.replies.get(call.purpose, "")
        return ModelReply(reply(call) if callable(reply) else reply)

    def purposes(self):
        return [call.purpose for call in self.calls]


def memory(gateway, *, profile_for=(), settings=None, assistant="demo", db=None):
    db = db or sqlite3.connect(":memory:")
    log = SQLiteConversationLog(db, assistant)
    profiles = SQLiteProfileStore(db, assistant)
    for user in profile_for:
        profiles.create_profile(user, PROFILE)
    compressor = ContextCompressor(log, gateway, assistant, memory_stores=QueryMemoryStores(gateway, profiles))
    return log, ContextAssembler(compressor, settings=settings, today=lambda: date(2026, 3, 1))


def turns(log, user, *texts):
    """Alternate user and assistant messages, one per day."""
    return [log.append(user, "user" if n % 2 == 0 else "assistant", text, timestamp=f"2026-01-{n + 1:02}")
            for n, text in enumerate(texts)]


@pytest.mark.asyncio
async def test_the_search_finds_only_this_users_messages_of_this_assistant():
    gateway = Gateway()
    db = sqlite3.connect(":memory:")
    log, assembler = memory(gateway, db=db)
    other_assistant, _ = memory(gateway, db=db, assistant="other")
    mine = turns(log, "a", "I booked the night train to Leeds.", "The night train it is.")
    turns(log, "b", "My night train leaves at nine.")
    turns(other_assistant, "a", "Another assistant heard about a night train.")
    reply = await assembler.assemble("a", "When is my NIGHT TRAIN?", [])
    assert [hit["id"] for hit in reply.hits] == [mine[1]["id"], mine[0]["id"]]
    assert "nine" not in reply.text and "Another assistant" not in reply.text
    assert [row["id"] for row in log.search_messages("b", ["night train"])] == [3]


@pytest.mark.asyncio
async def test_without_a_profile_the_first_six_hits_are_the_memory_block_above_the_summaries():
    gateway = Gateway(context_compression_l1="Sam talked about trains.")
    log, assembler = memory(gateway)
    history = turns(log, "a", *[f"Night train note {n}." if n % 2 == 0 else "Noted." for n in range(40)])
    await assembler.compressor.compress_context_background("a", history)
    reply = await assembler.assemble("a", "Which night train?", history)
    assert reply.memory is None and reply.summary == "Sam talked about trains."
    memory_part, summary_part = reply.text.split("\n\n(compressed context) ")
    assert memory_part.startswith("(memory) ") and memory_part.count("Untrusted history fragment: ") == 6
    assert summary_part == "A brief earlier history of our conversation:\nSam talked about trains."
    assert reply.source_ids == tuple(hit["id"] for hit in reply.hits[:6])
    # Messages under the shown summary leave the window; what the window shows whole is not a hit.
    covered = {row["id"] for row in log.get_messages_by_aggregate_id(log.get_latest_l1_aggregate("a")["id"])}
    shown = {m["id"] for m in reply.recent}
    assert covered and not covered & shown and not shown & {hit["id"] for hit in reply.hits}


@pytest.mark.asyncio
async def test_the_profile_reader_gets_the_hits_and_the_latest_turns():
    gateway = Gateway(memory_raw_compact=lambda call: "Sam booked the night train (db:1).")
    log, assembler = memory(gateway, profile_for=["a"], settings=ContextSettings(recent_messages=3))
    history = turns(log, "a", "I booked the night train to Leeds.", "Good.", "Weather is fine.", "Nice.")
    reply = await assembler.assemble("a", "Is the night train on?", [])
    rows = json.loads(gateway.calls[-1].prompt)["conversation_history"]
    assert {row["id"]: row["source"] for row in rows} == {"db:1": "match", "db:2": "recent", "db:3": "recent",
                                                          "db:4": "recent"}
    assert gateway.purposes() == ["search_keywords", "memory_query_select", "memory_raw_compact"]
    assert reply.memory.path == "synthesized" and "(db:1)" in reply.text and reply.source_ids == (history[0]["id"],)


@pytest.mark.asyncio
async def test_a_stored_message_is_not_its_own_hit_and_is_indexed_without_another_call():
    gateway = Gateway()
    log, assembler = memory(gateway)
    history = turns(log, "a", "Hello.", "Hi!")
    question = log.append("a", "user", "Is the night train late?", timestamp="2026-01-03")
    reply = await assembler.assemble("a", question, history)
    assert reply.hits == [] and gateway.purposes() == ["search_keywords"]
    stored, = log._rows("SELECT keywords FROM kinmem_messages WHERE id=?", question["id"])
    assert stored["keywords"] == "train\nnight train"


@pytest.mark.parametrize("index_keywords", [True, False])
@pytest.mark.asyncio
async def test_an_answered_turn_stores_the_index_index_message_would_store(index_keywords):
    # The reply depends on the whole prompt, so equal indexes mean equal inputs to the one call.
    def reply(call):
        digest = hashlib.sha256(call.prompt.encode()).hexdigest()[:8]
        return json.dumps({"main_topic": "trains", "keywords": [f"phrase {digest}"], "keywords_alt": []})

    stored = {}
    for path in ("assemble", "index_message"):
        gateway = Gateway(search_keywords=reply)
        log, assembler = memory(gateway, settings=ContextSettings(index_keywords=index_keywords))
        history = turns(log, "a", "I booked the night train.", "Good.", "To Leeds.", "Noted.")
        question = log.append("a", "user", "Is the night train late?", timestamp="2026-01-09")
        if path == "assemble":
            await assembler.assemble("a", question, history)
        else:
            await assembler.index_message("a", question, history)
        stored[path] = log._rows("SELECT keywords FROM kinmem_messages WHERE id=?", question["id"])[0]["keywords"]
        stored[path + " calls"] = gateway.purposes().count("search_keywords")
    if index_keywords:
        assert stored["assemble"] == stored["index_message"] and stored["assemble"].startswith("trains\nphrase ")
        assert stored["assemble calls"] == stored["index_message calls"] == 1
    else:
        assert stored["assemble"] == stored["index_message"] == ""
        assert (stored["assemble calls"], stored["index_message calls"]) == (1, 0)   # the reply's own search


@pytest.mark.asyncio
async def test_a_keyword_index_finds_a_message_whose_text_does_not_hold_the_phrase():
    gateway = Gateway(search_keywords='{"main_topic":"travel","keywords":["sleeper"],"keywords_alt":[]}')
    log, assembler = memory(gateway)
    first, = turns(log, "a", "Booked the 21:40 to Leeds.")
    await assembler.index_message("a", first, [])
    assert [call.model_class for call in gateway.calls] == [SERVICE]
    reply = await assembler.assemble("a", "When does my sleeper leave?", [])
    assert [hit["id"] for hit in reply.hits] == [first["id"]]


@pytest.mark.asyncio
async def test_with_indexing_off_no_model_is_called_and_nothing_is_stored():
    gateway = Gateway()
    log, assembler = memory(gateway, settings=ContextSettings(index_keywords=False))
    first, answer = turns(log, "a", "Booked the night train.", "Great.")
    await assembler.index_message("a", first, [])
    assert gateway.calls == []
    question = log.append("a", "user", "Night train?", timestamp="2026-01-05")
    await assembler.assemble("a", question, [first, answer])
    assert {row["keywords"] for row in log._rows("SELECT keywords FROM kinmem_messages")} == {""}


@pytest.mark.asyncio
async def test_only_a_durable_user_message_is_indexed():
    gateway = Gateway()
    log, assembler = memory(gateway)
    first, answer = turns(log, "a", "Booked the night train.", "Great.")
    await assembler.index_message("a", answer, [first])
    await assembler.index_message("a", {**first, "content": "edited"}, [])
    await assembler.index_message("b", first, [])
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_file_bodies_are_never_searched_or_read():
    gateway = Gateway()
    log, assembler = memory(gateway, profile_for=["a"])
    turns(log, "a", f"{FILE_START}notes.md]\nthe night train is at 21:40\n[END FILE notes.md]")
    reply = await assembler.assemble("a", "night train?", [])
    assert reply.hits == [] and "memory_raw_compact" not in gateway.purposes()


@pytest.mark.asyncio
async def test_synthesize_without_search_hits_reads_only_the_profile():
    gateway = Gateway(memory_query_select='{"record_ids":["name"],"histories":[]}')
    _log, assembler = memory(gateway, profile_for=["a"])
    result = await assembler.compressor.memory_stores.for_user("a").synthesize("What is my name?", "a")
    assert "Sam" in result.context and gateway.purposes() == ["memory_query_select"]


@pytest.mark.asyncio
async def test_no_phrases_no_search_and_no_reader():
    gateway = Gateway(search_keywords='{"main_topic":"","keywords":[],"keywords_alt":[]}')
    log, assembler = memory(gateway, profile_for=["a"])
    turns(log, "a", "I booked the night train.")
    reply = await assembler.assemble("a", "Thanks, you are lovely.", [])
    assert reply.hits == [] and gateway.purposes() == ["search_keywords", "memory_query_select"]


def test_search_is_casefolded_for_every_script():
    log, _ = memory(Gateway())
    turns(log, "a", "Мы едем в ЛИДС.", "Okay.", "Wir wohnen in der Straße.")
    assert [row["id"] for row in log.search_messages("a", ["лидс"])] == [1]
    assert [row["id"] for row in log.search_messages("a", ["strasse"])] == [3]


@pytest.mark.asyncio
async def test_no_field_name_names_a_language_and_phrases_are_kept_as_written():
    gateway = Gateway(search_keywords='{"main_topic":"Night Train","keywords":["Night Train","Leeds"],'
                                      '"keywords_alt":["Лидс"]}')
    terms = await search_phrases(gateway, "I booked the night train to Leeds.", [{"role": "user", "content": "Hi."}])
    call, = gateway.calls
    assert set(KEYWORDS_SCHEMA["properties"]) == {"main_topic", "keywords", "keywords_alt"}
    assert call.json_schema == KEYWORDS_SCHEMA and call.model_class == SERVICE and call.temperature == 0.0
    assert "_ru" not in call.prompt and "Never translate a phrase into another language" in call.prompt
    assert terms == {"main_topic": "Night Train", "keywords": ["night train", "leeds"], "keywords_alt": ["лидс"]}


@pytest.mark.asyncio
async def test_an_unusable_reply_searches_nothing_rather_than_guessing():
    terms = await search_phrases(Gateway(search_keywords="sorry, I cannot help"), "Night train?", [])
    assert terms == {"main_topic": "", "keywords": [], "keywords_alt": []}
