"""The first profile of `ours`: built once from the user's own messages so far.

Kinmem never creates a profile by itself; the host seeds one (`SQLiteProfileStore.create_profile`)
when memory is enabled for a user, and from then on the writer keeps it current. The replay
seeds at `ours_seed_at` the way the measured host's backfill script did:

1. discover: batches of up to 40,000 characters of user messages -> dated facts (in one of
   fourteen sections) and dated events of running topics;
2. records: per section, merge repeated and contradicting facts into records and mark at most
   six core records;
3. tracks: cluster event topics into at most 20 stories of at most 40 events each;
4. fit: drop middle events, then the oldest non-core records, until the profile fits
   kinmem's active-profile budget.

All calls go to the `cheap` role (model class SERVICE). An unparsable reply is asked once more.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass

from kinmem import SERVICE, ModelCall, QueryMemorySynthesizer

log = logging.getLogger("bench.seed")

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
class SeedSettings:
    batch_chars: int = 40_000
    discovery_max_tokens: int = 6_000
    concurrency: int = 4
    section_batch_facts: int = 60
    max_tracks: int = 20
    max_events_per_track: int = 40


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


class Seeder:
    """One user's messages turned into records, core ids and stories."""

    def __init__(self, gateway, user_id: str, settings: SeedSettings = SeedSettings()):
        self.gateway, self.user_id, self.settings = gateway, user_id, settings

    async def ask(self, prompt: str, system_prompt: str, purpose: str, max_tokens: int) -> dict | None:
        for attempt in (1, 2):
            reply = await self.gateway.complete(ModelCall(
                purpose=purpose, prompt=prompt, system_prompt=system_prompt, model_class=SERVICE,
                max_tokens=max_tokens, temperature=0.0, user_id=self.user_id))
            try:
                return parse_json_object(reply.content)
            except (ValueError, json.JSONDecodeError) as exc:
                log.warning("unusable reply (%s, attempt %s): %s", purpose, attempt, exc)
        return None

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
            if payload:
                facts.extend(self._facts(payload.get("facts"), allowed))
                events.extend(self._events(payload.get("events"), allowed))

        await asyncio.gather(*(run(batch) for batch in batches))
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
                for item in (payload or {}).get("records") or []:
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
        for item in (payload or {}).get("tracks") or []:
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
