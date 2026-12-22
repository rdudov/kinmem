# Kinmem

**Conversation memory for assistants that talk to the same people over time.**

> **April** · “We're moving to Porto in June.”<br>
> **May** · “The move fell through. We're staying in Leeds.”<br>
> **August** · “Do you remember why we were selling the sofa?”

A search for “sofa” can find the April listing. To give a useful answer in August, the
assistant also needs to know what happened in May. Kinmem keeps dated facts and stories
alongside a searchable conversation log, so your assistant can recover the plan, the
cancellation and the messages behind both.

**Python 3.11+ · POSIX (tested on Linux) · MIT · Alpha · No runtime dependencies (provider adapters: optional `aiohttp`)**

You bring a chat log, search and an async model gateway. Kinmem compresses older turns,
maintains one profile per user, and returns a bounded block of context with source references.
Your application decides what the assistant says.

[How memory works](docs/MECHANISM.md) · [Connect an app](docs/INTEGRATION.md) ·
[Choose models](docs/MODELS.md) · [Benchmark](docs/BENCHMARK.md)

## Try it without an API key

From a source checkout or an unpacked source archive, run:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python examples/quickstart.py
python examples/sqlite_chat.py
```

The [first demo](examples/quickstart.py) creates a private profile from a confirmed
introduction, retrieves a train booking and prints the IDs of both source messages.
The [second demo](examples/sqlite_chat.py) processes a chat with 20 turns through SQLite,
compresses older messages, writes a new fact and recalls it. Both use scripted model
responses and disposable storage.

For live models install `kinmem[providers]` and call `kinmem.providers.from_env()`.
It returns a ready gateway with direct DeepSeek, Gemini and OpenRouter adapters. Different stages use
different models: a fast model selects memories, a cheap reasoning model writes the profile, a
long-context model reads search hits ([routes](docs/MODELS.md), [live example](examples/providers.py)).

## Read before a reply

```python
from kinmem import QueryMemoryStores, SQLiteProfileStore

# Profiles live in your database, one per assistant and user. SQLite is the reference store.
stores = QueryMemoryStores(gateway, SQLiteProfileStore(connection, assistant_id))

async def recall(user_id, question, search_hits, report_fallback):
    profile = stores.for_user(user_id)
    if profile is None:
        return ""
    # Only supply messages the authenticated user is authorized to read.
    result = await profile.synthesize(question, user_id, raw_fragments=search_hits)
    if result.path == "raw" or result.fallback_reason:
        report_fallback(result.path, result.fallback_reason)
    # A failed selector may still return corrections. Search hits are never attached automatically.
    return result.context
```

Pass this text as **untrusted context**. You can inspect `result.provenance` to map a
passage back to the chat log. The [integration guide](docs/INTEGRATION.md) covers
initialization, background writes, failure handling and the host's privacy responsibilities.

## How close can retrieval get to reading everything?

![Comparison of nine approaches. Only the full transcript scored higher than profiles with search.](docs/benchmark.svg)

On one synthetic year of Russian-language conversation the original system scored **83.75%** of available
points. Reading the entire history scored **89.38%**. The answer model received **6,375**
input tokens on average instead of **120,478**. The primary judge (GLM-5.4) gave equal scores on 63 of 80 questions.
This small sample cannot establish equal performance.

The comparison measures the system before extraction into this English package. Recall
itself used another **48,807** input tokens per question on average, plus separate
background writes. See the [full table, latency and limitations](docs/BENCHMARK.md)
before budgeting for a deployment. The conversation, the probes, the harness and the method
are in [`benchmark/`](benchmark/README.md), so the measurement can be read and repeated.

## What to expect from this alpha

Kinmem keeps profiles in your database through a small storage protocol, beside a
host-managed queue. It fits apps that
already own chat history and want control over memory updates and provider choice.
Profiles contain personal data in plain text. The package supplies no authentication,
encryption, retention schedule or deletion workflow. Its API and storage format may
change before a stable release.

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [License](LICENSE)
