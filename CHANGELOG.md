# Changelog

All notable changes to Lumen are recorded here. This file and `docs/PLAN.md` are the only planning and history documents going forward.

## 2026-12-09 — Realignment to the original blueprint

Lumen had narrowed to a fixture-only local demo. This change restores the original goal: analyze real articles and show claims, evidence, source independence, confidence and an audit trail.

- **Constitution amended** to allow governed model help and network fetching. Models propose; deterministic rules decide confidence; every model call is logged; every claim must quote its source exactly; no paid key is ever required.
- **Restraint roadmap replaced.** `docs/PLAN.md` is now the canonical plan.
- **v0.x scope documents and checklists moved** to `docs/archive/`. Nothing was deleted.
- **CI added** to run the verification script on every push.
- **Direction set:** phone-first app; URL, share, screenshot and pasted-text input; hosted backend with a capped model budget, an own-key option and self-hosting.

## History before realignment (v0.2–v0.6, May 24–25, 2026)

Lumen was built in two days as a deterministic local demo. v0.2 delivered the backend core: Pydantic models, a hash-chained audit ledger, rule-based confidence scoring with caps, a source graph primitive, a fixture contradiction detector and a briefing generator. v0.3 stabilized the API contract between backend and frontend. v0.4 and v0.5 simplified the interface from a seven-panel dashboard to a four-tab claim story and prepared the repository for public release. v0.6 added a controlled manual text input path that hashes and audits pasted text as an unverified assertion. Throughout, model calls and network access were prohibited, and claim extraction and contradiction detection remained placeholders.
