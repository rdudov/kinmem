"""Deterministic stub LLM for plumbing tests. It proves wiring only, never quality.

Answers depend on the call purpose (set by the host adapter or the harness)
and on the prompt text, so every validation path receives a well-formed,
grounded response.
"""

from __future__ import annotations

import json
import re

WORD = re.compile(r"[A-Za-zА-Яа-яЁё]{5,}")
STOP = {"which", "because", "right", "today", "about", "would", "there", "their", "these", "those",
        "where", "could", "should", "still", "every", "other", "after", "before", "really", "something"}


def _words(text: str, n: int) -> list[str]:
    out = []
    for w in WORD.findall(text.casefold()):
        if w not in STOP and w[:6] not in out:
            out.append(w[:6])  # a 6-letter prefix finds inflected forms by substring
        if len(out) == n:
            break
    return out


def _json_in(text: str):
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    return json.JSONDecoder().raw_decode(text[start:])[0] if start >= 0 else None


def _user(messages) -> str:
    return next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")


def _system(messages) -> str:
    return "\n".join(m["content"] for m in messages if m["role"] == "system")


def respond(purpose: str, messages: list[dict], json_schema: dict | None = None) -> str:
    user = _user(messages)
    dump = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731

    if purpose == "search_keywords":
        m = re.search(r"New message from the user: (.*?)\n\n", user, re.S)
        words = _words(m.group(1) if m else user, 4)
        return dump({"main_topic": " ".join(words[:2]), "keywords": words, "keywords_alt": []})
    if purpose == "context_compression_l1":
        lines = re.findall(r"^\[(\d\d\.\d\d\.\d{4}) [^\]]*\] (User|Assistant): (.*)$", user, re.M)
        said = [f"[{d}] — {who}: {text[:80]}" for d, who, text in lines if who == "User"]
        return "\n".join(said) or " ".join(user.split())[:300]
    if purpose in ("memory_archive_lookup", "memory_archive_select"):
        return dump({"archive_topic_ids": [], "record_ids": [], "histories": []})
    if purpose == "memory_profile_eviction":
        return dump({"order": [line.split(" · ", 1)[0] for line in user.splitlines()]})
    if purpose == "memory_profile_eviction_titles":
        return dump({"titles": [{"block": b["block"], "title": "Stub " + b["block"]}
                                for b in _json_in(user)["blocks"]]})
    if purpose == "memory_profile_update":
        payload = _json_in(user) or {}
        new = [m for m in payload.get("new_messages", []) if m.get("evidence")]
        tracks = (payload.get("memory_store") or {}).get("tracks") or []
        edits = []
        if new:
            edits.append({"action": "add_record", "sources": [new[0]["id"]], "subject": "User",
                          "field": "said", "text": new[0]["text"][:150]})
        if len(new) > 1 and tracks:
            edits.append({"action": "append_event", "sources": [new[1]["id"]], "target": tracks[0]["id"],
                          "text": new[1]["text"][:100]})
        return dump({"edits": edits})
    if purpose == "memory_profile_select":  # which profile rows the writer sees
        return dump({"rows": []})
    if purpose == "memory_query_select" and json_schema:  # selector
        store = (_json_in(user) or {}).get("memory_store", {})
        records = [r["id"] for r in store.get("records", [])][:3]
        tracks = store.get("tracks", [])[:1]
        hist = [{"track_id": t["id"], "event_ids": [e["id"] for e in t.get("timeline", [])][:2]} for t in tracks]
        return dump({"record_ids": records, "histories": hist})
    if purpose == "memory_raw_compact":
        rows = (_json_in(user) or {}).get("conversation_history", [])
        rows = sorted(rows, key=lambda r: (r.get("match_rank") is None, r.get("match_rank") or 0))[:8]
        return "\n".join(f"[{r.get('date')}] {r.get('id')}: {str(r.get('content', ''))[:150]}" for r in rows)
    if purpose == "memory_history_compaction":
        chunks = (_json_in(user) or {}).get("chunks", [])
        return dump({"summaries": [{"chunk": c["chunk"], "text": " ".join(
            e["event"] for e in c["events"])[: int(c["max_chars"] * 0.5)]} for c in chunks]})
    if purpose == "memory_backfill_discovery":
        msgs = (_json_in(user) or {}).get("messages", [])
        facts, events = [], []
        for i, m in enumerate(msgs):
            if len(m["text"]) < 30:
                continue
            facts.append({"section": "history", "subject": "User", "field": "message",
                          "value": m["text"][:120], "status": "current", "date": m["date"], "source_ids": [m["id"]]})
            events.append({"topic": f"topic {i % 3}", "date": m["date"], "event": m["text"][:100], "source_ids": [m["id"]]})
        return dump({"facts": facts, "events": events})
    if purpose == "memory_backfill_records":
        facts = (_json_in(user) or {}).get("facts", [])
        return dump({"records": [{"subject": f["subject"], "field": f["field"], "value": f["value"],
                                  "status": f["status"], "core": f["n"] < 2, "facts": [f["n"]]} for f in facts]})
    if purpose == "memory_backfill_tracks":
        topics = (_json_in(user) or {}).get("topics", [])
        return dump({"tracks": [{"title": t["topic"], "kind": "other", "state": "active", "aliases": [],
                                 "why_important": "test", "topics": [t["topic"]]} for t in topics]})
    if purpose == "memory_extract":
        said = re.findall(r"^User: (.+)$", user, re.M)
        return dump([{"text": f"The user said: {s[:100]}", "category": "personal_info"}
                     for s in said if len(s) >= 20])
    if purpose == "memory_deduplicate":
        return dump({"action": "add", "reason": "stub"})
    if purpose == "judge":
        gold = re.search(r"GOLD: (.*)", user)
        answer = re.search(r"ANSWER:\n(.*)", user, re.S)
        g, a = (gold.group(1) if gold else ""), (answer.group(1) if answer else "")
        abstained = "don't know" in a.casefold() or "do not know" in a.casefold()
        ok = (abstained if "ABSTAIN: true" in user else bool(set(_words(g, 3)) & set(_words(a, 40))))
        return dump({"score": 1 if ok else 0, "abstained": abstained,
                     "hallucination": not ok and not abstained, "rationale": "stub word overlap"})
    if purpose == "judge_rumba":
        return dump({"verdict": 2, "reasoning": "stub"})
    if purpose == "answer":
        keys = _words(user, 4)
        for line in _system(messages).splitlines():
            if keys and any(k in line.casefold() for k in keys) and len(line) > 20:
                return line.strip()[:300]
        return "I don't know, you never told me about that."
    return "stub"
