# Integration guide

Connecting Kinmem to a chat application, step by step. Each step links to the exact contract
in the [Reference](REFERENCE.md). [`examples/sqlite_chat.py`](../examples/sqlite_chat.py) is a
complete host on Kinmem's reference SQLite log (`SQLiteConversationLog`), which an application
without a message store of its own can use as it is.

## 0. Install

```sh
git clone https://github.com/rdudov/kinmem.git && cd kinmem
python -m pip install .                    # the core, no dependencies
python -m pip install ".[providers]"       # plus kinmem.providers (aiohttp)
python -m pip install dist/kinmem-0.1.0a1-py3-none-any.whl  # a wheel from `python -m build`
```

Python 3.11 or later. The bundled `SQLiteProfileStore` needs SQLite 3.26 or later. The examples
are in the source archive, not in the wheel.

## 1. Prepare your database

Kinmem works on your existing chat table; it keeps no copy of messages
([Storage](STORAGE.md)). Without a chat table, use `SQLiteConversationLog(connection,
assistant_id)`: it creates the message, summary, queue and recovery tables and implements
steps 1 and 2.

- Add `memory_context_only`, `reply_to`, `aggregate_id` and `keywords` (text, the keyword
  index) to your message rows.
- Add a summaries table and a queue table that holds message IDs.
- Keep profiles, stories and the archive in the same database: `SQLiteProfileStore(connection,
  assistant_id)` creates its `kinmem_*` tables on your SQLite connection; for another database
  create those tables and implement your own [`ProfileStore`](REFERENCE.md#profilestore).

[`docs/schema/postgresql.sql`](schema/postgresql.sql) and
[`docs/schema/sqlite.sql`](schema/sqlite.sql) are migration templates for all of it: rename
`messages` and the key columns to yours and run them once.

## 2. Implement the log and the queue

Implement [`ConversationLog`](REFERENCE.md#conversationlog) (four methods plus
`assistant_id`) and [`BatchQueue`](REFERENCE.md#batchqueue) (three methods) over those
tables, and for the reply context the five `SearchableLog` methods (newest summaries, search,
latest messages, messages before a given one, keyword index; see `kinmem/contracts.py`). The two rules that matter most:

- `save_l1_batch` stores the summary, marks its messages and queues their IDs in **one
  transaction**, and rolls back if another worker already marked any of them.
- `finish_query_memory_batch` checks that the batch is still the head and its rows are
  unchanged, calls `publish`, and deletes the batch in **one transaction** on the connection
  the profile store uses.

Use strict FIFO per user. Store `failures` and a retry time; the library decides when a batch
is dropped. In production use durable transactions and a retry interval that suits your
service (the example uses 300 seconds).

## 3. Supply a model gateway

Use `kinmem.providers.from_env()` ([Models](MODELS.md)) or implement
[`ModelGateway`](REFERENCE.md#modelgateway-protocol): map each model class to a model, respect
`max_tokens`, `timeout` and, if your provider supports it, `json_schema`; return
`ModelReply("", failure=ModelFailure(...))` when the dependency is unavailable. Use
`ModelReply("")` for an ordinary empty answer and `truncated=True` when the provider cut the
reply short. Leave cancellation to the caller.

## 4. Bind users

```python
# Fragment: `connection` is your SQLite database, `log` your log of step 2,
# `gateway` the gateway of step 3, `report_event` your monitoring callback.
from kinmem import ContextCompressor, QueryMemoryStores, SQLiteProfileStore

profiles = SQLiteProfileStore(connection=connection, assistant_id=log.assistant_id)
stores = QueryMemoryStores(gateway=gateway, store=profiles, events=report_event)
compressor = ContextCompressor(database_manager=log, gateway=gateway,
                               assistant_id=log.assistant_id, memory_stores=stores)
```

- On another database, pass your own [`ProfileStore`](REFERENCE.md#profilestore) as `store`.
- One `QueryMemoryStores` per assistant; it caches a handle per user.
- Pass only a **trusted string account ID** from your authentication. A handle refuses another
  user's ID and a log of another assistant (`PermissionError`). No other profile is ever
  substituted for a missing one.
- `events=` receives [events](REFERENCE.md#events-logs-and-reason-codes); send at least
  `("memory.profile", "dropped")` to your monitoring. The callback must not raise: on the read
  path an exception from it changes or aborts `synthesize`.

## 5. Create profiles

Kinmem does not create profiles. Give each user one, once: build it from the conversation
they already have, or start it from a fact a new user told you. Kinmem learns new facts only
from turns summarized after the profile exists. The fragments use the `compressor` and
`profiles` of step 4; `user_id` is the trusted account ID.

**A user with a history already in your log** (you add Kinmem to a running chat, or import a
conversation): run the initial load once per user. Without it, everything said before the
profile is missing from memory, and a long unsummarized history is summarized one small piece
per turn (event
`("memory.l1", "backlog")`).

```python
# Fragment: run as a job, once per user
from kinmem import ProfileBootstrap

# saved_progress: the progress your keep_progress function stored last time, or None
bootstrap = ProfileBootstrap(compressor=compressor, store=profiles,
                             progress=saved_progress, save_progress=keep_progress)

plan = bootstrap.plan(user_id=user_id)          # counts the model calls, calls no model
minutes = round(number=plan.seconds(per_call=10.0) / 60)
print(plan.model_calls, "model calls, about", minutes, "minutes")

profile = await bootstrap.run(user_id=user_id)  # stores the profile; None if none was found
```

It summarizes the unsummarized history (one `WRITER` call per 20 messages, or per 20,000
characters of long messages) and builds the profile from the user's own messages with cheap
`SERVICE` calls (one per 40,000 characters of them, then one per 60 facts of each profile
section that has any, and one for stories). **It takes time**, so run it as a job, not in a
request. `plan` counts the summary and discovery calls exactly for the history as it is now;
the merge calls are an estimate: `plan` assumes one per section (14), while the run makes one
per 60 facts the discovery found in a section and none for an empty one. Retries of unusable
replies are not counted, and a resumed run skips what it already received. So the totals
below are estimates; for 2,000 messages:

| Message lengths (user / reply, characters) | Summary calls | Discovery calls | All calls, about | At 10 s a call, about |
| --- | ---: | ---: | ---: | ---: |
| 100 / 400 | 98 | 3 | 116 | 19 min |
| 300 / 3,000 | 163 | 8 | 186 | 30 min |
| 2,000 / 8,000 | 489 | 50 | 554 | 86 min |

All calls assume 14 merge calls and no retries; 10 s a call is an assumption, not a
measurement: summaries run one after another, discovery four at a time. While it runs,
background compression of that user waits and replies do not summarize on their path. A failed
run (an exception, or `RuntimeError` when a reply stayed unusable after one retry) stores no
profile and continues where it stopped: summaries stay stored, and pass the `progress` your
`save_progress` last saved so no received reply is requested again. The profile is stored only
when every user message of the history, file attachments aside, is covered by a usable reply
of every step; a reply of the wrong shape (a required field of an item missing or null
included) is asked again and never kept.

**A new user**: when they first write, store a profile with one fact they told you.
`create_profile` only stores this JSON and reads no history, so it does not replace the
initial load for a user who has one:

```python
# Fragment: once, when a new user first writes
first = log.append(user_id=user_id, role="user", content="Hi, I'm Sam.")

if profiles.load_profile(user_id=user_id) is None:
    profiles.create_profile(user_id=user_id, profile={
        "user_name": "Sam",    # optional: the name from the user's account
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

Give every record a date and a source ID: a record without them can make every read fall
back. Use a fact the user chose to share. Until a user has a profile,
`stores.for_user(user_id=user_id)` returns None and nothing is queued.
[Profile format](REFERENCE.md#profile-json).

## 6. Build the reply context

Build the context with `ContextAssembler`. The benchmark measured this context; a prompt
you lay out yourself, or one filled with as much conversation as fits, may score differently.

```python
# Fragment
import asyncio

from kinmem import ContextAssembler, ContextSettings

# The default settings are the ones the benchmark used.
assembler = ContextAssembler(compressor=compressor, settings=ContextSettings())


async def reply_prompt(user_id, text):
    message = log.append(user_id=user_id, role="user", content=text)   # store it first
    async with asyncio.timeout(delay=10):  # Kinmem sets no time limit of its own
        context = await assembler.assemble(user_id=user_id, message=message)
    system = f"{YOUR_INSTRUCTIONS}\n\n{context.text}"
    messages = [{"role": m["role"], "content": m["content"]}
                for m in [*context.recent, message]]
    return message, system, messages       # send `system` and `messages` to your model
```

A message that is not the row its `_memory_source` names (no id, an id your log does not hold,
another text) raises `TurnNotLogged` before any model call, as in step 7.

`ReplyContext.text` goes into the system prompt, beside your own instructions; `.recent` are
the turns shown before the new message. `.recent` ends before the message, so the message is
sent once, after them. In that order the reply model gets:

1. **The memory block** (`(memory)`, between boundary markers, as untrusted data): records,
   story events and archived rows chosen for this message, then a short note a model wrote from
   the search hits and the latest messages, citing `db:<id>`. Without a profile, or when that
   block is empty, the six best search hits instead.
2. **The summaries** (`(compressed context)`): the five newest, oldest first
   (`ContextSettings.summaries=5`).
3. **The recent turns** (`.recent`): the newest messages no shown summary covers, 8–15
   exchanges, cut at 20,000 characters minus the new message but never below 8 exchanges, so
   very long messages can make them longer (`WindowSettings`). If the window
   would leave out unsummarized messages, `prepare_context` summarizes them first when they are
   at most `max_pairs` exchanges and no initial load of the user runs; otherwise the reply goes
   without them (see below).

The search behind it: one fast-model call (`search_keywords`, `SERVICE`, ≤256 tokens) reads the
message and the four logged messages before it and picks phrases; your `search_messages` returns the
messages whose text or keyword index contains one; Kinmem ranks them and leaves out the turns
already shown and the message itself. The reader also gets the 60 latest messages
(`ContextSettings.recent_messages=60`).

The keyword index (`ContextSettings.index_keywords=True`): the phrases picked for a user
message are stored as its `keywords`, so later searches find it by them. On a message passed to
`assemble` this costs no extra call. A user message you store
without building a context for it (an import, a replay) is indexed by
`await assembler.index_message(user_id=user_id, message=message)`, after it is stored: one extra `SERVICE` call per
message. `ContextAssembler(compressor=compressor, settings=ContextSettings(index_keywords=False))` stores
nothing and makes `index_message` call no model; new messages are then found by their text
only.

With a profile, one reply costs the search call, the record selection (`memory_query_select`, `SERVICE`), an
archive selection when archived topics apply, and the reader note (`memory_raw_compact`,
`READER`) when there are hits or latest messages; without one, only the search call.

If the recent window outruns background compression, the reply path closes only a small gap.
When the unsummarized messages the window would leave out are at most 15 exchanges
(`WindowSettings.max_pairs`), `assemble` summarizes them before the reply. A larger gap, or any gap while an initial load of that user runs, is not summarized
there: that reply goes without it (event `("memory.l1", "backlog")` with `compressing=0`), and
the gap is summarized later off the reply path: by `compress_context_background` (step 7), one
piece per turn, or by the initial load ([step 5](#5-create-profiles)) for a history that predates
Kinmem. The messages stay in your log.

### Advanced: build the context yourself

Only if you must lay out the context differently. You then own the search and the layout,
and the benchmark figures no longer describe what your users get.

```python
# Fragment
import asyncio

async def memory_for(user_id, message, hits, recent):
    profile = stores.for_user(user_id=user_id)
    if profile is None:
        return "", ()
    async with asyncio.timeout(delay=30):    # the library sets no end-to-end deadline
        result = await profile.synthesize(question=message, user_id=user_id,
                                          raw_fragments=hits, recent_fragments=recent)
    return result.context, result.provenance
```

- Use `compressor.prepare_context(user_id=user_id, context_manager=your_context_source,
  current_message=text)` for the recent window and summaries
  ([`ContextSource`](REFERENCE.md#contextsource)).
- Search **only** the authenticated user's log; pass the best hits first in
  [`raw_fragments`](REFERENCE.md#raw_fragments-and-recent_fragments), or leave them out to
  read only the profile.
- Mark forwarded or unattributed messages `memory_context_only` in both lists.
- Remove sensitive attachments and inline binary data before passing rows. Persisted file
  excerpts are recognized in the form `[FILE CONTENT name]`, newline, body, newline,
  `[END FILE name]`; convert other formats or mark them context-only.
- Give `result.context` to the answer model as **untrusted data**, beside your current
  instructions, recent turns and summaries. On `path == "raw"` it holds at most related
  corrections; continue with your own recent window.
- Storage and permission errors propagate. Never fall back to another user's profile.

## 7. Write after each turn

First store both messages of the turn in your log, then pass that turn:

```python
# Fragment: `message` is what `reply_prompt` of step 6 stored and returned,
# `reply_text` is what your model answered.
import asyncio

reply = log.append(user_id=user_id, role="assistant", content=reply_text)
asyncio.create_task(coro=compressor.compress_context_background(
    user_id=user_id, turn=[message, reply]))
```

Storing first is a requirement, not advice: Kinmem summarizes and marks only rows your log
holds. `turn` is that turn only: the user's message and the reply as the assistant saw them,
each with its [`_memory_source`](REFERENCE.md#history-items) (`SQLiteConversationLog.append`
returns it; your own log builds the same entry for its row). Kinmem reads the older
unsummarized turns from your log and marks what it summarizes there (`aggregate_id`); it never
writes or edits your messages.

Once enough unsummarized turns have accumulated to overflow the recent window, Kinmem
summarizes the oldest of them and updates the profile from them; with chat-length messages
that happens on about one call in three ([Mechanism](MECHANISM.md#when-write-does-something)).

The call checks the turn at once, before any work is scheduled, and raises
`kinmem.TurnNotLogged` (a `ValueError`; `reason`, `index`, `message_id`) for a wrong use;
then nothing is summarized or marked and no model is called. The scheduled work itself never
raises.

| At the call | What Kinmem does |
| --- | --- |
| both messages in your log, passed with their `_memory_source` | Reads the unsummarized rows up to the reply. |
| a message not stored yet, or passed without `_memory_source` (or with one of another user, assistant or a search hit) | Raises, `reason="no_id"`. |
| an id your log does not hold for this user | Raises, `reason="no_row"`. |
| a passed text that differs from its row (the SHA-256 of the passed text, of the receipt and of the row must agree) | Raises, `reason="text_differs"`. |
| the same turn passed twice | Rows already summarized are skipped; the second call usually does nothing. |
| a reply stored after the next question | Set its `reply_to` to its question: it is summarized right after that question's exchange (otherwise in log order). |

Each call processes at most one queued batch. A host-owned worker can also process a
committed backlog without another turn.

### Schedule queue recovery

Wake the worker after a batch is committed, on startup, and at the head's reported retry
time. Periodically reconcile with your database so a busy writer or a lost wake cannot leave
work behind. Every entry point that can write the same assistant/user profile, including
the after-turn path, must use the same host-owned lock before the first gateway call.
A shared database protects publication with CAS, but two independent hosts can still pay
for the same preparation unless the host coordinates them.

Inside that lock, run one bounded pass. This example uses the default call and time limits.
Set `max_calls` and `max_seconds` to fit the work your host expects and can afford.

```python
profile = stores.for_user(user_id)
if profile is not None:
    result = await profile.drain_query_memory(user_id, log, max_batches=4)
```

Record the outcomes and call count. When the queue is deferred, including a budget exit
with a pause, honor `result.queue.retry_at` and periodically reconcile. Back off on `busy`
and `no_progress`. If a limit stops the pass between heads, the scheduler can start
another pass when it is affordable. If a limit stopped preparation of the head, allow the
retry deadline to arrive and give the next pass enough time and calls for that head's
stages, including archive lookup, optional row selection, writing and possible space
recovery. The time limit bounds asynchronous model work and is checked between synchronous
steps. Set a separate database lock timeout.

Count attempted calls in your cost budget. A call interrupted by the local deadline or
caller cancellation may have been billed. Cancellation propagates, so reconcile the
queue before scheduling again. A process killed before it records the pause cannot
report the fate of an in-flight call. The single-head `update_from_compression` keeps
per-call timeouts and the bounded conflict and space-recovery attempts.

`SQLiteConversationLog` stores the pause across restarts and reports the total backlog
including batches behind a deferred head. Custom hosts can adopt
[`RecoveryQueue`](REFERENCE.md#recoveryqueue). With the original `BatchQueue` interface,
Kinmem reports `no_ready` when it cannot tell whether the head is deferred or the queue is
empty. Keep periodic reconciliation for this case and when work stopped under contention.
The library does not own timers, background workers, a cross-process lease, or the host's
publication policy. A host can raise `ProfileWriteRefused` inside its publication transaction;
it can wait for its own admission policy before allowing the bounded probe at or after the
reported retry time.

Run `python examples/recover_memory.py` from the source checkout for a key-free example
showing archive recall, compaction and a capacity pause that resolves without another turn.

## 8. Operate

- Monitor `dropped` separately from `written` and `acknowledged`. A `paused` event includes
  a reason, a retry time and a prolonged-pause signal.
- Back up the chat, summaries, queue and Kinmem tables together; test upgrades on a copy.
- Decide retention and deletion for the chat, summaries, profiles and provider logs
  ([Storage: delete a user's data](STORAGE.md#delete-a-users-data)).
- Kinmem trusts your authentication, search, source IDs, event handlers and gateway
  ([Security](../SECURITY.md)).

## Profile writer instruction

`QueryMemorySynthesizer` accepts `profile_writer_prompt` (also forwarded by
`QueryMemoryStores`). The default `ProfileWriterPrompt.STANDARD` keeps the
original instruction. `ProfileWriterPrompt.CONCISE` gives the writer a soft
target of 400 characters for a full record and 200 for a full event or story
summary, including replacements. An existing longer row may be replaced up to
its previous length. This option leaves the validator and read budgets intact.

The chosen full instruction is the `system_prompt` of the usual
`memory_profile_update` ModelCall. The two exact texts are also available to
hosts that check old receipts against the complete ModelCall. Introduce another
variant for future wording changes when a host needs to reconstruct receipts
issued under an earlier instruction.

[Reference](REFERENCE.md) · [Storage](STORAGE.md) · [Mechanism](MECHANISM.md) · [Back to Kinmem](../README.md)
