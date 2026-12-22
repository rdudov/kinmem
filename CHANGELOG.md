# Changelog

Kinmem is alpha software. Releases may break the API and the profile format;
every breaking change is listed here.

## Unreleased

### Breaking

- One configuration. The defaults are now the measured route, and the switches
  between routes are gone:
  - `ContextCompressor(deepseek_l1=...)` and
    `QueryMemorySynthesizer.update_from_compression(use_deepseek_flash=...)` are
    removed. L1 summaries and profile edits always use `WRITER`, with the profile
    first in the edit request, short row handles, no `json_schema` and budgets
    that include reasoning. Remove the argument from your calls.
  - The `L1_LEGACY` model class is removed, together with the `SERVICE` profile
    edit request that sent a JSON schema. Neither route was measured, and the
    host can already map `WRITER` to any model. Drop `L1_LEGACY` from your
    gateway's routing table.
  - `MemorySettings.raw_history_reader` is removed. Search hits are always read
    by `READER` with the long note prompt. The short `SERVICE` note is gone.
- `ContextSource._format_messages_with_timestamps` is removed from the protocol.
  `ContextCompressor.prepare_context` returns the visible messages from the
  host's `context_window` unchanged; format them in the host if needed.
- Archive titles no longer drop the names of frequent profile subjects. They omit
  only the optional top-level profile field `user_name`, which the host sets.
  Add `user_name` to existing profiles if you want the user's own name left out
  of titles.
- Records in the legacy `incremental_observations` section are no longer
  ignored. They load, count toward the size limit and reach the models like any
  other record. Remove them from profiles before upgrading.
