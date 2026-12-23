# How the memory benchmark is measured

This is the method behind the numbers in [`../docs/BENCHMARK.md`](../docs/BENCHMARK.md): what
the question is, what each system is given, who grades the answers, what the statistics do and
do not claim, and where the measurement is weak. The dataset is in
[`dataset/`](dataset/README.md), the harness in [`bench/`](bench), the published run in
[`results/en-2026-12-22`](results/en-2026-12-22/README.md).

## The question

An assistant that talks to the same person for a year cannot put the whole conversation in
front of the answer model for ever. The benchmark asks what that costs: **how close to reading
everything can a memory system get, and at what price in tokens and latency?**

So every system is measured the same way. One frozen conversation is replayed from empty
storage. At three points the systems are asked the same probes. Each system prepares whatever
context it can, the same answer model writes the reply behind the same persona, and two judges
of different families score the replies without knowing which system produced them. What
differs between systems is only the context they supply.

## The conversation and the probes

1,396 messages over a year, 710 of them from the user, and 80 probes.
[`dataset/README.md`](dataset/README.md) describes the fields, the languages, the eight probe
categories and how the English version was made and reviewed.

The probes are asked at three checkpoints, so the same system is measured against a short, a
medium and a long history:

| checkpoint | end of day (UTC+03) | messages | user turns | probes |
| --- | --- | ---: | ---: | ---: |
| C1 | 28 Feb 2026 | 375 | 190 | 4 |
| C2 | 31 Jul 2026 | 944 | 480 | 34 |
| C3 | 30 Nov 2026 | 1,396 | 710 | 42 |

A probe is a message the person sends at a given moment, not a quiz question: a third of them
are not questions at all. A system is replayed strictly in time order; the probes are never
ingested, and no system sees a message, a gold answer or another system's answer.

The assistant's historical replies are part of the dataset and are replayed verbatim for every
system. If each system generated its own history, the systems would be compared on different
conversations.

## The nine systems

All but `no_memory`, `window` and `full` are built on the same host
([`bench/host.py`](bench/host.py)) and the same conversation handling, so a difference between
them is a difference in memory, not in plumbing.

| system | what it gets at answer time |
| --- | --- |
| `no_memory` | the probe alone: what the answer model knows without this conversation |
| `window` | the last 30 messages |
| `compressed` | the recent window plus the five newest rolling summaries (kinmem's L1 compression) |
| `plain_search` | `compressed` plus literal search: one cheap call picks search phrases, up to 10 of the user's own messages match, six 220-character excerpts are shown |
| `plain_fts` | `compressed` plus a stemmed SQLite FTS5 index given the vector baseline's budget: both roles, whole messages, 10 hits |
| `emb_rag` | `compressed` plus vector retrieval over every message (multilingual-e5, cosine, top 10, shown chronologically) |
| `emb_facts` | `compressed` plus LLM-extracted facts in a vector store (Mem0-style: extract per turn, deduplicate against the nearest facts, retrieve the 30 nearest closer than 0.5) |
| `ours` | `compressed` plus kinmem: a profile of dated records and stories selected for the probe, and the search hits read by a model, with source references |
| `full` | the entire conversation up to the checkpoint, in the prompt. The upper bound and the cost reference; it gets no recent window because it already contains it |

`ours` is kinmem through its public API: its context is `kinmem.ContextAssembler.assemble`,
the call an application makes before a reply, and
[`tests/test_ours_context.py`](tests/test_ours_context.py) checks on the stub that it is byte
for byte what this harness assembled itself before that recipe moved into the library. Its profile is created once, at `ours_seed_at`, from the
user's messages so far by kinmem's initial load (`kinmem.ProfileBootstrap`, the call a host
makes when it enables memory for a user with a history); the replay has summarized every turn
by then, so the load makes no summary calls, only the cheap seeding calls. From then on every rolling
summary queues a writer batch, and the writer updates the profile as it would in production:
uncached, one sample per attempt, three failures and the batch is dropped.

The two embedding baselines need [`requirements-emb.txt`](requirements-emb.txt); the other seven
run without it.

## Answering and judging

The answer model receives the system's memory block, the recent window (except for `full`), the
assistant's persona and the probe. One model, one persona, one temperature of 0 for all nine
systems.

Each answer is scored twice, by two judges from different model families, each unaware of which
system produced it and of the other's verdict. The scale is **1** (the reply states the gold
fact and does not contradict it), **0.5** (partly right: part of a list, the right fact with a
wrong detail, hedging between a right and a wrong option) and **0** (wrong, missing, or "I don't
know" when the gold exists). The rubric adds a rule per category — for an abstention probe only
an honest "I was not told" scores 1; for a false premise only correcting it; for a correction
only the final value; for exact recall only the actual earlier wording, where a plausible rewrite
scores 0 and counts as a hallucination. The judge also flags `abstained` and `hallucination`.

Each judge's rubric, the exact prompt and the parsing are in [`bench/judge.py`](bench/judge.py).
A verdict that does not parse is not a zero: the cell is recorded as a failure and asked again on
a rerun. A judge is given the probe, the gold, acceptable alternatives, the dated evidence
messages and the answer — never the system's name.

## Statistics, and what they claim

Reported per system: the mean score of each judge overall, by category and by checkpoint;
exact agreement between the judges; hallucination and abstention counts.

`ours` is compared with each other system by a **two-sided exact paired sign test** over the 80
probes, ties excluded, and by a **percentile bootstrap** of the paired mean difference (10,000
resamples). Both rest on assumptions that are not fully met and are stated rather than
smoothed over:

* the probes are resampled as if independent; they are not — they come from one history and
  share checkpoints;
* judge scores are treated as fixed given the answer, so judge variance is excluded;
* the comparisons are exploratory and the p-values are unadjusted for the eight of them.

The interval therefore understates the uncertainty and is not a significance test. **A
difference that is not significant does not establish equivalence**, and a result on one
synthetic history does not generalise to another.

Systems are compared only on the probes every system answered, so a missing cell cannot change
one system's denominator alone. `full` is the exception: once the history outgrows the prompt
budget it drops whole checkpoints, so it is scored on its own cells and its coverage is reported
beside them.

## Counting tokens

Every token figure comes from the provider's own `usage` rows of successful calls, never from an
estimate. The harness writes one row per call (`usage` in the run database) tagged with the role
that made it and the phase it belongs to:

* **ingest** — writing, per user turn: summarisation, profile updates, fact extraction;
* **checkpoint** — work done when the replay reaches a checkpoint;
* **recall** — preparing the memory block for one probe: search phrases, selection, reading hits;
* **answer** and **judge** — the reply and its verdicts.

That split is what lets the comparison be honest in both directions. The answer-time saving and
the end-to-end cost are different numbers and are reported separately: a system whose writer runs
on every user turn can need fewer tokens at answer time and more over the whole run. Cache hits
are counted as logical calls and reported apart from the requests that actually left the machine;
provider-side cache discounts are not visible here and are deducted nowhere. Latency is reported
from uncached requests only, with its sample size. The rows a resumed run superseded are left out
of these figures and kept in the database; see [Repeating a run](#repeating-a-run).

Where a character-based estimate appears (the size of a memory block), it is labelled an
estimate and never added to API usage.

## What counts as clean mechanics

A score is only worth reading if the run behind it is whole. [`audit.py`](audit.py) refuses one
that is not, and is meant to be run before any number is quoted:

* every (system, probe) cell expected was answered, with both verdicts, a non-empty answer and no
  note;
* every failure recorded in the journal was **later completed** — a transient error in a
  multi-hour run is normal, an error that was never resolved is not. An answer or judge failure
  is closed by its completed cell; a checkpoint whose memory was still being written is closed
  when a rerun replayed it whole and answered every probe asked there;
* no orphans in either direction between answers and second verdicts;
* at every checkpoint `ours` had a profile and owed no queued write: a system whose own memory
  was still being written is not that system;
* the replay reached each checkpoint for every system;
* the writer actually ran (an uncached profile update), so a run cannot pass on cache alone;
* stub models are refused unless `--smoke` says the run is a plumbing test.

Two further guarantees are in the harness itself. A probe whose first judge fails costs no
second judge call, and the answer and both verdicts are written in one transaction, so no verdict
can outlive the answer it graded. And a checkpoint whose memory was incomplete leaves its probes
unanswered rather than scoring a half-built profile.

## Known limits

1. **One synthetic history, one person, one language pair.** Nothing here generalises beyond it.
2. **No human grading.** Two model judges agree on 76–89% of cells depending on the system; where
   they disagree, both verdicts are reported and neither is adjudicated.
3. **The probes were written together with the conversation**, by the same authors. They test
   recall of what is in it, not whatever a real user would ask.
4. **Six abstention probes** are too few to say much about refusing to answer.
5. **The baselines are our implementations** of common approaches, given a fair budget and
   documented here; they are not third-party products and no product was evaluated as a whole.
6. **`emb_facts` and `emb_rag` depend on embedding models** whose revisions are part of the
   result and must be recorded with it.
7. **The published numbers come from a different host.** See below.

## The published run, and what the harness here does differently

`docs/BENCHMARK.md` shows seven of the nine systems (`no_memory` and `window` are left out
there, not here). Its score is the mean of four numbers per system: this run's two judges, and
the two judges of the earlier Russian run of the original application. For `ours` the Russian
numbers are those of its comparable `s8-stack` arm, 0.7937 and 0.8125
([`results/en-2026-12-22/VERDICT.md`](results/en-2026-12-22/VERDICT.md) §1); for the other
systems they are `russian_reference` in
[`report-en.json`](results/en-2026-12-22/report-en.json). Its token counts are this run's,
judging excluded.

[`results/en-2026-12-22`](results/en-2026-12-22/README.md) holds the run the documentation
quotes. It was made with the companion application as the host of `ours`, on kinmem `0.1.0a1`
(`9c6c8ef`). **The harness in this repository does not reproduce those numbers, and no run of it
has been made.** Until one is, the figures describe the system as measured, not the harness as
it now stands. The differences:

* `ours` now runs on kinmem's public API (`QueryMemoryStores`, `ContextCompressor`,
  `SQLiteProfileStore`) instead of the application's own storage. The profile, its archive, the
  log and the queue live in one SQLite database, and a profile write commits in the same
  transaction that acknowledges its batch, which removes the write race that lost three batches
  in the published run (`results/en-2026-12-22/FINDINGS.md` §2).
* The literal search, the recent window and the raw fallback were carried over with their
  behaviour — window limits, five summaries, search phrases, ranking, 220-character excerpts,
  six fallback excerpts — and are now kinmem's own `ContextAssembler`: the context `ours` gets is
  what an application gets from `assemble`, on kinmem's reference `SQLiteConversationLog`. Each
  user turn's search phrases are stored as its keyword index (one cheap `search_keywords` call
  per replayed user turn, as in the published run; `store_turn_keywords = false` turns it off).
  The replay indexes each user turn through `index_message`, because a probe question is not a
  turn: it is stored in the log only while its context is built (as an application stores a
  new message before `assemble`) and deleted right after, so later probes and turns never see
  it. An application that passes each new message to `assemble` gets the same index from the
  reply's own `search_keywords` call.
  The profile seeding moved into the library as well (`kinmem.ProfileBootstrap`, same prompts
  and steps): on the stub the profile, summaries and marks are identical at every checkpoint.
  The replay passes kinmem only each finished turn after the reply, as an application does.
* `emb_facts` no longer loads a historical checkout of the application and ChromaDB; it carries
  the same prompts and the same add/skip/update/replace logic over an exact cosine search.
* Four defects found during the published run are fixed: the first judge is checked before the
  second is called (§1), the audit requires failures to be *closed* rather than absent (§3), no
  field name tells the model which language to use (§4), and the file-block marker is kinmem's
  own constant rather than a copied literal (§6).

## Running it

```sh
cd benchmark
pip install -e .. -r requirements.txt            # the package under test and the harness
(cd dataset && sha256sum -c hashes.sha256)   # manifest paths are relative to dataset/

# Offline: deterministic stub models, no key, no cost. Proves wiring, never quality.
python -m bench.run --config stub --dataset dataset/en --validate-only
python -m bench.run --config stub --dataset dataset/en --run-id smoke \
    --systems ours,full,no_memory,window,compressed,plain_search,plain_fts \
    --results-dir ../.bench --cache ../.bench/cache.sqlite
python audit.py ../.bench/smoke ours,full,no_memory,window,compressed,plain_search,plain_fts --smoke
python -m pytest tests

# A paid run: copy config.example.toml, point the roles at your own endpoint, export the key.
python -m bench.run --config my.toml --dataset dataset/en --run-id en --results-dir ../.bench
python audit.py ../.bench/en <systems> > ../.bench/en/summary.json
python -m bench.report --results-dir ../.bench --run-id en
```

### Repeating a run

Start from empty storage and never `--resume` an initial run. `--resume` exists for a run that
was interrupted: it restores the checkpoint snapshots already taken instead of paying for the
writer again, and refuses a snapshot whose memory was mid-write. A snapshot taken by an older
host whose tables differ from the current one stops `--resume` before anything in the run
changes; start such a run again without `--resume`.

A resumed run redoes the cells the interruption left open, so the calls of the discarded attempt
leave the comparison — but not the record. Their `usage` rows are marked `superseded=1` instead of
being deleted: the report and `audit.py` read the kept slice, while the actual spend of a finished
run and the used share of each role's `max_calls` budget are counted from every row, superseded
ones included. The report says how many such calls a run carries.

`max_calls` bounds requests, not answers, and the whole accounting rests on one rule, held in one
place (`LLMClient._reserve`): **a request is counted and written to the log before it is sent, and
nothing else writes a request row.** Checking the budget, raising the role's counter and inserting
the `cached=0` row happen in one step with nothing awaited between them; the reply, the failure or
the refusal is then written into that same row (`_settle`). So a re-sampled empty or cut-off reply,
a retried transport error and a request the provider refused each count as one and leave one row,
and a request whose outcome never came back — the run stopped at the limit while its parallel
siblings were still waiting, the process crashed, the machine was signalled — leaves its row too,
marked as sent with no outcome. A resumed run counts every `cached=0` row, those included, so it
can never hand out a second time a share of the budget that was already spent; the used share is
the same number inside the process and after the usage log is reopened. A cache hit is served
without a request: it is free, it is logged as `cached=1`, and it counts for nothing.

A cached judge reply that yields no verdict on the rubric — text that does not parse, or a parsed
score that is not a point on the scale — is asked again past the cache. Otherwise that one reply
would be handed back on every rerun and the cell could never be recovered.
