"""The benchmark's host for kinmem.

Kinmem leaves the chat log, the batch queue, search and model routing to its host
(`kinmem.contracts`). This module is that host for a replay:

* `ChatLog`: one SQLite database per system and run holding the messages, the L1
  summaries, the batch queue and the profiles (`kinmem.SQLiteProfileStore` on the same
  connection, so a profile write and its queue acknowledgment commit together);
* `Conversation`: the live recent window and the summaries shown with it
  (`kinmem.ContextSource`);
* `search_terms` and `ChatLog.search`: the literal phrase search over the log that feeds
  `plain_search` and `ours`, with the one model call that picks the phrases;
* `Gateway`: `kinmem.ModelGateway` over the harness client, one role per model class.

The published run (`results/en-2026-12-22`) used the companion application as host. This
module keeps the parts of it that shape what is measured (window limits, five summaries,
search ranking and excerpts, the raw fallback format) and leaves out the rest. METHOD.md
lists the differences.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
from bisect import bisect_right
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from kinmem import READER, SERVICE, STRONG, WRITER, ModelCall, ModelReply, SQLiteProfileStore, WindowSettings
from kinmem.text import FILE_START, MEMORY_END, MEMORY_START
# The library's own window policy: the compressor cuts at the same boundary the answer shows.
from kinmem.window import filter_history_by_limits

from bench import clock
from bench.llm import LLMClient, LLMError

log = logging.getLogger("bench.host")

USER_ID = "bench_user"
ASSISTANT_ID = "bench"
#: A deferred batch is retried after this many seconds of conversation time (bench.clock).
RETRY_SECONDS = 300
#: Summaries shown above the recent window.
SUMMARIES_SHOWN = 5
#: Matches the raw fallback shows when no profile text came back (kinmem's RAW_FALLBACK_LIMIT).
RAW_FALLBACK_LIMIT = 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, user_id TEXT, timestamp TEXT, role TEXT,
    content TEXT, memory_context_only INTEGER DEFAULT 0, reply_to INTEGER, aggregate_id INTEGER,
    main_topic TEXT DEFAULT '', keywords TEXT DEFAULT '', keywords_alt TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS summaries(id INTEGER PRIMARY KEY, user_id TEXT, content TEXT,
    messages_count INTEGER);
CREATE TABLE IF NOT EXISTS batches(id INTEGER PRIMARY KEY, user_id TEXT, token TEXT UNIQUE, sources TEXT,
    failures INTEGER DEFAULT 0, retry_at REAL DEFAULT 0);
"""


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

#: Model class -> harness role, and the role used when a config does not define it.
ROLES = {SERVICE: ("cheap", "cheap"), WRITER: ("writer", "cheap"), READER: ("raw_compact", "cheap"),
         STRONG: ("compaction", "answer")}
#: The host default when kinmem leaves temperature unset (the measured host used the same).
DEFAULT_TEMPERATURE = 0.7


class Gateway:
    """kinmem.ModelGateway over the harness client. A failed or expired call is an empty reply."""

    def __init__(self, client: LLMClient):
        self.client = client
        self.roles = {cls: role if role in client.backends else fallback for cls, (role, fallback) in ROLES.items()}

    async def complete(self, call: ModelCall) -> ModelReply:
        messages = ([{"role": "system", "content": call.system_prompt}] if call.system_prompt else []) + [
            {"role": "user", "content": call.prompt}]
        temperature = DEFAULT_TEMPERATURE if call.temperature is None else call.temperature
        request = self.client.complete(self.roles[call.model_class], messages, max_tokens=call.max_tokens,
                                       temperature=temperature, json_schema=call.json_schema, purpose=call.purpose)
        try:
            reply = await (asyncio.wait_for(request, call.timeout) if call.timeout else request)
        except (LLMError, asyncio.TimeoutError) as exc:
            log.warning("model call failed (%s): %r", call.purpose, exc)
            return ModelReply("")
        return ModelReply(reply.text or "", reply.call_id)


# ---------------------------------------------------------------------------
# Search phrases
# ---------------------------------------------------------------------------

#: Field names say nothing about language: an English conversation must not get Russian phrases
#: because a field was called `keywords_ru` (FINDINGS §4 of the published run).
KEYWORDS_SCHEMA = {
    "type": "object",
    "properties": {
        "main_topic": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "keywords_alt": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["main_topic", "keywords", "keywords_alt"],
    "additionalProperties": False,
}
SEARCH_QUERY_MAX_CHARS = 4096


def keyword_prompt(message: str, history: list[dict]) -> str:
    recent = "\n".join(f"{'User' if m.get('role') == 'user' else 'Assistant'}: {str(m.get('content', ''))[:400]}"
                       for m in history[-4:])
    return (
        f"Today is {clock.today().isoformat()}. Recent conversation:\n{recent or '(none)'}\n\n"
        f"New message from the user: {message}\n\n"
        "Pick words to search the earlier conversation with the user — what from the past "
        "may be needed for the answer.\n"
        "Keep every independent request of a compound message. For each one decide from the context "
        "whether past information is needed; if it is, include search phrases for all of its objects. "
        "keywords and keywords_alt are lists of the exact phrases under which that information could "
        "have been written down in the history: keywords in the language and wording of the conversation "
        "itself — the needed word forms, names and titles; keywords_alt for a wording in another language "
        "or an original spelling of a name, only if the history could carry it that way. Never translate a "
        "phrase into another language to fill a field: the search is literal and only matches the text "
        "as written. For every multi-word object write the most distinctive anchor word separately "
        "first. Include the forms in which the object could have been mentioned in an older message, "
        "including other grammatical forms. Write every form as a separate list item. Then add exact "
        "phrases or variants of a name, if they are useful. Choose only phrases that bear on the current "
        "request. If past information is not needed, both lists are empty. Personal talk or addressing "
        "the companion itself does not call for a search of old topics.\n"
        "main_topic — the topic of the message in 2-4 words, in the language of the conversation; an "
        "empty string if keywords is empty.\n"
        "Reply only with JSON with the fields main_topic, keywords, keywords_alt."
    )


def history_search_terms(values) -> list[str]:
    """Casefolded literal phrases, deduplicated, within one query-length budget."""
    result: list[str] = []
    remaining = SEARCH_QUERY_MAX_CHARS
    for value in values:
        if not isinstance(value, str):
            continue
        term = value.strip().casefold()
        if not term or term in result or len(term) > remaining:
            continue  # an overlong phrase is dropped, never cut into a different search
        result.append(term)
        remaining -= len(term)
        if not remaining:
            break
    return result


def interleave(first: list[str], second: list[str]) -> list[str]:
    """Rank order of the search: first[0], second[0], first[1], ..."""
    out = []
    for i in range(max(len(first), len(second))):
        out += [items[i] for items in (first, second) if i < len(items)]
    return out


async def search_terms(client: LLMClient, message: str, history: list[dict]) -> dict:
    """One cheap call: search phrases and a topic for this message. Empty on any failure."""
    terms = {"main_topic": "", "keywords": [], "keywords_alt": []}
    try:
        reply = await client.complete("cheap", [{"role": "user", "content": keyword_prompt(message, history)}],
                                      max_tokens=256, temperature=0.0, json_schema=KEYWORDS_SCHEMA,
                                      purpose="search_keywords")
        match = re.search(r"\{.*\}", reply.text or "", re.S)
        parsed = json.loads(match.group()) if match else {}
    except (LLMError, ValueError) as exc:
        log.warning("search phrases not received: %r", exc)
        return terms
    for field in ("keywords", "keywords_alt"):
        if isinstance(parsed.get(field), list):
            terms[field] = history_search_terms(parsed[field])
    if isinstance(parsed.get("main_topic"), str):
        terms["main_topic"] = parsed["main_topic"].strip()
    return terms


# ---------------------------------------------------------------------------
# The chat log (kinmem.ConversationLog) and its search
# ---------------------------------------------------------------------------

class ChatLog:
    """Messages, L1 summaries, the batch queue and the profiles of one replay in one SQLite file."""

    assistant_id = ASSISTANT_ID

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.db = sqlite3.connect(str(self.path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.profiles = SQLiteProfileStore(self.db, ASSISTANT_ID)

    def rows(self, sql: str, *args) -> list[dict]:
        return [dict(row) for row in self.db.execute(sql, args)]

    def append(self, role: str, content: str, ts: datetime, terms: dict | None = None) -> int:
        terms = terms or {}
        with self.db:
            return self.db.execute(
                "INSERT INTO messages(user_id,timestamp,role,content,main_topic,keywords,keywords_alt) "
                "VALUES (?,?,?,?,?,?,?)",
                (USER_ID, ts.isoformat(), role, content, terms.get("main_topic", ""),
                 "\n".join(terms.get("keywords", ())), "\n".join(terms.get("keywords_alt", ())))).lastrowid

    # -- L1 summaries -------------------------------------------------------

    def get_messages_without_aggregate(self, user_id):
        return self.rows("SELECT * FROM messages WHERE user_id=? AND aggregate_id IS NULL ORDER BY id", user_id)

    def get_latest_l1_aggregate(self, user_id):
        return next(iter(self.rows("SELECT * FROM summaries WHERE user_id=? ORDER BY id DESC LIMIT 1", user_id)),
                    None)

    def get_messages_by_aggregate_id(self, aggregate_id):
        return self.rows("SELECT * FROM messages WHERE aggregate_id=? ORDER BY id", aggregate_id)

    def save_l1_batch(self, user_id, content, new_messages, latest, extend, *, update_memory, previous_originals):
        with self.db:
            count = len(new_messages) + len(previous_originals)
            if extend:
                key = latest["id"]
                self.db.execute("UPDATE summaries SET content=?, messages_count=? WHERE id=? AND user_id=?",
                                (content, count, key, user_id))
            else:
                key = self.db.execute("INSERT INTO summaries(user_id,content,messages_count) VALUES (?,?,?)",
                                      (user_id, content, count)).lastrowid
            for row in new_messages:
                changed = self.db.execute("UPDATE messages SET aggregate_id=? WHERE user_id=? AND id=? "
                                          "AND aggregate_id IS NULL", (key, user_id, row["id"]))
                if changed.rowcount != 1:
                    raise RuntimeError("stale L1 batch")
            if update_memory:
                sources = json.dumps({"new": [row["id"] for row in new_messages],
                                      "previous": [row["id"] for row in previous_originals]})
                self.db.execute("INSERT INTO batches(user_id,token,sources) VALUES (?,?,?)",
                                (user_id, uuid4().hex, sources))
            return key

    def l1_window(self, limit: int = SUMMARIES_SHOWN) -> tuple[list[dict], set[int]]:
        """The newest summaries and the ids of the messages they cover."""
        summaries = [row for row in self.rows("SELECT * FROM summaries WHERE user_id=? ORDER BY id DESC LIMIT ?",
                                              USER_ID, limit) if row["content"]]
        if not summaries:
            return [], set()
        marks = ",".join("?" * len(summaries))
        covered = {row["id"] for row in self.rows(f"SELECT id FROM messages WHERE aggregate_id IN ({marks})",
                                                  *(row["id"] for row in summaries))}
        return summaries, covered

    # -- the batch queue (kinmem.BatchQueue) ----------------------------------

    def batch_rows(self, batch) -> dict:
        ids = json.loads(batch["sources"])
        sequence = ids["previous"] + ids["new"]
        found = {}
        for start in range(0, len(sequence), 500):   # below SQLite's variable limit
            chunk = sequence[start:start + 500]
            found.update((row["id"], row) for row in self.rows(
                "SELECT id,timestamp,role,content,memory_context_only,reply_to FROM messages "
                f"WHERE user_id=? AND id IN ({','.join('?' * len(chunk))})", batch["user_id"], *chunk))
        return {key: [found.get(message_id) for message_id in group] for key, group in ids.items()}

    def head(self, user_id: str = USER_ID) -> dict | None:
        return next(iter(self.rows("SELECT * FROM batches WHERE user_id=? ORDER BY id LIMIT 1", user_id)), None)

    def next_query_memory_batch(self, user_id):
        head = self.head(user_id)
        if head and head["retry_at"] <= clock.now().timestamp():
            return head, self.batch_rows(head)
        return None

    def defer_query_memory_batch(self, user_id, token, *, count_failure=True):
        with self.db:
            self.db.execute("UPDATE batches SET retry_at=?, failures=failures+? WHERE user_id=? AND token=?",
                            (clock.now().timestamp() + RETRY_SECONDS, int(count_failure), user_id, token))

    def finish_query_memory_batch(self, user_id, batch, rows, publish):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            head = self.head(user_id)
            if not head or head["token"] != batch["token"] or self.batch_rows(head) != rows:
                return False
            publish()   # writes the profile in this transaction
            self.db.execute("DELETE FROM batches WHERE id=?", (batch["id"],))
        return True

    def release_deferred(self) -> int:
        """Make deferred batches due now: a checkpoint drains the queue at a fixed replay time."""
        with self.db:
            return self.db.execute("UPDATE batches SET retry_at=0 WHERE user_id=? AND retry_at>0",
                                   (USER_ID,)).rowcount

    def queued(self) -> list[dict]:
        return self.rows("SELECT id, token, failures, retry_at FROM batches WHERE user_id=? ORDER BY id", USER_ID)

    # -- search --------------------------------------------------------------

    def search(self, terms: list[str], *, both_roles: bool, limit: int | None,
               visible_rows=frozenset()) -> list[dict]:
        """Rank messages by the literal phrases they contain; return one excerpt per message.

        `both_roles` with `limit=None` is the query-memory mode that feeds kinmem: both roles,
        every match, the newest match of each phrase first, and up to 8000 characters of the
        full message beside each 220-character excerpt. Otherwise only the user's messages
        and at most `limit` of them (the plain search). Messages already shown whole in the
        answer window are left out. File bodies are never searched.
        """
        terms = history_search_terms(terms)
        if not terms or (limit is not None and limit <= 0):
            return []
        shown = {row_id for row_id, role, content in visible_rows}
        rows = [row for row in self.rows(
            "SELECT id, role, timestamp, content, main_topic, keywords, keywords_alt FROM messages "
            "WHERE user_id=? AND instr(content, ?)=0" + ("" if both_roles else " AND role='user'")
            + " ORDER BY timestamp DESC, id DESC", USER_ID, FILE_START)
            if row["id"] not in shown]
        metadata_columns = ("main_topic", "keywords", "keywords_alt")
        rows = [row for row in rows if any(term in str(row[column] or "").casefold()
                                           for column in ("content", *metadata_columns) for term in terms)]
        unique: dict[str, dict] = {}
        for row in rows:   # an exact duplicate keeps the user's original
            previous = unique.get(row["content"])
            if previous is None or (row["role"] == "user" and previous["role"] != "user"):
                unique[row["content"]] = row
        rows = list(unique.values())
        occurrences, scores = {}, {}
        for row in rows:
            original = str(row["content"] or "")
            content = original.casefold()
            offsets = []   # casefold can expand a character: excerpts use original offsets
            if len(content) != len(original):
                offset = 0
                for character in original:
                    offsets.append(offset)
                    offset += len(character.casefold())
            found = []
            for index, term in enumerate(terms):
                start = 0
                while (position := content.find(term, start)) >= 0:
                    found.append((bisect_right(offsets, position) - 1 if offsets else position, index))
                    start = position + len(term)
            occurrences[row["id"]] = found
            metadata = [str(row[column] or "").casefold() for column in metadata_columns]
            scores[row["id"]] = (len({index for _, index in found}) * 3
                                 + sum(any(term in value for value in metadata) for term in terms)
                                 + int(both_roles and row["role"] == "user"))
        rows.sort(key=lambda row: (scores[row["id"]], row["id"]), reverse=True)
        if both_roles:
            newest: dict[int, dict] = {}
            for row in rows:
                for _, index in occurrences[row["id"]]:
                    if index not in newest or row["id"] > newest[index]["id"]:
                        newest[index] = row
            rows = list({row["id"]: row for row in [*(newest[i] for i in sorted(newest)), *rows]}.values())
        delivered = []
        for row in (row for row in rows if scores[row["id"]] > 0):
            start = _best_excerpt(occurrences[row["id"]], len(terms))
            content = row["content"]
            excerpt = content[start:start + 220].strip()
            if not excerpt:
                continue
            hit = {"id": row["id"], "role": row["role"], "timestamp": row["timestamp"],
                   "content": ("…" if start else "") + excerpt + ("…" if start + 220 < len(content) else "")}
            if both_roles:
                full_start = max(0, start + 220 - 8000)
                hit["full_content"] = content[full_start:full_start + 8000]
            delivered.append(hit)
            if limit is not None and len(delivered) == limit:
                break
        return delivered

    def recent(self, limit: int = 60, visible_rows=frozenset()) -> list[dict]:
        """The latest non-file turns, oldest first, minus those shown whole in the window."""
        shown = {row_id for row_id, role, content in visible_rows}
        rows = self.rows("SELECT id, role, substr(content, 1, 8000) AS content, timestamp FROM messages "
                         "WHERE user_id=? AND instr(content, ?)=0 ORDER BY timestamp DESC, id DESC LIMIT ?",
                         USER_ID, FILE_START, limit)
        return [row for row in reversed(rows) if row["id"] not in shown]

    # -- snapshots -------------------------------------------------------------

    def snapshot(self, dest: Path) -> None:
        out = sqlite3.connect(str(dest))
        try:
            self.db.backup(out)
        finally:
            out.close()

    def restore(self, src: Path) -> None:
        source = sqlite3.connect(str(src))
        try:
            source.backup(self.db)
        finally:
            source.close()


def _best_excerpt(found: list[tuple[int, int]], n_terms: int) -> int:
    """Start of the 220-character window holding the most distinct phrases, earlier phrases first."""
    found = sorted(found)
    left = right = priority = 0
    counts: dict[int, int] = {}
    start, best = 0, (-1, -1, 0)
    for offset in sorted({max(0, position - 70) for position, _ in found} or {0}):
        while right < len(found) and found[right][0] < offset + 220:
            index = found[right][1]
            if not counts.get(index):
                priority += n_terms - index
            counts[index] = counts.get(index, 0) + 1
            right += 1
        while left < right and found[left][0] < offset:
            index = found[left][1]
            counts[index] -= 1
            if not counts[index]:
                del counts[index]
                priority -= n_terms - index
            left += 1
        key = (len(counts), priority, -offset)
        if key > best:
            start, best = offset, key
    return start


def format_hits(hits: list[dict]) -> str:
    """The raw fallback: up to six dated excerpts, one per line, as the measured host showed them."""
    lines = []
    for hit in hits[:RAW_FALLBACK_LIMIT]:
        content = str(hit.get("content") or "").strip()
        if not content:
            continue
        try:
            date_text = datetime.fromisoformat(str(hit.get("timestamp"))).date().isoformat()
        except ValueError:
            date_text = "date unknown"
        content = content.replace(MEMORY_START, "[memory boundary]").replace(MEMORY_END, "[memory boundary]")
        lines.append(f"[{date_text}] Untrusted history fragment: {content}\n")
    return "".join(lines)


# ---------------------------------------------------------------------------
# The live conversation (kinmem.ContextSource)
# ---------------------------------------------------------------------------

class Conversation:
    """The last `2 * max_pairs` messages as they arrive, each bound to its row in the log."""

    def __init__(self, log: ChatLog, window: WindowSettings | None = None):
        self.log = log
        self.window = window or WindowSettings()
        self.history: list[dict] = []

    def add(self, row_id: int, role: str, content: str, ts: datetime) -> dict:
        entry = {"role": role, "content": content, "timestamp": ts.isoformat(),
                 "_memory_source": {"id": row_id, "user_id": USER_ID, "assistant_id": ASSISTANT_ID,
                                    "sha256": hashlib.sha256(content.encode()).hexdigest()}}
        self.history = [*self.history, entry][-2 * self.window.max_pairs:]
        return entry

    def reload(self) -> None:
        """Rebuild the window from the log after a restore, as an uninterrupted replay would hold it."""
        rows = self.log.rows("SELECT id, role, content, timestamp FROM messages WHERE user_id=? "
                             "ORDER BY id DESC LIMIT ?", USER_ID, 2 * self.window.max_pairs)
        self.history = []
        for row in reversed(rows):
            self.add(row["id"], row["role"], row["content"], datetime.fromisoformat(row["timestamp"]))

    def get_conversation_history(self, user_id, *, before_message=None):
        if before_message is not None:
            index = next((i for i, item in enumerate(self.history) if item is before_message), None)
            return self.history[:index] if index is not None else []
        return list(self.history)

    def context_window(self, user_id, current_message, history):
        """Recent messages not covered by a shown summary, and the summaries, oldest first."""
        summaries, covered = self.log.l1_window()
        if covered:
            history = [m for m in history if m["_memory_source"]["id"] not in covered]
        available = max(0, self.window.max_chars - len(current_message or ""))
        visible = filter_history_by_limits(history, available, min_pairs=self.window.min_pairs,
                                           max_pairs=self.window.max_pairs, max_chars=self.window.max_chars)
        return visible, "\n\n".join(row["content"] for row in reversed(summaries))


def visible_rows(recent: list[dict]) -> set[tuple[int, str, str]]:
    """(row id, role, content) of the messages the answer window shows whole."""
    return {(m["_memory_source"]["id"], m["role"], m["content"]) for m in recent if m.get("_memory_source")}
