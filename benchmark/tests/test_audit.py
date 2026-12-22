"""`audit.py` refuses a run that cannot be compared, and accepts one whose failures were closed."""

import json
import subprocess
import sqlite3
import sys
from pathlib import Path

BENCHMARK = Path(__file__).resolve().parents[1]
SYSTEMS = "ours,window"
QUESTIONS = [{"id": "v1", "checkpoint": "C1"}, {"id": "v2", "checkpoint": "C1"}]


def build_run(root: Path, *, failures=(), closed=True, orphan=False) -> Path:
    """A minimal finished run of two systems and two probes, with the failures a resume leaves."""
    dataset = root / "dataset"
    dataset.mkdir(parents=True)
    (dataset / "questions.jsonl").write_text("\n".join(json.dumps(q) for q in QUESTIONS), encoding="utf-8")
    run = root / "run"
    (run / "snapshots/main/ours/C1").mkdir(parents=True)
    (run / "snapshots/main/ours/C1/queue_state.json").write_text(
        json.dumps({"pending": 0, "dropped": 0, "drain_stops": [], "profile": True, "incomplete": False}))
    db = sqlite3.connect(run / "results.sqlite")
    db.executescript("""
        CREATE TABLE results (user, system, qid, category, checkpoint, abstain, asked_at, memory_chars,
            memory_tokens, recall_ms, recall_calls, evidence_block, evidence_context, answer, answer_in,
            answer_out, score, abstained, hallucination, rationale, judge_raw, note);
        CREATE TABLE judge2 (user, system, qid, score, rationale);
        CREATE TABLE expected (user, system, qid);
        CREATE TABLE replay (user, system, checkpoint, messages, user_turns, seconds);
        CREATE TABLE failures (ts, user, system, qid, stage, error);
        CREATE TABLE usage (id INTEGER PRIMARY KEY, ts, role, model, system, phase, user, qid, purpose,
            cached, ok, input_tokens, output_tokens, latency_ms, error);
    """)
    for system in SYSTEMS.split(","):
        db.execute("INSERT INTO replay VALUES ('main',?,'C1',10,5,1.0)", (system,))
        for q in QUESTIONS:
            db.execute("INSERT INTO expected VALUES ('main',?,?)", (system, q["id"]))
            if orphan and system == "ours" and q["id"] == "v2":
                db.execute("INSERT INTO judge2 VALUES ('main',?,?,1.0,'')", (system, q["id"]))
                continue
            db.execute("INSERT INTO results (user,system,qid,category,checkpoint,abstain,asked_at,memory_chars,"
                       "memory_tokens,recall_ms,recall_calls,evidence_block,evidence_context,answer,answer_in,"
                       "answer_out,score,abstained,hallucination,rationale,judge_raw,note) VALUES "
                       "('main',?,?,'CR','C1',0,'2026-01-01',10,10,1.0,'{}',1,1,'an answer',10,5,1.0,0,0,'','','')",
                       (system, q["id"]))
            db.execute("INSERT INTO judge2 VALUES ('main',?,?,1.0,'')", (system, q["id"]))
    for system, qid, stage in failures:
        db.execute("INSERT INTO failures VALUES (1.0,'main',?,?,?,'transient')", (system, qid, stage))
        if not closed:   # the cell was never completed: the answer is missing
            db.execute("DELETE FROM results WHERE system=? AND qid=?", (system, qid))
            db.execute("DELETE FROM judge2 WHERE system=? AND qid=?", (system, qid))
    db.execute("INSERT INTO usage (role,model,system,purpose,cached,ok,input_tokens) "
               "VALUES ('writer','a-model','ours','memory_profile_update',0,1,10)")
    db.commit()
    db.close()
    return run


def audit(run: Path, dataset: Path):
    return subprocess.run([sys.executable, str(BENCHMARK / "audit.py"), str(run), SYSTEMS,
                           "--dataset", str(dataset), "--smoke"], capture_output=True, text=True)


def test_a_run_whose_failures_were_all_completed_passes(tmp_path):
    run = build_run(tmp_path, failures=[("ours", "v1", "judge"), ("window", "v2", "answer")])
    result = audit(run, tmp_path / "dataset")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["systems"]["ours"]["answers"] == 2


def test_a_failure_that_was_never_completed_fails_the_audit(tmp_path):
    run = build_run(tmp_path, failures=[("ours", "v1", "judge")], closed=False)
    result = audit(run, tmp_path / "dataset")
    assert result.returncode != 0 and "failures still open" in result.stderr


def test_a_verdict_without_its_answer_fails_the_audit(tmp_path):
    run = build_run(tmp_path, orphan=True)
    result = audit(run, tmp_path / "dataset")
    assert result.returncode != 0 and "orphan rows" in result.stderr


def test_a_memory_still_being_written_fails_the_audit(tmp_path):
    run = build_run(tmp_path)
    state = run / "snapshots/main/ours/C1/queue_state.json"
    state.write_text(json.dumps({"pending": 2, "incomplete": True, "drain_stops": []}))
    result = audit(run, tmp_path / "dataset")
    assert result.returncode != 0 and "C1 queue" in result.stderr


def test_a_queue_failure_closed_by_a_later_whole_checkpoint_passes(tmp_path):
    # A first pass journaled C1 as unfinished and left its probes unanswered; the rerun replayed
    # C1 whole and answered them. The journal entry stays, and the audit accepts it as closed.
    run = build_run(tmp_path, failures=[("ours", "C1", "memory_queue"), ("window", "v1", "judge")])
    result = audit(run, tmp_path / "dataset")
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_queue_failure_whose_checkpoint_is_still_incomplete_fails_the_audit(tmp_path):
    run = build_run(tmp_path, failures=[("ours", "C1", "memory_queue")])
    (run / "snapshots/main/ours/C1/queue_state.json").write_text(
        json.dumps({"pending": 2, "incomplete": True, "drain_stops": []}))
    result = audit(run, tmp_path / "dataset")
    assert result.returncode != 0 and "failures still open" in result.stderr and "memory_queue" in result.stderr


def test_a_queue_failure_whose_probes_were_never_answered_fails_the_audit(tmp_path):
    run = build_run(tmp_path, failures=[("ours", "C1", "memory_queue")])
    db = sqlite3.connect(run / "results.sqlite")
    db.execute("DELETE FROM results WHERE system='ours' AND qid='v2'")
    db.execute("DELETE FROM judge2 WHERE system='ours' AND qid='v2'")
    db.commit()
    db.close()
    result = audit(run, tmp_path / "dataset")
    assert result.returncode != 0 and "failures still open" in result.stderr
