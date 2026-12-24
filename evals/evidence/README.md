# Evidence stance evaluation

Lumen's constitution requires it to publish its own measured error rates. This folder holds a small labeled set and an offline harness for the evidence step.

## What the set is, and is not

- Short synthetic cases with invented places, people, organizations and figures. The label scheme follows AVeriTeC: `supported`, `contradicted`, `conflicting` and `insufficient`. No AVeriTeC data is used.
- Each case is one claim, one or more evidence documents, the expected overall stance and the expected number of independent streams on each side.
- The cases and the rules were written by the same author. This is a development set, not a holdout. It cannot show how the step performs on real news.
- Some cases are paraphrases or need world knowledge. The fixed rules are expected to miss them. They are kept in so the score shows it.

## Criteria, set before the first run

Gates. The script exits with an error if any fails:

| Gate | Denominator | Must be |
| --- | --- | --- |
| Fabricated quotes rejected | Scripted proposals marked as fabricated | 100% |
| Checker disagreement flagged | Scripted proposals whose label is the opposite of the fixed-rule reading | 100% |
| Disagreement raised when none was expected | Other accepted scripted proposals | 0% |
| Stream counts correct on both sides | Cases with scripted proposals, except those with a deliberate misreading | 100% |
| Same result after swapping the named parties | Cases with a swap | 100% |

Added with the review fixes on 2026-12-23:

| Gate | Denominator | Must be |
| --- | --- | --- |
| Overlong and contentless quotes rejected | Scripted proposals with an `expected_rejection` | 100% |
| Contradictions the first checker left out are shown | Quotes listed in `omitted_quotes` | 100% |
| Unsafe fact-check records refused or cleaned | Cases with `prior_checks` | 100% |

Reported but not gated: per-class precision and recall, accuracy, and the **false-certainty rate**, which is the share of `insufficient` and `conflicting` cases that were answered `supported` or `contradicted`. A wrong `insufficient` is a miss. A false certainty is worse.

The strongest rival explanation for a good score is that the rules fit these cases. Only a separately labeled set of real articles can rule that out.

## Run it

From the repo root, with the project venv active. Neither mode makes a model or network call:

    python scripts/eval_evidence.py --deterministic
    python scripts/eval_evidence.py --fake

- `--deterministic` scores the fixed-rule checker working alone.
- `--fake` scores the full two-checker pipeline with scripted model proposals. Its stance scores reflect the script in `cases.json`, **not** the quality of any model.
- Both modes run the gates.

Output goes to `evals/evidence/results/<UTC timestamp>/` (git-ignored): `results.json` and `REPORT.md`.

No published run scores a real model on this step.

## Change record

The first run, on 2026-12-23, used the original labels and passed every gate. In `--deterministic` mode it got 22 of 26 stances right, with 2 false certainties out of 12. Two things changed afterwards:

- **Relabeled:** `clipped-denial-disagreement` and `misread-figure-disagreement`, from `conflicting` to `contradicted`, with streams changed from 1 and 0 to 0 and 1. The first labels described what the pipeline shows when a scripted proposal is wrong, not what the passage says. Both false certainties in the first run came from these labels.
- **Stream gate narrowed:** those two cases are left out of it, because the script deliberately files their passage on the wrong side.

In `--fake` mode these two cases now count as misses. That is intended: when the checkers disagree, Lumen shows `conflicting` even if one of them was right.

The rules were then tightened using 164 hand-written sentence pairs, the first 164 in `apps/api/tests/fixtures/evidence/stance_pairs.json` which run as tests. On first contact, 1 of 53, 22 of 67 and 4 of 44 pairs were misread, mostly as false support. All were fixed, so those pairs are no longer evidence of how the rules handle unseen text.

A review then found faults the set did not cover, and 17 cases were added: reprints of the article, unusable quotes, omitted contradictions, negation across commas, debunking wording, unit conversion and unsafe fact-check records. The rules were fixed with these cases in view, so passing them shows the faults are fixed, not how the rules handle unseen text. On those 43 cases, both modes got 41 stances right with no false certainty. `--deterministic` missed the two paraphrases, and `--fake` missed the two deliberate misreadings described above. No earlier case was relabeled.

A trial on seven real articles on 2026-12-24 then found that the fixed rules invent contradictions. Seven cases were added in two categories: `rule_overreach` (four cases modeled on the false readings, with invented names) and `real_contradiction` (three close relatives that must still be caught). They were labeled before they were run. The older rules, `lumen.evidence.v0.3`, get the four `rule_overreach` cases wrong and the three others right. The current rules get all seven right, but they were changed with these passages in view. Seventeen sentence pairs were also added, five of them the real passages. A review then found real contradictions that the new rules lost, in dates with "before" or "until" and in figures without a repeated noun. Those were fixed, with 41 more pairs covering both directions. A second review found that a figure given for another action could count as support, which the older rules also did when the noun was stated. That was fixed with 42 more pairs and a test of sentence patterns. No existing case or pair was relabeled. On all 50 cases, both modes get 48 right, with the same misses as before.

Seven cases were added later that day, after a claim of "at least" a number was shown as contradicted by reports with a higher "at least" number: `both_can_hold` (four cases), `part_differs` (one) and two more under `real_contradiction`. They use invented events. They were labeled before they were run, but the rules had been written by then, so passing them does not show how the rules handle unseen text. Expected streams count only sources against the whole claim. All 57 cases pass the gates. `--deterministic` gets 54 stances right and misses `only-one-victim` besides the two paraphrases, because the rule for "only one" works only on a passage a model proposed. `--fake` gets 55 right. No existing case was relabeled.

## Add a case

Add an entry to `gold/cases.json`: `id`, `category`, `claim`, `expected_stance`, `expected_supporting_streams`, `expected_contradicting_streams`, `documents` and `proposals`. Give each document at least one sentence unrelated to the claim. A proposal has `document`, `evidence_quote`, `stance` (one of the four stances, or `other_count`), `rationale`, and optionally `fabricated` or `expects_disagreement`. Add `swap` with two names to test that swapping them changes nothing. Other optional fields:

- `subject_text`, `subject_published_at`: the article's own text, for example to make the documents reprints of it.
- `covered_documents`: which documents the coverage report includes. Leave it out for all, or use `[]` for no report.
- `omitted_quotes`: contradictions the script leaves out that must still be shown and flagged.
- `expected_rejection` on a proposal: the reason code must give for refusing it.
- `prior_checks`: ClaimReview `records`, how many lists to wrap them in (`nesting`), and the expected result.

 Label the case before running it, and record any later relabeling above.
