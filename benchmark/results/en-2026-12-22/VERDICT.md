# Verdict: did the ranking hold up in English?

One synthetic history, 1,396 messages, 80 probes, 9 systems, two judges, memory built from empty
storage. 720 answers and 1,440 verdicts, all complete. 22 December 2026.

**Short answer: the ranking held, the margin did not.** `full` first, `ours` second and clearly
ahead of every baseline, `no_memory` last — the same shape as the Russian run. But `ours` lost
about 6 points against the comparable Russian arm, the best baseline closed most of the gap, and
against one baseline the advantage is no longer significant for one of the two judges.

---

## 1. Scores

Judge 1 is `z-ai/glm-5.4`, judge 2 is `deepseek/deepseek-v4-pro`. Neither is told
which system produced the answer. Russian figures are your own, recomputed from the run's
databases rather than quoted, for the reason in `FINDINGS.md` §7.

| rank (EN) | system | EN judge 1 | EN judge 2 | RU judge 1 | RU judge 2 |
|---|---|---|---|---|---|
| 1 | `full` | 0.8375 | 0.8750 | 0.8938 | 0.8500 |
| 2 | **`ours`** | **0.7312** | **0.7562** | **0.7937** | **0.8125** |
| 3 | `emb_rag` | 0.6438 | 0.6062 | 0.5813 | 0.6188 |
| 4 | `plain_fts` | 0.5875 | 0.6125 | 0.6375 | 0.6438 |
| 5 | `plain_search` | 0.5875 | 0.6062 | 0.5813 | 0.5875 |
| 6 | `compressed` | 0.5250 | 0.5062 | 0.5062 | 0.5000 |
| 7 | `emb_facts` | 0.5250 | 0.5125 | 0.5250 | 0.5875 |
| 8 | `window` | 0.4813 | 0.4813 | 0.4188 | 0.5062 |
| 9 | `no_memory` | 0.3438 | 0.3500 | 0.3375 | 0.3125 |

The Russian `ours` row is the `s8-stack` arm. The aggregate you shipped reports 0.8375 / 0.8125
for `ours`, taken from the `s8-ids` arm, which your own README excludes from this wheel. Against
that number the drop would read as 10.6 points for judge 1; against the comparable arm it is
6.3 points for judge 1 and 5.6 for judge 2. We use the comparable arm.

## 2. `ours` against each alternative

Two-sided exact paired sign test, ties excluded, 80 paired probes. The interval is a percentile
bootstrap of the paired mean difference, 10,000 resamples.

**Assumptions for the interval.** The 80 probes are resampled as if independent; they are not
entirely — they come from one synthetic history and share checkpoints. Judge scores are treated
as fixed given the answer, so judge variance is excluded. The interval therefore understates
uncertainty and is not a significance test. A non-significant difference here does not establish
equivalence.

| vs | judge 1: w/l/t, p | 95% CI | judge 2: w/l/t, p | 95% CI |
|---|---|---|---|---|
| `full` | 10/20/50, p=0.099 | [-0.194, -0.019] | 4/16/60, **p=0.012** | [-0.213, -0.031] |
| `emb_rag` | 22/11/47, **p=0.080** | [-0.006, 0.188] | 20/4/56, p=0.0015 | [0.063, 0.244] |
| `plain_fts` | 18/4/58, p=0.0043 | [0.069, 0.225] | 18/5/57, p=0.011 | [0.050, 0.238] |
| `plain_search` | 25/7/48, p=0.0021 | [0.050, 0.238] | 21/6/53, p=0.0059 | [0.050, 0.250] |
| `compressed` | 31/8/41, p=0.00029 | [0.119, 0.300] | 29/5/46, p=3.9e-05 | [0.144, 0.363] |
| `emb_facts` | 31/8/41, p=0.00029 | [0.113, 0.300] | 28/5/47, p=6.6e-05 | [0.138, 0.356] |
| `window` | 34/5/41, p=2.4e-06 | [0.144, 0.350] | 32/5/43, p=7.4e-06 | [0.169, 0.388] |
| `no_memory` | 46/9/25, p=4.3e-07 | [0.275, 0.500] | 45/6/29, p=1.8e-08 | [0.281, 0.525] |

Two cells decide the verdict, both bolded: `ours` is ahead of `emb_rag` on means for both judges
but judge 1 cannot separate them (p=0.080, interval crossing zero), and judge 2 places `ours`
significantly below `full`.

For context, the same test on the Russian run: `ours` (s8-stack) versus `full` was 6/20/54,
p=0.0094 for judge 1 and 9/14/57, p=0.405 for judge 2. So `full` beating `ours` significantly on
one judge is not new — it happened in Russian too, on the other judge.

## 3. Cost

| | `ours` | `full` | ratio |
|---|---|---|---|
| answer input per probe | 6,597 | 117,367 | **17.8×** |
| end-to-end input (whole run) | 11,262,073 | 9,621,208 | 0.85× |

The answer-time gap held: 17.8× here against 19.1× in Russian, comfortably above 10×.

The second row is the honest other half, and it is not in your reference table. Counting
everything — ingestion, checkpoints, retrieval and answers — `ours` consumed **more** input than
`full` on this benchmark, because the writer runs on every user turn whether or not a probe
follows. The saving is real at answer time and in latency; it is not a saving in total tokens at
this history length. Retrieval alone costs 56,639 input tokens per probe, and writing costs
8,414 input tokens per user turn.

Actual gateway traffic, logical calls versus requests that left the stand (application cache hits
are counted but not billed; provider-side cache discounts are not reported by this gateway and
are therefore not deducted anywhere):

| role | logical | actual | cache hits | failed | input | output |
|---|---|---|---|---|---|---|
| answer (`gemini-4-neon`) | 720 | 495 | 225 | 0 | 11,711,301 | 944,740 |
| cheap (`gemini-3.1-flash-lite`) | 4,296 | 2,701 | 1,595 | 0 | 6,022,622 | 183,261 |
| writer (`deepseek-flash`) | 1,602 | 482 | 1,120 | 0 | 5,222,532 | 1,051,728 |
| raw_compact (`gemini-4-hydrogen`) | 56 | 56 | 0 | 0 | 778,136 | 36,867 |
| judge 1 (`glm-5.4`) | 720 | 617 | 103 | 0 | 884,448 | 80,604 |
| judge 2 (`deepseek-v4-pro`) | 759 | 556 | 203 | 39 | 795,767 | 396,110 |

The 39 failed judge-2 requests are empty completions, retried; no score was lost. The 101 calls
discarded by the judge-1 outage are **not** in this table, because `--resume` deletes the usage
rows of re-asked probes: they are preserved separately in
`results/failed-attempts.csv` and in the pre-resume snapshots held at the stand.

Uncached latency for `ours`: p50 2,833 ms, p95 27,750 ms over 1,719 requests. Retrieval wall time
per probe: p50 12,778 ms, p95 19,736 ms over 80 probes.

## 4. Judge behaviour

| system | exact agreement | hallucinations (judge 1) | correct abstentions |
|---|---|---|---|
| `ours` | 0.838 | 2 | 3 of 6 |
| `full` | 0.887 | 3 | 2 of 6 |
| `emb_rag` | 0.838 | 5 | 2 of 6 |
| `plain_fts` | 0.825 | 8 | 2 of 6 |
| `plain_search` | 0.825 | 6 | 2 of 6 |
| `compressed` | 0.775 | 3 | 2 of 6 |
| `emb_facts` | 0.775 | 3 | 3 of 6 |
| `window` | 0.775 | 7 | 2 of 6 |
| `no_memory` | 0.762 | 3 | 3 of 6 |

`ours` has the fewest hallucinations of any system with retrieval, including `full`. Only 6
probes are abstention cases, so those counts carry little weight.

Per-category and per-checkpoint means for every system are in `results/report-en.json`. For
`ours` the weakest categories are `IN` and `FP` (0.50) and the strongest `SR` (0.94); by
checkpoint, C2 0.779 / 0.794 and C3 0.702 / 0.726.

## 5. Against the acceptance criteria we set

| | criterion | result |
|---|---|---|
| D1 | `ours` above all seven baselines for both judges, each pairwise p<0.05 | **not met** — ahead on all 14 means, but judge 1 versus `emb_rag` p=0.080 |
| D2 | versus `full`: difference not significant, or `ours` not lower | **not met** — judge 2 p=0.012 with `ours` lower. Also not met in Russian, on the other judge (p=0.0094) |
| D3 | answer input `full`/`ours` ≥ 10× | **met** — 17.8× |
| D4 | mechanics clean: `audit.py` without `INCOMPLETE`, queue empty at C1–C3 | **not met** — three dead write batches at C2/C3, and the failures journal makes the audit unpassable after any resume (`FINDINGS.md` §2, §3) |

D2 was our own threshold and it was stricter than the original run could satisfy; we are
reporting it as written rather than relaxing it after seeing the numbers.

## 6. What we did not do

**The Russian control was not run.** The plan was to re-run `ours` against `dataset/ru` on this
same stand, same wheel, same gateway, to separate the language from the stand. The owner decided
not to spend it. This is the main gap in the result: the 6-point drop is measured against your
run on your stand, and this stand differs in at least SQLite version (`FINDINGS.md` §5), two
harness/wheel mismatches that localization removed (§6), and three lost profile writes (§2).
We cannot apportion the drop among those and the language itself.

**`ours` was not re-run to clear its queue.** Re-running until the mechanics look clean would be
selecting a run by its outcome.

**Nothing was tuned against scores.** The dataset was frozen before any inference and its digests
were verified unchanged after the run. The only harness change made after the first paid preflight
is the keyword-prompt fix in `FINDINGS.md` §4, made before the main run and for a defect visible
without looking at any score.

## 7. Bottom line

The disposition held in its large structure: full history still wins, the memory system is still
a clear second ahead of every baseline, and no-memory is still last. The token gap at answer time
held at 17.8×.

What changed is the size of the advantage. Against the best baseline the lead fell from 0.156 /
0.169 points (versus `plain_fts` in Russian) to 0.087 / 0.144 (versus `emb_rag` in English), and
one judge can no longer separate them. Part of that is explained by things we can name — three
lost profile writes, a different SQLite under the full-text baselines — and part is not explained
at all, because the control that would have settled it was not run.

We would call this **"held, with a thinner margin"**, and we would not claim more than that from
one synthetic history.
