# Benchmark

Everything needed to understand and repeat the measurement behind
[`../docs/BENCHMARK.md`](../docs/BENCHMARK.md).

| | |
| --- | --- |
| [`METHOD.md`](METHOD.md) | the method: systems, judging, statistics, token accounting, limits |
| [`dataset/`](dataset/README.md) | the conversation and the 80 probes, in English and Russian, with their digests and the record of the translation |
| [`bench/`](bench) | the harness: replay, host, systems, judges, report |
| [`audit.py`](audit.py) | the completeness checks a run must pass before its numbers are quoted |
| [`results/en-2026-12-22/`](results/en-2026-12-22/README.md) | the published run |
| [`tests/`](tests) | the harness's own tests |

This directory is not part of the `kinmem` package: it is not in the wheel, and
[`requirements.txt`](requirements.txt) installs nothing into it. The package itself keeps no
runtime dependencies.

## Offline, in a minute

Deterministic stub models: no key, no network, no cost. It proves the wiring, never the quality
of anything.

```sh
cd benchmark
pip install -e .. -r requirements.txt
(cd dataset && sha256sum -c hashes.sha256)   # manifest paths are relative to dataset/
python -m bench.run --config stub --dataset dataset/en --validate-only
systems=ours,full,no_memory,window,compressed,plain_search,plain_fts
python -m bench.run --config stub --dataset dataset/en --systems "$systems" \
    --run-id smoke --results-dir ../.bench --cache ../.bench/cache.sqlite
python audit.py ../.bench/smoke "$systems" --smoke
python -m pytest tests
```

Add `emb_rag,emb_facts` after `pip install -r requirements-emb.txt` (and a CPU PyTorch build).

A paid run needs a configuration of your own: copy [`config.example.toml`](config.example.toml),
point each role at your endpoint and export the key it names. `METHOD.md` has the commands and
what to record with the result.
