# How much history should the answer model read?

We replayed one synthetic Russian-language conversation spanning a year, with **1,396
messages** and **710 user turns**. The scenario reflected usage patterns observed in
real conversations. Each system received the same 80 probes at three checkpoints
after 375, 944 and 1,396 messages (4, 34 and 42 probes respectively).

This is a measurement of the **original application**, before the memory code was
extracted. Kinmem now uses English prompts, different attachment markers, structured
label matching for archive grouping and Unicode terms in its optional row retrieval
fallback.

An English run of the extracted package was made on 22 December 2026 and is recorded,
with its own findings and limits, in
[`benchmark/results/en-2026-12-22`](../benchmark/results/en-2026-12-22/README.md); it is not
summarised here. The conversation, the probes and the harness are in
[`benchmark/`](../benchmark/README.md), and the method behind every number on this page is
[`benchmark/METHOD.md`](../benchmark/METHOD.md). Individual model outputs are not distributed.

## Nine approaches

The answer model was `gemini-4-neon`. Two model judges gave each response 0, 0.5
or 1 point. Columns show mean points as a percentage of the maximum, rounded to two
decimals. The primary judge was `glm-5.4`, the second `deepseek-v4-pro`. Input token counts come from successful API calls, including cache hits.
Answer and recall are averages per probe. Writing is averaged over user turns.
Zero indicates no recorded model input for that stage. These counts exclude
other work such as index construction.

| Approach | Primary | Second | Answer | Recall | Writing |
| --- | ---: | ---: | ---: | ---: | ---: |
| Question alone | 33.75% | 31.25% | 584 | 0 | 0 |
| Last 30 messages | 41.88% | 50.63% | 3,626 | 0 | 0 |
| Rolling summary | 50.63% | 50.00% | 5,285 | 0 | 893 |
| Extracted facts with embeddings | 52.50% | 58.75% | 5,520 | 0 | 3,474 |
| Keyword search | 58.13% | 58.75% | 5,727 | 914 | 1,799 |
| Vector retrieval over messages | 58.13% | 61.88% | 6,399 | 0 | 893 |
| SQLite full-text search | 63.75% | 64.38% | 6,225 | 914 | 1,799 |
| **Profile, stories and conversation search** | **83.75%** | **81.25%** | **6,375** | **48,807** | **9,313** |
| Entire history through the checkpoint | 89.38% | 85.00% | 120,478 | 0 | 0 |

Only the full transcript scored higher on average with both judges. For the primary
judge, the profile system beat full history on 5 questions, lost on 12 and tied on
63. A two-sided exact sign test on the 17 differences gives *p* = 0.143. The second
judge gave 5 wins, 8 losses and 67 ties (*p* = 0.581). The results leave room for a
real advantage from full history. They do **not** show equivalence.

Against full-text search the primary judge gave the profile system 28 wins, 4 losses
and 48 ties (*p* ≈ 0.000019). At the final checkpoint, mean scores were 81.0% for
profiles, 63.1% for full-text search and 90.5% for full history. These are exploratory
comparisons. The questions share one conversation, the variants were compared on the
same run, and the p-values are unadjusted. Results describe these implementations
and this trajectory. No third-party product was evaluated as a whole.

## Where the tokens went

- **Answer generation.** The model received 18.9× fewer input tokens on average with
  profiles. Within that request the memory block alone was estimated at 3,073 versus
  118,936 tokens (38.7×), using characters divided by three. The two ratios measure
  different things.
- **Recall.** Search and selection took another 48,807 input tokens per probe.
  Together with the answer request this amounts to about 55,182 tokens per probe.
  Full-text search used about 7,140 tokens for the same two stages, computed
  before rounding. The profile approach used about 7.7 times as many.
  Recall latency for the 16 probes without cache hits was 23.77 seconds at the
  median and 35.00 seconds at the 95th percentile on this setup.
- **Background writes.** Ingestion averaged 9,313 input tokens per user turn. This
  runs on a different schedule from the 80 probes. Accounting includes cached calls.
  The token ratios do not predict a bill. Models, cache pricing, output tokens and
  the ratio of writes to queries all matter.

The measured system used a dedicated reader and gave the writer the entire bounded
profile. Adding a preliminary row selection step reduced average write input to
4,906 tokens per user turn and yielded 79.38% on the primary judge. See
[model choices](MODELS.md) for role mappings and what to measure on your own traffic.
