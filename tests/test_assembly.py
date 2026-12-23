"""The reply context: window, summaries, the built-in search of the user's own log, the memory block."""

import hashlib
import json
import sqlite3
from datetime import date

import pytest

from kinmem import (SERVICE, ContextAssembler, ContextCompressor, ContextSettings, ModelReply, QueryMemoryStores,
                    SQLiteConversationLog, SQLiteProfileStore, TurnNotLogged, WindowSettings)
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


#: A window that shows no message whole, so every match in the log is a search hit.
NO_WINDOW = WindowSettings(min_pairs=0, max_pairs=0, max_chars=0)


def memory(gateway, *, profile_for=(), settings=None, assistant="demo", db=None, window=None):
    db = db or sqlite3.connect(":memory:")
    log = SQLiteConversationLog(db, assistant)
    profiles = SQLiteProfileStore(db, assistant)
    for user in profile_for:
        profiles.create_profile(user, PROFILE)
    compressor = ContextCompressor(log, gateway, assistant, memory_stores=QueryMemoryStores(gateway, profiles),
                                   window=window)
    return log, ContextAssembler(compressor, settings=settings, today=lambda: date(2026, 3, 1))


def turns(log, user, *texts):
    """Alternate user and assistant messages, one per day."""
    return [log.append(user, "user" if n % 2 == 0 else "assistant", text, timestamp=f"2026-01-{n + 1:02}")
            for n, text in enumerate(texts)]


def ask(log, user, text):
    """The user's new message, stored in the log before the reply is assembled."""
    return log.append(user, "user", text, timestamp="2026-02-27")


@pytest.mark.asyncio
async def test_the_search_finds_only_this_users_messages_of_this_assistant():
    gateway = Gateway()
    db = sqlite3.connect(":memory:")
    log, assembler = memory(gateway, db=db, window=NO_WINDOW)
    other_assistant, _ = memory(gateway, db=db, assistant="other")
    mine = turns(log, "a", "I booked the night train to Leeds.", "The night train it is.")
    turns(log, "b", "My night train leaves at nine.")
    turns(other_assistant, "a", "Another assistant heard about a night train.")
    reply = await assembler.assemble("a", ask(log, "a", "When is my NIGHT TRAIN?"))
    assert [hit["id"] for hit in reply.hits] == [mine[1]["id"], mine[0]["id"]]
    assert "nine" not in reply.text and "Another assistant" not in reply.text
    assert [row["id"] for row in log.search_messages("b", ["night train"])] == [3]


@pytest.mark.asyncio
async def test_without_a_profile_the_first_six_hits_are_the_memory_block_above_the_summaries():
    gateway = Gateway(context_compression_l1="Sam talked about trains.")
    log, assembler = memory(gateway)
    history = turns(log, "a", *[f"Night train note {n}." if n % 2 == 0 else "Noted." for n in range(40)])
    await assembler.compressor.compress_context_background("a", history)
    reply = await assembler.assemble("a", ask(log, "a", "Which night train?"))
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
    log, assembler = memory(gateway, profile_for=["a"], settings=ContextSettings(recent_messages=3), window=NO_WINDOW)
    history = turns(log, "a", "I booked the night train to Leeds.", "Good.", "Weather is fine.", "Nice.")
    reply = await assembler.assemble("a", ask(log, "a", "Is the night train on?"))
    rows = json.loads(gateway.calls[-1].prompt)["conversation_history"]
    assert {row["id"]: row["source"] for row in rows} == {"db:1": "match", "db:2": "recent", "db:3": "recent",
                                                          "db:4": "recent"}
    assert gateway.purposes() == ["search_keywords", "memory_query_select", "memory_raw_compact"]
    assert reply.memory.path == "synthesized" and "(db:1)" in reply.text and reply.source_ids == (history[0]["id"],)


@pytest.mark.asyncio
async def test_a_stored_message_is_not_its_own_hit_and_is_indexed_without_another_call():
    gateway = Gateway()
    log, assembler = memory(gateway)
    turns(log, "a", "Hello.", "Hi!")
    question = log.append("a", "user", "Is the night train late?", timestamp="2026-01-03")
    reply = await assembler.assemble("a", question)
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
        turns(log, "a", "I booked the night train.", "Good.", "To Leeds.", "Noted.")
        question = log.append("a", "user", "Is the night train late?", timestamp="2026-01-09")
        if path == "assemble":
            await assembler.assemble("a", question)
        else:
            await assembler.index_message("a", question)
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
    log, assembler = memory(gateway, window=NO_WINDOW)
    first, = turns(log, "a", "Booked the 21:40 to Leeds.")
    await assembler.index_message("a", first)
    assert [call.model_class for call in gateway.calls] == [SERVICE]
    reply = await assembler.assemble("a", ask(log, "a", "When does my sleeper leave?"))
    assert [hit["id"] for hit in reply.hits] == [first["id"]]


@pytest.mark.asyncio
async def test_with_indexing_off_no_model_is_called_and_nothing_is_stored():
    gateway = Gateway()
    log, assembler = memory(gateway, settings=ContextSettings(index_keywords=False))
    first, _answer = turns(log, "a", "Booked the night train.", "Great.")
    await assembler.index_message("a", first)
    assert gateway.calls == []
    question = log.append("a", "user", "Night train?", timestamp="2026-01-05")
    await assembler.assemble("a", question)
    assert {row["keywords"] for row in log._rows("SELECT keywords FROM kinmem_messages")} == {""}


@pytest.mark.asyncio
async def test_an_assistant_message_is_not_indexed():
    gateway = Gateway()
    log, assembler = memory(gateway)
    _first, answer = turns(log, "a", "Booked the night train.", "Great.")
    await assembler.index_message("a", answer)
    assert gateway.calls == []


def _not_logged(log):
    """A message without an id, one whose id has no row, and one whose row holds another text."""
    first, = turns(log, "a", "Booked the night train.")
    edited = "Booked the day train."
    source = {**first["_memory_source"], "sha256": hashlib.sha256(edited.encode()).hexdigest()}
    return {"no_id": {"role": "user", "content": "Night train?"},
            "no_row": {**first, "_memory_source": {**first["_memory_source"], "id": first["id"] + 100}},
            "text_differs": {**first, "content": edited, "_memory_source": source}}


@pytest.mark.parametrize("call", ["assemble", "index_message", "window"])
@pytest.mark.parametrize("reason", ["no_id", "no_row", "text_differs"])
@pytest.mark.asyncio
async def test_a_message_that_is_not_its_logged_row_is_refused_before_any_model_call(call, reason):
    gateway = Gateway()
    log, assembler = memory(gateway, profile_for=["a"])
    with pytest.raises(TurnNotLogged) as refused:
        await getattr(assembler, call)("a", _not_logged(log)[reason])
    assert refused.value.reason == reason and gateway.calls == []


@pytest.mark.asyncio
async def test_another_users_message_is_refused():
    gateway = Gateway()
    log, assembler = memory(gateway)
    first, = turns(log, "a", "Booked the night train.")
    with pytest.raises(TurnNotLogged):
        await assembler.index_message("b", first)
    assert gateway.calls == []


@pytest.mark.parametrize("summaries", [5, 1])
@pytest.mark.asyncio
async def test_the_context_read_from_the_log_is_the_one_the_passed_conversation_gave(summaries):
    """Before, the host passed the conversation; now Kinmem reads it from the log.

    Passed as the benchmark host passed it (its latest 2 * max_pairs messages), the old call gave
    the same window, summaries and phrase prompt. Passed whole, it also showed messages that
    summaries older than the shown ones cover, beside the tail: the log read never does.
    """
    gateway = Gateway(context_compression_l1=lambda call: f"Summary {len(call.prompt)}.")
    log, assembler = memory(gateway, settings=ContextSettings(summaries=summaries))
    entries = []
    for n in range(60):
        entries += turns(log, "a", f"Night train note {n}: " + "x" * (n * 37 % 400), f"Noted {n}.")
        await assembler.compressor.compress_context_background("a", entries[-2:])
    assert len(log.get_l1_aggregates("a", 100)) > summaries
    question = ask(log, "a", "Which night train?")
    tail = entries[-2 * WindowSettings().max_pairs:]
    recent, summary = await assembler.window("a", question)
    passed_recent, passed_summary = await assembler._window("a", question["content"], tail)
    fields = ("id", "role", "content", "_memory_source")
    assert [{k: m[k] for k in fields} for m in recent] == [{k: m[k] for k in fields} for m in passed_recent]
    assert summary == passed_summary
    gateway.calls.clear()
    await assembler.index_message("a", question)
    await search_phrases(gateway, question["content"], tail, today=lambda: date(2026, 3, 1), user_id="a")
    assert gateway.calls[0].prompt == gateway.calls[1].prompt

    whole_recent, _ = await assembler._window("a", question["content"], entries)
    summarized = {m["id"] for m in whole_recent} - {row["id"] for row in log.get_messages_without_aggregate("a")}
    assert summarized and not {m["id"] for m in recent} - {row["id"] for row in log.get_messages_without_aggregate("a")}


@pytest.mark.asyncio
async def test_a_message_indexed_later_from_an_old_summary_gets_the_turns_before_it():
    """The phrase picker reads the messages stored before the indexed one, wherever they are summarized.

    Another user's turns are stored between; the same message indexed as it arrives, by
    `assemble`, and after it moved into a summary older than the shown ones, gives one prompt.
    """
    gateway = Gateway(context_compression_l1=lambda call: f"Summary {len(call.prompt)}.")
    log, assembler = memory(gateway)
    entries = turns(log, "a", "I called the red orchard Alder.", "Nice name.")
    turns(log, "b", "Secret of user b.", "Kept.")
    message = ask(log, "a", "What did I call the orchard?")
    prompts = []
    for call in ("index_message", "assemble"):
        gateway.calls.clear()
        await getattr(assembler, call)("a", message)
        prompts += [c.prompt for c in gateway.calls if c.purpose == "search_keywords"]
    entries.append(message)
    for n in range(60):
        entries += turns(log, "a", f"Later topic {n} is a train " + "x" * (n * 37 % 400), f"Added train note {n}.")
        await assembler.compressor.compress_context_background("a", entries[-2:])
    summaries = log.get_l1_aggregates("a", 100)
    position = next(n for n, row in enumerate(summaries)
                    if message["id"] in {m["id"] for m in log.get_messages_by_aggregate_id(row["id"])})
    assert position >= ContextSettings().summaries   # older than every shown summary
    gateway.calls.clear()
    await assembler.index_message("a", message)
    prompts.append(gateway.calls[0].prompt)
    assert prompts[0] == prompts[1] == prompts[2]
    assert "User: I called the red orchard Alder.\nAssistant: Nice name." in prompts[0]
    assert "train" not in prompts[0] and "user b" not in prompts[0]


@pytest.mark.asyncio
async def test_file_bodies_are_never_searched_or_read():
    gateway = Gateway()
    log, assembler = memory(gateway, profile_for=["a"])
    turns(log, "a", f"{FILE_START}notes.md]\nthe night train is at 21:40\n[END FILE notes.md]")
    reply = await assembler.assemble("a", ask(log, "a", "night train?"))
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
    reply = await assembler.assemble("a", ask(log, "a", "Thanks, you are lovely."))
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
