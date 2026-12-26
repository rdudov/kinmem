"""Provider adapters against a local HTTP server that plays DeepSeek, Gemini and OpenRouter."""

import asyncio
import json
from contextlib import closing
from datetime import datetime, timezone
from email.utils import format_datetime

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web
from aiohttp.test_utils import TestServer

from kinmem import (MODEL_CLASSES, READER, SERVICE, STRONG, WRITER, MemorySettings, ModelCall,
                    ModelFailure, QueryMemorySynthesizer)
from kinmem.providers import (MEASURED_ROUTES, OPENROUTER_ROUTES, DeepSeek, Gemini, OpenRouter, ProviderGateway,
                              Route, from_env)

from conftest import chat_log

SCHEMA = {"type": "object", "properties": {"record_ids": {"type": "array", "items": {"type": "string"}}},
          "additionalProperties": False}
FENCED = '```json\n{"record_ids":["r1"]}\n```'


def chat(text, finish="stop", **message):
    return {"choices": [{"message": {"role": "assistant", "content": text, **message}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def gemini(text, finish="STOP", **extra):
    return {"candidates": [{"content": {"role": "model", "parts": [
        {"text": "thinking about it", "thought": True}, {"text": text}]}, "finishReason": finish}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 7}, **extra}


# Per provider: the adapter, its route, and response bodies for each case.
PROVIDERS = {
    "deepseek": dict(
        adapter=DeepSeek, route=Route("deepseek", "deepseek-flash", "low", reserve_tokens=100),
        ok=lambda text: chat(text), cut=lambda text: chat(text, "length"),
        refused=[chat("", "content_filter"), chat("partial", "insufficient_system_resource")]),
    "gemini": dict(
        adapter=Gemini, route=Route("gemini", "gemini-4-hydrogen", "low", reserve_tokens=100),
        ok=lambda text: gemini(text), cut=lambda text: gemini(text, "MAX_TOKENS"),
        refused=[gemini("", "SAFETY"), {"promptFeedback": {"blockReason": "SAFETY"}}, {"candidates": []}]),
    "openrouter": dict(
        adapter=OpenRouter, route=Route("openrouter", "google/gemini-4-hydrogen", "low", reserve_tokens=100),
        ok=lambda text: chat(text), cut=lambda text: chat(text, "length"),
        refused=[chat("", "content_filter"), chat("no", refusal="I can't help with that"),
                 {"error": {"code": 502, "message": "upstream"}},
                 {"choices": [{"message": {"content": ""}, "finish_reason": "error", "error": {"code": 500}}]}]),
}


class FakeProvider:
    """Answers every POST with its scheduled stub response and records the request."""

    def __init__(self):
        self.replies, self.requests = [], []
        app = web.Application()
        app.router.add_post("/{tail:.*}", self.handle)
        self.server = TestServer(app)

    async def handle(self, request):
        self.requests.append({"path": request.path, "headers": dict(request.headers), "json": await request.json()})
        status, body, delay, headers = self.replies.pop(0)
        await asyncio.sleep(delay)
        if status is None:
            request.transport.close()
            return web.Response()
        if callable(body):
            body = body(self.requests[-1]["json"])
        return web.Response(status=status, text=body if isinstance(body, str) else json.dumps(body),
                            content_type="application/json", headers=headers)

    def reply(self, body, status=200, delay=0.0, headers=None):
        self.replies.append((status, body, delay, headers))


@pytest.fixture
async def fake():
    provider = FakeProvider()
    await provider.server.start_server()
    yield provider
    await provider.server.close()


def call(**options):
    return ModelCall(**{"purpose": "memory_query_select", "prompt": "question", "model_class": SERVICE,
                        "max_tokens": 500, "system_prompt": "select", "temperature": 0.0, **options})


def adapter(fake, name, events=None):
    spec = PROVIDERS[name]
    kwargs = {"events": events} if events else {}
    return spec["adapter"]("secret-key", base_url=str(fake.server.make_url("")), **kwargs), spec["route"]


@pytest.mark.parametrize("name", PROVIDERS)
async def test_success_returns_text_and_reports_usage(fake, name):
    events = []
    client, route = adapter(fake, name, events=lambda *a, **k: events.append((a, k)))
    fake.reply(PROVIDERS[name]["ok"]("Sam"))
    reply = await client.complete(call(), route)
    assert reply.content == "Sam"   # Gemini thought parts are left out
    (component, event), fields = events[0]
    assert (component, event, fields["outcome"], fields["provider"]) == ("kinmem.providers", "call", "ok", name)
    assert fields["usage"] and fields["model"] == route.model and fields["purpose"] == "memory_query_select"
    assert "secret-key" not in json.dumps(fake.requests[0]["json"])


@pytest.mark.parametrize("name", PROVIDERS)
async def test_fenced_json_is_returned_unchanged(fake, name):
    client, route = adapter(fake, name)
    fake.reply(PROVIDERS[name]["ok"](FENCED))
    assert (await client.complete(call(), route)).content == FENCED


@pytest.mark.parametrize("name", PROVIDERS)
async def test_refusal_safety_and_provider_errors_are_empty(fake, name):
    client, route = adapter(fake, name)
    for body in PROVIDERS[name]["refused"]:
        fake.reply(body)
        assert (await client.complete(call(), route)).content == ""


@pytest.mark.parametrize("name", PROVIDERS)
@pytest.mark.parametrize("status,body", [(429, {"error": "rate limited"}), (500, "oops"), (200, "not json"),
                                         (200, [1, 2])])
async def test_http_errors_and_malformed_bodies_are_empty(fake, name, status, body):
    client, route = adapter(fake, name)
    fake.reply(body, status=status)
    assert (await client.complete(call(), route)).content == ""


@pytest.mark.parametrize("name", PROVIDERS)
async def test_timeout_is_empty(fake, name):
    events = []
    client, route = adapter(fake, name, events=lambda *a, **k: events.append(k))
    fake.reply(PROVIDERS[name]["ok"]("late"), delay=1.0)
    reply = await client.complete(call(timeout=0.1), route)
    assert reply.content == "" and reply.failure == ModelFailure("provider_timeout")
    assert events[0]["outcome"] == "failed" and events[0]["error"] == "TimeoutError"


@pytest.mark.parametrize("name", PROVIDERS)
async def test_a_reply_cut_at_the_limit_is_returned_and_told_apart_from_empty(fake, name, caplog):
    events = []
    client, route = adapter(fake, name, events=lambda *a, **k: events.append(k))
    fake.reply(PROVIDERS[name]["cut"]('{"record_ids":["r'))
    fake.reply(PROVIDERS[name]["cut"](""))
    assert (await client.complete(call(), route)).content == '{"record_ids":["r'
    assert (await client.complete(call(), route)).content == ""
    assert [e["outcome"] for e in events] == ["truncated", "reasoning_exhausted"]
    assert "reasoning_exhausted" in caplog.text


async def test_deepseek_request_body(fake):
    client, route = adapter(fake, "deepseek")
    fake.reply(chat("ok"))
    fake.reply(chat("ok"))
    await client.complete(call(json_schema=SCHEMA), route)
    await client.complete(call(), Route("deepseek", "deepseek-flash", "none"))
    first, second = (r["json"] for r in fake.requests)
    assert fake.requests[0]["path"] == "/chat/completions"
    assert fake.requests[0]["headers"]["Authorization"] == "Bearer secret-key"
    assert first["model"] == "deepseek-flash" and first["max_tokens"] == 600   # 500 + reserve
    assert first["thinking"] == {"type": "enabled"} and first["reasoning_effort"] == "low"
    assert first["messages"] == [{"role": "system", "content": "select"}, {"role": "user", "content": "question"}]
    assert "response_format" not in first   # DeepSeek has no JSON schema output
    assert second["thinking"] == {"type": "disabled"} and "reasoning_effort" not in second


async def test_gemini_request_body(fake):
    client, route = adapter(fake, "gemini")
    fake.reply(gemini("ok"))
    await client.complete(call(json_schema=SCHEMA), route)
    request = fake.requests[0]
    assert request["path"] == "/models/gemini-4-hydrogen:generateContent"
    assert request["headers"]["x-goog-api-key"] == "secret-key"
    body = request["json"]
    assert body["systemInstruction"] == {"parts": [{"text": "select"}]}
    assert body["contents"] == [{"role": "user", "parts": [{"text": "question"}]}]
    assert body["generationConfig"] == {
        "maxOutputTokens": 600, "temperature": 0.0, "thinkingConfig": {"thinkingLevel": "LOW"},
        "responseMimeType": "application/json", "responseJsonSchema": SCHEMA}


async def test_openrouter_request_body(fake):
    client, route = adapter(fake, "openrouter")
    fake.reply(chat("ok"))
    await client.complete(call(json_schema=SCHEMA), route)
    body = fake.requests[0]["json"]
    assert fake.requests[0]["headers"]["Authorization"] == "Bearer secret-key"
    assert body["model"] == "google/gemini-4-hydrogen" and body["max_tokens"] == 600
    assert body["reasoning"] == {"effort": "low", "exclude": True}
    assert body["provider"] == {"allow_fallbacks": False, "require_parameters": True}
    assert body["response_format"] == {"type": "json_schema", "json_schema": {
        "name": "memory_query_select", "strict": False, "schema": SCHEMA}}


async def test_no_reasoning_level_sends_nothing(fake):
    for name, field in [("deepseek", "reasoning_effort"), ("openrouter", "reasoning")]:
        client, route = adapter(fake, name)
        fake.reply(chat("ok"))
        await client.complete(call(), Route(name, "m"))
        assert field not in fake.requests[-1]["json"] and "thinking" not in fake.requests[-1]["json"]
    client, route = adapter(fake, "gemini")
    fake.reply(gemini("ok"))
    await client.complete(call(), Route("gemini", "m"))
    assert "thinkingConfig" not in fake.requests[-1]["json"]["generationConfig"]


async def test_gateway_routes_each_class_to_its_own_model(fake):
    url = str(fake.server.make_url(""))
    routes = {SERVICE: Route("gemini", "lite", "minimal"), WRITER: Route("deepseek", "flash", "low"),
              READER: Route("gemini", "hydrogen", "low"), STRONG: Route("openrouter", "neon", "low", 4096)}
    gateway = ProviderGateway(routes, {"deepseek": DeepSeek("k", base_url=url), "gemini": Gemini("k", base_url=url),
                                       "openrouter": OpenRouter("k", base_url=url)})
    for model_class, body in [(SERVICE, gemini("a")), (WRITER, chat("b")), (READER, gemini("c")), (STRONG, chat("d"))]:
        fake.reply(body)
        await gateway.complete(call(model_class=model_class))
    paths = [r["path"] for r in fake.requests]
    assert paths == ["/models/lite:generateContent", "/chat/completions", "/models/hydrogen:generateContent",
                     "/chat/completions"]
    assert fake.requests[1]["json"]["model"] == "flash" and fake.requests[3]["json"]["max_tokens"] == 4596
    with pytest.raises(ValueError, match="no route"):
        ProviderGateway({SERVICE: routes[SERVICE]}, gateway.adapters)
    with pytest.raises(ValueError, match="no adapter"):
        ProviderGateway(routes, {"gemini": gateway.adapters["gemini"]})


def test_presets_give_every_class_its_own_model_and_reasoning_level():
    for preset in (MEASURED_ROUTES, OPENROUTER_ROUTES):
        assert set(preset) == {SERVICE, WRITER, READER, STRONG}
        assert len({route.model for route in preset.values()}) == 4
        assert all(route.reasoning for route in preset.values())
    assert MEASURED_ROUTES[WRITER] == Route("deepseek", "deepseek-flash", "low")
    assert MEASURED_ROUTES[READER] == Route("gemini", "gemini-4-hydrogen", "low")
    assert MEASURED_ROUTES[SERVICE].model == "gemini-3.1-flash-lite"


def test_from_env_reads_keys_and_overrides():
    direct = from_env({"DEEPSEEK_API_KEY": "d", "GEMINI_API_KEY": "g", "KINMEM_READER_MODEL": "gemini-x"})
    assert set(direct.adapters) == {"deepseek", "gemini"}
    assert direct.routes[READER] == Route("gemini", "gemini-x", "low")
    assert direct.adapters["deepseek"].api_key == "d" and direct.adapters["gemini"].api_key == "g"
    routed = from_env({"OPENROUTER_API_KEY": "o", "DEEPSEEK_API_KEY": "d"})
    assert set(routed.adapters) == {"openrouter"} and routed.routes == dict(OPENROUTER_ROUTES)
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        from_env({})
    with pytest.raises(ValueError, match="GEMINI_API_KEY is not set"):
        from_env({"DEEPSEEK_API_KEY": "d"}, routes=MEASURED_ROUTES)


class ScriptedProviders(FakeProvider):
    """Plays both direct providers for the whole example: DeepSeek writes, Gemini selects and reads.

    `select_nothing` makes the selector return no records; `reader_reply` replaces the reader's answer.
    """

    def __init__(self, select_nothing=False, reader_reply=None):
        super().__init__()
        self.select_nothing, self.reader_reply = select_nothing, reader_reply

    async def handle(self, request):
        body = await request.json()
        self.requests.append({"path": request.path, "json": body})
        if request.path == "/chat/completions":
            prompt = body["messages"][-1]["content"]
            if "new_messages" not in prompt:
                return web.json_response(chat("[2026-05-03] Sam adopted a grey cat named Pixel."))
            data = json.loads(prompt)
            source = next(row["id"] for row in data["new_messages"] if "Pixel" in json.dumps(row))
            return web.json_response(chat(json.dumps({"edits": [{
                "action": "add_record", "subject": "Pixel", "field": "Pet",
                "text": "Sam's grey cat is called Pixel.", "sources": [source]}]})))
        data = json.loads(body["contents"][0]["parts"][0]["text"])
        if "memory_store" in data:
            keys = [] if self.select_nothing else [row["id"] for row in data["memory_store"]["records"]]
            return web.json_response(gemini(json.dumps({"record_ids": keys, "histories": []})))
        key = data["conversation_history"][0]["id"]
        reply = f"The cat is Pixel ({key})." if self.reader_reply is None else self.reader_reply
        return web.json_response(gemini(reply))


async def run_providers_example(monkeypatch, provider):
    import runpy
    from pathlib import Path
    examples = Path(__file__).resolve().parents[1] / "examples"
    await provider.server.start_server()
    try:
        url = str(provider.server.make_url(""))
        monkeypatch.setattr(DeepSeek, "base_url", url)
        monkeypatch.setattr(Gemini, "base_url", url)
        for name in ("OPENROUTER_API_KEY", "KINMEM_SERVICE_MODEL", "KINMEM_WRITER_MODEL", "KINMEM_READER_MODEL",
                     "KINMEM_STRONG_MODEL"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "d")
        monkeypatch.setenv("GEMINI_API_KEY", "g")
        monkeypatch.syspath_prepend(str(examples))
        await runpy.run_path(str(examples / "providers.py"))["main"]()
    finally:
        await provider.server.close()


async def test_providers_example_runs_the_whole_cycle_over_http(monkeypatch, capsys):
    provider = ScriptedProviders()
    await run_providers_example(monkeypatch, provider)
    out = capsys.readouterr().out
    profile_read = out.split("Read after reopening the database, from the profile only")[1]
    assert "Sam's grey cat is called Pixel." in profile_read.split("Read with search hits")[0]
    models = [r["json"].get("model") or r["path"] for r in provider.requests]
    select, read = "/models/gemini-3.1-flash-lite:generateContent", "/models/gemini-4-hydrogen:generateContent"
    assert models == ["deepseek-flash", "deepseek-flash", select, select, read]
    # The profile-only read sends no conversation history to any model.
    assert "conversation_history" not in json.dumps(provider.requests[2]["json"])


@pytest.mark.parametrize("script, message", [
    # The reader answers nothing: the library keeps curated memory and records a fallback reason.
    (dict(reader_reply=""), "Reading fell back (raw_compaction:ValueError)"),
    # The saved record is never selected, while conversation search still finds the cat.
    (dict(select_nothing=True), "The saved profile record did not answer"),
], ids=["empty_reader", "record_not_selected"])
async def test_providers_example_fails_when_a_read_does_not_prove_recall(monkeypatch, script, message):
    import re
    with pytest.raises(SystemExit, match=re.escape(message)):
        await run_providers_example(monkeypatch, ScriptedProviders(**script))


@pytest.mark.parametrize("name", PROVIDERS)
@pytest.mark.parametrize("status,reason", [
    (None, "provider_network"), (503, "provider_unavailable"), (429, "provider_rate_limit"),
    (401, "provider_auth"), (403, "provider_auth"), (402, "provider_billing"), (404, "provider_config"),
    (200, None),
])
async def test_dependency_failure_survives_the_adapter(fake, name, status, reason):
    client, route = adapter(fake, name)
    fake.reply(PROVIDERS[name]["ok"](""), status=status, headers={"Retry-After": "82"})
    reply = await client.complete(call(), route)
    assert reply.content == "" and len(fake.requests) == 1
    if reason is None:
        assert reply.failure is None
    else:
        delay = 82 if status in {429, 503} else None
        assert reply.failure == ModelFailure(reason, delay)


async def test_http_date_retry_after(fake, monkeypatch):
    client, route = adapter(fake, "deepseek")
    monkeypatch.setattr("kinmem.providers.adapter.time.time", lambda: 1000)
    date = format_datetime(datetime.fromtimestamp(1180, timezone.utc), usegmt=True)
    fake.reply({}, status=429, headers={"Retry-After": date})
    assert (await client.complete(call(), route)).failure == ModelFailure("provider_rate_limit", 180)


async def test_three_batches_recover_in_order_after_half_hour_and_restart(fake, tmp_path):
    now = 1000
    database = tmp_path / "queue.sqlite"
    client, route = adapter(fake, "deepseek")
    route = Route("deepseek", route.model, route.reasoning)
    gateway = ProviderGateway(dict.fromkeys(MODEL_CLASSES, route), {"deepseek": client})
    initial = {"records": [{"id": "core", "value": "I'm Jules.", "subject": "Jules", "field": "name",
                            "status": "current", "dates": ["2026-03-01"], "source_ids": ["db:1"]}],
               "core_ids": ["core"], "tracks": []}
    expected = ["The reading is on Friday.", "Bring the red folder.", "The hall opens at six."]

    def written(request):
        incoming, = json.loads(request["messages"][-1]["content"])["new_messages"]
        return chat(json.dumps({"edits": [{"action": "add_record", "subject": "Reading", "field": "Details",
                                            "text": incoming["text"], "sources": [incoming["id"]]}]}))

    with closing(chat_log(database).db) as connection:
        # Keep the normal SQLite profile and queue on one connection.
        from kinmem import SQLiteConversationLog, SQLiteProfileStore

        profiles = SQLiteProfileStore(connection, "demo")
        log = SQLiteConversationLog(connection, "demo", clock=lambda: now)
        intro = log.append("u", "user", "I'm Jules.", timestamp="2026-03-01")
        profiles.create_profile("u", initial)
        ids = []
        for detail in expected:
            source = log.append("u", "user", detail, timestamp="2026-03-02")
            ids.append(source["id"])
            log.save_l1_batch("u", "Reading plans", [source], None, False, update_memory=True, previous_originals=[])
        synth = QueryMemorySynthesizer(profiles, "u", gateway)
        fake.reply({}, status=503)
        result = await synth.drain_query_memory("u", log)
        assert result.queue.pending == 3 and result.queue.retry_at == now + 60
        assert result.outcomes[0].reason == "provider_unavailable" and result.calls == 1
        await synth.update_from_compression("u", log)
        assert len(fake.requests) == 1
        now = result.queue.retry_at
        fake.reply({}, status=429, headers={"Retry-After": "120"})
        result = await synth.drain_query_memory("u", log)
        assert result.queue.retry_at == now + 120
        now = result.queue.retry_at
        fake.reply({}, status=429, headers={"Retry-After": "1620"})
        result = await synth.drain_query_memory("u", log)
        assert result.queue.retry_at == 2800 and result.outcomes[0].failures == 0
        assert connection.execute("SELECT failures FROM kinmem_batches ORDER BY id").fetchall() == [(0,)] * 3

    log = chat_log(database)
    with closing(log.db):
        log.clock = lambda: now
        synth = QueryMemorySynthesizer(log.profiles, "u", gateway)
        now = 2799
        waiting = await synth.drain_query_memory("u", log)
        assert waiting.stop == "deferred" and waiting.calls == 0 and waiting.queue.pending == 3
        assert waiting.queue.pause.reason == "provider_rate_limit"
        now = 2800
        for _ in expected:
            fake.reply(written)
        first = await synth.drain_query_memory("u", log, max_calls=2)
        assert first.stop == "call_limit" and first.calls == 2 and first.queue.pending == 1
        assert [outcome.batch_id for outcome in first.outcomes] == [1, 2]
        last = await synth.drain_query_memory("u", log)
        assert last.stop == "empty" and [outcome.batch_id for outcome in last.outcomes] == [3]
        assert (await synth.drain_query_memory("u", log)).calls == 0
        profile, _ = log.profiles.load_profile("u")
        assert profile["records"][0]["source_ids"] == [f"db:{intro['id']}"]
        assert [row["value"] for row in profile["records"][1:]] == expected
        assert [row["source_ids"] for row in profile["records"][1:]] == [[f"db:{ident}"] for ident in ids]
        assert len(fake.requests) == 6 and all(
            item["json"]["reasoning_effort"] == "low" and item["json"]["model"] == "deepseek-flash"
            and item["json"]["max_tokens"] == 12_000 and "response_format" not in item["json"]
            for item in fake.requests
        )


async def test_auth_failure_in_required_row_selection_pauses_before_writer(fake):
    client, route = adapter(fake, "deepseek")
    gateway = ProviderGateway(dict.fromkeys(MODEL_CLASSES, route), {"deepseek": client})
    log = chat_log()
    with closing(log.db):
        log.clock = lambda: 200
        source = log.append("u", "user", "Practice starts on Friday.", timestamp="2026-01-02")
        log.profiles.create_profile("u", {"core_ids": ["core"], "records": [
            {"id": "core", "value": "Ari", "dates": ["2026-01-01"], "source_ids": [f"db:{source['id']}"]}]})
        log.save_l1_batch("u", "Practice", [source], None, False, update_memory=True, previous_originals=[])
        synth = QueryMemorySynthesizer(log.profiles, "u", gateway, settings=MemorySettings(profile_row_selection=True))
        fake.reply({"error": "invalid key"}, status=401)
        result = await synth.drain_query_memory("u", log)
        assert result.calls == len(fake.requests) == 1
        assert result.queue.pause.reason == "provider_auth" and result.queue.retry_at == 2000
        assert result.outcomes[0].failures == 0
