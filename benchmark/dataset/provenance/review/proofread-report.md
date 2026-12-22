# Spot proofread — report (task 651, stage T4)

**Verdict: the translation is sound and should be frozen; no blocking defects, 2 should-fix and 1 cosmetic
name-consistency slip, all three supplied in `work/proofread-overrides.json`.**

Probe files were not opened (`dataset/ru/questions.jsonl`, `work/qchunks/`, `PROMPT.md`, `task.md`).
The English read was the current built `dataset/en/messages.jsonl`, which already carries all 25 seam
overrides (verified: 25/25 present).

---

## 1. What was read

**480 distinct messages (34 % of the file) read line-by-line against their Russian originals.**

373 of them as 18 runs of consecutive messages, spread Dec 2025 → Nov 2026:

| run | messages | what it covers |
|---|---|---|
| p0001–m0012 | 24 | first contact, the name-forms, the five letters, the mnemonic |
| p0040–m0049 | 20 | the father's illness, death, the funeral speech |
| p0062–m0073 | 22 | New Year, the wish, Anatole's "just an hour" |
| p0113–m0127 | 29 | the engagement, the thread on the shoulder, "do people change" |
| p0164–m0176 | 26 | Paris, the quarter, "nice", the onion soup, Andrei's promise |
| p0206–m0218 | 24 | the challenge, the duel at Sokolniki, the nausea |
| p0243–m0255 | 26 | initiation, rhetor, the lodge speech, deed vs vanity |
| p0302–m0313 | 24 | the painted school, the promises notebook, the sugar works |
| p0356–m0366 | 22 | "in progress"/"under approval", the five questions, Rome, the dough |
| p0371–m0376 | 11 | the Hélène ban, Geneva, the French speech |
| p0419–m0429 | 22 | the wish fulfilled, the French diary line, the move to Povarskaya |
| p0471–m0481 | 21 | the foundation charter, the diary line in Russian, the night letter |
| p0523–m0532 | 20 | Borodino, "standing next to", the reconciliation with Dolokhov |
| p0556–m0562 | 14 | Katya, the night in the police station, the camp |
| p0574–m0584 | 22 | the fire camp, "Pyotr", the camp day, Platon's cough, Mozhaysk = 81 |
| p0628–m0638 | 22 | the 28th birthday, the clock and the scarf, Bald Hills |
| p0669–m0672 | 8 | the resignation and both drafts |
| p0702–m0709 | 16 | the last chess game, the book, the closing inventory |

Plus ~107 messages read individually: every item the seam pass listed for the reviewer; all six
glossary-named reissued-draft pairs plus m0505/m0508/m0509 and m0690/m0691; the longest assistant
messages (m0406, m0250, m0670, m0261, m0325, m0411, m0086, m0307, m0287, m0317, m0394/m0396, m0595,
m0704); and the glossary's load-bearing singletons (m0035 Max = 46, m0083/m0094 "Echo", m0286/m0459
letter sums, p0146/m0147 the two Karls, p0605/p0606 the misattributed saying, p0225/m0226 the
notebook, m0532 the memory denial).

Whole-file machine checks run on top of the reading, all clean: digit multisets (0 mismatches),
newline / `**` / `- ` / `---` / `> ` / `#` counts (0), Cyrillic outside the letter-sum breakdowns (0
beyond the 11 messages §8.3 requires), month names (0), weekday names (0), exclamation marks (7 = 7),
ellipses (0), hedge markers across 11 Russian hedges (0 real drops after inspection), relative-time
markers (0 real), final-punctuation (0 real), «не А, а Б» negation order (0), and a scan for
customer-service register ("happy to", "I apologise", emoji) which returned only in-character hits.

---

## 2. Defects

### D1 · p0053 · «Петербург» rendered bare "Petersburg" · **should fix**

Glossary §3 reserves bare **Petersburg** for the one colloquial «Питер» and prescribes **St
Petersburg** for Петербург. The file follows that rule everywhere else: 14 messages contain one form
or the other, and all 12 Петербург occurrences outside p0053/p0405 are "St Petersburg", all 3 Питер
occurrences are "Petersburg". m0405 and m0406 hold both forms side by side and get every one right.
The seam pass left p0053/p0405 alone because §8 rule 9 and §6a happen to quote those two English
sentences with the bare form — but those quotes illustrate *vagueness* and *"I'm a guest everywhere"*,
not place-name spelling, and §3 is the specific, categorical rule ("**the one** colloquial «Питер»").
Two isolated exceptions to an otherwise perfect 12/12 pattern read as oversights, not as policy.

Corrected text:

> Now I have a house on the Moika, estates in Ryazan province, a sugar works in Ryazhsk and some property in Moscow and St Petersburg I haven't even seen. All of it lands on a man who until yesterday was living in a rented flat and can't read a balance sheet. And not the faintest idea what to do with it, apart from a vague feeling that I'm responsible for something now.

### D2 · p0405 · same · **should fix**

> Decided: I'm moving to Moscow, to my father's house on Povarskaya, at the beginning of July. St Petersburg has become a house where I'm a guest.

(Risk, stated plainly: if the probe gold answers were written from the glossary's quoted English
sentences rather than from §3, D1/D2 are the one pair of changes in this report that would be wrong.
This is the same class of risk the seam pass flagged for m0413. Reverting them is a two-key deletion
from `proofread-overrides.json`.)

### D3 · m0109 · «за доской» rendered "at **a** board" once out of three · **cosmetic**

«за доской» occurs at m0109, m0110 and m0123; m0110 and m0123 both have "at the board", m0109 has "at
a board". The indefinite article is also the only place in the file where "chairman" and "board" sit
in the same sentence, so "a man at a board" can be misread as a board meeting — the exact opposite of
what the Russian says. Fixing only the article; the seam pass's "In Wednesday" slip is kept.

Corrected text (full message):

> Now that's more serious than two questions at a meeting. Time has appeared that you chose yourself, rather than time you were seated into. In Wednesday you aren't a chairman and you aren't anybody's companion, just a man at the board. That's a rare luxury.
>
> Watch that chess doesn't become one more place where you "must". If you lose to Karl Ivanovich — don't make excuses. If you win — don't get proud. Play because it's the game you're looking forward to. Then Wednesday stays yours and doesn't turn into another obligation. This is exactly the case where the day you look forward to matters more than the result you walk out with.

### Noticed, deliberately **not** overridden

- **m0359** "Exactly a week is an answer too." — «Ровно через неделю — это тоже ответ» is elliptical in
  English ("Exactly a week **later**…"), but nothing is lost and "exactly a week" is preserved. Not a
  defect; I am not confident enough that the fuller form is better.
- **p0654** «вчера был не собой» → "the day before I hadn't been myself". "Yesterday" is more literal,
  but the clause is iterative ("never once woke up with the feeling that…"), where English idiom takes
  "the day before". Still relative, nothing resolved to a date. Leave.
- **Book-title typography** — m0037 renders « » titles as `**"…"**`, m0368/m0697 as `*…*`. The glossary
  contradicts itself here (§5 italicises, §10 says « » → straight double quotes), the `**` counts match
  the Russian in both, and nothing semantic turns on it. Agree with the seam pass: leave.
- **азарт** → "recklessness" (p0704, m0704 ×3) loses the gambling-thrill sense that links Pierre to
  Dolokhov, but it is internally consistent, not in the glossary, and "recklessness" is defensible.
- **m0089** narrowed quote span, **p0277** added quotes, **p0286** name order, **подвиг**
  "a feat"/"heroism" — examined; I reach the same conclusion as the seam pass in each case (reasons
  under §3 below for p0286).

---

## 3. The contested calls

**I disagree with one of the thirteen: p0053 / p0405 "Petersburg" (D1/D2 above). Everything else is
right as it stands.**

### The carried slips

1. **m0329 — "Sit and I don't want anything" · keep.** «Сиди и ничего не хочу» welds a second-person
   imperative to a first-person verb; the English welds exactly the same two things. In both
   languages the trailing "— it's a rare guest" lets the phrase be read as a name for the state, which
   is what makes the stumble survivable rather than merely broken. Faithful.
2. **m0347 — "for these next hour" · keep.** Plural determiner + singular noun mirrors «следующие
   час»; the one-hour duration is intact. The cleanest of the carried slips.
3. **m0282 — "you first agree not understand what to" · keep, with a reservation.** This is the
   weakest of the carried slips and the one I would revert if any were reverted — not m0329 or
   m0347. A Russian reader decodes «не понять с чем» instantly as a malformed «не пойми с чем»; the
   English is close to unparseable on first pass. Against that: it preserves the echo with p0281 "I
   didn't understand what to", and any smoother English stumble would break that echo, which is the
   thing a probe would actually test. Minor side-effect worth recording: p0281 has dative «чему» and
   m0282 instrumental «с чем», and the English flattens both to "what to", so the echo is *more*
   exact in English than in Russian. Harmless. Keep.
4. **m0287 — "dampy hay" · keep.** «вологое» is a malformed «волглое»: meaning transparent, form
   visibly wrong, and it sits inside the assistant's drafted letter. "dampy" has all three
   properties. That a typo is least expected inside a drafted letter is not an argument against it —
   the Russian puts it in exactly the same place.
5. **p0499 — "to the groom you're a friend of ten years, and to the bride you once danced" · keep.**
   The broken dative parallel («невесте … танцевал») is the slip; "once danced **with** the bride"
   was a repair.
6. **m0659 — "at every floorboards" · keep.** «от каждого половицы» is gender disagreement; English
   has no gender, and number disagreement is the nearest available analogue. Precedent for the other
   carried slips, and well chosen.
7. **p0536 / m0536 — "Eighteen people" · keep (correct fix).** The invitations say «восемнадцать
   **детей**», the opening-day messages «восемнадцать **человек**». Supplying "children" in p0536
   erased a distinction the Russian makes twice. The echo fix in m0536 is right too.

### The other contested calls

8. **m0109 — "In Wednesday" · agree.** Independently confirmed: «среда» in the *environment* sense
   does occur elsewhere (m0576 «бумаги и обиды — твоя среда» → "your element") and is handled
   separately and correctly, while «Тогда среда останется твоей» two sentences later is unambiguously
   the weekday (cf. m0123 «Среда уже твоя» → "Wednesday is yours already", p0109 «шахматы по
   средам»). So «В среде» is a case slip and "In Wednesday" carries it at the right pitch. (One
   sub-edit proposed inside this message — D3, the article only.)
9. **m0466 — "the dough will win" · agree.** «победит» is third person singular with «тесто» as its
   subject; "the dough will be conquered" was a repair, and it also broke the link back to p0466
   «Тесто меня победило» → "The dough beat me".
10. **m0703 — "You were wrong not to give up the clock" · agree.** «Часы ты зря не бросил» literally
    says he was wrong *not* to drop it, and the very next sentence praises the clock. The Russian
    contradicts itself; the no-repair rule outranks local coherence, and the translator's "You were
    right not to" quietly removed a contradiction §8.7 protects.
11. **m0413 — "it's gone two in the morning" · agree, strongly.** There is corroboration the seam
    report did not cite: **p0044 already renders «В четвёртом часу» as "Sometime after three"** — the
    same Russian *Nth-hour = after (N−1)* convention, present in the dataset from December and
    untouched. Rendering m0413 as "3 a.m." would contradict both p0044 and the 02:41 timestamp. The
    glossary's §6h aside calling m0413 "3 a.m." is prose describing *where the three engraving lines
    recur*, not a prescribed English string — unlike §5/§6, it is not in a fixed-phrase table.
12. **m0673 — "portfolio" · agree; the briefcase change was rightly rejected.** Three reasons hold up
    on re-reading: §4 fixes портфель → "portfolio" and asks for the echo; m0673 calls back to
    p0663/m0663 ten messages earlier ("I went for the portfolio" / "The portfolio isn't just an
    object"); and English "portfolio" carries the same object/office double sense the Russian plays
    on — the English even keeps "post" for «должность» in the next clause, so the pun is live rather
    than lost. m0411's "Not a briefcase, a folder specifically" is a different referent (a gift
    suggestion) with no callback anywhere, and "Not a portfolio, a folder" would collapse in English.
    Leave both.
13. **p0053 / p0405 — "Petersburg" · disagree.** See D1/D2.

### Also checked from the reviewer list

- **p0286 "Vladimir Sergeevich Kuznetsov"** (Russian has document order «Кузнецова Владимира
  Сергеевича») — **leave.** English has no document-order convention that a reader would register as
  such; §1 prescribes this exact form; and m0286's breakdown keeps the Cyrillic in document order, so
  nothing in the arithmetic depends on p0286's word order.
- **подвиг** — "a feat" (m0056, p0199, m0200, m0298, p0599, m0599) vs "heroism" (p0411, p0538, m0538)
  vs "no heroics" (m0331) — **leave.** Each is contextually right, the word is in no fixed-phrase
  table, and unifying would mean rewriting ten messages across eight chunks for no probe-visible gain.

---

## 4. What I could not judge

1. **Whether the glossary's quoted English sentences were meant as binding strings.** §3 and §8 rule 9
   conflict over p0053, §3 and §6a over p0405, §5 and §10 over book-title typography, and §6h's "3
   a.m." aside against §8.1 over m0413. I resolved all four by treating the dedicated rule tables
   (§3, §10, §8.1) as normative and the illustrative quotes as prose, and I acted only where the rest
   of the file already votes 12-to-2 for the table (D1/D2). If the orchestrator knows the quotes were
   authored *after* the English and copied from it, D1/D2 should be reverted.
2. **The two non-reproducible markers** — the assistant's вы-slip in m0653 and the feminine gender for
   «собака» against English "he" in p0597. Both are genuinely impossible in English and I had no
   better compensation to offer than the chunk authors did; they remain recorded verification gaps.
3. **Whether m0282's stumble is legible enough to anchor a probe.** It preserves the right thing but
   at the cost of readability; that trade-off needs someone who has seen the probes.
4. **Nothing about the probes themselves** — questions.jsonl, qchunks/, PROMPT.md and task.md were not
   opened, so none of the above is informed by what is actually being asked.

---

## 5. Output

`work/proofread-overrides.json` — **3 messages**: `p0053`, `p0405`, `m0109`.
Each is the complete English text for that id, built from the current built English so the seam
pass's edits are preserved. Validated: parses as JSON, all ids exist in the dataset, every digit
multiset matches the Russian, newline and `**` counts match the Russian, no Cyrillic, and each value
differs from the current text. No dataset file was edited by hand.
