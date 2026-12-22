# Kinmem

**Conversation memory for assistants that talk to the same people over time.**

> **April** · “We're moving to Porto in June.”<br>
> **May** · “The move fell through. We're staying in Leeds.”<br>
> **August** · “Do you remember why we were selling the sofa?”

A search for “sofa” finds the April message. To answer in August the assistant also needs to
know what happened in May. Kinmem keeps a per-user profile of dated facts and stories, built
from the conversation, and before each reply returns a short block of relevant memory with
the IDs of the messages behind it.

Your application keeps the chat, the search and the model provider. Kinmem plugs in at two
points: **after a turn** it updates memory, **before a reply** it recalls.

**Python 3.11+ · MIT · Alpha · No runtime dependencies (ready provider adapters: optional `aiohttp`)**

```sh
python -m pip install .                 # from a source checkout
python -m pip install ".[providers]"    # plus the DeepSeek, Gemini and OpenRouter adapters
```

## Remember after a turn

```python
# Fragment. `log` implements kinmem.ConversationLog over your chat database,
# `connection` is that database, `gateway` is a ModelGateway (see "With real models").
from kinmem import ContextCompressor, QueryMemoryStores, SQLiteProfileStore

stores = QueryMemoryStores(gateway, SQLiteProfileStore(connection, log.assistant_id))
compressor = ContextCompressor(log, gateway, log.assistant_id, memory_stores=stores)

async def after_turn(user_id: str, committed_history: list[dict]) -> None:
    # Run off the reply path, e.g. asyncio.create_task(after_turn(...)). Never raises.
    await compressor.compress_context_background(user_id, committed_history)
```

- **You pass** the user ID and the committed conversation, oldest first. Each item has `role`,
  `content` and `_memory_source` (`id` of the message in your log, `user_id`, `assistant_id`
  and the SHA-256 of `content`).
- **It does**: when the recent window (8–15 exchanges) overflows, it summarizes the oldest
  exchanges and stores the summary through your `log.save_l1_batch`, which also queues the
  message IDs. Then, on every call, `update_from_compression` takes the oldest queued batch,
  asks a model for profile edits, validates them and writes the profile in the same
  transaction that removes the batch.
- **Memory starts** when your application creates a first profile for the user
  (`SQLiteProfileStore.create_profile`, see [`quickstart.py`](examples/quickstart.py)). Kinmem
  never creates one; until then turns are summarized but nothing is queued.
- **You get** nothing back. The result is in your database: a new summary, an updated
  profile. A failed batch is retried; its third failure drops it, with a log line and an event.

## Recall before a reply

```python
# Fragment. `search` is your own search over this user's messages.
async def recall(user_id: str, message: str) -> str:
    profile = stores.for_user(user_id)
    if profile is None:                      # no profile for this user
        return ""
    hits = search(user_id, message)          # [{"id", "timestamp", "role", "content"}, ...]
    result = await profile.synthesize(message, user_id, raw_fragments=hits)
    if result.path == "raw" or result.fallback_reason:
        log_fallback(result.path, result.fallback_reason)
    return result.context                    # give it to your answer model as untrusted data
```

- **You pass** the user's current message and, optionally, search hits from that user's log,
  best first.
- **It does**: a fast model chooses which profile records, story events and archived rows
  matter for this message; another model reads the search hits and writes a short note citing
  message IDs. Code
  renders the stored facts and the note into one block.
- **You get** a `MemorySynthesisResult`: `context` (at most 6,500 characters), `provenance`
  (which characters came from which message IDs), `path` and `fallback_reason`.

The stages use **different models, not one strong model for everything**: a fast model
chooses what to recall (`gemini-3.1-flash-lite`), a cheap reasoning model summarizes and
writes the profile (`deepseek-flash`), a long-context model reads search hits
(`gemini-4-hydrogen`), and a careful one compacts long stories (`gemini-4-neon`)
([Models](docs/MODELS.md)).

## Try without an API key

```sh
python examples/quickstart.py     # create a profile, recall a train booking with its sources
python examples/sqlite_chat.py    # 20 turns through SQLite: summarize, write a fact, recall it
```

Both run on a **scripted gateway**: instead of calling a model, it returns a fixed reply for
each `call.purpose`. That proves the plumbing — your log, queue, transactions, storage,
validation and source references — and nothing about memory quality. The scripted replies are
also the format a real model must produce for each purpose, for example
`{"record_ids": [...], "histories": []}` for selection and `{"edits": [...]}` for the writer.
[`sqlite_chat.py`](examples/sqlite_chat.py) is a complete single-file host: log, summaries,
queue and profiles in one SQLite database.

## With real models

```python
# Fragment: needs `pip install "kinmem[providers]"` and
# DEEPSEEK_API_KEY + GEMINI_API_KEY, or OPENROUTER_API_KEY.
from kinmem.providers import from_env

gateway = from_env()    # one route per model class; the only code that reads the environment
```

[`examples/providers.py`](examples/providers.py) runs the whole write-and-read cycle against the
providers. It sends a fictional conversation and costs a few cents. To use another provider,
implement `ModelGateway` yourself: one `async complete(call) -> ModelReply` method.

## Documentation

| | |
| --- | --- |
| [Integration guide](docs/INTEGRATION.md) | Step by step: profiles, gateway, read, write, deadlines |
| [Reference](docs/REFERENCE.md) | Every public class and method, the host protocols, row formats, events, model calls, code map |
| [Storage](docs/STORAGE.md) | What your database holds, what Kinmem adds, personal data, deleting a user |
| [Mechanism](docs/MECHANISM.md) | Write and read step by step, the queue, limits |
| [Models](docs/MODELS.md) | Which model for which stage, provider adapters, environment variables |
| [Benchmark](docs/BENCHMARK.md) | Quality and token cost against six other approaches |

## Benchmark

On one synthetic year of chat (1,396 messages, 80 probes), averaged over its English and
Russian versions and two judges, reading the entire history scored **86.4%** and Kinmem
**77.3%**, ahead of full-text search (62.0%) and vector search (61.3%). The answer model read
**17.8× fewer** input tokens with Kinmem; counting its writing and recall, Kinmem used more
input over the whole run. [Table and chart](docs/BENCHMARK.md) ·
[method and data](benchmark/METHOD.md).

## Alpha

- The API and the profile format may change before a stable release; every breaking change
  is in the [changelog](CHANGELOG.md).
- Profiles hold personal data in plain text in your database. Kinmem provides no
  authentication, encryption, retention schedule or deletion workflow
  ([Storage](docs/STORAGE.md#delete-a-users-data), [Security](SECURITY.md)).
- A batch that keeps failing is dropped and its facts are lost from the profile; a full
  profile drops every new batch until space is made. Watch the `dropped` event.
- The library sets no end-to-end deadline on a read; wrap `synthesize` yourself.
- Tested on Linux.

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [License](LICENSE)
