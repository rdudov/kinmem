"""What the host passes after a turn, and the orders of writing it to the log.

The host stores the turn (the user's message and the reply) in its log, then passes it with
each message's `_memory_source`. Over a long conversation every message is summarized exactly
once, in conversation order, also when a call is repeated or an answer is stored after the next
question. A message passed without an id, with an id the log does not hold, or with another
text than its row is the caller's error: `TurnNotLogged` at the call, nothing marked, no model call.
"""

import asyncio
import hashlib

import pytest

from kinmem import ContextCompressor, ModelReply, TurnNotLogged, WindowSettings

from conftest import chat_log

USER = "u"


class L1Gateway:
    def __init__(self):
        self.prompts = []

    async def complete(self, call):
        assert call.purpose == "context_compression_l1"
        self.prompts.append(call.prompt)
        return ModelReply("summary")


class Recorder:
    """The reference log, recording each committed summary's new messages."""

    def __init__(self):
        self.log = chat_log()
        self.saved: list[list[dict]] = []
        save = self.log.save_l1_batch

        def recording_save(user_id, content, new_messages, *args, **kwargs):
            summary_id = save(user_id, content, new_messages, *args, **kwargs)
            self.saved.append([dict(row) for row in new_messages])
            return summary_id

        self.log.save_l1_batch = recording_save
        self.events = []
        self.gateway = L1Gateway()
        self.compressor = ContextCompressor(self.log, self.gateway, self.log.assistant_id,
                                            events=lambda *a, **f: self.events.append((a, f)))

    def write(self, role, text, n, reply_to=None):
        return self.log.append(USER, role, text, timestamp=f"2026-01-01T00:{n // 60:02}:{n % 60:02}",
                               reply_to=reply_to)

    async def after_turn(self, turn):
        await self.compressor.compress_context_background(USER, turn)

    def unmarked(self):
        return [r["id"] for r in self.log.get_messages_without_aggregate(USER)]

    def check(self, conversation):
        """No message lost or summarized twice; summaries in conversation order with the passed text."""
        ids = [m["id"] for s in self.saved for m in s]
        assert len(ids) == len(set(ids)), "a message was summarized twice"
        order = [m["_memory_source"]["id"] for m in conversation]
        assert ids == order[:len(ids)], "summaries left the conversation order"
        assert set(ids) | set(self.unmarked()) == set(order), "a message was lost"
        assert len(self.unmarked()) <= 2 * WindowSettings().max_pairs + 2, "compression fell behind"
        texts = {m["_memory_source"]["id"]: m["content"] for m in conversation}
        assert all(m["content"] == texts[m["id"]] for s in self.saved for m in s)


def plain(role, text):
    return {"role": role, "content": text}


def say(n):
    return f"message {n}: " + "words " * 40


EXCHANGES = 60


async def test_turn_written_before_the_call():
    r = Recorder()
    conversation = []
    for n in range(EXCHANGES):
        turn = [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]
        conversation += turn
        await r.after_turn(turn)
        assert {m["_memory_source"]["id"] for m in turn} <= set(r.unmarked())
    assert len(r.saved) > 3
    r.check(conversation)


def history(r, exchanges):
    conversation = []
    for n in range(exchanges):
        conversation += [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]
    return conversation


def receipt_for(message, text):
    """`message` passed with `text`, and a receipt that matches that text."""
    return {**message, "content": text,
            "_memory_source": dict(message["_memory_source"], sha256=hashlib.sha256(text.encode()).hexdigest())}


def refuse(r, turn, reason, index, message_id=None):
    """The call raises at once; nothing is scheduled, marked or sent to a model."""
    before = r.unmarked()
    with pytest.raises(TurnNotLogged) as error:
        r.compressor.compress_context_background(USER, turn)
    assert (error.value.reason, error.value.index, error.value.message_id) == (reason, index, message_id)
    assert r.unmarked() == before and not r.saved and not r.gateway.prompts


async def test_a_turn_not_yet_in_the_log_is_refused():
    """Stored after the call: neither message has an id."""
    r = Recorder()
    history(r, 30)
    refuse(r, [plain("user", say(30)), plain("assistant", "ok " + say(30))], "no_id", 0)


async def test_a_reply_not_yet_in_the_log_is_refused():
    """Partly stored: the question has its id, the reply none."""
    r = Recorder()
    history(r, 30)
    question = r.write("user", say(30), 60)
    refuse(r, [question, plain("assistant", "ok " + say(30))], "no_id", 1)


@pytest.mark.parametrize("source", [
    {"search_only": True}, {"user_id": "someone else"}, {"assistant_id": "another assistant"}, {"id": None}])
async def test_a_receipt_of_another_log_counts_as_no_id(source):
    r = Recorder()
    turn = history(r, 30)[-2:]
    refuse(r, [turn[0], {**turn[1], "_memory_source": {**turn[1]["_memory_source"], **source}}], "no_id", 1)


async def test_an_id_the_log_does_not_hold_is_refused():
    r = Recorder()
    turn = history(r, 30)[-2:]
    missing = receipt_for(turn[1], turn[1]["content"])
    missing["_memory_source"]["id"] = 10_000
    refuse(r, [turn[0], missing], "no_row", 1, 10_000)
    other_user = r.log.append("someone else", "assistant", turn[1]["content"])
    refuse(r, [turn[0], {**turn[1], "_memory_source": dict(turn[1]["_memory_source"], id=other_user["id"])}],
           "no_row", 1, other_user["id"])


async def test_a_text_that_differs_from_its_row_is_refused():
    """The receipt matches the passed text, the row under that id holds another; also a receipt for another text."""
    r = Recorder()
    turn = history(r, 30)[-2:]
    row = turn[0]["_memory_source"]["id"]
    refuse(r, [receipt_for(turn[0], "edited " + say(29)), turn[1]], "text_differs", 0, row)
    refuse(r, [{**turn[0], "content": "edited " + say(29)}, turn[1]], "text_differs", 0, row)


async def test_the_error_reaches_a_caller_that_schedules_a_background_task():
    r = Recorder()
    conversation = history(r, 30)
    turn = conversation[-2:]
    with pytest.raises(TurnNotLogged):
        asyncio.get_running_loop().create_task(
            r.compressor.compress_context_background(USER, [turn[0], plain("assistant", "late")]))
    assert not r.saved
    await asyncio.get_running_loop().create_task(r.compressor.compress_context_background(USER, turn))
    assert [m["id"] for m in r.saved[0]] == [m["id"] for m in conversation[:len(r.saved[0])]]


async def test_repeated_call():
    r = Recorder()
    conversation = []
    for n in range(EXCHANGES):
        turn = [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]
        conversation += turn
        await r.after_turn(turn)
        await r.after_turn(turn)
    r.check(conversation)


async def test_reply_stored_after_the_next_question():
    """Every other answer is stored after the next exchange; with `reply_to` it is summarized next to its question."""
    r = Recorder()
    conversation = []
    n = 0
    while n < EXCHANGES:
        q1 = r.write("user", say(n), 4 * n)
        q2 = r.write("user", say(n + 1), 4 * n + 1)
        a2 = r.write("assistant", "ok " + say(n + 1), 4 * n + 2)
        await r.after_turn([q2, a2])
        a1 = r.write("assistant", "ok " + say(n), 4 * n + 3, reply_to=q1["id"])
        await r.after_turn([q1, a1])
        conversation += [q1, a1, q2, a2]
        n += 2
    assert len(r.saved) > 3
    r.check(conversation)


async def test_late_reply_without_reply_to_is_kept_in_log_order():
    """Without `reply_to` the order is the log's; still nothing is lost or summarized twice."""
    r = Recorder()
    stored = []
    for n in range(0, EXCHANGES, 2):
        q1, q2 = r.write("user", say(n), 4 * n), r.write("user", say(n + 1), 4 * n + 1)
        a2 = r.write("assistant", "ok " + say(n + 1), 4 * n + 2)
        await r.after_turn([q2, a2])
        a1 = r.write("assistant", "ok " + say(n), 4 * n + 3)
        await r.after_turn([q1, a1])
        stored += [q1, q2, a2, a1]
    r.check(stored)


async def test_old_style_whole_history_still_works():
    r = Recorder()
    conversation = []
    for n in range(EXCHANGES):
        conversation += [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]
        await r.after_turn(conversation)
    r.check(conversation)


async def test_a_backlog_is_summarized_in_turn_sized_pieces_with_an_event():
    r = Recorder()
    conversation = []
    for n in range(300):
        conversation += [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]
    await r.after_turn(conversation[-2:])
    assert len(r.saved) == 1 and len(r.saved[0]) <= 2 * WindowSettings().max_pairs
    (component, event), fields = r.events[-1]
    assert (component, event) == ("memory.l1", "backlog")
    assert fields["compressing"] == len(r.saved[0]) and fields["pending"] > 500
    assert [m["id"] for m in r.saved[0]] == [m["id"] for m in conversation[:len(r.saved[0])]]


@pytest.mark.parametrize("pairs", [10, 20])
async def test_ordinary_compression_is_unchanged(pairs):
    """Below the backlog bound one call still summarizes the whole overflow, as before."""
    r = Recorder()
    conversation = []
    for n in range(8 + pairs):
        conversation += [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]
    expected = r.compressor._prefix_cut(r.compressor._pending_snapshot(USER, conversation[-2:]))
    await r.after_turn(conversation[-2:])
    assert not r.events and expected
    assert [len(s) for s in r.saved] == [expected]


@pytest.mark.parametrize("gap, summarized", [(15, True), (16, False)])
async def test_reply_path_summarizes_a_gap_only_up_to_max_pairs(gap, summarized):
    """INTEGRATION step 6: a gap of at most `max_pairs` (15) exchanges before the window is
    summarized before the reply; a larger one is left to background compression."""
    r = Recorder()
    conversation = []
    for n in range(8 + gap):
        conversation += [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]

    class Source:
        def get_conversation_history(self, user_id, *, before_message=None):
            return conversation

        def context_window(self, user_id, current_message, history):
            return history[-16:], ""

    await r.compressor.prepare_context(USER, Source(), "next")
    assert bool(r.saved) is summarized
    if summarized:
        assert [len(s) for s in r.saved] == [len(conversation) - 16]
    else:
        assert r.events[-1][0] == ("memory.l1", "backlog") and r.events[-1][1]["compressing"] == 0


async def test_reply_path_does_not_summarize_a_backlog():
    r = Recorder()
    conversation = []
    for n in range(300):
        conversation += [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]

    class Source:
        def get_conversation_history(self, user_id, *, before_message=None):
            return conversation

        def context_window(self, user_id, current_message, history):
            return history[-16:], ""

    visible, summary = await r.compressor.prepare_context(USER, Source(), "next")
    assert visible == conversation[-16:] and not r.saved
    assert r.events[-1][0] == ("memory.l1", "backlog") and r.events[-1][1]["compressing"] == 0


def test_a_late_answer_stays_with_its_question_when_an_earlier_turn_is_passed():
    r = Recorder()
    q1, q2 = r.write("user", "q1", 1), r.write("user", "q2", 2)
    r.write("assistant", "a1", 3, reply_to=q1["id"])          # stored after the next question
    a2 = r.write("assistant", "a2", 4)
    pending = r.compressor._pending_snapshot(USER, [q2, a2])
    assert [row["content"] for row in pending] == ["q1", "a1", "q2", "a2"]
