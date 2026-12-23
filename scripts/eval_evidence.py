#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from itertools import count
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "apps" / "api"))

GOLD_FILE = REPO / "evals" / "evidence" / "gold" / "cases.json"
RESULTS_DIR = REPO / "evals" / "evidence" / "results"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score the evidence step on the synthetic gold set. Makes no model or network calls.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--deterministic", action="store_true", help="score the fixed-rule checker alone")
    mode.add_argument("--fake", action="store_true", help="score the two-checker pipeline with scripted proposals")
    parser.add_argument("--output", type=Path, default=RESULTS_DIR, help="folder for results")
    args = parser.parse_args(argv)

    from app.evidence.evaluation import GoldSet, evaluate, render_report
    from app.storage import Store

    gold = GoldSet.model_validate(json.loads(GOLD_FILE.read_text(encoding="utf-8")))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    with tempfile.TemporaryDirectory(prefix="lumen-evidence-eval-") as folder:
        numbers = count()
        opened: list[Store] = []

        def open_store() -> Store:
            opened.append(Store(Path(folder) / f"case-{next(numbers)}"))
            return opened[-1]

        try:
            result = evaluate(gold.cases, open_store, "fake" if args.fake else "deterministic")
        finally:
            for store in opened:
                store.close()

    report = render_report(result, stamp)
    folder_out = args.output / stamp
    folder_out.mkdir(parents=True)
    (folder_out / "results.json").write_text(
        json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (folder_out / "REPORT.md").write_text(report, encoding="utf-8")
    print(report)
    print(f"Wrote {folder_out}")
    if not result.passed:
        print("At least one gate failed.", file=sys.stderr)
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
