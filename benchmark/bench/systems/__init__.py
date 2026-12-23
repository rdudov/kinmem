"""Memory systems under test. Common interface: ingest(message), checkpoint(), recall(question, asked_at)."""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from bench.dataset import Message
from bench.llm import LLMClient, approx_tokens

SYSTEM_IDS = ["no_memory", "window", "compressed", "plain_search", "plain_fts", "emb_rag", "emb_facts", "ours", "full"]
MODULES = {"no_memory": "window"}


@dataclass
class MemoryBlock:
    text: str
    source_ids: list[str] = field(default_factory=list)
    tokens: int = 0
    llm_calls: dict = field(default_factory=dict)  # filled by run.py: calls per role made during recall
    window: list[str] | None = None  # message ids of the recent window chosen by the system; None = the bench window
    parts: dict = field(default_factory=dict)  # chars of the memory block by provenance kind (ours: card/story/search)

    def __post_init__(self):
        self.tokens = self.tokens or approx_tokens(self.text)


@dataclass
class Ctx:
    client: LLMClient
    workdir: Path
    cfg: dict                      # [systems] config section
    user: str = "main"


class System:
    id = ""
    uses_window = True  # the answer frame adds the recent window (all systems but `full`)

    def __init__(self, ctx: Ctx):
        self.ctx = ctx
        self.messages: list[Message] = []

    async def ingest(self, message: Message) -> None:
        self.messages.append(message)

    async def checkpoint(self) -> None:
        pass

    async def recall(self, question: str, asked_at: datetime) -> MemoryBlock:
        raise NotImplementedError


def message_line(m: Message) -> str:
    who = "User" if m.role == "user" else "Assistant"
    return f"[{m.ts.strftime('%Y-%m-%d %H:%M')}] {who}: {m.text}"


def create(system_id: str, ctx: Ctx) -> System:
    if system_id not in SYSTEM_IDS:
        raise SystemExit(f"unknown system {system_id}; known: {', '.join(SYSTEM_IDS)}")
    module = importlib.import_module(f"bench.systems.{MODULES.get(system_id, system_id)}")
    return module.build(system_id, ctx)
