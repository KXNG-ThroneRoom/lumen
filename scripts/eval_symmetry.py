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

GOLD_FILE = REPO / "evals" / "symmetry" / "gold" / "twin_pairs.json"
RESULTS_DIR = REPO / "evals" / "symmetry" / "results"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check that swapped names, leading preambles, injected instructions, document order and outlet names "
        "do not change Lumen's fixed-rule results. Makes no model or network calls."
    )
    parser.add_argument("--deterministic", action="store_true", required=True, help="run the fixed-rule pipeline with scripted proposals")
    parser.add_argument("--gold", type=Path, default=GOLD_FILE, help="case file")
    parser.add_argument("--output", type=Path, default=RESULTS_DIR, help="folder for results")
    args = parser.parse_args(argv)

    from app.storage import Store
    from app.symmetry_eval import evaluate, load_gold, render_report

    gold = load_gold(args.gold)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    with tempfile.TemporaryDirectory(prefix="lumen-symmetry-eval-") as folder:
        numbers = count()
        opened: list[Store] = []

        def open_store() -> Store:
            opened.append(Store(Path(folder) / f"run-{next(numbers)}"))
            return opened[-1]

        try:
            result = evaluate(gold, open_store)
        finally:
            for store in opened:
                store.close()

    report = render_report(result, stamp)
    folder_out = args.output / stamp
    folder_out.mkdir(parents=True)
    body = {"passed": result.passed, **result.model_dump(mode="json")}
    (folder_out / "results.json").write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (folder_out / "REPORT.md").write_text(report, encoding="utf-8")
    print(report)
    print(f"Wrote {folder_out}")
    if not result.passed:
        print("At least one gate failed.", file=sys.stderr)
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
