# Models

Each stage of Kinmem's work calls the model that suits it. Every `ModelCall` names a model
class, and your gateway maps each class to a model. Selection needs a
fast model that copies IDs exactly, writing needs a cheap reasoning model, reading search hits
needs a long context, and compaction needs a careful summarizer.

## Recommended routing

This is the routing the [benchmark](BENCHMARK.md) measured, and the default of
`kinmem.providers`:

| Class | Stages (`purpose`) | Model | Reasoning |
| --- | --- | --- | --- |
| `SERVICE` | choose records and events for a reply (`memory_query_select`), rows from the archive (`memory_archive_select`), archive topics before an edit (`memory_archive_lookup`) | Gemini `gemini-3.1-flash-lite` | minimal |
| `WRITER` | summarize old turns (`context_compression_l1`), edit the profile (`memory_profile_update`), optional row selection (`memory_profile_select`), rank and title archive blocks (`memory_profile_eviction`, `memory_profile_eviction_titles`) | DeepSeek `deepseek-flash` | low |
| `READER` | write a note from search hits (`memory_raw_compact`) | Gemini `gemini-4-hydrogen` | low |
| `STRONG` | compact long stories (`memory_history_compaction`) | Gemini `gemini-4-neon` | low |

The answer to the user is not a Kinmem call: keep your own answer model. The benchmark used
`gemini-4-neon`. The [purpose table](REFERENCE.md#model-calls-by-purpose) lists every call
with its token budget and expected reply.

## Ready adapters: `kinmem.providers`

```sh
python -m pip install ".[providers]"    # in a source checkout; adds aiohttp
export DEEPSEEK_API_KEY=... GEMINI_API_KEY=...   # or only OPENROUTER_API_KEY
```

```python
# Fragment: the gateway for QueryMemoryStores and ContextCompressor.
from kinmem.providers import from_env

gateway = from_env()
```

`from_env` calls the providers directly, without an intermediate service. It picks one of two
presets, each fixing provider, model, reasoning level and a token reserve for reasoning per
class:

| Class | `MEASURED_ROUTES` (direct) | `OPENROUTER_ROUTES` | Reasoning | Reserve |
| --- | --- | --- | --- | ---: |
| `SERVICE` | `gemini` · `gemini-3.1-flash-lite` | `google/gemini-3.1-flash-lite` | minimal | 0 |
| `WRITER` | `deepseek` · `deepseek-flash` | `deepseek/deepseek-v4.1-flash-1214` | low | 0 |
| `READER` | `gemini` · `gemini-4-hydrogen` | `google/gemini-4-hydrogen` | low | 0 |
| `STRONG` | `gemini` · `gemini-4-neon` | `google/gemini-4-neon` | low | 4,096 |

`OPENROUTER_ROUTES` sends the same models through OpenRouter for a host that has only an
OpenRouter key; `deepseek-v4.1-flash-1214` is the build DeepSeek serves as `deepseek-flash`.
All direct names are public model IDs of their providers (checked 2026-12-22).

### Environment variables

Read **only** by `kinmem.providers.from_env` (and therefore by
[`examples/providers.py`](../examples/providers.py), which calls it). The core library never
reads the environment.

| Variable | Effect |
| --- | --- |
| `DEEPSEEK_API_KEY` | Key for DeepSeek. With `GEMINI_API_KEY`, selects `MEASURED_ROUTES`. |
| `GEMINI_API_KEY` | Key for Gemini. |
| `OPENROUTER_API_KEY` | Key for OpenRouter. Used when the two direct keys are not both set. |
| `KINMEM_SERVICE_MODEL` | Replaces the model of `SERVICE`; provider, reasoning and reserve stay. |
| `KINMEM_WRITER_MODEL` | Same for `WRITER`. |
| `KINMEM_READER_MODEL` | Same for `READER`. |
| `KINMEM_STRONG_MODEL` | Same for `STRONG`. |

For anything else pass `routes=` with your own `Route(provider, model, reasoning,
reserve_tokens)` per class. [Reference: `kinmem.providers`](REFERENCE.md#kinmemproviders)
lists every name.

### Reasoning budgets

These providers count reasoning inside the output limit. A reasoning model left at its
default level (high for DeepSeek and these Gemini models) can spend the whole budget on
reasoning and return nothing. The library's `WRITER` (6,096 and 12,000 tokens) and `READER`
(5,096) budgets already include that headroom, as measured, so their reserve is 0. Compaction
was not measured; its route adds 4,096 tokens. A reply cut at the limit is returned as
received and logged with its finish reason; an empty cut reply is logged as
`reasoning_exhausted`, which means the reserve is too small.

### Structured output

Only the two `SERVICE` selection calls send a JSON schema. Gemini receives it as
`responseJsonSchema`, OpenRouter as a non-strict `response_format.json_schema`. DeepSeek has
no schema output, so the schema is not sent there. The library parses every JSON reply
itself, bare or inside one Markdown code fence.

## Your own gateway

Implement `async complete(call: ModelCall) -> ModelReply`
([rules](REFERENCE.md#modelgateway-protocol)). Map each `call.model_class` to a model your
endpoint supports and set the reasoning level there: `ModelCall` has no reasoning field.
Route by `call.purpose` if one class needs to be split. Preserve confirmed outages and
Retry-After with `ModelFailure` so they pause queue work without spending edit attempts.

## What the defaults already fix

There is one configuration and no switch between routes. L1 summaries and profile edits go to
`WRITER`; the profile comes first in the edit request so consecutive batches share a cached
prompt prefix; rows are addressed by short handles; edit replies are plain JSON without a
schema. Search hits are read by `READER`. `MemorySettings()` leaves the writer's row selection
off and gives the reader 100,000 estimated input tokens: leave room for the question, system
prompt and output in your reader's window.

## Before you change a model

1. Replay withheld conversations in each language you support. Include corrections, real
   changes, assistant suggestions, uncertain plans and messages where the past adds nothing.
2. Grade blind, with fresh paraphrases. Track wrong attribution and unneeded recall, not only
   missed facts. Read errors against the original messages.
3. Measure per class: input and output tokens, timeouts, `dropped` batches and their reasons,
   and latency without cache hits. A cheaper model can cost more if retries or longer prompts
   erase its price advantage.

[Reference](REFERENCE.md) · [Benchmark](BENCHMARK.md) · [Back to Kinmem](../README.md)
