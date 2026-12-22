# English run, 22 December 2026

The run the published numbers come from. It was carried out by an external team on their own
test stand, on the English dataset in `../../dataset/en`, with nine systems, two judges and
memory built from empty storage.

**These numbers were produced by the harness as it stood before it was ported into this
repository, with the companion application as the host of `ours`, on kinmem wheel `0.1.0a1`
(`9c6c8ef`, sha256 `762c3200c9d18c9640faf57422502f16eaa012afa3fb81fb76feb401c01e048a`).** The
harness in `../../bench` does not reproduce them: it runs `ours` on kinmem's public API and the
reference profile store instead, and it carries the fixes listed in `FINDINGS.md` §1, §3, §4 and
§6. Until a new run is made, these figures describe the measured system, not the current
harness. See [`../../METHOD.md`](../../METHOD.md) for what differs.

| file | what it is |
| --- | --- |
| `VERDICT.md` | the result: ranking, paired tests, cost, acceptance criteria, gaps |
| `FINDINGS.md` | what broke during the run; §1, §3, §4 and §6 are the harness defects now fixed |
| `report-en.json` | aggregates: means by system, category and checkpoint, agreement, hallucinations, abstentions, paired tests with bootstrap intervals, usage by role and phase, latency percentiles |
| `per-question-scores.csv` | the paired per-probe scores of all nine systems, no answer text |
| `failed-attempts.csv` | every one of the 102 failed attempts of the run, each later completed |

`results.sqlite` — the answers themselves and both judges' verdicts — is not in this repository.

The only change made to these files here is the removal of the gateway's internal namespace
prefix from the model identifiers; the model names, the numbers and the prose are as received.
