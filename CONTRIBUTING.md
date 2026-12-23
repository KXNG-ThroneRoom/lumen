# Contributing to Lumen

Lumen welcomes contributions that make claim inspection, evidence visibility, uncertainty handling, provenance, governance, and auditability clearer.

The project doctrine is mandatory:

- Methods over conclusions.
- More informed humans, not a new oracle.
- Lumen does not determine truth.
- Unknown, unresolved, unsupported, contradicted, and contested are valid outcomes.
- Confidence is a documented method signal, not a command to believe.

## Before you contribute

Read these first:

- `CONSTITUTION.md`
- `LIMITATIONS.md`
- `README.md`
- `docs/PLAN.md`
- `docs/architecture/API_CONTRACT.md`
- `docs/architecture/DEMO_FLOW.md`
- `docs/governance/GOVERNANCE_RULES.md`
- `docs/governance/CONFIDENCE_SCORING.md`
- `ADVERSARIAL_REVIEW.md`

If your change affects a public output, confidence scoring, limitation disclosure, audit trail, source-dependency logic, or demo wording, treat it as a governance-relevant change.

## Current scope boundary

`docs/PLAN.md` sets the scope. Two paths exist, with different rules.

**Controlled demo path** (`/sample`, `/analyze`, `/ingest/manual`, `/audit/verify`, and the home page). It stays local, deterministic, and fixture-backed or manual-only: no network calls and no model calls. Manual/local submissions are assertion containers for inspection, not proof that an article, excerpt, source label, or URL-looking string is true. A `source_url` supplied with manual text is metadata and is never fetched.

**Real-article path** (`/ingest/url`, `/documents/...`, `/ledger/verify`, and the `/inspect` page). Network fetching and model calls are allowed here, under `CONSTITUTION.md` Article XVII:

- every fetch goes through the guard in `apps/api/app/fetch/`, honors robots.txt, and never works around a paywall, login, or bot block;
- models only propose; code accepts, rejects, scores, and labels;
- every accepted claim quotes exact text from its source;
- every model call is recorded in the ledger;
- tests run offline, with a fake model client and no real network.

On either path, do not add or imply:

- crawling, RSS polling, or bulk collection;
- secrets in the repository, telemetry, or hidden network calls;
- a feature that only works with a paid key, unless the gap is disclosed in `LIMITATIONS.md` as claim extraction is today;
- evidence checking, complete coverage, or accuracy the code does not have;
- article-level truth labels or final authority language;
- propaganda-detection, deception-proof, or perfect-neutrality claims;
- blockchain anchoring, accounts, or personalization unless explicitly scoped later.

Use controlled fixtures, controlled manual/local input, and explicit limitation labels. If a capability is partial, fixture-backed, stubbed, manual-only, or deferred, say so close to the output. Do not describe legacy internal components as the current public UI.

## Public wording rules

Allowed framing:

- "Lumen exposes claims, evidence, uncertainty, provenance, and audit trails."
- "Confidence explains the documented rule path for available inputs."
- "The demo uses controlled fixtures."
- "Manual/local input is an assertion container, not verified truth."
- "A source URL supplied with manual text is metadata. Only a URL submitted for ingestion is fetched and preserved."
- "Claims were proposed by a model, quoted exactly, and have not been checked against evidence."
- "Audit trails record method traceability."
- "Contradictions are exposed, not automatically resolved."

Avoid or explicitly prohibit:

- "Lumen proves..."
- "Lumen settles..."
- "truth score" or "truth engine"
- "production intelligence"
- "global coverage"
- "propaganda detector"
- "deception proof"
- any language that tells users what to believe.

## Development setup

Backend:

```bash
cd apps/api
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"
uvicorn app.main:app --reload
```

Frontend:

```bash
cd apps/web
npm install
npm run dev
```

Optional local Compose path:

```bash
docker compose --profile dev up
```

If the Compose path drifts from package metadata, prefer the explicit backend/frontend commands and update Compose in a scoped infrastructure change.

## Verification expectations

Run the checks relevant to your change. For full local demo verification from the repo root:

```bash
bash scripts/verify_lumen.sh
```

The aggregate gate prefers `.venv/bin/python` when present, so contributors do
not accidentally treat a host Python without pytest as a product regression.

For docs or UI wording changes, also scan for overclaiming language and inspect matches manually:

```bash
git grep -nE 'truth machine|truth score|truth engine|oracle|proves|settles|final verdict|production intelligence|global coverage|propaganda detector|propaganda detection|deception proof'
```

A match is acceptable only when it appears as a prohibition, limitation disclosure, or governance warning.

## Pull request checklist

A contribution is not ready for review unless it answers:

- What claim-inspection, evidence-visibility, uncertainty, provenance, or audit problem does this improve?
- Which files and public surfaces changed?
- Which limitations remain visible to users?
- Which governance/scoring/audit rules are affected?
- Which tests or verification commands were run?
- Does the controlled demo path stay free of network and model calls?
- Does any new fetch use the guard, and is any new model call recorded and limited to proposing?
- Does the change avoid hidden scoring, hidden weighting, telemetry, secrets, and fake capability claims?
- Does the change avoid overwriting, deleting, or mutating original evidence without explicit review?

## Challenge and review path

Use `ADVERSARIAL_REVIEW.md` to challenge a rule, output, score, limitation disclosure, audit trail, or wording choice.

Accepted or partially accepted challenges should update the relevant docs, tests/evals, and audit notes. Governance changes must be public, versioned, and reviewable; silent scoring or disclosure changes are prohibited.
