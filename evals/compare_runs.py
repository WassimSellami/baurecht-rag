"""Compare two SDK reports with identical probes and flag lost ranks or new errors."""

import argparse
import json
from pathlib import Path


def compare(baseline, current):
    if not baseline.get("dataset") or baseline["dataset"] != current.get("dataset"):
        raise ValueError("Dataset versions differ or are missing")
    before, after = baseline["rows"], current["rows"]
    if not before or len(before) != len(after):
        raise ValueError("Inconsistent case count")
    changes = []
    for old, new in zip(before, after, strict=True):
        if any(old[key] != new[key] for key in ("id", "args", "target")):
            raise ValueError("Probe definitions or order differ")
        a, b = old.get("rank"), new.get("rank")
        worse = bool(("error" in new and "error" not in old) or (a and (not b or b > a)))
        changes.append(
            {
                "case": old["id"],
                "before": a,
                "after": b,
                "regression": worse,
                "error": new.get("error"),
                "seconds_delta": new["seconds"] - old["seconds"],
                "hits_changed": old.get("hits") != new.get("hits"),
            }
        )
    return changes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args()
    # json.loads detects UTF-16 from Windows PowerShell redirection.
    results = compare(json.loads(args.baseline.read_bytes()), json.loads(args.current.read_bytes()))
    if args.markdown:
        print("| Case | Previous rank | Current rank | Regression | Error |")
        print("|---|---:|---:|---|---|")
        for r in results:
            print(
                f"| {r['case']} | {r['before'] or '-'} | {r['after'] or '-'} | "
                f"{r['regression']} | {r['error'] or '-'} |"
            )
    else:
        print(json.dumps(results, indent=2))
    raise SystemExit(any(r["regression"] or r["error"] for r in results))
