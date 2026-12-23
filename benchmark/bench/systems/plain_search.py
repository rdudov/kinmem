"""`plain_search`: the conversation plus literal search over the uncompressed history.

The usual "search over the conversation" baseline: no model reads the hits. kinmem's one
cheap call picks search phrases for the question (`kinmem.search.search_phrases`), kinmem's
literal search runs over the user's own messages only (`ChatLog.search`: at most 10 hits,
220-character excerpts, messages the window shows whole left out), and the first six
excerpts go into the prompt in kinmem's raw fallback format (`kinmem.search.format_hits`).
"""

from __future__ import annotations

from kinmem.assembly import memory_section
from kinmem.search import format_hits, phrase_order, search_phrases

from bench import clock
from bench.host import USER_ID, ChatLog, visible_rows
from bench.systems.compressed import Compressed


class PlainSearch(Compressed):
    id = "plain_search"
    store_turn_keywords = True

    @property
    def search(self) -> ChatLog:
        """What answers the search: the log itself (plain_fts swaps in its own index)."""
        return self.log

    async def lookup(self, question: str, recent) -> list[dict]:
        """Search hits for the question: user turns only, at most 10."""
        terms = await search_phrases(self.gateway, question, self.conversation.get_conversation_history(),
                                     today=clock.today, user_id=USER_ID)
        return self.search.search(phrase_order(terms), both_roles=False, limit=10, visible_rows=visible_rows(recent))

    async def memory(self, question, asked_at, recent):
        hits = await self.lookup(question, recent)
        text = format_hits(hits).strip()
        return (memory_section(text) if text else ""), self.ids(h["id"] for h in hits[:6])


def build(system_id, ctx):
    return PlainSearch(ctx)
