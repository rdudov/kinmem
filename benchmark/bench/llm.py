"""Provider-neutral LLM client: roles, disk cache, usage log, budget guard, retries.

Roles (config [roles.<name>]): cheap, writer, raw_compact, compaction, answer, judge, judge2.
Each role names a backend (openai | anthropic | gemini | stub), a model and optional limits.
Every call is written to the `usage` table of the run database with the tags currently set by
`tags(...)` (system, phase, user, qid): a cache hit when it is served, a request to a provider
before it is sent, so the log and the `max_calls` budget never miss a request that was made.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import random
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

TAGS: contextvars.ContextVar[dict] = contextvars.ContextVar("bench_llm_tags", default={})
# Per-role call counts of the current scope (run.py sets a fresh dict around recall).
COUNTER: contextvars.ContextVar[dict | None] = contextvars.ContextVar("bench_llm_counter", default=None)
# Raw response fields of the current call (finish_reason, usage with reasoning_tokens),
# filled by OpenAIBackend when a holder dict is set.
RAW: contextvars.ContextVar[dict | None] = contextvars.ContextVar("bench_llm_raw", default=None)

#: Purposes that run as in production: no cache (read or write) and no re-sampling of an
#: empty or cut-off reply - such a reply is the attempt's outcome and the caller (the memory batch) pays
#: for it with one of its three failures, as LLMManager/DeepSeekProvider with require_complete_response
#: does. Transport errors (5xx/408/429/timeouts) are still retried: they are gateway, not model, events.
PROD_LIKE_PURPOSES = frozenset({"memory_profile_update", "memory_profile_select"})


@contextlib.contextmanager
def tags(**values):
    """Attach usage tags (system, phase, user, qid, purpose...) to calls made inside."""
    token = TAGS.set({**TAGS.get(), **values})
    try:
        yield
    finally:
        TAGS.reset(token)


class BudgetExceeded(BaseException):
    """Raised when a role exceeds its configured call budget.

    BaseException on purpose: host code wraps LLM calls in `except Exception`
    and must not swallow an abort of the whole run.
    """


class LLMError(Exception):
    pass


@dataclass
class Completion:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
    cached: bool
    call_id: int | None = None


#: Refusals that mean "not now" rather than "never": a spend cap or quota that resets on a clock.
QUOTA_STATUS = {402, 429}
QUOTA_WORDS = ("spend cap", "quota", "insufficient_quota", "rate limit", "billing")


def is_quota(exc: Exception, status: int | None) -> bool:
    if status in QUOTA_STATUS:
        return True
    return status is not None and status < 500 and any(w in str(exc).lower() for w in QUOTA_WORDS)


def approx_tokens(text: str) -> int:
    """Rough token estimate used where no API usage exists (~3 chars per token for Russian)."""
    return (len(text or "") + 2) // 3


def _merge_roles(messages: list[dict]) -> tuple[str, list[dict]]:
    """Split system text and merge consecutive same-role turns (Anthropic/Gemini need alternation)."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns: list[dict] = []
    for m in messages:
        if m["role"] == "system":
            continue
        if turns and turns[-1]["role"] == m["role"]:
            turns[-1] = {"role": m["role"], "content": turns[-1]["content"] + "\n\n" + m["content"]}
        else:
            turns.append(dict(m))
    if not turns or turns[0]["role"] != "user":
        turns.insert(0, {"role": "user", "content": "(conversation start)"})
    return system, turns


class _Backend:

    def __init__(self, role: str, cfg: dict, http: httpx.AsyncClient | None):
        self.role, self.cfg, self.http = role, cfg, http
        self.model = cfg["model"]

    def key(self) -> str:
        env = self.cfg.get("api_key_env")
        value = os.environ.get(env, "") if env else ""
        if env and not value:
            raise LLMError(f"role {self.role}: environment variable {env} is empty")
        return value


class OpenAIBackend(_Backend):
    async def call(self, messages, max_tokens, temperature, json_schema):
        body = {"model": self.model, "messages": messages, "temperature": temperature,
                self.cfg.get("max_tokens_field", "max_tokens"): max_tokens}
        if json_schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "answer", "schema": json_schema, "strict": False}}
        body.update(self.cfg.get("extra_body", {}))
        url = self.cfg.get("base_url", "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        r = await self.http.post(url, json=body, headers={"Authorization": f"Bearer {self.key()}"})
        r.raise_for_status()
        data = r.json()
        usage = data.get("usage") or {}
        choice = data["choices"][0]
        text = (choice["message"].get("content") or "")
        raw = RAW.get()
        if raw is not None:
            msg = choice.get("message") or {}
            raw.update(finish_reason=choice.get("finish_reason"), usage_raw=usage, model=data.get("model"),
                       reasoning_chars=len(msg.get("reasoning_content") or msg.get("reasoning") or ""),
                       message_keys=sorted(msg))
        return (text, data.get("model", self.model), usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0), choice.get("finish_reason") in ("length", "max_tokens"))


class AnthropicBackend(_Backend):
    async def call(self, messages, max_tokens, temperature, json_schema):
        system, turns = _merge_roles(messages)
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": temperature, "messages": turns}
        if system:
            body["system"] = system
        body.update(self.cfg.get("extra_body", {}))
        url = self.cfg.get("base_url", "https://api.anthropic.com").rstrip("/") + "/v1/messages"
        r = await self.http.post(url, json=body, headers={
            "x-api-key": self.key(), "anthropic-version": "2023-06-01"})
        r.raise_for_status()
        data = r.json()
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage") or {}
        return (text, data.get("model", self.model), usage.get("input_tokens", 0),
                usage.get("output_tokens", 0), data.get("stop_reason") == "max_tokens")


class GeminiBackend(_Backend):
    async def call(self, messages, max_tokens, temperature, json_schema):
        system, turns = _merge_roles(messages)
        body = {
            "contents": [{"role": "model" if t["role"] == "assistant" else "user",
                          "parts": [{"text": t["content"]}]} for t in turns],
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": temperature},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if json_schema:
            body["generationConfig"]["responseMimeType"] = "application/json"
        # merged, not replaced: keeps maxOutputTokens / temperature (e.g. thinkingConfig LOW)
        body["generationConfig"].update(self.cfg.get("generation_config", {}))
        body.update(self.cfg.get("extra_body", {}))
        base = self.cfg.get("base_url", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        r = await self.http.post(f"{base}/models/{self.model}:generateContent",
                                 json=body, headers={"x-goog-api-key": self.key()})
        r.raise_for_status()
        data = r.json()
        candidate = (data.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        cut = candidate.get("finishReason") in ("MAX_TOKENS", "LENGTH")
        usage = data.get("usageMetadata") or {}
        return (text, data.get("modelVersion", self.model), usage.get("promptTokenCount", 0),
                usage.get("candidatesTokenCount", 0), cut)


class StubBackend(_Backend):
    async def call(self, messages, max_tokens, temperature, json_schema):
        from bench.stub import respond
        text = respond(TAGS.get().get("purpose", ""), messages, json_schema)
        prompt = "".join(m["content"] for m in messages)
        return text, self.model, approx_tokens(prompt), approx_tokens(text), False


BACKENDS = {"openai": OpenAIBackend, "anthropic": AnthropicBackend, "gemini": GeminiBackend, "stub": StubBackend}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, text TEXT, model TEXT,
    input_tokens INT, output_tokens INT, latency_ms REAL, created REAL);
"""
#: `superseded` marks a row whose work a later attempt replaced: the request still happened and was
#: still paid for, so the row stays for the spend and budget history, but it is outside the logical
#: slice the report and the audit compare (see `supersede_usage`).
USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (id INTEGER PRIMARY KEY, ts REAL, role TEXT, model TEXT,
    system TEXT, phase TEXT, user TEXT, qid TEXT, purpose TEXT, cached INT, ok INT,
    input_tokens INT, output_tokens INT, latency_ms REAL, error TEXT,
    superseded INT NOT NULL DEFAULT 0);
"""


#: Error text of a row whose request was sent but whose outcome never reached the log: the process
#: was stopped (a budget abort cancelling its siblings, a crash, a signal) between the send and the
#: reply. The request was made and paid for, so it counts against the budget like any other.
IN_FLIGHT = "sent: the process ended before the outcome was recorded"


def migrate_usage(db: sqlite3.Connection) -> None:
    """Add `superseded` to a usage table written before this column existed."""
    db.executescript(USAGE_SCHEMA)
    if not any(r[1] == "superseded" for r in db.execute("PRAGMA table_info(usage)")):
        db.execute("ALTER TABLE usage ADD COLUMN superseded INT NOT NULL DEFAULT 0")
    db.commit()


def supersede_usage(db: sqlite3.Connection, where: str, params=()) -> int:
    """Retire the usage rows `where` selects instead of deleting them.

    A resumed or restarted replay discards the work of an interrupted attempt, but not the fact
    that its requests were made: deleting the rows made the actual spend of a finished run
    unrecoverable and let a new process restore the used share of a role's call budget as zero.
    """
    cur = db.execute(f"UPDATE usage SET superseded=1 WHERE superseded=0 AND ({where})", params)
    db.commit()
    return cur.rowcount


class LLMClient:
    def __init__(self, config: dict, cache_path: str | Path, usage_db: str | Path | None = None):
        llm_cfg = config.get("llm", {})
        self.roles_cfg = config["roles"]
        self.retries = int(llm_cfg.get("retries", 5))
        # A spend-cap / quota refusal is a clock, not a bad request. Wait it out instead
        # of losing the question: these attempts do not count against `retries`.
        self.quota_wait = float(llm_cfg.get("quota_wait_seconds", 300))
        self.quota_max_wait = float(llm_cfg.get("quota_max_wait_seconds", 12 * 3600))
        self.sem = asyncio.Semaphore(int(llm_cfg.get("concurrency", 8)))
        self.http = httpx.AsyncClient(timeout=float(llm_cfg.get("timeout", 180)))
        self.backends = {name: BACKENDS[c["backend"]](name, c, self.http) for name, c in self.roles_cfg.items()}
        Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
        # WAL + busy timeout: the showcase and a benchmark run may share the cache concurrently
        self.cache = sqlite3.connect(str(cache_path), check_same_thread=False, timeout=60)
        self.cache.execute("PRAGMA journal_mode=WAL")
        self.cache.executescript(_SCHEMA)
        self.usage = None
        self.real_calls: dict[str, int] = {}
        if usage_db:
            self.usage = sqlite3.connect(str(usage_db), check_same_thread=False, timeout=60)
            migrate_usage(self.usage)
            # Every request that actually left the machine counts against the role's budget: the ones
            # a later attempt superseded and the ones a stop left without an outcome alike, because
            # the provider charged for them either way.
            for role, n in self.usage.execute(
                    "SELECT role, COUNT(*) FROM usage WHERE cached=0 GROUP BY role"):
                self.real_calls[role] = n

    async def aclose(self):
        await self.http.aclose()

    def model_name(self, role: str) -> str:
        return self.backends[role].model

    def _key(self, role, messages, max_tokens, temperature, json_schema) -> str:
        b = self.backends[role]
        payload = [b.cfg["backend"], b.model, messages, max_tokens, temperature, json_schema]
        # these change the answer (reasoning_effort, thinking, thinkingLevel): without them in the key a
        # config change silently replays the old answers (a reasoning-effort change once replayed truncated verdicts)
        for field in ("extra_body", "generation_config"):
            if b.cfg.get(field):
                payload.append([field, b.cfg[field]])
        if b.cfg["backend"] == "stub":
            payload.append(TAGS.get().get("purpose", ""))  # stub output depends on purpose
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def _reserve(self, role: str, model: str) -> int | None:
        """Spend one call of `role` and write its `usage` row, before the request leaves the machine.

        Budget check, in-process counter and the row are one step with no `await` between them, so
        a request that reached the provider is always on record: whatever ends the process next -
        a budget stop that cancels its siblings, a crash, a signal - the row is already committed
        and a resumed run counts it. The row carries no outcome yet (`ok=0`, `IN_FLIGHT`);
        `_settle` writes the outcome into this same row, so one sent request is one row.
        """
        self._check_budget(role)
        self.real_calls[role] = self.real_calls.get(role, 0) + 1
        counter = COUNTER.get()
        if counter is not None:
            counter[role] = counter.get(role, 0) + 1
        return self._log(role, model, False, False, 0, 0, 0.0, IN_FLIGHT, count=False)

    def _settle(self, call_id: int | None, model, ok, tin, tout, latency, error=None) -> int | None:
        """Write the outcome of a reserved request into its own row."""
        if self.usage is None or call_id is None:
            return call_id
        self.usage.execute(
            "UPDATE usage SET ts=?, model=?, ok=?, input_tokens=?, output_tokens=?, latency_ms=?,"
            " error=? WHERE id=?",
            (time.time(), model, int(ok), tin, tout, latency, error, call_id))
        self.usage.commit()
        return call_id

    def _log(self, role, model, cached, ok, tin, tout, latency, error=None, count=True) -> int | None:
        counter = COUNTER.get()
        if counter is not None and count:
            counter[role] = counter.get(role, 0) + 1
            if cached:  # a cache hit costs nothing and takes no time: latency rows with it are excluded
                counter["cached"] = counter.get("cached", 0) + 1
        if self.usage is None:
            return None
        t = TAGS.get()
        cur = self.usage.execute(
            "INSERT INTO usage (ts, role, model, system, phase, user, qid, purpose, cached, ok,"
            " input_tokens, output_tokens, latency_ms, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (time.time(), role, model, t.get("system"), t.get("phase"), t.get("user"), t.get("qid"),
             t.get("purpose"), int(cached), int(ok), tin, tout, latency, error))
        self.usage.commit()
        return cur.lastrowid

    def _check_budget(self, role: str):
        limit = self.roles_cfg[role].get("max_calls")
        if limit is not None and self.real_calls.get(role, 0) >= int(limit):
            raise BudgetExceeded(f"role {role}: call budget {limit} exhausted")

    async def complete(self, role: str, messages: list[dict], *, max_tokens: int = 1000,
                       temperature: float = 0.0, json_schema: dict | None = None,
                       purpose: str | None = None, no_cache: bool = False,
                       trace: dict | None = None) -> Completion:
        if purpose:
            with tags(purpose=purpose):
                return await self.complete(role, messages, max_tokens=max_tokens, temperature=temperature,
                                           json_schema=json_schema, no_cache=no_cache, trace=trace)
        # Production behaviour for the profile writer (see PROD_LIKE_PURPOSES)
        prod_like = TAGS.get().get("purpose") in PROD_LIKE_PURPOSES
        if prod_like:
            no_cache = True
        trace = {} if trace is None else trace
        key = self._key(role, messages, max_tokens, temperature, json_schema)
        row = None if no_cache else self.cache.execute(
            "SELECT text, model, input_tokens, output_tokens, latency_ms FROM cache WHERE key=?",
            (key,)).fetchone()
        if row:
            call_id = self._log(role, row[1], True, True, row[2], row[3], row[4])
            return Completion(row[0], row[1], row[2], row[3], row[4], True, call_id)
        backend = self.backends[role]
        result, last_error = None, None
        quota_waited = 0.0
        async with self.sem:
            attempt = -1
            call_id = None
            while attempt < self.retries:
                attempt += 1
                # Every attempt is a request of its own: it is charged for, it leaves one
                # `cached=0` row behind, and so it is checked against the role's budget, counted
                # and written here, at the send boundary, rather than once per `complete` call.
                # Counting the first attempt only let a retried reply spend past `max_calls`;
                # recording the request only once it came back lost the ones a stop interrupted.
                call_id = self._reserve(role, backend.model)
                started = time.monotonic()
                try:
                    raw = {}
                    raw_token = RAW.set(raw)
                    try:
                        result = await backend.call(messages, max_tokens, temperature, json_schema)
                    finally:
                        RAW.reset(raw_token)
                    latency = (time.monotonic() - started) * 1000
                    trace.update(raw, text=result[0], latency_ms=latency, cut_off=bool(result[4]),
                                 input_tokens=result[2], output_tokens=result[3])
                    trace["samples"] = trace.get("samples", 0) + 1
                    # An empty or cut-off reply is a sampling accident, not an answer, and
                    # it is never cached - so re-sample it here instead of making the caller pay. For
                    # the writer role the caller is a memory batch, and it dies after three of these.
                    if not (result[0] or "").strip():
                        last_error = LLMError(f"role {role}: empty completion")
                    elif result[4]:
                        last_error = LLMError(
                            f"role {role}: the provider stopped at the token limit ({result[3]} "
                            f"tokens); raise max_tokens for this role instead of keeping a cut-off reply")
                    else:
                        break
                    self._settle(call_id, result[1], False, result[2], result[3], latency,
                                 repr(last_error)[:500])
                    result = None
                    if prod_like:
                        break  # one sample per attempt, as in production
                    if attempt < self.retries:
                        await asyncio.sleep(min(60.0, 2 ** attempt) * (0.5 + random.random()))
                    continue
                except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                    last_error = exc
                    latency = (time.monotonic() - started) * 1000
                    trace.setdefault("transport_errors", []).append(f"{type(exc).__name__}: {str(exc)[:200]}")
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    if is_quota(exc, status) and quota_waited < self.quota_max_wait:
                        # The budget resets on a clock; waiting costs time, losing the run costs the
                        # whole replay. The attempt is not spent: only the wall clock is.
                        wait = min(self.quota_wait, self.quota_max_wait - quota_waited)
                        quota_waited += wait
                        trace["quota_waited_s"] = round(quota_waited)
                        logging.getLogger("bench").warning(
                            "role %s: provider quota exhausted (%s); waiting %.0f s, %.0f s so far",
                            role, status, wait, quota_waited)
                        self._settle(call_id, backend.model, False, 0, 0, latency,
                                     f"quota wait {wait:.0f}s: {str(exc)[:200]}")
                        attempt -= 1
                        await asyncio.sleep(wait)
                        continue
                    # The request left the machine and failed there: its own row, reserved before
                    # the send, takes the error, so the log carries one row per counted request.
                    self._settle(call_id, backend.model, False, 0, 0, latency, repr(exc)[:500])
                    if status is not None and status < 500 and status not in (408, 409, 429):
                        break  # a client error does not improve on retry
                    if attempt < self.retries:
                        await asyncio.sleep(min(60.0, 2 ** attempt) * (0.5 + random.random()))
        if result is None:
            trace["error"] = repr(last_error)[:500]
            raise LLMError(f"role {role}: {last_error!r}")
        # `result` survives the loop only on a usable reply: an empty or cut-off completion is a
        # failure of its attempt, settled on its own row inside the loop and never cached.
        text, model, tin, tout, _cut_off = result
        if not prod_like:
            self.cache.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?,?,?,?,?)",
                               (key, text, model, tin, tout, latency, time.time()))
            self.cache.commit()
        self._settle(call_id, model, True, tin, tout, latency)
        return Completion(text, model, tin, tout, latency, False, call_id)


def load_config(path: str | Path | None) -> dict:
    """Read a TOML config; `stub` replaces every role with the deterministic stub backend."""
    import tomllib
    if path in (None, "stub"):
        return stub_config()
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def stub_config() -> dict:
    """Every role on the deterministic stub: the offline run, with no key and no cost."""
    roles = {r: {"backend": "stub", "model": f"stub-{r}"}
             for r in ("cheap", "writer", "raw_compact", "compaction", "answer", "judge", "judge2")}
    return {"roles": roles, "llm": {"concurrency": 4, "retries": 0}}
