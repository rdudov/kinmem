# Choosing models

Different stages need different models, not one strong model for everything. Each
`ModelCall.model_class` is a route: selection needs a fast structured-output model,
writing needs a cheap reasoning model, reading search hits needs a long context.

`kinmem.providers` (extra `kinmem[providers]`) has this routing ready. `from_env()`
builds a gateway that calls the providers directly; `MEASURED_ROUTES` repeats the
measured route and `OPENROUTER_ROUTES` sends the same models through OpenRouter. Every
route fixes the provider, the model, the reasoning level and a token reserve for
reasoning, for all calls of its class:

| Class | Direct (`MEASURED_ROUTES`) | OpenRouter (`OPENROUTER_ROUTES`) | Reasoning | Reserve |
| --- | --- | --- | --- | --- |
| `SERVICE` | Gemini `gemini-3.1-flash-lite` | `google/gemini-3.1-flash-lite` | minimal | 0 |
| `WRITER` | DeepSeek `deepseek-flash` | `deepseek/deepseek-v4.1-flash-1214` | low | 0 |
| `READER` | Gemini `gemini-4-hydrogen` | `google/gemini-4-hydrogen` | low | 0 |
| `STRONG` | Gemini `gemini-4-neon` | `google/gemini-4-neon` | low | 4,096 |

All four direct names are public model IDs of their providers (checked 2026-12-22).
DeepSeek serves `deepseek-flash` with the build OpenRouter lists as
`deepseek-v4.1-flash-1214`. The providers count reasoning inside the output limit, and
a reasoning model left at its default level (high for DeepSeek and these Gemini
models) can spend the whole budget on reasoning and return nothing. The library's
`WRITER` and `READER` budgets already include that headroom, as measured, so their
reserve is 0. Compaction was not measured; its route adds 4,096 tokens. A reply cut at
the limit is returned as received and logged with its finish reason; an empty cut
reply is logged as `reasoning_exhausted`.

Structured output: Gemini receives the schema as `responseJsonSchema`, OpenRouter as a
non-strict `response_format.json_schema`. DeepSeek has no JSON schema output
(`json_object` only), so the schema is not sent there; the library parses JSON replies
itself. Only `SERVICE` selection sends a schema.

With your own gateway, map each class to a model your endpoint supports and pass the
reasoning level yourself; `ModelCall` carries no reasoning field.

## What each stage needs

| Stage | Route | Starting recommendation |
| --- | --- | --- |
| Query preparation and search | Host | Reuse an existing small model call for search terms or use a scoped search index. |
| Select cards, events and archive topics | `SERVICE` | A fast structured-output model such as `gemini-3.1-flash-lite`. Test exact copying of IDs. |
| Compress a search result into a note | `READER` | A long-context reader such as `gemini-4-hydrogen` with low thinking. Check source attribution and abstention. |
| Summarize old turns | `WRITER` | Start with `deepseek-flash` on low reasoning. Check dates, negation and conditional plans. |
| Update the profile, rank archive blocks and title them | `WRITER` | Start with `deepseek-flash` on low reasoning. Test edits on near-full profiles and malformed output handling. |
| Compact long stories | `STRONG` | Try a high-fidelity summarizer such as `gemini-4-neon`. This route was configured but the measured run logged no separate compaction calls. |
| Generate the final reply | Host | Keep your existing answer model fixed when comparing memory variants. The experiment used `gemini-4-neon`. |

## Match the measured routing choices

The defaults are the measured route; no option switches it. `ContextCompressor` and
`update_from_compression` always use the writer route: L1 summaries and profile edits go
to `WRITER`, the profile comes first in the edit request so consecutive batches share a
cached prompt prefix, rows are addressed by short handles, and replies are plain JSON
without `json_schema`. The writer budgets (6,096 tokens for L1, 12,000 for edits and row
selection) include reasoning. Search hits are read by `READER` with the long note prompt.
`MemorySettings()` leaves row selection off, as measured. Archive lookup and memory
selection use `SERVICE`.
The default `raw_history_input_tokens` is 100,000, estimated from UTF-8 bytes.
Leave room for the question, system prompt and output in your model's actual window.

The gateway can inspect `call.purpose` to distinguish `memory_archive_lookup`
(`SERVICE` before a write) from `memory_profile_select` (optional `WRITER`
row selection). Archive lookup and profile edits accept a complete JSON object
either bare or inside a single Markdown code fence with an optional `json` tag.
A blank or invalid archive reply is a failed attempt of the batch (`archive_lookup_failed`). A successful lookup can
explicitly return `{"archive_topic_ids":[]}` when no archive data is needed.

## Evaluate before switching models

1. Replay withheld conversations separately in each supported language. Include
   corrections, changes that really happened, assistant suggestions, uncertain
   plans and messages where past context adds nothing.
2. Use fresh paraphrases and blind grading. Track incorrect attribution and
   unnecessary recall alongside missed facts. Review errors against the original
   messages rather than trusting a high mean score.
3. Measure per-role input, output, timeout rates, rejected edits, pending batches
   and latency without cache hits. Smaller models can be expensive when retries
   or longer prompts erase their price advantage.

[Benchmark and limits](BENCHMARK.md) · [Provider example](../examples/providers.py)
