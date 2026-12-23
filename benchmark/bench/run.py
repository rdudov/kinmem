"""Replay the log through memory systems, ask questions at checkpoints, answer, judge.

    python -m bench.run --config config.example.toml --dataset dataset/en --systems ours --run-id pilot

Resume-safe: results live in <results-dir>/<run_id>/results.sqlite; a rerun skips
(user, system, question) rows that already exist, and every LLM response is
cached by request hash in the --cache database, so a repeated replay is free.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import time
from importlib.metadata import version
from pathlib import Path

from bench import judge as judging
from bench.clock import NOW
from bench.dataset import Message, Question, UserData, cutoffs, load_dataset, validate
from bench.llm import (COUNTER, LLMClient, LLMError, approx_tokens, load_config, supersede_usage,
                      tags)
from bench.systems import SYSTEM_IDS, Ctx, MemoryBlock, create

BENCH = Path(__file__).resolve().parent
DEFAULT_CHECKPOINTS = {"C1": "2026-02-28T23:59:59+03:00", "C2": "2026-07-31T23:59:59+03:00",
                       "C3": "2026-11-30T23:59:59+03:00"}
log = logging.getLogger("bench.run")

RESULTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS results (user TEXT, system TEXT, qid TEXT, category TEXT, checkpoint TEXT,
    abstain INT, asked_at TEXT, memory_chars INT, memory_tokens INT, recall_ms REAL, recall_calls TEXT,
    evidence_block INT, evidence_context INT, answer TEXT, answer_in INT, answer_out INT,
    score REAL, abstained INT, hallucination INT, rationale TEXT, judge_raw TEXT, note TEXT,
    PRIMARY KEY (user, system, qid));
CREATE TABLE IF NOT EXISTS blocks (user TEXT, system TEXT, qid TEXT, text TEXT, source_ids TEXT,
    parts TEXT, window_ids TEXT, PRIMARY KEY (user, system, qid));
CREATE TABLE IF NOT EXISTS replay (user TEXT, system TEXT, checkpoint TEXT, messages INT, user_turns INT,
    seconds REAL, PRIMARY KEY (user, system, checkpoint));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS expected (user TEXT, system TEXT, qid TEXT, PRIMARY KEY (user, system, qid));
CREATE TABLE IF NOT EXISTS judge2 (user TEXT, system TEXT, qid TEXT, score REAL, rationale TEXT,
    PRIMARY KEY (user, system, qid));
CREATE TABLE IF NOT EXISTS failures (ts REAL, user TEXT, system TEXT, qid TEXT, stage TEXT, error TEXT);
"""


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").casefold().replace("ё", "е")).strip()


def evidence_present(q: Question, by_id: dict[str, Message], block_norm: str, ids: set[str]) -> bool:
    """Deterministic: an evidence id is cited, or a >=40-char normalized piece of its text is in the block."""
    if ids.intersection(q.evidence_ids):
        return True
    for ev in q.evidence_ids:
        text = norm(by_id[ev].text) if ev in by_id else ""
        if len(text) < 40:
            if len(text) >= 15 and text in block_norm:
                return True
            continue
        starts = list(range(0, len(text) - 40 + 1, 20)) + [len(text) - 40]
        if any(text[i:i + 40] in block_norm for i in starts):
            return True
    return False


def sample(questions: list[Question], n: int | None) -> list[Question]:
    """Deterministic subset spread over categories (round robin in hash order).

    A question marked "skip" in the dataset is dropped first: v3 probes whose gold
    could not be fitted to the generated reply are disabled that way, not deleted.
    """
    questions = [q for q in questions if not q.extra.get("skip")]
    if not n or n >= len(questions):
        return questions
    by_cat: dict[str, list[Question]] = {}
    for q in sorted(questions, key=lambda q: hashlib.sha1(q.id.encode()).hexdigest()):
        by_cat.setdefault(q.category, []).append(q)
    picked: list[Question] = []
    while len(picked) < n:
        for cat in sorted(by_cat):
            if by_cat[cat] and len(picked) < n:
                picked.append(by_cat[cat].pop(0))
    return picked


class Runner:
    def __init__(self, args, cfg: dict):
        self.args, self.cfg = args, cfg
        run_cfg = cfg.get("run", {})
        self.cutoffs = cutoffs(run_cfg.get("checkpoints", DEFAULT_CHECKPOINTS))
        self.window = int(run_cfg.get("window", 30))
        self.answer_max_tokens = int(run_cfg.get("answer_max_tokens", 1000))
        self.judge_max_tokens = int(run_cfg.get("judge_max_tokens", judging.JUDGE_MAX_TOKENS))
        self.max_prompt_tokens = int(run_cfg.get("max_answer_prompt_tokens", 400_000))
        self.dir = Path(args.results_dir) / args.run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.dir / "results.sqlite"), timeout=60)
        self.db.executescript(RESULTS_SCHEMA)
        self.client = LLMClient(cfg, args.cache, usage_db=self.dir / "results.sqlite")
        self.incomplete_memory = False
        self.frame = judging.rumba_messages if args.protocol == "rumba" else judging.pierre_messages

    def write_meta(self, systems, users=()):
        # the evidence ids travel with the run so the report can tell a probe that needed
        # memory from one whose evidence was still sitting in the answer window
        # the plain last-`window` messages before each probe: one window for the whole run, so the
        # report can say whether a probe needed memory without that depending on which systems ran
        def recent_ids(u, q):
            # the replay stops at the checkpoint, not at the moment the probe is asked: measuring
            # the window at asked_at let 38 later messages into it and moved four probes' group
            cut = self.cutoffs[q.checkpoint]
            before = [m for m in u.messages if m.ts <= cut]
            return [m.id for m in before[-self.window:]]

        meta = {"questions": [{"id": q.id, "user": u.user, "evidence_ids": list(q.evidence_ids),
                               "recent_ids": recent_ids(u, q)}
                              for u in users for q in u.questions],
                "protocol": self.args.protocol, "systems": systems, "dataset": str(self.args.dataset),
                "messages": str(self.args.messages or ""), "window": self.window,
                "checkpoints": {k: v.isoformat() for k, v in self.cutoffs.items() if k != "END"},
                "models": {r: c["backend"] + ":" + c["model"] for r, c in self.cfg["roles"].items()},
                "kinmem_version": version("kinmem"),
                "argv": " ".join(sys.argv[1:])}
        for k, v in meta.items():
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, json.dumps(v, ensure_ascii=False)))
        self.db.commit()

    def resume_plan(self, user: UserData, system_id: str) -> dict:
        """Checkpoints of an interrupted run whose snapshots can be restored.

        Only checkpoints this run already replayed (a `replay` row and a usable snapshot, in order
        from the first one) qualify: a gap means the memory after it was built on messages we would
        then skip. A system without restore() resumes nothing.
        """
        plan: dict = {}
        if system_id != "ours":        # the only system with durable memory to restore
            return plan
        from bench.systems.ours import Ours
        for ck in sorted(self.cutoffs, key=lambda c: self.cutoffs[c]):
            if ck == "END":
                continue
            row = self.db.execute("SELECT messages FROM replay WHERE user=? AND system=? AND checkpoint=?",
                                  (user.user, system_id, ck)).fetchone()
            src = self.dir / "snapshots" / user.user / system_id / ck
            if row is None or not src.exists():
                break
            why = Ours.snapshot_usable(src)
            if why:
                log.warning("%s/%s: checkpoint %s not resumable: %s", user.user, system_id, ck, why)
                break
            plan[ck] = src
        return plan

    async def run_system(self, user: UserData, questions: list[Question], system_id: str):
        done = {r[0] for r in self.db.execute("SELECT qid FROM results WHERE user=? AND system=?",
                                              (user.user, system_id))}
        todo = [q for q in questions if q.id not in done]
        if self.args.memory_only:
            # Build (or finish building) the memory and snapshot every checkpoint, ask nothing.
            # The answer model and the judges run on a quota that the write path does
            # not share, so a run blocked on them can still get its memory to the last checkpoint;
            # a later --resume then asks the questions against exactly these snapshots.
            todo = []
        elif not todo:
            log.info("%s/%s: all %d questions done", user.user, system_id, len(questions))
            return
        last = max(self.cutoffs[q.checkpoint] for q in (todo or questions))
        # Every checkpoint up to the last needed one replays its checkpoint() hook, so a resumed
        # run builds the same memory as an uninterrupted one; questions are asked only where missing.
        checkpoints = sorted((c for c in {q.checkpoint for q in questions} if self.cutoffs[c] <= last),
                             key=lambda c: self.cutoffs[c])
        # A replay normally starts from scratch: the work of an interrupted one (write path and
        # unfinished questions) is about to be redone, so its usage rows leave the logical slice
        # and cost tables count every compared call exactly once. They are retired, not deleted:
        # those requests were made and paid for, and the spend history and the call budget of a
        # resumed run both rest on them.
        # With --resume the memory of already-snapshotted checkpoints is restored instead of rebuilt
        # (the writer runs as in production, uncached, so rebuilding it is neither free
        # nor identical). Then only the discarded tail after the last restored snapshot is retired.
        resume = self.resume_plan(user, system_id) if self.args.resume else {}
        if resume:
            cut = max(path.stat().st_mtime for path in resume.values())
            retired = supersede_usage(self.db, "user=? AND system=? AND phase IN ('ingest','checkpoint')"
                                      " AND ts > ?", (user.user, system_id, cut))
        else:
            retired = supersede_usage(self.db, "user=? AND system=? AND phase IN ('ingest','checkpoint')",
                                      (user.user, system_id))
        if todo:
            qids = ",".join("?" * len(todo))
            retired += supersede_usage(self.db, f"user=? AND system=? AND qid IN ({qids})",
                                       (user.user, system_id, *(q.id for q in todo)))
        if retired:
            log.info("%s/%s: %d usage rows of the discarded attempt kept as superseded",
                     user.user, system_id, retired)
        workdir = self.dir / "work" / user.user / system_id
        shutil.rmtree(workdir, ignore_errors=True)
        workdir.mkdir(parents=True)
        ctx = Ctx(self.client, workdir, self.cfg.get("systems", {}), user.user)
        system = create(system_id, ctx)
        by_id = {m.id: m for m in user.messages}
        i, started = 0, time.monotonic()
        with tags(system=system_id, user=user.user):
            for ck in checkpoints:
                restored = ck in resume
                if restored:
                    # Restore this checkpoint's memory instead of replaying the messages before it,
                    # and keep its own snapshot: the questions are asked against exactly the profile
                    # that was taken there, and checkpoint() has already run inside it.
                    i = self.db.execute("SELECT messages FROM replay WHERE user=? AND system=? AND checkpoint=?",
                                        (user.user, system_id, ck)).fetchone()[0]
                    state = system.restore(resume[ck])
                    mapped = system.rebuild_row_map(user.messages[:i])
                    log.info("%s/%s: checkpoint %s restored from %s (%d messages, %d mapped, %s)",
                             user.user, system_id, ck, resume[ck], i, mapped, json.dumps(state))
                else:
                    with tags(phase="ingest"):
                        while i < len(user.messages) and user.messages[i].ts <= self.cutoffs[ck]:
                            token = NOW.set(user.messages[i].ts)
                            try:
                                await system.ingest(user.messages[i])
                            finally:
                                NOW.reset(token)
                            i += 1
                    with tags(phase="checkpoint"):
                        token = NOW.set(user.messages[i - 1].ts if i else None)
                        try:
                            await system.checkpoint()
                        finally:
                            NOW.reset(token)
                    # keep the memory as it stood at this checkpoint, outside work/ (wiped on rerun)
                    snap = getattr(system, "snapshot", None)
                    if snap is not None:
                        snap(self.dir / "snapshots" / user.user / system_id / ck)
                ingested = user.messages[:i]
                # a system whose own memory did not finish writing is not the system being compared:
                # record what it still owed at this checkpoint, and say so loudly
                if not restored:
                    self.db.execute("INSERT OR REPLACE INTO replay VALUES (?,?,?,?,?,?)",
                                    (user.user, system_id, ck, i, sum(m.role == "user" for m in ingested),
                                     time.monotonic() - started))
                    self.db.commit()
                    log.info("%s/%s: checkpoint %s after %d messages", user.user, system_id, ck, i)
                owed = getattr(system, "memory_state", lambda: None)()
                if owed and owed.get("incomplete"):
                    self.db.execute("INSERT INTO failures VALUES (strftime('%s','now'),?,?,?,?,?)",
                                    (user.user, system_id, ck, "memory_queue", json.dumps(owed)))
                    self.db.commit()
                    self.incomplete_memory = True
                    log.error("%s/%s/%s: memory not fully written (%s): this checkpoint's questions "
                              "are left unanswered, so an incomplete profile is never scored. Fix the "
                              "cause and rerun — they stay missing until it is whole.",
                              user.user, system_id, ck, json.dumps(owed))
                    continue
                window = ingested[-self.window:] if system.uses_window else []
                recalled = []
                for q in (q for q in todo if q.checkpoint == ck):  # sequential: clean latency
                    try:
                        recalled.append((q, *await self.recall(system, q)))
                    except Exception as exc:  # recorded and retried on rerun, never silently dropped
                        log.exception("%s/%s/%s: recall failed", user.user, system_id, q.id)
                        self.fail(user, system_id, q, "recall", repr(exc))
                await asyncio.gather(*(self.finish(user, system_id, q, block, ms, window, by_id)
                                       for q, block, ms in recalled))

    async def recall(self, system, q: Question) -> tuple[MemoryBlock, float]:
        counter: dict = {}
        tokens = (NOW.set(q.asked_at), COUNTER.set(counter))
        try:
            with tags(phase="recall", qid=q.id):
                t0 = time.monotonic()
                block = await system.recall(q.question, q.asked_at)
                ms = (time.monotonic() - t0) * 1000
        finally:
            COUNTER.reset(tokens[1])
            NOW.reset(tokens[0])
        block.llm_calls = counter
        return block, ms

    async def finish(self, user, system_id, q, block: MemoryBlock, ms, window, by_id):
        if block.window is not None:  # the system chose its own recent window (kinmem prepare_context)
            window = [by_id[i] for i in block.window if i in by_id]
        block_norm = norm(block.text)
        ids = set(block.source_ids)
        ev_block = evidence_present(q, by_id, block_norm, ids)
        ev_ctx = ev_block or evidence_present(q, by_id, norm("\n".join(m.text for m in window)), {m.id for m in window})
        messages = self.frame(block.text, window, q.asked_at, q.question)
        prompt_tokens = approx_tokens("".join(m["content"] for m in messages))
        answer, verdict, second, note, tin, tout = None, {}, None, "", None, None
        if prompt_tokens > self.max_prompt_tokens:
            note = f"answer skipped: ~{prompt_tokens} prompt tokens > max_answer_prompt_tokens (cost only)"
        else:
            try:
                with tags(system=system_id, user=user.user, qid=q.id, phase="answer"):
                    c = await self.client.complete("answer", messages, max_tokens=self.answer_max_tokens,
                                                   temperature=0.0, purpose="answer")
                answer, tin, tout = c.text, c.input_tokens, c.output_tokens
                with tags(system=system_id, user=user.user, qid=q.id, phase="judge"):
                    evidence = "\n".join(f"[{by_id[e].ts.strftime('%Y-%m-%d %H:%M')}] {by_id[e].text}"
                                         for e in q.evidence_ids if e in by_id)
                    verdict = await judging.judge(self.client, self.args.protocol, q, answer, evidence,
                                                  max_tokens=self.judge_max_tokens)
                    # Judge 1 is tested before judge 2 is called: a verdict that did not parse means
                    # this cell is redone on a rerun, and calling the second judge would pay for a
                    # verdict on an answer that is never written (external-run FINDINGS §1).
                    if verdict.get("score") is None:
                        log.error("%s/%s/%s: judge unparsable, will retry on rerun", user.user, system_id, q.id)
                        self.fail(user, system_id, q, "judge", verdict.get("rationale") or "unparsable")
                        return
                    if "judge2" in self.client.backends:  # optional second judge of another family
                        second = await judging.judge(self.client, self.args.protocol, q, answer, evidence,
                                                     role="judge2", max_tokens=self.judge_max_tokens)
                        # the second judge failing is a hole in the agreement figure, not a quiet zero:
                        # record it the same way as the first, so a rerun picks the cell up again
                        if second.get("score") is None:
                            log.error("%s/%s/%s: second judge unparsable, will retry on rerun",
                                      user.user, system_id, q.id)
                            self.fail(user, system_id, q, "judge2",
                                      second.get("rationale") or "unparsable")
                            return
            except LLMError as exc:
                log.error("%s/%s/%s: answer failed, will retry on rerun: %s", user.user, system_id, q.id, exc)
                self.fail(user, system_id, q, "answer", exc)
                return
        # The answer and both verdicts land in one transaction, so no verdict can outlive the
        # answer it graded and no answer is left without them.
        self.db.execute("INSERT OR REPLACE INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            user.user, system_id, q.id, q.category, q.checkpoint, int(q.abstain), q.asked_at.isoformat(),
            len(block.text), block.tokens, ms, json.dumps(block.llm_calls), int(ev_block), int(ev_ctx),
            answer, tin, tout, verdict.get("score"), _int(verdict.get("abstained")),
            _int(verdict.get("hallucination")), verdict.get("rationale"), verdict.get("raw"), note))
        if second is not None:
            self.db.execute("INSERT OR REPLACE INTO judge2 VALUES (?,?,?,?,?)",
                            (user.user, system_id, q.id, second.get("score"), second.get("rationale")))
        if system_id != "full":
            self.db.execute("INSERT OR REPLACE INTO blocks VALUES (?,?,?,?,?,?,?)",
                            (user.user, system_id, q.id, block.text, json.dumps(block.source_ids),
                             json.dumps(block.parts, ensure_ascii=False), json.dumps([m.id for m in window])))
        self.db.commit()


def _fail(self, user, system_id, q, stage, error):
    self.db.execute("INSERT INTO failures VALUES (?,?,?,?,?,?)",
                    (time.time(), user.user, system_id, q.id, stage, str(error)[:500]))
    self.db.commit()


Runner.fail = _fail


def _int(value):
    return None if value is None else int(bool(value))


def refuse_incompatible_snapshots(run_dir: Path, users) -> None:
    """Stop a --resume, before it touches the run, if a snapshot is in a format this host cannot restore."""
    from bench.systems.ours import Ours
    for u in users:
        root = run_dir / "snapshots" / u.user / "ours"
        for src in sorted(root.iterdir()) if root.is_dir() else ():
            why = Ours.snapshot_incompatible(src)
            if why:
                raise SystemExit(
                    f"--resume: snapshot {src} was taken by an older benchmark host and cannot be restored "
                    f"({why}). Nothing in the run was changed. Start the run again without --resume, "
                    f"with a new --run-id or an empty --results-dir.")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=os.environ.get("BENCH_CONFIG", "stub"),
                   help="TOML config, or 'stub' for the deterministic stub LLM")
    p.add_argument("--dataset", default=str(BENCH.parent / "dataset" / "en"),
                   help="dir with messages.jsonl+questions.jsonl, or a dir of per-user subdirs")
    p.add_argument("--messages", help="override messages.jsonl")
    p.add_argument("--questions", help="override questions.jsonl")
    p.add_argument("--systems", default="no_memory,window,compressed,plain_search,plain_fts,emb_rag,emb_facts,ours,full")
    p.add_argument("--run-id", default="dev")
    p.add_argument("--results-dir", default=str(BENCH.parent / "results" / "local"))
    p.add_argument("--cache", default=os.environ.get("BENCH_CACHE",
                                                      str(BENCH.parent / "results" / "local" / "cache.sqlite")))
    p.add_argument("--protocol", choices=["pierre", "rumba"], default="pierre")
    p.add_argument("--sample", type=int, help="deterministic subset of N questions per user")
    p.add_argument("--users", help="comma-separated user dirs to run (multi-user datasets)")
    p.add_argument("--validate-only", action="store_true")
    p.add_argument("--memory-only", action="store_true",
                   help="replay and snapshot the checkpoints without asking any question "
                        "(keep building memory while the answer quota is closed)")
    p.add_argument("--resume", action="store_true",
                   help="reuse the checkpoint snapshots already in --results-dir instead of replaying "
                        "their messages (the profile writer is uncached, so a replay is "
                        "neither free nor identical)")
    return p.parse_args(argv)


async def main_async(args) -> int:
    cfg = load_config(args.config)
    users = load_dataset(Path(args.dataset), Path(args.messages) if args.messages else None,
                         Path(args.questions) if args.questions else None)
    if args.users:
        wanted = set(args.users.split(","))
        users = [u for u in users if u.user in wanted]
    systems = [s.strip() for s in args.systems.split(",") if s.strip()]
    unknown = [s for s in systems if s not in SYSTEM_IDS]
    if unknown:
        raise SystemExit(f"unknown systems {unknown}; known: {SYSTEM_IDS}")
    cut = cutoffs(cfg.get("run", {}).get("checkpoints", DEFAULT_CHECKPOINTS))
    invalid = 0
    for u in users:
        problems = validate(u, cut)
        invalid += bool(problems)
        print(f"[{u.user}] {len(u.messages)} messages, {len(u.questions)} questions, {len(problems)} problems")
        for p in problems[:20]:
            print("   ", p)
    if args.validate_only or invalid:
        return 2 if invalid else 0
    if args.resume and "ours" in systems:
        refuse_incompatible_snapshots(Path(args.results_dir) / args.run_id, users)
    runner = Runner(args, cfg)
    runner.write_meta(systems, users)
    runner.db.executemany("INSERT OR IGNORE INTO expected VALUES (?,?,?)",
                          [(u.user, s, q.id) for u in users for s in systems for q in sample(u.questions, args.sample)])
    runner.db.commit()
    try:
        for u in users:
            questions = sample(u.questions, args.sample)
            for system_id in systems:
                await runner.run_system(u, questions, system_id)
    finally:
        await runner.client.aclose()
    print(f"results: {runner.dir / 'results.sqlite'}")
    if getattr(runner, "incomplete_memory", False):
        print("A system's own memory was not fully written at one or more checkpoints; those questions "
              "were left unanswered. See the failures table (stage memory_queue) and rerun.")
        return 1
    return 0


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "sentence_transformers", "transformers"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return asyncio.run(main_async(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
