# Changelog

Kinmem is alpha software. Releases may break the API and the profile format;
every breaking change is listed here.

## Unreleased

### Added

- Schema templates for an existing chat database, `docs/schema/postgresql.sql` and
  `docs/schema/sqlite.sql`: the message columns, the summaries and queue tables and the
  `kinmem_*` tables. The SQLite template creates exactly the reference stores' tables.
- The documentation describes the reply context of `ContextAssembler` as the main path, the
  initial load, when the write path does work (on most calls it does nothing), where each part
  of memory is stored, and that a message must be stored before it is passed to the write path.
  `docs/BENCHMARK.md` keeps the chart only, without the whole-run input column.

- The initial load: `ProfileBootstrap(compressor, store).run(user_id)` builds a user's first
  profile from the whole conversation already in the log and stores it with `create_profile`,
  the way the benchmarked `ours` was seeded (moved from `benchmark/bench/systems/seed.py`, same
  prompts): the unsummarized backlog is summarized in pieces of up to 20 messages / 20,000
  characters without queueing writer batches, then facts, records and stories come from the
  user's own messages with `memory_backfill_discovery`, `_records` and `_tracks` calls
  (`SERVICE`). `plan(user_id)` counts the calls before any is made (`BootstrapPlan`, with
  `seconds(per_call)`); every received reply is kept in `progress` so an interrupted load
  continues without repeating a request. A step whose reply stays unusable after one retry
  stops the load with `RuntimeError` and stores no profile (the benchmark seed skipped it). `create_profile` is documented as storing only the
  given JSON. The profile is stored only when every user message is covered by a usable reply
  of every step: a reply of the wrong shape for its step (`{}`, or an item whose required field,
  such as `source_ids`, `facts` or `topics`, is missing or null; `bootstrap.REPLY_SHAPES`) is asked again and never
  kept in `progress`, a kept one is checked again when reused, and the history is read whole
  through the summaries, so a message with a file attachment keeps its text
  (`kinmem.text.authored_text`, shared with the profile writer).
- `ContextCompressor(..., events=)`: event `("memory.l1", "backlog")`.

- The reply context out of the box: `ContextAssembler(compressor).assemble(user_id, message)`
  returns what the benchmarked `ours` put before the reply model, now from the
  library instead of benchmark code: the recent window, the five newest summaries, a search of
  the user's own conversation and the memory block (`ReplyContext`). Kinmem runs the search
  itself: one `search_keywords` call (`SERVICE`, at most 256 tokens) picks the phrases, the log
  finds the messages through the new `SearchableLog` protocol (`get_l1_aggregates`,
  `search_messages`, `get_recent_messages`, `get_messages_before`, `save_message_keywords`),
  and `kinmem.search` ranks them. The phrases are picked from the message and the four
  messages stored before it (`get_messages_before`, by log id), so a message indexed later,
  after it moved into an older summary, gets the same model input as when it arrived. The reference SQLite log and the schema templates add an index on
  (`assistant_id`, `user_id`, `id`) for it, so the lookup reads four rows whatever the history length. Each user message's phrases are stored as its keyword index, which later searches
  match: at no extra call when the message is passed to `assemble` as its stored row, one
  `search_keywords` call per message given to `index_message`. `ContextSettings(summaries=5,
  recent_messages=60, index_keywords=True)` holds the measured defaults; `index_keywords=False`
  stores nothing and calls no model for it. `prepare_context` and `synthesize` are unchanged
  for applications that build their own context; `synthesize` without `raw_fragments` reads
  only the profile.
- `SQLiteConversationLog`, the reference `SearchableLog` on `sqlite3` (tables
  `kinmem_messages`, `kinmem_summaries`, `kinmem_batches`) for applications without a chat
  table of their own; each write is atomic with the default transaction control,
  `isolation_level=None` or `autocommit=True`, and joins a transaction the caller holds.
  `examples/sqlite_chat.py` and the benchmark host use it; an application
  with its own chat history implements the protocol on its tables and copies nothing.
- `benchmark/`: `ours`, `compressed` and the search baselines take their window, search
  phrases, ranking and framing from kinmem; `tests/test_ours_context.py` checks on the stub
  that `ours` gets byte for byte the context the harness assembled before (commit `995adad`).

- Documentation rewritten around the two calls an application makes. The README shows
  "remember after a turn" and "recall before a reply" with what goes in and what comes out.
  New `docs/REFERENCE.md` (every public name, the host protocols with their transaction
  rules, row formats, events and reason codes, every model call by `purpose`, a code map)
  and `docs/STORAGE.md` (what the host stores, what Kinmem stores, where personal data is,
  deleting one user's data). `docs/MECHANISM.md` has Mermaid diagrams of both paths and a
  table of limits. `docs/BENCHMARK.md` and its chart show one score per system, the mean of
  the English and Russian runs and both judges, with answer and whole-run token counts.
- `py.typed`, Python version classifiers and `Typing :: Typed`. The `Operating System ::
  POSIX` classifier is gone: the core has no OS-specific code since profiles moved to a
  database, and CI runs on Linux only.

- `benchmark/`: the dataset, the method and the harness behind `docs/BENCHMARK.md`. The
  conversation (1,396 messages) and its 80 probes in English and Russian with their digests
  and the record of the translation, `METHOD.md`, the harness `bench/`, `audit.py`, the
  harness's own tests, and the published English run of 22 December 2026 under
  `results/en-2026-12-22`. `ours` now runs on kinmem's public API and the reference profile
  store rather than on the original application, so the published numbers are a record of
  that run and not a result this harness reproduces. The directory is not part of the wheel
  and adds no dependency to the package.

- `kinmem.providers`, an optional package with direct DeepSeek, Gemini (native
  `generateContent`) and OpenRouter adapters. Install the `providers` extra (aiohttp);
  the core keeps no runtime dependencies and never imports it.
  `kinmem.providers.from_env()` reads `DEEPSEEK_API_KEY`, `GEMINI_API_KEY`,
  `OPENROUTER_API_KEY` and the `KINMEM_*_MODEL` overrides and returns a ready
  `ModelGateway`. Each model class has a fixed route: provider, model, reasoning
  level and a token reserve for reasoning (`MEASURED_ROUTES`, `OPENROUTER_ROUTES`).
  Failures, timeouts, refusals and safety stops become empty replies; a reply cut at
  the limit is returned as received; every call reports its finish reason and token
  usage as a `("kinmem.providers", "call")` event. CI runs the tests without and with
  the extra.

### Fixed

- `SQLiteConversationLog` and `SQLiteProfileStore` roll back their own transaction when `COMMIT`
  fails (for example `database is locked` while another connection reads). Before, the
  connection stayed inside the transaction: the next write returned success as a savepoint and
  was lost when the connection closed. Both stores share one transaction helper.
- `bench.run --resume` checks every `ours` snapshot against the current host's tables before it
  changes anything in the run, and refuses an old-format snapshot with a message to start the
  run again. Before, it began restoring and failed with `no such table: kinmem_messages`.

### Breaking

- `ContextAssembler.assemble`, `window` and `index_message` take only the new message, already
  stored in the log, and no `history`: the conversation before it is read from the log (the
  messages of the shown summaries and the unsummarized ones). A message without a valid
  `_memory_source`, with an id the log does not hold, or whose text differs from its row raises
  `TurnNotLogged` before any model call; a text string is no longer accepted. For the history
  the benchmark host passed, the context is the same byte for byte; a host that passed its
  whole conversation no longer gets messages under older, unshown summaries in `recent`.

- `compress_context_background(user_id, turn)`: store the finished turn (the user's message
  and the reply) in your log first, then pass only that turn. Older unsummarized turns are read
  from the log; a late answer is ordered after its question by `reply_to`. Passing the whole
  conversation still works. The parameter was renamed from `last_context_messages`.
- `compress_context_background` is no longer an `async def`: it checks the turn at the call and
  raises `TurnNotLogged` (a `ValueError`, new) for a message without a valid `_memory_source`,
  with an id the log does not hold, or whose text differs from its row; nothing is done then.
  It returns the work to await or to pass to `asyncio.create_task`; `await
  compressor.compress_context_background(...)` works as before. Earlier such a turn was
  skipped silently.
- `ConversationLog` has a new method `get_messages_by_ids(user_id, ids)` (summarized or not);
  `SQLiteConversationLog` implements it.
- A backlog (more than `max_pairs` exchanges to summarize at once: a long history without the
  initial load) is no longer sent in one unbounded `context_compression_l1` call whose writer
  batch the profile writer could read only in part: the background call summarizes the oldest
  turn-sized piece with a `backlog` event, and `prepare_context` does not summarize it on the
  reply path.
- `benchmark/bench/systems/seed.py` is removed; `ours` seeds with `ProfileBootstrap`.

- `examples/sqlite_chat.py` no longer defines its own `ChatLog`; use `SQLiteConversationLog`
  (`append(user_id, role, content, *, timestamp=...)`, tables prefixed `kinmem_`, retry time
  column `retry_at`). The benchmark host's database follows it, so checkpoint snapshots taken
  before this change cannot be resumed: `--resume` refuses them.

- `examples/chat_gateway.py` (an OpenAI SDK adapter that sent no reasoning level) is
  replaced by `examples/providers.py`, which runs the whole write and read cycle
  through `kinmem.providers`.

- Profiles live in a database instead of files. The host implements the new
  `ProfileStore` protocol (load a profile with its version, save it only if the
  version is unchanged, read archived topics), addressed by assistant and user ID.
  A write prepared on an old version is refused, so a running handle never overwrites a
  profile that moved on. `SQLiteProfileStore` starts each profile at a random 62-bit
  version, so a profile deleted and created again practically never restarts at a version
  a running handle still holds: the draw makes a repeat negligibly unlikely rather than
  impossible. `SQLiteProfileStore` is a reference on the standard library's `sqlite3` and needs
  SQLite 3.26 or later. The file backend is gone: profile and archive files, lock
  files, `fcntl`, atomic file replacement and the path registry with its file
  identity checks. Kinmem no longer needs a POSIX filesystem.
  - `QueryMemoryStores(gateway, user_store_paths=..., shared_store_path=...)` is now
    `QueryMemoryStores(gateway, store)`. Move each `profile.json` into the store
    (`SQLiteProfileStore.create_profile`) and the topics of `profile.archive.json`
    into it with `save_profile(..., topics=...)`.
  - `QueryMemorySynthesizer(store_path, gateway)` is now
    `QueryMemorySynthesizer(store, user_id, gateway)`.
  - `writer_for_user`, `enabled_for` and `has_any_store` are removed. Use
    `for_user(user_id)`, which returns None when the user has no usable profile.
  - The read-only shared profile (`shared_store_path`) is removed. It was a
    fallback that any account without its own profile could read, including one
    whose profile failed to load, and the documentation already advised against
    it. A profile now belongs to exactly one assistant and user.
- The batch queue keeps message IDs, not copies of messages.
  `next_query_memory_batch(user_id)` reads the `new` and `previous` rows from the
  log when it returns the head. `finish_query_memory_batch(user_id, batch, rows,
  publish)` returns False without writing when the head moved or its rows changed,
  and otherwise runs `publish` in the transaction that drops the batch. The
  `published_token` arguments are removed: the profile and the acknowledgment
  commit together, so a retry cannot repeat an edit. Profiles no longer get
  `last_l1_memory_batch`; an existing key is kept but unused.
- A profile write that loses to another writer (`ProfileConflict`) prepares the
  batch again on the fresh profile instead of counting a failure. Compaction and
  updates of one handle no longer overlap, and writes from other processes are
  caught by the version check.
- A batch that keeps failing is dropped by the library instead of being retried
  forever. After `MemorySettings.max_failures` counted failures (default 3) the
  head is acknowledged through `finish_query_memory_batch` with a `publish` that
  writes nothing, logged at WARNING and reported as `("memory.profile", "dropped")`
  with `batch_id`, `failures`, `reason` and `message_ids`. Hosts no longer own a
  terminal policy; they store `failures` and a retry time. Remove any parking or
  attempt limit of your own. A head that already has `max_failures` failures when
  it is taken, such as a batch left over from the old unbounded retries or one
  counted under a higher setting, is dropped before any model call with reason
  `failures_exhausted`.
  - A full profile (`profile_capacity`) and a failed eviction plan now count as
    failures, so a full profile no longer stops the queue. Its batches are dropped
    and their facts are lost from the profile until space is made.
  - Conflicts with another writer still never count. Three in a row within one
    call are now reported as a `deferred` event with reason `conflict`.
  - The `("memory.profile", "deferred")` event now accompanies every deferral and
    carries `batch_id`, `reason`, `failures` and `counted`. `limit_bytes` is gone.
  - Log lines and events carry machine reason codes instead of exception class
    names: the constants in `kinmem.contracts` (`empty_reply`, `unparsable`,
    `invalid_edit:<check>`, `archive_lookup_failed`, `archive_overlap`,
    `profile_capacity`, `eviction_plan_unavailable`, `profile_unavailable`,
    `unexpected_error`, `conflict`, `queue_changed`, and `failures_exhausted` for a
    head dropped on arrival). Old reasons with spaces
    (`profile capacity`, `eviction plan unavailable`) are gone.
  - `apply_edits` raises `kinmem.profile_updates.InvalidEdit` (a `ValueError`)
    whose `check` names the failed check, instead of free-text `ValueError`s. An
    unknown `correct_event` or `remove_event` target is now `unknown_event`
    instead of a `KeyError`.

- One configuration. The defaults are now the measured route, and the switches
  between routes are gone:
  - `ContextCompressor(deepseek_l1=...)` and
    `QueryMemorySynthesizer.update_from_compression(use_deepseek_flash=...)` are
    removed. L1 summaries and profile edits always use `WRITER`, with the profile
    first in the edit request, short row handles, no `json_schema` and budgets
    that include reasoning. Remove the argument from your calls.
  - The `L1_LEGACY` model class is removed, together with the `SERVICE` profile
    edit request that sent a JSON schema. Neither route was measured, and the
    host can already map `WRITER` to any model. Drop `L1_LEGACY` from your
    gateway's routing table.
  - `MemorySettings.raw_history_reader` is removed. Search hits are always read
    by `READER` with the long note prompt. The short `SERVICE` note is gone.
- `ContextSource._format_messages_with_timestamps` is removed from the protocol.
  `ContextCompressor.prepare_context` returns the visible messages from the
  host's `context_window` unchanged; format them in the host if needed.
- Archive titles no longer drop the names of frequent profile subjects. They omit
  only the optional top-level profile field `user_name`, which the host sets.
  Add `user_name` to existing profiles if you want the user's own name left out
  of titles.
- Records in the legacy `incremental_observations` section are no longer
  ignored. They load, count toward the size limit and reach the models like any
  other record. Remove them from profiles before upgrading.
