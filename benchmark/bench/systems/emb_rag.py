"""`emb_rag`: the conversation plus plain vector RAG over raw messages.

Typical "embeddings" memory of other agents: every message of both roles is
embedded (multilingual-e5 with query:/passage: prefixes, or bge-m3), numpy
cosine, top k, shown chronologically as dated lines. No LLM reads the hits.

A message already fully visible in the answer window is skipped before the top k
is taken, as the host search does, so k hits are k messages the model
would not otherwise see. `emb_rag_skip_visible = false` restores the plain
behaviour. Keep this the same as `plain_fts` whenever the two are compared.
"""

from __future__ import annotations

import numpy as np

from kinmem.assembly import memory_section

from bench.systems import message_line
from bench.systems.compressed import Compressed
from bench.systems.emb_facts import sentence_model


class EmbRag(Compressed):
    id = "emb_rag"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.name = ctx.cfg.get("emb_rag_model", "intfloat/multilingual-e5-base")
        self.e5 = "e5" in self.name.lower()  # e5 expects "query: " / "passage: " prefixes
        self.k = int(ctx.cfg.get("emb_rag_k", 10))
        self.skip_visible = bool(ctx.cfg.get("emb_rag_skip_visible", True))
        self.model = sentence_model(self.name)
        dim = (getattr(self.model, "get_embedding_dimension", None) or self.model.get_sentence_embedding_dimension)()
        self.vectors = np.zeros((0, dim), dtype=np.float32)

    def encode(self, texts, prefix):
        texts = [prefix + t for t in texts] if self.e5 else texts
        return self.model.encode(texts, batch_size=32, normalize_embeddings=True).astype(np.float32)

    def index(self):
        new = self.messages[len(self.vectors):]
        if new:
            self.vectors = np.vstack([self.vectors, self.encode([m.text for m in new], "passage: ")])

    async def checkpoint(self):
        self.index()

    async def memory(self, question, asked_at, recent):
        self.index()
        if not len(self.vectors):
            return "", []
        scores = self.vectors @ self.encode([question], "query: ")[0]
        order = np.argsort(-scores)
        if self.skip_visible:
            seen = self.visible_ids(recent)
            order = [i for i in order if self.messages[i].id not in seen]
        top = sorted(order[: self.k])  # shown chronologically
        hits = [self.messages[i] for i in top]
        if not hits:   # nothing to show: an empty frame would still cost tokens and read as memory
            return "", []
        return memory_section("\n".join(map(message_line, hits))), [m.id for m in hits]


def build(system_id, ctx):
    return EmbRag(ctx)
