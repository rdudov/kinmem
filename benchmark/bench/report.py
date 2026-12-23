"""Markdown tables + PNG charts for one run: python -m bench.report --run-id pilot"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from bench.llm import migrate_usage

BENCH = Path(__file__).resolve().parent
ROLES = ["cheap", "writer", "raw_compact", "compaction", "answer", "judge", "judge2"]
# Reference palette (dataviz skill, light mode): series slots and the blue sequential ramp.
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
TEXT, MUTED, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"


def pct(values) -> str:
    values = [v for v in values if v is not None]
    return f"{100 * sum(values) / len(values):.0f}" if values else "–"


def table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(out)


def load(db: sqlite3.Connection):
    migrate_usage(db)  # a run database written before `superseded` existed still reports
    db.row_factory = sqlite3.Row
    results = [dict(r) for r in db.execute("SELECT * FROM results")]
    # the logical slice: calls whose work this run kept. A superseded row belongs to an attempt a
    # resume discarded; it stays in the database for the spend history, not for the comparison.
    usage = [dict(r) for r in db.execute("SELECT * FROM usage WHERE superseded=0")]
    replay = [dict(r) for r in db.execute("SELECT * FROM replay")]
    meta = {r["key"]: json.loads(r["value"]) for r in db.execute("SELECT * FROM meta")}
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    meta["_expected"] = [tuple(r) for r in db.execute("SELECT user, system, qid FROM expected")] if "expected" in tables else []
    meta["_judge2"] = {(r["user"], r["system"], r["qid"]): r["score"] for r in db.execute("SELECT * FROM judge2")} \
        if "judge2" in tables else {}
    meta["_failures"] = [dict(r) for r in db.execute("SELECT * FROM failures")] if "failures" in tables else []
    # calls of attempts a resume discarded: outside the comparison, still part of what the run cost
    meta["_superseded"] = db.execute("SELECT COUNT(*), COALESCE(SUM(cached=0), 0) FROM usage "
                                     "WHERE superseded=1").fetchone()
    meta["_windows"] = {(r["user"], r["system"], r["qid"]): json.loads(r["window_ids"] or "[]")
                        for r in db.execute("SELECT user, system, qid, window_ids FROM blocks")} \
        if "blocks" in tables else {}
    # the plain last-N window at each probe, recorded by the run itself: the same for every system,
    # so the "was it still in the window" split is a property of the probe and not of what ran
    meta["_recent"] = {(q.get("user"), q["id"]): q.get("recent_ids") or []
                       for q in (meta.get("questions") or []) if q.get("recent_ids")}
    return results, usage, replay, meta


def build(run_dir: Path) -> str:
    db = sqlite3.connect(str(run_dir / "results.sqlite"))
    results, usage, replay, meta = load(db)
    from bench.systems import SYSTEM_IDS
    order = [s for s in SYSTEM_IDS if any(r["system"] == s for r in results)]
    # Paired comparison: only (user, question) cells every reported system answered, so a missing
    # or failed cell never changes one system's denominator alone.
    answered = defaultdict(set)
    for r in results:
        if r["score"] is not None:
            answered[r["system"]].add((r["user"], r["qid"]))
    # `full` drops whole checkpoints once the history outgrows the prompt. Letting it into the
    # intersection would shrink every other system's denominator to whatever `full` could still
    # answer, so it is compared on its own cells and reported with its coverage.
    paired = {s: cells for s, cells in answered.items() if s != "full"}
    common = set.intersection(*paired.values()) if paired else set()
    scored = [r for r in results if r["score"] is not None
              and (r["system"] == "full" or (r["user"], r["qid"]) in common)]
    expected = defaultdict(set)
    for user, system, qid in meta.get("_expected", []):
        expected[system].add((user, qid))
    integrity = [[s, len(expected.get(s, ())), len(answered.get(s, ())),
                  len(expected.get(s, set()) - answered.get(s, set())),
                  sum(1 for f in meta.get("_failures", []) if f["system"] == s),
                  sum(1 for r in results if r["system"] == s and not r["memory_chars"])]
                 for s in order]
    cats = sorted({r["category"] for r in results})
    cks = sorted({r["checkpoint"] for r in results})
    by = defaultdict(list)
    for r in scored:
        by[(r["system"], None, None)].append(r["score"])
        by[(r["system"], r["category"], None)].append(r["score"])
        by[(r["system"], None, r["checkpoint"])].append(r["score"])
        by[(r["system"], r["category"], r["checkpoint"])].append(r["score"])

    md = [f"# Benchmark report: {run_dir.name}", "",
          f"Protocol `{meta.get('protocol')}`; models: " + ", ".join(f"{k}={v}" for k, v in meta.get("models", {}).items())
          + f"; kinmem {meta.get('kinmem_version')}; window {meta.get('window')}; paired cells (answered by every system): {len(common)}.", "",
          "## Run integrity", "",
          table(["system", "expected", "answered", "missing", "failures logged", "empty memory block"], integrity), ""]
    if any(m.startswith("stub:") for m in meta.get("models", {}).values()):
        md += ["> **Stub LLM run: these numbers prove plumbing only, not memory quality.**", ""]

    queue = [f for f in (meta.get("_failures") or []) if f.get("stage") == "memory_queue"]
    if queue:
        md += ["## Memory not fully written", "",
               "**A system's own memory still owed writes when these probes were asked.** Its numbers "
               "below are not that system's memory but a part of it. Rerun these checkpoints before "
               "comparing anything.", "",
               table(["system", "checkpoint", "what was owed", "times"],
                     [[sy, ck, detail, str(n)] for (sy, ck, detail), n in sorted(Counter(
                         (f["system"], f["qid"] or "-", f["error"]) for f in queue).items())]), ""]

    md += ["## Accuracy by system × category (%, judge 1/0.5/0)", "",
           table(["system", "all", *cats], [[s, pct(by[(s, None, None)]), *[pct(by[(s, c, None)]) for c in cats]]
                                           for s in order]), ""]
    md += ["## Accuracy by system × checkpoint (%)", "",
           table(["system", *cks], [[s, *[pct(by[(s, None, k)]) for k in cks]] for s in order]), ""]
    md += ["## Accuracy by category × checkpoint per system (%)", ""]
    for s in order:
        md += [f"**{s}**", "", table(["category", *cks], [[c, *[pct(by[(s, c, k)]) for k in cks]] for c in cats]), ""]

    rows = []
    for s in order:
        mine = [r for r in scored if r["system"] == s]
        # AB asks about something never said: not abstaining is only a hallucination when the
        # reply actually asserts the missing fact, which is what the judge's flag reports.
        ab = [r for r in mine if r["abstain"]]
        other = [r for r in mine if not r["abstain"]]
        ev = [r for r in results if r["system"] == s and not r["abstain"]]
        # abstained is NULL when the protocol's judge does not report it (RUMBA): not a hallucination
        # an AB reply fails in two different ways: it invents a value, or it slides past the question
        # without saying it was not told. Reporting only "did not abstain" merges them.
        evaded = [1 if (r["abstained"] == 0 and not r["hallucination"]) else 0 for r in ab]
        rows.append([s, f"{pct([r['hallucination'] for r in ab])} (n={len(ab)})", pct(evaded),
                     pct([r["hallucination"] for r in other]),
                     pct([r["evidence_block"] for r in ev]), pct([r["evidence_context"] for r in ev])])
    # A probe whose evidence is still in the answer window tests the window, not memory.
    windows = meta.get("_windows") or {}
    gold_ev = {q["id"]: set(q.get("evidence_ids") or []) for q in (meta.get("questions") or [])}
    if gold_ev and windows:
        # one window for every system, so the split is a property of the probe, not of the system:
        # the systems share the same recent-message window, so any of them gives the same answer
        shared = {(user, qid): set(ids) for (user, qid), ids in (meta.get("_recent") or {}).items()}
        if not shared:   # older runs did not record it: fall back to the union of the systems' windows
            for (user, _system, qid), ids in windows.items():
                shared.setdefault((user, qid), set()).update(ids)
        split, counts = [], {"none": 0, "some": 0, "all": 0, "no evidence": 0}
        for s in order:
            buckets = {k: [] for k in counts}
            for r in (x for x in scored if x["system"] == s):
                ev = gold_ev.get(r["qid"]) or set()
                seen = shared.get((r["user"], r["qid"]), set())
                where = ("no evidence" if not ev else
                         "all" if ev <= seen else "some" if ev & seen else "none")
                buckets[where].append(r["score"])
            if s == order[0]:
                counts = {k: len(v) for k, v in buckets.items()}
            split.append([s, *[f"{pct(buckets[k])}" for k in ("none", "some", "all", "no evidence")]])
        md += ["## Accuracy by how much of the evidence was still in the window (%)", "",
               "A probe whose evidence is still inside the answer window is answerable without any "
               "memory at all. Only the first column is a clean test of memory; the others are "
               "controls, and a probe with no evidence ids recorded tests nothing here. "
               f"Probes: none {counts['none']}, some {counts['some']}, all {counts['all']}, "
               f"no evidence ids {counts['no evidence']}.", "",
               table(["system", "none in window", "some in window", "all in window", "no evidence ids"],
                     split), ""]

    md += ["## Hallucination and evidence recall (%)", "",
           "AB = abstention questions. \"Invented a fact\" is the reply inventing a value for the thing asked; "
           "\"evaded\" is sliding past it without saying it was never told — a lesser failure, and not a "
           "hallucination. Evidence recall: an evidence message "
           "is cited by id or a ≥40-char normalized piece of its text appears in the memory block "
           "(context = block + recent window). Paraphrasing systems (summaries, extracted facts, cards) "
           "can hold the fact without matching, so for them it is a lower bound.", "",
           table(["system", "AB invented a fact", "AB evaded", "other hallucination",
                  "evidence@block", "evidence@context"], rows), ""]

    second = meta.get("_judge2") or {}
    if second:
        pairs = [(r["score"], second.get((r["user"], r["system"], r["qid"]))) for r in scored]
        missing = sum(1 for _, b in pairs if b is None)
        pairs = [(a, b) for a, b in pairs if b is not None]
        agree = sum(a == b for a, b in pairs)
        md += ["## Second judge", "",
               (f"**{missing} of {len(scored)} cells carry no second verdict**: the agreement below is "
                f"measured on the rest. Rerun to fill them before reading it as the agreement of the "
                f"whole run.\n" if missing else "") +
               f"Exact agreement {agree}/{len(pairs)} ({100 * agree / max(1, len(pairs)):.0f}%); "
               f"accuracy by the second judge per system: " + ", ".join(
                   f"{s} {pct([second.get((r['user'], r['system'], r['qid'])) for r in scored if r['system'] == s])}"
                   for s in order), "",
               "Rows where the judges disagree are the first ones to check by hand.", ""]

    turns = defaultdict(int)
    for r in replay:
        turns[(r["user"], r["system"])] = max(turns[(r["user"], r["system"])], r["user_turns"])
    cost_rows = []
    for s in order:
        u = [x for x in usage if x["system"] == s and x["ok"]]
        n_turns = sum(v for (user, sys_), v in turns.items() if sys_ == s) or 1
        n_q = len([r for r in results if r["system"] == s]) or 1
        ing = lambda role: sum(1 for x in u if x["phase"] in ("ingest", "checkpoint") and x["role"] == role)  # noqa: E731
        rec = lambda role: sum(1 for x in u if x["phase"] == "recall" and x["role"] == role)  # noqa: E731
        tok = lambda phases, f: sum(x[f] or 0 for x in u if x["phase"] in phases)  # noqa: E731
        mine = [r for r in results if r["system"] == s]
        # latency only for recalls that made no cached call: a cache hit is not a real provider round trip
        lat = [r["recall_ms"] for r in mine if not json.loads(r["recall_calls"] or "{}").get("cached")]
        mem = [r["memory_tokens"] for r in mine]
        cost_rows.append([
            s, " / ".join(f"{ing(r) / n_turns:.2f}" for r in ROLES), " / ".join(f"{rec(r) / n_q:.2f}" for r in ROLES),
            f"{tok(('ingest', 'checkpoint'), 'input_tokens') / n_turns:.0f} / {tok(('ingest', 'checkpoint'), 'output_tokens') / n_turns:.0f}",
            f"{tok(('recall',), 'input_tokens') / n_q:.0f} / {tok(('recall',), 'output_tokens') / n_q:.0f}",
            f"{tok(('answer',), 'input_tokens') / n_q:.0f} / {tok(('answer',), 'output_tokens') / n_q:.0f}",
            f"{np.mean(mem):.0f} / {np.percentile(mem, 95):.0f}" if mem else "–",
            f"{np.percentile(lat, 50):.0f} / {np.percentile(lat, 95):.0f}" if lat else "–"])
    md += ["## Cost", "",
           f"Calls per ingested user turn and per query are split by role ({' / '.join(ROLES)}); cached "
           "responses count as calls (a deployment would pay for them); recall latency counts only recalls without "
           "cache hits. Tokens are input / output from API usage; "
           "memory block tokens are estimated (chars/3).", "",
           table(["system", "write calls / user turn", "recall calls / query", "write tok / turn",
                  "recall tok / query", "answer tok / query", "memory tok mean / p95", "recall ms p50 / p95"],
                 cost_rows), ""]
    retired, retired_real = meta.get("_superseded") or (0, 0)
    if retired:
        md += [f"{retired} further calls ({retired_real} of them to the provider) belong to attempts a "
               "resume discarded. They are kept in `usage` as `superseded=1` and left out of the table "
               "above; the actual spend of the run and the used share of each role's call budget are "
               "counted from every row, these included.", ""]
    skipped = [r for r in results if r["note"]]
    if skipped:
        md += [f"{len(skipped)} rows are cost-only: {skipped[0]['note']}", ""]
    md += ["## Charts", "", *[f"![{n}]({n}.png)" for n in ("accuracy", "category_heatmap", "checkpoints", "cost_vs_accuracy")], ""]
    charts(run_dir, order, cats, cks, by, cost_rows, results)
    return "\n".join(md)


def _style(ax):
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=9)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def charts(run_dir, order, cats, cks, by, cost_rows, results):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap

    def mean(key):
        v = by.get(key) or []
        return 100 * sum(v) / len(v) if v else np.nan

    fig, ax = plt.subplots(figsize=(7, 0.45 * len(order) + 1.2))
    vals = [mean((s, None, None)) for s in order]
    ax.barh(order, vals, color=SERIES[0], height=0.55)
    for y, v in enumerate(vals):
        if not np.isnan(v):
            ax.text(v + 1, y, f"{v:.0f}", va="center", color=TEXT, fontsize=9)
    ax.invert_yaxis(); ax.set_xlim(0, 105); ax.set_xlabel("accuracy, %", color=MUTED)
    ax.set_title("Accuracy by system", loc="left", color=TEXT); _style(ax)
    fig.tight_layout(); fig.savefig(run_dir / "accuracy.png", dpi=160); plt.close(fig)

    grid = np.array([[mean((s, c, None)) for c in cats] for s in order])
    fig, ax = plt.subplots(figsize=(1.0 * len(cats) + 2.5, 0.45 * len(order) + 1.4))
    cmap = LinearSegmentedColormap.from_list("blue", ["#cce3fd", "#519ced", "#1b64be", "#0e3d7e"])
    ax.imshow(np.ma.masked_invalid(grid), cmap=cmap, vmin=0, vmax=100, aspect="auto")
    ax.set_xticks(np.arange(-0.5, len(cats)), minor=True); ax.set_yticks(np.arange(-0.5, len(order)), minor=True)
    ax.grid(which="minor", color="white", linewidth=2); ax.tick_params(which="minor", length=0)
    for i in range(len(order)):
        for j in range(len(cats)):
            if not np.isnan(grid[i, j]):
                ax.text(j, i, f"{grid[i, j]:.0f}", ha="center", va="center", fontsize=8,
                        color="white" if grid[i, j] > 55 else TEXT)
    ax.set_xticks(range(len(cats)), cats); ax.set_yticks(range(len(order)), order)
    ax.tick_params(colors=MUTED, labelsize=9, length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_title("Accuracy by category, %", loc="left", color=TEXT)
    fig.tight_layout(); fig.savefig(run_dir / "category_heatmap.png", dpi=160); plt.close(fig)

    fig, ax = plt.subplots(figsize=(7, 0.6 * len(order) + 1.4))
    h = 0.8 / max(1, len(cks))
    for k, ck in enumerate(cks):
        ax.barh(np.arange(len(order)) + k * h, [mean((s, None, ck)) for s in order], height=h * 0.9,
                color=SERIES[k % len(SERIES)], label=ck)
    ax.set_yticks(np.arange(len(order)) + h * (len(cks) - 1) / 2, order); ax.invert_yaxis()
    ax.set_xlim(0, 100); ax.set_xlabel("accuracy, %", color=MUTED)
    ax.legend(frameon=False, ncol=len(cks), loc="lower right", bbox_to_anchor=(1, 1), fontsize=9)
    ax.set_title("Accuracy by checkpoint", loc="left", color=TEXT); _style(ax)
    fig.tight_layout(); fig.savefig(run_dir / "checkpoints.png", dpi=160); plt.close(fig)

    fig, ax = plt.subplots(figsize=(7, 4.5))
    points = []
    for s in order:
        prompt = [r["answer_in"] for r in results if r["system"] == s and r["answer_in"]]
        if prompt:
            points.append((np.mean(prompt), mean((s, None, None)), s))
    for n, (x, y, s) in enumerate(sorted(points)):
        ax.scatter([x], [y], s=50, color=SERIES[0], edgecolor="white", linewidth=2, zorder=3)
        ax.annotate(s, (x, y), xytext=(6, 6 if n % 2 == 0 else -14), textcoords="offset points",
                    fontsize=9, color=TEXT)
    ax.set_xscale("log"); ax.set_xlabel("answer prompt, input tokens per query (mean, log)", color=MUTED)
    ax.set_ylabel("accuracy, %", color=MUTED); ax.set_ylim(0, 105)
    ax.set_title("Accuracy vs. answer context size", loc="left", color=TEXT); _style(ax); ax.grid(axis="y", color=GRID)
    fig.tight_layout(); fig.savefig(run_dir / "cost_vs_accuracy.png", dpi=160); plt.close(fig)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-id", required=True)
    p.add_argument("--results-dir", default=str(BENCH / "results"))
    args = p.parse_args(argv)
    run_dir = Path(args.results_dir) / args.run_id
    text = build(run_dir)
    (run_dir / "report.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"\nwritten: {run_dir / 'report.md'} and PNG charts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
