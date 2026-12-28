"""Score a run against the world's truth.json. Used for dev tuning and for the frozen held-out sets."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from . import reconcile


def _pr(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    return p, r


def score_world(world: Path) -> dict:
    truth = json.loads((Path(world) / "truth.json").read_text())
    con = reconcile.run(world)
    rows = con.execute("SELECT referral_id, outcome, raw_outcome, link_status, mrn FROM referral_status").fetchall()
    alerts = con.execute("SELECT system, day, kind FROM feed_alerts").fetchall()
    T = truth["referrals"]
    out = Counter()
    for rid, outcome, raw, lstat, mrn in rows:
        t = T[rid]
        # linking
        if lstat == "linked":
            out["link_made"] += 1
            out["link_right"] += (mrn == (t["mrn"] or "").lstrip("0"))
        if t["mrn"]:
            out["link_possible"] += 1
        out["review"] += lstat == "review"
        # outcomes
        if outcome in ("unknown_feed_issue", "needs_review"):
            out["abstain"] += 1
            out["abstain_lost"] += t["outcome"] == "never_scheduled"
            continue
        out["called"] += 1
        out["called_right"] += outcome == t["outcome"]
        if outcome == "never_scheduled":
            out["lost_called"] += 1
            out["lost_right"] += t["outcome"] == "never_scheduled"
    out["lost_true"] = sum(1 for t in T.values() if t["outcome"] == "never_scheduled")
    planted = {(f["system"], f["day"], f["kind"]) for f in truth["faults"]}
    got = {(s, d, k) for s, d, k in alerts}
    # a fault counts as caught on its day, or one feed day late (reported separately)
    caught, late, used = set(), set(), set()
    for f in planted:
        if f in got:
            caught.add(f); used.add(f)
        elif (f[0], f[1] + 1, f[2]) in got:
            caught.add(f); late.add(f); used.add((f[0], f[1] + 1, f[2]))
    false_alarms = got - used
    lp, lr = _pr(out["lost_right"], out["lost_called"] - out["lost_right"], out["lost_true"] - out["lost_right"])
    return {
        "seed": truth["seed"], "referrals": len(rows),
        "link_precision": out["link_right"] / out["link_made"] if out["link_made"] else None,
        "link_recall": out["link_right"] / out["link_possible"] if out["link_possible"] else None,
        "sent_to_review": out["review"],
        "outcome_accuracy_when_called": out["called_right"] / out["called"] if out["called"] else None,
        "abstained": out["abstain"],
        "lost_true": out["lost_true"], "lost_called": out["lost_called"], "lost_right": out["lost_right"],
        "lost_precision": lp, "lost_recall": lr, "lost_held_back": out["abstain_lost"],
        "faults_planted": sorted(planted), "faults_caught": sorted(caught), "faults_caught_late": sorted(late), "false_alarms": sorted(false_alarms),
    }


def summarize(results: list) -> dict:
    tot = Counter()
    for r in results:
        for k in ("lost_true", "lost_called", "lost_right", "lost_held_back", "abstained", "referrals", "sent_to_review"):
            tot[k] += r[k]
        tot["faults_planted"] += len(r["faults_planted"])
        tot["faults_caught"] += len(r["faults_caught"])
        tot["faults_caught_late"] += len(r["faults_caught_late"])
        tot["false_alarms"] += len(r["false_alarms"])
    lp, lr = _pr(tot["lost_right"], tot["lost_called"] - tot["lost_right"], tot["lost_true"] - tot["lost_right"])
    acc = [r["outcome_accuracy_when_called"] for r in results if r["outcome_accuracy_when_called"] is not None]
    linkp = [r["link_precision"] for r in results if r["link_precision"] is not None]
    linkr = [r["link_recall"] for r in results if r["link_recall"] is not None]
    judged = tot["lost_true"] - tot["lost_held_back"]
    return {"worlds": len(results), **tot, "lost_precision": lp, "lost_recall": lr,
            "lost_recall_when_judged": tot["lost_right"] / judged if judged else None,
            "mean_outcome_accuracy_when_called": sum(acc) / len(acc) if acc else None,
            "mean_link_precision": sum(linkp) / len(linkp) if linkp else None,
            "mean_link_recall": sum(linkr) / len(linkr) if linkr else None}
