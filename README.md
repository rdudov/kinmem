# Kinmem

**Conversation memory for assistants that talk to the same people over time.**

> **April** · “We're moving to Porto in June.”<br>
> **May** · “The move fell through. We're staying in Leeds.”<br>
> **August** · “Do you remember why we were selling the sofa?”

A search for “sofa” finds the April message. To answer in August the assistant also needs to
know what happened in May. Kinmem keeps a per-user profile of dated facts and stories, built
from the conversation, and before each reply returns a short block of relevant memory with
the IDs of the messages behind it.

Your application keeps the chat and the model provider. Kinmem plugs in at two points:
**after a turn** it updates memory, **before a reply** it builds the reply model's context:
recent turns, summaries of older ones, a search of the user's own conversation and the
memory block. Kinmem keeps no copy of the conversation: the messages stay in your database,
and what Kinmem derives from them (summaries, a queue, profiles) goes into tables beside them
([Storage](https://github.com/rdudov/kinmem/blob/main/docs/STORAGE.md)).

**Python 3.11+ · MIT · Alpha · No runtime dependencies (ready provider adapters: optional `aiohttp`)**

```sh
python -m pip install .                 # from a source checkout
python -m pip install ".[providers]"    # plus the DeepSeek, Gemini and OpenRouter adapters
```

## Remember after a turn

```python
# Fragment. `log` implements kinmem.SearchableLog over your chat database, or is
# kinmem.SQLiteConversationLog(connection, "my-bot") if you have none; `connection` is
# that database, `gateway` is a ModelGateway (see "With real models").
import asyncio

from kinmem import ContextCompressor, QueryMemoryStores, SQLiteProfileStore

stores = QueryMemoryStores(gateway, SQLiteProfileStore(connection, log.assistant_id))
compressor = ContextCompressor(log, gateway, log.assistant_id, memory_stores=stores)

def after_turn(user_id: str, turn: list[dict]) -> None:
    # The turn is already in your log. Checks it here, then runs off the reply path.
    asyncio.create_task(compressor.compress_context_background(user_id, turn))
```

- **You pass** the user ID and this turn only: the user's message and the reply, as the
  assistant saw them. **Store both in your log first**: each item then has `role`, `content` and
  `_memory_source` (`id` of the message in your log, `user_id`, `assistant_id` and the SHA-256
  of `content`). A message without it, with an id your log does not hold, or with another text
  than its row raises `kinmem.TurnNotLogged` at the call, and nothing is done. Kinmem reads the
  older unsummarized turns from your log.
- **It does**, on **most calls, nothing**: Kinmem keeps the recent window verbatim: 8–15
  exchanges, cut at 20,000 characters, but never below 8 exchanges, however long. Only when
  it overflows are the oldest exchanges summarized and stored through your
  `log.save_l1_batch`, which also queues their message IDs; the profile writer then turns
  that batch into profile edits. With chat-length messages that is
  the first time after 10–15 exchanges, then on one call in three, about three exchanges at a
  time; only messages of thousands of characters overflow it on nearly every turn. The other
  calls read the unsummarized rows from your log and, unless a queued batch is due for a
  retry, call no model.
- **Memory starts** when the user has a first profile. For a user with a history in your
  log, `await ProfileBootstrap(compressor, profile_store).run(user_id)` builds it from the
  whole history (its `plan` counts the model calls first; a long history takes minutes to
  hours, see [Integration](https://github.com/rdudov/kinmem/blob/main/docs/INTEGRATION.md#3-create-profiles)). For a new user, store one
  yourself (`SQLiteProfileStore.create_profile`, see [`quickstart.py`](https://github.com/rdudov/kinmem/blob/main/examples/quickstart.py)).
  Until then turns are summarized but nothing is queued.
- **You get** nothing back. The result is in your database: a new summary, an updated
  profile ([Mechanism](https://github.com/rdudov/kinmem/blob/main/docs/MECHANISM.md#write-after-a-turn) has the steps and what happens
  when a model call fails).

## Build the reply context

```python
# Fragment. Same `compressor` as above.
from kinmem import ContextAssembler

assembler = ContextAssembler(compressor)

async def reply_context(user_id: str, message: dict):
    # `message` is the user's new message, already in your log (with `_memory_source`).
    context = await assembler.assemble(user_id, message)
    return context.text, context.recent    # system-prompt block, turns to show before the message
```

- **You pass** only the user's new message, stored in your log first. The conversation before
  it is read from your log.
- **It does** what the benchmarked `ours` did: keeps the recent turns not covered by a
  summary, adds the five newest summaries, asks a fast model for search phrases and searches
  this user's log itself (your `search_messages`), lets a model choose profile records, story
  events and archived rows and read the search hits, and renders it all with message IDs.
  The message's search phrases are stored as its keyword index for later searches
  (`ContextSettings(index_keywords=False)` turns that off).
- **You get** a `ReplyContext`: `text` (memory block, then summaries), `recent` (the turns to
  show whole), the `memory` result with `provenance`, the search `hits` and `source_ids`.

**Advanced**: an application that must build its own context can call the parts,
`compressor.prepare_context(...)` and `stores.for_user(user_id).synthesize(message, user_id)`
([Integration, step 7](https://github.com/rdudov/kinmem/blob/main/docs/INTEGRATION.md#7-build-the-reply-context)). It then has to do
the search and the layout the benchmark measured itself.

The stages use **different models, not one strong model for everything**: a fast model
chooses what to recall (`gemini-3.1-flash-lite`), a cheap reasoning model summarizes and
writes the profile (`deepseek-flash`), a long-context model reads search hits
(`gemini-4-hydrogen`), and a careful one compacts long stories (`gemini-4-neon`)
([Models](https://github.com/rdudov/kinmem/blob/main/docs/MODELS.md)).

## Try without an API key

```sh
python examples/quickstart.py     # create a profile, recall a train booking with its sources
python examples/sqlite_chat.py    # 20 turns through SQLite: summarize, write a fact, build a reply context
```

Both run on a **scripted gateway**: instead of calling a model, it returns a fixed reply for
each `call.purpose`. That proves the plumbing — your log, queue, transactions, storage,
validation and source references — and nothing about memory quality. The scripted replies are
also the format a real model must produce for each purpose, for example
`{"record_ids": [...], "histories": []}` for selection and `{"edits": [...]}` for the writer.
[`sqlite_chat.py`](https://github.com/rdudov/kinmem/blob/main/examples/sqlite_chat.py) is a complete single-file host on Kinmem's
reference SQLite log: messages, summaries, queue and profiles in one database, and the reply
context with the built-in search.

## With real models

```python
# Fragment: needs `pip install "kinmem[providers]"` and
# DEEPSEEK_API_KEY + GEMINI_API_KEY, or OPENROUTER_API_KEY.
from kinmem.providers import from_env

gateway = from_env()    # one route per model class; the only code that reads the environment
```

[`examples/providers.py`](https://github.com/rdudov/kinmem/blob/main/examples/providers.py) runs the whole write-and-read cycle against the
providers. It sends a fictional conversation and costs a few cents. To use another provider,
implement `ModelGateway` yourself: one `async complete(call) -> ModelReply` method.

## Documentation

| | |
| --- | --- |
| [Integration guide](https://github.com/rdudov/kinmem/blob/main/docs/INTEGRATION.md) | Step by step: profiles, gateway, read, write, deadlines |
| [Reference](https://github.com/rdudov/kinmem/blob/main/docs/REFERENCE.md) | Every public class and method, the host protocols, row formats, events, model calls, code map |
| [Storage](https://github.com/rdudov/kinmem/blob/main/docs/STORAGE.md) | What your database holds, what Kinmem adds, personal data, deleting a user |
| [Mechanism](https://github.com/rdudov/kinmem/blob/main/docs/MECHANISM.md) | Write and read step by step, the queue, limits |
| [Models](https://github.com/rdudov/kinmem/blob/main/docs/MODELS.md) | Which model for which stage, provider adapters, environment variables |
| [Benchmark](https://github.com/rdudov/kinmem/blob/main/docs/BENCHMARK.md) | Quality and token cost against six other approaches |

## Benchmark

![Answer quality and answer-model input per probe of seven memory approaches](https://raw.githubusercontent.com/rdudov/kinmem/main/docs/benchmark.svg)

On one synthetic year of chat (1,396 messages, 80 probes), averaged over its English and
Russian versions and two judges, reading the entire history scored **86.4%** and Kinmem
**77.3%**, ahead of full-text search (62.0%) and vector search (61.3%). The answer model read
**17.8× fewer** input tokens with Kinmem; counting its writing and recall, Kinmem used more
input over the whole run. [What was measured](https://github.com/rdudov/kinmem/blob/main/docs/BENCHMARK.md) ·
[method and data](https://github.com/rdudov/kinmem/blob/main/benchmark/METHOD.md) · the dataset is also
[on Hugging Face](https://huggingface.co/datasets/rdudov/kinmem-benchmark).

## Alpha

- The API and the profile format may change before a stable release; every breaking change
  is in the [changelog](https://github.com/rdudov/kinmem/blob/main/CHANGELOG.md).
- Profiles hold personal data in plain text in your database. Kinmem provides no
  authentication, encryption, retention schedule or deletion workflow
  ([Storage](https://github.com/rdudov/kinmem/blob/main/docs/STORAGE.md#delete-a-users-data), [Security](https://github.com/rdudov/kinmem/blob/main/SECURITY.md)).
- A profile batch that keeps failing is dropped and its facts are lost from the profile; a
  full profile drops every new batch until space is made. Watch the `dropped` event.
- The library sets no end-to-end deadline on a read; wrap `synthesize` yourself.
- Tested on Linux.

[Contributing](https://github.com/rdudov/kinmem/blob/main/CONTRIBUTING.md) · [Security](https://github.com/rdudov/kinmem/blob/main/SECURITY.md) · [License](https://github.com/rdudov/kinmem/blob/main/LICENSE)
