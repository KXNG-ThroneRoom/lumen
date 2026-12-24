# Lumen

Lumen is free, open-source public infrastructure for inspecting news claims.

It does not tell you what is true. It shows the claims in a piece of news, the evidence for and against each one, where claims contradict each other, how independent the sources really are, how uncertain the picture is, and an audit trail of how every output was produced.

> Methods over conclusions. More informed humans. Not a new oracle.

## What is being built

A phone-first app. You give it a news item in one of four ways: a URL, a share from another app, a screenshot, or pasted text. Lumen then:

- splits the item into individual claims, each quoting exact text from the source;
- looks for evidence that supports or contradicts each claim;
- checks whether many sources are really one source repeated;
- shows a confidence band and status for each claim, with visible reasons;
- shows its limitations next to every output;
- records every step, including every model call, in a tamper-evident audit trail.

Lumen fetches public articles and uses language models to help with extraction and matching, under binding rules set in `CONSTITUTION.md` (Article XVII):

1. Models propose; deterministic published rules decide confidence and status.
2. Every model call is recorded in the audit trail with prompt version and hash, model name and version, parameters, and output hash.
3. Every extracted claim must quote exact text from its source, or it is rejected.
4. No paid key is ever required. Lumen stays runnable with a local model, and self-hosting stays possible.

A hosted service may pay for model calls from a capped, publicly disclosed budget, and users may bring their own key. Funding never buys different results. Lumen does not bypass paywalls; it analyzes what a reader can already see.

Lumen publishes what it has measured for each pipeline stage in [docs/evals/MEASURED_ERROR_RATES.md](docs/evals/MEASURED_ERROR_RATES.md), and widens confidence when its checkers disagree. Accuracy on real news is unmeasured.

The full plan is in `docs/PLAN.md`.

## Current status

Two paths exist side by side. The real pipeline is partly built, per `docs/PLAN.md`.

**Real articles (the `/inspect` page).** Works today, on your own machine:

- Give it a public article link, pasted text, or a screenshot. Words in a screenshot are read on your machine if Tesseract is installed. For a link, Lumen fetches the page behind a safety guard, honors robots.txt, extracts the text, and stores the original page unmodified.
- A language model proposes claims. Code accepts a claim only if its quote is found in the text, and rejected proposals are kept and counted.
- The page then shows each claim with its status, confidence band, passages for and against, and reasons; how many sources are independent (reprints of one wire story count as one); and the recorded steps with a ledger check.
- Image or source details, headline and wording analysis, and challenges are on the same page.
- Every step and every model call is recorded in a persistent, tamper-evident ledger.

Know before you try it:

- Claims are compared only with other accounts. The page searches GDELT, Google News and, if you set one up, your own search server, unless you clear the checkbox. In both live runs without a search server the search returned no usable article, so evidence appeared only for articles added by hand. Expect to add links or text yourself.
- Words read from a screenshot can contain mistakes. Check them on the page and correct them if needed. Without Tesseract installed, you need to type them.
- An analysis sends the text to Anthropic by default and may cost money. You can use a signed-in Claude Code or a model on your own machine instead; see `apps/api/README.md`. Local model quality has not been measured. Fetching and reading an article needs no model.

**Controlled demo (the home page).** Local, deterministic, no network or model calls:

- Four tabs (Story, Evidence, Why uncertain, Audit) showing one fixture-backed claim story: "When does the regulation start?"
- Controlled manual text input through the API. Submitted text, source labels, and URLs are treated as user assertions, not facts. A URL supplied with manual text is stored as metadata only and is not fetched.
- Deterministic confidence rules with visible reasons, a local hash-chained audit trace, and visible limitations.

What does not exist yet: evidence search beyond related coverage, reading text from images, share input, the phone app, a hosted service, or any accuracy measurement on real news.

## What Lumen is not

- Not an oracle, truth machine, or fact-check verdict service. It never labels a claim or article true or false.
- Not complete coverage. It will miss sources, especially paywalled or bot-blocked sites.
- Not error-free. Model extraction and evidence checking make mistakes; how often on real news is unmeasured.
- Not propaganda detection, deception proof, or proof of intent.
- Not a way around paywalls or logins.
- Not a tracking product: no telemetry, no hidden scoring, no paid tier with better answers.

## Run what exists today

These commands are for local development and inspection, not production deployment.

### Backend API

```bash
cd apps/api
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"
uvicorn app.main:app --reload
```

Useful local endpoints:

```text
GET  http://localhost:8000/health
GET  http://localhost:8000/sample
POST http://localhost:8000/analyze
GET  http://localhost:8000/audit/verify
POST http://localhost:8000/ingest/url
GET  http://localhost:8000/documents/{document_id}
POST http://localhost:8000/documents/{document_id}/claims
GET  http://localhost:8000/documents/{document_id}/claims
GET  http://localhost:8000/ledger/verify
```

`POST /documents/{document_id}/claims` makes paid model calls unless the same calls are already recorded. The model defaults to `claude-haiku-5-5`; set `LUMEN_MODEL` to change it.

The response contract is documented in `docs/architecture/API_CONTRACT.md`.

### Frontend demo UI

```bash
cd apps/web
npm install
npm run dev
```

Open the URL printed by the dev server, usually `http://localhost:3000`. You should see the four-tab claim story with a visible local-only limitation note. With the API running on port 8000, open `/inspect` to try a real article.

### Optional Docker Compose

```bash
docker compose --profile dev up
```

If dependency metadata changes, prefer the explicit commands above until Compose is updated.

## Verify

From the repo root:

```bash
bash scripts/verify_lumen.sh
```

This runs API tests, API compile checks, static UI checks, the web typecheck, and institutional-memory index validation. It prefers `.venv/bin/python` when present.

Before any public claim about Lumen, also check docs and UI copy for overclaims:

```bash
git grep -nE 'truth machine|oracle|proves|settles|production intelligence|global coverage|propaganda detection|deception proof'
```

Matches should be prohibitions or limitation notes, not product promises.

## Repository map

```text
apps/api/                  FastAPI backend and deterministic primitives
apps/web/                  Next.js demo UI
packages/                  Governance, scoring, audit ledger, extraction, ingestion, source graph, briefing
docs/architecture/         Blueprint, system design, API contract, roadmap
docs/evals/                Measured error rates
docs/research/             Research behind the design, mapped to the code
docs/governance/           Public rules and scoring method
docs/archive/              Older v0.x scope documents, kept for history
examples/, evals/          Sample data and evaluation cases
```

## Read next

- `docs/PLAN.md` — the canonical build plan.
- `CONSTITUTION.md` — doctrine, non-oracle rules, and rules for model use and network access.
- `LIMITATIONS.md` — what is wrong or missing today, and what will apply once the pipeline ships.
- `CHANGELOG.md` — what changed and when.
- `docs/architecture/ROADMAP_TO_V1.md` — MVP, fast follow, later, and v1 criteria.
- `docs/governance/CONFIDENCE_SCORING.md` — how confidence is computed.
- `docs/evals/MEASURED_ERROR_RATES.md` — what has been measured, and on what.
- `docs/research/EPISTEMIC_INFRASTRUCTURE_RESEARCH.md` — the research behind the design and what is not built.
- `evals/symmetry/README.md` — checks that the fixed rules treat both sides of a story alike.
- `ADVERSARIAL_REVIEW.md` — how to challenge outputs, rules, or wording.
- `CONTRIBUTING.md` — how to contribute.

## Trust model

Lumen earns trust by being inspectable, not by being authoritative. Every confidence band comes with reasons, every claim with a source quote, and every step with an audit record. An audit record shows how an output was produced; it does not prove the claim is correct.
