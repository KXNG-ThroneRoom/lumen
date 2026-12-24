# Lumen API

Local backend for Lumen. It has two paths:

- a **controlled demo path** that is deterministic and makes no network or model calls;
- a **real-article path** that fetches public articles or accepts pasted text or screenshots, and uses a language model to propose claims.

Neither presents conclusions as final truth. The job of both is to make the method inspectable: claims, quotes, uncertainty, reasons, limitations, and audit references.

Real-article routes:

- `POST /ingest/url` — fetches one public article through the safety guard, archives it, and extracts its text.
- `POST /ingest/text` — stores pasted article text, a social post, a transcript or an excerpt. Any link supplied with it is kept as an unverified label and never opened.
- `POST /ingest/screenshot` — stores an image, reads its words with a local Tesseract if none are supplied, and lists provenance signals. Never says whether an image shows what it appears to show.
- `GET /documents/{document_id}/provenance` — the most recently stored provenance report for a screenshot.
- `GET /documents/{document_id}` — stored article details and audit events.
- `POST /documents/{document_id}/claims` — model-assisted claim extraction. Every accepted claim quotes the article exactly.
- `GET /documents/{document_id}/claims` — the most recently stored extraction run.
- `POST /documents/{document_id}/coverage` — groups related articles by common origin and counts separate evidence streams. No model is used.
- `GET /documents/{document_id}/coverage` — the most recently stored independence report.
- `POST /documents/{document_id}/evidence` — compares claims with exact passages from other stored documents, using a model and a fixed-rule checker, or the rules alone.
- `GET /documents/{document_id}/evidence` — the most recently stored evidence run.
- `POST /documents/{document_id}/framing` — lists persuasive wording and headline differences, labeled "analysis, not fact". Never affects scoring.
- `GET /documents/{document_id}/framing` — the most recently stored framing run.
- `POST /documents/{document_id}/analyze` — runs every stage and returns a briefing with a status and confidence band for each claim, details other reports have that this article does not, and background from Wikipedia.
- `GET /documents/{document_id}/briefing` — the briefing for the newest stored stages. No network or model calls.
- `POST /challenges` — files a challenge to an output or rule, or a publisher's reply.
- `GET /challenges` — lists challenges with their current status and every decision. Filter with `document_id` and `target_id`.
- `POST /challenges/{challenge_id}/resolve` — adds a decision. Nothing earlier is changed.
- `GET /ledger/verify` — verifies the persistent audit ledger.

### Getting a briefing

Ingest the article and at least one related article first. Then:

```bash
curl -X POST http://127.0.0.1:8000/documents/<document_id>/analyze \
  -H 'content-type: application/json' \
  -d '{"related_document_ids": ["<other_id>", "<another_id>"]}'
```

- This calls the selected model, which may cost money. Add `"deterministic_only": true` to use fixed rules alone; claims must already have been extracted.
- Repeating the same request returns the same briefing without new model calls.
- `unmentioned_details` lists sentences from other reports with something this article does not mention. It takes one extra model call, which runs beside the evidence check. In four live runs on 2026-12-24 with the default model it took 4 to 10 seconds and cost about $0.002 or less. Without a model, the briefing says the comparison was not made.
- `background` gives up to four topics from the article in Wikipedia's own words. It runs only with `"discover": true`, takes one extra model call and a few keyless requests to `en.wikipedia.org`, and runs beside the coverage search. In live runs with the default model the call took 2 to 5 seconds and cost about $0.001. Set `LUMEN_BACKGROUND=off` to turn it off.
- Without related articles, checkable claims stay `unchecked` with a wide band.
- Bands and statuses come only from the rules in `app/scoring_v3.py`, listed in `docs/architecture/API_CONTRACT.md`.

### Checking source independence

Compare documents that are already stored. This makes no network calls:

```bash
curl -X POST http://127.0.0.1:8000/documents/<document_id>/coverage \
  -H 'content-type: application/json' \
  -d '{"related_document_ids": ["<other_id>", "<another_id>"]}'
```

- Add `related_urls` to fetch and compare other articles.
- Set `discover` to `true` to search for related articles. This reads the public feeds of 45 publisher sections and matches them on your machine, and sends up to six words from the title, or from a claim, to GDELT and Google News. None needs a key. Set `LUMEN_NEWS_FEEDS=off` to skip the feeds.
- GDELT limits how often it can be called, and most Google News links hide the publisher's address, so the feeds usually supply most results. They only list recent stories, so an older story may show no related coverage. A search server, described next, reaches further.

#### Adding a search server

Lumen can also ask a [Firecrawl](https://github.com/firecrawl/firecrawl) server that you run. It is off unless you set its address before starting the API:

```bash
export LUMEN_SEARCH_URL=http://localhost:3002
```

- Lumen calls `POST /v2/search` on that server, sends no key, and never changes the address because of a request or an article.
- Each analysis sends up to eight searches of at most six search words each: one from the title, the same one limited to Reuters, AP and AFP, and up to six from separate claims. Allow for this if your server has a usage limit.
- Reports from wire services are read first. Reuters, AP and AFP refused Lumen's own fetcher when checked on 2026-12-24, so in practice wire reports are read from outlets that reprint them.
- Only addresses are taken from the answer. Lumen fetches every article itself, with its own safety checks and robots.txt rules.
- A server on your machine may still pass searches on to outside services. Firecrawl Local, for example, forwards searches to Firecrawl's hosted free tier, which has a usage limit. When that runs out the server answers 429 and Lumen reports the search as failed. Check how your server searches before relying on it to be private or unlimited.
- Rules, thresholds and response fields are in `docs/architecture/API_CONTRACT.md`.

### Checking claims against other articles

Extract claims and run the coverage check first. Then, with no model and no key:

```bash
curl -X POST http://127.0.0.1:8000/documents/<document_id>/evidence \
  -H 'content-type: application/json' \
  -d '{"deterministic_only": true}'
```

- Leave out `deterministic_only` to have the selected model propose passages and the fixed rules check them. This sends the claims and the closest sentences to that provider.
- Without `evidence_document_ids`, the documents from the latest coverage report are used.
- Results are stances on quoted passages, not verdicts. The analyze route turns them into a status and band for each claim.
- To show earlier fact-checks as context, set `LUMEN_CLAIMREVIEW_INDEX` to a local JSON or JSON Lines file of schema.org `ClaimReview` records. Nothing is downloaded.
- Offline scoring: `python scripts/eval_evidence.py --deterministic`. See `evals/evidence/README.md`.

### Looking at framing

With no model and no key:

```bash
curl -X POST http://127.0.0.1:8000/documents/<document_id>/framing \
  -H 'content-type: application/json' \
  -d '{"deterministic_only": true}'
```

- Leave out `deterministic_only` to have the selected model propose more devices and plainer restatements. This sends the article text to that provider.
- Headline checks need a stored title. For pasted text, supply `title` when you ingest it.
- Every device quotes the article exactly and says whether the words belong to the article or to someone it quotes.
- Results describe wording. They do not show that anything is untrue, and they never change a claim's status or band.
- Rules, techniques and response fields are in `docs/architecture/API_CONTRACT.md`.

### Adding a screenshot

Send the image alone and Lumen reads its words on this machine, with no model call and no charge:

```bash
curl -X POST http://127.0.0.1:8000/ingest/screenshot \
  -H 'content-type: application/json' \
  -d "{\"image_base64\": \"$(base64 < post.png | tr -d '\n')\"}"
```

- Reading needs the `tesseract` program with its English data (`brew install tesseract`, or `apt install tesseract-ocr`). Without it the image is still stored, and `provenance.text_reading.message` says why there is no text.
- Set `LUMEN_OCR=off` to turn reading off, or `LUMEN_TESSERACT_PATH` to an absolute path to choose the program.
- `read_text` in the response is the full machine reading. Check it, then send the corrected words as `ocr_text` with the same image. Words you supply always win, and Lumen then does not read the image.
- `text_reading` names the engine and version, and lists what was left out, doubtful words and places where a word may be missing.
- This makes no network or model calls. For a large image, put the JSON in a file and send it with `-d @file.json`.
- Send `ocr_text` and `vlm_post` together to have the two readings compared. If they differ, the report warns you to inspect the original. With `vlm_post` alone, its words are used, Lumen does not read the image, and nothing is compared.
- The returned `document_id` works with every other document route.
- Images over 10 MB or 40 million pixels, and files without pixel data, are refused.
- PNG, JPEG and WebP headers are read without extra packages. If Pillow is installed, it is used only for the picture fingerprint.

### Challenging an output

```bash
curl -X POST http://127.0.0.1:8000/challenges \
  -H 'content-type: application/json' \
  -d '{"target_kind": "rule_version", "target_id": "lumen.rules.v0.4", "quoted_text": "<rule text>",
       "failure_mode": "<what goes wrong>", "evidence_submitted": "<why>", "rule_version_referenced": "lumen.rules.v0.4",
       "proposed_correction": "<what should change>", "severity": "medium", "reproducible": true}'
```

- Entries are permanent, so leave out personal details.
- A `rule_version` target must be a version Lumen uses or has recorded.
- When resolving a challenge, send an `idempotency_key` and repeat it on retry. A late retry then cannot undo a newer decision.
- Submitter labels are self-described. The process is in `ADVERSARIAL_REVIEW.md`.

### Choosing a model provider

Set `LUMEN_LLM_PROVIDER` before starting the server. Lumen uses only the provider you choose and never switches to another one if it fails.

| `LUMEN_LLM_PROVIDER` | Where the text goes | Needs |
| --- | --- | --- |
| `anthropic` (default) | Anthropic API | Anthropic credentials in the server's environment |
| `claude_cli` | Anthropic, through the installed `claude` command | Claude Code installed and signed in |
| `local` | A model server on this machine | `LUMEN_MODEL` |
| `openai_compat` | The endpoint you name | `LUMEN_LLM_BASE_URL` and `LUMEN_MODEL` |

| Setting | Use |
| --- | --- |
| `LUMEN_MODEL` | Model name. Defaults to `claude-haiku-5-5` for `anthropic` and `claude_cli`. Required for the other two. |
| `LUMEN_LLM_BASE_URL` | Endpoint address up to, but not including, `/chat/completions`. `local` defaults to `http://localhost:11434/v1` (Ollama) and accepts only addresses on this machine. |
| `LUMEN_LLM_API_KEY_ENV` | Name of the environment variable that holds the endpoint's key, if it needs one. Capital letters, digits and underscores only. Never put the key itself here. |
| `LUMEN_LLM_RESPONSE_FORMAT` | `json_schema` (default), `json_object` or `none`. Use the last two if the server does not support JSON schemas. |

Example with Ollama:

```bash
LUMEN_LLM_PROVIDER=local LUMEN_MODEL=<installed model> uvicorn --app-dir apps/api app.main:app
```

- The model server's context window must fit the prompt plus about 1,200 words of article. Some servers cut longer input without an error, which leads to missed claims.
- `local` and `openai_compat` record the `effort` setting but do not send it (`effort_sent: false`).
- Cost is recorded as zero only for an endpoint on this machine (`cost_basis: local_zero_assumed`). For a remote model Lumen has no price for, `cost_usd` is null (`cost_basis: unpriced_remote_unknown`) and the page shows "unknown"; the provider may still charge you. All values are listed in `docs/architecture/API_CONTRACT.md`.
- `claude_cli` runs with tools, project instructions and session history turned off. It records the cost Claude Code reports, which on a subscription is an estimate, not a charge. If none is reported, Lumen estimates it and labels it `published_price_table_fallback`. `served_models` lists every model that took part.
- Every provider records its calls and replays identical ones without a new request. Tests make no model or network calls.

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

- Pasted text is stored as the user supplied it. Its source, author and completeness are unverified.
- Screenshot signals describe a file, not whether its content is true or who posted it.
- On the real-article path, claims are proposed by a model, can be incomplete or misstated. The evidence check covers only documents you supply or the coverage check found, and its error rate on real news is unmeasured.
- On the controlled demo path, claim extraction is a transparent placeholder and returns limitation metadata.
- Independence is counted by fixed rules that miss paraphrased copying, shared ownership and common unnamed sources. The rules have no measured error rate.
- Contradiction detection is fixture/rule based only and does not run on real articles.
- Confidence scores are deterministic method signals, not truth verdicts. The point values for real articles are judgment calls that have not been calibrated against real news.
- The demo audit chain is in-memory. The real-article ledger is persistent and append-only: tamper-evident, not tamper-proof.
