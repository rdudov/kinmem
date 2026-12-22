"""`plain_fts`: keyword search given the same budget as the vector baseline.

Same keyword call and the same raw line format as `plain_search`, but the host's
literal search is swapped for the SQLite FTS5 index below, and by default it gets
what `emb_rag` gets: both roles, whole messages, the same number of hits, the same
exclusion of what the answer window already shows, and the same chronological order. That is
what makes "is a vector index better than keyword search?" a fair question;
`plain_search` stays the measured host's own, narrower search.

`[systems] plain_fts_roles / plain_fts_excerpt / plain_fts_k` in the config
restore the narrow behaviour (`"user"`, `220`, `6`) for an apples-to-apples
comparison against `plain_search` instead.
"""

from __future__ import annotations

import re
import sqlite3

from datetime import datetime

import snowballstemmer
from kinmem.text import FILE_START

from bench.host import history_search_terms
from bench.systems import memory_section
from bench.systems.plain_search import PlainSearch

TOKEN = re.compile(r"\w+", re.UNICODE)
_RU = snowballstemmer.stemmer("russian")
_EN = snowballstemmer.stemmer("english")


def stem(word: str) -> str:
    word = word.casefold().replace("ё", "е")
    return (_RU if re.search("[а-я]", word) else _EN).stemWord(word)


def stems(text: str) -> list[str]:
    return [stem(w) for w in TOKEN.findall(text)]


class FtsSearch:
    """Stemmed full-text index of the log with the host's `search` interface."""

    def __init__(self, path, roles="both", width=0, k=10):
        self.roles = roles
        self.width = width          # 0 = whole message, as the vector baseline shows it
        self.k = k                  # hits returned, to match the vector baseline
        self.conn = sqlite3.connect(str(path))
        self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5("
                          "stems, role UNINDEXED, ts UNINDEXED, content UNINDEXED, tokenize='unicode61 remove_diacritics 0')")

    def add(self, row: int, role: str, ts: str, content: str):
        if FILE_START in content:  # file bodies are not searched, as in the host's own search
            return
        self.conn.execute("INSERT INTO fts(rowid, stems, role, ts, content) VALUES (?,?,?,?,?)",
                          (row, " ".join(stems(content)), role, ts, content))
        self.conn.commit()

    def search(self, terms, *, both_roles=False, limit=None, visible_rows=frozenset()):
        if limit is not None:
            limit = self.k          # the plain search asks for 10; the budget here is the vector baseline's
        phrases = list(dict.fromkeys(" ".join(stems(t)) for t in history_search_terms(terms) if stems(t)))
        if not phrases or (limit is not None and limit <= 0):
            return []
        match = " OR ".join(f'"{p}"' for p in phrases)
        hidden = sorted({int(row) for row, _role, _text in visible_rows})  # fully visible in the answer window
        sql = ("SELECT rowid, role, ts, content FROM fts WHERE fts MATCH ?"
               + ("" if both_roles or self.roles == "both" else " AND role = 'user'")
               + (f" AND rowid NOT IN ({','.join('?' * len(hidden))})" if hidden else "") + " ORDER BY rank")
        rows = self.conn.execute(sql + (f" LIMIT {int(limit)}" if limit else ""), (match, *hidden)).fetchall()
        wanted = {s for p in phrases for s in p.split()}
        return [{"id": row, "role": role, "timestamp": ts,
                 "content": excerpt(content, wanted, self.width) if self.width else content}
                for row, role, ts, content in rows]


def excerpt(content: str, wanted: set[str], width: int = 220) -> str:
    """220-char window starting 70 chars before the first stem hit (the host search window size)."""
    first = next((m.start() for m in TOKEN.finditer(content) if stem(m.group()) in wanted), 0)
    start = max(0, first - 70)
    text = content[start:start + width].strip()
    return ("…" if start else "") + text + ("…" if start + width < len(content) else "")


class PlainFts(PlainSearch):
    id = "plain_fts"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.fts = FtsSearch(ctx.workdir / "fts.sqlite",
                             roles=str(ctx.cfg.get("plain_fts_roles", "both")),
                             width=int(ctx.cfg.get("plain_fts_excerpt", 0)),
                             k=int(ctx.cfg.get("plain_fts_k", ctx.cfg.get("emb_rag_k", 10))))

    @property
    def search(self):
        return self.fts

    async def after_insert(self, message, row):
        self.fts.add(row, message.role, message.ts.isoformat(), message.text)

    async def memory(self, question, asked_at, recent):
        """In the wide mode the hits go to the model as they are, with their author.

        The plain search's raw format is the narrow path: it keeps six of them and
        drops the role, so handing it the wider search would still deliver six
        anonymous excerpts. The vector baseline shows
        every hit with its date and its author, and so does this.
        """
        if self.fts.roles != "both" or self.fts.width:
            return await super().memory(question, asked_at, recent)
        hits, _latest = await self.lookup(question, recent)
        hits = sorted(hits, key=lambda h: str(h.get("timestamp") or ""))  # chronological, as the vector baseline
        lines = []
        for hit in hits:
            when = str(hit.get("timestamp") or "")
            try:
                when = datetime.fromisoformat(when).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                when = when[:16] or "date unknown"
            who = "User" if hit.get("role") == "user" else "Assistant"
            lines.append(f"[{when}] {who}: {str(hit.get('content') or '').strip()}")
        text = "\n".join(lines)
        return (memory_section(text) if text else ""), self.ids(h["id"] for h in hits)


def build(system_id, ctx):
    return PlainFts(ctx)
