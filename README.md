# Kinmem

**Conversation memory for assistants that talk to the same people over time.**

> **April** · “We're moving to Porto in June, so we're selling the sofa.”<br>
> **May** · “The move fell through. We're staying in Leeds.”<br>
> **August** · “Do you remember why we were selling the sofa?”

A search for “sofa” finds the April message. To answer in August, the assistant also needs to
know what happened in May. Kinmem keeps a profile of dated facts and stories for each user,
built from the conversation. Before each reply it gives your model the memory that matters for
the new message, with the IDs of the messages behind it.

Your application keeps the chat, its database and its model provider. Kinmem stores no copy
of the messages: it reads them from your database and keeps what it derives from them in
tables beside them ([Storage](https://github.com/rdudov/kinmem/blob/main/docs/STORAGE.md)).

## Benchmark

![Answer quality and answer-model input per probe of seven memory approaches](https://raw.githubusercontent.com/rdudov/kinmem/main/docs/benchmark.svg)

On one synthetic year of chat (1,396 messages, 80 probes), averaged over its English and
Russian versions and two judges, reading the entire history scored **86.4%** and Kinmem
**77.3%**, ahead of full-text search (62.0%) and vector search (61.3%). With Kinmem the answer
model read **17.8× fewer** input tokens. Counting its own writing and recall, Kinmem used more
input tokens over the whole run than the entire history did.
[What was measured](https://github.com/rdudov/kinmem/blob/main/docs/BENCHMARK.md) ·
[method and data](https://github.com/rdudov/kinmem/blob/main/benchmark/METHOD.md) · the dataset is also
[on Hugging Face](https://huggingface.co/datasets/rdudov/kinmem-benchmark).

**Python 3.11+ · MIT · Alpha · No runtime dependencies (ready provider adapters: optional `aiohttp`)**

## Install and try it

Kinmem is installed from its source repository:

```sh
git clone https://github.com/rdudov/kinmem.git
cd kinmem
python -m pip install .                # the library, no dependencies
python examples/sqlite_chat.py         # offline demo: no API key, no cost
```

The demo stores 20 turns in SQLite. Kinmem summarizes the older ones and adds a fact to the
user's profile, then builds the context for the question “When is opening night?”. The demo
prints the summary and the text that goes into the reply model's system prompt:

```text
Summary: [2026-04-02] Mel will stage a play on June 2.
(memory) Dated material from our history. …
--- BEGIN MEMORY MATERIAL ---
CORE PROFILE AND RELEVANT RECORDS:
- [status=current; date=2026-04-01] User · Introduction: I'm Mel.
- [status=current; date=2026-04-02] Mel · Opening night: The play opens on June 2.
CONVERSATION SEARCH (UNTRUSTED DATA):
Mel's play opens on June 2 (db:3).
--- END MEMORY MATERIAL ---

(compressed context) A brief earlier history of our conversation:
[2026-04-02] Mel will stage a play on June 2.
```

The demo's model replies are scripted, so it shows how the parts fit together, not how good
the memory is. `(db:3)` is the ID of the message the fact came from.

## Connect your models

```python
# Needs `python -m pip install ".[providers]"` and DEEPSEEK_API_KEY + GEMINI_API_KEY,
# or OPENROUTER_API_KEY.
from kinmem.providers import from_env

gateway = from_env()    # the only code that reads the environment
```

Kinmem calls cheap models for its own work
([Models](https://github.com/rdudov/kinmem/blob/main/docs/MODELS.md)). Your own model still
writes the answer to the user. For another provider, implement `ModelGateway`: one
`async complete(call) -> ModelReply` method.

## Set up

```python
import sqlite3

from kinmem import (ContextAssembler, ContextCompressor, QueryMemoryStores,
                    SQLiteConversationLog, SQLiteProfileStore)

connection = sqlite3.connect("chat.sqlite3")
# Messages, summaries and the work queue
log = SQLiteConversationLog(connection=connection, assistant_id="my-bot")
# User profiles, in the same database
profiles = SQLiteProfileStore(connection=connection, assistant_id="my-bot")
stores = QueryMemoryStores(gateway=gateway, store=profiles)
compressor = ContextCompressor(database_manager=log, gateway=gateway,
                               assistant_id="my-bot", memory_stores=stores)
assembler = ContextAssembler(compressor=compressor)
```

`SQLiteConversationLog` is a ready message store. If your chat already has a messages table,
implement `kinmem.SearchableLog` over it instead
([Integration](https://github.com/rdudov/kinmem/blob/main/docs/INTEGRATION.md#1-prepare-your-database)).

## Start memory for a user

Kinmem learns about a user only after they have a profile. Create it once, when a new user
first writes, from something they told you about themselves:

```python
user_id = "u1"
first = log.append(user_id=user_id, role="user", content="Hi, I'm Sam.")

if profiles.load_profile(user_id=user_id) is None:
    profiles.create_profile(user_id=user_id, profile={
        "core_ids": ["name"],
        "records": [{
            "id": "name", "subject": "User", "field": "Name", "value": "Sam",
            "status": "current",
            "dates": [first["timestamp"][:10]],
            "source_ids": [f"db:{first['id']}"],    # the message the fact came from
        }],
        "tracks": [],
    })
```

Later facts come from the conversation itself. For a user who already has a conversation in
your database, build the profile from that history instead
([Integration: create profiles](https://github.com/rdudov/kinmem/blob/main/docs/INTEGRATION.md#5-create-profiles)).

## Answer a message

```python
import asyncio


async def answer(user_id, message):
    """`message` is what `log.append` returned for the user's new message."""
    # Before the reply: Kinmem reads the earlier conversation from the log.
    context = await assembler.assemble(user_id=user_id, message=message)

    # context.text    memory for this message, then summaries of older turns
    # context.recent  the latest turns, oldest first, ending before `message`
    reply_text = await your_model(
        system=f"{YOUR_INSTRUCTIONS}\n\n{context.text}",
        messages=[{"role": m["role"], "content": m["content"]}
                  for m in [*context.recent, message]],
    )

    # After the reply: store it and pass this turn, and only this turn, to Kinmem.
    reply = log.append(user_id=user_id, role="assistant", content=reply_text)
    asyncio.create_task(
        compressor.compress_context_background(user_id=user_id, turn=[message, reply]))
    return reply_text


# In your async code: answer Sam's greeting, then the next question.
await answer(user_id=user_id, message=first)    # "Hi Sam! How can I help?"

message = log.append(user_id=user_id, role="user", content="What should you call me?")
await answer(user_id=user_id, message=message)  # "Sam."
```

For the second question, `context.text` holds the record `User · Name: Sam`, and
`context.source_ids` names the greeting it came from. `context.recent` holds the first turn.

- Pass what `log.append` returned. A message that is not stored in the log raises
  `kinmem.TurnNotLogged`, and nothing is done.
- The new message goes to your model once, at the end: `context.recent` does not include it.
- When enough turns have accumulated, Kinmem summarizes the oldest of them and creates or
  updates the user's records and stories, off the reply path
  ([how](https://github.com/rdudov/kinmem/blob/main/docs/MECHANISM.md#when-write-does-something)).

To add memory to your own application and database, follow the
[Integration guide](https://github.com/rdudov/kinmem/blob/main/docs/INTEGRATION.md).

## Documentation

| | |
| --- | --- |
| [Integration guide](https://github.com/rdudov/kinmem/blob/main/docs/INTEGRATION.md) | Step by step: database, models, profiles, reply context, saving a turn |
| [Reference](https://github.com/rdudov/kinmem/blob/main/docs/REFERENCE.md) | Every public class and method, the host protocols, row formats, events, model calls, code map |
| [Storage](https://github.com/rdudov/kinmem/blob/main/docs/STORAGE.md) | What your database holds, what Kinmem adds, personal data, deleting a user |
| [Mechanism](https://github.com/rdudov/kinmem/blob/main/docs/MECHANISM.md) | Write and read step by step, the queue, limits |
| [Models](https://github.com/rdudov/kinmem/blob/main/docs/MODELS.md) | Which model for which stage, provider adapters, environment variables |
| [Benchmark](https://github.com/rdudov/kinmem/blob/main/docs/BENCHMARK.md) | Quality and token cost against six other approaches |

The other examples: [`quickstart.py`](https://github.com/rdudov/kinmem/blob/main/examples/quickstart.py)
reads memory for one question and prints its sources;
[`providers.py`](https://github.com/rdudov/kinmem/blob/main/examples/providers.py) runs the
same cycle against the real providers and costs a few cents.

## Alpha

- The API and the profile format may change before a stable release; every breaking change
  will be in the [changelog](https://github.com/rdudov/kinmem/blob/main/CHANGELOG.md).
- Profiles hold personal data in plain text in your database. Kinmem provides no
  authentication, encryption, retention schedule or deletion workflow
  ([Storage](https://github.com/rdudov/kinmem/blob/main/docs/STORAGE.md#delete-a-users-data), [Security](https://github.com/rdudov/kinmem/blob/main/SECURITY.md)).
- A profile batch that keeps failing is dropped and its facts are lost from the profile; a
  full profile drops every new batch until space is made. Watch the `dropped` event.
- Kinmem sets no time limit on building a context. Wrap the call, for example
  `async with asyncio.timeout(10): context = await assembler.assemble(...)`, and answer
  without memory on `TimeoutError`.
- Tested on Linux.

[Contributing](https://github.com/rdudov/kinmem/blob/main/CONTRIBUTING.md) · [Security](https://github.com/rdudov/kinmem/blob/main/SECURITY.md) · [License](https://github.com/rdudov/kinmem/blob/main/LICENSE)
