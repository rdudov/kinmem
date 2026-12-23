# Benchmark

How close can memory get to reading the whole conversation, and at what cost? One synthetic
year of chat (1,396 messages, 710 from the user) was replayed into each system, and the same
80 probes were asked at three points of the year. The same answer model wrote every reply; two
model judges scored them.

![Six memory approaches: score and answer-model input per probe](benchmark.svg)

**Score** is the mean share of available points over the English and Russian versions of the
conversation and both judges. **Answer input** is what the answer model read per probe; token
counts come from the English run.

The approaches in the chart, top to bottom: the entire history up to the probe in the prompt;
Kinmem (profile, stories and conversation search, assembled by `ContextAssembler`); SQLite
full-text search; vector search over messages; extracted facts with embeddings; a rolling
summary. A seventh approach, keyword search, is left out of the chart because its result is
close to full-text search: it scored 59.1% with 5,612 answer-input tokens per probe. All but
the entire history also show the same recent window.

Every system started from empty storage. Kinmem's first profile was built after the first
three weeks of the conversation (96 messages, 48 from the user) by its initial load,
`ProfileBootstrap`, as an application does when it enables memory for a user who already has
a history; from then on the profile writer updated it after each summary.

With Kinmem the answer model reads 17.8× fewer input tokens than with the entire history.
Kinmem's own writing and recall run on [other models](MODELS.md), on every user turn and every
probe, so over the whole run it used more input tokens in total than the entire history did. The
[run reports](../benchmark/results/) count tokens by phase (writing, recall, answer).

The dataset, the systems, the judges, the statistics and the limits are in
[`benchmark/METHOD.md`](../benchmark/METHOD.md).
The dataset itself, in English and Russian, is in [`benchmark/dataset/`](../benchmark/dataset/README.md)
and mirrored on Hugging Face as [`rdudov/kinmem-benchmark`](https://huggingface.co/datasets/rdudov/kinmem-benchmark).

[Models](MODELS.md) · [Back to Kinmem](../README.md)
