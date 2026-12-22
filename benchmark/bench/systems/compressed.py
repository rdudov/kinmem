"""`compressed`: the "infinite" conversation every kinmem-based system shares.

Base of `plain_search`, `plain_fts`, `emb_rag`, `emb_facts` and `ours`:

* every message is written to the host log (`bench.host.ChatLog`) and to the live window;
* after every assistant message kinmem's `ContextCompressor.compress_context_background`
  turns the oldest turns that left the window into a dated L1 summary (the `writer` role),
  where a chat service would schedule it after each completed turn;
* at answer time `ContextCompressor.prepare_context` returns what goes into the prompt: the
  five newest summaries and the recent messages they do not cover.

The recent messages chosen this way replace the harness's fixed window in the answer frame
(MemoryBlock.window).
"""

from __future__ import annotations

from kinmem import ContextCompressor

from bench.host import USER_ID, ChatLog, Conversation, Gateway, search_terms, visible_rows
from bench.systems import MemoryBlock, System, compressed_section, join_sections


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
        self.row_to_msg: dict[int, str] = {}
        self.parts: dict = {}

    def memory_stores(self):
        """kinmem.QueryMemoryStores for the compressor; None keeps the conversation without a profile."""
        return None

    def history(self, n: int) -> list[dict]:
        return [{"role": m.role, "content": m.text} for m in self.messages[-n:]] if n else []

    async def ingest(self, message):
        terms = None
        if self.store_turn_keywords and message.role == "user" and self.ctx.cfg.get("store_turn_keywords", True):
            terms = await search_terms(self.ctx.client, message.text, self.history(4))
        row = self.log.append(message.role, message.text, message.ts, terms)
        self.conversation.add(row, message.role, message.text, message.ts)
        self.row_to_msg[row] = message.id
        self.messages.append(message)
        await self.after_insert(message, row)
        if message.role == "assistant":
            # Background in a chat service; awaited here so the replay is deterministic in order.
            await self.compressor.compress_context_background(USER_ID, self.conversation.get_conversation_history(USER_ID))

    async def after_insert(self, message, row: int) -> None:
        pass

    async def window(self, question: str):
        """The recent messages and summaries kinmem puts before this question."""
        recent, summary = await self.compressor.prepare_context(USER_ID, self.conversation, question)
        ids = [self.row_to_msg[m["_memory_source"]["id"]] for m in recent
               if m["_memory_source"]["id"] in self.row_to_msg]
        return ids, (compressed_section(summary) if summary else ""), recent

    def rebuild_row_map(self, messages) -> int:
        """Map restored log rows back to dataset messages; rows are written in dataset order."""
        rows = self.log.rows("SELECT id, role, content FROM messages ORDER BY id")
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

    async def recall(self, question, asked_at):
        window, summary, recent = await self.window(question)
        self.parts = {}
        text, ids = await self.memory(question, asked_at, recent)
        return MemoryBlock(join_sections(text, summary), ids, window=window, parts=dict(self.parts))


def build(system_id, ctx):
    return Compressed(ctx)
