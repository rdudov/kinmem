# Kinmem

**Conversation memory for assistants that talk to the same people over time.**

> **April** · “We're moving to Porto in June, so we're selling the sofa.”<br>
> **May** · “The move fell through. We're staying in Leeds.”<br>
> **August** · “Do you remember why we were selling the sofa?”

A search for “sofa” finds the April message. To answer in August, the assistant also needs to
know what happened in May. Kinmem keeps a profile of dated facts and stories for each user,
built from the conversation. Before each reply it gives your model the memory that matters for
the new message, with the IDs of the messages behind it.

[How Kinmem works](https://github.com/rdudov/kinmem/blob/main/docs/MECHANISM.md)

## Benchmark

![Answer quality and answer-model input per probe of six memory approaches](https://raw.githubusercontent.com/rdudov/kinmem/main/docs/benchmark.svg)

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

The offline demo uses scripted model replies. It saves 20 turns in SQLite, then asks “When is
opening night?” Look for this line in the context Kinmem builds for the reply:

```text
Mel's play opens on June 2 (db:3).
```

Here, `db:3` points to the message where Mel gave the date.

## Connect your models

```python
# Needs `python -m pip install ".[providers]"` and DEEPSEEK_API_KEY + GEMINI_API_KEY,
# or OPENROUTER_API_KEY.
from kinmem.providers import from_env

gateway = from_env()    # the only code that reads the environment
```

The gateway serves Kinmem's memory work
([Models](https://github.com/rdudov/kinmem/blob/main/docs/MODELS.md)). Your application's model
writes the reply to the user. For another provider, implement `ModelGateway`: one
`async complete(call) -> ModelReply` method.

## Set up

Keep your existing chat database and model provider. Kinmem reads messages directly from your
chat log without making a second copy. It stores summaries and user profiles in the same
database ([Storage](https://github.com/rdudov/kinmem/blob/main/docs/STORAGE.md)).

```python
import sqlite3

from kinmem import (ContextAssembler, ContextCompressor, QueryMemoryStores,
                    SQLiteConversationLog, SQLiteProfileStore)

connection = sqlite3.connect(database="chat.sqlite3")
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

Call `answer` from your async code. Replace `your_model` and `YOUR_INSTRUCTIONS` with your own
model call and system prompt.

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
    asyncio.create_task(coro=compressor.compress_context_background(
        user_id=user_id, turn=[message, reply]))
    return reply_text
```

Back to the sofa. By August, Kinmem has saved two events from Sam's earlier messages. In April,
Sam planned to move to Porto. In May, the move fell through.

```python
# User: "Do you remember why we were selling the sofa?"
message = log.append(user_id=user_id, role="user",
                     content="Do you remember why we were selling the sofa?")
reply_text = await answer(user_id=user_id, message=message)
print(reply_text)
# Assistant: "You were selling it because you were moving to Porto in June.
#             In May the move fell through, and you decided to stay in Leeds."
```

Here, `context.text` brings back the April plan and the May cancellation. Both are too old to
appear in `context.recent`, which contains the latest turns.

- Pass what `log.append` returned. A message that is not stored in the log raises
  `kinmem.TurnNotLogged`, and nothing is done.
- The new message goes to your model once, at the end: `context.recent` does not include it.
- When enough turns have accumulated, Kinmem summarizes the oldest of them and creates or
  updates the user's records and stories, off the reply path
  ([How Kinmem updates memory](https://github.com/rdudov/kinmem/blob/main/docs/MECHANISM.md#when-write-does-something)).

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

Run [`recover_memory.py`](examples/recover_memory.py) offline to archive and recall a card,
compact a long history while preserving its sources, and resume a capacity-blocked write
on a host-scheduled wake.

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
  `async with asyncio.timeout(delay=10): context = await assembler.assemble(...)`, and answer
  without memory on `TimeoutError`.
- Tested on Linux.

[Contributing](https://github.com/rdudov/kinmem/blob/main/CONTRIBUTING.md) · [Security](https://github.com/rdudov/kinmem/blob/main/SECURITY.md) · [License](https://github.com/rdudov/kinmem/blob/main/LICENSE)
