# Changelog

## Unreleased

- Added bounded processing and durable retry information for committed profile batches.
  A drain interrupted during model preparation leaves a retry deadline and preserves the
  batch failure count. The single-batch API keeps per-call timeouts.
- Profile writes, history compaction, and eviction ranking and naming require a complete
  JSON object with unique keys. Compaction preserves a history on rejection. Eviction can
  fall back to age ordering and technical titles.
