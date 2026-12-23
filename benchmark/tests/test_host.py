"""The replay host: kinmem's reference log on the replay clock, and the baselines' search mode."""

from datetime import datetime, timezone

from bench import clock, host

ENGLISH_TURN = "I booked the night train to Leeds for Friday."


def log(tmp_path, messages):
    chat = host.ChatLog(tmp_path / "host.sqlite")
    for n, (role, text) in enumerate(messages):
        chat.add(role, text, datetime(2026, 1, 1 + n, tzinfo=timezone.utc))
    return chat


def test_the_plain_search_mode_keeps_user_turns_and_its_limit(tmp_path):
    chat = log(tmp_path, [("user", ENGLISH_TURN), ("assistant", "The night train it is."),
                          ("user", "Unrelated message about the weather.")])
    assert [h["id"] for h in chat.search(["night train"], both_roles=True, limit=None)] == [2, 1]
    assert [h["id"] for h in chat.search(["night train"], both_roles=False, limit=10)] == [1]
    assert chat.search(["night train"], both_roles=False, limit=10, visible_rows={(1, "user", ENGLISH_TURN)}) == []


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
