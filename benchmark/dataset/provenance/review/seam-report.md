# Seam-and-defect pass — report (task 651, stage T3)

Output: `work/overrides.json` — **25 messages changed**. Every key verified against
`dataset/ru/messages.jsonl`; digits, line-break count, `**` count and absence of Cyrillic
re-checked for each overridden message.

Probe files were not opened (`dataset/ru/questions.jsonl`, `work/qchunks/`, `PROMPT.md`, `task.md`).

---

## A. Defects already identified

### 1. m0109 — the «в среде / в среду» slip was normalised
RU: «**В среде** ты не председатель и не чей-то компаньон» — the prepositional of *среда*
("environment") where the accusative «в среду» ("on Wednesday") belongs. The second mention,
«Тогда **среда** останется твоей», is correct.
EN had "On Wednesday you aren't a chairman…" / "Then Wednesday stays yours" — slip gone.
**Changed** the first to "**In** Wednesday you aren't a chairman and you aren't anybody's
companion, just a man at a board." Second mention left correct, matching the Russian's own
pattern (slip first, right form later).

### 2. m0703 — repaired self-contradiction restored
RU: «Часы ты зря не бросил. Они, похоже, дисциплинируют лучше любого соперника.» Literally
"you were wrong not to drop the clock", followed by praise of the clock — the Russian says the
opposite of what it means. Translator wrote "You were right not to give up the clock."
**Changed** to "**You were wrong not to give up the clock.**" The following sentence is
untouched, so the English now carries the same contradiction. No-repair rule outranks local
coherence.

### 3. m0466 — «тесто победит» restored
RU: «А тесто победит, когда перестанешь с ним воевать» — the dough wins. Translator resolved it
to "the dough will be conquered". **Changed** to "And **the dough will win** when you stop
making war on it." (p0466 right before it is «Тесто меня победило» → "The dough beat me", so the
literal reading also keeps that link visible.)

### 4. m0508 ↔ m0509 — reissued-draft parity
«Восемнадцать детей впервые сядут за парты» occurs in m0505, m0506, m0508 (chunk 025) and m0509
(chunk 026). The first three read "Eighteen children will sit down at **their** desks for the
first time"; m0509 alone read "at desks".
**Changed m0509** to "at their desks". m0505/m0506/m0508 were already identical and are
untouched. The surrounding invitations were checked word by word: "Dear neighbours", the date
line, "Please confirm your attendance" are all consistent.

### 5. Seryy gloss ×3 → ×1
"Seryy — Grey" appeared at p0563 (chunk 028), m0590 (chunk 030), p0615 (chunk 031).
**Kept p0563** (first appearance, and the one the glossary §4 asks for).
**m0590** → "Seryy is smarter than we are. …" The assistant's play on the name («Серый умнее
нас») still lands: the name has already been glossed 27 messages earlier, and nothing else in the
message depends on the English word *grey*. (Note that p0591's «маленький и серый» → "small and
grey" is an unrelated adjective and was left alone.)
**p0615** → "Seryy needs a softer lead, he pulls and coughs. …" — the RU is a plain dative
«Серому нужен поводок помягче», so removing the gloss leaves a clean sentence.

### 6. фундамент (building) unified on the plural
Chunk 024 had "the foundations" (p0482, m0482); chunk 025 had the singular (m0490, m0491, m0494),
colliding with фонд → "the foundation" (the charity), which appears ~40 times.
**Changed:** m0490 "what matters to them **are the foundations** and the roof"; m0491 "**The
foundations are** concrete, not a confession."; m0494 "is like **the foundations**".
p0482/m0482 already plural, untouched.

### 7. самокопание unified
m0447 "self-examination" (chunk 022) vs m0448 "picking yourself apart" (chunk 023).
**Changed m0447** to "Don't get stuck **picking yourself apart** — it won't bring the money back."
"Picking yourself apart" carries the pejorative force of самокопание that "self-examination"
loses. самобичевание → "self-flagellation" (m0449) and m0391 left distinct and untouched.

### 8. m0673 «портфель» — **examined, left as "portfolio"**
Rejected the briefcase reading. Three reasons: (a) glossary §4 fixes мозаичный/отцовский портфель
→ "portfolio" and tells the translator to keep the echo; (b) m0673 is a direct callback to
p0663/m0663 ten messages earlier ("I went for the portfolio" / "The portfolio isn't just an
object"), and "briefcase" would break it; (c) the Russian is playing on the double sense
(a case you pick up vs. an office you hold) — «Если она ушла вместе с **должностью**» — and
English "portfolio" carries exactly the same double sense. m0411's «Не портфель, а именно папка»
→ "Not a briefcase, a folder specifically" is a different problem (portfolio/folder are
near-synonyms in English and the contrast collapses); left as the translator had it.

### 9. Additions the Russian does not make (§11.2)
- **p0039** — RU «Телеграмма от Василия Курагина», no title. **Changed** "A telegram from
  ~~Prince~~ Vasily Kuragin". Checked every other occurrence of князь/Prince in the file: all 25
  of them have князь in the Russian; this was the only inserted title.
- **m0013** (not p0016) — RU «в нотный магазин **на Кузнецком**». **Changed** to "a sheet-music
  shop **on Kuznetsky**". This is the file's only occurrence of Кузнецкий.
- Also swept for other restorations: "дом на Мойке" (10 occurrences, all "the Moika", none
  expanded), «в Горах» → "at the Hills" vs «Лысые Горы» → "Bald Hills" (correct in all 10),
  Питер → "Petersburg" vs Петербург → "St Petersburg" (one real error, see B3).

### 10. Un-reproduced slips
- **m0347** — RU «следующие час»: plural modifier, singular noun. **Carried**: "they both know
  that for **these next hour** they are definitely together" (plural determiner, singular noun;
  the one-hour duration is preserved).
- **m0282** — RU «ты сначала соглашаешься **не понять с чем**»: an infinitive where the idiom
  «не пойми с чем» wants another form, and it echoes Pierre's own p0281 «один раз не понял чему»
  → "I didn't understand what to". **Carried**: "where you first agree **not understand what to**,
  and then learn not to sign a blank sheet" — keeps the echo with p0281 and the stumble.
- **m0329** — RU «Сиди и ничего не хочу»: imperative followed by a first-person verb.
  **Carried literally**: "**Sit and I don't want anything** — it's a rare guest."
- **p0499** — RU «если жениху ты друг десять лет, а невесте однажды танцевал на именинах»: the
  dative parallel breaks, because «танцевал» cannot take «невесте». The English had repaired it
  to "once danced **with** the bride". **Carried**: "if **to the groom you're a friend of ten
  years, and to the bride you once danced** at a name day?"
- **m0287** — RU «вологое сено», a malformed «волглое». **Carried** as a malformed adjective:
  "Shall I send **dampy** hay or warm floor rugs?" — transparent in meaning, visibly wrong in
  form, and it stays inside the quoted draft letter where the Russian puts it.
- **p0286** — **left**. The RU uses document order, «Кузнецова Владимира Сергеевича», where the
  EN has "Vladimir Sergeevich Kuznetsov". This is not a slip and not an added or removed meaning;
  the glossary §1 prescribes that English form, and m0286's Cyrillic breakdown (Кузнецов 106 +
  Владимир 74 + Сергеевич 97 = 277) is unaffected. Flagged for the reviewer below.
- **p0532** — **left**. «боюсь говорить при людях» is not a one-off slip: «при людях» occurs four
  times (m0247, m0303, p0532, m0536), from both speakers, and all four are rendered "in front of
  people". Introducing a stumble in one of the four would break the "Помнишь, я говорил…" frame
  that p0532 opens with. Noise, not signal.
- **p0536** — **changed, but not as a slip**: «Восемнадцать человек» was rendered "Eighteen
  children", supplying a word the Russian does not have (the invitations use «восемнадцать
  **детей**», the opening-day messages use «**человек**»). Changed to "Eighteen **people**" in
  p0536 and, for the echo, in **m0536** («Восемнадцать человек и два класса»).

### 11. m0413 — «третий час ночи»
«Третий час ночи» is the hour *after two*, which matches the timestamp 02:41; it is neither
«два часа ночи» ("two in the morning", what the English said) nor «три часа ночи». **Changed** to
"it's **gone two** in the morning". m0414, twelve minutes later at 02:53, says «не в три ночи» →
"not at three in the morning" and is left alone — that is a different Russian phrase, and the
chunk now reads as one night drifting towards three rather than as a flat contradiction. The
glossary's passing aside calling m0413 "3 a.m." is a descriptive note, not a fixed phrase.

---

## B. Seams the translators could not see

### B1. Whole-file structural checks (all clean)
- **Digits**: every message's multiset of digit-strings is identical in RU and EN (0 mismatches).
- **Markdown**: line counts, `**`, `---` rules, `- ` bullets, `> ` quotes, numbered lists,
  trailing-double-space hard breaks and `[placeholder]` brackets all match per message
  (0 mismatches across 1396 messages).
- **Reissued drafts / quoted-back lines**: a paragraph-level near-duplicate scan over all 2366
  paragraphs found every RU-identical paragraph pair rendered character-identically in English.
  Verified by hand for all six glossary pairs — m0394/m0396, m0357/m0358, m0545/m0546,
  m0670/m0671, m0505/m0506, m0570/m0571 — plus pairs the glossary does not name: m0220/m0221
  (the letter to Andrei), m0143/m0144 (the toast, with the cut sentence correctly absent from the
  second), m0453/m0454 (the dismissal notice), m0690/m0691 (the advertisement, with the second
  item correctly shortened), m0683/m0686 and m0684/m0686 + p0684 (the two objections written out
  as a chapter). All parity-correct. The only break was m0508/m0509 (§A4).
- **Numbered lists renumbered between versions** (m0357 items 4–5 → m0358 items 3–4) are carried
  correctly.

### B2. §6 / §11.3 fixed phrases — swept, all consistent
Checked every occurrence against the Russian: "I lose everything except my glasses" (p0009,
p0273, p0597); "say no" / the New Year wish and its fulfilment (p0068 ↔ p0421, verbatim);
"propping up the wall" / "blocking the way" (p0021, p0418, m0418); "I'm a guest everywhere";
"a pig knows about oranges"; "an owl in glasses"; "feeling sorry for myself…"; "Every. Tuesday.";
"Tuesday isn't a day of the week any more, it's a genre"; "Sat out Tuesday"; "a nod is as good as
a signature"; "a nobody attached to a surname"; "let's come back to this question/later" (quoted
four times); "just an hour"/"just the one hour"; "hit him by sheer fluke"; "forgive me for that
business"/"and you forgive me"; "the yellow porch"; "they show me the paintwork" (m0313×2,
m0314, m0316 — identical); "capital refurbishment"; "in progress"/"under approval"/"planned"/
"being worked on"; "almost ready"; "without an interrogator's voice"; "trust, but verify";
"don't sign until you've seen the numbers"; "the master"; "meaning isn't found, it's carried,
like buckets" and the final inventory "the buckets, the ferry, someone else's stove, the clock"
(p0709/m0709 against the earlier scenes); "I'm here." (m0045, m0237, m0423) / "I'm here with you"
(m0239, m0644) / "Just be here."/"Just stay."/"Sit with me."/"Sitting."; "Send it and don't
reread it ten times." (m0024, m0193, m0320); "not now — wait till morning" (p0400, m0400, m0476,
p0477); "a pretty move with no plan" (m0124, m0127, m0137, m0252); "the scenery" (~19 places);
"a catalogue of ships"; "the waiting room"/"the wrong train"; "stop living by accident"/"live on
purpose"; "the deed in one corner, the vanity in another" (p0030, m0030, p0254, m0254);
"do people change, or do only the circumstances around them change" (p0125, p0171, p0370, p0467
— each mirrors its own Russian variation); "Circumstances are a developer, not a sculptor";
"cold slime"/oysters/onion soup/"happy as a student"; "the dough doesn't respect me"; "Seryy has
already taken my spot"; one "camp day" a week / "one thing a day done with your hands"
(m0579, p0580, m0580, with "Written down."); Platon's two deliberately different Cossack sayings;
"I'll write to you first" (p0176, m0176, p0239); "it's not what you die for, it's who you're
standing next to" and the bare «рядом» → "next to" (p0524, m0524, p0529, p0530, p0531);
"so there's no way back" (p0225, m0225, p0226, m0226, m0227); "Shave, don't make war" and the two
runners-up (m0412, m0413, p0417/m0417); "window number seven" (p0484, m0484, m0485);
"Hold on."/"You held" (m0043, m0049, p0287, m0287, m0288, m0473, m0561, m0593, m0595);
"nice" (p0164, m0164×2, p0165×2, m0165×2, m0166); "How convenient" (p0295, m0295).
Only two divergences found, both fixed below.

### B3. m0660 — «петербургских дел» rendered "Petersburg", not "St Petersburg"
The glossary reserves bare "Petersburg" for the colloquial «Питер» (m0405, m0406×2 — all correct).
m0660 has the adjective «петербургских», from Петербург; m0406 renders the same adjective
«петербургского адреса» as "the St Petersburg address". **Changed m0660** to "your **St
Petersburg** affairs".
(p0053 "Moscow and Petersburg" and p0405 "Petersburg has become a house where I'm a guest" are
**left**: both are quoted verbatim in the glossary, §8 rule 9 and §6a respectively, as the fixed
English for those two lines.)

### B4. p0477 — «на трезвую голову» rendered "clear head" instead of "sober head"
m0073 and p0334 render the identical Russian phrase as "with a sober head", and p0334/p0335 turn
on it: «Трезвую — в прямом смысле. Я ведь почти не пью с марта» → "Sober — in the literal sense."
p0477 (chunk 024) broke the chain. **Changed** to "I'll answer in the morning, with a **sober**
head."

### B5. m0658 — декорация rendered "a set" where every other instance is "scenery"
Glossary §6e allows "the scenery"/"a set", but all ~19 other occurrences, including the three
other singulars (m0080, m0407, m0542), use "scenery". **Changed** to "the city isn't **scenery**
for you, it's a map with crumbling edges".

### B6. m0385 — the «извиняться перед доской» → «просить прощения у доски» shift
m0384 and m0385 end with a near-repeated paragraph; the Russian varies it in three places, and
the English had carried two of the three ("and what you played"/"what you played", "Then we'll
work out"/"We'll work out") but flattened the verb shift. **Changed m0385's** last clause to
"you started **making your apologies** to the board" — the shift is visible again while the
glossary's binding "apologise" stem (§6a) is kept. m0384 untouched.

### B7. m0424 — quotation boundary on «нет»
RU: «учась говорить **«нет»**». The English dropped the quotation marks, though §10 names «нет»
among the quoted-phrase anchors and m0421 renders the same quoted word as `"no"`. **Changed** to
`learning to say "no"`. The wording itself is the glossary's prescribed §5 rendering and is
otherwise untouched.

### B8. Names, places and chunk boundaries — swept, clean
- Every capitalised form in the English was extracted and compared against the Russian.
  Hélène (all four Russian forms, incl. «Курагиной» → "Hélène's"), Ilya Andreich vs Ilya
  Andreevich (both kept exactly where the Russian puts them), Karl Ivanovich → Karl Fyodorovich
  (the switch falls correctly at p0146, and m0147's childhood-tutor Karl Ivanovich is preserved
  as a separate man), Osip Alexeevich, Yakov Alpatych, Platon, Nikolai/Nikolenka, Volkova,
  Bezukhov Foundation vs Bezukhovsky Foundation, Bald Hills / the Hills, the Moika, Bogdanovka,
  Ryazhsk, Mozhaysk, the Minka, the Paris places. No stray variants.
- §11.1 language names: all ten «русский» and all five "English" occurrences checked — the
  English never says "English" where the Russian says «русский» (p0128, p0169, m0169, p0315,
  p0375, p0473, m0473), and p0363/m0363 really are about the English language.
- All 34 chunk boundaries read as RU+EN quartets (last two of chunk N, first two of chunk N+1).
  No broken anaphora, no dropped thread, no term changing across a boundary. The only boundary
  defect was m0508↔m0509 (§A4).
- Letter-sum breakdowns keep their Cyrillic as §8.3 requires (m0286, p0403/m0403, m0459, m0461,
  p0584/m0584, p0620/m0620) and no sum was recomputed.

---

## C. Examined and deliberately left alone

- **m0089** — RU «**«Пассив»** звучит как **«пассивный»**»; EN `"Liabilities" sounds passive`
  narrows the second quoted span. Left: no callback depends on it (the word occurs only in this
  message), and restoring both quotes would make the English assert a sound-likeness that is
  false in English while the Russian's is real.
- **p0277** — EN adds quotation marks around `"it seems"` where the Russian has none. Left: the
  marks are doing grammatical work (turning a verb into a noun) that the Russian gets from case
  morphology.
- **подвиг** — "a feat" in m0056, p0199, m0200, m0298, p0599, m0599; "heroism" in p0411, p0538,
  m0538; "no heroics" in m0331. Both are defensible in their contexts, the word is in neither §6
  nor §11.3, and unifying would mean rewriting ten messages across eight chunks. Flagged below.
- **сутки** — "a day" (m0016, p0072, p0238, m0238) vs "twenty-four hours" (m0406, p0558, p0559,
  m0559, m0560). Contextually right in both groups ("he's a day old" vs "twenty-four hours on a
  bench"); left.
- **Title formatting** — book titles are quoted in m0037 and italicised in m0368/m0697, while the
  Russian uses « » in all three. The glossary italicises titles in its own tables and explicitly
  italicises *Water Lilies*; a formatting difference only, no semantic effect. Left.
- **p0435 «Отказываться я… не умею»** → "I can't turn things down" vs p0197 «не умею отказывать»
  → "I can't refuse anyone". Different Russian verbs; both correctly avoid the "say no" that §6a
  reserves for «нет». Left.
- **m0653** — the assistant's вы-slip is not reproducible in English (recorded by chunk 033 as a
  verification gap). Left.
- **p0597** — Russian feminine gender for собака against English "he" (§4). Not reproducible.
  Left.
- Contradictions, wrong attributions and memory denials the glossary §8.7 protects (m0225/m0226
  attributing the notebook to Andrei; m0273's Mitya at the shop counter; p0605/p0606; Карл
  Иванович → Карл Фёдорович; Фонд Безуховых vs Безуховский фонд; the 3/5/6 July date clash around
  p0436; m0690's number mismatch) were all left untouched, as were the date and sum errors.

---

## D. For the independent reviewer

1. **The three carried slips that read as translation errors** — m0329 "Sit and I don't want
   anything", m0347 "for these next hour", m0282 "you first agree not understand what to". These
   are deliberate, modelled on m0659's "at every floorboards". If the reviewer's judgement is that
   any of them is noise rather than a probe anchor, reverting is a one-line change.
2. **m0287 "dampy hay"** — the invented adjective is the weakest of the carried slips, and it sits
   inside an assistant-drafted letter where a typo is least expected. The Russian «вологое» has
   the same property.
3. **m0413 "gone two in the morning"** — chosen over the glossary aside's "3 a.m." because
   «третий час ночи» plus ts=02:41 support the after-two reading. If the probe was written from
   the glossary aside rather than from the Russian, this is the one change that would be wrong.
4. **p0286 name order** — left as "Vladimir Sergeevich Kuznetsov" while the Russian has the
   document order «Кузнецова Владимира Сергеевича» and m0286's breakdown follows that order.
   A reviewer may prefer "Kuznetsov Vladimir Sergeevich" there.
5. **m0673 "portfolio"** — rejected the briefcase change; the reasoning is in §A8 and worth a
   second opinion, since the task brief leaned the other way.
6. **подвиг** — the one genuine cross-chunk term divergence left in place (§C). Unifying it is
   mechanical if the reviewer wants it; "a feat" is the better default.
7. **p0053 / p0405 "Petersburg"** — kept because the glossary quotes those exact English
   sentences, even though §3 would give "St Petersburg". Worth confirming that the glossary's
   quoted lines were intended as binding.
