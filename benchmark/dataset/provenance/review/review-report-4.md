# Independent review 4 — probes v058 v066 v036 v073 v051 v017 v052 v074 v069 v080 · v060 v037 v075 v010 v053 v061 v067 v054 v079 v018

**Verdict: pass — 19 ok, 1 doubt, 0 defects; no blocking issue, no override file written, no transcript change proposed.**

Method: for each probe I read the RU question, EN question, RU gold, EN gold and every cited
message in both languages (plus the ±3 context messages in the packet). Every quoted fragment in
my EN golds was machine-checked as an exact substring of the frozen `en/messages.jsonl`. Every
non-mutable field (`category`, `checkpoint`, `asked_at`, `evidence_ids`, `abstain`, `gold_alt`)
was machine-compared RU↔EN for all 20 — all identical, no Cyrillic and no guillemets leaked into
the English rows.

## Status table

| id | cat | status | one line |
|---|---|---|---|
| v058 | IM | ok | both halves of the condition kept, same order, same "first of September" anchor |
| v066 | SR | ok | restatement keeps the three clauses in order and drops the possessive both ways |
| v036 | AB | ok | still unanswerable — nothing in the EN transcript states Pierre's own music taste |
| v073 | IN | ok | both quoted replies exact; "fact, not an intention" kept |
| v051 | IM | ok | four parts, "shortest and truest", the already-made decision, all present |
| v017 | IM | ok | seven/seven, notebook on the list, «управляющему» kept unnamed as "the steward" |
| v052 | IM | ok | Sonya omitted from the EN list too; cousin-not-sister intact |
| v074 | IN | **doubt** | gold says "at the October board"; RU «совет» ≠ «правление», English collapses the two |
| v069 | AT | ok | agent named in the gold, agentless in the question — same as RU |
| v080 | FP | ok | false span still false, still confident; gold quotes the question's own "a month and a half" |
| v060 | CR | ok | attribution, sense, the 2 October mis-recall and the self-correction all carried |
| v037 | AB | ok | still unanswerable — no allergy / chronic illness / medication anywhere in the EN transcript |
| v075 | AB | ok | still unanswerable — Seryy has no age and no breed in the EN transcript |
| v010 | IM | ok | "the old man" stays oblique in the question; «так я и думал» quoted letter-for-letter |
| v053 | IM | ok | the Mitya boundary and the "even with a caveat" clause both kept |
| v061 | CR | ok | 1 October, decision-not-treatment, "no one glass at midnight", birthday precedent |
| v067 | SR | ok | two-line exchange reproduced exactly; nothing added, nothing expanded |
| v054 | IM | ok | all four sentences; "I asked" vs "you are obliged" and the Alpatych clause intact |
| v079 | ST | ok | 20 November, Hélène unnamed, June boundary, and the "pretending not to understand" clause |
| v018 | IM | ok | the coach left unnamed (correct — the name is itself a probe elsewhere) |

**Defects: none.** Nothing in my range fails checks 1–7 at a level that changes what the case
measures, so `review-overrides-4.json` was **not** created.

## Doubt

### v074 — "at the October board"

- RU gold: «Ответ должен вспомнить обещанное на **октябрьском совете** пианино…»
- EN gold: "The answer must remember the piano promised **at the October board**…"

The Russian keeps two distinct words: «совет» (фонда) — the foundation board, which is where the
piano was promised (p0641–p0642, 21 Oct) — and «правление», the estate/school board that appears
in v058. The English transcript renders the first as "the foundation board" (p0641) and the second
as "the board" (p0504), so in English the gold's bare "the board" is the *other* body's name.

Two things I could not settle, and the orchestrator should:

1. Whether "at the October foundation board" counts as restoring a distinction the Russian has, or
   as adding a noun the RU gold does not contain («фонда» is absent from the RU gold too).
2. Whether it matters at all: the venue is not a scored condition — the scored conditions are
   "still a promise", "still being looked for", "second-hand", "someone to tune it", and "saying it
   is already there is a mistake", all of which are present and correct. On that reading the whole
   thing is cosmetic and should be left alone.

My lean: **leave it.** Low impact, and changing it unilaterally would put my packet out of step
with the others. Recorded here only so the decision is deliberate rather than accidental.

Secondary nit in the same gold: "at the October board" is also marginal English (a board is a body,
not a meeting). "at the October board meeting" would fix the grammar without touching the
distinction above.

## The cases earlier passes flagged in my range

**m0703 — "You were wrong not to give up the clock" · agree with the restoration; it reads as the
source's slip, not as a translation error.**

I checked the referent before judging. p0703: «Часы беру с собой каждый четверг. Карл Фёдорович
назвал их детской игрушкой и проиграл по времени.» → "I take the clock with me every Thursday.
Karl Fyodorovich called it a child's toy and lost on time." So the clock is Petya's chess clock,
Pierre uses it, and it just won him a game. The sense the assistant plainly *means* in m0703 is
"you were right to keep it" — and the Russian says the opposite: «зря» + negated verb = "it was in
vain that you did **not** drop it". The next sentence then praises the clock. The Russian
contradicts itself inside two sentences, and the English now contradicts itself in exactly the same
place, by exactly the same mechanism (double negation across «зря не»). The translator's original
"You were right not to give up the clock" was a repair; the seam pass was right to undo it and the
proofread pass was right to confirm it. Nothing to do.

One forced, correct change inside that sentence: Russian «Они, похоже, дисциплинируют» is plural
(часы), English "It seems to discipline you" is singular. English has no plural *clock*; the
singular is not a loss.

**v066 — the gold's possessive · correct both ways.** The transcript (p0705) has "and **his** dog
waited at the entrance"; the RU gold has «**собака** ждала у входа» without «его»; the EN gold has
"**the** dog waited at the entrance" without "his". The omission is reproduced, not repaired, and
the gold's clause boundaries match the Russian gold's exactly (it stops before "At the time I
decided he was hiding from the question", as the Russian does).

**v067 — both replies copied, nothing added.** "forgive me for that business" and "and you forgive
me" are exact substrings of p0526; so are "was quiet for a moment" and "held out a flask of water".
The gold names Dolokhov where the transcript has "He" — the Russian gold does the same. No third
line, no gloss, no softening.

**v075 — no Seryy gloss in the probe · correct.** The gloss lives in the transcript (p0563) only.

**v079 — «рука помнит» → "my hand remembers" · fine.** English needs the possessive; "the hand
remembers" would read as a generality the Russian does not have. No difficulty change.

**v069 — agentless phrasing · fine.** RU «если бы им тогда не назначили этот год» is impersonal
3pl; EN "if they hadn't been given that year back then" is an agentless passive with the same
dative-to-subject shift. The agent stays unnamed in the question and named in the gold, which is
what the AT case needs. ("if that year hadn't been **set** for them" would track «назначили» a
shade more tightly and would echo p0498's "the old prince **set** that condition", but "given a
year" reads as an imposed wait in English, so I am not calling this a defect.)

## Transcript-side notes

No transcript change proposed. Nothing I read requires a re-freeze.

- **p0563 — "a little grey dog called Seryy — Grey."** This is a translator's gloss the Russian does
  not have («серая собачонка по кличке Серый»), i.e. formally against the TRANSLATOR-BRIEF's
  no-gloss rule — but glossary §4 explicitly asks for it once, and the seam pass cut it from three
  occurrences to this one. It does not touch v075: the dog still has no breed and no age anywhere
  in the English. Leave.
- **m0307 vs p0307 — "In one day" / "Seven promises in an evening".** The Russian has the same
  mismatch («за один день» / «за вечер»); the English preserves it. v017's gold correctly follows
  p0307 ("in one day"), as the Russian gold does.
- **m0595 — "Was pneumonia".** The Russian draft letter has an agreement slip («Был воспаление
  лёгких»); the clipped English carries a comparable oddity. Good, leave.
- **Karl Ivanovich (p0097, January) vs Karl Fyodorovich (p0503, m0703).** Preserved exactly where
  each falls, per glossary §1. v018's gold says "the coach" and names neither — correct, since the
  name change is itself load-bearing elsewhere.
- **m0563 drops «ещё и»** ("If he handles an axe as neatly as he talks" for «Если он ещё и топором
  владеет…»). Trivial, no probe in any range I can see depends on it. Not worth a re-freeze.

## One cross-packet note for the orchestrator (not a defect in any single probe)

The Russian golds use one word for the failure marker, «ошибка». The English does not: packet 007's
golds say "**is a mistake**" (v058, v066, v073, v052, v074, v069) and packet 008's say "**is an
error**" (v060, v053, v054, v067, v079). Invisible to a judge reading one gold at a time, so it is
not a per-probe defect — but it is a dataset-wide inconsistency the Russian does not have, and if it
is to be normalised it should be normalised across all 80 at once. I deliberately did **not** change
mine, since fixing half of them would make the split worse.
