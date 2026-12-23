# Lumen Roadmap to v1

This is a short roadmap. The detailed, canonical plan is `docs/PLAN.md`. Where the two differ, `docs/PLAN.md` wins.

Every stage is bound by `CONSTITUTION.md`: no verdicts, uncertainty as a first-class output, limitations next to outputs, no telemetry, no hidden scoring, free forever, and the four rules for model use in Article XVII.

## Where we are

Lumen can fetch a real public article, store it, and extract claims with exact quotes using a model. Through the API it can also count independent sources, compare claims with other stored articles, and return a scored briefing. The app does not show those results yet, and evidence search is limited to related coverage. The v0.6 controlled demo still runs alongside. `CHANGELOG.md` records what shipped and when.

Older v0.x scope documents (v0.4 to v0.6 scopes, MVP phases, launch checklists, deferred-work lists) are in `docs/archive/` for history. They no longer set current scope.

## MVP

Scope and milestones: see `docs/PLAN.md`.

In short: a phone-first web app that takes a URL, share, screenshot, or pasted text, extracts quoted claims with model help, looks for supporting and contradicting evidence, flags source dependency, and shows confidence bands with reasons, limitations, and a full audit trail. It runs with a local model and no paid key.

## Fast follow

- Native iOS and Android apps, including the system share sheet.
- Narrative framing analysis (hero, villain, victim, threat, omitted context, emotional language), labeled as analysis, not fact.

## Later

- Outlet ownership, funding, and bias data, with sources for each entry.
- Image and video inputs, including provenance checks.
- Multilingual input and translation, with translation errors disclosed.
- A public challenge workflow so users can dispute outputs and see how each challenge was resolved.

## v1 criteria

Lumen is not called v1 until all of these hold:

- The full pipeline works end to end on real public articles from all four input types.
- Measured error rates for each pipeline stage are published and kept current.
- Confidence and status come only from versioned, published, tested rules; models only propose.
- Every model call is in the audit trail with prompt version and hash, model name and version, parameters, and output hash, and recorded analyses replay exactly.
- Every displayed claim quotes exact source text.
- Lumen runs fully with a local model and no paid key, and self-hosting is documented and tested.
- Any hosted budget is capped and publicly disclosed.
- Limitations appear next to every output, and the challenge process is public.
- Docs, tests, and public wording agree with what the code actually does.

## Not on the roadmap

- True/false verdicts or article-level truth labels.
- Paywall or login bypass.
- Telemetry, engagement optimization, or hidden scoring.
- Paid tiers that change results.

Changing any of these requires a public constitutional amendment.
