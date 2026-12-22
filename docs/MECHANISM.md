# How a conversation becomes memory

Imagine an assistant helping two friends prepare for separate moves. Both mention a
van and a sofa. One signs a lease. The other cancels. Before retrieving anything, the
host resolves the authenticated account and assistant, then scopes the log, queue,
search and profile to that pair. Even the best ranking model cannot repair a mix-up here.

## Four views of one conversation

| View | What it can tell you | Where it lives |
| --- | --- | --- |
| Messages | The exact words, speaker, reply and date | Host's conversation log |
| Summaries | What happened in an older stretch of the chat | Host's summary table |
| Cards | The current answer to a recurring question, with dates and source IDs | Profile records |
| Stories | How a thread developed, including decisions and reversals | Profile tracks and dated events |

A story can preserve why the sofa was listed even after a card says the user is staying
in Leeds. The words “we might move” remain a possibility. A suggestion by the assistant
cannot serve as evidence of the user's decision.

```text
After each committed turn
  messages -> recent window -> older prefix -> dated summary + queued originals
                                                     |
                                      proposed edits and source IDs
                                                     |
                                   validation -> cards and stories <-> archive

Before each reply
  scoped chat search + recent fragments -> reading note -----+
  current question + profile index -> selected IDs ----------+-> context + source spans
  relevant archive topics -> selected records and events ----+
```

## Writing after a turn

1. **Keep the recent exchange intact.** A user message and the assistant messages
   that follow it stay together. The default window keeps at least 8 and at most
   15 exchanges with a soft limit of 20,000 characters. The minimum takes precedence.
2. **Compress a prefix.** The background compressor checks durable message IDs and
   content hashes. As the window fills, it summarizes older exchanges, extending
   the previous summary from its original messages when the combined batch fits
   within 20 messages. The host stores a summary and queues the originals together.
3. **Propose changes from original messages.** A model reads the profile plus the
   batch. Only eligible new user messages can support edits. Earlier messages and
   assistant responses can supply context. Explicit corrections repair errors.
   A genuine change of state keeps the old value as history. A batch with nothing
   new can return an empty edit list.
4. **Validate and publish.** Code checks the operation, source and target IDs, field
   limits and consistency of removals with corrections. A bad edit can reject the
   entire batch. The writer route substitutes short, stable identifiers to reduce
   copying mistakes. The original source IDs go back into the stored data.

These checks establish that a source exists and is eligible. A valid ID cannot prove
that a paraphrase is faithful. Review the underlying messages when a fact matters.

## Staying within the active profile budget

The active write budget is 180,000 UTF-8 bytes. At 80% the writer can move eligible
rows into indexed archive topics, aiming for 70%. Core facts, new changes, linked
corrections and other protected data stay active. Code groups rows using source IDs,
structured labels, dates and proximity. A model ranks blocks and proposes titles.
An unavailable ranking falls back to age order. The index and each archive topic have
separate 8,000-byte limits. Original records remain in the archive.

For long stories, compaction can summarize older events while retaining source links
and the eight latest events. It has a separate 90% trigger. If the protected profile
cannot fit, the batch fails with `profile_capacity` and is eventually dropped; see
[When a batch fails](#when-a-batch-fails). The archive can grow even when the active
profile stays small.

## When a batch fails

A batch that cannot be written is deferred and tried again after the host's retry
interval. After `MemorySettings.max_failures` counted failures (3 by default) the
library acknowledges it without writing: the batch's facts never reach the profile,
and the queue moves on to the next batch. The original messages stay in the host's
log. Failures belong to a batch: a batch published after some failures takes its
count with it, and the next one starts from zero. A head whose stored count already
reaches `max_failures` when it is taken, for example after the setting was lowered, is
dropped at once without another model call.

Each step is logged at WARNING by `kinmem.synthesis` with batch and message IDs,
never message text, and reported to an event sink passed as `events=`:

- `("memory.profile", "deferred")` with `batch_id`, `reason`, `failures` (the count
  after this attempt) and `counted`;
- `("memory.profile", "dropped")` with `batch_id`, `reason` (of the last failure),
  `failures` and `message_ids` of the batch's new messages.

`reason` is one of the constants in `kinmem.contracts`:

| Code | Counted | Meaning |
| --- | --- | --- |
| `empty_reply` | yes | The writer returned nothing (refusal, timeout, reasoning used the whole budget). |
| `unparsable` | yes | The writer's reply is not one JSON object. |
| `invalid_edit:<check>` | yes | An edit failed validation; `<check>` is one of `kinmem.profile_updates.INVALID_EDIT_CHECKS`. |
| `archive_lookup_failed` | yes | The archive topic lookup reply was unusable, or the topics could not be read. |
| `archive_overlap` | yes | A restored archive topic repeats rows of the active profile. |
| `profile_capacity` | yes | The update does not fit the active profile, even after eviction. |
| `eviction_plan_unavailable` | yes | Space was needed and the eviction plan failed. |
| `profile_unavailable` | yes | The stored profile could not be loaded. |
| `unexpected_error` | yes | Any other exception; its class name is logged. |
| `conflict` | no | Another writer changed the profile during preparation. |
| `queue_changed` | no | The head was acknowledged elsewhere or a source message changed. |
| `failures_exhausted` | — | Only in `dropped`: the head already had `max_failures` counted failures when it was taken, so it was not tried again. The host does not store reasons, so the last one is unknown. |

A conflict is not the batch's fault, so it never counts and never drops a batch. The
batch is prepared again on fresh data. After three conflicts in a row within one call
(`QueryMemorySynthesizer.PROFILE_CONFLICT_ATTEMPTS`) the head is deferred without a
counted failure, with a WARNING and a `deferred` event with `counted` false. An ordinary
race, such as a compaction finishing during preparation, resolves on the second
attempt. Each attempt is a new paid model call, so persistent contention is reported
rather than retried without end.

Corrections and linked historical records can accumulate until the active profile
cannot fit another update. Then every batch fails with `profile_capacity`: the same
profile handle calls the writer once per batch and skips the model on retries while
the profile is unchanged, then drops the batch. The queue keeps moving, but new facts
are lost until space is made. Watch for `profile_capacity`. There is no automatic
expiration of protected records. The library cannot choose which personal history the
host may remove.

## Reading for one reply

The selector sees the question and active profile. It chooses existing record and
event IDs. Code renders the stored text, including up to six core records, eight other
cards and two stories with up to eight events each. The selector may also request
details from up to two indexed archive topics. A title alone supplies no evidence.

The host passes ranked search results and optional recent fragments. Kinmem reserves
room for recent turns, adds matches, removes duplicate IDs and presents them in
chronological order. A model writes a short note with message references. Those
references help bring related corrections into the answer context.

The resulting block has a 6,500-character ceiling, including up to 2,000 characters
of search notes. Search input can be much larger. [Compare the measured costs](BENCHMARK.md).
Offsets in `provenance` address Python string characters in the exact returned context.
Editing the block invalidates those offsets. A citation in a model-written note
records attribution and can still be wrong.

[Connect your app](INTEGRATION.md) · [Model choices](MODELS.md) · [Back to Kinmem](../README.md)
