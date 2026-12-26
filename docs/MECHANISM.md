# How Kinmem works

Kinmem has two paths. **Write** is called after each turn, off the reply path, but does work
only when the recent window overflows: then the oldest turns become a summary, and the
summarized messages update the user's profile. On most turns the call finds nothing to
summarize and makes no model call ([below](#when-write-does-something)). **Read** runs before
a reply: Kinmem searches the user's conversation, a few model calls choose what the profile
and the search hits say about the current message, and code renders it into one bounded
block with source references.

Each step names the method you call or the library calls, the `purpose` of its model call, the
[model class](MODELS.md) and the module. The [Reference](REFERENCE.md) has the exact
signatures; [Storage](STORAGE.md) has the tables.

## What memory is made of

| View | What it tells the assistant | Where it lives |
| --- | --- | --- |
| Messages | The exact words, speaker, reply and date | Your chat table, with four columns Kinmem uses |
| Summaries | What happened in an older stretch of the chat | Your summaries table |
| Records ("cards") | The current answer to a recurring question, with dates and message IDs | `records` of the profile row in `kinmem_profiles` |
| Stories | How a thread developed: decisions, reversals, outcomes | `tracks` of the same profile row, dated events |
| Archive | Older records and events, found by topic title | `kinmem_archive_topics` (and replaced story events in `kinmem_compacted_events`) |

All of it lives in **your** database. Kinmem keeps no copy of the messages: it reads them
through the log protocol you implement over your chat table. On each message row it writes
only `aggregate_id` (the summary that covers it) and `keywords` (its search phrases); you
write `memory_context_only` and `reply_to`. Summaries and the queue are tables you add.
Cards, stories and the archive are stored as JSON in the `kinmem_*` tables through the
[`ProfileStore`](REFERENCE.md#profilestore) adapter: `SQLiteProfileStore` creates them on your
SQLite connection; for another database you create them (the
[schema templates](schema/) have the DDL) and implement the adapter's three methods.
[Storage](STORAGE.md) has every column.

**Store each message before you call the write path.** Kinmem takes the turn as you pass it,
but it can summarize and mark only rows your log holds, and it reads older turns from there.
A passed message without its log id, with an id your log does not hold, or with a text that
differs from its row is an error: `compress_context_background` raises `TurnNotLogged` at the
call, and nothing is summarized or marked.

Example: in April the user says they are moving to Porto, in May that the move fell through.
A record says they are staying in Leeds; the story keeps why the sofa was listed. An assistant's
suggestion is never evidence of the user's decision.

## Write: after a turn

```mermaid
sequenceDiagram
    participant App as Your app
    participant CC as ContextCompressor<br/>(l1.py)
    participant Log as Your ConversationLog
    participant QMS as QueryMemorySynthesizer<br/>(synthesis.py)
    participant GW as Your ModelGateway
    participant PS as ProfileStore

    App->>CC: compress_context_background(user, turn)
    CC->>Log: get_messages_without_aggregate
    Note over CC: keep 8–15 recent exchanges verbatim,<br/>pick the overflowing prefix
    CC->>GW: context_compression_l1 · WRITER
    GW-->>CC: summary text
    CC->>Log: save_l1_batch (summary + mark rows + queue IDs, one transaction)
    CC->>QMS: update_from_compression(user, log)
    QMS->>Log: next_query_memory_batch → head batch, rows read by ID
    opt profile has an archive
        QMS->>GW: memory_archive_lookup · SERVICE
        QMS->>PS: load_topics
    end
    opt MemorySettings.profile_row_selection
        QMS->>GW: memory_profile_select · WRITER
    end
    QMS->>GW: memory_profile_update · WRITER
    GW-->>QMS: {"edits": [...]}
    Note over QMS: validate edits (profile_updates.apply_edits)
    opt profile above 80% of 180,000 bytes
        QMS->>GW: memory_profile_eviction · WRITER
        QMS->>GW: memory_profile_eviction_titles · WRITER
    end
    QMS->>Log: finish_query_memory_batch(publish)
    Log->>PS: publish → save_profile (version check) in the same transaction
    opt stories above 90%
        QMS->>GW: memory_history_compaction · STRONG
        QMS->>PS: save_profile(compacted=...)
    end
```

### When write does something

Each call reads the user's unsummarized rows from your log and keeps the newest of them
verbatim: at most `max_pairs` (15) exchanges and no more than 20,000 characters minus a 10%
reserve for the next message, except that `min_pairs` (8) exchanges always stay even when
they are longer (`WindowSettings`; the character budget is soft, the minimum wins). Nothing
else happens until more than that is unsummarized. Then the oldest whole exchanges that no
longer fit become one summary — usually at least six messages, fewer only when fewer than six
are older than the newest 8 exchanges — and the profile writer gets them as one queued
batch. So with chat-length messages (tens to hundreds of characters) the first summary comes
after 10–15 exchanges and later ones on about one call in three, three exchanges at a time;
the profile can change only as often. Only messages of thousands of characters overflow the
window on nearly every turn. The other calls make no model call, except when an earlier batch is due
for a retry (`update_from_compression` runs on every call and returns at once when the queue
is empty or not yet due).

| # | Step | Method | `purpose` · class | Module |
| --- | --- | --- | --- | --- |
| 1 | Keep the recent exchanges; choose the oldest overflowing exchanges | `ContextCompressor.compress_context_background` | — | `l1.py`, `window.py` |
| 2 | Summarize them in one summary; if the previous summary and these together have at most 20 messages, rewrite the previous one instead | `_create_level1_aggregate` | `context_compression_l1` · `WRITER` | `l1.py`, `compression_prompts.py` |
| 3 | Store the summary, mark the originals, queue their IDs — one transaction | your `save_l1_batch` | — | your code |
| 4 | Take the queue head; read its rows from the log by ID | `update_from_compression` → your `next_query_memory_batch` | — | `synthesis.py` |
| 5 | Bring back archive topics the batch may touch | `lookup_topics` | `memory_archive_lookup` · `SERVICE` | `profile_eviction.py` |
| 6 | Optional: narrow the profile the writer sees | `_select_profile_rows` | `memory_profile_select` · `WRITER` | `synthesis.py`, `profile_rows.py` |
| 7 | Propose edits from the user's new messages | `_prepare_profile_update` | `memory_profile_update` · `WRITER` | `synthesis.py`, `profile_updates.py` |
| 8 | Validate every edit against sources, targets and limits | `apply_edits` | — | `profile_updates.py` |
| 9 | Over 80%: move old rows into archive topics, ranked and titled by a model | `plan_eviction` | `memory_profile_eviction`, `memory_profile_eviction_titles` · `WRITER` | `profile_eviction.py` |
| 10 | Write the profile and acknowledge the batch in one transaction | your `finish_query_memory_batch` → `ProfileStore.save_profile` | — | your code, `sqlite_store.py` |
| 11 | Over 90%: summarize old story events by period | `compact_histories` | `memory_history_compaction` · `STRONG` | `synthesis.py` |

What the writer may do (step 7–8): add, change or correct records; add stories and events;
correct or remove them. Only eligible **new user messages** support an edit: earlier messages
and assistant replies are context. A real change of state keeps the old value as a historical
record; a correction repairs it in place and records `corrected_on`. A batch with nothing new
returns an empty edit list. Rows are addressed by short handles in the request (fewer copying
mistakes) and mapped back to IDs in code. One invalid edit rejects the whole batch.

These checks prove that a source exists and is eligible. They cannot prove that a paraphrase
is faithful; when a fact matters, read the cited messages.

## The queue

### Why a queue and not just a background task

The summary (step 3) and the profile edit (step 10) are separate commits with a slow model call
between them. A fire-and-forget task after each turn would lose the pending edit on any restart
or crash, could run two edits of one user at once across workers, and could apply them out of
order. The queue, stored in your database, makes the work:

- **durable**: a batch survives restarts until it is acknowledged;
- **ordered**: strictly FIFO per user, so edits follow the conversation;
- **exactly-once**: the profile write and the acknowledgment commit together; a retry after a
  crash cannot apply an edit twice;
- **decoupled**: the reply never waits for the writer.

It holds message IDs only. Rows are read from the log when the batch is processed, and
`finish_query_memory_batch` checks they still read the same. A background task is still how
the work is *started* (`compress_context_background` runs one); the queue is what makes it
safe to lose that task.

### When a batch fails

- An empty or malformed writer answer, invalid edit, or genuine capacity refusal counts
  once for the head. On the third counted failure by default, Kinmem acknowledges it
  without making a profile edit and reports a reason. The original conversation remains.
  A valid empty edit list is a separate successful acknowledgment.
- A version conflict or changed source snapshot spends no failure. Kinmem can prepare the
  same head again from fresh rows, at most three conflict attempts in one pass. A busy
  writer or moved head gives the host a stopping point.
- On a confirmed dependency failure the head pauses without spending an attempt.
  The host wakes the worker when the growing retry interval permits a probe, respecting
  any longer provider Retry-After.
- An interruption after a model call starts for the current head puts it on a growing
  retry interval starting at five minutes and capped at an hour. The outcome records a
  drain time or call limit, or the queue records caller cancellation before it propagates.
  The pause starts only if the queue still has that head and the same sources. Limits
  between heads leave the queue schedule unchanged.
- The writer first plans reversible archive moves when the proposal crosses 80% of the
  active limit. If a valid proposal still exceeds the limit, one bounded maintenance attempt
  can compact one eligible history. A measured reduction lets the writer reread the same
  head, sources and profile version and prepare the edit once more. Original events and
  source links survive compaction. Only the subsequent edit can produce a `written` outcome.
- A capacity failure that cannot be resolved in the pass pauses the profile even if the
  head is dropped. A due check compares the actual space and eligible archive or compaction
  inputs. A timer or a new version with equivalent inputs spends no failures and issues
  no model call. The next check backs off from five minutes to an hour. Genuine changes
  can permit another bounded probe.
- The writer parses one complete JSON object with unique keys, bare or fenced. The only edit
  field repair is an extra `date` on `append_event` that exactly matches the date of its single
  exact eligible source. The full edit list still passes the normal checks before publication.
  Compaction and eviction ranking and naming use the same JSON rule. An invalid compaction
  reply leaves that history intact. Eviction can use age ordering and technical titles.

Provider HTTP 400 and 422 are reported as `provider_config` and use its slower backoff.
These statuses can also describe a request rejected for another reason. The adapter does
not infer that reason from the response text.

See [the integration guide](INTEGRATION.md#schedule-queue-recovery) for scheduling and
[the reference](REFERENCE.md#events-logs-and-reason-codes) for outcomes and events.

## Read: before a reply

`ContextAssembler.assemble` builds everything the reply model gets besides your own system
prompt and the new message: the recent turns, the newest summaries, the search of the user's
log and the memory block ([Integration, step 6](INTEGRATION.md#6-build-the-reply-context)).

```mermaid
sequenceDiagram
    participant App as Your app
    participant CA as ContextAssembler<br/>(assembly.py)
    participant Log as Your SearchableLog
    participant QMS as QueryMemorySynthesizer<br/>(synthesis.py)
    participant GW as Your ModelGateway
    participant PS as ProfileStore

    App->>CA: assemble(user, message)
    CA->>Log: get_l1_aggregates (5 newest), their messages, get_messages_without_aggregate → prepare_context → recent window
    CA->>Log: get_messages_before (4, the turns before the message)
    CA->>GW: search_keywords · SERVICE
    CA->>Log: save_message_keywords (the message's keyword index)
    CA->>Log: search_messages, get_recent_messages (60)
    Note over CA: rank hits (search.py) → raw_fragments
    CA->>QMS: synthesize(message, user, raw_fragments, recent_fragments)
    QMS->>PS: load_profile (reparsed only if the version changed)
    QMS->>GW: memory_query_select · SERVICE (JSON schema)
    GW-->>QMS: record_ids, histories, archive_topic_ids
    opt archive topics requested
        QMS->>PS: load_topics
        QMS->>GW: memory_archive_select · SERVICE
    end
    opt hits or recent rows passed
        QMS->>GW: memory_raw_compact · READER
        GW-->>QMS: note citing db:IDs
    end
    Note over QMS: render records, stories, corrections<br/>and the note, build provenance
    QMS-->>CA: MemorySynthesisResult(context, path, provenance)
    CA-->>App: ReplyContext(text, recent, …)
    App->>App: answer model reads text as untrusted data
```

| # | Step | Method | `purpose` · class | Module |
| --- | --- | --- | --- | --- |
| 1 | Search the authenticated user's log: with `ContextAssembler`, a model picks phrases and Kinmem searches through your `search_messages`; otherwise your own search | `assemble` or your code | `search_keywords` · `SERVICE` | `assembly.py`, `search.py` |
| 2 | Choose existing record and event IDs, and up to two archive topics | `synthesize` | `memory_query_select` · `SERVICE` | `synthesis.py` |
| 3 | Choose rows from those archive topics | `_select_archived` | `memory_archive_select` · `SERVICE` | `synthesis.py` |
| 4 | Fit recent rows and hits into the reader budget, oldest to newest | `_raw_history_payload` | — | `synthesis.py` |
| 5 | Write a short note from the hits, citing `db:<id>` | `synthesize` | `memory_raw_compact` · `READER` | `synthesis.py` |
| 6 | Render the stored text of the chosen rows, add related corrections, append the note; record receipts | `_render`, `_related_updates` | — | `synthesis.py`, `provenance.py` |

Models only choose IDs and write the note; the facts in the block are the stored text, rendered
by code. If the selector fails, the result has `path="raw"` and contains only corrections
related to the hits, or nothing: `synthesize` does not add the hits themselves. When the
memory block comes back empty, or the user has no profile yet, `assemble` puts the six best
search hits in its place. If the archive or reader step fails, the block keeps the profile
part and `fallback_reason` says what was skipped.

## Limits

| Limit | Value | Where |
| --- | --- | --- |
| Recent window | 8–15 exchanges, soft 20,000 characters; the minimum wins | `WindowSettings` |
| Extend the previous summary | while it and the new rows have at most 20 messages; otherwise a new summary holds every row of the pass. A backlog of more than `max_pairs` exchanges is summarized one turn-sized piece per call (event `backlog`), or by `ProfileBootstrap` in pieces of up to 20 messages / 20,000 characters | `ContextCompressor.L1_MESSAGES_THRESHOLD`, `backlog_chunk` |
| Active profile, write budget | 180,000 UTF-8 bytes | `MAX_ACTIVE_STORE_BYTES` |
| Active profile, load ceiling | 230,000 bytes | `MAX_ACTIVE_LOAD_BYTES` |
| Archive moves start / aim for | 80% / 70% of the budget | `PROFILE_EVICTION_TRIGGER`, `HISTORY_COMPACTION_TARGET` |
| Archive topic / archive index | 8,000 bytes each | `profile_eviction.TOPIC_BYTES`, `INDEX_BYTES` |
| Story compaction starts | 90%; keeps the 8 newest events of each story | `HISTORY_COMPACTION_TRIGGER` |
| Edits per writer reply | 24 | `profile_updates` |
| Message text the writer reads | 16,000 bytes per message, 100,000 per batch | `profile_updates.update_input` |
| Failures before a batch is dropped | 3 | `MemorySettings.max_failures` |
| Conflicts before a deferral | 3 per call | `PROFILE_CONFLICT_ATTEMPTS` |
| Selected per read | 6 core records, 8 records, 2 stories × 8 events, 2 archive topics | `MAX_QUERY_RECORDS`, `MAX_HISTORIES`, `MAX_EVENTS_PER_HISTORY` |
| Reader input | 100,000 estimated tokens (UTF-8 bytes / 3) | `MemorySettings.raw_history_input_tokens` |
| Returned block | 6,500 characters, of which the note up to 2,000 | `MAX_CONTEXT_CHARS`, `MAX_RAW_HISTORY_CONTEXT_CHARS` |
| End-to-end read deadline | none: wrap `assemble` or `synthesize` in `asyncio.timeout` | — |

Offsets in `provenance` address Python characters of the exact returned block. A `db:` citation
in the reader's note records the model's attribution, which can be wrong.

[Reference](REFERENCE.md) · [Storage](STORAGE.md) · [Models](MODELS.md) · [Back to Kinmem](../README.md)
