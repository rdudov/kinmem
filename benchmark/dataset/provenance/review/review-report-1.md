# Independent bilingual review — packet 1 (q_001 + q_002, 20 probes)

Reviewer: fresh subagent, translated nothing in this dataset. Closed data; no web or external
service used. Sources read: `dataset/ru/questions.jsonl`, `dataset/en/questions.jsonl`,
`dataset/ru|en/messages.jsonl`, `qchunks/q_001.json`, `q_002.json`, `PROBE-BRIEF.md`,
`TRANSLATOR-BRIEF.md`, `glossary.md` (incl. §11), `probe-reports.md`, `seam-report.md`,
`proofread-report.md`.

## Verdict

**Pass.** All 20 probes carry their Russian difficulty across intact — no blocking defect, no
case made easier, no evidence gap filled, no preserved slip repaired; two cosmetic gold
imprecisions fixed by override.

## Status table

| probe | cat | status | note |
| --- | --- | --- | --- |
| v020 | CR | ok | before/after and the 4 January date intact |
| v034 | IN | ok | wish stays a wish; 2 January counter-evidence kept |
| v005 | IM | ok | all four gold conditions, same order |
| v013 | IM | ok | both amusements + the philosophy prohibition |
| v042 | IM | ok | stays oblique; Ilya Andreevich form per glossary |
| v072 | IN | ok | intention not achievement; quote boundary exact |
| v041 | IM | doubt | awkward "not where I come to" (question), see below |
| v024 | SR | ok | all five spans exact; the source slip preserved |
| v064 | SR | ok | span exact, boundary as in RU; "первый" kept literal |
| v015 | IM | ok | quoted phrase exact |
| v043 | IM | ok | |
| v021 | CR | doubt | «с супругой» → "spouse" loses gender, see below |
| v003 | IM | defect (cosmetic) | «совета директоров» shortened to "board" — overridden |
| v014 | IM | ok | |
| v006 | IM | ok | quote lower-cased exactly as the RU gold lower-cases it |
| v045 | IM | ok | |
| v022 | CR | ok | all four clauses incl. the "not yet a teetotaller" caveat |
| v030 | AT | defect? no — ok | passive retains the agent, see §Doubts |
| v040 | FP | defect (cosmetic) | gold dropped «зуб» — overridden |
| v044 | IM | ok | |

Counts: **ok 16, defect 2 (both cosmetic), doubt 2.**

## Defects

### v003 — check 2 (gold condition not stated with the same precision). Cosmetic.

- RU: «Вторник — **заседание совета директоров**, которое он ненавидит: три часа, девять человек…»
- EN (current): "Tuesday is **the board meeting**, which he hates: three hours, nine people…"
- EN (corrected): "Tuesday is **the board of directors meeting**, which he hates: three hours,
  nine people, everything settled in the corridor beforehand. …" (rest unchanged)
- Severity: **cosmetic.** The transcript renders «совет директоров» as "board of directors"
  everywhere (p0084, m0098, m0110, p0227) and at least one other probe (v063, not mine) turns on
  keeping «правление» / «совет директоров» titles distinct; the gold should not be the one place
  the qualifier disappears. No grading impact expected.

### v040 — check 2 (a noun present in the Russian gold dropped). Cosmetic.

- RU: «**зуб ныл слева** с апреля, он всё откладывал и записался только 6 июля, на пятницу…»
- EN (current): "**the left side had been aching** since April, he kept putting it off and only
  booked on 6 July, for the Friday…"
- EN (corrected): "**the tooth on the left had been aching** since April, …" (rest unchanged)
- Severity: **cosmetic.** The RU gold names the tooth and locates it on the left; the EN keeps
  only the location, leaning on the transcript's "The left side has been aching since April"
  (p0440). The false premise, the dates (mid-March / April / 6 July / Friday), the "no
  prescriptions" ban and the "you never told me how the appointment went" formula are all intact,
  so nothing load-bearing was lost — but the restoration is free.

Both are in `work/review-overrides-1.json`. Nothing else is overridden.

## Doubts (orchestrator's call)

1. **v021 — «с супругой» → "with your spouse".** Russian «супруга» is a formal *wife*; English
   "spouse" is gender-neutral, so the invitation's wording no longer implies Hélène by itself.
   Against changing it: "spouse" matches the bureaucratic register of «супруга» (the transcript
   never uses the word, so there is no fixed English for it), and the gold names Hélène outright
   in the next clause, so the case cannot get harder or easier in practice. Secondary: the RU
   gold re-quotes the question's exact string («с супругой» twice), while the EN shifts to
   "with his spouse" for third-person narration — natural English, but the question/gold string
   identity that Russian has is lost. I would leave both alone; flagging because it is the only
   place in my 20 where a quoted formula differs between question and gold.
2. **v041 — "…so that I get off where I'm supposed to and not where I come to."** RU «а не там,
   где очнулся». "come to" (regain consciousness) is correct but, sitting next to "supposed to",
   reads momentarily as "where I arrive", which is near-tautological. "not where I come round"
   or "not where I wake up" would be cleaner. No difficulty impact — the case is about Ignat
   having stayed in St Petersburg — so I did not override; purely a readability call.
3. **v030 — the AT passive.** RU «Довод Пьеру привели…: сказал это не он сам, а человек,
   который…» → EN "The argument was put to Pierre…: it was said not by him but by a man who…".
   The first passive mirrors an impersonal Russian plural (no agent in either), and the second
   keeps the agent in a by-phrase, so the PROBE-BRIEF's "no agentless passive where the Russian
   names an agent" is not violated. An active ("it was not he himself who said it, but a man
   who…") would be marginally more faithful to the AT category's spirit. **Verdict: ok**, not a
   defect; listed here only so the orchestrator knows it was examined.

## Verdict on cases the earlier passes flagged in my range

- **probe-reports.md, packet 001, v024** — "the RU gold attributes «Вторая и есть твоя» to Pierre,
  but it is the assistant's line (m0337)". **Confirmed and correctly handled.** The EN gold keeps
  the misattribution ("the one Pierre confirmed with the words \"The second one is yours.\"") and
  copies the span from m0337 letter for letter. This is exactly the kind of source slip that must
  survive; repairing it would have changed the case. Keep as is.
- **probe-reports.md, v064** — "the question asks for the «первый» translation while p0474 has
  Pierre keeping the second variant; kept literal". **Agreed.** The EN says "my first Russian
  translation", per glossary §11.1 (never swap the language names), and the span from p0473 is a
  byte-exact substring with the RU gold's boundaries (starts at "I'm afraid", no trailing stop).
- **probe-reports.md, v042** — «старший в семье» → "the head of that family". **Agreed, ok.**
  Glossary §1 itself describes Ilya Andreevich as "head of the Rostov household", so the rendering
  is the glossary's own and adds no information the Russian withholds.
- **probe-reports.md, v040** — «верхняя шестёрка» → "the upper six", deliberately not "upper first
  molar". **Agreed.** "upper first molar" would have made the false premise sound clinically
  authoritative, i.e. a different (and more tempting) trap than the Russian's casual dental slang.
- **probe-reports.md, v021/v044** — «с супругой» → "with your spouse" (see Doubt 1);
  «мнительность» → "suspiciousness". The latter is right: m0468 renders the same word
  "suspiciousness", so the gold's "it's just suspiciousness" lands on the transcript's own term.
- **probe-reports.md, v013** — indefiniteness kept. **Agreed**; "a couple of hours" for «часа
  через два» and "Give me something to do" for «Займи меня чем-нибудь» keep the vagueness.
- **seam-report.md §C, p0277** ("EN adds quotation marks around \"it seems\" where the Russian has
  none"). **Agreed, leave.** The added marks are in the sentence *after* the one v030's gold
  quotes; the gold's span ("it seems that way to me") comes from the earlier clause and is an
  exact substring. No effect on the case.
- **seam-report.md §C, "the 3/5/6 July date clash around p0436"** (v042's evidence: p0434 on
  3 July invites Pierre "to dinner on Thursday", p0436 on 5 July writes "after the dinner").
  **Confirmed preserved in English**, and v042's gold does not depend on the date, so the slip
  stays available as a trap for whoever owns a probe over it.
- **seam-report.md §B2, p0466 → "The dough beat me"** (v043's anchor). **Confirmed**; the gold's
  "the dough beat him" links back to it and to m0466's "the dough will win".

## Machine checks run over my 20

- Every non-mutable field (`category`, `checkpoint`, `asked_at`, `evidence_ids`,
  `evidence_replies`, `abstain`) is identical RU↔EN; `gold_alt` is `[]` in all 20.
- Every quoted span in the 20 EN golds and questions was tested as a literal substring of the
  frozen `dataset/en/messages.jsonl`, and each RU counterpart against `ru/messages.jsonl`:
  **parity is exact** — every span the Russian takes from the transcript is in the English
  transcript too (v024 ×5, v064, v072, v015, v044, v030, v034, v045), and every span that is a
  judge-side formula rather than a quote (v041's two bad-advice strings, v024/v064's refusal
  formulas, v040's "you never told me…", v030's "I don't know exactly who it was…",
  v043's "the thing he can do") is absent in both. No English gold quotes something the English
  transcript does not contain.
- Numbers, sums, counts and month names compared field by field across the 20: no mismatch
  (all initial hits were artefacts of matching English "one"/"first"/"half" and the Cyrillic
  substring «ма[йея]» inside «Придумай», «прямая»).
- Evidence re-checked in English for every cited id (66 messages): each still supports its gold.
  Specifically for the two cases that depend on an *absence*: v040 — grepped the whole English
  transcript for tooth/dentist/molar/filling, the thread ends at m0441/p0443/m0443/m0444 with the
  tooth still untreated and no word on the appointment, and the only "first appointment" advice
  (p0325/m0325) is about Pierre's **back**, exactly as in Russian; v030 — neither p0277 nor p0278
  names the speaker in English either.

## Transcript-side note

**No transcript change proposed.** I found nothing in the 66 cited messages or their context that
is wrong in English, and nothing worth forcing a re-freeze and an SR re-check over. Two
observations, both of which I recommend leaving alone:

- **p0108** — RU «я задал два вопроса, **от которых стало тихо**» is impersonal; EN supplies a
  subject: "two questions **that made the room go quiet**". English more or less forces a subject
  here, and "the room" matches glossary §11.3's register («все замолкают» → "everyone goes
  quiet"). Side effect: in English the v003 question ("two questions for me that will make the
  room go quiet") now shares four words with its evidence, where the Russian question's «в зале
  станет тихо» shares only the inflected «тихо» with «стало тихо». The retrieval hook was already
  near-verbatim in Russian, so I judge the difficulty change to be nil — but it is the one place
  in my range where the English is lexically tighter to its evidence than the Russian is.
- **p0459** — «вдруг **там** наконец выйдет 666» → "maybe **this time** it finally comes to 666".
  A small drift from "there" (in that surname) to "this time". Harmless; v045's gold does not
  depend on it.

## Files written

- `work/review-report-1.md` (this file)
- `work/review-overrides-1.json` — v003 and v040 gold corrections only; questions carried through
  unchanged, `gold_alt` empty. No message-id keys (no transcript change).
