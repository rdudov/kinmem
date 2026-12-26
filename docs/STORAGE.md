# Storage

Kinmem keeps **no second copy of the messages**. They stay in your application's own chat
table; the library reads them through the [`ConversationLog`](REFERENCE.md#conversationlog)
protocol you implement. What Kinmem adds is derived from them: summaries of old turns, a queue
of message IDs waiting for the profile writer, and per-user profiles. Summaries and profiles
retell what was said, so they are personal data too ([below](#where-personal-data-is)). All of
it lives in **your** database, next to the chat. An application without a chat table of its
own can use Kinmem's reference `SQLiteConversationLog`, which keeps the messages, summaries
and queue in `kinmem_messages`, `kinmem_summaries` and `kinmem_batches`. The queue's
profile-level pause lives in `kinmem_write_pauses`.

```mermaid
flowchart LR
    subgraph host["Your database"]
        M["messages<br/>(your chat table + 4 columns)"]
        S["summaries<br/>(L1)"]
        Q["queue<br/>(message IDs only)"]
        subgraph lib["Kinmem tables (ProfileStore)"]
            P["kinmem_profiles"]
            A["kinmem_archive_topics"]
            C["kinmem_compacted_events"]
        end
    end
    M -- "summarized into" --> S
    M -. "IDs queued" .-> Q
    Q -- "writer reads rows by ID" --> P
    P -- "old rows moved" --> A
    P -- "replaced story events" --> C
```

## What your application stores

You own these tables and their schema. Use your own names; `SQLiteConversationLog` uses the
`kinmem_` tables named above. Migration templates that add everything on this page to an
existing chat database: [`schema/postgresql.sql`](schema/postgresql.sql) and
[`schema/sqlite.sql`](schema/sqlite.sql).

### Messages: your existing chat table

Kinmem needs these fields on every message row. Add the missing ones as columns of your chat
table (or a side table keyed by message ID); do not copy messages elsewhere. Kinmem writes two
of them, `aggregate_id` and `keywords`, and never writes or changes a message itself.

**A message must be stored before it is passed to the write path.**
`compress_context_background` checks each message of the turn against its row: a message
without its log id (`_memory_source`), with an id your log does not hold for this user, or
whose text differs from the row raises `TurnNotLogged`, and nothing is summarized or marked.

| Field | Type | Who writes it | Meaning |
| --- | --- | --- | --- |
| `id` | integer, unique, positive | you | The message ID. Profiles cite it as `db:<id>`. |
| user, assistant | your keys | you | Every query is scoped to one user of one assistant. |
| `timestamp` | ISO 8601 text | you | When the message was sent. Undated rows cannot support a profile edit. |
| `role` | `user` / `assistant` | you | Only the user's own messages can support a profile edit. |
| `content` | text | you | The exact text. Its SHA-256 identifies the row in [history items](REFERENCE.md#history-items). |
| `memory_context_only` | boolean, default false | you | True for forwarded or unattributed text: shown as context, never used as the user's statement. |
| `reply_to` | message ID or null | you | The message this one answers. |
| `aggregate_id` | summary ID or null | `save_l1_batch` | Set when the message is covered by a summary. |
| `keywords` | text, default empty | `save_message_keywords` | The user message's search phrases from a model, one per line; the reply-context search matches them as well as `content`. Only with `ContextAssembler`. |

### Summaries (L1)

One row per summary: `id` (globally unique), user, `content` (model-written text), and
`messages_count`. Your answer model can read the newest summaries as the "older turns" part
of its context; Kinmem only writes them.

### Queue

One row per batch, strictly first-in, first-out per user:

| Field | Meaning |
| --- | --- |
| `id` | Batch ID, increasing. |
| user | Owner of the batch. |
| `token` | Stable unique string, chosen by you. |
| sources | The IDs of the batch's `new` and `previous` messages. **IDs only, never text.** |
| `failures` | Counted failures. The library increases it on a counted queue transition. |
| retry time | When the batch is ready again after a deferral. Your choice; the example waits 300 s. |

A batch exists from the moment its summary is saved until the library acknowledges it.
The pause table holds the reason, next check time, first failure time, check count and
capacity measurements, scoped by assistant and user. An open pause can keep all pending
batches behind the head across restarts. It can survive a terminal failure of that head.
The SQLite reference creates the table and FIFO index on open, leaving existing queued
batches, retry times, profiles and archives as stored.

## What Kinmem stores

Through the [`ProfileStore`](REFERENCE.md#profilestore) you give it. The reference
`SQLiteProfileStore` creates three tables on your connection; for another database implement
the same three methods over equivalent tables.

```sql
-- Created by SQLiteProfileStore (fragment, for reference)
kinmem_profiles(assistant_id TEXT, user_id TEXT, version INTEGER, profile TEXT,
                PRIMARY KEY (assistant_id, user_id))
kinmem_archive_topics(assistant_id TEXT, user_id TEXT, topic_id TEXT, topic TEXT,
                      PRIMARY KEY (assistant_id, user_id, topic_id))
kinmem_compacted_events(id INTEGER PRIMARY KEY, assistant_id TEXT, user_id TEXT, entry TEXT)
```

| Table | One row is | JSON column holds |
| --- | --- | --- |
| `kinmem_profiles` | The active profile of one user, with a version for optimistic locking. The reference store starts each profile at a random 62-bit version and adds 1 per write. | `user_name`, `core_ids`, `records`, `tracks`, `row_handles`, `archive_topics` ([format](REFERENCE.md#profile-json)). Up to 180,000 bytes. |
| `kinmem_archive_topics` | A group of older records and story events moved out of the active profile. Never changed after it is written. | `{"records": [...], "tracks": [...]}` in the profile's own format. Its title and dates are in the profile's `archive_topics` index. Up to 8,000 bytes each. |
| `kinmem_compacted_events` | Story events replaced by a period summary, kept as they were. | `{"compacted_at", "track_id", "summary_id", "replaced": [events]}`. |

The active profile stays bounded; the archive and compacted events grow with the history.

## Where personal data is

Everything below can contain personal data in plain text. Kinmem encrypts nothing and has no
retention schedule.

| Place | Contents | Owner |
| --- | --- | --- |
| Messages | The conversation itself. | you |
| Summaries | Model-written retellings of old turns, with dates. | you |
| Queue | Message IDs only. | you |
| `kinmem_profiles` | Facts about the user and people they mention, as model-written paraphrases with dates and message IDs. | Kinmem tables in your database |
| `kinmem_archive_topics` | Older facts and story events, same form. | same |
| `kinmem_compacted_events` | Story events as they were before compaction. | same |
| Model providers | Every prompt: messages, summaries, profile rows. Retention is the provider's. | your provider contract |
| Logs and events | IDs, counts, reason codes and hashes; no message text. | your logging |

## Delete a user's data

There is no cascade delete in the library. To delete everything Kinmem derived for one user
of one assistant, first stop that user's background work (`compress_context_background`,
`update_from_compression`, `drain_query_memory` and queued maintenance), then delete their
profile, archive, summaries, queue and recovery state in one transaction. Delete the messages themselves according to your own
policy:

```sql
-- Fragment: SQLite, table names of SQLiteConversationLog for the host part.
BEGIN;
DELETE FROM kinmem_profiles         WHERE assistant_id = :assistant AND user_id = :user;
DELETE FROM kinmem_archive_topics   WHERE assistant_id = :assistant AND user_id = :user;
DELETE FROM kinmem_compacted_events WHERE assistant_id = :assistant AND user_id = :user;
DELETE FROM kinmem_batches          WHERE assistant_id = :assistant AND user_id = :user;
DELETE FROM kinmem_write_pauses     WHERE assistant_id = :assistant AND user_id = :user;
DELETE FROM kinmem_summaries        WHERE assistant_id = :assistant AND user_id = :user;
-- Then delete the user's messages, or keep them: rows with aggregate_id set are not summarized again.
COMMIT;
```

After this a new `QueryMemoryStores` returns None for the user. A handle that a running
process already holds raises `LookupError` on its next read: catch it, or create a new
`QueryMemoryStores` and the `ContextCompressor` that uses it (or restart) so that `for_user`
returns None again. If you create a new profile for the user instead, the held handle reads
the new profile on its next call: the new profile never gets the version of the deleted one,
so the handle does not keep the old data and a write prepared on the old profile is refused. Backups, provider-side logs and your own caches are outside the library.

Deleting single messages does not change the profile: facts already written from them stay,
citing IDs that no longer resolve. A queued batch whose message was deleted is read with that
row as None and cannot use it. The library has no call to remove one fact; edit the profile
JSON yourself (keeping the format) or delete and recreate the profile.

## Use your existing database

Kinmem is designed to sit inside the database your chat already uses. Steps 1–3 are in the
[PostgreSQL](schema/postgresql.sql) and [SQLite](schema/sqlite.sql) templates:

1. Add `memory_context_only`, `reply_to`, `aggregate_id` and `keywords` to your message table.
2. Add a summaries table, a queue table and a pause table for durable recovery (shapes above).
3. Give `SQLiteProfileStore` the same connection, or implement `ProfileStore` on the same
   database (Postgres: three tables, `UPDATE … WHERE version = ?` for the version check; start
   a new profile at a version no earlier profile of that user had, for example from a sequence).
4. Implement `ConversationLog` (and `SearchableLog` for `ContextAssembler`) over those
   tables. `finish_query_memory_batch` opens one
   transaction, checks the head, calls `publish` and deletes the batch: the profile write and
   the acknowledgment then commit or roll back together.

`examples/sqlite_chat.py` keeps its messages in `SQLiteConversationLog` because it has no
chat table of its own; an application that has one implements the protocols there and never
copies its history into `kinmem_messages`.

Back up the chat, summaries, queue and Kinmem tables together, and test upgrades on a copy:
the profile format is unversioned in this alpha.

[Reference](REFERENCE.md) · [Mechanism](MECHANISM.md) · [Security](../SECURITY.md) · [Back to Kinmem](../README.md)
