"""Initial load: a user's first profile, built from the whole conversation already in the log.

Kinmem learns from turns as they are summarized, and only once the user has a profile. A host
that enables memory for a user with a long history calls this once instead of storing a
hand-made profile with `create_profile`:

    plan = ProfileBootstrap(compressor, store).plan(user_id)     # no model calls
    profile = await ProfileBootstrap(compressor, store).run(user_id)

`run` holds the user's compression lock (background compression of that user waits; a reply
never does) and

1. summarizes the backlog: the unsummarized history, oldest first, in pieces of whole
   exchanges as large as one summary holds (20 messages and at most the window's 20,000
   characters), one `context_compression_l1` call (`WRITER`) each. No profile exists yet, so
   nothing is queued for the writer; the profile is built in step 2. The newest exchanges
   (at most what ordinary compression takes after a turn, plus the window) are left to it;
2. discovers facts: the user's own messages (`memory_context_only` ones are left out) in
   batches of up to 40,000 characters, one `memory_backfill_discovery` call each, four at a
   time, returning dated facts in one of fourteen sections and dated events of running topics;
3. merges records: per section with facts, one `memory_backfill_records` call per 60 facts
   merges repeated and contradicting facts into records and marks at most six core records;
4. builds stories: one `memory_backfill_tracks` call clusters event topics into at most 20
   stories of at most 40 events each;
5. fits the profile into the active-profile budget (middle events, then the oldest non-core
   records are dropped) and stores it with `store.create_profile`.

Steps 2-4 use model class `SERVICE` at temperature 0.

The rule: the profile is stored only if every user message of the history is covered by a usable
reply of every step; otherwise the load stays unfinished and can be resumed. `run` builds only
the first profile, so a profile missing part of the history would be final. The paths a message
could miss the profile by, and how each is closed:

- selection: the history is read whole, every row of every summary plus the unsummarized rows
  (`get_l1_aggregates`, `get_messages_by_aggregate_id`, `get_messages_without_aggregate`), not
  through `get_recent_messages`, which may leave out messages with a file block. A message's
  text is what the person wrote (`kinmem.text.authored_text`): a file block becomes
  `[attachment omitted]`, the text around it stays; a message of file blocks only, an empty one
  and a `memory_context_only` one have nothing of the user's to learn from;
- batching: every selected message is in exactly one discovery batch, a long one alone;
- replies: a reply is usable when it is one JSON object of its step's shape, described once in
  `REPLY_SHAPES` and checked by `check_reply`: discovery `{"facts": [...], "events": [...]}`,
  merging `{"records": [...]}`, stories `{"tracks": [...]}`, every item an object with each
  required field given, not null and of its type: a fact's `section`, `value`, `date` and
  `source_ids` (strings), an event's `topic`, `event`, `date` and `source_ids`, a record's
  `value` and `facts` (numbers), a story's `topics` (strings); `aliases`, when given, a list.
  Explicitly empty lists are a valid reply (nothing substantial). Any other reply is asked
  once more; if that one is unusable too, the run stops with RuntimeError and stores no profile;
- progress: only usable replies are kept, and a kept reply is checked again when it is reused
  (one saved by an older version may not be); an unusable one is asked anew;
- retries and failures: a failed or unusable request leaves the replies received before it
  kept and the profile unstored, so the next run sends only what is missing.

Within a usable reply the model decides what is substantial: an item without a known section,
a date, a source in its batch or enough text is not a fact, a fact no record names is merged
away. `fit_profile` then drops middle story events and the oldest non-core records only when
the profile is over the active-profile budget.

Cost and time. `plan` counts the calls before any is made: `summary_calls` (step 1) and
`discovery_calls` (step 2) exactly, `merge_calls` as an estimate of 14 (one per section), and one
story call. The run merges only the sections discovery found facts for, one call per 60 facts
of a section, so a section with none costs no call and a long one costs several. Each unusable reply adds a retry. Summaries run one after another, discovery four at a
time, so the time is about `(summary_calls + ceil(discovery_calls / 4) + merge_calls + 1)`
model latencies (`BootstrapPlan.seconds`). Summaries dominate: one call per 20 messages of
backlog, or per 20,000 characters when messages are long. Counted by `plan` for 2,000
messages (1,000 exchanges): about 100 summary and 3 discovery calls, some 20 minutes at 10 s
a call, with short messages (100 and 400 characters); 163 and 8 (30 minutes) at 300 and
3,000 characters; 489 and 50 (86 minutes) at 2,000 and 8,000. A history that compression
already kept up with needs no summary calls.

Resuming. Summaries are stored as they are made, so a run after a failure continues with the
backlog that is left. Every usable reply of steps 2-4 is put in `progress["replies"]`, keyed
by a digest of its request, and `save_progress(progress)` is called after each; pass the saved
`progress` to the next run and no request whose reply was received is sent again. A message
that arrived in between changes only the requests that contain it.

The prompts and steps are those of the profile the published benchmark measured (`ours`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Optional

from .contracts import SERVICE, ModelCall
from .l1 import ContextCompressor
from .synthesis import QueryMemorySynthesizer
from .text import authored_text

logger = logging.getLogger(__name__)

# Enough for all of one user's summaries through SearchableLog.get_l1_aggregates.
_ALL_SUMMARIES = 2**31 - 1

SECTIONS = [
    "identity", "family", "relationships", "work", "health", "hobbies",
    "preferences_values", "assets_finance", "location", "skills_projects",
    "plans_goals", "psychology", "physical", "history",
]

DISCOVERY_PROMPT = (
    "You are assembling long-term memory about the user from the user's own messages. "
    "Return only JSON: {\"facts\":[{\"section\":\"...\",\"subject\":\"...\",\"field\":\"...\","
    "\"value\":\"...\",\"status\":\"current|stable|past\",\"date\":\"YYYY-MM-DD\","
    "\"source_ids\":[\"db:1\"]}],\"events\":[{\"topic\":\"...\",\"date\":\"YYYY-MM-DD\","
    "\"event\":\"...\",\"source_ids\":[\"db:1\"]}]}. "
    f"section — one of: {', '.join(SECTIONS)}. "
    "facts — lasting information about the person (who they are, people close to them, work, "
    "health, hobbies, possessions, plans, values), not passing remarks and not requests to the "
    "assistant. "
    "events — dated steps of running topics: relationships, projects, trips, treatment. "
    "topic — a short name of the topic, in the same words for all of its events. "
    "value and event — at most 200 characters each, in the language of the messages, without "
    "retelling the conversation. "
    "Take date from the date of the message, source_ids — only ids of messages in this batch. "
    "If there is nothing substantial, return empty lists."
)
RECORDS_PROMPT = (
    "You are given a list of dated facts from one section of memory. Merge repetitions and "
    "contradictions into compact records: one record — one piece of information. Return only JSON "
    "{\"records\":[{\"subject\":\"...\",\"field\":\"...\",\"value\":\"...\","
    "\"status\":\"current|stable|past\",\"core\":true|false,\"facts\":[0,3]}]}, where facts — "
    "the numbers of the source facts that went into the record. Invent nothing: value must rest "
    "on the source values and be no longer than 200 characters. core=true only for information "
    "needed in almost any conversation: name, age, city, key roles."
)


def tracks_prompt(max_tracks: int) -> str:
    return (
        "You are given a list of topics with their event counts. Merge related topics into thematic "
        f"histories of the user, no more than {max_tracks}. Return only JSON "
        "{\"tracks\":[{\"title\":\"...\",\"kind\":\"relationship|project|health|travel|other\","
        "\"state\":\"active|paused|closed\",\"aliases\":[\"...\"],\"why_important\":\"...\","
        "\"topics\":[\"source topic\"]}]}. Every source topic goes into at most one "
        "history; minor topics may be left out. why_important — one sentence."
    )


@dataclass(frozen=True)
class BootstrapSettings:
    batch_chars: int = 40_000
    discovery_max_tokens: int = 6_000
    concurrency: int = 4
    section_batch_facts: int = 60
    max_tracks: int = 20
    max_events_per_track: int = 40


@dataclass(frozen=True)
class BootstrapPlan:
    """The model calls `ProfileBootstrap.run` will make, counted from the log without calling a model."""

    backlog_messages: int     # unsummarized messages in the log
    summary_calls: int        # context_compression_l1 (WRITER), one after another; exact
    user_messages: int        # the user's own messages the profile is built from
    user_chars: int
    discovery_calls: int      # memory_backfill_discovery (SERVICE), `concurrency` at a time; exact
    merge_calls: int          # memory_backfill_records (SERVICE); see the module docstring
    story_calls: int          # memory_backfill_tracks (SERVICE)
    concurrency: int

    @property
    def model_calls(self) -> int:
        return self.summary_calls + self.discovery_calls + self.merge_calls + self.story_calls

    def seconds(self, per_call: float = 10.0) -> float:
        """Expected duration when one model call takes `per_call` seconds (no retries)."""
        if not self.user_messages:
            return self.summary_calls * per_call
        rounds = math.ceil(self.discovery_calls / max(1, self.concurrency))
        return (self.summary_calls + rounds + self.merge_calls + self.story_calls) * per_call


def parse_json_object(text: str) -> dict:
    cleaned = str(text or "").strip()
    fence = cleaned.find("```")
    if fence >= 0:
        cleaned = re.sub(r"^```(?:json)?", "", cleaned[fence:]).rsplit("```", 1)[0].strip()
    start = cleaned.find("{")
    if start < 0:
        raise ValueError("no JSON object in the reply")
    value, _end = json.JSONDecoder().raw_decode(cleaned[start:])
    if not isinstance(value, dict):
        raise ValueError("the reply is not a JSON object")
    return value


# A scalar the load turns into text: a model may write a number (an age, a year) where a string is asked for.
TEXT = (str, int, float)


@dataclass(frozen=True)
class ItemShape:
    """The fields of one item of a reply list: `required` must be given and not null, `optional`
    ones (which have a default) may be left out or null. A type is a class or tuple of classes, or
    `[type]` for a list of that type; a list may be empty."""

    required: dict
    optional: dict = field(default_factory=dict)


# The one description of a usable reply of each step: its lists (each may be empty: nothing
# substantial) and the shape of their items. A required field is what the step cannot use an item
# without: the item's text, date and the ids or numbers that tie it to the step's input.
REPLY_SHAPES: dict[str, dict[str, ItemShape]] = {
    "memory_backfill_discovery": {
        "facts": ItemShape({"section": str, "value": TEXT, "date": str, "source_ids": [str]}),
        "events": ItemShape({"topic": TEXT, "event": TEXT, "date": str, "source_ids": [str]}),
    },
    "memory_backfill_records": {"records": ItemShape({"value": TEXT, "facts": [int]})},
    "memory_backfill_tracks": {"tracks": ItemShape({"topics": [str]}, {"aliases": [TEXT]})},
}


def _fits(value, kind) -> bool:
    if isinstance(kind, list):
        return isinstance(value, list) and all(_fits(element, kind[0]) for element in value)
    kinds = kind if isinstance(kind, tuple) else (kind,)
    return isinstance(value, kinds) and (bool in kinds or not isinstance(value, bool))


def check_reply(purpose: str, payload: dict) -> None:
    """Raise ValueError unless `payload` is a usable reply of step `purpose` (see REPLY_SHAPES)."""
    for key, shape in REPLY_SHAPES[purpose].items():
        items = payload.get(key)
        if not isinstance(items, list):
            raise ValueError(f"no {key} list")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"an item of {key} is not an object")
            for name, kind in shape.required.items():
                if item.get(name) is None:
                    raise ValueError(f"an item of {key} has no {name}")
                if not _fits(item[name], kind):
                    raise ValueError(f"{name} of an item of {key} has the wrong type")
            for name, kind in shape.optional.items():
                if item.get(name) is not None and not _fits(item[name], kind):
                    raise ValueError(f"{name} of an item of {key} has the wrong type")


def batch_messages(messages: list[dict], batch_chars: int) -> list[list[dict]]:
    batches, current, size = [], [], 0
    for message in messages:
        if current and size + len(message["text"]) > batch_chars:
            batches.append(current)
            current, size = [], 0
        current.append(message)
        size += len(message["text"])
    return batches + [current] if current else batches


def _clean(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


class _Seeder:
    """One user's messages turned into records, core ids and stories."""

    def __init__(self, gateway, user_id: str, settings: BootstrapSettings, progress: dict,
                 save_progress: Callable[[dict], None]):
        self.gateway, self.user_id, self.settings = gateway, user_id, settings
        self.replies = progress.setdefault("replies", {})
        self.progress, self.save_progress = progress, save_progress
        self.calls = 0

    async def ask(self, prompt: str, system_prompt: str, purpose: str, max_tokens: int) -> dict:
        """The usable reply to this request (`check_reply`), received now or saved by an earlier run."""
        # A reply already received for exactly this request (an earlier, interrupted run) is reused.
        key = hashlib.sha256(json.dumps([purpose, system_prompt, prompt, max_tokens]).encode()).hexdigest()
        if key in self.replies:
            try:
                check_reply(purpose, self.replies[key])
                return self.replies[key]
            except ValueError as exc:
                logger.warning("unusable saved reply (%s): %s; asking again", purpose, exc)
                del self.replies[key]
        for attempt in (1, 2):
            self.calls += 1
            reply = await self.gateway.complete(ModelCall(
                purpose=purpose, prompt=prompt, system_prompt=system_prompt, model_class=SERVICE,
                max_tokens=max_tokens, temperature=0.0, user_id=self.user_id))
            try:
                payload = parse_json_object(reply.content)
                check_reply(purpose, payload)
            except (ValueError, json.JSONDecodeError) as exc:
                logger.warning("unusable reply (%s, attempt %s): %s", purpose, attempt, exc)
                continue
            self.replies[key] = payload
            self.save_progress(self.progress)
            return payload
        raise RuntimeError(f"no usable {purpose} reply after a retry; run the initial load again to continue")

    async def build(self, messages: list[dict]) -> dict | None:
        """messages: {"id": "db:<row>", "date": "YYYY-MM-DD", "text"}. Returns a profile or None."""
        facts, events = await self.discover(batch_messages(messages, self.settings.batch_chars))
        records, core_ids = await self.build_records(facts)
        tracks = await self.build_tracks(events)
        if not records or not core_ids:
            return None
        return fit_profile(records, core_ids, tracks, QueryMemorySynthesizer.MAX_ACTIVE_STORE_BYTES)

    async def discover(self, batches: list[list[dict]]) -> tuple[list[dict], list[dict]]:
        semaphore = asyncio.Semaphore(max(1, self.settings.concurrency))
        facts: list[dict] = []
        events: list[dict] = []

        async def run(batch: list[dict]) -> None:
            allowed = {message["id"] for message in batch}
            async with semaphore:
                payload = await self.ask(json.dumps({"messages": batch}, ensure_ascii=False), DISCOVERY_PROMPT,
                                         "memory_backfill_discovery", self.settings.discovery_max_tokens)
            facts.extend(self._facts(payload.get("facts"), allowed))
            events.extend(self._events(payload.get("events"), allowed))

        tasks = [asyncio.ensure_future(run(batch)) for batch in batches]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            # Nothing of a failed run keeps calling models in the background.
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        facts.sort(key=lambda item: (item["dates"][0], item["source_ids"][0]))
        events.sort(key=lambda item: (item["date"], item["source_ids"][0]))
        return facts, events

    @staticmethod
    def _provenance(item: dict, allowed: set[str]):
        date = str(item.get("date") or "")[:10]
        sources = [str(value) for value in (item.get("source_ids") or []) if str(value) in allowed]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not sources:
            return None
        return date, sources[:3]

    def _facts(self, raw, allowed: set[str]) -> list[dict]:
        cleaned = []
        for item in raw or []:
            if not isinstance(item, dict) or str(item.get("section")) not in SECTIONS:
                continue
            provenance = self._provenance(item, allowed)
            value = _clean(item.get("value"), 200)
            if provenance is None or len(value) < 3:
                continue
            date, sources = provenance
            cleaned.append({"section": str(item["section"]), "subject": _clean(item.get("subject") or "User", 60),
                            "field": _clean(item.get("field") or "detail", 60), "value": value,
                            "status": str(item.get("status") or "current"), "dates": [date], "source_ids": sources})
        return cleaned

    def _events(self, raw, allowed: set[str]) -> list[dict]:
        cleaned = []
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            provenance = self._provenance(item, allowed)
            event, topic = _clean(item.get("event"), 200), _clean(item.get("topic"), 80)
            if provenance is None or len(event) < 8 or not topic:
                continue
            date, sources = provenance
            cleaned.append({"topic": topic, "date": date, "event": event, "source_ids": sources})
        return cleaned

    async def build_records(self, facts: list[dict]) -> tuple[list[dict], list[str]]:
        records: list[dict] = []
        core: list[str] = []
        size = max(10, self.settings.section_batch_facts)
        for section in SECTIONS:
            section_facts = [fact for fact in facts if fact["section"] == section]
            for start in range(0, len(section_facts), size):   # a long section is merged in ordered chunks
                chunk = section_facts[start:start + size]
                payload = await self.ask(json.dumps({"section": section, "facts": [
                    {"n": n, "subject": f["subject"], "field": f["field"], "value": f["value"],
                     "status": f["status"], "date": f["dates"][0]} for n, f in enumerate(chunk)]},
                    ensure_ascii=False), RECORDS_PROMPT, "memory_backfill_records", 4_000)
                for item in payload.get("records") or []:
                    if not isinstance(item, dict):
                        continue
                    merged = [chunk[n] for n in item.get("facts") or [] if isinstance(n, int) and 0 <= n < len(chunk)]
                    value = _clean(item.get("value"), 200)
                    if not merged or len(value) < 3:
                        continue
                    record_id = f"r{len(records) + 1:03d}"
                    records.append({
                        "id": record_id, "section": section,
                        "subject": _clean(item.get("subject") or merged[0]["subject"], 60),
                        "field": _clean(item.get("field") or merged[0]["field"], 60), "value": value,
                        "status": str(item.get("status") or merged[0]["status"]),
                        "dates": sorted({f["dates"][0] for f in merged}),
                        "source_ids": sorted({s for f in merged for s in f["source_ids"]})[:6],
                    })
                    if item.get("core") is True:
                        core.append(record_id)
        if not core:
            core = [record["id"] for record in records if record["section"] == "identity"]
        return records, core[:6]

    async def build_tracks(self, events: list[dict]) -> list[dict]:
        topics = defaultdict(list)
        for event in events:
            topics[event["topic"]].append(event)
        ordered = sorted(topics, key=lambda topic: (-len(topics[topic]), topic))
        payload = await self.ask(json.dumps({"topics": [{"topic": t, "events": len(topics[t])} for t in ordered]},
                                            ensure_ascii=False),
                                 tracks_prompt(self.settings.max_tracks), "memory_backfill_tracks", 4_000)
        tracks, used = [], set()
        for item in payload.get("tracks") or []:
            if not isinstance(item, dict):
                continue
            chosen = [t for t in item.get("topics") or [] if t in topics and t not in used]
            if not chosen:
                continue
            used.update(chosen)
            track_id = f"t{len(tracks) + 1:02d}"
            timeline = sorted((e for t in chosen for e in topics[t]), key=lambda e: (e["date"], e["source_ids"][0]))
            keep = self.settings.max_events_per_track
            if len(timeline) > keep:   # keep the start and the end of a long story
                timeline = timeline[:keep // 2] + timeline[-(keep - keep // 2):]
            tracks.append({
                "id": track_id, "title": _clean(item.get("title") or chosen[0], 80),
                "aliases": [_clean(alias, 40) for alias in item.get("aliases") or []][:6],
                "kind": str(item.get("kind") or "other"), "state": str(item.get("state") or "active"),
                "why_important": _clean(item.get("why_important"), 200),
                "timeline": [{"id": f"{track_id}-e{n + 1:03d}", "date": e["date"], "source_ids": e["source_ids"],
                              "event": e["event"]} for n, e in enumerate(timeline)],
            })
            if len(tracks) == self.settings.max_tracks:
                break
        return tracks


class ProfileBootstrap:
    """Build a user's first profile from the log, on the host's compressor and profile store.

    `compressor` is the host's ContextCompressor (its log must implement SearchableLog, of which
    the load uses `get_l1_aggregates`);
    `store` is the ProfileStore with `create_profile` (`SQLiteProfileStore` has it).
    """

    def __init__(self, compressor: ContextCompressor, store, *, settings: BootstrapSettings | None = None,
                 progress: dict | None = None, save_progress: Callable[[dict], None] | None = None) -> None:
        self.compressor = compressor
        self.log = compressor.database_manager
        self.store = store
        self.settings = settings or BootstrapSettings()
        self.progress = progress if progress is not None else {}
        self.save_progress = save_progress or (lambda _progress: None)

    def _backlog(self, pending: list[dict]) -> int:
        """Rows of `pending` to summarize next while it is a backlog, else 0.

        Whole exchanges from the oldest, as many as one summary holds (the compressor's
        `L1_MESSAGES_THRESHOLD` messages and the window's `max_chars`), at least one exchange,
        never beyond the prefix ordinary compression would take.
        """
        compressor = self.compressor
        cut = compressor._prefix_cut(pending)
        if compressor._exchanges(pending[:cut]) <= compressor._window().max_pairs:
            return 0
        starts = [i for i, row in enumerate(pending[:cut]) if row["role"] == "user"][1:] + [cut]
        chunk, chars = starts[0], sum(len(row.get("content", "")) for row in pending[:starts[0]])
        for end in starts[1:]:
            more = sum(len(row.get("content", "")) for row in pending[chunk:end])
            if end > compressor.L1_MESSAGES_THRESHOLD or chars + more > compressor._window().max_chars:
                break
            chunk, chars = end, chars + more
        return chunk

    def _history(self, user_id: str) -> list[dict]:
        """Every row of the user's log, oldest first, file blocks included."""
        # Unsummarized rows first: a row summarized in between then shows up twice, never not at all.
        rows = {row["id"]: row for row in self.log.get_messages_without_aggregate(user_id)}
        for summary in self.log.get_l1_aggregates(user_id, _ALL_SUMMARIES):
            rows.update((row["id"], row) for row in self.log.get_messages_by_aggregate_id(summary["id"]))
        return sorted(rows.values(), key=lambda row: (str(row["timestamp"]), row["id"]))

    def _user_messages(self, user_id: str) -> list[dict]:
        messages = []
        for row in self._history(user_id):
            if row["role"] != "user" or row.get("memory_context_only"):
                continue
            text, _unclosed = authored_text(row["content"])
            if text:
                messages.append({"id": f"db:{row['id']}", "date": str(row["timestamp"])[:10], "text": text})
        return messages

    def plan(self, user_id: str) -> BootstrapPlan:
        user_id = str(user_id)
        pending = self.compressor._pending_snapshot(user_id, [])
        backlog, summaries = len(pending), 0
        while chunk := self._backlog(pending):
            pending = pending[chunk:]
            summaries += 1
        messages = self._user_messages(user_id)
        return BootstrapPlan(
            backlog_messages=backlog, summary_calls=summaries, user_messages=len(messages),
            user_chars=sum(len(m["text"]) for m in messages),
            discovery_calls=len(batch_messages(messages, self.settings.batch_chars)),
            merge_calls=len(SECTIONS) if messages else 0, story_calls=1 if messages else 0,
            concurrency=self.settings.concurrency)

    async def run(self, user_id: str) -> Optional[dict]:
        """Summarize the backlog, build the profile and store it; return it.

        Returns None and stores nothing when the history yields no records or no core
        record. Raises ValueError if the user already has a profile, and RuntimeError, with
        no profile stored, if a summary could not be stored or a model reply stayed unusable
        after its retry (run again with the saved `progress` to continue).
        """
        user_id = str(user_id)
        if self.store.load_profile(user_id) is not None:
            raise ValueError("the user already has a profile; the initial load builds only the first one")
        compressor = self.compressor
        compressor._bootstrapping.add(user_id)
        try:
            async with compressor._lock(user_id):
                while True:
                    pending = compressor._pending_snapshot(user_id, [])
                    chunk = self._backlog(pending)
                    if not chunk:
                        break
                    summary = await compressor._create_level1_aggregate(
                        user_id, pending[:chunk], self.log.get_latest_l1_aggregate(user_id))
                    if not summary:
                        raise RuntimeError("an initial-load summary was not stored; run again to continue")
                messages = self._user_messages(user_id)
                if not messages:
                    return None
                seeder = _Seeder(compressor.gateway, user_id, self.settings, self.progress, self.save_progress)
                profile = await seeder.build(messages)
                if profile is None:
                    logger.warning("Initial load for %s found no records or no core record; no profile stored",
                                   user_id)
                    return None
                self.store.create_profile(user_id, profile)
                logger.info("Initial load for %s: %d records, %d stories", user_id, len(profile["records"]),
                            len(profile["tracks"]))
                return profile
        finally:
            compressor._bootstrapping.discard(user_id)


def fit_profile(records: list[dict], core_ids: list[str], tracks: list[dict], budget: int) -> dict:
    """Drop middle events, then the oldest non-core records, until the profile fits `budget` bytes."""
    records = list(records)
    tracks = [dict(track, timeline=list(track["timeline"])) for track in tracks]

    def payload() -> dict:
        return {"core_ids": core_ids, "records": records, "tracks": tracks}

    while len(json.dumps(payload(), ensure_ascii=False, separators=(",", ":")).encode()) > budget:
        longest = max((t for t in tracks if len(t["timeline"]) > 2), key=lambda t: len(t["timeline"]), default=None)
        if longest is not None:
            longest["timeline"].pop(len(longest["timeline"]) // 2)
            for n, event in enumerate(longest["timeline"]):
                event["id"] = f"{longest['id']}-e{n + 1:03d}"
            continue
        droppable = [r for r in records if r["id"] not in core_ids]
        if not droppable:
            raise ValueError("the profile does not fit even without optional records")
        records.remove(min(droppable, key=lambda r: (r["dates"][-1], r["id"])))
    return payload()
