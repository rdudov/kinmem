# Benchmark

How close can memory get to reading the whole conversation, and at what cost? One synthetic
year of chat (1,396 messages, 710 from the user) was replayed into each system from empty
storage, and the same 80 probes were asked at three points of the year. The same answer model
wrote every reply; two model judges scored them.

![Seven memory approaches: score, answer input per probe and all input over the run](benchmark.svg)

| Approach | Score | Answer input per probe | All input, whole run |
| --- | ---: | ---: | ---: |
| Entire history in the prompt | 86.4% | 117,367 | 9,389,322 |
| **Kinmem** (profile, stories and conversation search) | **77.3%** | **6,597** | **11,032,509** |
| SQLite full-text search | 62.0% | 6,077 | 1,519,793 |
| Vector search over messages | 61.3% | 6,684 | 843,561 |
| Keyword search | 59.1% | 5,612 | 1,482,607 |
| Extracted facts with embeddings | 53.8% | 5,291 | 2,269,191 |
| Rolling summary | 50.9% | 5,254 | 729,166 |

**Score** is the mean share of available points over the English and Russian versions of the
conversation and both judges. **Answer input** is what the answer model read per probe.
**All input** counts every input token the system used over the run: writing on every user
turn, recall for each probe and the answers (judging excluded). Token counts come from the
English run.

With Kinmem the answer model reads 17.8× fewer input tokens than with the entire history.
Writing and recall run on [other models](MODELS.md), on every user turn and every probe, so
over this run Kinmem's total input was larger than the entire history's.

The dataset, the systems, the judges, the statistics and the limits are in
[`benchmark/METHOD.md`](../benchmark/METHOD.md).

[Models](MODELS.md) · [Back to Kinmem](../README.md)
