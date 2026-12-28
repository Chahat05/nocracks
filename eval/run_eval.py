"""Run the eval sets. Each set is a list of generated worlds; truth comes from the generator.

    python eval/run_eval.py dev           # seeds 1-5, the set the rules were tuned on
    python eval/run_eval.py heldout1      # seeds 101-105 plus quirks the dev set never had
    python eval/run_eval.py heldout2      # seeds 201-205, generated only after the round-1 fixes

Results go to eval/<set>.json. First runs of held-out sets are copied to eval/<set>_first_run.json
and never overwritten.
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nocracks import evaluate, synth  # noqa: E402

SETS = {
    "dev": {"seeds": [1, 2, 3, 4, 5], "quirks": [], "n_faults": 4},
    "heldout1": {"seeds": [101, 102, 103, 104, 105], "quirks": ["nicknames", "hyphen_names", "dob_swap"], "n_faults": 4},
    "heldout2": {"seeds": [201, 202, 203, 204, 205], "quirks": ["nicknames", "hyphen_names", "dob_swap"], "n_faults": 4},
}


def main(name):
    cfg = SETS[name]
    here = Path(__file__).parent
    results = []
    tmp = Path(tempfile.mkdtemp())
    for s in cfg["seeds"]:
        d = tmp / f"w{s}"
        synth.write_world(synth.make_world(s, quirks=set(cfg["quirks"]), n_faults=cfg["n_faults"]), d)
        results.append(evaluate.score_world(d))
    shutil.rmtree(tmp)
    out = {"set": name, "config": cfg, "summary": evaluate.summarize(results), "worlds": results}
    (here / f"{name}.json").write_text(json.dumps(out, indent=1, default=str))
    first = here / f"{name}_first_run.json"
    if name != "dev" and not first.exists():
        first.write_text(json.dumps(out, indent=1, default=str))
    s = out["summary"]
    f = lambda x: "n/a" if x is None else f"{x:.1%}"
    print(f"{name}: {s['worlds']} worlds, {s['referrals']} referrals")
    print(f"  links: precision {f(s['mean_link_precision'])}, recall {f(s['mean_link_recall'])}, sent to review {s['sent_to_review']}")
    print(f"  calls: accuracy when called {f(s['mean_outcome_accuracy_when_called'])}, abstained {s['abstained']}")
    print(f"  lost referrals: {s['lost_true']} true, called {s['lost_called']}, right {s['lost_right']}, "
          f"precision {f(s['lost_precision'])}, recall when judged {f(s['lost_recall_when_judged'])}, held back {s['lost_held_back']}")
    print(f"  feed faults: caught {s['faults_caught']}/{s['faults_planted']} ({s['faults_caught_late']} one day late), "
          f"false alarms {s['false_alarms']}")


if __name__ == "__main__":
    main(sys.argv[1])
