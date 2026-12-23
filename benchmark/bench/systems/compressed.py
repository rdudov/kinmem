"""`compressed`: the "infinite" conversation every kinmem-based system shares.

Base of `plain_search`, `plain_fts`, `emb_rag`, `emb_facts` and `ours`:

* every message is written to the host log (`bench.host.ChatLog`) and to the live window;
* after every assistant message kinmem's `ContextCompressor.compress_context_background`
  gets that turn (the messages since the previous call) and turns the oldest turns that left
  the window into a dated L1 summary (the `writer` role), where a chat service would schedule
  it after each completed turn;
* at answer time the question is stored in the log as the user's new message, as a chat
  service stores it before building the reply's context, and `ContextAssembler.window`
  returns what goes into the prompt: the five newest summaries and the recent messages they
  do not cover (the window `ours` gets from `ContextAssembler.assemble`). Questions are
  probes, not part of the conversation: the row is deleted once the window is built, so the
  next question and the replay never see it.

The recent messages chosen this way replace the harness's fixed window in the answer frame
(MemoryBlock.window).
"""

from __future__ import annotations

from contextlib import contextmanager

from kinmem import ContextAssembler, ContextCompressor, ContextSettings
from kinmem.assembly import join_sections, summary_section

from bench import clock
from bench.host import USER_ID, ChatLog, Conversation, Gateway, visible_rows
from bench.systems import MemoryBlock, System


class Compressed(System):
    id = "compressed"
    store_turn_keywords = False  # the search systems also index each user turn's search phrases

    def __init__(self, ctx):
        super().__init__(ctx)
        self.gateway = Gateway(ctx.client)
        self.log = ChatLog(ctx.workdir / "host.sqlite")
        self.conversation = Conversation(self.log)
        self.compressor = ContextCompressor(self.log, self.gateway, self.log.assistant_id,
                                            memory_stores=self.memory_stores())
        self.assembler = ContextAssembler(
            self.compressor, today=clock.today,
            settings=ContextSettings(index_keywords=bool(ctx.cfg.get("store_turn_keywords", True))))
        self.row_to_msg: dict[int, str] = {}
        self.parts: dict = {}
        self.turn: list[dict] = []

    def memory_stores(self):
        """kinmem.QueryMemoryStores for the compressor; None keeps the conversation without a profile."""
        return None

    async def ingest(self, message):
        entry = self.conversation.add(self.log.add(message.role, message.text, message.ts))
        self.turn.append(entry)
        row = entry["id"]
        if self.store_turn_keywords:
            # kinmem's keyword index of a user turn (one SERVICE call; off with store_turn_keywords=false).
            await self.assembler.index_message(USER_ID, entry)
        self.row_to_msg[row] = message.id
        self.messages.append(message)
        await self.after_insert(message, row)
        if message.role == "assistant":
            # Background in a chat service; awaited here so the replay is deterministic in order.
            turn, self.turn = self.turn, []
            await self.compressor.compress_context_background(USER_ID, turn)

    async def after_insert(self, message, row: int) -> None:
        pass

    def window_ids(self, recent) -> list[str]:
        return [self.row_to_msg[m["_memory_source"]["id"]] for m in recent
                if m["_memory_source"]["id"] in self.row_to_msg]

    def rebuild_row_map(self, messages) -> int:
        """Map restored log rows back to dataset messages; rows are written in dataset order."""
        rows = self.log.rows("SELECT id, role, content FROM kinmem_messages ORDER BY id")
        if len(rows) > len(messages) or any((r["role"], r["content"]) != (m.role, m.text)
                                            for r, m in zip(rows, messages)):
            raise ValueError("the restored log and the dataset disagree")
        self.row_to_msg = {r["id"]: m.id for r, m in zip(rows, messages)}
        self.messages = list(messages[:len(rows)])
        self.conversation.reload()
        return len(rows)

    def visible_ids(self, recent) -> set[str]:
        """Dataset ids of the messages the answer window already shows whole."""
        return {self.row_to_msg[row] for row, _role, _text in visible_rows(recent) if row in self.row_to_msg}

    def ids(self, rows) -> list[str]:
        """Dataset ids for log row ids given as ints or `db:<id>`."""
        out = []
        for value in rows:
            value = str(value).removeprefix("db:")
            if value.isdigit() and int(value) in self.row_to_msg:
                out.append(self.row_to_msg[int(value)])
        return list(dict.fromkeys(out))

    async def memory(self, question: str, asked_at, recent) -> tuple[str, list[str]]:
        """The memory block of the system (none for `compressed`)."""
        return "", []

    @contextmanager
    def logged(self, question: str, asked_at):
        """The question as the user's new message in the log, deleted again on exit."""
        entry = self.log.add("user", question, asked_at)
        try:
            yield entry
        finally:
            self.log.remove(entry["id"])

    async def context(self, question: str, asked_at) -> tuple[str, list[str], list[dict]]:
        """The block, its cited dataset ids and the recent messages: kinmem's window plus this system's memory."""
        with self.logged(question, asked_at) as entry:
            recent, summary = await self.assembler.window(USER_ID, entry)
        text, ids = await self.memory(question, asked_at, recent)
        return join_sections(text, summary_section(summary) if summary else ""), ids, recent

    async def recall(self, question, asked_at):
        self.parts = {}
        text, ids, recent = await self.context(question, asked_at)
        return MemoryBlock(text, ids, window=self.window_ids(recent), parts=dict(self.parts))


def build(system_id, ctx):
    return Compressed(ctx)
