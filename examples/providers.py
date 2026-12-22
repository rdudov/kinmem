"""Live run through the direct provider adapters. Needs `pip install "kinmem[providers]"` and keys.

Set DEEPSEEK_API_KEY and GEMINI_API_KEY (direct route), or OPENROUTER_API_KEY (the same
models through OpenRouter). Only kinmem.providers.from_env reads them; it also takes model
overrides from KINMEM_SERVICE_MODEL, KINMEM_WRITER_MODEL, KINMEM_READER_MODEL and
KINMEM_STRONG_MODEL. The script sends a fictional conversation to the providers and incurs
charges (a few cents).

It does the whole cycle: an introduction seeds the profile, a conversation is summarized
and queued, the writer adds a profile record from the queue, and after reopening the
database two reads follow. The first gets no search hits, so only the saved record can
supply the cat's name; the second adds search hits for the reader model to compact. Every
model call is printed with its route, finish reason and tokens. The run fails unless every
call succeeded, both reads kept their own path without a fallback, and each answer cites
the turns that mention the cat.
"""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from kinmem import READER, SERVICE, WRITER, ContextCompressor, QueryMemoryStores, WindowSettings
from kinmem.providers import from_env
from quickstart import create_profile
from sqlite_chat import ChatLog

TURNS = [
    "My sister Ana is visiting next week.",
    "I adopted a grey cat last month and named her Pixel.",
    "Work is busy, we ship the new release on Thursday.",
    "I started running again, three times a week.",
    "Pixel knocked a plant off the shelf this morning.",
    "Ana prefers tea, so I bought some green tea.",
    "The release slipped to Monday.",
    "I ran five kilometres today.",
    "Ana's train arrives at noon on Saturday.",
    "Pixel finally sleeps on the sofa instead of under it.",
]


CALLS = []


def show(component, event, **fields):
    if (component, event) == ("kinmem.providers", "call"):
        CALLS.append(fields)
        print(f"  {fields['purpose']}: {fields['provider']} {fields['model']} reasoning={fields['reasoning']} "
              f"max_tokens={fields['max_tokens']} {fields['outcome']} finish={fields['finish_reason']} "
              f"{fields['latency_ms']} ms usage={fields['usage']}")


async def main():
    CALLS.clear()
    gateway = from_env(events=show)
    with TemporaryDirectory() as folder:
        database = Path(folder) / "chat.sqlite3"
        log, uid = ChatLog(database), "u1"
        first = log.append(uid, "2026-05-01", "user", "Please call me Sam.")
        create_profile(log.profiles, uid, first)
        stores = QueryMemoryStores(gateway, log.profiles)
        # A small recent window so this short conversation already has old turns to summarize.
        # The default window keeps 8 to 15 exchanges verbatim.
        compressor = ContextCompressor(log, gateway, log.assistant_id, memory_stores=stores,
                                       window=WindowSettings(min_pairs=4, max_pairs=6))
        history = [first, log.append(uid, "2026-05-01", "assistant", "Nice to meet you, Sam!")]
        for day, text in enumerate(TURNS, start=2):
            history.append(log.append(uid, f"2026-05-{day:02}", "user", text))
            history.append(log.append(uid, f"2026-05-{day:02}", "assistant", "Thanks for telling me."))
        print("Write: summarize the oldest turns, queue them, update the profile")
        await compressor.compress_context_background(uid, history)
        summary = log.get_latest_l1_aggregate(uid)
        records = log.profiles.load_profile(uid)[0]["records"]
        print("Summary:", summary and summary["content"])
        print("Profile records:", [f"{r['subject']}: {r['value']}" for r in records])
        if not summary or len(records) < 2 or log.next_query_memory_batch(uid) is not None:
            raise SystemExit("The write path did not add a profile record; see the calls above")
        log.db.close()

        cat_turns = {turn["id"] for turn in history if "Pixel" in turn["content"]}
        question = "What is my cat called?"
        print("Read after reopening the database, from the profile only")
        log = ChatLog(database)
        reopened = QueryMemoryStores(gateway, log.profiles).for_user(uid)
        result = await reopened.synthesize(question, uid)
        print(result.context)
        check(result, "curated", cat_turns, "The saved profile record")
        print("Read with search hits, compacted by the reader model")
        hits = log.search(uid, "Pixel")
        result = await reopened.synthesize(question, uid, raw_fragments=hits)
        print(result.context)
        check(result, "compact_citation", {hit["id"] for hit in hits}, "The reader")
        log.db.close()
        failed = [f"{c['purpose']}: {c['outcome']}" for c in CALLS if c["outcome"] != "ok"]
        if failed or {c["model_class"] for c in CALLS} != {SERVICE, WRITER, READER}:
            raise SystemExit(f"Not every model class answered successfully: {failed}; see the calls above")


def check(result, kind, sources, what):
    """The read kept its own path and an answer span of `kind` cites only `sources`."""
    if result.path != "synthesized" or result.fallback_reason:
        raise SystemExit(f"Reading fell back ({result.fallback_reason or result.path}); see the calls above")
    if not any(span["kind"] == kind and span["source_ids"] and set(span["source_ids"]) <= sources
               for span in result.provenance):
        raise SystemExit(f"{what} did not answer from the turns about the cat; see the calls above")


if __name__ == "__main__":
    asyncio.run(main())
