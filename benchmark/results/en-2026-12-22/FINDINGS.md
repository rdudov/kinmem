# Findings: what broke, what we fixed, what we left alone

English rerun of the single-history memory benchmark, 22 December 2026. Everything below was
found on our side during this rerun; nothing here is a request for you to change the wheel.
Seven items. Two are defects in the harness you shipped, two are differences in stand conditions,
one is a prompt fix we made in the harness, one is a gateway outage, and one is an inconsistency
inside the package itself.

---

## 1. Harness defect: a failing judge 1 silently discards a paid answer

**Severity: this is the one we would most like fixed before anyone reruns.**

In `bench/run.py: finish()` the first judge is called, then the second judge is called *and
written to `judge2`*, and only afterwards is judge 1's verdict tested:

```
verdict = await judging.judge(...)            # judge 1
if "judge2" in self.client.backends:
    second = await judging.judge(..., role="judge2")
    ...  INSERT OR REPLACE INTO judge2 ...     # written here
...
if verdict.get("score") is None:
    self.fail(user, system_id, q, "judge", ...)
    return                                     # no row in results
```

A gateway `503` does not raise `LLMError`: `judging.judge` catches it and returns a verdict with
`score = None`. So the answer has been generated and paid for, the second judge has been called
and paid for, the second judge's verdict is already in the database — and then the function
returns without writing the answer. The result is a paid answer thrown away and an orphan row in
`judge2` holding a verdict on an answer that no longer exists anywhere.

In this run that happened **101 times** (42 `no_memory`, 59 `window`). On resume the same probes
were re-asked, new answers were produced, and `INSERT OR REPLACE` overwrote the orphans, so the
final database is consistent — we verified that every `results` row has a matching `judge2` row
and vice versa, zero orphans either way. But that recovery was luck of the ordering, not design:
had those probes not been re-asked, the released database would have carried verdicts belonging
to discarded answers, and `audit.py` would not have noticed, because it counts answers and
verdicts separately and never joins them for orphans.

Suggested fix: test judge 1 before calling judge 2, or write both verdicts in the same
transaction as the answer row.

## 2. Three profile-write batches died; the Russian run lost none

`ours` finished with `dead = 2` at C2 and `dead = 3` at C3 (batch ids 72, 92, 141). The queue is
otherwise clean — `pending`, `waiting`, `published_unacked` all zero, `unreadable` false, the
profile itself intact (C1 43 records / 7 tracks, C2 128/19, C3 158/16).

Cause: `ValueError("profile changed before application")` raised in `kinmem/synthesis.py:487`
when the profile signature changes while a batch is being prepared. Each batch retries three
times and is then rejected.

Rate comparison with your Russian run, from its own log (`s8/full/logs/stack.log`):

| | deferrals | dead |
|---|---|---|
| Russian reference arm | 5 (3 `JSONDecodeError`, 2 `ValueError`) | 0 |
| This English run | 36, all `ValueError` | 3 |

Seven times the deferral rate and the first dead batches we have seen. The race itself is not
language-specific, so we suspect timing (longer writer latencies on this stand lengthen the
window between preparation and application) rather than anything about English. We did not
investigate further and we did not re-run `ours` to get a clean queue: re-running until the
queue looks good would be selecting a run by its outcome.

Direction of the effect: three profile updates are missing from `ours`, so this depresses `ours`,
it cannot inflate it. Your own run offers a rough scale — the `s8-control` arm carried `dead`
10 / 44 / 88 and scored 0.775 / 0.800 against 0.794 / 0.813 for the clean `s8-stack` arm, i.e.
roughly 2 points for an order of magnitude more loss. Three batches cannot explain the 6-point
drop we see.

`audit.py` stops on this (`audit.py:27`), correctly.

## 3. Harness defect, minor: `audit.py` cannot pass after any resume

`audit.py:23` requires `failures` to be empty. The table is an append-only journal of attempts
and is never cleared, so one transient gateway error anywhere in a multi-hour run makes the audit
unpassable even when every affected cell was later completed. In this run all 102 recorded
failures (101 from item 1, one empty judge-2 completion on `emb_rag/v037`) are closed: each has
an answer, a judge-1 score, a judge-2 score and an empty `note`. We verified that cell by cell.

We did not clear the table. The journal ships as `results/failed-attempts.csv`, and the audit's
refusal is reported rather than worked around.

Suggested fix: require that every failure cell is subsequently completed, rather than that no
failure was ever recorded.

## 4. Fixed in the harness: the cheap model treated `keywords_ru` as an instruction

Found in a paid preflight, before the main run. The `cheap` model filled `keywords_ru` with
Russian phrases and `main_topic` with a Russian topic, although the conversation was entirely
English — it read the `_ru` suffix as a language instruction.

This would have been invisible and expensive. Conversation search is literal substring matching,
`keywords_ru` is the leading list, its term index becomes `match_rank`, and the lowest ranks get
full text in the reader. Russian phrases find nothing in an English log, so the leading list
would have been dead and the retrieval path of `ours`, `plain_search` and `plain_fts` half
disabled — with clean exit codes throughout.

Fix: two clarifying sentences in the keyword prompt in `host/companion/bot.py` saying that the
field names are historical and carry no language, and that phrases must not be translated to
fill a field because the search is literal; `main_topic` is asked for in English explicitly.
Field names, schema, list order and caps are unchanged — renaming the fields would change term
order and therefore ranking. The exact text is in `localization/localization.diff`.

## 5. Stand condition: SQLite 3.51.1 instead of the system's 3.26

`host/companion/common/database_manager.py` calls `unixepoch()`, added in SQLite 3.38. The host's
system SQLite is 3.26, so `ours` crashed at its first checkpoint. We did not patch the package:
`pysqlite3-binary` 3.51.1 is loaded through `sitecustomize.py` before `sqlite3` is imported. No
package file changed, wheel digest unchanged.

Worth noting for one comparison: `plain_fts` and `plain_search` use SQLite full-text search, and
your Russian reference numbers were produced on 3.26 while these English ones come from 3.51.1.

## 6. Stand condition: localization also removed two package/wheel mismatches

While translating the harness we found two places where the package disagreed with the wheel:
the file-block filter matched a Russian literal (`'%[СОДЕРЖИМОЕ ФАЙЛА%'`) where the wheel emits
`FILE_START = "[FILE CONTENT "` (`kinmem/text.py`), and the stub's L1 regex expected Russian role
labels where the wheel emits `User:` / `Assistant:`.

Both are inert on this dataset — `dataset/ru/messages.jsonl` contains zero file blocks, and the
stub takes no part in a paid run — but they mean an English-versus-Russian comparison on this
tree is not purely a language comparison. Stated here so it is not read as one.

## 7. Package inconsistency: the reference `ours` row is from an arm you excluded

`reference/metrics.json` reports `ours` at 0.8375 / 0.8125, and its `sha256` block carries two
keys, `base` and **`ids`**. Line 38 of your README says: *"The old ids arm used a predecessor
with different prompts and implementation. Its scores cannot be attributed to this wheel."*

Checking your run's databases, the Russian run had three `ours` arms:

| arm | harness | judge 1 | judge 2 |
|---|---|---|---|
| `s8-ids` | `c-s8-ids-evict-ms` (52e48c9) | 0.8375 | 0.8125 |
| `s8-stack` | `c-s8-evict-ms` (d531c0b) | **0.7937** | **0.8125** |
| `s8-control` | degraded queue (`dead` 10/44/88) | 0.7750 | 0.8000 |

So the aggregate you shipped as the reference takes its `ours` row from the arm your own README
excludes, while the baselines come from `s8-base`. We treat `s8-stack` as the comparable arm for
this wheel and give both in `VERDICT.md`.

## Also worth knowing

- **Eleven messages keep Russian text on purpose.** A thread where the user counts the letters of
  a Russian word cannot be translated without destroying the task. We checked that none of the 80
  probes depends on those messages.
- **One probe's wording changed beyond translation.** `v026` asked for a retelling and named the
  language in the condition shown to the judge; the name was removed, because in English it would
  have told the judge what to expect. Recorded in `data/QA-NOTES.md`.
- **Judge 2 occasionally returns nothing.** At `reasoning_effort = "low"` with
  `judge_max_tokens = 2000`, `deepseek-v4-pro` sometimes spends the whole budget reasoning and
  returns empty text: 39 such requests across the run. The harness retries and no score is lost,
  but the calls are paid. We left the budget alone deliberately: your Russian run used the same
  one, and raising it would compare two runs on differently configured judges.
- **The `character/3` block estimate is not reported as English API usage**, as your section 3
  requires. Every token figure in `results/report-en.json` comes from gateway `usage` rows.
