"""`ours` gets exactly the context the harness assembled before the recipe moved into kinmem.

The fixture records, for the stub replay of the published dataset, what the benchmark's own
code put before the reply model at commit 995adad. The same replay now goes through
`kinmem.ContextAssembler`; every probe's block, window and citations and every model call
must come out byte for byte the same, so the published `ours` recipe is what the library ships.
"""

import hashlib
import json
import sqlite3
from pathlib import Path

from bench.run import main

BENCHMARK = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((Path(__file__).parent / "data" / "ours_stub_contexts.json").read_text(encoding="utf-8"))


def test_ours_reply_context_matches_the_harness_recipe(tmp_path):
    results = tmp_path / "results"
    assert main(["--config", "stub", "--dataset", str(BENCHMARK / "dataset" / "en"), "--systems", "ours",
                 "--run-id", "ours", "--results-dir", str(results), "--cache", str(tmp_path / "cache.sqlite")]) == 0
    db = sqlite3.connect(results / "ours" / "results.sqlite")
    probes = {qid: hashlib.sha256(json.dumps([text, json.loads(ids), json.loads(window)]).encode()).hexdigest()
              for qid, text, ids, window in db.execute(
                  "SELECT qid, text, source_ids, window_ids FROM blocks WHERE system='ours' ORDER BY qid")}
    calls = db.execute("SELECT phase, qid, role, purpose, input_tokens, output_tokens FROM usage "
                       "WHERE system='ours' ORDER BY id").fetchall()
    assert len(probes) == len(FIXTURE["probes"]) == 80
    assert [qid for qid in probes if probes[qid] != FIXTURE["probes"][qid]] == []
    assert len(calls) == FIXTURE["calls"]
    assert hashlib.sha256(json.dumps(calls).encode()).hexdigest() == FIXTURE["calls_sha256"]
