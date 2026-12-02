"""CI check: a fresh template-mode evaluation must reproduce the committed held-out results.

The data generator uses only Python's `random` (no NumPy), so the synthetic bank, and therefore every disposition, should be
identical on any platform.

    python scripts/compare_eval.py eval/results/test_template.json /tmp/fresh/test_template.json
"""

import json
import sys


def main(committed: str, fresh: str) -> None:
    a = json.load(open(committed, encoding="utf-8"))
    b = json.load(open(fresh, encoding="utf-8"))
    ok = True
    for k in ("disposition_accuracy_pct", "indicator_recall_pct", "escalation_recall_pct", "review_first_pass_pct", "reached_approval"):
        same = a["aggregate"][k] == b["aggregate"][k]
        ok &= same
        print(f"{'ok ' if same else 'XX '}{k}: committed {a['aggregate'][k]} fresh {b['aggregate'][k]}")
    da = {c["case_id"]: (c["disposition"], c["score"]) for c in a["cases"]}
    db = {c["case_id"]: (c["disposition"], c["score"]) for c in b["cases"]}
    diff = {k: (da[k], db.get(k)) for k in da if da[k] != db.get(k)}
    if diff:
        ok = False
        print("cases that differ:", diff)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
