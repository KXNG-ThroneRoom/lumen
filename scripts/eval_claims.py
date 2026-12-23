#!/usr/bin/env python3
"""Run claim extraction over the gold set, score it, and write results.

    python scripts/eval_claims.py --models claude-haiku-5-5 claude-sonnet-5-5 claude-opus-5-5 --yes
    python scripts/eval_claims.py --fake            # offline smoke test, no model calls

Real runs cost money: the script prints an estimate first and refuses to
continue without --yes. Output goes to evals/claims/results/<UTC timestamp>/.
See evals/claims/README.md.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "apps" / "api"))

GOLD_DIR = REPO / "evals" / "claims" / "gold"
RESULTS_DIR = REPO / "evals" / "claims" / "results"
STORE_DIR = RESULTS_DIR / "_store"  # persistent recorded-call store; git-ignored

# Deliberately rough, high-side USD per million tokens (input, output), used ONLY for the
# pre-run estimate. Real cost comes from the call records after the run.
ROUGH_PRICE_PER_MTOK = {"haiku": (1.0, 5.0), "sonnet": (3.0, 15.0), "opus": (15.0, 75.0)}
DEFAULT_PRICE = (15.0, 75.0)
PROMPT_TOKENS = 2500  # system prompt + schema, rough
OUTPUT_TOKENS_PER_ARTICLE = 3500  # rough, includes headroom


def load_gold(limit: int | None):
    from app.claims.evaluation import GoldArticle

    files = sorted(GOLD_DIR.glob("*.json"))
    if limit is not None:
        files = files[:limit]
    return [GoldArticle.model_validate(json.loads(p.read_text(encoding="utf-8"))) for p in files]


def estimate_cost(models: list[str], articles) -> dict[str, float]:
    out = {}
    for m in models:
        pin, pout = next((v for k, v in ROUGH_PRICE_PER_MTOK.items() if k in m), DEFAULT_PRICE)
        tin = sum(int(a.words * 1.5) + PROMPT_TOKENS for a in articles)
        tout = OUTPUT_TOKENS_PER_ARTICLE * len(articles)
        out[m] = (tin * pin + tout * pout) / 1_000_000
    return out


def make_fake_llm():
    """FakeLLM that proposes no claims (offline smoke test only)."""
    from app.llm import FakeLLM

    return FakeLLM(lambda call: {"claims": []})


def run_model(model: str, articles, llm, effort: str, store):
    from app.claims import extract_claims
    from app.claims.evaluation import failed_article_score, score_article
    from app.llm.types import LLMError

    scores, runs = [], []
    replayed = fresh = 0
    for g in articles:
        print(f"  [{model}] {g.id} ...", end=" ", flush=True)
        try:
            run = extract_claims(g.text, document_id=f"eval-{g.id}", llm=llm, model=model, effort=effort, store=store)
        except LLMError as exc:
            print(f"FAILED ({exc.code})")
            scores.append(failed_article_score(g, model, f"{exc.code}: {exc.message}"))
            rec = getattr(exc, "record", None)
            if rec is not None and hasattr(rec, "model_dump"):
                rec = rec.model_dump(mode="json")
            runs.append({"article_id": g.id, "error": {"code": exc.code, "message": exc.message, "record": rec}})
            continue
        s = score_article(g, run)
        print(f"recall={s.recall if s.recall is None else round(s.recall, 2)} accepted={s.n_accepted}")
        scores.append(s)
        replayed += sum(1 for c in run.llm_calls if c.replayed)
        fresh += sum(1 for c in run.llm_calls if not c.replayed)
        runs.append({"article_id": g.id, "run": run.model_dump(mode="json")})
    print(f"  [{model}] model calls: {replayed} replayed from store, {fresh} fresh")
    return scores, runs, {"replayed": replayed, "fresh": fresh}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["claude-haiku-5-5"])
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--limit", type=int, default=None, help="only the first N gold articles")
    ap.add_argument("--fake", action="store_true", help="offline smoke test with an empty-claims FakeLLM")
    ap.add_argument("--fresh", action="store_true", help="bypass replay: use a new empty temporary store")
    ap.add_argument("--yes", action="store_true", help="confirm that real model calls (which cost money) may run")
    args = ap.parse_args(argv)

    from app.claims.evaluation import render_report

    articles = load_gold(args.limit)
    if not articles:
        print("No gold articles found in", GOLD_DIR, file=sys.stderr)
        return 2

    models = ["fake-empty"] if args.fake else args.models

    if not args.fake:
        est = estimate_cost(models, articles)
        print(f"{len(articles)} articles x {len(models)} models, effort={args.effort}")
        for m, c in est.items():
            print(f"  estimated cost {m}: at most ~${c:.2f} (rough upper bound)")
        print(f"  total: at most ~${sum(est.values()):.2f}. Calls already in {STORE_DIR.relative_to(REPO)} are replayed and cost nothing"
              + (" (--fresh: nothing is replayed)." if args.fresh else "."))
        if not args.yes:
            print("Real calls cost money. Re-run with --yes to proceed.", file=sys.stderr)
            return 2

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    outdir = RESULTS_DIR / stamp
    outdir.mkdir(parents=True, exist_ok=True)

    from app.storage import Store

    scores_by_model = {}
    call_counts = {}
    # Fake runs and --fresh use a throwaway store; real runs use the persistent one so they replay.
    with tempfile.TemporaryDirectory(prefix="lumen-eval-") as tmp:
        store_dir = Path(tmp) if (args.fake or args.fresh) else STORE_DIR
        store_dir.mkdir(parents=True, exist_ok=True)
        store = Store(store_dir)
        if args.fake:
            llm = make_fake_llm()
        else:
            from app.llm import AnthropicLLM

            llm = AnthropicLLM(store=store)
        for m in models:
            print(f"Model {m}")
            scores, runs, counts = run_model(m, articles, llm, args.effort, store)
            scores_by_model[m] = scores
            call_counts[m] = counts
            payload = {
                "model": m,
                "effort": args.effort,
                "fake": args.fake,
                "fresh": args.fresh,
                "calls": counts,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "scores": [s.model_dump(mode="json") for s in scores],
                "runs": runs,
            }
            (outdir / f"{m}.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    report = render_report(
        scores_by_model,
        meta={"Run": stamp, "Effort": args.effort, "Articles": str(len(articles)), "Fake LLM": str(args.fake), "Calls (replayed/fresh)": ", ".join(f"{m} {c['replayed']}/{c['fresh']}" for m, c in call_counts.items())},
    )
    (outdir / "REPORT.md").write_text(report, encoding="utf-8")
    print()
    print(report)
    print(f"Wrote {outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
