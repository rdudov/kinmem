"""The host's search and its one model call: no field name tells the model which language to use."""

import asyncio
from datetime import datetime, timezone

from kinmem.text import FILE_START

from bench import clock, host

ENGLISH_TURN = "I booked the night train to Leeds for Friday."


class RecordingClient:
    """Enough of LLMClient for the keyword call; keeps what was asked."""

    backends = {"cheap": None}

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    async def complete(self, role, messages, **options):
        self.calls.append({"role": role, "messages": messages, **options})
        return type("Completion", (), {"text": self.reply, "call_id": None})


def ask(reply):
    client = RecordingClient(reply)
    terms = asyncio.run(host.search_terms(client, ENGLISH_TURN, [{"role": "user", "content": "Hello."}]))
    return client.calls[0], terms


def test_no_field_name_names_a_language():
    call, _terms = ask('{"main_topic":"night train","keywords":["night train"],"keywords_alt":[]}')
    prompt = call["messages"][0]["content"]
    fields = set(host.KEYWORDS_SCHEMA["properties"])
    assert fields == {"main_topic", "keywords", "keywords_alt"}
    assert not any(name.endswith("_ru") or name.endswith("_en") for name in fields)
    assert "_ru" not in prompt and "_en" not in prompt
    assert "Never translate a phrase into another language" in prompt
    assert call["json_schema"] == host.KEYWORDS_SCHEMA


def test_the_phrases_the_model_returns_are_kept_as_written():
    _call, terms = ask('{"main_topic":"Night Train","keywords":["Night Train","Leeds"],"keywords_alt":["Лидс"]}')
    assert terms == {"main_topic": "Night Train", "keywords": ["night train", "leeds"], "keywords_alt": ["лидс"]}


def test_an_unusable_reply_searches_nothing_rather_than_guessing():
    _call, terms = ask("sorry, I cannot help with that")
    assert terms == {"main_topic": "", "keywords": [], "keywords_alt": []}


def log(tmp_path, messages):
    chat = host.ChatLog(tmp_path / "host.sqlite")
    for n, (role, text) in enumerate(messages):
        chat.append(role, text, datetime(2026, 1, 1 + n, tzinfo=timezone.utc))
    return chat


def test_search_matches_the_phrase_literally_in_both_roles(tmp_path):
    chat = log(tmp_path, [("user", ENGLISH_TURN), ("assistant", "The night train it is."),
                          ("user", "Unrelated message about the weather.")])
    assert [h["id"] for h in chat.search(["night train"], both_roles=True, limit=None)] == [2, 1]
    assert [h["id"] for h in chat.search(["night train"], both_roles=False, limit=10)] == [1]
    assert chat.search(["sleeper"], both_roles=True, limit=None) == []


def test_a_file_body_is_never_searched(tmp_path):
    chat = log(tmp_path, [("user", f"{FILE_START}notes.md]\nthe night train is at 21:40\n[END FILE notes.md]")])
    assert chat.search(["night train"], both_roles=True, limit=None) == []
    assert chat.recent(10) == []


def test_a_message_shown_whole_in_the_window_is_not_offered_again(tmp_path):
    chat = log(tmp_path, [("user", ENGLISH_TURN)])
    shown = {(1, "user", ENGLISH_TURN)}
    assert chat.search(["night train"], both_roles=True, limit=None, visible_rows=shown) == []


def test_the_queue_waits_in_conversation_time(tmp_path):
    chat = log(tmp_path, [("user", "one")])
    chat.save_l1_batch(host.USER_ID, "a summary", [{"id": 1}], None, False,
                       update_memory=True, previous_originals=[])
    start = datetime(2026, 6, 1, tzinfo=timezone.utc)
    token = clock.NOW.set(start)
    try:
        assert chat.next_query_memory_batch(host.USER_ID) is not None
        chat.defer_query_memory_batch(host.USER_ID, chat.head()["token"])
        assert chat.next_query_memory_batch(host.USER_ID) is None
        clock.NOW.set(start.replace(minute=6))
        assert chat.next_query_memory_batch(host.USER_ID) is not None
        assert chat.head()["failures"] == 1
    finally:
        clock.NOW.reset(token)
