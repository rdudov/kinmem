"""Read-only completeness checks for one replay. No conversation text in the output.

    python audit.py <results-dir>/<run-id> <systems> [--dataset DIR] [--smoke]

It refuses a run that cannot be compared: a missing cell, a failure that was never
completed, an orphan verdict, a memory that was still being written, or stub models
without --smoke.
"""
import json, math, sqlite3, statistics, sys
from pathlib import Path

def check(ok, label):
    if not ok:
        raise SystemExit("INCOMPLETE: "+label)

def paired(a,b):
    diffs=[a[q]-b[q] for q in a]
    w=sum(v>0 for v in diffs)
    l=sum(v<0 for v in diffs)
    p=min(1.,2*sum(math.comb(w+l,k) for k in range(min(w,l)+1))/2**(w+l))
    return dict(wins=w,losses=l,ties=len(diffs)-w-l,sign_p=p)

argv=sys.argv[1:]
dataset=Path("dataset/en")
if "--dataset" in argv:
    at=argv.index("--dataset")
    dataset=Path(argv[at+1]); argv=argv[:at]+argv[at+2:]
root=Path(argv[0])
systems=argv[1].split(',')
flags=argv[2:]
check("ours" in systems and len(set(systems))==len(systems),"systems")
db=sqlite3.connect((root/'results.sqlite').resolve().as_uri()+'?mode=ro',uri=True)
qids={q["id"]:q["checkpoint"] for q in map(json.loads,(dataset/"questions.jsonl").read_text().splitlines())}
check(set(db.execute('select user,system,qid from expected'))=={('main',s,q) for s in systems for q in qids},"expected matrix")
# A failure is a journal entry, not a verdict on the run: every recorded failure must have been
# completed later. An answer or judge failure is closed by its cell (an answer, both scores, no
# note). A memory_queue failure names a checkpoint; it is closed when that checkpoint's snapshot
# was later written whole and every probe asked there was completed. An open one fails the audit.
def cell_done(user,system,qid):
    return db.execute('''select 1 from results r join judge2 j using(user,system,qid) where r.user=? and r.system=?
                         and r.qid=? and r.score is not null and j.score is not null and coalesce(r.note,'')=''
                         and length(trim(r.answer))>0''',(user,system,qid)).fetchone() is not None
def queue_whole(user,system,cp):
    path=root/'snapshots'/user/system/cp/'queue_state.json'
    state=json.loads(path.read_text()) if path.is_file() else {"incomplete":True}
    return not state.get("incomplete") and not state.get("drain_stops")
open_failures=[]
for user,system,qid,stage in db.execute('select distinct user,system,qid,stage from failures'):
    if stage=="memory_queue":
        done=queue_whole(user,system,qid) and all(cell_done(user,system,q) for q,cp in qids.items() if cp==qid)
    else:
        done=cell_done(user,system,qid)
    if not done:
        open_failures.append((user,system,qid,stage))
check(not open_failures,"failures still open: "+json.dumps(sorted(open_failures)))
# Orphans in either direction: a verdict whose answer is gone, or an answer with no second verdict.
orphans=[list(r) for r in db.execute('''select user,system,qid from judge2 except select user,system,qid from results''')]
orphans+=[list(r) for r in db.execute('''select user,system,qid from results where score is not null
                                         except select user,system,qid from judge2''')]
check(not orphans,"orphan rows between results and judge2: "+json.dumps(sorted(orphans)))
for cp in sorted({c for c in qids.values()}):
    state=json.loads((root/'snapshots/main/ours'/cp/'queue_state.json').read_text())
    check(not state.get("incomplete") and not state.get("drain_stops"),cp+" queue: "+json.dumps(state))
# A superseded usage row belongs to an attempt a resume discarded: the request was made and paid for,
# but its work is not what this run compares. The audit reads the kept slice and reports the rest, so a
# resume that lost the request history is visible here instead of passing as complete.
kept="superseded=0" if any(r[1]=="superseded" for r in db.execute("pragma table_info(usage)")) else "1=1"
models=[m for m, in db.execute(f'select distinct model from usage where {kept}')]
offline=any('stub' in m for m in models)
check(not offline or '--smoke' in flags,"stub models")
check(db.execute(f"select count(*) from usage where {kept} and system='ours' and purpose='memory_profile_update' and ok=1 and cached=0").fetchone()[0]>0,"missing writer")
superseded,superseded_real=db.execute(f"select count(*),coalesce(sum(cached=0),0) from usage where not ({kept})").fetchone()
out={"offline":offline,"models":models,"questions":len(qids),
     "superseded_calls":{"rows":superseded,"to_provider":superseded_real},"systems":{}}
score={}
expected_replay=sorted({(c,) for c in qids.values()})
for s in systems:
    replay=list(db.execute('select checkpoint,messages,user_turns from replay where system=? order by checkpoint',(s,)))
    check([(r[0],) for r in replay]==expected_replay and all(r[1]>0 and r[2]>0 for r in replay),s+" replay")
    rows=list(db.execute('''select qid,checkpoint,r.score,j.score,r.answer_in from results r join judge2 j using(user,system,qid)
                       where system=? and user='main' and coalesce(note,'')='' and length(trim(answer))>0''',(s,)))
    check(len(rows)==len(qids) and {r[0]:r[1] for r in rows}==qids,s+" coverage")
    check(all(r[2] in (0,0.5,1) and r[3] in (0,0.5,1) and r[4]>0 for r in rows),s+" score or token count")
    result=out["systems"][s]={"answers":len(rows),"verdicts":len(rows)*2}
    if offline:
        continue
    score[s]=[{r[0]:r[i] for r in rows} for i in [2,3]]
    inp=dict(db.execute(f"select phase,sum(input_tokens) from usage where {kept} and system=? and ok=1 group by phase",(s,)))
    turns=sum(r[2] for r in replay[-1:]) or 1
    result.update(means=[statistics.mean(v.values()) for v in score[s]],answer_in=statistics.mean(r[4] for r in rows),
                  recall_in=inp.get("recall",0)/len(qids),write_in=(inp.get("ingest",0)+inp.get("checkpoint",0))/turns)
if not offline:
    out["ours_against"]={s:[paired(a,b) for a,b in zip(score["ours"],score[s])] for s in systems if s!="ours"}
    out["usage_errors"]=db.execute(f"select count(*) from usage where {kept} and ok=0").fetchone()[0]
print(json.dumps(out,indent=2))
