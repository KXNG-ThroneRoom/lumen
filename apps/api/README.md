# Lumen API

Local backend for Lumen. It has two paths:

- a **controlled demo path** that is deterministic and makes no network or model calls;
- a **real-article path** that fetches public articles and uses a language model to propose claims.

Neither presents conclusions as final truth. The job of both is to make the method inspectable: claims, quotes, uncertainty, reasons, limitations, and audit references.

Real-article routes:

- `POST /ingest/url` — fetches one public article through the safety guard, archives it, and extracts its text.
- `GET /documents/{document_id}` — stored article details and audit events.
- `POST /documents/{document_id}/claims` — model-assisted claim extraction. Every accepted claim quotes the article exactly.
- `GET /documents/{document_id}/claims` — the most recently stored extraction run.
- `GET /ledger/verify` — verifies the persistent audit ledger.

Claim extraction needs Anthropic credentials in the server's environment, sends the article text to Anthropic, and costs money unless the same call is already recorded. The model defaults to `claude-haiku-5-5`; set `LUMEN_MODEL` to change it. There is no local-model client yet. Tests use a fake client and never call a model.

Controlled demo routes:

- `GET /health` — service and doctrine status.
- `GET /sample` — deterministic controlled fixture analysis for the local demo.
- `POST /analyze` — deterministic local placeholder analysis for supplied text.
- `POST /ingest/manual` — controlled manual text assertion container with no URL fetching or live ingestion.
- `GET /audit/verify` — verifies the in-memory sample audit hash chain.

Demo-path stability notes:

- `/health` reports backend version `0.4.0` while the analysis envelope remains
  `lumen.analysis.v0.3`; v0.5 launch hygiene does not change the API schema or
  backend product behavior.
- `/sample` returns the controlled fixture topic `Fixture: regulation start-date
  contradiction` using local fixture data only.
- `/analyze` treats user-supplied text as local evidence that a claim was
  supplied, not evidence that the claim is true.
- `/ingest/manual` accepts the canonical `raw_text` + `input_method:
  manual_text` request shape and rejects legacy aliases before external clients
  depend on them.
- Claims expose `status`, `confidence_score`, `confidence_reason`,
  `evidence_refs`, `audit_reference`, and `limitations_ref`.
- Briefings expose uncertainty language, `limitations`, `limitations_ref`, and
  `audit_reference`.
- Confidence scores are deterministic method/scoring signals, not verdicts or
  instructions to believe a claim.
- Audit references and `/audit/verify` describe transformation-trace consistency;
  they do not prove the underlying claim.
- No controlled demo route performs LLM calls, paid API calls, or live
  ingestion. No route on either path performs telemetry or hidden network
  behavior.

Local run from repo root after installing dependencies in the project environment:

```bash
source .venv/bin/activate
python -m pip install -e 'apps/api[test]'
uvicorn --app-dir apps/api app.main:app --reload
```

Equivalent local run from `apps/api` after activating `.venv`:

```bash
cd apps/api
python -m pip install -e '.[test]'
uvicorn app.main:app --reload
```

Preferred verification from repo root:

```bash
bash scripts/verify_lumen.sh
```

The aggregate verifier selects `.venv/bin/python` when present, then falls back
to `python3` from `PATH`. Activate the project environment for consistent local
commands and dependency resolution:

```bash
source .venv/bin/activate
bash scripts/verify_lumen.sh
```

Focused API verification from repo root after activating `.venv`:

```bash
python -m pytest apps/api/tests -q
python -m compileall apps/api/app
```

Limitations:

- On the real-article path, claims are proposed by a model, can be incomplete or misstated, and are not checked against evidence.
- On the controlled demo path, claim extraction is a transparent placeholder and returns limitation metadata.
- Contradiction detection is fixture/rule based only and does not run on real articles.
- Confidence scores are deterministic method signals, not truth verdicts. Real articles are not scored yet.
- The demo audit chain is in-memory. The real-article ledger is persistent and append-only: tamper-evident, not tamper-proof.
