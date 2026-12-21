# Choosing models

Map each `ModelCall.model_class` to an endpoint in your gateway. Kinmem does not
contact a provider directly. The names below are the original experiment's routing
labels. They are starting points for evaluation. Availability, aliases and provider
options vary, so use models your gateway actually supports.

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

Set `MemorySettings(raw_history_reader=True, profile_row_selection=False)` when
constructing the registry. Set `deepseek_l1=True` on `ContextCompressor`. For
direct queue processing the corresponding option is `use_deepseek_flash=True`
on `update_from_compression`. The flags select model classes and prompt formats.
The gateway controls the actual provider.

By default the short search note uses `SERVICE`. Without the writer option,
L1 uses `L1_LEGACY` (a plain text summarizer, try your existing low-cost model)
and profile edits use `SERVICE` with a JSON schema. Archive ordering and titles
still use `WRITER`. Optional row selection applies to the dedicated writer.
The default `raw_history_input_tokens` is 100,000, estimated from UTF-8 bytes.
Leave room for the question, system prompt and output in your model's actual window.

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

[Benchmark and limits](BENCHMARK.md) · [Gateway example](../examples/chat_gateway.py)
