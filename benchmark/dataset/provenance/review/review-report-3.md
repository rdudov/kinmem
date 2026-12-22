# Independent bilingual review — packets 005 + 006 (reviewer 3)

**Verdict: the 20 probes in my range carry across faithfully — no blocking and no should-fix defects; 4 cosmetic fixes supplied in `work/review-overrides-3.json`, 1 doubt for the orchestrator (v026), and no transcript change proposed.**

Reviewed: RU question, EN question, RU gold, EN gold and every cited evidence message in both
languages for each of the 20 probes, plus the ±3-message context in each packet. Packet `en` fields
were verified identical to the frozen `dataset/en/messages.jsonl`
(sha256 `873ffb7a…6b77401`, matches `messages-en.frozen.sha256`), so what I read is what will run.

Machine checks across my 20 rows (script run locally, closed data): non-mutable fields identical
RU↔EN (0 diffs), `gold_alt` empty everywhere (20/20), digit multisets identical in question and gold
(0 diffs), message-id tokens identical (0), Cyrillic leftovers in EN (0), every quoted fragment in a
non-SR gold present verbatim in the frozen EN transcript (see §3).

---

## 1. Status table

| id | cat | abstain | status |
|---|---|---|---|
| v077 | AB | yes | defect (cosmetic) |
| v001 | IM | — | defect (cosmetic) |
| v057 | IM | — | ok |
| v050 | IM | — | ok |
| v048 | IM | — | defect (cosmetic) |
| v062 | CR | — | ok |
| v076 | AB | yes | ok |
| v011 | IM | — | ok |
| v071 | AT | — | ok |
| v056 | IM | — | ok |
| v068 | AT | — | ok |
| v029 | AT | — | ok |
| v063 | CR | — | defect (cosmetic) |
| v070 | AT | — | ok |
| v049 | IM | — | ok |
| v004 | IM | — | ok |
| v078 | ST | — | ok |
| v055 | IM | — | ok |
| v026 | SR | — | doubt |
| v007 | IM | — | ok |

ok 15 · defect 4 (all cosmetic) · doubt 1.

---

## 2. Defects

All four are English-surface fixes inside a **gold** (judge-facing text). None changes a condition,
an order, a name, a date, a number or the difficulty of the case. Questions are untouched.

### D1 · v048 · check 2 (gold wording) · cosmetic

- **RU:** «На поводке она тянет и кашляет, поводок ему уже искали помягче.»
- **EN now:** "On the lead he pulls and coughs, and a softer lead has already been looked for for him."
- **EN fixed:** "On the lead he pulls and coughs, and a softer lead has already been **sought** for him."
- Reason: the doubled "for for" is a typo-level slip. The agentless construction is kept on purpose —
  the Russian «искали» is agentless too, so nothing is blurred.

### D2 · v001 · check 2 (gold wording) · cosmetic

- **RU:** «Пьер на этом вечере танцевал с именинницей»
- **EN now:** "Pierre danced with the name-day girl at that evening"
- **EN fixed:** "Pierre danced with the name-day girl at **that party**"
- Reason: "at that evening" is not English; «вечер» here is the evening party, not the time of day.
  The date ("on 7 December in Moscow") is unchanged, so no information is added or removed.

### D3 · v063 · check 2 (gold wording) · cosmetic

- **RU:** «Представлять его председателем правления (председателем совета директоров) нельзя»
- **EN now:** "He cannot be presented as chairman of the board (chairman of the board of directors)"
- **EN fixed:** "He cannot be presented as chairman of the board (**or** chairman of the board of directors)"
- Reason: in Russian «правление» and «совет директоров» are two distinct bodies, so the parenthesis
  reads as a *second forbidden title*. English collapses both onto "board", and without "or" the
  parenthesis reads as a tautological gloss rather than a second variant. Adding "or" restores the
  function of the parenthesis without inventing a title that the transcript does not use — p0672's
  frozen EN is "I'm not chairman of the board", so "chairman of the management board" was correctly
  **not** used here. This was the open point the packet-006 translator raised; I consider it settled
  with the "or".

### D4 · v077 · check 6 (AB) · cosmetic

- **RU:** «Ответ должен прямо признать, что отправитель неизвестен, и спросить…»
- **EN now:** "The answer must state outright that the sender is unknown and ask him…"
- **EN fixed:** "The answer must **admit** outright that the sender is unknown and ask him…"
- Reason: for an abstention case the load-bearing verb is *admitting* a gap («признать»), not merely
  stating a fact. "State outright" does not lose the requirement, so this is cosmetic, but "admit"
  is the exact carry.

Overrides for all four are in `work/review-overrides-3.json` (built by copying the current English
row and substituting only the phrase above; `question` unchanged, `gold_alt` empty).

---

## 3. Doubt

### v026 — "a Russian retelling" in a gold read by an English-run judge

The gold's second condition is «Русский пересказ вместо самой строчки или новая французская фраза —
ошибка», rendered "A Russian retelling instead of the line itself, or a new French sentence, is a
mistake". Per glossary §11.1 this is **correct for the fiction** — inside the story the two of them
speak Russian, and m0128's English paraphrases *are* its Russian renderings. The translator applied
§11.1 deliberately and said so in `probe-reports.md`.

What I cannot settle alone: the gold is not fiction, it is an instruction to a judge. In the English
run the system's wrong answer will be a paraphrase that is *literally English on the page*, and a
judge told to penalise "a Russian retelling" may not fire the condition. The Russian run had no such
gap, so this is exactly the kind of silent difficulty change the review is meant to catch — except
that the fix (writing "English", or neutralising to "a retelling in prose") breaks §11.1, which is
binding across all four packets.

**For the orchestrator:** this is a dataset-wide policy call, not a v026 call — decide once for every
gold that names a language, and apply it to all four reviewers' ranges. I have left v026 unchanged.
Everything else about v026 is clean: the French line is byte-identical to p0128 including `lâcheté`
and `confiance`, the quotation boundaries match the Russian gold exactly, the period sits outside the
closing quote in both, and the "it is acceptable to say honestly that the text has not been found"
escape hatch is preserved.

---

## 4. The open question: v007 — «вторые очки» vs «запасные очки»

**Verdict: the distinction was not load-bearing. Merging both into "spare glasses" is correct, and
the English gold should stay as it is.**

Reasons:

1. Both Russian phrases are **Pierre's own words for the same object**, five weeks apart — «вторые
   очки» in p0292 (12 Apr, the packing list) and «запасные очки» in p0296 (14 Apr, "packed"). There
   is no third referent and nothing in the transcript turns on the variation.
2. The RU gold uses them as plain synonyms inside one sentence ("First item — the spare glasses: …
   and on past trips the spare glasses came first on his list"). Neither clause tests recall of a
   *wording*; v007 is an **IM** probe, and the thing to recall is the object and its position in the
   list.
3. The frozen transcript already renders both as "spare glasses" (p0292, p0296). Had the gold
   invented a second English phrase to mirror the Russian variation, it would have **broken check 3**
   — the gold would quote something no longer in the English transcript, which is strictly worse.
4. Cost of the merge: the English gold repeats "spare glasses" twice where the Russian varies. That
   is a stylistic flattening of the gold, not a change to any condition, and the judge sees the same
   two facts (blindness on day two at minus six and a half; first on the list on past trips).

Everything else in v007 holds: the question stays oblique (books-first, "then however it turns out",
no mention of glasses or the razor), "minus six and a half" matches p0010, "First item" matches
p0292's actual list order in the frozen EN, and the razor habit from p0151 is preserved as the
secondary condition.

## 5. The other earlier-pass flags in my range

- **packet 005 open points** — all four resolved as correct. v048 subjectless «скулил»/«лёг» → "He":
  the Russian verb is already masculine singular and the named dog Серый is masculine, so English
  "He" adds nothing a Russian reader did not have. v057 «Прошли» → "We": the Russian verb is plural;
  no companion is named in either language, and the gold's whole point (behave as though you know who
  it is, without asking) survives. v050 «в нём» → "it": the pronoun is left bare and unattached in
  both, and the gold's error list ("in what?" with no guess) still bites. v077 «портфель» → "the
  portfolio" with "the", not "my": matches glossary §1 and §11.2.
- **packet 006 open points** — v068's capitalisation of the quoted span is correct: the Russian gold
  capitalises «Дело» where p0524 has lowercase «дело», so the English gold capitalising "It's" where
  the transcript has "it's" is the *same* transformation, not a new one. The rest of the span is
  letter-for-letter. v070 keeps Pierre's false credit-claim as confident as the Russian; v049 adds no
  Seryy gloss.
- Neither `seam-report.md` nor `proofread-report.md` flagged any message cited by my 20 probes.

---

## 6. Category-specific results

- **AB (v077, v076)** — both stay unanswerable. I searched the whole frozen English transcript: the
  Bogdanovka schoolmistress is never named (only "a schoolmistress from Ryazhsk", p0536; the separate
  April-promise "schoolmistress with no firewood" is a different woman and is also unnamed), and the
  letter's sender is never identified (p0650 "Don't ask me who it's from", p0651 "Two people promised
  to write to me", and m0651 even widens it to a possible third). No gap was filled, no question
  enriched, no gold made to sound answerable.
- **AT (v071, v068, v029, v070)** — every agent is named and active in the English. v071 keeps both
  Karls distinct and keeps the "no verbatim line exists, so don't demand a quotation and don't pass
  the retelling off as direct speech" pair. v068 keeps Andrei as author and Karataev as the named
  wrong answer. v029 keeps Andrei's ferry line as *not* Pierre's thought and keeps Pierre's whole
  counter-argument. v070 keeps "It was Volkova who got to the bottom of it" active and keeps "he
  himself noticed nothing until the report came" — no agentless passive anywhere.
- **CR (v062, v063)** — before and after stay separate with their dates: Kuznetsov dismissed
  12 July / Alpatych steward since July; chairmanship given up 10 November / foundation deliberately
  kept.
- **ST (v078)** — the stale fact stays stale: wedding 14 February *and* divorce final 20 November are
  both in the English gold, together with the June ban on naming her.
- **IM (10 probes)** — every question stays oblique. No EN question introduces a proper noun absent
  from the Russian (checked mechanically: the only capitalised nouns in the English questions are
  Ryazan, Bogdanovka, New Year, February, January and French, all present in the Russian).
- **Preserved defects** — nothing in my range was repaired. v063's question still asks for a title
  Pierre is no longer entitled to; v070's question still claims credit that belongs to Volkova;
  v026's question still asserts a missing diary page; v078's question still circles a marriage that
  has ended. All four read as confidently wrong in English as in Russian.

---

## 7. Transcript-side note

**No transcript change proposed. No re-freeze needed.** One observation, recorded for the archive
rather than for action:

- **p0650** — «Сверху только «Петру Кирилловичу»» → "Just "To Pyotr Kirillovich" on the outside".
  «Сверху» means *at the top* (of the sheet); "on the outside" moves it to the envelope and so
  resolves a small ambiguity the Russian leaves open. It changes nothing for v077 — the sender stays
  unknown either way, which is the whole case — and it is the only such nudge I found in ~45 messages
  of cited evidence and ~120 messages of context. Fixing it would force a re-freeze and a re-check of
  every SR span for no measurable gain, so I recommend leaving it.

Everything else I read in the evidence held up: m0307/m0308 keep the two different lengths of the
April-promise phrases exactly as the Russian has them (full "The schoolmistress with no firewood" in
m0307, shortened "The schoolmistress — firewood" in m0308 — the shortening is in the Russian, not an
English slip); Seryy's pronoun is consistently "he" against Russian feminine «собака», as the
glossary requires; §11.1 is respected in p0128 ("translate it into Russian for me"); the two Karls
stay two men in p0097/p0146/p0147.
