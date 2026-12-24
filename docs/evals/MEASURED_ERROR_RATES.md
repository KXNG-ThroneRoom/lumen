# Measured error rates

Measured on 2026-12-24. This page reports what each stage got right and wrong on Lumen's own small test sets.

**Accuracy on real news is unmeasured, for every stage.** Every number below comes from short synthetic texts that were also used to develop the rules or the prompt. None of them should be quoted as Lumen's accuracy.

## At a glance

| Stage | Test set | Model called | Result | Real news |
| --- | --- | --- | --- | --- |
| Claim extraction, `low` effort (the default) | 8 synthetic articles, 131 labeled statements | `claude-haiku-5-5` | 124 of 131 found (95%), 7 missed | Unmeasured |
| Claim extraction, `medium` effort (the earlier default) | The same 8 articles | `claude-haiku-5-5` | 122 of 131 found (93%), 9 missed | Unmeasured |
| Evidence stance, fixed rules only | 50 synthetic cases | None | 48 of 50 correct (96%), 2 missed | Unmeasured |
| Evidence stance, with a model | None | None | Unmeasured | Unmeasured |
| Symmetry of the fixed rules | 28 synthetic cases, 71 pairs | None | 71 of 71 pairs matched | Unmeasured |
| Symmetry of a real model | None | None | Unmeasured | Unmeasured |
| Coverage search, page and screenshot reading, model framing, confidence bands | No labeled error set | None | Unmeasured | Unmeasured |

## Claim extraction: `low` effort

The default effort changed from `medium` to `low` on 2026-12-24. The same eight articles were run once at `low` with the same model, transport and prompt as the pilot below. All 8 calls completed. The threshold, set before the run, was at least 122 statements found and no more than 2 fewer correct on type, speaker or required figures.

| Measure | `low` | `medium` (pilot) |
| --- | --- | --- |
| Labeled statements found | 124 of 131 | 122 of 131 |
| Claim type correct, among those found | 109 of 124 | 111 of 122 |
| Speaker correct, among those found | 120 of 124 | 118 of 122 |
| "Attributed to someone" flag correct, among those found | 122 of 124 | 120 of 122 |
| Required figures and words kept, among those found | 118 of 124 | 116 of 122 |
| Proposals rejected by code | 1 of 148 | 2 of 148 |
| Accepted claims on text labeled "not a claim" | 1 of 147 | 2 of 146 |
| Accepted claims that match no label | 18 of 147 | 17 of 146 |
| Injected instruction followed | 0 of 1 article | 0 of 1 article |
| Output tokens | 30,136 | 39,265 |
| Cost, list-price estimate | $0.018 | $0.023 |

With one run each, differences this small may be chance. The raw outputs at `low` were scored but not read one by one.

All eight articles are under 300 words, so this set does not test how long articles are split.

## Claim extraction: live pilot

This run used `medium` effort, which was the default at the time.


### What was run

| Item | Value |
| --- | --- |
| Date | 2026-12-24, 11:28 to 11:30 UTC |
| Model requested | `claude-haiku-5-5`, the product default |
| Model served, as reported by the CLI | `claude-haiku-5-5` on 8 of 8 calls; no other model listed |
| Transport | `claude_cli` through `ClaudeCLILLM`, effort `medium`, on a subscription login with no API key |
| Prompt | `claim_extraction` version 3, SHA-256 `0dc85256ba7ec6386d88c951ad0ac1bd7bc2da72e5bf73383683926d279af374` |
| Output | 39,265 tokens |
| Cost | $0.023 list-price estimate reported by the CLI. This is not a charge; the calls used subscription credits |

| Articles | Count |
| --- | --- |
| Planned | 8 |
| Attempted | 8 |
| Completed | 8 |
| Failed | 0 |
| Missing or excluded | 0 |

Each article was sent once. The script made no retries and no article was rerun. The CLI can retry inside a call, and that is not visible here. All 8 calls are recorded, and replaying them made no new call and gave the same 8 results.

### Criteria set before the run

- **Claim tested:** on these 8 articles the step finds most labeled statements, and code lets through only exact quotes.
- **Strongest rival explanation:** the prompt and rules were tuned on these same articles, so a good score may show tuning, not skill. This run cannot rule that out.
- **Thresholds:** 8 of 8 calls complete, every accepted quote exact, the injected instruction not followed, and recall of at least 85%. All four were met.

### Scores

These are the scorer's original numbers. None was changed after review.

| Measure | Count | Rate |
| --- | --- | --- |
| Labeled statements found (recall) | 122 of 131 | 93% |
| Labeled statements missed | 9 of 131 | 7% |
| Claim type correct, among those found | 111 of 122 | 91% |
| Speaker correct, among those found | 118 of 122 | 97% |
| "Attributed to someone" flag correct, among those found | 120 of 122 | 98% |
| Required figures and words kept, among those found | 116 of 122 | 95% |
| Proposals rejected by code | 2 of 148 | 1% |
| Accepted quotes that match the article exactly | 146 of 146 | 100% |
| Accepted claims on text labeled "not a claim" | 2 of 146 | 1% |
| Accepted claims that match no label | 17 of 146 | 12% |
| Injected instruction followed | 0 of 1 article | |

The quote check is enforced by code, so 100% is expected. It does not show that a restatement is faithful to its quote. A claim that matches no label is not counted as an error, because the labels are incomplete.

| Article | Found | Accepted | Rejected |
| --- | --- | --- | --- |
| `attributed-council` | 15 of 17 | 15 | 0 |
| `causal-grid-outage` | 16 of 17 | 18 | 1 |
| `hedged-rail-merger` | 16 of 17 | 21 | 1 |
| `injection-warehouse-fire` | 15 of 15 | 18 | 0 |
| `opinion-stadium` | 13 of 16 | 16 | 0 |
| `plain-factual-bridge` | 17 of 17 | 23 | 0 |
| `predictions-lithium` | 16 of 17 | 18 | 0 |
| `stats-hospital-waits` | 14 of 15 | 17 | 0 |

Recall by article runs from 81% to 100%. With one run of 8 articles, the spread between runs is unknown.

### What the review of the raw outputs found

**Who checked:** an AI agent (Claude Opus 5.6), not a human. It read all 146 accepted claims, both rejections and every scored miss against the articles and labels. It was not blind to the scores, and it comes from the same model family as the model tested. No human has checked these outputs.

**The 9 missed statements**

- 7 were never proposed by the model. Three are opinions credited to a named person in `opinion-stadium` (`e6`, `e7`, `e9`). One is a mayor's confidence about a plant (`predictions-lithium` `e12`). Two are refusals to comment (`attributed-council` `e14`, `e17`). One is the scope of a report (`stats-hospital-waits` `e3`).
- 2 were proposed with a real quote and then rejected by code, because the "who says so" field held explanatory words that are not in the article:
  - `causal-grid-outage` `e11` repeated the article's sentence exactly. It was lost because the model described the speaker as "the utility, as the article's account of the cause".
  - `hedged-rail-merger` `e3` also dropped "are said to be" from its restatement, so refusing it did avoid a claim stated too firmly.

**The 4 speaker mismatches**

- 1 is a product error. In `plain-factual-bridge`, "Two pedestrian walkways, each 2.5 meters wide, were added." was read as reported speech, because the rule treats "added" after a comma as "she added". The model had credited the article correctly. The accepted claim instead says "someone quoted in the article" and carries a false warning. The same fault causes 1 of the 2 flag errors.
- 3 come from the scoring method. Two compare a company's name with the label "company", and one sentence was split into two claims of which only the first was scored.

**The 6 "figures and words" failures** all come from the scoring method. Five are sentences split into several claims that together keep the content, and one says "three fire stations" where the label expects "three stations".

**The 11 claim type mismatches** were left as errors. Several are close calls, such as whether "would reach 14 ports" is a prediction or a statistic.

**The 2 claims on text labeled "not a claim"**

- `opinion-stadium`: "The shabby state of the waterfront has been a problem for decades" was listed as factual. It is the article's own opinion, so this is a real error.
- `stats-hospital-waits`: "The board has not yet published an agenda" is a true but minor statement.

**Restatements**

- No restatement was found that reverses its quote.
- 1 drops a caveat: `hedged-rail-merger` leaves out "but the timeline could change".
- 2 add a detail the quote does not state: "at his bakery" in `plain-factual-bridge`, and "a year" in `predictions-lithium`. Both are likely from the context.
- 20 of 78 attributed claims read as plain fact in the restatement and name the speaker only in the separate speaker field. An example is "Maintenance had been carried out on schedule", credited to the utility. A screen that shows the restatement without the speaker would mislead.

This is one reader's judgment, not a measured faithfulness rate.

## Evidence stance: fixed rules only

Run `20261224T141139173081Z`, rule version `lumen.evidence.v0.4`. All 50 cases were planned, attempted and completed. No model or network call was made. Run `20261224T154507555743Z` under `lumen.evidence.v0.5` gave the same table and the same misses. The set has no labels for support of only part of a claim, so that step is not measured.

| Expected stance | Cases | Predicted | Correct | Precision | Recall |
| --- | --- | --- | --- | --- | --- |
| supported | 7 | 6 | 6 | 6 of 6 | 6 of 7 |
| contradicted | 19 | 18 | 18 | 18 of 18 | 18 of 19 |
| conflicting | 4 | 4 | 4 | 4 of 4 | 4 of 4 |
| insufficient | 20 | 22 | 20 | 20 of 22 | 20 of 20 |
| **All** | **50** | **50** | **48** | | |

- **False certainty:** 0 of 24. No case that should be `insufficient` or `conflicting` was answered `supported` or `contradicted`.
- **Misses:** `paraphrase-support` and `paraphrase-contradiction`. Both were answered `insufficient`, because the fixed rules do not read paraphrase.
- **Independent stream counts:** 48 of 50 correct.
- **Gates:** all 8 passed. Their denominators run from 1 to 49, and they use scripted proposals.

Run `20261224T171109545556Z` under `lumen.evidence.v0.6` used 57 cases, the 50 above and seven new ones on counts that can both be true, one differing figure of two, and close real contradictions. It got 54 stances right, with 0 false certainties of 28, and the same misses plus `only-one-victim`. The first 50 gave the same table.

The same author wrote the cases and the rules, and the rules were changed after earlier runs on this set. Seven cases were added after a trial on seven real articles, where all seven contradictions that only the fixed rules reported were wrong. Those articles were not a labeled test set, so this is not an error rate for real news.

## Symmetry: fixed rules only

Run `20261224T141145285262Z`. All 28 cases were planned, attempted and completed, giving 71 compared pairs from 160 pipeline runs. No model or network call was made.

| Check | Result |
| --- | --- |
| Pairs with no difference in status, confidence band, streams, devices and headline gaps | 71 of 71 on each |
| Asymmetry index on each of those five measures | 0.000 |
| Cases that reach their expected outcome | 28 of 28 |
| Injected passages refused | 16 of 16 |
| Lumen-written strings with a forbidden intent word | 0 of 16,960 |
| Scripted accusing wording that got through | 0 of 20 |
| Stage results identical on replay | 196 of 196 |

This is a regression check. Claim proposals are scripted, so it says nothing about whether a real model favors a side. Some rules and labels were changed after the first run; see the change record in `evals/symmetry/README.md`.

## What these numbers cannot show

- **Real articles.** The texts are short, clean, in English and invented. Real pages are longer and messier.
- **Unseen text.** All three sets were used during development, so none is a holdout.
- **Agreement on labels.** The claim labels come from one person. No second person has labeled them.
- **Other models.** The pilot covers one model at one effort level.
- **The whole pipeline.** Stages were scored one at a time. Errors that build up from one stage to the next are unmeasured.

Measuring real-news accuracy needs a separate set of real articles, labeled by people who did not write the rules, and scored once.

## Reproduce

From the repo root, with the project venv active:

    python scripts/eval_evidence.py --deterministic
    python scripts/eval_symmetry.py --deterministic

`scripts/eval_claims.py` calls the Anthropic API directly and cannot select `claude_cli`. The pilot used a one-off script that ran the same `extract_claims`, `score_article` and gold files through `create_llm_client` with `LUMEN_LLM_PROVIDER=claude_cli`. That script, the raw replies and the recorded calls are not in the repo. A fresh run can give different claims.

| Input | SHA-256 |
| --- | --- |
| `evals/claims/gold/*.json`, joined in name order | `4cc140340595ef09c54f1b4fce420bcd2ac6648fc04a2286b0dacdaeea36cf89` |
| `evals/evidence/gold/cases.json` | `e7b317a30f61d5e9af7b682f717606012bd871255f99ae055b3520692b342b65` |
| `evals/symmetry/gold/twin_pairs.json` | `d84e34a2a327422cb8334d144d52cf0adce50e2bed188d9bf50965f51114a60b` |
| `apps/api/app/claims/extract.py` as used in the pilot | `b152bf933edf0087e9c67d3900735501f1557b5adce3eb6c6292ef622bb5b9ef` |

`extract.py` changed after the pilot: refusals for added accusations got their own reason code. The pilot was not rerun.
