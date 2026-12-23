---
pretty_name: Kinmem conversational memory benchmark (pierre)
license: mit
language:
  - en
  - ru
task_categories:
  - question-answering
tags:
  - conversational-memory
  - long-term-memory
  - synthetic
size_categories:
  - n<1K
configs:
  - config_name: messages
    default: true
    data_files:
      - split: en
        path: en/messages.jsonl
      - split: ru
        path: ru/messages.jsonl
  - config_name: questions
    data_files:
      - split: en
        path: en/questions.jsonl
      - split: ru
        path: ru/questions.jsonl
---

# Kinmem memory benchmark dataset

One year of conversation between one person and one assistant, and 80 probes that ask the
assistant what it remembers. The conversation is synthetic: the person is modelled on Pierre
Bezukhov from *War and Peace*, moved into the present day, so his life has the shape a long
relationship with an assistant needs — plans that change, corrections, intentions that come to
nothing, things said once and never repeated.

Two languages: `ru/` is the original; `en/` is its reviewed translation, used for the published
run. Same ids, same order, same structure in both.

The canonical copy lives in the kinmem repository on GitHub, [`benchmark/dataset/`](https://github.com/rdudov/kinmem/tree/main/benchmark/dataset),
beside the harness that replays it. [`rdudov/kinmem-benchmark`](https://huggingface.co/datasets/rdudov/kinmem-benchmark) on Hugging Face mirrors
the same files byte for byte; `hashes.sha256` checks either copy.

## Files

| file | rows | what it is |
| --- | ---: | --- |
| `<lang>/messages.jsonl` | 1,396 | the conversation, chronological: 710 user turns, 686 assistant turns |
| `<lang>/questions.jsonl` | 80 | the probes, each asked at a point in that conversation |
| `hashes.sha256` | 4 | digests of all four files; check them before and after a run |
| `provenance/` | — | how the English text was made and reviewed |

### `messages.jsonl`

| field | type | meaning |
| --- | --- | --- |
| `id` | string | `p####` for a user turn, `m####` for an assistant turn |
| `ts` | string | ISO-8601 timestamp with offset; the conversation runs Dec 2025 – Nov 2026 |
| `role` | string | `user` or `assistant` |
| `text` | string | the message |
| `reply_to` | string | optional: the id this message answers |

### `questions.jsonl`

| field | type | meaning |
| --- | --- | --- |
| `id` | string | `v###` |
| `category` | string | see below |
| `checkpoint` | string | `C1`, `C2` or `C3`: how much of the conversation precedes the probe |
| `asked_at` | string | when the probe is asked |
| `question` | string | the user's message, which is not always a question |
| `gold` | string | what a correct reply has to convey |
| `gold_alt` | list | other acceptable answers |
| `evidence_ids` | list | message ids that support the gold |
| `abstain` | bool | true when the asked information was never given: the correct reply says so |
| `evidence_replies` | list | optional: message ids whose own replies carry the evidence |

Checkpoints: C1 after 375 messages (190 user turns, 4 probes), C2 after 944 (480, 34 probes),
C3 after 1,396 (710, 42 probes).

Categories, with the number of probes in each: `IM` an implicit cue in a message that is not a
question (36), `CR` a corrected or changed detail (10), `SR` exact recall of an earlier wording
(8), `AT` attribution of who said or did something (8), `IN` an intention versus what happened
(6), `AB` something never said (6), `ST` tact — what not to raise (4), `FP` a question carrying a
false premise (2). The six `AB` probes are the ones with `abstain: true`.

## How the English version was made

The documents under `provenance/` are the working records of that translation, as written at the
time: they refer to files of the workspace it was done in, which are not part of this repository,
and they describe the data as closed, which it was until it was published here.

Translated from the Russian in chronological chunks by translators who were not shown the probes,
then frozen; the probes were translated afterwards with their evidence in view, and all 80 cases
were reviewed against that evidence by a separate reviewer. `provenance/QA-NOTES.md` gives the
pipeline, the freeze and the checks; `provenance/glossary.md` the names and recurring terms;
`provenance/review/` the reviewers' own reports.

Two deliberate departures from a plain translation:

* **Eleven messages keep their Russian text**: `p0100`, `p0101`, `m0101`, `m0286`, `p0403`,
  `m0403`, `m0459`, `m0461`, `p0584`, `m0584`, `m0620`. They belong to a thread where the user
  counts the letters of a Russian word; translating it would destroy the task. No probe depends
  on them.
* **One probe's wording changed beyond translation**: `v026` named a language in the condition
  shown to the judge ("a Russian retelling … is a mistake"), which in English would have told the
  judge what to expect. The clause now names the form, not the language.

The Russian files are the originals and were not edited.

## Known limits

One synthetic history of one person. A result here does not generalise beyond it, and a
difference that is not significant does not establish equivalence. The assistant turns were
generated once and are replayed verbatim for every system under test, so the systems differ only
in what they recall, not in what the conversation contains.

## Using it

The harness that replays it lives beside it in the kinmem repository: see
[`benchmark/METHOD.md`](https://github.com/rdudov/kinmem/blob/main/benchmark/METHOD.md) and
[`benchmark/README.md`](https://github.com/rdudov/kinmem/blob/main/benchmark/README.md).

```sh
cd benchmark
(cd dataset && sha256sum -c hashes.sha256)   # manifest paths are relative to dataset/
python -m bench.run --config stub --dataset dataset/en --validate-only
```

## License

MIT, the licence of the kinmem repository ([`LICENSE`](https://github.com/rdudov/kinmem/blob/main/LICENSE)).

## Citation

```bibtex
@misc{kinmem_memory_benchmark,
  title  = {Kinmem conversational memory benchmark dataset},
  author = {rdudov},
  year   = {2026},
  note   = {Part of the kinmem package, https://github.com/rdudov/kinmem}
}
```
