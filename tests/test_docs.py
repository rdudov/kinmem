"""The Python examples of README.md and docs/INTEGRATION.md run as written, on a scripted gateway.

Each fragment is executed in order in one namespace that supplies what the text says the
reader already has (`connection`, `log`, `gateway`, `store`, ...); the functions the fragments
define are then called. The figures the write-path docs quote are checked against the code.
"""

import ast
import asyncio
import inspect
import json
import re
import sqlite3
from pathlib import Path

import pytest

from kinmem import ContextCompressor, ModelReply, ProfileBootstrap, SQLiteConversationLog, SQLiteProfileStore
from kinmem.window import filter_history_by_limits

from test_bootstrap import StubGateway

ROOT = Path(__file__).resolve().parents[1]
USER = "u"


def fragments(name):
    return re.findall(r"```python\n(.*?)```", (ROOT / name).read_text(encoding="utf-8"), re.S)


async def run(source, namespace, name):
    result = eval(compile(source, name, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT), namespace)
    if inspect.iscoroutine(result):
        await result


class DocsGateway(StubGateway):
    """The initial-load replies of the bootstrap tests, plus the write and read purposes."""

    async def complete(self, call):
        if call.purpose == "search_keywords":
            self.calls.append(call)
            return ModelReply(json.dumps({"main_topic": "walks", "keywords": ["walk"], "keywords_alt": []}))
        if call.purpose == "memory_profile_update":
            self.calls.append(call)
            return ModelReply('{"edits": []}')
        if call.purpose == "memory_query_select":
            self.calls.append(call)
            data = json.loads(call.prompt)
            return ModelReply(json.dumps({"record_ids": [r["id"] for r in data["memory_store"]["records"]],
                                          "histories": []}))
        if call.purpose == "memory_raw_compact":
            self.calls.append(call)
            best = next(row for row in json.loads(call.prompt)["conversation_history"] if row.get("match_rank") == 1)
            return ModelReply(f"The user walks in the evening ({best['id']}).")
        return await super().complete(call)


def chat(log, exchanges):
    turns = []
    for n in range(exchanges):
        stamp = f"2026-01-{1 + n // 10:02}T10:{n % 60:02}:00"
        turns.append([log.append(USER, "user", "My name is Ada." if n == 0 else f"Day {n}: an evening walk.",
                                 timestamp=stamp),
                      log.append(USER, "assistant", "Noted.", timestamp=stamp)])
    return turns


async def test_readme_and_integration_fragments_run(capsys):
    readme, integration = fragments("README.md"), fragments("docs/INTEGRATION.md")
    assert (len(readme), len(integration)) == (3, 5), "a fragment was added or removed: run it here too"
    connection = sqlite3.connect(":memory:")
    log = SQLiteConversationLog(connection, "my-bot")
    gateway = DocsGateway()
    turns = chat(log, 40)
    saved = []
    ns = {"connection": connection, "log": log, "gateway": gateway, "user_id": USER,
          "saved_or_none": None, "save": saved.append}

    # README: wiring and after_turn.
    await run(readme[0], ns, "README#0")
    compressor, stores = ns["compressor"], ns["stores"]
    ns["store"] = ns["profile_store"] = SQLiteProfileStore(connection, "my-bot")

    # INTEGRATION 3: the initial load of a user with a history.
    await run(integration[0], ns, "INTEGRATION#0")
    assert ns["profile"] is not None and stores.for_user(USER) is not None
    assert ns["plan"].model_calls > 0 and saved
    assert "minutes" in capsys.readouterr().out

    turns += chat(log, 3)
    ns["after_turn"](USER, turns[-1])
    await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
    assert log.next_query_memory_batch(USER) is None

    # README: the reply context.
    await run(readme[1], ns, "README#1")
    message = log.append(USER, "user", "When do I walk?", timestamp="2026-01-09T12:00:00")
    text, recent = await ns["reply_context"](USER, message)
    assert "(memory)" in text and "evening" in text and recent


async def test_readme_provider_fragment_builds_a_gateway(monkeypatch):
    """README "With real models": no request is sent, the gateway is only built."""
    pytest.importorskip("aiohttp")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    ns = {}
    await run(fragments("README.md")[2], ns, "README#2")
    assert ns["gateway"] is not None


async def test_integration_new_user_binding_and_own_context():
    integration = fragments("docs/INTEGRATION.md")
    connection = sqlite3.connect(":memory:")
    log = SQLiteConversationLog(connection, "my-bot")
    store = SQLiteProfileStore(connection, "my-bot")
    events = []
    message = log.append("u2", "user", "Please call me Sam.", timestamp="2026-04-01T09:00:00")
    ns = {"log": log, "gateway": DocsGateway(), "store": store, "profile_store": store, "user_id": "u2",
          "message": message, "report_event": lambda *a, **k: events.append(a),
          "QueryMemoryStores": __import__("kinmem").QueryMemoryStores, "ContextCompressor": ContextCompressor}

    await run(integration[1], ns, "INTEGRATION#1")       # create_profile for a new user
    await run(integration[2], ns, "INTEGRATION#2")       # bind users
    assert ns["stores"].for_user("u2") is not None

    await run(integration[3], ns, "INTEGRATION#3")       # ContextAssembler with ContextSettings
    text, recent = await ns["reply"]("u2", log.append("u2", "user", "What is my name?",
                                                      timestamp="2026-04-02T09:00:00"))
    assert "Please call me Sam." in text

    await run(integration[4], ns, "INTEGRATION#4")       # advanced: synthesize with own hits
    context, provenance = await ns["memory_for"]("u2", "What is my name?", [], [])
    assert "Please call me Sam." in context and provenance
    assert await ns["memory_for"]("nobody", "hi", [], []) == ("", ())


# -- figures quoted in README.md, docs/MECHANISM.md and docs/INTEGRATION.md -----------------------

async def summary_turns(user_chars, reply_chars, turns=60):
    """The turns after which compress_context_background made a summary."""
    log = SQLiteConversationLog(sqlite3.connect(":memory:"), "bot")
    gateway = StubGateway()
    compressor = ContextCompressor(log, gateway, "bot")
    made = []
    for turn in range(1, turns + 1):
        pair = [log.append(USER, "user", "q" * user_chars, timestamp="2026-04-01"),
                log.append(USER, "assistant", "r" * reply_chars, timestamp="2026-04-01")]
        before = len(gateway.calls)
        await compressor.compress_context_background(USER, pair)
        if len(gateway.calls) > before:
            made.append(turn)
    return made


@pytest.mark.parametrize("user_chars, reply_chars", [(50, 200), (300, 1_500)])
async def test_chat_length_messages_are_summarized_on_one_call_in_three(user_chars, reply_chars):
    made = await summary_turns(user_chars, reply_chars)
    assert 10 <= made[0] <= 15
    assert all(b - a == 3 for a, b in zip(made, made[1:]))


async def test_very_long_messages_overflow_the_window_on_nearly_every_turn():
    made = await summary_turns(1_000, 3_000)
    assert len(made) >= 0.8 * (60 - made[0])


def test_the_window_budget_is_soft_and_a_short_batch_is_possible():
    """MECHANISM "When write does something": the minimum of 8 exchanges wins over 20,000
    characters, and a summary can hold fewer than six messages when fewer are older."""
    rows = [{"id": n, "role": role, "content": ("q" * 1_000 if role == "user" else "r" * 3_000)}
            for n, role in enumerate(["user", "assistant"] * 9)]
    window = filter_history_by_limits(rows, min_pairs=8, max_pairs=15, max_chars=20_000)
    assert len(window) == 16 and sum(len(r["content"]) for r in window) == 32_000
    compressor = ContextCompressor(SQLiteConversationLog(sqlite3.connect(":memory:"), "bot"), StubGateway(), "bot")
    assert compressor._prefix_cut(rows) == 2


@pytest.mark.parametrize("user_chars, reply_chars, summary_calls, discovery_calls, calls, minutes", [
    (100, 400, 98, 3, 116, 19), (300, 3_000, 163, 8, 186, 30), (2_000, 8_000, 489, 50, 554, 86)])
def test_initial_load_figures_for_2000_messages(user_chars, reply_chars, summary_calls, discovery_calls, calls,
                                                minutes):
    log = SQLiteConversationLog(sqlite3.connect(":memory:"), "bot")
    for n in range(1_000):
        log.append(USER, "user", "q" * user_chars, timestamp="2026-04-01")
        log.append(USER, "assistant", "r" * reply_chars, timestamp="2026-04-01")
    plan = ProfileBootstrap(ContextCompressor(log, StubGateway(), "bot"), SQLiteProfileStore(log.db, "bot")).plan(USER)
    assert (plan.summary_calls, plan.discovery_calls, plan.model_calls) == (summary_calls, discovery_calls, calls)
    assert round(plan.seconds(per_call=10.0) / 60) == minutes


# -- links inside the repository ---------------------------------------------------------------

LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")
# README.md links by absolute address so that they also work on PyPI; these point into this tree.
PUBLISHED = re.compile(r"https://(?:github\.com/rdudov/kinmem/blob|raw\.githubusercontent\.com/rdudov/kinmem)/main/")


def slug(heading):
    """GitHub's anchor for a Markdown heading."""
    text = re.sub(r"[`*]|\[([^\]]*)\]\([^)]*\)", r"\1", heading.strip().lower())
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def anchors(path):
    text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S)
    return {slug(m) for m in re.findall(r"^#{1,6} (.+)$", text, re.M)}


def test_links_into_the_repository_resolve():
    if not (ROOT / "benchmark").is_dir():
        pytest.skip("the source archive leaves out benchmark/, which the documents link to")
    sources = [p for p in ROOT.rglob("*.md") if ".git" not in p.parts and "node_modules" not in p.parts
               and not any(part.startswith((".venv", "build", "dist")) for part in p.relative_to(ROOT).parts)]
    broken = []
    for source in sources:
        text = re.sub(r"```.*?```", "", source.read_text(encoding="utf-8"), flags=re.S)
        for target in LINK.findall(text):
            published = PUBLISHED.match(target)
            if re.match(r"[a-z]+:", target) and not published:
                continue
            path, _, anchor = target[published.end():].partition("#") if published else target.partition("#")
            base = ROOT if published else source.parent
            resolved = (base / path).resolve() if path else source
            if not resolved.exists():
                broken.append(f"{source.relative_to(ROOT)}: {target}")
            elif anchor and resolved.suffix == ".md" and anchor not in anchors(resolved):
                broken.append(f"{source.relative_to(ROOT)}: {target} (no such heading)")
    assert not broken, "\n".join(broken)


# The read and write calls take one stored message or turn; the conversation comes from the log.
CALL_ARGS = {"assemble": 2, "window": 2, "index_message": 2, "compress_context_background": 2}


def test_documented_calls_pass_no_conversation():
    sources = [(name, code) for name in ("README.md", "docs/INTEGRATION.md") for code in fragments(name)]
    sources += [(str(p.relative_to(ROOT)), p.read_text(encoding="utf-8")) for p in sorted((ROOT / "examples").glob("*.py"))]
    seen, wrong = set(), []
    for name, code in sources:
        for node in ast.walk(ast.parse(code)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in CALL_ARGS:
                seen.add(node.func.attr)
                if len(node.args) != CALL_ARGS[node.func.attr] or node.keywords:
                    wrong.append(f"{name}:{node.lineno}: {ast.unparse(node)}")
    assert not wrong, "\n".join(wrong)
    assert {"assemble", "compress_context_background"} <= seen
