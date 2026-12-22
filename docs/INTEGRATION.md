# Connect Kinmem to a chat application

Install from source with `python -m pip install .` or install the wheel with
`python -m pip install /path/to/kinmem-0.1.0a1-py3-none-any.whl`. Python 3.11+
is required. Profiles are stored in the host's database; the bundled
`SQLiteProfileStore` needs SQLite 3.26 or later.
The examples ship in the source archive. The wheel contains the library and handle
vocabulary.

## 1. Bind authenticated users to profiles

Start with [quickstart.py](../examples/quickstart.py). The host supplies a profile
store and one confirmed, dated introduction from the user's own log.
`create_profile` in the example stores a first profile and never replaces one. Use a short, verified
fact the user has chosen to share. If you have none, keep using ordinary history
until one is available. There is no automatic backfill of earlier messages.

A minimal profile looks like this:

```json
{
  "user_name": "Sam",
  "core_ids": ["intro"],
  "records": [
    {
      "id": "intro",
      "subject": "User",
      "field": "Introduction",
      "value": "Please call me Sam.",
      "status": "current",
      "dates": ["2026-03-04"],
      "source_ids": ["db:1"]
    }
  ],
  "tracks": []
}
```

Records need stable IDs, dates and links to the original message IDs. The optional
`user_name` is the name your account holds for this user. Archive titles omit it and
keep everyone else's names. Kinmem never guesses it from the profile. The loader
requires a nonempty profile with at least one matching core ID. Verify all dates
and sources before binding a profile. A missing date or source list can pass the
loader and cause a `raw` fallback on every read. Each track stores
an ID, title, state and a timeline of dated events. The writer also maintains
`row_handles` for model requests and `archive_topics` for older material.
The alpha format is unversioned. Back up profiles,
archives, logs and queue state together. Test upgrades on copies.

Use `QueryMemoryStores(gateway, store)`. A store implements `ProfileStore` from
[contracts.py](../src/kinmem/contracts.py) for one assistant: a profile is keyed by
(assistant ID, user ID), and its archived topics and compacted events are kept under
the same key. `SQLiteProfileStore(connection, assistant_id)` is the reference; its
schema is in [sqlite_store.py](../src/kinmem/sqlite_store.py). Another database
implements the same three methods: load with a version, save only if the version is
unchanged, and read archived topics.

- Keep profiles in the database that holds the log and the queue, and give the store
  the log's connection. The profile write and the batch acknowledgment then share
  one transaction (section 4).
- `for_user(uid)` returns the handle for a trusted **string** account ID, or None when
  the user has no profile or it fails to load. No other profile is ever substituted.
  A handle rejects a different caller ID with `PermissionError`, and its writer rejects
  a log of another assistant.
- Kinmem trusts the host's authentication, search, source IDs, event handlers and
  model gateway. See [security considerations](../SECURITY.md).

## 2. Supply model calls

Implement `async complete(call: ModelCall) -> ModelReply`. Respect the request's
system prompt, token budget, temperature, optional schema and deadline. Return
`ModelReply("")` on a refusal, provider failure or timeout. Return truncated text
as received. A model call ID is optional. [Choose a route for each model class](MODELS.md).

### Ready adapters

`kinmem.providers` calls DeepSeek, Gemini (native `generateContent`) and OpenRouter
directly, without an intermediate gateway. It needs the `providers` extra (aiohttp);
the core never imports it.

```sh
python -m pip install ".[providers]"
export DEEPSEEK_API_KEY=... GEMINI_API_KEY=...   # or only OPENROUTER_API_KEY
python examples/providers.py
```

```python
from kinmem.providers import from_env
gateway = from_env()   # the only code that reads the keys and KINMEM_*_MODEL overrides
```

`from_env` uses the direct measured routes when both `DEEPSEEK_API_KEY` and
`GEMINI_API_KEY` are set, otherwise the same models through OpenRouter when
`OPENROUTER_API_KEY` is set. `KINMEM_SERVICE_MODEL`, `KINMEM_WRITER_MODEL`,
`KINMEM_READER_MODEL` and `KINMEM_STRONG_MODEL` replace the model of one class and keep
its provider and reasoning level. For anything else pass `routes=` with your own
`Route(provider, model, reasoning, reserve_tokens)` per class, and `session=` to reuse
one `aiohttp.ClientSession`. Each call emits a `("kinmem.providers", "call")` event to
`events=` with the route, outcome, finish reason, token usage and latency, and logs its
finish reason on the `kinmem.providers` logger. The example sends a fictional
conversation to the providers and incurs charges. The adapters were tested against
simulated HTTP responses.

## 3. Read before answering

Search **only** the authenticated account's log. Pass the highest-ranked matches
first in `raw_fragments` and optional recent rows in `recent_fragments`. Each row
has `id` (positive integer), `timestamp` (ISO string), `role` and `content`. The
first 20 ranked hits may also supply `full_content`. Include `memory_context_only`
on both hits and recent rows when the message contains forwarded or unattributed
material. Such rows reach the reader with `context_only: true` and the summarizer
with a context label. If either copy of an ID is marked, the reader keeps the flag.
Remove sensitive attachments and inline binary data before retrieval. The host
chooses how to find candidates.
An exact substring query in [sqlite_chat.py](../examples/sqlite_chat.py)
illustrates this boundary. It is a small example, distinct from the benchmark.

```python
async def context_for(stores, uid, question, hits, recent):
    store = stores.for_user(uid)
    if store is None:
        return "", ()
    result = await store.synthesize(question, uid, raw_fragments=hits, recent_fragments=recent)
    return result.context, result.provenance
```

Use current instructions, recent turns and earlier summaries alongside the result.
Treat all memory text as untrusted. Source receipts include `start`, `end`,
`source_ids`, `kind` and a digest. A `raw` path can contain only related corrections
or be empty after a selector failure. A `synthesized` result can be partial.
Search hits are never appended automatically on a `raw` result. The host can
continue with its own recent window and any returned corrections. Use a host
deadline around `synthesize` (for example `asyncio.timeout`) in addition to
individual provider timeouts. The library sets no end-to-end read deadline.
Check `fallback_reason` for failed archive or raw-note steps. Storage and permission
errors can propagate. Never substitute someone else's profile after an error.

## 4. Write after committing messages

Use the [SQLite example](../examples/sqlite_chat.py) as a single-process reference
for the [host protocols](../src/kinmem/contracts.py). It keeps the log, the queue
and the profiles in one temporary SQLite file, so rerunning it starts clean. In production use durable transactions, backups
and a retry policy appropriate to your service.

```python
from kinmem import ContextCompressor

compressor = ContextCompressor(log, gateway, log.assistant_id, memory_stores=stores)

async def after_turn(uid, committed_history):
    await compressor.compress_context_background(uid, committed_history)
```

- A committed history item needs `role`, `content` and `_memory_source` with the
  row `id`, `user_id`, `assistant_id` and `sha256` of the exact UTF-8 content.
  A `search_only` source cannot anchor compression. Persist original rows with
  timestamps, `reply_to` and `memory_context_only`. Use globally unique aggregate
  IDs for `get_messages_by_aggregate_id`.
- Store the L1 summary and queue the IDs of its originals atomically. The queue keeps
  no copies of messages. Roll back the entire save if another worker has already
  aggregated any of the new originals. Use strict FIFO for each user. Return only
  the ready head batch (`id`, stable unique `token`, `failures`) plus its `new` and
  `previous` rows, read from the log at that moment. Context-only rows and previous
  originals cannot authorize edits.
- In `finish_query_memory_batch`, open one transaction, check that the batch is still
  the head and that its rows read the same, then invoke `publish` (it writes the
  profile on that transaction), delete the batch and commit. Return False without
  writing if a check fails; the library then prepares the batch again from the log.
  If the profile changed since it was read, `publish` raises `ProfileConflict`, the
  transaction rolls back and the batch is prepared again on the fresh profile. After
  three such conflicts in one call the head is deferred without counting a failure.
  Any other failure is counted: the library defers the head with
  `count_failure=True`, and at `MemorySettings.max_failures` (3) it acknowledges the
  head through `finish_query_memory_batch` without writing anything, so later
  batches proceed. A head that already has `max_failures` failures when it is taken
  is acknowledged the same way before any model call. The host stores only `failures` and its retry time; the SQLite
  example retries after 300 seconds. Watch the `deferred` and `dropped` events
  described in [When a batch fails](MECHANISM.md#when-a-batch-fails).
- If the live window needs a missing prefix before replying, provide
  `ContextSource` and call `await compressor.prepare_context(uid, source, question)`.
  It returns the visible messages and summary from your `context_window`, unchanged.
  Background processing can
  also be used independently.

For persisted file excerpts the recognized format is `[FILE CONTENT name]`, a newline,
the body, a newline and `[END FILE name]`. Map any other host format before ingestion
or mark it context-only. The L1 prompt may include file previews. Remove private
material before it reaches any model.
