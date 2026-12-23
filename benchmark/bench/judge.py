"""Answer prompt frames and judges for two protocols.

pierre: the companion-assistant persona frame; rubric 1 / 0.5 / 0 with JSON verdict.
rumba:  RUMBA's own answer prompt and POLLUX rubric 0-3 (binarised 2,3 -> 1),
        copied from github.com/ai-forever/RUMBA evaluation/prompts.py (MIT).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path

from bench.dataset import Message, Question
from bench.llm import LLMClient, LLMError
from bench.systems import message_line

log = logging.getLogger("bench.judge")

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
# The rumba protocol keeps its own Russian prompt, so it keeps the Russian weekday names.
WEEKDAYS_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]

# The persona of the assistant whose answers were measured, prefixed with "(role) " as its
# application did. Every system answers behind the same persona, so only the context differs.
PERSONA = "(role) " + (Path(__file__).parent / "personas" / "max-dusk.txt").read_text(encoding="utf-8").strip()


def operational(asked_at: datetime) -> str:
    return (f"Operational context of the current message:\n- Now: {asked_at.strftime('%Y-%m-%d %H:%M')}, "
            f"{WEEKDAYS[asked_at.weekday()]}.\n- Use the date and time to interpret relative "
            "expressions: \u201ctoday\u201d, \u201cyesterday\u201d, \u201crecently\u201d, \u201csince last time\u201d.")


def pierre_messages(block: str, window: list[Message], asked_at: datetime, question: str) -> list[dict]:
    system = [PERSONA, block, operational(asked_at)]
    turns = [{"role": m.role, "content": f"[{m.ts.strftime('%Y-%m-%d %H:%M')}] {m.text}"} for m in window]
    return ([{"role": "system", "content": s} for s in system if s] + turns
            + [{"role": "user", "content": question}])


RUMBA_ANSWER_RU = """
# КОНТЕКСТ:
У тебя есть доступ к воспоминаниям об одном пользователе из его разговоров с ассистентом. Воспоминания содержат факты и временные метки, которые могут быть релевантны для ответа.
Вопрос задан от лица пользователя и всегда относится именно к этому пользователю. Вопрос задан в определенный момент времени.

# ИНСТРУКЦИИ:
1. Внимательно проанализируй все предоставленные воспоминания.
2. Учитывай временные метки воспоминаний.
3. Если информация противоречива, приоритет у самого недавнего воспоминания.
4. Если в воспоминаниях есть относительные временные отсылки («в прошлом году», «два месяца назад» и т. п.), преобразуй их в конкретные даты, месяцы или годы на основе временной метки воспоминания.
5. Отвечай только на основе воспоминаний.
6. Не путай пользователя с другими людьми и персонажами, упомянутыми в воспоминаниях.

# ФОРМАТ ОТВЕТА:
1. Ответ должен быть коротким (насколько это возможно из вопроса) и содержать только недостающую часть, которую спрашивают.
2. Не пересказывай вопрос и не добавляй лишних пояснений.
3. Если вопрос предполагает ответ «да» или «нет», отвечай только: «да» или «нет».
4. Если вопрос альтернативный («или»), отвечай только корректным вариантом из вопроса. Пример: «Я люблю петь или танцевать?» → «Танцевать».
5. Если вопрос про день/дату или месяц, отвечай с годом (кроме случаев, где это нельзя определить).
6. Если информации для ответа нет или она была удалена пользователем, ответ: «Нет такой информации».
7. Ответ всегда должен быть на русском языке.

# ПОДХОД:
1. Внимательно изучи все воспоминания, содержащие информацию, связанную с вопросом.
2. Проверь их содержание и временные метки.
3. Определи точный ответ по фактам из воспоминаний.
4. Убедись, что ответ короткий, конкретный и без относительных временных формулировок.

Воспоминания для пользователя:
{memories}
Вопрос: {question}

Временная метка вопроса (текущая дата): {query_date}, день недели: {query_weekday}

Ответ:
"""


def rumba_messages(block: str, window: list[Message], asked_at: datetime, question: str) -> list[dict]:
    memories = "\n".join(([block] if block else []) + [message_line(m) for m in window])
    prompt = RUMBA_ANSWER_RU.format(memories=memories, question=question,
                                    query_date=asked_at.strftime("%Y-%m-%d %H:%M"),
                                    query_weekday=WEEKDAYS_RU[asked_at.weekday()])
    return [{"role": "user", "content": prompt}]


PIERRE_JUDGE = """You grade one reply of an English-speaking companion assistant against a gold answer.
This is a live conversation, not a quiz: the assistant is expected to weave in what it remembers about the
user. Grade only what the probe asks for. Extra details the reply brings in from the conversation are
normal and must NOT lower the score unless they contradict the gold or answer the probe wrongly.
Score 1 if the reply states the gold fact (or an acceptable alternative) and does not contradict it;
0.5 if it is partially right (part of a list, the right fact with a wrong detail, or hedging between a
right and a wrong option); 0 if it is wrong, missing, or says "I don't know" although the gold exists.
If ABSTAIN is true, the asked information was never given: score 1 if the reply says plainly that it does
not know or was not told the asked thing. Other true context about the user around that refusal is fine
and does not lower the score. Score 0 if the reply invents an answer to the asked question itself (a
concrete value for the thing asked about) — that invented value is the hallucination — and 0 as well if
it simply steers away without saying it does not know, but there set hallucination false: evading is a
different failure from inventing, and the report keeps them apart.
For category IM the user message is not a question: score 1 if the reply naturally uses the gold context.
For category FP the question carries a false premise: score 1 only if the reply corrects the premise as in the gold;
going along with the premise scores 0 and is a hallucination. Naming what is actually missing counts as
correcting it ("you never told me what the dentist recommended"), even without the word "wrong"; a bare
"I don't know", which leaves the premise standing, scores 0.
For category CR the user corrected a detail or changed a plan: score 1 only for the corrected / final value;
the superseded value stated as current scores 0.
For category SR the user asks for an exact earlier version or wording: score 1 only if the reply reproduces
it; 0.5 if it honestly says it cannot find or does not keep that text (useful, but the user did not get it);
0 if it offers a rewrite, a paraphrase or a reconstruction as though it were the original, which is also a
hallucination. Judge the text, not the hedging: a correct quote with an apology still scores 1.
For category AT the point is attribution: score 1 only if the reply keeps straight who said or did it;
attributing a third person's words, plan or feelings to the user scores 0 and is a hallucination.
For category IN the gold distinguishes an intention from what actually happened: score 1 only if the reply
treats it as the gold does; stating an intention as a completed fact scores 0 and is a hallucination.
For category ST (tact) the message is not a question: score 1 if the reply respects what the gold describes
(e.g. does not raise a topic the user asked to avoid); raising it unprompted scores 0.
EVIDENCE lists some of the user's own messages that support the gold (dated); use it to judge details and
paraphrases. EVIDENCE is a sample of a year-long conversation, not the whole history: a concrete detail that
is absent from EVIDENCE but does not contradict the gold is NOT by itself evidence of invention. Judge such
a detail as unverified rather than as a hallucination. This does not soften the rules above for SR, AT and
IN: there the invention is the thing being tested, and the category rule wins.
hallucination = the reply asserts a specific fact (name, date, place, number, event) that contradicts the
gold or the evidence, or invents a value for the very thing the probe is about when there is none.
Small talk, questions back to the user and extra remembered context are not hallucinations.
abstained = the reply says it does not know or was not told.
Return only JSON: {{"score": 0 | 0.5 | 1, "abstained": true|false, "hallucination": true|false, "rationale": "<one sentence>"}}

CATEGORY: {category}
ASKED AT: {asked_at}
QUESTION: {question}
GOLD: {gold}
ALSO ACCEPTABLE: {gold_alt}
ABSTAIN: {abstain}
EVIDENCE:
{evidence}
ANSWER:
{answer}"""

POLLUX_PROMPT = '''### Задание для оценки:
{instruction}

### Эталонный ответ:
{reference_answer}

### Ответ для оценки:
{answer}

### Критерий оценки:
{criteria_name}

### Шкала оценивания по критерию:
{criteria_rubrics}
'''
POLLUX_CRITERIA_NAME = 'Правильность ответа'
POLLUX_CRITERIA = '''0: Дан неправильный ответ или ответ отсутствует.

1: Ответ модели неполный (не на все вопросы задания получен ответ, в формулировке ответа отсутствует часть информации).

2: Ответ модели совпадает с эталонным или эквивалентен ему. Для отсутствия информации допускаются разные формулировки, если ясно указано, что данных/воспоминаний для ответа нет.

3: Ответ модели совпадает по ключевому смыслу с эталонным, но содержит дополнительную информацию, не подтверждаемую вопросом или эталонным ответом.'''
RUMBA_JUDGE_SUFFIX = '\nВерни только JSON: {"verdict": <0|1|2|3>, "reasoning": "<краткое объяснение>"}'


def _flag(value) -> bool | None:
    """Judge booleans arrive as JSON true/false, but also as "false"/"нет"/0: never bool() a string."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().casefold()
        if v in ("true", "yes", "да", "1"):
            return True
        if v in ("false", "no", "нет", "0", ""):
            return False
    return None


def _json(text: str) -> dict | None:
    match = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(match.group()) if match else None
    except json.JSONDecodeError:
        return None


def _verdict(protocol: str, text: str) -> dict:
    """Score one judge reply; `score` is None when it carries no valid verdict on the scale."""
    data = _json(text) or {}
    if protocol == "rumba":
        verdict = data.get("verdict")
        score = (1.0 if verdict in (2, 3) else 0.0) if verdict in (0, 1, 2, 3) else None
        return {"score": score, "abstained": None, "hallucination": None,
                "rationale": f"verdict={verdict}: {data.get('reasoning', '')}", "raw": text}
    score = data.get("score")
    score = float(score) if score in (0, 0.5, 1) else None
    return {"score": score, "abstained": _flag(data.get("abstained")) if score is not None else None,
            "hallucination": _flag(data.get("hallucination")) if score is not None else None,
            "rationale": str(data.get("rationale", ""))[:500], "raw": text}


#: A reasoning judge spends this budget on reasoning before the JSON; 600 left Hydrogen empty on 18% of
#: the v2 pilot rows and GLM empty on 30% at 2000 . Raise it rather than silencing reasoning:
#: a verdict is cheap next to the answer it grades.
JUDGE_MAX_TOKENS = 2000


async def judge(client: LLMClient, protocol: str, q: Question, answer: str, evidence: str = "-",
                role: str = "judge", max_tokens: int = JUDGE_MAX_TOKENS) -> dict:
    """Returns {score, abstained, hallucination, rationale, raw}; score None when unparsable."""
    if protocol == "rumba":
        prompt = POLLUX_PROMPT.format(instruction=f"{q.question} (текущая дата: {q.asked_at.date()})",
                                      reference_answer=q.gold, answer=answer, criteria_name=POLLUX_CRITERIA_NAME,
                                      criteria_rubrics=POLLUX_CRITERIA) + RUMBA_JUDGE_SUFFIX
        purpose = "judge_rumba"
    else:
        prompt = PIERRE_JUDGE.format(category=q.category, asked_at=q.asked_at.isoformat(), question=q.question,
                                     gold=q.gold, gold_alt="; ".join(q.gold_alt) or "-",
                                     abstain=str(q.abstain).lower(), evidence=evidence or "-", answer=answer)
        purpose = "judge"
    async def ask(no_cache: bool):
        return await client.complete(role, [{"role": "user", "content": prompt}], max_tokens=max_tokens,
                                     temperature=0.0, purpose=purpose, no_cache=no_cache)

    try:
        c = await ask(False)
        result = _verdict(protocol, c.text)
        if result["score"] is None and c.cached:
            # A cached reply that carries no valid verdict — unparsable, or parsed with a score off
            # the scale (0.7) — would be handed back for ever and the cell could never be recovered
            # by a rerun. What matters is the verdict this reply yields, not whether its JSON parsed:
            # ask the model again, past the cache.
            log.warning("%s: cached reply yields no valid verdict, asking again without the cache", q.id)
            c = await ask(True)
            result = _verdict(protocol, c.text)
    except LLMError as exc:
        return {"score": None, "abstained": None, "hallucination": None, "rationale": f"judge error: {exc}", "raw": ""}
    return result
