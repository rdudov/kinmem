"""Search over the user's own conversation: a model picks the phrases, the log is searched literally.

One SERVICE call (`search_keywords`) reads the new message with the last four turns and
returns the phrases under which the needed past could have been written down. The same
phrases, stored on a user message, are its keyword index: a later search matches them as
well as the text. Ranking, excerpts and the raw fallback lines are the ones the published
benchmark measured (`benchmark/METHOD.md`); the host only finds candidate rows
(`kinmem.contracts.SearchableLog.search_messages`).
"""

from __future__ import annotations

import json
import logging
import re
from bisect import bisect_right
from datetime import date, datetime
from typing import Callable, Iterable

from .contracts import SERVICE, ModelCall, ModelGateway
from .synthesis import QueryMemorySynthesizer
from .text import FILE_START, MEMORY_END, MEMORY_START

logger = logging.getLogger(__name__)

#: Field names say nothing about language: an English conversation must not get Russian
#: phrases because a field was called `keywords_ru`.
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
#: Total length of the phrases of one search.
SEARCH_QUERY_MAX_CHARS = 4096
#: Characters of one hit shown around its phrases.
EXCERPT_CHARS = 220
#: Characters of the whole message the reader gets beside the excerpt.
FULL_CONTENT_CHARS = 8000
#: Excerpts shown when no memory text came back: as many as the reader's own fallback cites.
RAW_FALLBACK_LIMIT = QueryMemorySynthesizer.RAW_FALLBACK_LIMIT
#: Messages before the new one that the phrase picker reads.
PHRASE_CONTEXT_MESSAGES = 4


def keyword_prompt(message: str, history: list[dict], today: date) -> str:
    recent = "\n".join(f"{'User' if m.get('role') == 'user' else 'Assistant'}: {str(m.get('content', ''))[:400]}"
                       for m in history[-PHRASE_CONTEXT_MESSAGES:])
    return (
        f"Today is {today.isoformat()}. Recent conversation:\n{recent or '(none)'}\n\n"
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


def history_search_terms(values: Iterable) -> list[str]:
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


async def search_phrases(gateway: ModelGateway, message: str, history: list[dict], *,
                         today: Callable[[], date] = date.today, user_id: str | None = None) -> dict:
    """One SERVICE call: {"main_topic", "keywords", "keywords_alt"} for this message. Empty on any failure.

    `history` is the conversation before the message, oldest first; the last `PHRASE_CONTEXT_MESSAGES` are read.
    """
    terms = {"main_topic": "", "keywords": [], "keywords_alt": []}
    reply = await gateway.complete(ModelCall(
        purpose="search_keywords", prompt=keyword_prompt(message, history, today()), model_class=SERVICE,
        max_tokens=256, temperature=0.0, user_id=user_id, json_schema=KEYWORDS_SCHEMA))
    try:
        match = re.search(r"\{.*\}", reply.content or "", re.S)
        parsed = json.loads(match.group()) if match else {}
    except ValueError as exc:
        logger.warning("search phrases not received: %r", exc)
        return terms
    if not isinstance(parsed, dict):
        return terms
    for field in ("keywords", "keywords_alt"):
        if isinstance(parsed.get(field), list):
            terms[field] = history_search_terms(parsed[field])
    if isinstance(parsed.get("main_topic"), str):
        terms["main_topic"] = parsed["main_topic"].strip()
    return terms


def phrase_order(terms: dict) -> list[str]:
    """Rank order of the search: keywords[0], keywords_alt[0], keywords[1], ..."""
    first, second = terms.get("keywords") or [], terms.get("keywords_alt") or []
    out = []
    for i in range(max(len(first), len(second))):
        out += [items[i] for items in (first, second) if i < len(items)]
    return out


def keyword_index(terms: dict) -> str:
    """The text stored as a message's keyword index: the topic and every phrase, one per line."""
    return "\n".join(value for value in [terms.get("main_topic") or "", *(terms.get("keywords") or ()),
                                         *(terms.get("keywords_alt") or ())] if value)


def rank_hits(rows: Iterable[dict], terms: list[str], *, both_roles: bool = True, limit: int | None = None,
              exclude_ids: Iterable[int] = ()) -> list[dict]:
    """Rank messages by the literal phrases they contain; return one excerpt per message.

    `rows` are candidates from the host (`id`, `timestamp`, `role`, `content`, `keywords`,
    optionally `memory_context_only`); rows matching no phrase, file bodies and `exclude_ids`
    are dropped here. `both_roles` with `limit=None` is the mode that feeds the reader: both
    roles, every match, the newest match of each phrase first, and up to 8000 characters of the
    full message beside each 220-character excerpt. Otherwise only the user's messages and at
    most `limit` of them.
    """
    terms = history_search_terms(terms)
    if not terms or (limit is not None and limit <= 0):
        return []
    excluded = set(exclude_ids)
    rows = [row for row in rows if row["id"] not in excluded and FILE_START not in str(row.get("content") or "")
            and (both_roles or row.get("role") == "user")]
    rows.sort(key=lambda row: (str(row.get("timestamp") or ""), row["id"]), reverse=True)
    rows = [row for row in rows if any(term in str(row.get(column) or "").casefold()
                                       for column in ("content", "keywords") for term in terms)]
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
        keywords = str(row.get("keywords") or "").casefold()
        scores[row["id"]] = (len({index for _, index in found}) * 3 + sum(term in keywords for term in terms)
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
        excerpt = content[start:start + EXCERPT_CHARS].strip()
        if not excerpt:
            continue
        hit = {"id": row["id"], "role": row["role"], "timestamp": row["timestamp"],
               "content": ("…" if start else "") + excerpt + ("…" if start + EXCERPT_CHARS < len(content) else "")}
        if row.get("memory_context_only"):
            hit["memory_context_only"] = True
        if both_roles:
            full_start = max(0, start + EXCERPT_CHARS - FULL_CONTENT_CHARS)
            hit["full_content"] = content[full_start:full_start + FULL_CONTENT_CHARS]
        delivered.append(hit)
        if limit is not None and len(delivered) == limit:
            break
    return delivered


def _best_excerpt(found: list[tuple[int, int]], n_terms: int) -> int:
    """Start of the 220-character window holding the most distinct phrases, earlier phrases first."""
    found = sorted(found)
    left = right = priority = 0
    counts: dict[int, int] = {}
    start, best = 0, (-1, -1, 0)
    for offset in sorted({max(0, position - 70) for position, _ in found} or {0}):
        while right < len(found) and found[right][0] < offset + EXCERPT_CHARS:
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
    """The raw fallback: up to six dated excerpts, one per line."""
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
