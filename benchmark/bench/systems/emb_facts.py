"""`emb_facts`: the conversation plus an LLM-extracted fact memory on embeddings (Mem0-style).

The memory the companion application used before kinmem, carried here as baseline code:

* after every user + assistant turn one call (`memory_extract`, the `cheap` role) extracts
  third-person facts from the turn;
* each fact is compared with its five nearest stored facts; if there are any, one call
  (`memory_deduplicate`) decides add, skip, update (refine that fact) or replace (contradicts it);
* at answer time the question is embedded and up to `emb_facts_k` facts closer than
  `emb_facts_threshold` (cosine distance) are shown, each with "[N days ago]" counted from
  the turn that produced it.

Facts live in memory as normalized vectors with exact cosine search; the original kept them in
Chroma (cosine HNSW), which is approximate but exact at this size. Requires requirements-emb.txt.
"""

from __future__ import annotations

import json
import logging
import re
import uuid

import numpy as np
from kinmem.assembly import memory_section

from bench.dataset import parse_ts
from bench.llm import LLMError
from bench.systems.compressed import Compressed

log = logging.getLogger("bench.emb_facts")
_MODELS: dict = {}

EXTRACT_FACTS_PROMPT = """Analyse the dialogue and write into long-term memory only what is observable and said in it.

DIALOGUE:
{dialog_text}

MAIN RULE: a fact is what the person said, or what happened. Not an observation about the person, not an inference about them and not an assessment. If the statement was not literally in the dialogue, it must not be in memory either. Better to leave something debatable unwritten than to write something invented.

EXTRACT:
1. **Personal information** (personal_info): what the user said about themselves — occupation, place of residence, education, skills, activities, as well as stable physical characteristics and features of appearance, if they may be useful in future dialogues (for example: height, hair length or type, notable features of appearance)
2. **Relationships** (relationships): people the user named and their ties with them — family, friends, colleagues, the relationship with the assistant
3. **Important events** (events): what happened in the user's life, with a date or a period; achievements and announced plans
4. **Projects** (projects): the undertakings, goals and tasks the user named, with their subject
5. **The assistant as a character**: lasting information about the character itself — name, character, habits, preferences, style of speech, biography/canon, events of its virtual life, if they matter for the continuity of future dialogues. This is memory about the character, not a retelling of what the assistant did in this conversation. Use the existing categories: `relationships` for the relationship with the user, `personal_info` for stable traits of the assistant, `events` for significant events of the character, `projects` for long-term joint undertakings.

FORBIDDEN, even if the wording seems true and apt:
- **Ascribed inner states.** Do not write that the user experiences, goes through, suffers, fears, is tormented, worries, feels, senses, needs, realises. Wordings of the kind "The user experiences difficulties with…", "The user is going through a crisis", "The user feels guilty" are forbidden entirely, not softened.
- **Clinical language.** Problems, difficulties, anxiety, burnout, depression, addiction, vulnerability, insecurity, frustration, dejection — only if the user said that word about themselves, and then it is recorded as their own statement (see below). An observer does not make diagnoses.
- **Generalisations and dispositions.** Do not write that the user tends to, strives, prefers, is interested in, likes, is keen on, values, adheres to, is characterised by, stands out by, displays, demonstrates, gravitates towards. One episode gives no right to an "in general". If a person did something once, it is that action that is recorded, not a trait inferred from it.
- **Assessments.** Neither good nor bad: not "handled it well", not "answered too sharply", not "a deep person", not "needlessly dragged it out".
- **Credits to the assistant.** Do not write that the assistant supported, suggested, helped, explained, advised, calmed, worked through, prompted. What the assistant did in the conversation is not memory about the user.

HOW TO RECORD A STATE IF IT MATTERS: only as something said, stating that the user said it themselves, with a date or a period, and in the user's own words. Correct: "On 5 March the user said they were tired of overtime". Wrong: "The user experiences fatigue from work". Also wrong is "The user said they feel tired": a reference to their words does not permit recasting them as "feels", "experiences", "senses", "goes through" — take the verb they used themselves. What was said once does not become a property of the person.

Every fact must be:
- Short (1-2 sentences)
- Specific and informative
- Checkable against this same dialogue: any wording can be matched to what was said in it
- Self-contained outside the source dialogue: name the subject, object, project, place, date/period or other context explicitly if the fact would be unclear without it
- Written in the third person ("The user…", "The assistant…", "The user and the assistant…")
- Precisely attributed: do not ascribe the assistant's abilities, actions or words to the user

Do NOT extract:
- Technical details of discussions
- Passing questions and answers
- One-off requests to the assistant, unless they express a lasting preference, project, plan or important event
- Common knowledge
- Temporary or situational details of appearance and clothing (for example: "in a red jacket today", "hair in a ponytail right now")
- Terse facts that depend on hidden context ("this", "that date", "item 4 of the plan", "that option"), if they cannot be rewritten self-contained
- Short-lived states and symptoms, unless they matter for future dialogues beyond the immediate period

Return a JSON array of facts:
[
    {{"text": "The user can repair cars themselves", "category": "personal_info"}},
    {{"text": "The user has an Opel Zafira B", "category": "personal_info"}},
    {{"text": "The user is tall and wears long hair", "category": "personal_info"}},
    {{"text": "On 5 March the user said they were tired of overtime", "category": "events"}},
    {{"text": "The assistant Elfie is a separate virtual character for the user, with its own stable personality", "category": "relationships"}}
]

If there are no facts, return an empty array: []
"""

CHECK_FACT_STATUS_PROMPT = """Compare the new fact with the ones already in memory.

NEW FACT:
{new_fact_text}

EXISTING FACTS:
{existing_facts_text}

Decide what has to be done:
1. "add" - the fact really is new, it has to be added
2. "skip" - the fact duplicates an existing one, do nothing
3. "update" - the fact refines/updates an existing one, give the ID to update
4. "replace" - the fact contradicts an existing one, delete the old one and add the new one

Rules on quality and duplicates:
- Add only long-term, self-contained facts that are useful for future dialogues.
- If the new fact is temporary, situational, a one-off errand, describes the current location/state or depends on hidden context ("this", "that date", "an item of the plan", "some errand"), choose "skip", even if there are few similar facts.
- If the new fact repeats the meaning of an existing one, choose "skip".
- If the new fact repeats the meaning of an existing one but its wording is clearly more specific, self-contained and long-term, choose "update" and give the ID of the existing fact.
- If the new fact is less specific than the existing one, do not overwrite the better record: choose "skip".
- If the new fact contradicts an existing one on a lasting attribute, choose "replace".
- Facts about the assistant as a virtual character, its stable character, canon, style of speech and relationship with the user are admissible long-term memory.

Answer strictly in JSON format:
{{"action": "add|skip|update|replace", "target_id": "fact_id_if_needed", "reason": "brief explanation"}}
"""


def sentence_model(name: str):
    if name not in _MODELS:
        from sentence_transformers import SentenceTransformer
        _MODELS[name] = SentenceTransformer(name, device="cpu")
    return _MODELS[name]


class FactStore:
    """Facts with their normalized embeddings; distance is cosine distance (1 - cosine)."""

    def __init__(self, model):
        self.model = model
        self.facts: list[dict] = []          # {"id", "text", "created_at"}
        self.vectors = np.zeros((0, model.get_sentence_embedding_dimension()), dtype=np.float32)

    def embed(self, text: str) -> np.ndarray:
        return self.model.encode([text], batch_size=1, normalize_embeddings=True).astype(np.float32)[0]

    def nearest(self, text: str, n: int) -> list[dict]:
        if not self.facts:
            return []
        distances = 1.0 - self.vectors @ self.embed(text)
        return [dict(self.facts[i], distance=float(distances[i])) for i in np.argsort(distances)[:n]]

    def add(self, text: str, created_at: str) -> None:
        self.facts.append({"id": str(uuid.uuid4()), "text": text, "created_at": created_at})
        self.vectors = np.vstack([self.vectors, self.embed(text)])

    def rewrite(self, fact_id: str, text: str) -> None:
        """Update and replace both keep the fact's id and creation date and change its text."""
        index = next(i for i, fact in enumerate(self.facts) if fact["id"] == fact_id)
        self.facts[index] = dict(self.facts[index], text=text)
        self.vectors[index] = self.embed(text)


def parse_json(text: str, pattern: str):
    match = re.search(pattern, text or "", re.S)
    return json.loads(match.group() if match else text)


class EmbFacts(Compressed):
    id = "emb_facts"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.k = int(ctx.cfg.get("emb_facts_k", 30))
        self.threshold = float(ctx.cfg.get("emb_facts_threshold", 0.5))
        self.store = FactStore(sentence_model(ctx.cfg.get("emb_facts_model", "paraphrase-multilingual-mpnet-base-v2")))
        self.pending: list = []

    async def after_insert(self, message, row):
        self.pending.append(message)
        if message.role == "assistant":
            await self.flush()

    async def checkpoint(self):
        await self.flush()

    async def ask(self, prompt: str, purpose: str, max_tokens: int, temperature: float) -> str:
        reply = await self.ctx.client.complete("cheap", [{"role": "user", "content": prompt}],
                                               max_tokens=max_tokens, temperature=temperature, purpose=purpose)
        return reply.text

    async def flush(self):
        """One extraction per turn [user, assistant], dated by the user's message."""
        if not self.pending:
            return
        turn, self.pending = self.pending, []
        created_at = next((m.ts for m in turn if m.role == "user"), turn[-1].ts).isoformat()
        dialog = ""
        for m in turn:
            content = m.text if len(m.text) <= 1000 else m.text[:500] + "\n...\n" + m.text[-500:]
            dialog += f"{'User' if m.role == 'user' else 'Assistant'}: {content}\n\n"
        try:
            raw = await self.ask(EXTRACT_FACTS_PROMPT.format(dialog_text=dialog), "memory_extract", 2000, 0.3)
            facts = [f["text"] for f in parse_json(raw, r"\[.*\]") if isinstance(f, dict) and f.get("text")]
        except (LLMError, ValueError, TypeError) as exc:
            log.warning("fact extraction failed: %r", exc)
            return
        for text in facts:
            await self.process(text, created_at)

    async def process(self, text: str, created_at: str) -> None:
        similar = self.store.nearest(text, 5)
        decision = {"action": "add"}
        if similar:
            existing = "\n".join(f"- [{f['id'][:8]}] {f['text']} (distance: {f['distance']:.3f})" for f in similar)
            try:
                raw = await self.ask(CHECK_FACT_STATUS_PROMPT.format(new_fact_text=text, existing_facts_text=existing),
                                     "memory_deduplicate", 300, 0.1)
                decision = parse_json(raw, r"\{.*\}")
            except (LLMError, ValueError) as exc:
                log.warning("fact status unknown, adding: %r", exc)
        action, target = decision.get("action"), str(decision.get("target_id") or "")
        match = next((f for f in similar if target and f["id"].startswith(target)), None)
        if action == "add" or (action == "replace" and not target):
            self.store.add(text, created_at)
        elif action in ("update", "replace") and match is not None:
            self.store.rewrite(match["id"], text)

    async def memory(self, question, asked_at, recent):
        found = [f for f in self.store.nearest(question, self.k) if f["distance"] < self.threshold]
        lines = [f"{f['text']} [{(asked_at - parse_ts(f['created_at'])).days} days ago]" for f in found]
        text = "\n".join(lines)
        return (memory_section(text) if text else ""), []


def build(system_id, ctx):
    return EmbFacts(ctx)
