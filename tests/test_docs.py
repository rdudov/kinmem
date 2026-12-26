"""The Python examples of README.md and docs/INTEGRATION.md run as written, on a scripted gateway.

Each fragment is executed in order in one namespace that supplies what the text says the
reader already has (`connection`, `log`, `gateway`, `your_model`, ...); the functions the
fragments define are then called. The figures the write-path docs quote are checked against
the code, and the README's demo output against the demo.
"""

import ast
import asyncio
import importlib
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


def fragments(name, language="python"):
    return re.findall(rf"```{language}\n(.*?)```", (ROOT / name).read_text(encoding="utf-8"), re.S)


async def run(source, namespace, name):
    result = eval(compile(source, name, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT), namespace)
    if inspect.iscoroutine(result):
        await result


async def background_work():
    await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))


class DocsGateway(StubGateway):
    """The initial-load replies of the bootstrap tests, plus the write and read purposes."""

    keywords = ["walk"]                                  # what the scripted search looks for

    async def complete(self, call):
        if call.purpose == "search_keywords":
            self.calls.append(call)
            return ModelReply(json.dumps({"main_topic": self.keywords[0], "keywords": self.keywords,
                                          "keywords_alt": []}))
        if call.purpose == "memory_profile_update":
            self.calls.append(call)
            return ModelReply('{"edits": []}')
        if call.purpose == "memory_query_select":
            self.calls.append(call)
            data = json.loads(call.prompt)
            store = data["memory_store"]
            return ModelReply(json.dumps({"record_ids": [r["id"] for r in store["records"]],
                                          "histories": [{"track_id": t["id"], "event_ids": [e["id"] for e in t["timeline"]]}
                                                        for t in store["tracks"]]}))
        if call.purpose == "memory_raw_compact":
            self.calls.append(call)
            best = [row for row in json.loads(call.prompt)["conversation_history"] if row.get("match_rank") == 1]
            return ModelReply(f"The user said: {best[0]['content']} ({best[0]['id']})" if best else "")
        return await super().complete(call)


def chat(log, exchanges, user=USER):
    turns = []
    for n in range(exchanges):
        stamp = f"2026-01-{1 + n // 10:02}T10:{n % 60:02}:00"
        turns.append([log.append(user, "user", "My name is Ada." if n == 0 else f"Day {n}: an evening walk.",
                                 timestamp=stamp),
                      log.append(user, "assistant", "Noted.", timestamp=stamp)])
    return turns


class YourModel:
    """The reader's own reply model: records what it is sent and answers only from that."""

    def __init__(self):
        self.requests = []

    async def __call__(self, *, system, messages):
        self.requests.append((system, messages))
        if "sofa" in messages[-1]["content"]:
            # Both events must reach the model, or it cannot explain the two dates.
            if SALE in system and CALLED_OFF in system:
                return SOFA_REPLY
            return "I don't remember why."
        return "Sam." if "User · Name: Sam" in system else "I don't know your name yet."


# The README's August question: two earlier events, as its premise says, are already in memory.
SALE, CALLED_OFF = "Selling the sofa: moving to Porto in June.", "The move fell through; staying in Leeds."
SOFA_REPLY = ("You were selling it because you were moving to Porto in June. "
              "In May the move fell through, and you decided to stay in Leeds.")


def sofa_history(log, profiles, user_id):
    """Sam's conversation from March to August with the sale and the cancelled move in the profile, as a story."""
    hello = log.append(user_id, "user", "Hi, I'm Sam.", timestamp="2026-03-04T09:00:00")
    log.append(user_id, "assistant", "Hi Sam!", timestamp="2026-03-04T09:00:05")
    april = log.append(user_id, "user", "We're moving to Porto in June, so we're selling the sofa.",
                       timestamp="2026-04-02T18:00:00")
    log.append(user_id, "assistant", "Good luck with the move!", timestamp="2026-04-02T18:00:05")
    may = log.append(user_id, "user", "The move fell through. We're staying in Leeds.", timestamp="2026-05-14T19:00:00")
    log.append(user_id, "assistant", "Sorry to hear that.", timestamp="2026-05-14T19:00:05")
    for n in range(30):                                  # June and July: enough turns to push May out of `recent`
        stamp = f"2026-{6 + n // 15:02}-{1 + n % 15:02}T20:00:00"
        log.append(user_id, "user", f"Day {n}: a quiet evening at home.", timestamp=stamp)
        log.append(user_id, "assistant", "Sounds nice.", timestamp=stamp)
    profiles.create_profile(user_id=user_id, profile={
        "core_ids": ["name"],
        "records": [{"id": "name", "subject": "User", "field": "Name", "value": "Sam", "status": "current",
                     "dates": ["2026-03-04"], "source_ids": [f"db:{hello['id']}"]}],
        "tracks": [{"id": "t01", "title": "Moving to Porto", "state": "closed", "timeline": [
            {"id": "t01-e001", "date": "2026-04-02", "event": SALE, "source_ids": [f"db:{april['id']}"]},
            {"id": "t01-e002", "date": "2026-05-14", "event": CALLED_OFF, "source_ids": [f"db:{may['id']}"]}]}],
    })
    return april, may


async def readme_setup(tmp_path, monkeypatch, start=True):
    """README "Set up" (and "Start memory for a user"), run as printed; the reply contexts are kept."""
    readme = fragments("README.md")
    assert len(readme) == 5, "a fragment was added or removed: run it here too"
    monkeypatch.chdir(tmp_path)                      # "Set up" opens chat.sqlite3 in the current directory
    gateway, your_model = DocsGateway(), YourModel()
    ns = {"gateway": gateway, "your_model": your_model, "YOUR_INSTRUCTIONS": "You are a helpful assistant."}
    # readme[0] builds a real gateway; test_readme_provider_fragment_builds_a_gateway runs it.
    await run(readme[1], ns, "README#1")             # Set up
    contexts, assemble = [], ns["assembler"].assemble

    async def kept(**kwargs):
        contexts.append(await assemble(**kwargs))
        return contexts[-1]

    monkeypatch.setattr(ns["assembler"], "assemble", kept)
    if start:
        await run(readme[2], ns, "README#2")         # Start memory for a user
    return readme, ns, contexts


async def test_readme_start_memory_stores_the_fact_with_its_source(tmp_path, monkeypatch):
    readme, ns, _ = await readme_setup(tmp_path, monkeypatch)
    record, = ns["profiles"].load_profile("u1")[0]["records"]
    assert (record["value"], record["source_ids"]) == ("Sam", [f"db:{ns['first']['id']}"])
    await run(readme[2], ns, "README#2 again")       # a second message from the same user creates nothing
    assert ns["profiles"].load_profile("u1")[0]["records"] == [record]


async def test_readme_august_question_is_answered_from_memory(tmp_path, monkeypatch, capsys):
    """README "Answer a message" as printed: the August question, with April and May already in memory."""
    readme, ns, contexts = await readme_setup(tmp_path, monkeypatch, start=False)
    log, your_model = ns["log"], ns["your_model"]
    ns["user_id"] = "u1"                             # Sam, as in "Start memory for a user"
    ns["gateway"].keywords = ["sofa"]
    april, may = sofa_history(log, ns["profiles"], "u1")
    before = len(log.get_recent_messages("u1", 1_000))

    await run(readme[3], ns, "README#3")             # define answer
    await run(readme[4], ns, "README#4")             # the August question
    question = "Do you remember why we were selling the sofa?"
    (system, messages), = your_model.requests
    context, = contexts
    # Both events come from memory, with their sources, not from the recent turns.
    assert SALE in context.text and CALLED_OFF in context.text and system.endswith(context.text)
    assert {april["id"], may["id"]} <= set(context.source_ids)
    earlier = json.dumps(messages[:-1])
    assert all(word not in earlier for word in ("sofa", "Porto", "Leeds"))
    # The question goes to the model once, last.
    assert [m["content"] for m in messages].count(question) == 1 and messages[-1] == {"role": "user", "content": question}
    # The reply is printed, returned and stored after the question.
    assert ns["reply_text"] == SOFA_REPLY and capsys.readouterr().out.strip() == SOFA_REPLY
    assert [m["content"] for m in log.get_recent_messages("u1", 2)][::-1] == [question, SOFA_REPLY]
    assert len(log.get_recent_messages("u1", 1_000)) == before + 2
    await background_work()                          # the writes the fragment scheduled
    assert log.next_query_memory_batch("u1") is None


async def test_readme_assistant_reply_is_what_the_model_answered():
    """The comment under the call quotes the reply the scripted model gives with both events in memory."""
    block = fragments("README.md")[4]
    quoted = " ".join(line.lstrip("# ").strip() for line in block.split("# Assistant:")[1].splitlines())
    assert quoted.strip('" ') == SOFA_REPLY
    assert '# User: "Do you remember why we were selling the sofa?"' in block


async def test_readme_answer_sends_only_the_recent_window_of_a_long_log(tmp_path, monkeypatch):
    """The README's `answer` on a log longer than the recent window: the write summarizes, the read stays bounded."""
    readme, ns, contexts = await readme_setup(tmp_path, monkeypatch)
    log, gateway, your_model = ns["log"], ns["gateway"], ns["your_model"]
    earlier = chat(log, 40, user="u1")
    await run(readme[3], ns, "README#3")             # define answer
    message = log.append("u1", "user", "What should you call me?")
    assert await ns["answer"](user_id="u1", message=message) == "Sam."
    (system, messages), = your_model.requests
    assert "evening" in system
    assert messages[-1] == {"role": "user", "content": "What should you call me?"}
    assert [m["content"] for m in messages].count("What should you call me?") == 1
    assert len(messages) == len(contexts[-1].recent) + 1 <= 2 * 15 + 1 < 2 * len(earlier)

    await background_work()
    assert log.get_latest_l1_aggregate("u1") is not None
    assert "memory_profile_update" in {call.purpose for call in gateway.calls}
    assert log.next_query_memory_batch("u1") is None


async def test_readme_demo_output_is_what_the_demo_prints(capsys, monkeypatch):
    """README "Install and try it" shows the end of examples/sqlite_chat.py's output; `…` elides."""
    shown, = fragments("README.md", language="text")
    monkeypatch.syspath_prepend(str(ROOT / "examples"))
    await importlib.import_module("sqlite_chat").main()
    printed = capsys.readouterr().out.splitlines()
    for line in shown.splitlines():
        if line.endswith("…"):
            assert any(p.startswith(line[:-1].rstrip()) for p in printed), line
        else:
            assert line in printed, line


async def test_readme_provider_fragment_builds_a_gateway(monkeypatch):
    """README "Connect your models": no request is sent, the gateway is only built."""
    pytest.importorskip("aiohttp")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    ns = {}
    await run(fragments("README.md")[0], ns, "README#0")
    assert ns["gateway"] is not None


async def test_integration_fragments_run_in_order(capsys):
    integration = fragments("docs/INTEGRATION.md")
    assert len(integration) == 7, "a fragment was added or removed: run it here too"
    connection = sqlite3.connect(":memory:")
    log = SQLiteConversationLog(connection, "my-bot")
    events, kept, your_model = [], [], YourModel()
    ns = {"connection": connection, "log": log, "gateway": DocsGateway(), "report_event": lambda *a, **k: events.append(a),
          "saved_progress": None, "keep_progress": kept.append, "YOUR_INSTRUCTIONS": "Be brief."}
    chat(log, 40, user="u1")

    await run(integration[0], ns, "INTEGRATION#0")       # 4. bind users
    stores = ns["stores"]
    ns["user_id"] = "u1"                                 # a user with a history
    await run(integration[1], ns, "INTEGRATION#1")       # 5. the initial load
    assert ns["profile"] is not None and stores.for_user("u1") is not None
    assert ns["plan"].model_calls > 0 and kept
    assert "minutes" in capsys.readouterr().out
    ns["user_id"] = "u2"                                 # a new user, from here to the end
    await run(integration[2], ns, "INTEGRATION#2")       # 5. create_profile for a new user
    assert stores.for_user("u2") is not None
    first = ns["first"]

    await run(integration[3], ns, "INTEGRATION#3")       # 6. the reply context
    message, system, messages = await ns["reply_prompt"]("u2", "What should you call me?")
    assert "User · Name: Sam" in system
    assert messages == [{"role": "user", "content": "Hi, I'm Sam."},
                        {"role": "user", "content": "What should you call me?"}]

    await run(integration[4], ns, "INTEGRATION#4")       # 6. advanced: synthesize with own hits
    context, provenance = await ns["memory_for"]("u2", "What should you call me?", [], [])
    assert "Name: Sam" in context and any(first["id"] in span["source_ids"] for span in provenance)
    assert await ns["memory_for"]("nobody", "hi", [], []) == ("", ())

    ns.update(message=message, reply_text=await your_model(system=system, messages=messages))
    await run(integration[5], ns, "INTEGRATION#5")       # 7. write after the turn
    await background_work()
    assert ns["reply"]["content"] == "Sam." and log.next_query_memory_batch("u2") is None
    await run(integration[6], ns, "INTEGRATION#6")       # 7. recover the queue
    assert ns["result"].stop == "empty" and ns["result"].calls == 0


async def test_providers_example_runs_offline(monkeypatch, capsys):
    """examples/providers.py makes the calls it promises, here on scripted replies instead of the network."""
    pytest.importorskip("aiohttp")
    from kinmem import READER, SERVICE, WRITER

    monkeypatch.syspath_prepend(str(ROOT / "examples"))
    example = importlib.import_module("providers")
    classes = {"context_compression_l1": WRITER, "memory_profile_update": WRITER,
               "memory_query_select": SERVICE, "memory_raw_compact": READER}

    class Offline:
        def __init__(self, events):
            self.events = events

        async def complete(self, call):
            data = None if call.purpose == "context_compression_l1" else json.loads(call.prompt)
            if call.purpose == "context_compression_l1":
                content = "[2026-05-03] The user adopted a grey cat named Pixel."
            elif call.purpose == "memory_profile_update":
                source = next(m for m in data["new_messages"] if "Pixel" in m["text"] and m["evidence"])
                content = json.dumps({"edits": [{"action": "add_record", "subject": "Pixel", "field": "Cat",
                                                 "text": "The user's grey cat is called Pixel.",
                                                 "sources": [source["id"]]}]})
            elif call.purpose == "memory_query_select":
                content = json.dumps({"record_ids": [r["id"] for r in data["memory_store"]["records"]
                                                     if r["id"] not in data["memory_store"]["fixed_core_ids"]],
                                      "histories": []})
            else:
                best = next(r for r in data["conversation_history"] if r.get("match_rank") == 1)
                content = f"The cat is called Pixel ({best['id']})."
            self.events("kinmem.providers", "call", purpose=call.purpose, model_class=classes[call.purpose],
                        provider="offline", model="scripted", reasoning="none", max_tokens=call.max_tokens,
                        outcome="ok", finish_reason="stop", latency_ms=0, usage={})
            return ModelReply(content)

    monkeypatch.setattr(example, "from_env", lambda *, events: Offline(events))
    await example.main()
    out = capsys.readouterr().out
    assert "Pixel" in out and {c["purpose"] for c in example.CALLS} == set(classes)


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


# The read and write calls take the user and one stored message or turn, by name; the conversation comes
# from the log.
CALL_ARGS = {"assemble": {"user_id", "message"}, "window": {"user_id", "message"},
             "index_message": {"user_id", "message"}, "compress_context_background": {"user_id", "turn"}}


def test_documented_calls_pass_no_conversation():
    sources = [(name, code) for name in ("README.md", "docs/INTEGRATION.md") for code in fragments(name)]
    sources += [(str(p.relative_to(ROOT)), p.read_text(encoding="utf-8")) for p in sorted((ROOT / "examples").glob("*.py"))]
    seen, wrong = set(), []
    for name, code in sources:
        for node in ast.walk(ast.parse(code)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in CALL_ARGS:
                seen.add(node.func.attr)
                named = {keyword.arg: keyword.value for keyword in node.keywords}
                turn = named.get("turn")
                if node.args or set(named) != CALL_ARGS[node.func.attr] or (
                        isinstance(turn, ast.List) and len(turn.elts) != 2):
                    wrong.append(f"{name}:{node.lineno}: {ast.unparse(node)}")
    assert not wrong, "\n".join(wrong)
    assert {"assemble", "compress_context_background"} <= seen
