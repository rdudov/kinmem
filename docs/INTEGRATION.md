# Connect Kinmem to a chat application

Install from source with `python -m pip install .` or install the wheel with
`python -m pip install /path/to/kinmem-0.1.0a1-py3-none-any.whl`. Python 3.11+
and a local POSIX filesystem with advisory locking and atomic replacement are required.
The examples ship in the source archive. The wheel contains the library and handle
vocabulary.

## 1. Bind authenticated users to profiles

Start with [quickstart.py](../examples/quickstart.py). The host supplies a private
directory and one confirmed, dated introduction from the user's own log.
`create_profile` in the example writes a new file exclusively. Use a short, verified
fact the user has chosen to share. If you have none, keep using ordinary history
until one is available. There is no automatic backfill of earlier messages.

A minimal file looks like this:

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
`row_handles` for model requests, `archive_topics` for older material and
`last_l1_memory_batch` for retries. The alpha format is unversioned. Back up profiles,
archives, logs and queue state together. Test upgrades on copies.

Use `QueryMemoryStores(gateway, user_store_paths=paths)`. Supply a dictionary of
trusted **string** account IDs to absolute paths. Create separate registries for
different assistants. Give every account a dedicated directory and never construct
paths from free-form input. For `profile.json` the archive is `profile.archive.json`
and the three locks end in `.lock`, `.update.lock` and `.compaction.lock`.

- The registry checks paths and existing file identities at construction. Keep
  directories stable and inaccessible to other users. A repeated private profile
  keeps its first binding. Overlaps involving sidecars can disable both stores.
- Leave `shared_store_path` unset. An explicit shared store is a read-only
  fallback for **any** account without an available private store, even one whose
  profile failed to load. It must contain only universally readable information.
- Check `writer_for_user(uid)` to confirm a private binding. A failed load can
  disable the binding. Bound stores reject a different caller ID with
  `PermissionError`. The standalone `QueryMemorySynthesizer` has no account registry.
- Kinmem trusts the host's authentication, search, source IDs, event handlers and
  model gateway. See [security considerations](../SECURITY.md).

## 2. Supply model calls

Implement `async complete(call: ModelCall) -> ModelReply`. Respect the request's
system prompt, token budget, temperature, optional schema and deadline. Return
`ModelReply("")` on a refusal, provider failure or timeout. Return truncated text
as received. A model call ID is optional. [Choose a route for each model class](MODELS.md).

[chat_gateway.py](../examples/chat_gateway.py) is an optional Chat Completions
adapter. Install the [Python SDK](https://github.com/openai/openai-python) and
supply `OPENAI_API_KEY` and `KINMEM_MODEL` via your secret manager or shell.
Optionally set `OPENAI_BASE_URL` to a trusted compatible endpoint. The script sends
a fictional introduction to the configured endpoint and can incur charges.

```sh
python -m pip install openai
python examples/chat_gateway.py
```

The adapter expects support for `max_completion_tokens`, temperature and non-strict
JSON schema responses. Adjust these options to your endpoint. It was checked with
simulated HTTP responses, without a live provider. Override a route with
`KINMEM_SERVICE_MODEL`, `KINMEM_WRITER_MODEL`, `KINMEM_READER_MODEL` or
`KINMEM_STRONG_MODEL`.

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
Check `fallback_reason` for failed archive or raw-note steps. File and permission
errors can propagate. Never substitute someone else's profile after an error.

## 4. Write after committing messages

Use the [SQLite example](../examples/sqlite_chat.py) as a single-process reference
for the [host protocols](../src/kinmem/contracts.py). It uses an in-memory database
so that rerunning it starts clean. In production use durable transactions, backups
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
- Store the L1 summary and queue its originals atomically. Roll back the entire
  save if another worker has already aggregated any of the new originals.
  Use strict FIFO for each user. Return only the ready head batch (`id`, stable unique `token`, `failures`) plus `new` and
  `previous` original rows. Context-only rows and previous originals cannot
  authorize edits.
- Verify the queue head, invoke `publish` and acknowledge the batch in one SQL
  transaction. A file replacement can survive an SQL rollback. On retry, present
  the same batch so the profile's stored token can prevent duplicate edits.
  While the head is deferred, return no batch unless its token is already
  published. The host owns the retry interval, failure accounting and any
  decision to park a batch. The SQLite example retries the same head after
  300 seconds, with no attempt limit. Repeated failures can block later writes
  for this user indefinitely. Monitor failure counts, queue age and
  [capacity deferrals](MECHANISM.md#when-writes-stop).
- If the live window needs a missing prefix before replying, provide
  `ContextSource` and call `await compressor.prepare_context(uid, source, question)`.
  It returns the visible messages and summary from your `context_window`, unchanged.
  Background processing can
  also be used independently.

For persisted file excerpts the recognized format is `[FILE CONTENT name]`, a newline,
the body, a newline and `[END FILE name]`. Map any other host format before ingestion
or mark it context-only. The L1 prompt may include file previews. Remove private
material before it reaches any model.
