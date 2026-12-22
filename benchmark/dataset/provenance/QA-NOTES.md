# QA notes · kinmem-en dataset translation (task 651)

Date: 2026-12-22. All work done locally inside the task directory; no external translation
service or gateway was used (closed data).

## Who did what, and what each executor could see

| Stage | Executor | Model | Input it was given | Could it see probes/golds? |
| --- | --- | --- | --- | --- |
| Orchestration, scripts, assembly | main session | claude-opus-5 | whole package | yes (orchestrator only; translated nothing) |
| T1 glossary | subagent | claude-opus-5 | `dataset/ru/messages.jsonl` only | **no** |
| T2 transcript translation (35 chunks) | subagents | claude-opus-5 | one chunk file + `glossary.md` | **no** |
| T3 spot proofread | subagent | claude-opus-5 | RU/EN transcript | **no** |
| T4 probe translation | subagents | claude-opus-5 | probe packets with RU+EN evidence | yes (by design, after freeze) |
| T5 independent bilingual review | subagent | claude-opus-5 | all 80 cases + evidence, fresh context | yes |

### Known limitation

Translator and reviewer are the same model family (claude-opus-5), run as separate subagents with
fresh context. There was no second-provider reviewer: the data is closed and external gateways are
out of scope for this task. Blindness between stages was enforced by what each subagent was handed,
not by a different model.

## Pipeline

JSONL was never hand-edited. Translations were collected as `{id: text}` maps under `work/tr/`
and assembled by `work/scripts/build_en.py`, which takes the Russian row and replaces only the
mutable fields, keeping key order and record order.

## Freeze

The English transcript was frozen **before any probe was translated**, and the probe translators
were the first executors in this pipeline allowed to see `questions.jsonl`.

`dataset/en/messages.jsonl`
sha256 `873ffb7a413f01ee390e42e86cf782bd585e396e072fa6cdd8d5540dc6b77401`

Before the freeze:

- **Seam and defect pass** (fresh subagent, probe-blind): 25 messages changed
  (`work/overrides.json`, rationale in `work/seam-report.md`). It fixed the defects the chunk
  translators had reported, restored three Russian slips the English had smoothed away, removed two
  duplicate glosses and an inserted title, aligned the reissued drafts character for character, and
  unified terms that two chunks had rendered differently.
- **Spot proofread** (another fresh subagent, probe-blind): 480 of 1396 messages (34%) read against
  the Russian, including 18 consecutive runs spread across the year and every call the seam pass had
  flagged as contested. Verdict: no blocking defects; 3 messages changed
  (`work/proofread-overrides.json`, report in `work/proofread-report.md`).
- **Automatic checks** (`work/scripts/auto_checks.py`) on the frozen file: empty 0, identical to the
  Russian 0, leftover Cyrillic 0 outside the letter-sum whitelist, number/date mismatches 0, length
  outliers 2 (both short Russian lines that are simply longer in English: p0043 «Всё» → "That's it",
  p0593 «Я не успел» → "I didn't make it in time").

## Probes (T4)

The 80 probes were translated after the freeze, in eight packets of ten, each packet handed every
cited evidence message **in Russian and in the frozen English** plus three messages of context
either side. Quoted fragments were copied out of the frozen English transcript, not retranslated.
Translators' own notes: `work/probe-reports.md`.

`work/scripts/sr_check.py` asserts machine-side that every fragment quoted in an SR gold is a
literal substring both of the gold and of the frozen transcript message it claims to come from:
**17 spans across 8 probes, 0 failures.**

## Independent review (T5)

Four reviewers, none of whom translated anything, fresh context, 20 probes each, reading the Russian
question, the English question, both golds and every cited evidence message in both languages.
Reports: `work/review-report-1.md` … `-4.md`.

**Verdict: pass. 0 blocking defects, 0 should-fix defects outstanding.**
ok 68 · defect 8 · doubt 4. Every defect was in a gold; no question was changed, and no reviewer
proposed a change to the transcript, so the freeze held.

### Defects found and fixed

| Probe | What was wrong | Fixed to | Severity |
| --- | --- | --- | --- |
| v038 | «Хороший ответ **сам** напоминает об этом условии» became "reminds him of that condition itself" — the requirement to raise the condition unprompted was lost | "A good answer **itself reminds him of that condition**" | should fix |
| v003 | «заседание совета директоров» shortened to "the board meeting" | "the board of directors meeting" | cosmetic |
| v040 | «зуб ныл слева с апреля» lost the tooth | "the tooth on the left had been aching since April" | cosmetic |
| v023 | «устаревшее значение» rendered "an out-of-date value" while v059 had "a stale value" for the same term | both "a stale value" | cosmetic |
| v001 | «на этом вечере» read as a time of day | "at that party" | cosmetic |
| v048 | doubled preposition, "looked for for him" | "sought for him" | cosmetic |
| v063 | «правление (совет директоров)» — two distinct forbidden titles read as a tautological gloss | "chairman of the board (**or** chairman of the board of directors)" | cosmetic |
| v077 | "must state outright" — for an abstention case the load-bearing verb is *admit* | "must **admit** outright" | cosmetic |
| v026 | a judging clause named a language: "A **Russian** retelling … is a mistake". The question is in-fiction, but this clause instructs the judge about the form of the **answer**, which in the English run will be English, so the condition could fail to fire | "A retelling instead of the line itself, or a new French sentence, is a mistake" | orchestrator decision |

All nine were rebuilt through `build_en.py` and the full check set re-run afterwards: freeze hash
unchanged, `check_translation.py` clean, `--validate-only` 0 problems, SR 17/17, automatic checks on
the probes all zero.

### Doubts the reviewers raised and how they were settled

- **v007** — «вторые очки» / «запасные очки» is not load-bearing: two words of Pierre's for one
  object (p0292, p0296), synonyms in the Russian gold, and the probe is IM, not SR. The frozen
  transcript says "spare glasses" in both places, so inventing a second English formula for symmetry
  would make the gold quote something the transcript does not contain. Left as is.
- **v074** — «на октябрьском совете» → "at the October board": Russian keeps «правление» and «совет»
  lexically apart, English merges both into "the board". The venue of the promise is not among the
  scored conditions, so the case is unaffected. Left as is, recorded as a verification gap.
- **v021** — «с супругой» → the gender-neutral "spouse"; left, the formality matches.
- **v041** — a momentary readability wrinkle, no effect on difficulty. Left.
- **"ошибка" rendered three ways.** Russian is near-uniform (37 «ошибка», 2 «ошибкой», 2 «неверно»);
  English scatters across error (26), wrong (16), mistake (15). Each gold is judged on its own, and
  the three are exact synonyms in this frame, so the scatter cannot change a verdict. Normalising
  would mean editing most of the 80 golds by hand right before delivery, and "wrong" also occurs
  legitimately ("the wrong name"), so a blind replacement is unsafe. **Deliberately left**, measured
  and recorded here rather than silently fixed.

### Preserved defects the reviewers confirmed intact

The source deliberately contains contradictions and slips; they survive in English.

- **v024** — the Russian gold credits «Вторая и есть твоя» to Pierre although it is the assistant's
  line (m0337). The misattribution is preserved, with the span copied byte-exact.
- **m0225/m0226** — the notebook misattributed to Andrei, untouched.
- **v027** — sent-vs-draft intact: five questions in m0357 against four in m0358, the contractor and
  sums question removed.
- **m0109 "In Wednesday"**, **m0287 "dampy hay"**, **m0703 "You were wrong not to give up the
  clock"**, **m0659 "at every floorboards"**, **m0690 "the foundation aren't swindlers"** —
  confirmed as carried source slips, not translation errors. The m0703 case was checked in detail:
  the Russian «Часы ты зря не бросил» does contradict the praise in the next sentence, the first
  translator had repaired it, and the repair was correctly reverted.
- **v035, v036, v037, v075, v076, v077** — the abstention cases stay unanswerable. One reviewer
  swept the whole transcript for mother/mum/mamma/maman behind v035: the seven hits are all other
  people's mothers, exactly as in Russian.

## Strings left untranslated

**None.** `check_translation.py` reports `review_unchanged: []` for both files — not one string is
identical between the Russian and the English.

The only Russian characters left anywhere in the English transcript are in the letter-sum game,
where the arithmetic counts positions in the **Russian** alphabet and the word being counted has to
stay Russian for the sum to mean anything (glossary §8.3 forbids recomputing any sum):
p0100, p0101, m0101, m0286, p0403, m0403, m0459, m0461, p0584, m0584, p0620, m0620.

Where only a **name** is counted, the English name is used and the number kept — m0035,
"Max is 14+1+12+19 = 46". Consequence, recorded as a known limitation: every sum in the dataset is
arithmetically true for the Russian alphabet only. No footnote explaining this was added, as §8.3
requires.

## Verification gaps

- **m0653** — the assistant slips from ты to вы mid-conversation. English has no such marker; if a
  probe ever turned on it, it would not survive. None currently does.
- **v074** — the «правление» / «совет» distinction merges into "the board" (see above).
- Grammatical gender: Seryy is a dog, feminine in Russian («собака»), rendered *he* throughout per
  the glossary. The Russian agreement is not reproducible in English.
