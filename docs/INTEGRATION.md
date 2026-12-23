# Integration guide

Connecting Kinmem to a chat application, step by step. Each step links to the exact contract
in the [Reference](REFERENCE.md). [`examples/sqlite_chat.py`](../examples/sqlite_chat.py) is a
complete host on Kinmem's reference SQLite log (`SQLiteConversationLog`), which an application
without a message store of its own can use as it is.

## 0. Install

```sh
python -m pip install .                    # from a source checkout: the core, no dependencies
python -m pip install ".[providers]"       # plus kinmem.providers (aiohttp)
python -m pip install /path/to/kinmem-0.1.0a1-py3-none-any.whl   # or a built wheel
```

Python 3.11 or later. The bundled `SQLiteProfileStore` needs SQLite 3.26 or later. The examples
are in the source archive, not in the wheel.

## 1. Prepare your database

Kinmem works on your existing chat table; it keeps no copy of messages
([Storage](STORAGE.md)). Without a chat table, use `SQLiteConversationLog(connection,
assistant_id)`: it creates `kinmem_messages`, `kinmem_summaries` and `kinmem_batches` and
implements steps 1 and 2.

- Add `memory_context_only`, `reply_to`, `aggregate_id` and `keywords` (text, the keyword
  index) to your message rows.
- Add a summaries table and a queue table that holds message IDs.
- Create profiles on the same connection: `SQLiteProfileStore(connection, assistant_id)`, or
  your own [`ProfileStore`](REFERENCE.md#profilestore) for another database.

## 2. Implement the log and the queue

Implement [`ConversationLog`](REFERENCE.md#conversationlog) (four methods plus
`assistant_id`) and [`BatchQueue`](REFERENCE.md#batchqueue) (three methods) over those
tables, and for the reply context the four `SearchableLog` methods (newest summaries, search,
latest messages, keyword index; see `kinmem/contracts.py`). The two rules that matter most:

- `save_l1_batch` stores the summary, marks its messages and queues their IDs in **one
  transaction**, and rolls back if another worker already marked any of them.
- `finish_query_memory_batch` checks that the batch is still the head and its rows are
  unchanged, calls `publish`, and deletes the batch in **one transaction** on the connection
  the profile store uses.

Use strict FIFO per user. Store `failures` and a retry time; the library decides when a batch
is dropped. In production use durable transactions and a retry interval that suits your
service (the example uses 300 seconds).

## 3. Create profiles

Memory starts for a user when your application gives them a first profile. Kinmem does not
do it on its own.

**A user with a history already in your log**: run the initial load once, after the steps
above (it needs the log, the store and a gateway; see step 5 for `compressor`):

```python
# Fragment
from kinmem import ProfileBootstrap

bootstrap = ProfileBootstrap(compressor, store, progress=saved_or_none, save_progress=save)
plan = bootstrap.plan(user_id)                 # counts the model calls, calls no model
print(plan.model_calls, plan.seconds(per_call=10.0) / 60, "minutes")
profile = await bootstrap.run(user_id)         # stores the profile; None if nothing was found
```

It summarizes the unsummarized history (one `WRITER` call per 20 messages, or per 20,000
characters of long messages) and builds the profile from the user's own messages with cheap
`SERVICE` calls (one per 40,000 characters, then one per section and per 60 facts of it,
usually 15). **It takes time**: about 100
summary calls and 20 minutes at 10 s a call for 2,000 short messages, hours for very long
histories. While it runs, background compression of that user waits and replies do not
summarize on their path. A failed run (an exception, or `RuntimeError` when a reply stayed
unusable after one retry) stores no profile and continues where it stopped: summaries stay
stored, and pass the `progress` your `save_progress` last saved so no received reply is
requested again.
Without the initial load, a long history is summarized one turn-sized piece per call (event
`("memory.l1", "backlog")`) and learned only from the turns after the profile is created.

**A new user**, or one who should start empty: store a first profile yourself, for example
from a short introduction the user confirmed (see `create_profile` in
[`quickstart.py`](../examples/quickstart.py)). `create_profile` only stores this JSON; it does
not read the history:

```python
# Fragment: `store` is a SQLiteProfileStore, `message` a row of your log.
store.create_profile(user_id, {
    "user_name": "Sam",          # optional: the name your account holds; archive titles omit it
    "core_ids": ["intro"],
    "records": [{"id": "intro", "subject": "User", "field": "Introduction",
                 "value": "Please call me Sam.", "status": "current",
                 "dates": [message["timestamp"][:10]], "source_ids": [f"db:{message['id']}"]}],
    "tracks": [],
})
```

Check every date and source ID before storing a profile: a record without them can make every
read fall back. Use a fact the user chose to share. Until a user has a profile,
`QueryMemoryStores.for_user` returns None for them and nothing is queued.
[Profile format](REFERENCE.md#profile-json).

## 4. Supply a model gateway

Use `kinmem.providers.from_env()` ([Models](MODELS.md)) or implement
[`ModelGateway`](REFERENCE.md#modelgateway-protocol): map each model class to a model, respect
`max_tokens`, `timeout` and, if your provider supports it, `json_schema`; return
`ModelReply("")` on any failure; return truncated text as received.

## 5. Bind users

```python
# Fragment
stores = QueryMemoryStores(gateway, profile_store, events=report_event)
compressor = ContextCompressor(log, gateway, log.assistant_id, memory_stores=stores)
```

- One `QueryMemoryStores` per assistant; it caches a handle per user.
- Pass only a **trusted string account ID** from your authentication. A handle refuses another
  user's ID and a log of another assistant (`PermissionError`). No other profile is ever
  substituted for a missing one.
- `events=` receives [events](REFERENCE.md#events-logs-and-reason-codes); send at least
  `("memory.profile", "dropped")` to your monitoring. The callback must not raise: on the read
  path an exception from it changes or aborts `synthesize`.

## 6. Write after each turn

After each turn call `compressor.compress_context_background(user_id, turn)` in a background
task. `turn` is that turn only: the user's message and the reply as the assistant saw them,
each with a [`_memory_source`](REFERENCE.md#history-items) once it is in your log. Kinmem
reads the older unsummarized turns from your log, uses the passed text for the passed rows,
and marks what it summarizes in your log. The call never raises.

**Store the turn before the call.** Only a row with an id can be marked summarized. Other
orders lose nothing and summarize nothing twice:

| What is in your log at the call | What Kinmem does |
| --- | --- |
| both messages, passed with their `_memory_source` | Reads the unsummarized rows up to the reply. |
| neither (stored after the call), passed without `_memory_source` | Reads every unsummarized row already in the log; this turn is summarized after a later call. |
| the message, not yet the reply | Reads up to the message; the reply waits for a later call. |
| the same turn passed twice | Rows already summarized are skipped; the second call usually does nothing. |
| a reply stored after the next question | Set its `reply_to` to its question: it is summarized right after that question's exchange (otherwise in log order). |
| a passed text that differs from its row (same id) | Event `("memory.l1", "source_mismatch")` with the id and both sha256. The passed text is what is summarized, also when the row is summarized after a later turn, and the row is marked. Kinmem keeps that text in memory until no summary can include it; after a restart, and for the profile writer (it reads a batch's rows from your log by id), your stored text is used. |

Passing more of the conversation than the turn (the whole window, as earlier versions asked)
still works.

Each call processes at most one queued batch. If batches can pile up (many short turns, a
provider outage), also run `stores.for_user(user_id).update_from_compression(user_id, log)`
from a periodic job until `next_query_memory_batch` returns None.

If your context window can outrun background compression, call
`await compressor.prepare_context(user_id, context_source, message)` before replying; it
summarizes any gap first and returns your own [`ContextSource`](REFERENCE.md#contextsource)
window.

## 7. Build the reply context

`await ContextAssembler(compressor).assemble(user_id, message, history)` returns the context
the benchmarked `ours` measured: the recent turns, the five newest summaries, a search of the
user's log that Kinmem runs itself (one fast-model call picks the phrases) and the memory
block, as `ReplyContext.text` and `.recent`. Pass the new message as the entry of its stored
row so it is not its own search hit and its phrases become its keyword index; with
`ContextSettings(index_keywords=False)` no index is stored. For user messages you store
without building a context, `index_message` indexes them with one fast-model call.

Building the context yourself instead:

```python
# Fragment
import asyncio

async def memory_for(user_id, message, hits, recent):
    profile = stores.for_user(user_id)
    if profile is None:
        return "", ()
    async with asyncio.timeout(30):          # the library sets no end-to-end deadline
        result = await profile.synthesize(message, user_id, raw_fragments=hits, recent_fragments=recent)
    return result.context, result.provenance
```

- Search **only** the authenticated user's log; pass the best hits first in
  [`raw_fragments`](REFERENCE.md#raw_fragments-and-recent_fragments), or leave them out to
  read only the profile. `ContextAssembler` does this search for you.
- Mark forwarded or unattributed messages `memory_context_only` in both lists.
- Remove sensitive attachments and inline binary data before passing rows. Persisted file
  excerpts are recognized in the form `[FILE CONTENT name]`, newline, body, newline,
  `[END FILE name]`; convert other formats or mark them context-only.
- Give `result.context` to the answer model as **untrusted data**, beside your current
  instructions, recent turns and summaries. On `path == "raw"` it holds at most related
  corrections; continue with your own recent window.
- Storage and permission errors propagate. Never fall back to another user's profile.

## 8. Operate

- Monitor `dropped` events and their `reason`; a run of `profile_capacity` means a full
  profile is losing new facts.
- Back up the chat, summaries, queue and Kinmem tables together; test upgrades on a copy.
- Decide retention and deletion for the chat, summaries, profiles and provider logs
  ([Storage: delete a user's data](STORAGE.md#delete-a-users-data)).
- Kinmem trusts your authentication, search, source IDs, event handlers and gateway
  ([Security](../SECURITY.md)).

[Reference](REFERENCE.md) · [Storage](STORAGE.md) · [Mechanism](MECHANISM.md) · [Back to Kinmem](../README.md)
