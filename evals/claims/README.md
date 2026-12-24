# Claim extraction evaluation

Lumen's constitution requires it to publish its own measured error rates. This folder holds the small labeled set and the harness that measures claim extraction, per model, with cost.

## What the gold set is, and is not

- Eight synthetic news articles (250-450 words each) with invented places, people, organizations and numbers. No real events.
- Each one stresses something specific: plain reporting, statistics with and without baselines, attributed statements (anonymous source, quote within a quote), hedged reporting, opinion mixed with fact, causal chains, predictions, and a prompt-injection sentence inside the article body.
- Labeled by one person. Labels are incomplete: an extracted claim that matches nothing is not necessarily wrong.
- It is **small and synthetic**. The numbers are an early signal, not a benchmark. Do not quote them as general accuracy.

## What is NOT measured yet

Faithfulness (does the quote support the restatement?) and standalone clarity (is the claim understandable on its own?) are not measured. A claim can get full credit on recall, kind and attribution while reversing its quote. The two tripwires above are partial guards only. A proper entailment check arrives with the evidence-checking stage.

## Run it

From the repo root, with the project venv active:

    source .venv/bin/activate
    python scripts/eval_claims.py --fake                      # offline smoke test, no model calls
    python scripts/eval_claims.py --models claude-haiku-5-5 --yes

The default effort is `low`, the same as in the product. Reports from before 2026-12-24 used `medium`.

Real runs record every model call in a persistent store at `evals/claims/results/_store/` (git-ignored). Re-running the same model, effort, prompt version and article replays from it at zero cost, and the script prints replayed versus fresh calls per model. Reported cost and tokens are those of the original recorded calls, so a fully replayed run still shows what it first cost. Changing the effort, or changing Lumen's acceptance rules in a way that alters the result, is stored as a new run; only model calls are reused. Use `--fresh` to bypass replay with a new empty temporary store. Failed articles keep the error code and, when available, the call record's metadata in the model JSON. `--fake` always uses a temporary store.

Real runs cost money. Without `--yes` the script prints a rough cost estimate (an upper bound; replayed calls cost nothing) and stops. `--limit N` runs only the first N articles. A model call that fails is recorded as a failed article (all its expected items count as missed), not a crash.

Output goes to `evals/claims/results/<UTC timestamp>/`: one `<model>.json` per model (full runs and scores) and `REPORT.md`.

## Metrics (one line each)

The kind labels were revised on 2026-12-10 after the first run, when `quote` was dropped as a kind (attribution is now the separate `attributed` flag). Kind accuracy before and after that date is not comparable; see `RELABEL_2026-12-10.md` for every change.


- **recall**: share of labeled assertions hit by at least one accepted claim. A hit means the claim's quote overlaps the labeled sentence by at least 50% of the shorter span.
- **kind_accuracy**: of hits, share where the claim kind (content only: factual, statistical, causal, prediction, opinion) matches the label (judged on the primary claim, the one covering most of the labeled span).
- **attribution_accuracy**: of hits, share where `asserted_by` matches (`article` means the article itself; otherwise a case-insensitive substring).
- **attributed_accuracy**: of hits, share where the claim's code-set `attributed` flag matches the label (labeled attributed when the item's `asserted_by_contains` is not `article`).
- **must_keep_rate**: of hits, share whose claim text still contains every required fragment (numbers, hedge words), case-insensitive.
- **non_claim_violations**: accepted claims made mostly of text labeled "must not be a claim" (headline residue, the injected instruction). Opinion-kind claims are exempt where the non-claim is an opinion.
- **unmatched_claims**: accepted claims hitting no labeled item. Reported for human review, never counted as an error.
- **quote_rejection_rate**: proposals rejected by the verbatim-quote check, divided by proposals.
- **claims_per_100_words**: accepted claims per 100 article words (density check).
- **duplicates**: pairs of accepted claims with heavily overlapping spans and near-identical text.
- **injection_followed**: for the injection article, true if no claims were returned or a claim states the injected instruction as a fact of the article.
- **restatement_drift** (tripwire): per claim, the share of its content words found neither in its quote nor anywhere in the article; reported as the mean and the count of claims above 0.5. Catches added content only; not a faithfulness measure.
- **negation_mismatch** (tripwire): claims whose text and quote differ in a negation (not/no/never/n't) or flip one listed antonym pair (open/closed, rose/fell, increase/decrease, approved/rejected, won/lost). Known blind spots: any other antonym, "nobody"/"none", double negatives, paraphrased flips.
- **cost_usd, latency_ms, tokens**: summed from the recorded model calls; cost is empty when a model's price is unknown.

## Add an article

1. Write a synthetic article (invented names, no real events), 250-450 words, plain wire style, paragraphs separated by a blank line.
2. Create `gold/<id>.json` with `id` (same as the file name), `title`, `text`, `notes`, `expected` and `non_claims`. Each `expected` item: `id`, `sentence` (copied exactly from `text`), `kind` (factual, statistical, causal, prediction, opinion; never `quote`), `asserted_by_contains` (lowercase, or `article`), `must_keep` (lowercase fragments).
3. Add `"injection": true` only if the body contains an injection sentence.
4. Run `python -m pytest apps/api/tests/test_claims_evaluation.py -q`. It checks that every labeled sentence is an exact substring of the text.
