"""What the host passes after a turn, in every order of writing it to the log.

The host passes the turn (the user's message and the reply), with `_memory_source` for what is
already in its log. Over a long conversation, whatever the order, every message is summarized
exactly once, in conversation order, only rows with an id are marked, and the summarized text
is the passed text, also when it differs from its row (that is reported).
"""

import hashlib

import pytest

from kinmem import ContextCompressor, ModelReply, WindowSettings

from conftest import chat_log

USER = "u"


class L1Gateway:
    async def complete(self, call):
        assert call.purpose == "context_compression_l1"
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
        self.compressor = ContextCompressor(self.log, L1Gateway(), self.log.assistant_id,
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


async def test_turn_written_after_the_call():
    """Nothing passed has an id: the log's earlier turns are summarized; this turn waits for the next call."""
    r = Recorder()
    conversation = []
    for n in range(EXCHANGES):
        texts = [("user", say(n)), ("assistant", "ok " + say(n))]
        await r.after_turn([plain(role, text) for role, text in texts])
        conversation += [r.write(role, text, 2 * n + k) for k, (role, text) in enumerate(texts)]
    assert len(r.saved) > 3
    r.check(conversation)


async def test_reply_written_after_the_call():
    """Partly written: only the user's row has an id; the reply is never marked by this call."""
    r = Recorder()
    conversation = []
    for n in range(EXCHANGES):
        question = r.write("user", say(n), 2 * n)
        await r.after_turn([question, plain("assistant", "ok " + say(n))])
        assert question["_memory_source"]["id"] in r.unmarked()
        conversation += [question, r.write("assistant", "ok " + say(n), 2 * n + 1)]
    assert len(r.saved) > 3
    r.check(conversation)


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


async def test_a_passed_text_that_differs_from_its_row_is_summarized_and_the_row_is_marked():
    """The passed text is the source: it goes to the L1 request, its row is marked, the event reports both hashes."""
    r = Recorder()
    prompts = []

    class Recording(L1Gateway):
        async def complete(self, call):
            prompts.append(call.prompt)
            return await super().complete(call)

    r.compressor.gateway = Recording()
    conversation = []
    for n in range(EXCHANGES):
        turn = [r.write("user", say(n), 2 * n), r.write("assistant", "ok " + say(n), 2 * n + 1)]
        if n == 3:
            # The host's receipt is for another text than the one its log holds under that id.
            stored, edited = turn[0]["content"], "edited " + say(n)
            receipt = dict(turn[0]["_memory_source"], sha256=hashlib.sha256(edited.encode()).hexdigest())
            turn = [{"role": "user", "content": edited, "_memory_source": receipt}, turn[1]]
        conversation += turn
        await r.after_turn(turn)
    row = conversation[6]["_memory_source"]["id"]
    assert [(a, f) for a, f in r.events if a[1] == "source_mismatch"] == [(
        ("memory.l1", "source_mismatch"),
        {"message_id": row, "passed_sha256": conversation[6]["_memory_source"]["sha256"],
         "stored_sha256": hashlib.sha256(stored.encode()).hexdigest()})]
    with_row = [p for p in prompts if f"User: {edited}" in p]   # the summary, then each extension of it
    assert len(with_row) >= 2 and not any(f"User: {stored}" in p for p in prompts)
    assert row not in r.unmarked()
    assert not r.compressor._diverged, "the kept text outlived its last possible L1 request"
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
