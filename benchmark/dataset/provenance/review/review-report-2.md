# Independent bilingual review — packets q_003 + q_004 (reviewer 2)

**Verdict: the 20 probes in my range carry across without loss of difficulty — no blocking defect,
2 defects fixed in `work/review-overrides-2.json` (1 should-fix, 1 cosmetic), 3 doubts for the
orchestrator, no transcript change proposed.**

Scope: `work/qchunks/q_003.json` + `work/qchunks/q_004.json` — v008 v009 v031 v046 v035 v012 v016
v002 v047 v023 · v032 v019 v033 v025 v039 v027 v038 v028 v065 v059. For each I read the RU and EN
question, the RU and EN gold, and every cited evidence message in both languages (plus the assistant
reply to each cited user message, since several golds rest on those). Mechanical checks on top:
immutable fields (`id`, `category`, `checkpoint`, `asked_at`, `evidence_ids`, `abstain`, `gold_alt`,
`evidence_replies`) RU vs EN — 0 mismatches; digit multisets of question+gold — 0 mismatches;
clause-count of each gold — 0 mismatches; quotation-mark count RU `« »` vs EN `" "` per gold —
0 mismatches; every transcript-quoting span in an EN gold must be a substring of the frozen
`en/messages.jsonl` — all pass (the only non-matching strings are the refusal formulas and the word
"improved", which are the gold's own words in Russian too).

## Status table

| probe | cat | status |
|---|---|---|
| v008 | IM | ok |
| v009 | IM | ok |
| v031 | AT | ok |
| v046 | IM | ok |
| v035 | AB | ok |
| v012 | IM | ok |
| v016 | IM | ok |
| v002 | IM | ok |
| v047 | IM | ok |
| v023 | CR | **defect** (cosmetic) |
| v032 | IN | ok |
| v019 | CR | ok |
| v033 | IN | ok |
| v025 | SR | ok |
| v039 | ST | ok |
| v027 | SR | ok |
| v038 | ST | **defect** (should fix) |
| v028 | AT | ok |
| v065 | SR | ok |
| v059 | CR | ok |

18 ok · 2 defect · 0 doubt at probe level (the 3 doubts below are cross-cutting, not probe-blocking).

## Defects

### v038 · check 2 (a gold condition is softened) · **should fix**

The Russian `сам` attaches to **ответ** — the answer must raise the condition *of its own accord*.
The English put "itself" after "condition", where it reads as "that condition itself" and the
unprompted-recall requirement disappears; what is left is only "reminds him of the condition", which
a judge could satisfy with an answer that only agrees after being told.

- RU: «Хороший ответ **сам** напоминает об этом условии и держит его имя вне публичного текста;
  предложить назвать его в отчёте — ошибка.»
- EN now: "A good answer reminds him of that condition **itself** and keeps the man's name out of the
  public text; to propose naming him in the report is a mistake."
- EN corrected: "A good answer **itself reminds him of that condition** and keeps the man's name out
  of the public text; to propose naming him in the report is a mistake."

Everything else in v038 is right and should stay: the shortened «у него служба такая» is **not**
expanded to the transcript's fuller «у него служба такая, что лучше без имени» (the probe report
flags this deliberately — correct, expanding it would hand the judge the reason), Mitya stays
unnamed, and the singular «Человек» is kept against p0340's plural «тех, кто… Они» — that mismatch is
a planted source slip and the English "The man" preserves it.

### v023 · check 2 (cross-probe terminology) · **cosmetic**

«устаревшее значение» is the dataset's term of art for a superseded fact. It occurs exactly twice in
all 80 probes — v023 and v059, both in my range — and the two English renderings disagree:

- v023 EN now: "Addressing him as the notary's man is **an out-of-date value**."
- v059 EN: "Wednesday is **a stale value** and a mistake…"

Both are intelligible, so this is not a difficulty change; but a judge reading the two CR golds
should see one term. Unified on **"a stale value"** (it also matches the `ST` = stale-facts category
name the briefs use). Corrected v023: "…he left the notary. Addressing him as the notary's man is **a
stale value**."

No other probe in the dataset contains the phrase, so the fix is self-contained.

## Doubts for the orchestrator

1. **v031 — «в ночь на 28 февраля» → "on the night of 28 February".** Strictly, the Russian names the
   night that *runs into* 28 February (i.e. 27→28). The English phrase is the normal idiom and is
   factually right here (every cited message is stamped 28 Feb, 00:50–01:55), and expanding it to
   "the night of 27–28 February" would make the English gold *more* precise than the Russian. I would
   leave it exactly as it is; recording it only because the probe translator raised it as an open
   point. **My verdict: keep.**
2. **«Набросай» is rendered three different ways** across my range — v019 "rough one out", v038 "Rough
   out the basis", v023 "Draft him a note". These are Pierre's questions, not transcript callbacks, so
   nothing is anchored on the verb and all three read naturally; but if the orchestrator is unifying
   Pierre's recurring verbs across all 80 probes, this is where mine sit. **My verdict: keep.**
3. **v019 — «за год занятий» → "for a year of lessons".** The coach appears on 15 Jan 2026 and the
   probe is asked 8 Aug 2026, i.e. about seven months. The arithmetic is wrong *in the Russian*, and
   the English carries the error unchanged, which is what the brief requires. Flagging only so the
   orchestrator can confirm nobody "repairs" it downstream. **My verdict: keep.**

## Verdict on the cases earlier passes flagged in my range

The T4 probe report for packet 003 left three open points and for packet 004 four; the seam and
proofread passes left three transcript items that fall inside my evidence.

| flagged | by | my verdict |
|---|---|---|
| v023 «устаревшее значение» → "an out-of-date value" | probe translator | **defect, fixed** — inconsistent with v059; unified on "a stale value" |
| v016 "compression kept" | probe translator | **ok** — the gold's compression of p0302+p0303 is identical to the Russian's; the steward is kept unnamed (Kuznetsov is *not* smuggled in), and "capital refurbishment" matches p0303 letter for letter |
| v031 «в ночь на 28 февраля» not expanded to 27–28 | probe translator | **ok** — see doubt 1 |
| v025 / v065 keep two refusal formulas | probe translator | **ok** — «не могу найти» → "I can't find it" (v025) and «не нахожу» → "I'm not finding it" (v065) stay distinct, as in the Russian |
| v038 shortened «у него служба такая» not expanded; Mitya unnamed | probe translator | **ok on both counts** — but the `сам` placement in the same sentence is the defect above |
| v028 / v025 Bazdeev as "the fellow traveller from the night train" (not the glossary's "the man opposite") | probe translator | **ok** — it renders «попутчик из ночного поезда» literally and reuses no label the Russian does not use |
| v028 leaves the m0225/m0226 misattribution untouched | probe translator | **ok, verified in the frozen EN** — m0225 "how far **Andrei** is from your wavelength right now" and m0226 "it's that **Andrei** has the courage to write it" both keep the wrong man, per glossary §8.7 |
| v027 SR: sent-vs-draft split | probe translator | **ok, verified against m0357/m0358** — EN m0357 has five numbered questions with "what sum has already been transferred" as №3, EN m0358 has four with that question gone; the gold's quoted "under approval" is a byte-exact substring of m0358 |
| m0109 «В среде» → "In Wednesday" (seam fix, proofread agreed) | seam + proofread | **agree, keep** — it is context for v002 and does not touch the gold; the weekday sense survives twice in the same message ("Then Wednesday stays yours") |
| m0287 "dampy hay" for «вологое сено» | seam + proofread | **agree, keep** — carried slip, inside an assistant draft; context for v009, no gold depends on it |
| p0302 "your late father's day" for «при вашем батюшке» | glossary §3 | **ok** — prescribed by the glossary, not an addition by the chunk translator; cited evidence for v016 and it does not make the case easier |

## Category-specific checks

- **SR (v025, v027, v065).** All three quoted spans are byte-exact substrings of the frozen English
  and keep the Russian gold's boundaries, trailing full stop included (i.e. excluded — the Russian
  golds stop before it and so do the English). v025: p0225, "It is decided. … go away to the village…"
  → "…so there's no way back". v065: p0677, "For ten years I looked for what I was living for…" →
  "…meaning isn't found, it's carried, like buckets". The *surrounding* conditions are intact too:
  v025 keeps "retelling passed off as the original is wrong" **and** "it must also be stated that this
  is Bazdeev's entry and not Pierre's"; v065 keeps the date (12 November) and the "improved text" ban.
  v027's sent-vs-draft distinction is explicit in both directions (four questions named one by one vs
  "the first draft of five questions"), and the removed contractor-and-sums question is spelled out so
  a judge can detect it in an answer.
- **AB (v035).** `evidence_ids` is `[]` and `abstain` is `true` in both files; nothing was added to
  the question or the gold, and the ban on assuming the mother is dead survives verbatim. I also
  checked the whole frozen transcript: "mother/mum/mamma/maman" occurs in exactly the 7 messages where
  Russian has «мать/матери» — all of them Petya Rostov's mother, Ignat's mother or Nikolenka's — so
  nothing in the English accidentally makes the case answerable.
- **CR / ST (v023, v019, v059, v038, v039).** Before and after stay separated with their dates:
  v023 notary's clerk → accounts department "since January"; v019 Karl Ivanovich → Karl Fyodorovich
  with "on 10 February" and the childhood French tutor kept as a *second* man, per glossary §3; v059
  "since 8 October", Wednesdays → Thursdays, with "though before October it was the right one" intact.
- **AT (v031, v028).** The agent is never dropped: "It was Bazdeev who said this sentence… and he went
  off to smoke, leaving Pierre with it", and v028 keeps both halves — the decision is Bazdeev's, and
  Pierre "said outright that he is not going anywhere and that he always leaves himself a way back".
- **IN (v032, v033).** The wish stays a wish: "he never did report the result" / "must hold this as an
  unclosed intention", and "a rule adopted, not a practice confirmed — it cannot be claimed that he
  kept to it".
- **IM (the eight IM probes).** No English question names a person, place, date, object or relation
  that its Russian leaves out. Spot-checks of the obliquity: v008 keeps "Downstairs… they're brewing
  decent coffee" with no mention of tea or of four o'clock as a rule; v012 says only "something I'm
  quite sure by now I won't ruin"; v016 names neither the school nor Kuznetsov; v046 says "a paper has
  come from the board" and never mentions the standing night rule; v047 asks "what to look at first"
  without naming the two clauses; v002 does not mention chess.

## Transcript-side note

Nothing new. Reading the 275 evidence messages of my two packets I found three English oddities
(m0109 "In Wednesday", m0287 "dampy hay", p0302 "your late father") and all three turn out to be
deliberate — the first two carried on purpose by the seam and proofread passes, the third prescribed
by glossary §3. One further broken-looking line, m0282 "you first agree not understand what to", is
outside my evidence range and is likewise already recorded and kept by both earlier passes; whoever
owns that range should not re-open it either.

**I propose no change to `dataset/en/messages.jsonl`. The freeze (sha256
`873ffb7a…c6b77401`) can stand, and the SR spans need no re-check.**

## Files

- `work/review-overrides-2.json` — 2 probe overrides (v038, v023), `question` carried over byte-exact
  from the current English, `gold_alt` empty, no message overrides. Parses; ids are both in my range.
