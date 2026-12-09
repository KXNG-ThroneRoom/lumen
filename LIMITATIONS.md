# Lumen Limitations

## Summary

Lumen is a tool for inspecting claims, evidence, uncertainty, provenance, and audit trails. It does not decide what anyone must believe, and it never issues true/false verdicts.

This file has two parts:

- **Part A — True today.** Limits of the code that exists now: the v0.6 local fixture demo.
- **Part B — Will apply once the pipeline ships.** Limits of the real pipeline being built per `docs/PLAN.md`. These do not describe current behavior.

Some limits apply in both cases and are listed under "Applies in both".

Related references:

- Rules for model use and network access: `CONSTITUTION.md`, Article XVII.
- API limitation fields: `docs/architecture/API_CONTRACT.md`.
- Where limitations must be shown: `docs/governance/GOVERNANCE_RULES.md`.
- How to challenge an output or a limitation: `ADVERSARIAL_REVIEW.md`.

## Part A — True today (v0.6 local fixture demo)

- The public UI shows one controlled, fixture-backed claim story with four tabs: Story, Evidence, Why uncertain, and Audit.
- No URL fetching, crawling, scraping, RSS polling, or network enrichment happens in the default demo path.
- No model calls happen in the default demo path.
- No screenshot input, phone app, user accounts, or hosted service exists yet.
- Manual input is controlled local text only. Submitted text, source labels, `source_url`, and URL-looking strings are user assertions and metadata. They are not fetched, authenticated, archived, or verified.
- Manual input is a container of claims, not evidence that the claims are true.
- Fixture data and manual submissions do not reflect the complexity of live news.
- Legacy or internal components may exist in the repository; they are not current product promises.

### Demo disclosures

Every demo flow, API sample response, and UI path must show or link this file close to the output it qualifies. Demos must state that:

- the output comes from a controlled fixture or controlled manual input;
- no live sources, URLs, or external data were fetched;
- confidence bands describe the documented method applied to the available inputs, not a verdict on reality;
- audit references explain how an output was produced; they do not prove the claim.

## Part B — Will apply once the pipeline ships

### Model-assisted extraction errors

Claims will be extracted with model help. Models can miss claims, split or merge them badly, misread who is making a claim, or misstate its type. Every extracted claim must quote exact text from its source or it is rejected, which blocks invented quotes but not every misreading. Model-assisted outputs will be labeled as such, and each model call will be recorded in the audit trail.

### Evidence-checker error

Deciding whether a piece of evidence supports or contradicts a claim is hard. On hard public benchmarks, the best available automated checkers are wrong roughly one time in four. Lumen's checkers will make errors of this kind. Lumen will publish its own measured error rates for each pipeline stage, and will widen the displayed confidence when its checkers disagree with each other. Treat every evidence link as something to inspect, not a settled finding.

### Incomplete coverage of blocked and paywalled sites

Lumen does not bypass paywalls, logins, or bot blocking. Sites that block automated access or sit behind a paywall will be missing or only partly covered, both as inputs and as evidence. Evidence that exists only on such sites may not be found, so "no evidence found" can mean "evidence not reachable".

### Screenshot inputs

A screenshot shows what the user captured. Lumen cannot confirm where it came from, whether it was edited, or whether it is complete. The source of a screenshot is user-supplied and unverified, and outputs will say so. Reading text from images can also introduce errors.

### Hosted-budget caps

A hosted Lumen service may pay for model calls from a capped, publicly disclosed budget. When the budget is used up, the hosted service may slow down, queue requests, analyze less, or pause model-assisted steps until the budget resets. Users can supply their own key or self-host with a local model. Funding never changes results: the same inputs and rules give the same confidence and status whoever pays.

### Local model quality

Lumen must run without any paid key, using a local model. Smaller local models may extract claims and match evidence less accurately than larger hosted ones. Results will record which model was used so the difference can be inspected.

## Applies in both

### Analytical limits

Lumen may fail or underperform when:

- source coverage is incomplete;
- primary evidence is missing;
- source metadata is unavailable;
- claims are ambiguous or nested;
- translation is required;
- images or video lack provenance;
- timestamps are unclear;
- adversaries seed coordinated narratives;
- sources cite each other circularly;
- anonymous claims are laundered through multiple outlets;
- events change after the analysis is run;
- evidence is forged, selective, or taken out of context.

### Confidence limits

Confidence bands are method explanations, not instructions to believe.

A high band means the published rules found stronger support in the available inputs. It does not remove uncertainty.

A low or unknown band does not mean a claim is false. It means Lumen lacks adequate support under its rules.

### Source-independence limits

Source-dependency detection is limited. It may miss shared ownership, undisclosed funding, copied reporting, syndicated material, or a common anonymous origin. When independence is unclear, Lumen should say so rather than raise confidence.

### Audit limits

Audit logs are tamper-evident, not tamper-proof. Hash-chain verification can detect inconsistent changes but cannot prevent deletion, replacement, or full regeneration by someone with filesystem access.

## User responsibility

Inspect the sources, quotes, limitations, uncertainty notes, audit references, and confidence reasons. Lumen is built to support judgment, not replace it.

You can challenge a limitation, a confidence reason, audit completeness, or interface wording through `ADVERSARIAL_REVIEW.md`.
