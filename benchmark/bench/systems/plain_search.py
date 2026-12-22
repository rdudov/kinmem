"""`plain_search`: the conversation plus literal search over the uncompressed history.

The usual "search over the conversation" baseline: no model reads the hits. One cheap call
picks search phrases for the question (`bench.host.search_terms`), the host searches the
user's own messages (`ChatLog.search`: at most 10 hits, 220-character excerpts, messages
the window shows whole left out), and the first six excerpts go into the prompt
(`bench.host.format_hits`).
"""

from __future__ import annotations

from bench.host import ChatLog, format_hits, interleave, search_terms, visible_rows
from bench.systems import memory_section
from bench.systems.compressed import Compressed


class PlainSearch(Compressed):
    id = "plain_search"
    store_turn_keywords = True
    #: (both roles and every match, as kinmem reads them) or (user messages only, at most 10)
    query_memory = False

    @property
    def search(self) -> ChatLog:
        """What answers the search: the log itself (plain_fts swaps in its own index)."""
        return self.log

    async def lookup(self, question: str, recent) -> tuple[list[dict], list[dict]]:
        """Search hits for the question and, in query-memory mode, the latest turns beside them."""
        terms = await search_terms(self.ctx.client, question, self.history(4))
        phrases = interleave(terms["keywords"], terms["keywords_alt"])
        shown = visible_rows(recent)
        hits = self.search.search(phrases, both_roles=self.query_memory,
                                  limit=None if self.query_memory else 10, visible_rows=shown)
        latest = self.log.recent(60, visible_rows=shown) if self.query_memory and phrases else []
        return hits, latest

    async def memory(self, question, asked_at, recent):
        hits, _latest = await self.lookup(question, recent)
        text = format_hits(hits).strip()
        return (memory_section(text) if text else ""), self.ids(h["id"] for h in hits[:6])


def build(system_id, ctx):
    return PlainSearch(ctx)
