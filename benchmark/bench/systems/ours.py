"""`ours`: kinmem through its public API, on the reference profile store.

1. The conversation with L1 summaries: inherited from `compressed` (kinmem's ContextCompressor).
2. Search over the uncompressed log with a model reading the hits: one cheap call picks search
   phrases, the host search returns every match of both roles plus the 60 latest turns, and
   `QueryMemorySynthesizer.synthesize` hands them to its `memory_raw_compact` reader.
3./4. Records (cards) and stories:
   * seeding: when the replay passes `ours_seed_at` the first profile is built from the
     user's messages so far (`bench.systems.seed`) and stored with
     `SQLiteProfileStore.create_profile`, as a host enables memory for a user;
   * growth: from then on every L1 summary queues a batch in the same SQLite transaction,
     and `compress_context_background` runs `update_from_compression` (the `writer` role),
     followed by story compaction (the `compaction` role) when the profile fills;
   * reading: `synthesize` selects records and story events for the question.
If synthesis returns no text the raw search hits are shown instead, in the host's raw format.

Profiles, archive, queue and log share one SQLite file (`host.sqlite`), so a checkpoint snapshot
is one consistent database copy.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from kinmem import MemorySettings, QueryMemoryStores

from bench import clock
from bench.dataset import parse_ts
from bench.host import USER_ID, format_hits
from bench.systems import memory_section
from bench.systems.plain_search import PlainSearch
from bench.systems.seed import Seeder

log = logging.getLogger("bench.ours")


class Ours(PlainSearch):
    id = "ours"
    query_memory = True

    #: Seeding reads the whole history; retrying it after every later message once it failed
    #: spends calls that build nothing.
    SEED_ATTEMPTS = 2
    #: Attempts at one queued batch during a drain that leave it at the head without a decision.
    NO_PROGRESS_ATTEMPTS = 4

    def __init__(self, ctx):
        self.events: list[dict] = []
        super().__init__(ctx)
        self.seed_at = parse_ts(ctx.cfg.get("ours_seed_at", "2025-12-21T23:59:59+03:00"))
        self.seed_tries = 0
        self.stops: list[dict] = []

    def memory_stores(self):
        settings = MemorySettings(
            raw_history_input_tokens=int(self.ctx.cfg.get("raw_history_input_tokens", 100_000)),
            profile_row_selection=bool(self.ctx.cfg.get("profile_row_selection", False)))
        self.stores = QueryMemoryStores(self.gateway, self.log.profiles, settings=settings, today=clock.today,
                                        events=self.record_event)
        return self.stores

    def record_event(self, component, event, **fields):
        """kinmem's diagnostic events (deferred and dropped batches) for the checkpoint state."""
        self.events.append({"component": component, "event": event, **fields})

    @property
    def synth(self):
        return self.stores.for_user(USER_ID)

    async def after_insert(self, message, row):
        # Seed before the compression that follows this message, so every later batch is queued.
        if self.synth is None and message.ts > self.seed_at and self.seed_tries < self.SEED_ATTEMPTS:
            await self.seed()

    async def checkpoint(self):
        if self.synth is None:
            await self.seed()
        await self.drain()

    async def seed(self):
        self.seed_tries += 1
        rows = self.log.rows("SELECT id, timestamp, content FROM messages WHERE user_id=? AND role='user' "
                             "AND content != '' ORDER BY timestamp, id", USER_ID)
        if not rows:
            return
        messages = [{"id": f"db:{r['id']}", "date": r["timestamp"][:10], "text": r["content"]} for r in rows]
        profile = await Seeder(self.gateway, USER_ID).build(messages)
        if profile is None:
            log.error("ours: seeding produced no records or no core ids (attempt %d of %d); without a profile "
                      "this is the raw path, not `ours`, and the checkpoint will be refused",
                      self.seed_tries, self.SEED_ATTEMPTS)
            return
        self.log.profiles.create_profile(USER_ID, profile)
        log.info("ours: profile seeded with %d records, %d stories", len(profile["records"]), len(profile["tracks"]))

    async def drain(self, limit: int = 2000):
        """Let the writer catch up with queued batches before the checkpoint's probes.

        A deferred batch waits `RETRY_SECONDS` of conversation time, which stands still at a
        checkpoint, so it is made due at once; kinmem still drops a batch after
        `max_failures` counted failures. A batch that stays at the head without a counted
        failure (repeated conflicts) is given up after NO_PROGRESS_ATTEMPTS and recorded,
        so it is never mistaken for a written one.
        """
        tries: dict[str, int] = {}
        for _ in range(limit):
            synth = self.synth
            if synth is None:
                return
            head = self.log.head()
            if head is None:
                return
            if tries.get(head["token"], 0) >= self.NO_PROGRESS_ATTEMPTS:
                self.stops.append({"batch": head["id"], "attempts": tries[head["token"]],
                                   "failures": head["failures"], "reason": "no_progress"})
                log.error("ours: drain stopped: batch %s still queued after %d attempts", head["id"],
                          tries[head["token"]])
                return
            tries[head["token"]] = tries.get(head["token"], 0) + 1
            self.log.release_deferred()
            await synth.update_from_compression(USER_ID, self.log)

    def queue_state(self) -> dict:
        queued = self.log.queued()
        events = [e for e in self.events if e["component"] == "memory.profile"]
        return {"pending": len(queued), "failures_counted": sum(q["failures"] for q in queued),
                "dropped": sum(e["event"] == "dropped" for e in events),
                "deferred": sum(e["event"] == "deferred" for e in events), "drain_stops": list(self.stops)}

    def memory_state(self) -> dict:
        """Whether the memory is whole enough to measure: a profile exists and the writer owes nothing.

        A batch kinmem dropped after max_failures is an outcome of the system and is reported,
        not owed; a batch still queued is owed.
        """
        state = dict(self.queue_state(), profile=self.synth is not None)
        state["incomplete"] = bool(not state["profile"] or state["pending"])
        if state["incomplete"]:
            log.error("ours: memory incomplete at this checkpoint: %s", json.dumps(state))
        return state

    # -- snapshots for --resume -------------------------------------------------

    def snapshot(self, dest):
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        self.log.snapshot(dest / "host.sqlite")
        (dest / "queue_state.json").write_text(json.dumps(self.memory_state(), ensure_ascii=False, indent=1),
                                               encoding="utf-8")

    @classmethod
    def snapshot_usable(cls, src) -> str | None:
        """None if this snapshot can be restored, else why not: it must hold a whole memory."""
        src = Path(src)
        for name in ("host.sqlite", "queue_state.json"):
            if not (src / name).exists():
                return f"missing {name}"
        state = json.loads((src / "queue_state.json").read_text(encoding="utf-8"))
        if state.get("incomplete"):
            return f"memory incomplete at snapshot time: {json.dumps(state)}"
        return None

    def restore(self, src) -> dict:
        """Put a checkpoint snapshot back instead of replaying the messages before it."""
        why = self.snapshot_usable(src)
        if why:
            raise ValueError(f"snapshot {src} not usable: {why}")
        self.log.restore(Path(src) / "host.sqlite")
        self.seed_tries = max(self.seed_tries, 1)   # the profile exists: never seed over it
        state = json.loads((Path(src) / "queue_state.json").read_text(encoding="utf-8"))
        return state

    # -- reading ------------------------------------------------------------------

    def part_of(self, synth, context: str, span: dict) -> str:
        """story / card for curated lines (matched against the profile), search for read hits."""
        kind = str(span.get("kind") or "unattributed")
        if kind != "curated":
            return "search" if kind.startswith("compact") else kind
        line = context[int(span.get("start", 0)):int(span.get("end", 0))]
        if any(e.get("event") and e["event"] in line for t in synth.tracks.values() for e in t.get("timeline") or []):
            return "story"
        if any(r.get("value") and r["value"] in line for r in synth.records.values()):
            return "card"
        return "curated"

    async def memory(self, question, asked_at, recent):
        hits, latest = await self.lookup(question, recent)
        text, ids = "", []
        synth = self.synth
        if synth is not None:
            result = await synth.synthesize(question, USER_ID, raw_fragments=hits, recent_fragments=latest)
            text = result.context
            ids = self.ids(s for span in result.provenance for s in span.get("source_ids", ()))
            for span in result.provenance:   # which part of memory supplied the text
                kind = self.part_of(synth, result.context, span)
                self.parts[kind] = self.parts.get(kind, 0) + int(span.get("end", 0)) - int(span.get("start", 0))
            self.parts["path:" + str(result.path)] = 1
        if not text.strip() and hits:
            text, ids = format_hits(hits), self.ids(h["id"] for h in hits[:6])
        text = text.strip()
        return (memory_section(text) if text else ""), ids


def build(system_id, ctx):
    return Ours(ctx)
