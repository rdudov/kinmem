"""Dataset loading and validation (messages.jsonl + questions.jsonl, one or many users)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class Message:
    id: str
    ts: datetime
    role: str
    text: str


@dataclass(frozen=True)
class Question:
    id: str
    category: str
    checkpoint: str
    asked_at: datetime
    question: str
    gold: str
    gold_alt: tuple = ()
    evidence_ids: tuple = ()
    abstain: bool = False
    extra: dict = field(default_factory=dict, compare=False, hash=False)


@dataclass
class UserData:
    user: str
    messages: list[Message]
    questions: list[Question]


def parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def load_messages(path: Path) -> list[Message]:
    rows = [Message(r["id"], parse_ts(r["ts"]), r["role"], r["text"]) for r in _jsonl(path)]
    return sorted(rows, key=lambda m: m.ts)  # stable: equal timestamps keep file order


KNOWN = {"id", "category", "checkpoint", "asked_at", "question", "gold", "gold_alt", "evidence_ids", "abstain"}


def load_questions(path: Path) -> list[Question]:
    return [Question(r["id"], r["category"], r["checkpoint"], parse_ts(r["asked_at"]), r["question"], r["gold"],
                     tuple(r.get("gold_alt") or ()), tuple(r.get("evidence_ids") or ()), bool(r.get("abstain")),
                     {k: v for k, v in r.items() if k not in KNOWN})
            for r in _jsonl(path)]


def load_dataset(dataset: Path, messages: Path | None = None, questions: Path | None = None) -> list[UserData]:
    """A directory with messages.jsonl is one user ("main"); otherwise each subdirectory is a user."""
    dataset = Path(dataset)
    if messages or (dataset / "messages.jsonl").exists():
        return [UserData("main", load_messages(messages or dataset / "messages.jsonl"),
                         load_questions(questions or dataset / "questions.jsonl"))]
    users = sorted(p for p in dataset.iterdir() if (p / "messages.jsonl").exists())
    if not users:
        raise SystemExit(f"no messages.jsonl under {dataset}")
    return [UserData(p.name, load_messages(p / "messages.jsonl"), load_questions(p / "questions.jsonl")) for p in users]


def cutoffs(checkpoints: dict[str, str]) -> dict[str, datetime]:
    """Checkpoint id -> inclusive end of replay. `END` always means after the last message."""
    out = {k: parse_ts(v) for k, v in checkpoints.items()}
    out["END"] = datetime.max.replace(tzinfo=timezone.utc)
    return out


def validate(data: UserData, checkpoint_cutoffs: dict[str, datetime]) -> list[str]:
    problems = []
    ids = [m.id for m in data.messages]
    if len(set(ids)) != len(ids):
        problems.append("duplicate message ids")
    if any(m.role not in ("user", "assistant") for m in data.messages):
        problems.append("unknown message role")
    by_id = {m.id: m for m in data.messages}
    qids = [q.id for q in data.questions]
    if len(set(qids)) != len(qids):
        problems.append("duplicate question ids")
    for q in data.questions:
        if q.checkpoint not in checkpoint_cutoffs:
            problems.append(f"{q.id}: unknown checkpoint {q.checkpoint}")
            continue
        for ev in q.evidence_ids:
            if ev not in by_id:
                problems.append(f"{q.id}: evidence {ev} not in messages")
            elif by_id[ev].ts > checkpoint_cutoffs[q.checkpoint]:
                problems.append(f"{q.id}: evidence {ev} is after checkpoint {q.checkpoint}")
        if not q.abstain and not q.evidence_ids:
            problems.append(f"{q.id}: no evidence ids")
    return problems
