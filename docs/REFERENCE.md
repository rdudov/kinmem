# Reference

Every public name of `kinmem` and `kinmem.providers`, the protocols your application
implements, the formats of the rows you pass in, the events and reason codes, the model
calls, and a map of the code. Signatures are taken from the source; when this page and the
source disagree, the source is right and this page has a bug.

Code blocks on this page are **fragments**: they show signatures and shapes, not programs.
The runnable programs are [`examples/quickstart.py`](../examples/quickstart.py),
[`examples/sqlite_chat.py`](../examples/sqlite_chat.py) and
[`examples/providers.py`](../examples/providers.py).

- [Entry points](#entry-points): `ContextAssembler`, `QueryMemoryStores`, `QueryMemorySynthesizer`, `ContextCompressor`, `SQLiteConversationLog`, `SQLiteProfileStore`, `ProfileBootstrap`
- [Results](#results): `MemorySynthesisResult` and provenance
- [Models](#models): `ModelCall`, `ModelReply`, `ModelGateway`, model classes
- [Host protocols](#host-protocols): `ConversationLog`, `SearchableLog`, `BatchQueue`, `ProfileStore`, `ContextSource`
- [Settings](#settings): `MemorySettings`, `WindowSettings`, `ContextSettings`
- [Row formats](#row-formats): history items, `raw_fragments`, `recent_fragments`, queued rows, profile JSON
- [Exceptions](#exceptions)
- [Events, logs and reason codes](#events-logs-and-reason-codes)
- [Model calls by purpose](#model-calls-by-purpose)
- [`kinmem.providers`](#kinmemproviders)
- [Code map](#code-map)

## Entry points

### `ContextAssembler`

```python
ContextAssembler(compressor: ContextCompressor, *, settings: ContextSettings | None = None,
                 today: Callable[[], date] | None = None)
async assemble(user_id: str, message: dict) -> ReplyContext
async window(user_id: str, message: dict) -> tuple[list[dict], str]
async index_message(user_id: str, message: dict) -> None
```

The reply model's context, the same one the benchmark measured for Kinmem. The compressor's log must
implement [`SearchableLog`](#searchablelog). `message` is the [history item](#history-items) of
the user's new message, already stored in the log; a message that is not the row it names
raises `TurnNotLogged` before any model call. The conversation before it is read from the log:
the messages of the newest `ContextSettings.summaries` summaries, then the unsummarized ones
(`get_messages_without_aggregate`), up to `message`. `assemble`:

1. `window`: `compressor.prepare_context` over that conversation, with the newest
   `ContextSettings.summaries` summaries; messages those summaries cover leave the window.
2. One `search_keywords` call picks search phrases from `message` and the four messages stored
   before it (`get_messages_before`); `search_messages` finds the user's
   messages; Kinmem ranks them (`kinmem.search.rank_hits`: both roles, every match, rows shown
   whole in the window and `message` itself left out) and adds the `recent_messages` latest
   messages for the reader.
3. With a profile, `synthesize(message, user_id, raw_fragments=hits, recent_fragments=latest)`;
   without one, or when it returns no text, the first six hits as dated raw lines.
4. `ReplyContext.text` = the `(memory)` block, a blank line, the `(compressed context)` block of
   summaries; either is left out when empty.

With `index_keywords`, the phrases of step 2 are stored as that message's keyword index: the same
call with the same inputs `index_message` would make, so an answered turn costs no extra call. `index_message` indexes a user message you do not build a context for: one
`search_keywords` call, none when `index_keywords` is off or the message is not the user's.

```python
@dataclass(frozen=True)
class ReplyContext:
    text: str                                # memory block, then summaries; "" if neither
    recent: list[dict]                       # history items shown whole, oldest first
    summary: str                             # the shown summaries, oldest first
    memory: MemorySynthesisResult | None     # None without a profile
    hits: list[dict]                         # search hits, best first
    source_ids: tuple[int, ...]              # log IDs the memory block cites
```

### `QueryMemoryStores`

```python
QueryMemoryStores(gateway: ModelGateway, store: ProfileStore, **synthesizer_options)
QueryMemoryStores.for_user(user_id: str) -> QueryMemorySynthesizer | None
```

The profiles of one assistant. Create one per assistant and keep it for the life of the
process: it caches one handle per user.

- `synthesizer_options` are passed to every `QueryMemorySynthesizer`: `settings=`,
  `today=` and `events=` (see below).
- `for_user` returns the user's handle, or **None** when the user has no profile or the
  profile fails to load (the error is logged on `kinmem.synthesis`). It never returns
  another user's profile. `user_id` is converted with `str()`.

### `QueryMemorySynthesizer`

```python
QueryMemorySynthesizer(store: ProfileStore, user_id: str, gateway: ModelGateway, *,
                       settings: MemorySettings | None = None,
                       today: Callable[[], date] | None = None,
                       events: Callable[..., Any] | None = None)
```

One user's profile handle. Usually obtained from `QueryMemoryStores.for_user`. The
constructor loads the profile and raises when there is none or it is invalid (see
[Exceptions](#exceptions)). `today` supplies the date written into the selector prompt
(default `date.today`). `events` receives the [events](#events-logs-and-reason-codes).

Every method checks that `user_id` is the handle's own user and raises `PermissionError`
otherwise.

#### `synthesize` — read before a reply

```python
async synthesize(question: str, user_id: str,
                 raw_fragments: list[dict] | None = None,
                 recent_fragments: list[dict] | None = None) -> MemorySynthesisResult
```

| Input | Meaning |
| --- | --- |
| `question` | The user's current message. |
| `raw_fragments` | Search hits from this user's log, best first. [Format](#raw_fragments-and-recent_fragments). |
| `recent_fragments` | Optional recent rows the reader should also see. Same format. |

Returns a [`MemorySynthesisResult`](#memorysynthesisresult). Model calls, in order:
`memory_query_select` (always), `memory_archive_select` (only if the selector asked for
archive topics), `memory_raw_compact` (only if fragments were passed). Model failures do
not raise: they show up in `path` and `fallback_reason`. Errors of your `ProfileStore`
propagate. Within the context budget, the reader keeps core rows and admitted corrections
first, then includes selected records and story events that fit as whole rows. Only rows
actually shown contribute source spans. The library sets **no overall deadline**: wrap
the call, for example in `asyncio.timeout(...)`.

#### `update_from_compression` — write the profile from the queue

```python
async update_from_compression(user_id: str, database: ConversationLog) -> None
```

Runs the same recovery path as `drain_query_memory` for one head and keeps the original
`None` return. It uses per-call timeouts and has no aggregate drain deadline or call quota.
`ContextCompressor.compress_context_background` calls it after a turn. In a
healthy pass it can also run the existing best-effort maintenance compaction when the active
profile exceeds 90%. The log must belong to the same assistant and the handle to this user.

A structured `edit_record` reply can extend an existing event. Its target and sources must
copy unambiguous handles from the same request, and the complete text must start with the
original and add non-whitespace content. The ordinary limit is 500 characters total.
The event keeps its ID, date and correction status and gains the new source links. Use
`append_event` for a distinct event and `correct_event` for a correction. Only a
correction can satisfy a paired removal.

An oversized row requires a [verified writer reply](#modelgateway-protocol) with exact
references throughout the edit list. The complete rows must meet the existing reader
budgets and the plan must fit the current active profile without eviction and
re-preparation. An invalid edit rejects the whole plan before publication.

#### `drain_query_memory` and `query_memory_queue` — bounded recovery

```python
async drain_query_memory(user_id: str, database: BatchQueue, *, max_batches: int = 8,
                         max_calls: int = 24, max_seconds: float = 240) -> DrainResult
def query_memory_queue(user_id: str, database: BatchQueue) -> QueueState
```

| Result | Meaning |
| --- | --- |
| `outcomes` | Ordered `BatchOutcome` values: `written` (profile and acknowledgment committed together), `acknowledged` (valid empty edit list or no usable evidence), `dropped` (attempts exhausted), or `deferred`. Each includes batch ID, reason if any, counted failures and whether it wrote after recovering space in this pass. If your connection already has a transaction, its caller still owns the commit. |
| `calls` | Model calls started during the pass, across all stages, including compaction and re-preparation. |
| `stop` | `empty`, `no_ready`, `busy`, `deferred`, `no_progress`, `batch_limit`, `call_limit`, or `time_limit`. Cancellation propagates to the caller. |
| `queue` | `QueueState`: total `pending` when supported, `head_id`, `head_retry_at`, optional `pause`, and the earliest useful scheduled check `retry_at` in host epoch seconds. A contended call can have unknown status. |

When a limit stops preparation after a call has started for that head, the result has an
interrupted pause and a `deferred` outcome with reason `time_limit` or `call_limit`. A limit
between heads leaves the next head's schedule alone. When the caller cancels an attempt
after a call has started, the pause reason is `cancelled` and cancellation still propagates.
These interruptions leave the head's failure count unchanged.

Both methods check user and assistant ownership. An older queue supplies no count or
head deadline. Its profile-level recovery pause lives only on the current handle.
`SQLiteConversationLog` implements durable recovery. A host may pass `clock=` to
`QueryMemorySynthesizer` or `QueryMemoryStores` if its queue keeps time without exposing
`database.clock`; otherwise the synthesizer uses that clock or the system epoch clock.
`monotonic=` supplies elapsed time for the budget. Schedule calls as described in the
[integration guide](INTEGRATION.md#schedule-queue-recovery).

#### `compact_histories` — shorten long stories

```python
async compact_histories() -> dict
```

Replaces older events of long stories with dated period summaries (`memory_history_compaction`,
model class `STRONG`) until the profile is near 70% of its budget. The eight newest events of
each story stay as they are. Replaced events are kept in the store as compacted events. Never
raises (except on cancellation); returns counts only:

```python
{"status": "compacted" | "skipped" | "busy" | "nothing_to_compact" | "below_target"
           | "rejected" | "conflict" | "error:<ExceptionClass>",
 "compacted_tracks": int, "rejected_tracks": int, "events_before": int, "events_after": int,
 "bytes_before": int, "bytes_after": int, "archived_events": int, "llm_call_ids": list}
```

After a run that leaves the profile above 90%, the next automatic run waits 6 hours, doubling
up to 7 days.

#### Class constants

These limits are part of the mechanism, not settings. They are class attributes of
`QueryMemorySynthesizer`; [Mechanism: limits](MECHANISM.md#limits) explains each.

| Constant | Value |
| --- | --- |
| `MAX_ACTIVE_STORE_BYTES` | 180,000 |
| `MAX_ACTIVE_LOAD_BYTES` | 230,000 |
| `PROFILE_EVICTION_TRIGGER` | 0.8 |
| `HISTORY_COMPACTION_TRIGGER` / `HISTORY_COMPACTION_TARGET` | 0.9 / 0.7 |
| `MAX_CONTEXT_CHARS` | 6,500 |
| `MAX_RAW_HISTORY_CONTEXT_CHARS` | 2,000 |
| `MAX_QUERY_RECORDS` / `MAX_HISTORIES` / `MAX_EVENTS_PER_HISTORY` | 8 / 2 / 8 |
| `RAW_FALLBACK_LIMIT` | 6 |
| `FULL_RAW_MATCHES` | 20 |
| `PROFILE_WRITER_MAX_TOKENS` / `PROFILE_WRITER_TIMEOUT` | 12,000 / 120 s |
| `PROFILE_SELECTION_MAX_TOKENS` / `PROFILE_SELECTION_TIMEOUT` | 12,000 / 60 s |
| `HISTORY_COMPACTION_MAX_TOKENS` | 16,000 |
| `PROFILE_CONFLICT_ATTEMPTS` | 3 |

### `ContextCompressor`

```python
ContextCompressor(database_manager: ConversationLog, gateway: ModelGateway, assistant_id: str, *,
                  memory_stores: QueryMemoryStores | None = None,
                  window: WindowSettings | Callable[[], WindowSettings] | None = None,
                  events: Callable[..., Any] | None = None)
```

Keeps the recent window verbatim and turns older turns into L1 summaries. `assistant_id`
must equal `database_manager.assistant_id`: history items of another assistant have no
durable source and are never summarized. With
`memory_stores`, each summary also queues a profile batch and triggers the writer.
`window` may be a callable so the host can change its settings at run time. `events`
receives the `memory.l1` [events](#events-logs-and-reason-codes).

#### `compress_context_background` — after each turn

```python
compress_context_background(user_id: str, turn: list[dict]) -> Awaitable[None]
```

`turn` is the turn just finished: the user's message and the reply, oldest first, as the
assistant saw them, each a [history item](#history-items) **already stored in your log**, with
its `_memory_source`. The call checks the turn before it returns the work and raises
`TurnNotLogged` (a `ValueError`) for a message without a valid `_memory_source` of this user
and assistant (`reason="no_id"`, also a `search_only` hit), with an id
`get_messages_by_ids` does not return (`"no_row"`), or whose text, receipt SHA-256 and row
text do not agree (`"text_differs"`); `index` and `message_id` name the message. Then nothing
is summarized or marked and no model is called. Otherwise it returns the work: await it, or
run it with `asyncio.create_task`. Kinmem reads the older unsummarized turns from the log
(`get_messages_without_aggregate`), up to the newest id passed, and orders the rows as the
conversation went: a row answering an earlier question (`reply_to`) follows that question's
exchange. Rows already summarized (a repeated call) are skipped. Passing more of the
conversation than the turn is accepted.

If the unsummarized part no longer fits the window, its oldest whole exchanges (at least six
messages when there are that many, never the newest `min_pairs` exchanges) are summarized
with one `context_compression_l1` call and stored by `database_manager.save_l1_batch`. When
those would be more than `max_pairs` exchanges (a backlog: a long history and no initial
load, or many skipped calls), only the oldest piece that compression after each turn would
have made is summarized, with a `backlog` event; each later call takes the next one. Then, if
the user has a profile, `update_from_compression` runs once, whether or not a summary was
made. The returned work **never raises**: every exception is logged on `kinmem.l1` as
`Background compression failed`. Run it off the reply path (for example
`asyncio.create_task`).

#### `prepare_context` — before a reply, when the window lost a prefix

```python
async prepare_context(user_id: str, context_manager: ContextSource, current_message: str,
                      before_message: dict | None = None) -> tuple[list[dict], str]
```

Returns `context_manager.context_window(...)` unchanged: the visible messages and your
summary of older turns. If background compression has fallen behind so that the window would
skip messages that are neither visible nor summarized, it first summarizes them (one
`context_compression_l1` call) and reads the window again; not when they are more than
`max_pairs` exchanges or an initial load of that user is running (a `backlog` event; the
reply goes without them). Optional: a host that never lets
the window outrun compression does not need it.

### `SQLiteConversationLog`

```python
SQLiteConversationLog(connection: sqlite3.Connection, assistant_id: str, *, retry_seconds: float = 300,
                      clock: Callable[[], float] = time.time)
SQLiteConversationLog.append(user_id: str, role: str, content: str, *, timestamp: str | None = None,
                             memory_context_only: bool = False, reply_to: int | None = None) -> dict
```

The reference [`SearchableLog`](#searchablelog) for an application without a message store of
its own: tables `kinmem_messages`, `kinmem_summaries`, `kinmem_batches`, created if missing.
`append` stores a committed message and returns its [history item](#history-items). Every
write is atomic with the default transaction control, `isolation_level=None` or
`autocommit=True`: it commits or rolls back as a whole on its own, or joins the transaction
already open on the connection; `autocommit=False` is refused (`ValueError`). A write that fails
on its own, including at `COMMIT` (`database is locked`), is rolled back and raises, and the
connection holds no transaction afterwards. Search compares casefolded text in Python over the user's messages,
as the benchmark host did: exact for every script, linear in the history. An application with
its own chat table implements the protocol there instead of copying messages here.

### `SQLiteProfileStore`

```python
SQLiteProfileStore(connection: sqlite3.Connection, assistant_id: str)
SQLiteProfileStore.create_profile(user_id: str, profile: dict) -> None
```

The reference [`ProfileStore`](#profilestore) on the standard library's `sqlite3`. Creates its
three tables if missing ([schema](STORAGE.md#what-kinmem-stores)). Requires SQLite 3.26 or
later (`RuntimeError` otherwise) and refuses a connection opened with `autocommit=False`
(`ValueError`). A write joins the transaction already open on the connection; without one it
commits on its own, under the same rule as `SQLiteConversationLog`.

`create_profile` only stores the JSON it is given: it calls no model and reads no history.
For a user with a conversation already in the log use [`ProfileBootstrap`](#profilebootstrap),
which builds the profile from the whole history and calls `create_profile`.
`create_profile` stores a first profile at a random 62-bit version, so a profile deleted and
created again practically never restarts at a version a running handle still holds: the draw
makes a repeat negligibly unlikely rather than impossible. It is not part of the protocol: the
library never creates profiles, your application does. It never replaces an existing
profile (`sqlite3.IntegrityError`). See [the profile format](#profile-json).

### `ProfileBootstrap`

```python
ProfileBootstrap(compressor: ContextCompressor, store, *, settings: BootstrapSettings | None = None,
                 progress: dict | None = None, save_progress: Callable[[dict], None] | None = None)
plan(user_id: str) -> BootstrapPlan
async run(user_id: str) -> dict | None
```

The initial load: a user's first profile from the whole conversation already in the log, the
way the benchmark built Kinmem's first profile. The compressor's log must implement
[`SearchableLog`](#searchablelog); `store` needs `create_profile` and `load_profile`
(`SQLiteProfileStore`). `run` holds the user's compression lock: it summarizes the backlog in
pieces of up to 20 messages / 20,000 characters without queueing writer batches, builds the
profile from the user's own messages (`memory_backfill_discovery`, `memory_backfill_records`,
`memory_backfill_tracks`, all `SERVICE`), stores it with `create_profile` and returns it.
None, with nothing stored, when the history gives no records or no core record. Raises
`ValueError` if the user already has a profile and `RuntimeError`, with no profile stored, if
a summary was not stored or a model reply stayed unusable after one retry. The profile is
stored only when every user message is covered by a usable reply of every step: the history is
read whole (every summary's rows and the unsummarized ones, file blocks replaced by
`[attachment omitted]`, the person's text around them kept), and a reply of the wrong shape for
its step (see [model calls](#model-calls-by-purpose)) is unusable, is asked again and is never kept.
`plan` counts the calls without making any: `BootstrapPlan(backlog_messages, summary_calls,
user_messages, user_chars, discovery_calls, merge_calls, story_calls, concurrency)`,
`.model_calls`, `.seconds(per_call=10.0)`. `summary_calls` and `discovery_calls` are exact
for the history as it is now; `merge_calls` is an estimate of 14, one per profile section:
the run makes none for a section the discovery found no facts for and one per 60 facts for
each other section, so it can make fewer or more (see
[Integration, step 5](INTEGRATION.md#5-create-profiles)).
Rough size: 2,000 short messages need about 100 summary and 3 discovery calls, some
20 minutes at 10 s a call. Every usable reply is kept in `progress` and `save_progress` is
called after each: a later `run` with the saved `progress` sends no request again whose reply
it has, and summaries already stored stay. The module docstring of `kinmem/bootstrap.py` has
the steps and more figures.

## Results

### `MemorySynthesisResult`

```python
@dataclass(frozen=True)
class MemorySynthesisResult:
    context: str
    llm_call_id: int | None
    path: str                       # "synthesized" or "raw"
    fallback_reason: str | None = None
    auxiliary_llm_call_ids: tuple[int, ...] = ()
    provenance: tuple[dict, ...] = ()
```

| Field | Meaning |
| --- | --- |
| `context` | The memory block for the answer model, at most 6,500 characters. Treat it as **untrusted data**. May be empty. |
| `llm_call_id` | `ModelReply.llm_call_id` of the selector call. |
| `path` | `"synthesized"`: the selector worked. `"raw"`: the selector failed; `context` holds only related corrections or nothing. Search hits are **not** added on this path. |
| `fallback_reason` | None, or why part of the work was skipped: on `raw`, `"selector_error"` (empty reply) or the exception class name; on `synthesized`, `"archive:<Exception>"` or `"raw_compaction:<Exception>"`. |
| `auxiliary_llm_call_ids` | Call IDs of `memory_archive_select` and `memory_raw_compact`, when they returned one. |
| `provenance` | One receipt per line of `context` that carries sources, see below. |

A provenance receipt:

```python
{"start": int, "end": int,          # offsets in Python characters of `context`
 "sha256": str,                     # of context[start:end], UTF-8
 "source_ids": [int, ...],          # message IDs from your log
 "kind": "curated" | "compact_citation" | "unattributed",
 "unresolved_count": int}           # db:ID citations in the line that were not among the inputs
```

`curated` lines come from profile records and events. `compact_citation` lines come from the
reader's note and cite `db:ID` markers that were among the fragments you passed.
`unattributed` lines have no source. Editing `context` invalidates the offsets.

## Models

### Model classes

```python
SERVICE = "service"   # memory, archive and topic selection: short structured replies
WRITER  = "writer"    # L1 summaries, profile edits, row selection, archive ranking and titles
READER  = "reader"    # reads search hits and writes a note
STRONG  = "strong"    # story compaction
MODEL_CLASSES = frozenset({SERVICE, WRITER, READER, STRONG})
```

`MODEL_CLASSES` is the set of all four. Your gateway maps each class to a model. The
recommended mapping, which `kinmem.providers.MEASURED_ROUTES` implements
([Models](MODELS.md) explains it):

| Class | Recommended model | Reasoning |
| --- | --- | --- |
| `SERVICE` | Gemini `gemini-3.1-flash-lite` | minimal |
| `WRITER` | DeepSeek `deepseek-flash` | low |
| `READER` | Gemini `gemini-4-hydrogen` | low |
| `STRONG` | Gemini `gemini-4-neon` | low, plus 4,096 reserve tokens |

### `ModelCall`

```python
@dataclass(frozen=True)
class ModelCall:
    purpose: str                        # which step is calling, see the purpose table
    prompt: str                         # the user message
    model_class: str                    # one of MODEL_CLASSES
    max_tokens: int                     # output budget, reasoning included
    system_prompt: str | None = None
    temperature: float | None = None    # None: keep the provider's default
    user_id: str | None = None          # for your analytics and rate limits
    json_schema: dict | None = None     # ask for structured output if the provider supports it
    timeout: float | None = None        # seconds; the gateway enforces it
```

### `ModelReply`

```python
@dataclass(frozen=True)
class ModelReply:
    content: str
    llm_call_id: int | None = None      # your ID of the call, for analytics; optional
    failure: ModelFailure | None = None
    truncated: bool = False
    verified_profile_write: bool = False
```

### `ModelGateway` (protocol)

```python
class ModelGateway(Protocol):
    async def complete(self, call: ModelCall) -> ModelReply: ...
```

Rules for an implementation:

- Use `ModelFailure(reason, retry_after=None)` in an empty reply for confirmed dependency
  failures. `retry_after` is a delay in seconds. Use the `provider_*` reason codes below.
  Return an ordinary empty reply for refusals and unusable answers without a confirmed
  dependency failure. Propagate cancellation.
- Return the text cut at `max_tokens` with `truncated=True`. The profile writer rejects it.
- For an ordinary model reply, leave `verified_profile_write` false. A host may set it for
  a complete profile write result whose exact request and response it has verified and
  bound to the queued operation. When publishing, the host rechecks that binding in the
  same transaction that saves the profile and acknowledges the queue. The flag only
  lets Kinmem validate an oversized row against its profile and reader budgets. It does
  not grant permission to write or replace the host's verification.
- Respect `timeout` when it is set. `memory_profile_update` sets 120 s,
  `memory_profile_select` 60 s, the eviction calls 90 s; the others leave it to you.
- Send `json_schema` only if your provider supports it. The library parses every JSON reply
  itself, bare or inside one Markdown code fence.
- `ModelCall` has no reasoning-level field: set it per model class in the gateway.

## Host protocols

Your application implements these. [`examples/sqlite_chat.py`](../examples/sqlite_chat.py)
implements all of them on one SQLite database; [Storage](STORAGE.md) describes the tables.

### `ConversationLog`

```python
class ConversationLog(BatchQueue, Protocol):
    assistant_id: str
    def get_messages_without_aggregate(self, user_id: str) -> list[dict]: ...
    def get_messages_by_ids(self, user_id: str, ids: list[int]) -> list[dict]: ...
    def get_latest_l1_aggregate(self, user_id: str) -> dict | None: ...
    def get_messages_by_aggregate_id(self, aggregate_id: int) -> list[dict]: ...
    def save_l1_batch(self, user_id: str, content: str, new_messages: list[dict], latest, extend: bool, *,
                      update_memory: bool, previous_originals: list[dict]) -> int | None: ...
```

| Method | Must return or do |
| --- | --- |
| `assistant_id` | The assistant this log belongs to. Must equal the profile store's `assistant_id`. |
| `get_messages_without_aggregate(user_id)` | All of the user's [log rows](#log-rows) not yet covered by a summary, oldest first. |
| `get_messages_by_ids(user_id, ids)` | The user's [log rows](#log-rows) with these ids, summarized or not, in any order; leave out an id this user does not have. Used to check the turn passed to `compress_context_background`. |
| `get_latest_l1_aggregate(user_id)` | The newest summary as a dict with at least `id` and `messages_count`, or None. |
| `get_messages_by_aggregate_id(aggregate_id)` | The original rows of that summary, oldest first. Summary IDs must be globally unique. |
| `save_l1_batch(...)` | In **one transaction**: if `extend`, replace the content of summary `latest["id"]` and set its `messages_count` to `len(new_messages) + len(previous_originals)`, otherwise insert a new summary; mark every row of `new_messages` with that summary's ID; if `update_memory`, append a batch to the user's queue holding the IDs of `new_messages` and of `previous_originals`. **Roll back** if any of `new_messages` is already marked (another worker got there first). Return the summary ID, or a falsy value if nothing was stored. An exception is logged and the rows stay pending. |

`extend` is true when the previous summary and the new rows together have at most 20 messages;
the new summary then rewrites the previous one from all its originals. Otherwise one new
summary covers all the new rows, however many the pass selected.

### `SearchableLog`

```python
class SearchableLog(ConversationLog, Protocol):
    def get_l1_aggregates(self, user_id: str, limit: int) -> list[dict]: ...      # newest first: id, content
    def search_messages(self, user_id: str, terms: list[str]) -> list[dict]: ...  # rows + keywords
    def get_recent_messages(self, user_id: str, limit: int) -> list[dict]: ...    # newest first
    def get_messages_before(self, user_id: str, message_id: int, limit: int) -> list[dict]: ...  # smaller id, newest first
    def save_message_keywords(self, user_id: str, message_id: int, keywords: str) -> None: ...
```

Needed only for `ContextAssembler`. `search_messages` returns every message of the user whose
`content` or stored `keywords` contains one of the casefolded `terms` (compare casefolded
text); more rows are allowed, Kinmem checks each phrase itself. Rows are [log rows](#log-rows)
plus `keywords`. Messages holding a persisted file block may be left out of search and of
`get_recent_messages`; Kinmem drops them anyway. `get_messages_before` returns the user's
`limit` messages stored before `message_id` (smaller `id`), summarized or not, newest first:
the search phrases of a message are picked from them, so a message indexed later, from an old
summary, gets the same model input as when it arrived. Serve it from an index on
(`assistant_id`, `user_id`, `id`), so it reads `limit` rows, not the user's whole history
(the schema templates and the reference log create one).

### `BatchQueue`

```python
class BatchQueue(Protocol):
    def next_query_memory_batch(self, user_id: str) -> tuple[dict, dict] | None: ...
    def defer_query_memory_batch(self, user_id: str, token: str, *, count_failure: bool = True) -> None: ...
    def finish_query_memory_batch(self, user_id: str, batch: dict, rows: dict,
                                  publish: Callable[[], None]) -> bool: ...
```

A per-user, strictly **FIFO** queue of batches. A batch stores message IDs, never copies of
messages.

| Method | Must return or do |
| --- | --- |
| `next_query_memory_batch(user_id)` | If the oldest batch is ready (not deferred), return `(batch, rows)`: `batch` has `id`, a stable unique `token` and its counted `failures`; `rows` is `{"new": [...], "previous": [...]}` with [queued rows](#queued-rows) read from the log **now**, in queued order, `None` for a deleted message. Return None if the queue is empty or its head is deferred. Never return a batch behind the head. |
| `defer_query_memory_batch(user_id, token, count_failure=...)` | Make the head not ready until your retry time; add 1 to its `failures` if `count_failure`. Store nothing else: the library keeps the reasons. |
| `finish_query_memory_batch(user_id, batch, rows, publish)` | In **one transaction**: check that `batch` is still the head and that reading its rows again gives exactly `rows`; if not, write nothing and return False. Otherwise call `publish()` (it writes the profile through the `ProfileStore` on the same connection), delete the batch, commit, return True. If `publish` raises, roll back and let the exception propagate. |

The library calls `finish_query_memory_batch` with a `publish` that writes nothing to **drop**
a batch. You never delete batches yourself and need no attempt limit of your own.

### `RecoveryQueue`

`RecoveryQueue` extends `BatchQueue`, which old host implementations can keep using.
`query_memory_queue(user_id)` returns one coherent `QueueState` without loading message text.
`transition_query_memory_batch(user_id, queued, *, expected_pause, pause, count_failure=False,
drop=False, check=None)` atomically compares the previous pause, full head snapshot and
source rows. Execute `check`, if supplied, inside the transaction before changing state.
Apply the requested defer or unwritten acknowledgment, and replace the old pause in the same
transaction. When `queued` is None, compare and update only the pause. A successful
`finish_query_memory_batch` clears the pause with the acknowledgment. Return False
on stale state so a superseded attempt changes nothing. Follow the reference SQLite
implementation or keep compatible semantics on your own database.

`RecoveryPause` is keyed by assistant and user. It carries a kind (`service`, `capacity` or
`host`), reason, next check time, start time, check count and optional capacity measurements.
It carries no message or provider response text. A host can raise `ProfileWriteRefused`
while publishing to roll back and enter a `host_write_refused` pause without consuming an attempt.

### `ProfileStore`

```python
class ProfileStore(Protocol):
    assistant_id: str
    def load_profile(self, user_id: str) -> tuple[dict, int] | None: ...
    def save_profile(self, user_id: str, profile: dict, version: int, *,
                     topics: dict[str, dict] | None = None, compacted: list[dict] | None = None) -> None: ...
    def load_topics(self, user_id: str, topic_ids: list[str]) -> dict[str, dict]: ...
```

Profiles of one assistant, keyed by (`assistant_id`, `user_id`).

| Method | Must return or do |
| --- | --- |
| `load_profile(user_id)` | `(profile, version)` or None if the user has no profile. The version changes on every write and is never given to the same user twice, also after the profile is deleted and created again: the library reuses a loaded profile while the version is unchanged and checks writes against it. |
| `save_profile(user_id, profile, version, topics=, compacted=)` | Only if the stored version is still `version`: replace the profile, give it a new version, add each archive topic (`topic_id -> topic`), append each `compacted` entry, all in one write. Otherwise raise `ProfileConflict` and write nothing. A topic ID that already holds a **different** topic raises `ValueError`; the same topic again is a no-op. If a transaction is open on the connection, join it; otherwise be atomic on your own. |
| `load_topics(user_id, topic_ids)` | The user's archived topics with these IDs; leave out missing ones. |

Use the connection of your log and queue, so that `publish` inside
`finish_query_memory_batch` writes the profile in the same transaction that acknowledges the
batch.

### `ContextSource`

```python
class ContextSource(Protocol):
    def get_conversation_history(self, user_id: str, *, before_message: dict | None = None) -> list[dict]: ...
    def context_window(self, user_id: str, current_message: str,
                       history: list[dict]) -> tuple[list[dict], str]: ...
```

Needed only for `ContextCompressor.prepare_context`. `get_conversation_history` returns the
committed [history items](#history-items), oldest first, optionally those before
`before_message`. `context_window` returns the messages the answer model will see and your
summary text of older turns.

## Settings

```python
@dataclass(frozen=True)
class MemorySettings:
    raw_history_input_tokens: int = 100_000   # budget of the reader's input, estimated from UTF-8 bytes / 3
    profile_row_selection: bool = False        # True: memory_profile_select narrows the profile the writer sees
    max_failures: int = 3                      # the failure that reaches this count drops the batch

@dataclass(frozen=True)
class WindowSettings:
    min_pairs: int = 8          # exchanges always kept verbatim
    max_pairs: int = 15         # exchanges kept at most
    max_chars: int = 20_000     # soft character budget of the window
```

```python
@dataclass(frozen=True)
class ContextSettings:
    summaries: int = 5              # newest summaries above the recent window
    recent_messages: int = 60       # latest messages the reader gets beside the hits
    index_keywords: bool = True     # store each user message's search phrases as its keyword index
```

Pass `ContextSettings` as `ContextAssembler(compressor, settings=ContextSettings(...))`.
Pass `MemorySettings` as `QueryMemoryStores(gateway, store, settings=MemorySettings(...))`,
`WindowSettings` as `ContextCompressor(..., window=WindowSettings(...))`. The defaults are the
measured configuration. `raw_history_input_tokens` has a floor of 1,000. An exchange is one
user message and the assistant messages that follow it.

## Row formats

### History items

What you pass to `compress_context_background` (the turn) and to `ContextAssembler` (the new
message), and return from `ContextSource.get_conversation_history`:

```python
{"role": "user" | "assistant", "content": str,
 "_memory_source": {"id": int,                 # the row ID in your log
                    "user_id": str, "assistant_id": str,
                    "sha256": str,             # hex SHA-256 of `content` encoded as UTF-8
                    "search_only": bool}}      # optional; True: this item cannot anchor compression
```

An item whose `_memory_source` is missing, belongs to another user or assistant, has a
different hash or is `search_only` is treated as having no durable source: in the turn
passed to `compress_context_background` that raises `TurnNotLogged`, in a history from
`get_conversation_history` the item cannot anchor compression. Other keys are ignored.

### Log rows

What `get_messages_without_aggregate` and `get_messages_by_aggregate_id` return:

```python
{"id": int, "timestamp": str,   # ISO 8601
 "role": "user" | "assistant", "content": str,
 "memory_context_only": bool,   # optional; True: forwarded or unattributed text, never evidence
 "reply_to": int | None}        # optional; the question an answer replies to: orders a late answer
```

### Queued rows

What `next_query_memory_batch` returns in `rows["new"]` and `rows["previous"]`: log rows with
all of `id`, `timestamp`, `role`, `content`, `memory_context_only` and `reply_to` (the ID of
the message this one replies to, or None). Only `new` rows written by the user, not
`memory_context_only`, dated and short enough (16,000 UTF-8 bytes) can support an edit.

### `raw_fragments` and `recent_fragments`

```python
{"id": int,                      # positive integer row ID
 "timestamp": str, "role": str, "content": str,
 "full_content": str,            # optional; used instead of content for the 20 best-ranked hits
 "memory_context_only": bool}    # optional; the reader then sees context_only: true
```

Only rows the authenticated user may read. Pass `raw_fragments` best first. If a row appears
in both lists it is shown once; a `memory_context_only` flag on either copy is kept. Remove
sensitive attachments and inline binary data before passing rows. The reader's input is cut
to `raw_history_input_tokens`: recent rows first, then hits by rank.

### Profile JSON

What `create_profile` stores and `load_profile` returns. The library adds and maintains the
fields marked *library*.

```json
{
  "user_name": "Sam",
  "core_ids": ["intro"],
  "records": [
    {"id": "intro", "subject": "User", "field": "Introduction", "value": "Please call me Sam.",
     "status": "current", "dates": ["2026-03-04"], "source_ids": ["db:1"]}
  ],
  "tracks": [
    {"id": "t01", "title": "Moving to Porto", "state": "active",
     "timeline": [{"id": "t01-e001", "date": "2026-04-02", "event": "Plans to move in June.",
                   "source_ids": ["db:7"]}]}
  ]
}
```

| Field | Meaning |
| --- | --- |
| `user_name` | Optional. The name your account holds for the user; archive titles leave it out. |
| `core_ids` | IDs of records always shown to the selector; the first six that exist are used. At least one is required. |
| `records[]` | Cards: `id`, `subject`, `field`, `value`, `status` (`current` or `historical`), `dates`, `source_ids` (`"db:<id>"`). The writer also sets `corrected_on`, `superseded_by` and `section`. |
| `tracks[]` | Stories: `id`, `title`, `state`, optional `aliases`, and `timeline` events with `id`, `date`, `event`, `source_ids`, optional `corrected_on`. |
| `row_handles` | *library*: short handles the writer uses instead of IDs. |
| `archive_topics` | *library*: the archive index, `[{"id", "title", "dates"}]`. |

The profile is loaded only if it has at least one record and one existing core ID and its
active part is below 230,000 bytes. A record with missing dates or sources still loads but
can make every read fall back to `raw`; check them before you store a profile. The format is unversioned in this alpha.

## Exceptions

| Exception | Raised by | When |
| --- | --- | --- |
| `PermissionError` | `synthesize`, `update_from_compression` | `user_id` is not the handle's user, or the log belongs to another assistant. |
| `ProfileConflict` | your `ProfileStore.save_profile` | The version changed. The library catches it and prepares the batch again. |
| `ValueError`, `LookupError` | `QueryMemorySynthesizer(...)`, `synthesize` | No profile, or the profile is invalid (no records or core IDs, too large). `QueryMemoryStores.for_user` turns these into None. |
| `ProfileCapacityError` (a `ValueError`) | internal | An update does not fit the active profile. Caught; reported as reason `profile_capacity`. Exported so the name is stable. |
| `EvictionPlanUnavailable` (a `ProfileCapacityError`) | internal | Space was needed and the eviction plan failed. Caught; reported as `eviction_plan_unavailable`. |
| `kinmem.profile_updates.InvalidEdit` (a `ValueError`) | internal | An edit failed a validation check; `check` names it. Caught; reported as `invalid_edit:<check>`. |
| `RuntimeError`, `ValueError` | `SQLiteProfileStore(...)` | SQLite older than 3.26, or a connection with `autocommit=False`. |
| `TurnNotLogged` (a `ValueError`) | `compress_context_background` | A passed message is not the row of your log it names: `reason` `no_id`, `no_row` or `text_differs`; `index`, `message_id`. Raised at the call; nothing was done. |
| any | your protocols | Errors of your log, queue and store propagate, except inside the work `compress_context_background` returns, which logs them. |

## Events, logs and reason codes

Pass a callable as `events=` to `QueryMemoryStores` (or `QueryMemorySynthesizer`),
`ContextCompressor` and `kinmem.providers.from_env`. It is called as `events(component, event, **fields)`. Events
never carry message text.

**Your callback must not raise.** Only some call sites guard it:

| Event | If your callback raises |
| --- | --- |
| `memory.profile`, `memory.l1`, `kinmem.providers` | Logged and ignored. |
| `memory.eviction` | The eviction plan counts as failed: the update proceeds only if it still fits, otherwise the attempt fails with `eviction_plan_unavailable` (a counted failure). |
| `memory.raw_input` | The `memory_raw_compact` call is skipped; `synthesize` returns curated memory only, with `fallback_reason` `"raw_compaction:<Exception>"`. |
| `memory.synthesis` | The exception propagates out of `synthesize`. |

Catch and log inside the callback if your sink can fail.

| `(component, event)` | Fields | When |
| --- | --- | --- |
| `("memory.profile", "deferred")` | `batch_id`, `reason`, `failures`, `counted` | A batch is put back for a later retry. `failures` is the count after this attempt. |
| `("memory.profile", "dropped")` | `batch_id`, `reason`, `failures`, `message_ids` | A batch is acknowledged without writing; its facts are lost from the profile. `message_ids` are the IDs of its `new` rows. |
| `("memory.profile", "paused")` | `reason`, `retry_at`, `checks`, `prolonged` | A durable or current-handle pause starts or is rechecked. `prolonged` is true from one hour. |
| `("memory.eviction", "planned")` | `eviction_blocks`, `eviction_order`, `eviction_order_by_code`, `eviction_titles`, `eviction_shown`, `eviction_planned`, `eviction_titled_by_model`, `eviction_titled_by_code` | Archive moves were planned; `eviction_order` and `eviction_titles` are `"model"` or `"code"` (fallback). |
| `("memory.raw_input", "prepared")` | `memory_source_ids`, `memory_context_sha256`, `fragment_count`, `text_length` | Before the reader call: which rows it will see. |
| `("memory.synthesis", "prepared")` | `memory_path`, `memory_fallback_reason`, `memory_context_sha256`, `memory_source_ids`, `memory_provenance`, `text_length` | A synthesized read finished (not emitted on the `raw` path). |
| `("memory.l1", "backlog")` | `pending`, `compressing` | More unsummarized messages than one call should take: `compressing` of the `pending` oldest are summarized now (0 on the reply path). Run `ProfileBootstrap` for a user with a long history. |
| `("kinmem.providers", "call")` | `provider`, `model`, `reasoning`, `purpose`, `model_class`, `user_id`, `outcome`, `max_tokens`, `finish_reason`, `refused`, `usage`, `latency_ms`, and on failure `error`, `http_status`, `reason` | Every provider call. `outcome`: `ok`, `empty`, `truncated`, `reasoning_exhausted`, `refused`, `failed`. |

**Reason codes** used by the profile outcomes and logs:

| Code | Counted | Meaning |
| --- | --- | --- |
| `empty_reply` | yes | The writer returned nothing, with no confirmed service failure. |
| `unparsable` | yes | The writer's reply is truncated or is not one complete JSON object with unique keys. |
| `invalid_edit:<check>` | yes | An edit failed validation; `<check>` is one of `kinmem.profile_updates.INVALID_EDIT_CHECKS`. |
| `archive_lookup_failed` | yes | The archive lookup reply was unusable, or the topics could not be read. |
| `archive_overlap` | yes | A restored archive topic repeats rows of the active profile. |
| `profile_capacity` | yes | The update does not fit the active profile after eligible capacity preparation. |
| `eviction_plan_unavailable` | yes | Space was needed and the eviction plan failed. |
| `profile_unavailable` | yes | The stored profile could not be loaded. |
| `unexpected_error` | yes | Any other exception; its class name is logged. |
| `conflict` | no | Another writer changed the profile; after three in a row within one call the batch is deferred, still without counting a failure (`counted` false). |
| `queue_changed` | no | The head was acknowledged elsewhere or a source message changed. |
| `provider_timeout`, `provider_network`, `provider_rate_limit`, `provider_unavailable` | no | A confirmed service interruption. The retry delay grows from one to fifteen minutes and respects a longer Retry-After. |
| `provider_auth`, `provider_billing`, `provider_config` | no | Service credentials, billing or configuration need attention. The retry delay grows from thirty minutes to two hours. |
| `time_limit`, `call_limit`, `cancelled` | no | Preparation stopped after a call started for the current batch. Retry backoff grows from five minutes to an hour. |
| `host_write_refused` | no | The host refused publication inside its transaction. The retry delay grows from five minutes to an hour. |
| `failures_exhausted` | — | Only in `dropped`: the head already had `max_failures` failures when it was taken (for example after the setting was lowered). |

The attempt whose counted failure brings `failures` to `max_failures` drops the batch at once,
with that failure's reason: with the default 3, two `deferred` events are followed by one
`dropped`.

**Logs.** Loggers `kinmem.synthesis` (batch failures and drops at WARNING, compaction
results, read fallbacks; for example `Query-memory batch 42 deferred, failure 1 of 3:
empty_reply` and `Query-memory batch 42 dropped after 3 failures: unparsable; messages [7, 9]`), `kinmem.l1` (summaries), `kinmem.window` (DEBUG) and
`kinmem.providers` (every call's finish reason). Log lines carry IDs, never message text.

## Model calls by purpose

Every `ModelCall` the library makes. `purpose` is stable: route or meter by it if you need
more than the model class. "JSON" replies may be bare or inside one Markdown code fence.

| `purpose` | Class | Stage | Called from | `max_tokens` | Schema sent | Expected reply |
| --- | --- | --- | --- | ---: | --- | --- |
| `context_compression_l1` | `WRITER` | write: summarize old turns | `l1.ContextCompressor` | 6,096 | no | Plain text summary. Empty: nothing is stored, the rows stay pending. |
| `memory_archive_lookup` | `SERVICE` | write: before an edit, if the profile has an archive | `profile_eviction.lookup_topics` | 500 | no | `{"archive_topic_ids": [...]}`, at most 2. Unusable: counted failure `archive_lookup_failed`. |
| `memory_profile_select` | `WRITER` | write: optional, `profile_row_selection=True` | `synthesis._select_profile_rows` | 12,000 | no | `{"rows": ["R12", "T3"]}`. Unusable: keyword fallback. |
| `memory_profile_update` | `WRITER` | write: the profile edit | `synthesis._prepare_profile_update`, `profile_updates` | 12,000 | no | `{"edits": [...]}`, at most 24 edits. Empty or invalid: counted failure. |
| `memory_profile_eviction` | `WRITER` | write: profile above 80% | `profile_eviction.plan_eviction` | 12,000 | no | `{"order": ["b01", ...]}`. Unusable: oldest first. |
| `memory_profile_eviction_titles` | `WRITER` | write: name the moved blocks | `profile_eviction.plan_eviction` | 10,000 | no | `{"titles": [{"block": "b01", "title": "..."}]}`. Unusable: technical titles. |
| `memory_history_compaction` | `STRONG` | write: stories above 90% | `synthesis._compact_track` | 16,000 | no | `{"summaries": [{"chunk": 1, "text": "..."}]}`, one per chunk. Invalid: that story stays. |
| `memory_query_select` | `SERVICE` | read: choose records and events | `synthesis.synthesize` | 1,800 | yes | `{"record_ids": [...], "histories": [{"track_id": "t01", "event_ids": [...]}], "archive_topic_ids": [...]}` (the last only when the profile has an archive). Unusable: `path="raw"`. |
| `memory_archive_select` | `SERVICE` | read: rows from requested archive topics | `synthesis._select_archived` | 1,800 | yes | `{"record_ids": [...], "histories": [...]}`. Failure: `fallback_reason="archive:..."`. |
| `memory_raw_compact` | `READER` | read: a note from search hits | `synthesis.synthesize` | 5,096 | no | A short plain-text note citing `db:<id>`. Empty: `fallback_reason="raw_compaction:..."`. |
| `memory_backfill_discovery` | `SERVICE` | initial load: facts and events from ≤40,000 characters of user messages | `bootstrap.ProfileBootstrap.run` | 6,000 | no | `{"facts": [{"section", "value", "date", "source_ids": [...]}], "events": [{"topic", "event", "date", "source_ids": [...]}]}`; these item fields are required, not null (`bootstrap.REPLY_SHAPES`). Any other shape, `{}` included, is unusable: asked once more, then the load stops (`RuntimeError`); empty lists are valid. |
| `memory_backfill_records` | `SERVICE` | initial load: merge one section's facts into records | `bootstrap.ProfileBootstrap.run` | 4,000 | no | `{"records": [{"value", "facts": [0, 3]}]}`; these item fields are required, not null (`bootstrap.REPLY_SHAPES`). Any other shape, `{}` included, is unusable: asked once more, then the load stops (`RuntimeError`); empty lists are valid. |
| `memory_backfill_tracks` | `SERVICE` | initial load: cluster event topics into stories | `bootstrap.ProfileBootstrap.run` | 4,000 | no | `{"tracks": [{"topics": ["..."]}]}`; `topics` is required, not null; `aliases`, if given, a list (`bootstrap.REPLY_SHAPES`). Any other shape, `{}` included, is unusable: asked once more, then the load stops (`RuntimeError`); empty lists are valid. |
| `search_keywords` | `SERVICE` | reply context: search phrases, and the keyword index of a user message | `search.search_phrases` (`ContextAssembler.assemble`, `index_message`) | 256 | yes | `{"main_topic": "...", "keywords": [...], "keywords_alt": [...]}`. Unusable: no search, an empty index. |

The scripted gateways in [`examples/quickstart.py`](../examples/quickstart.py) and
[`examples/sqlite_chat.py`](../examples/sqlite_chat.py) answer `memory_query_select`,
`memory_raw_compact`, `context_compression_l1` and `memory_profile_update` with replies of
exactly these shapes.

## `kinmem.providers`

Optional: `python -m pip install ".[providers]"` in a source checkout (adds `aiohttp`). The core never imports it.

```python
from kinmem.providers import from_env

from_env(environ: Mapping[str, str] | None = None, *, routes: Mapping[str, Route] | None = None,
         session: aiohttp.ClientSession | None = None, default_timeout: float = 180.0,
         events=no_events) -> ProviderGateway
```

Builds a ready `ModelGateway`. It is the **only** code in the package that reads environment
variables (from `os.environ` unless `environ` is given):

| Variable | Effect |
| --- | --- |
| `DEEPSEEK_API_KEY` + `GEMINI_API_KEY` | Both set: `MEASURED_ROUTES` (direct). |
| `OPENROUTER_API_KEY` | Otherwise: `OPENROUTER_ROUTES`. |
| `KINMEM_SERVICE_MODEL`, `KINMEM_WRITER_MODEL`, `KINMEM_READER_MODEL`, `KINMEM_STRONG_MODEL` | Replace the model of one class, keeping its provider, reasoning level and reserve. |

Raises `ValueError` naming the missing key. With `routes=` your own table is used and only the
keys of its providers are required. With `session=` all calls share your `aiohttp.ClientSession`
(it is never closed here); without it each call opens its own.

| Name | What it is |
| --- | --- |
| `Route(provider, model, reasoning=None, reserve_tokens=0)` | Where one model class goes. `reasoning` is the provider's level (`"minimal"`, `"low"`, …, `"none"`); None leaves the provider default. `reserve_tokens` is added to `max_tokens` for reasoning. |
| `MEASURED_ROUTES`, `OPENROUTER_ROUTES` | The two presets, `{model_class: Route}`. Listed in [Models](MODELS.md). |
| `ProviderGateway(routes, adapters)` | `ModelGateway` that sends each call to its class's route. Needs a route for every class and an adapter for every provider. |
| `ADAPTERS` | `{"deepseek": DeepSeek, "gemini": Gemini, "openrouter": OpenRouter}`. |
| `Adapter(api_key, *, base_url=None, session=None, default_timeout=180.0, events=no_events)` | Base class: one POST per call; `complete(call, route) -> ModelReply`. Confirmed outages include `ModelFailure`. Refusals and other unusable answers still return empty text; cut replies carry `truncated=True`. |
| `DeepSeek`, `Gemini`, `OpenRouter` | The three adapters. DeepSeek: Chat Completions, `reasoning_effort`, no schema sent. Gemini: native `generateContent`, `thinkingConfig.thinkingLevel`, schema as `responseJsonSchema`. OpenRouter: Chat Completions, `reasoning.effort`, `provider.require_parameters` and no fallbacks, schema as non-strict `json_schema`. |
| `Answer(text, finish_reason, usage, refused=None, error_status=None)` | What an adapter's `parse` returns, before it becomes a `ModelReply`. For writing an adapter. |
| `DEFAULT_TIMEOUT` | 180.0 seconds, used when a call has no `timeout`. |

## Code map

`src/kinmem/`:

| Module | Responsibility | Main names |
| --- | --- | --- |
| `contracts.py` | Everything the host provides or receives: model classes, `ModelCall`/`ModelReply`, the protocols, settings, reason codes. Reads no environment. | `ModelGateway`, `ConversationLog`, `BatchQueue`, `ProfileStore`, `ContextSource`, `MemorySettings`, `WindowSettings` |
| `l1.py` | Write, step 1: read the unsummarized turns, choose the old prefix (a backlog piece by piece), summarize it, store the summary and queue the batch; trigger the writer. | `ContextCompressor.compress_context_background`, `prepare_context`, `_pending_snapshot`, `_find_messages_to_compress`, `backlog_chunk`, `_create_level1_aggregate` |
| `window.py` | Which exchanges stay verbatim; the durable source of a history item. | `filter_history_by_limits`, `source_id` |
| `compression_prompts.py` | The L1 summary prompt. | `LEVEL1_COMPRESS_SYSTEM_PROMPT` |
| `synthesis.py` | The profile handle. Write, step 2: take the head batch, prepare and publish the edit, count failures and drop. Compaction. Read: selection, archive, reader note, rendering with provenance. | `QueryMemoryStores`, `QueryMemorySynthesizer.update_from_compression`, `drain_query_memory`, `_process_batch`, `_prepare_profile_update`, `compact_histories`, `synthesize`, `_render`, `_raw_history_payload` |
| `profile_updates.py` | The writer's prompt, what it sees, and validation of its edits. | `UPDATE_PROMPT`, `update_input`, `profile_for_update`, `apply_edits`, `InvalidEdit`, `INVALID_EDIT_CHECKS` |
| `profile_rows.py` | Short handles for rows in writer requests; optional row selection with a keyword fallback. | `ProfileHandles`, `SELECTION_PROMPT`, `selection_input`, `parse_selection`, `keyword_rows` |
| `profile_handle_words.txt` | Blocklist for generated handles: real words, including offensive ones on purpose, that a handle must not spell. Built from the BSD word lists (Webster's Second International, 1934) and hand-added transliterations; the comment above `_WORDS` in `profile_rows.py` has the sources and the rebuild. | read by `profile_rows` |
| `recovery.py` | Per-pass results, counted model calls and backoff intervals. | `BatchOutcome`, `DrainResult` |
| `profile_eviction.py` | Moving old rows into archive topics when the profile passes 80%; archive lookup before an edit. | `plan_eviction`, `lookup_topics`, `topic_id` |
| `provenance.py` | Receipts for spans of the returned context. | `source_span`, `compact_spans`, `memory_diagnostics` |
| `text.py` | Parsing JSON replies, file-block and memory markers, redacting inline images. | `parse_write_reply`, `PERSISTED_FILE_BLOCK` |
| `assembly.py` | The reply context: window with summaries, search, memory block, raw fallback. | `ContextAssembler`, `ReplyContext`, `memory_section`, `summary_section` |
| `search.py` | Search phrases from a model, literal ranking and excerpts, the raw fallback lines. | `search_phrases`, `rank_hits`, `format_hits`, `keyword_index` |
| `sqlite_log.py` | The reference conversation log with search. | `SQLiteConversationLog` |
| `sqlite_store.py` | The reference profile store. | `SQLiteProfileStore` |
| `bootstrap.py` | The initial load: backlog summaries, then a first profile from the user's messages. | `ProfileBootstrap`, `BootstrapPlan`, `BootstrapSettings` |
| `providers/adapter.py` | The shared request path of the adapters. | `Adapter`, `Route`, `Answer` |
| `providers/deepseek.py`, `gemini.py`, `openrouter.py` | One provider each: request body and response parsing. | `DeepSeek`, `Gemini`, `OpenRouter` |
| `providers/gateway.py` | Class → route, the presets, the one reader of keys. | `ProviderGateway`, `MEASURED_ROUTES`, `OPENROUTER_ROUTES`, `from_env` |

Where to look for a stage:

| Stage | Code |
| --- | --- |
| Which turns get summarized | `l1.py` `_find_messages_to_compress`, `window.py` |
| The L1 summary | `l1.py` `_create_level1_aggregate`, `compression_prompts.py` |
| The profile edit | `synthesis.py` `update_from_compression` or `drain_query_memory` → `_drain_query_memory` → `_process_batch` → `_prepare_profile_update`; `profile_updates.py` |
| Retry and drop of a batch | `synthesis.py` `_pause_batch`, `_record_failure` |
| Archive moves | `profile_eviction.py` `plan_eviction` |
| Story compaction | `synthesis.py` `compact_histories`, `_compact_track` |
| The read | `synthesis.py` `synthesize`, `_select_archived`, `_raw_history_payload`, `_render` |
| Provider calls | `providers/` |

[Mechanism](MECHANISM.md) · [Storage](STORAGE.md) · [Models](MODELS.md) · [Back to Kinmem](../README.md)
