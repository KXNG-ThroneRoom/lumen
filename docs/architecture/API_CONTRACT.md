# Lumen API Contract

Version: v0.6-controlled-manual-input

## Purpose

This document defines the stable local API contract for the Lumen controlled demo path and the v0.6 controlled manual/local input layer.

The real-article routes, which do fetch URLs and call a model, are documented separately under "Real-article routes". Every other statement in this document about no fetching and no model calls applies to the controlled demo path only: `/health`, `/sample`, `/analyze`, `/ingest/manual`, and `/audit/verify`.

The controlled-path contract exists to keep backend, frontend, evaluation, and audit work aligned without expanding scope. It is a deterministic, fixture-backed/manual-local contract for local MVP demonstration only. It is not a live URL/RSS/crawl ingestion contract, not a production intelligence API, and not a claim that Lumen can determine final truth.

Lumen exposes methods, evidence, claims, uncertainty, source context, and audit references so humans can reason with more context. v0.6 adds a document lifecycle for controlled manual/local input only; it does not introduce live ingestion or a new intelligence layer.

## v0.6 scope note

The implemented analysis response schema remains `lumen.analysis.v0.3` unless the backend, frontend, tests, and docs intentionally move together. v0.6 is a controlled manual/local input scope, not a live-ingestion or production-intelligence release.

For v0.6:

- `/sample` remains the canonical controlled fixture path.
- `/analyze` remains the existing manual local-text analysis shortcut.
- `POST /ingest/manual` is the controlled document-container boundary for manual/local input.
- Manual input is an assertion container, not truth. Articles are containers of claims, not facts.
- Submitted URLs are inert strings unless a future scope explicitly authorizes retrieval.
- The default path must not use URL fetching, RSS, crawling, scraping, live feeds, paid APIs, LLM calls, telemetry, accounts, hidden scoring, production databases, or external network dependencies.
- Audit verification demonstrates method-trace consistency, not real-world correctness.
- Confidence values and statuses are claim-level method signals, not truth verdicts.

## Runtime guarantees

The v0.3 demo API must remain:

- local-first;
- deterministic for controlled fixtures and local text;
- open-source and inspectable;
- free of paid API dependencies;
- free of LLM calls in the default path;
- free of telemetry and hidden network calls;
- limited to controlled fixture/demo data or manually submitted local text. File parsing remains deferred unless a later scope explicitly adds it.
- unable to fetch or enrich submitted URL strings in v0.6.

## Required routes

### GET /health

Returns service status and method-boundary metadata.

Current response fields:

```json
{
  "status": "ok",
  "service": "lumen-api",
  "version": "0.4.0",
  "deterministic": true,
  "doctrine": "methods over conclusions; more informed humans, not a new oracle",
  "limitations": ["..."]
}
```

Rules:

- `version` reports the backend service/demo release line and must match the implemented `/health` response for the v0.4 demo path.
- `version` is intentionally separate from the analysis response `schema_version`; `lumen.analysis.v0.3` may remain valid while the response envelope is unchanged.
- `deterministic` must be true for the local demo path.
- Health output must not include production-readiness, live coverage, or final-authority claims.
- Limitations must remain visible even on health/status endpoints.

### GET /sample

Returns the canonical fixture-backed demo analysis.

Use this route for frontend static fixtures, screenshots, dashboard verification, and contract tests.

Required behavior:

- no request body;
- no external network calls;
- no LLM calls;
- returns the same `AnalysisResponse` schema as `POST /analyze`;
- uses `mode: "fixture_demo"`;
- returns controlled fixture data only;
- includes claims, evidence, sources, source graph, contradictions, briefing, audit trail, audit verification, limitations, confidence reasons, and fixture/deferred labels where applicable.

### POST /analyze

Returns deterministic local analysis over manually supplied text.

Request body (`AnalysisRequest`):

```json
{
  "text": "A local text snippet to inspect.",
  "topic": "Optional topic label",
  "source_name": "Optional source label"
}
```

Allowed request fields for v0.3:

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `text` | string | yes | Local text only. No URL fetching in v0.3. |
| `topic` | string | no | Display label, not an analytical conclusion. Defaults to `User supplied text`. |
| `source_name` | string | no | User-provided source label; must not be treated as evidence by itself. Defaults to `user_supplied`. |

Required behavior:

- no live URL ingestion;
- no external network calls;
- no LLM calls;
- placeholder/deterministic extraction must disclose its limitation;
- returns the same `AnalysisResponse` envelope as `/sample`;
- uses `mode: "local_input"`;
- every displayed analytical object must link to status/reason/evidence/audit/limitations as applicable.

### POST /ingest/manual

Creates controlled local document containers from manually supplied input. This route is the v0.6 boundary for RawDocument and SourceDocument lifecycle creation. It is not a URL-fetching or live-ingestion route.

Request body (`ManualIngestRequest`, conceptual v0.6 contract):

```json
{
  "input_method": "manual_text",
  "raw_text": "A local article, excerpt, note, or claim container supplied by the user.",
  "title": "Optional topic label",
  "source_name": "Optional user-supplied source label",
  "source_url": "https://example.invalid/user-supplied-string-only"
}
```

Allowed request fields for v0.6:

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string | no | Display/context label, not an analytical conclusion. Defaults to `Manual input`. |
| `source_name` | string | no | User-provided source label; assertion only. |
| `author` | string/null | no | User-provided metadata only; not verified. |
| `published_at` | string/null | no | User-provided metadata only; not verified. |
| `source_url` | string/null | no | Optional user-supplied string. Must not be fetched, validated over the network, or treated as inspected content. |
| `raw_text` | string | yes | Local supplied content only. It must not be fetched from the network by Lumen. |
| `input_method` | string | no | Canonical value is `manual_text`. URL, RSS, crawl, and file-input modes are unsupported in v0.6. |

No request aliases are accepted in v0.6. Legacy field names are intentionally rejected so the contract hardens around one vocabulary before external clients exist.

Response body (`ManualIngestResponse`, conceptual v0.6 contract):

```json
{
  "schema_version": "lumen.ingest.manual.v0.6",
  "mode": "manual_input",
  "raw_document": {
    "raw_document_id": "raw-local-001",
    "input_method": "manual_text",
    "state": "normalized",
    "content_hash": "sha256:...",
    "user_source_label": "user supplied",
    "user_topic_label": "optional topic",
    "source_url": null,
    "source_url_fetched": false,
    "limitations": ["Manual input is an assertion container, not proof of truth."],
    "audit_reference": "sha256:..."
  },
  "source_document": {
    "source_document_id": "doc-local-001",
    "raw_document_id": "raw-local-001",
    "state": "ready_for_local_analysis",
    "source_assertion_type": "user_supplied",
    "analysis_allowed": true,
    "limitations": ["Source labels are user assertions unless backed by supplied evidence."],
    "audit_reference": "sha256:..."
  },
  "limitations": ["No URL fetching, RSS polling, crawling, scraping, LLM calls, paid APIs, telemetry, or production storage."],
  "limitations_ref": "LIMITATIONS.md"
}
```

Required behavior:

- create a RawDocument as the preserved local submission envelope;
- create a SourceDocument as the normalized local analysis container;
- record audit references for receipt and normalization;
- reject empty or unsupported input with visible limitations;
- never fetch `source_url` or any URL-looking string in `raw_text`;
- never call external networks, paid APIs, LLMs, telemetry, accounts, queues, or production databases in the default path;
- never present document creation as source verification or claim truth.

Compatibility note: current `POST /analyze` behavior may be understood as a shortcut that receives manual text and immediately runs local analysis. v0.6 separates the conceptual document lifecycle from analysis so future code can add the boundary without implying live ingestion.

### GET /audit/verify

Returns audit-chain verification for the current sample/demo ledger.

Current response shape is `AuditVerification`:

```json
{
  "valid": true,
  "event_count": 0,
  "errors": [],
  "genesis_event_hash": "sha256:...",
  "latest_event_hash": "sha256:..."
}
```

Rules:

- Verification proves transformation trace consistency, not real-world correctness.
- If verification fails, frontend must display an audit warning and must not present affected analysis as dependable.

## Real-article routes

These routes use a persistent local store and ledger. They are governed by `CONSTITUTION.md` Article XVII.

### POST /ingest/url

Fetches one public article, archives the original page, extracts its text, and records each step. Makes network calls; makes no model calls.

Request body: `{"url": "https://..."}` (1 to 2048 characters).

Response (`lumen.ingest.url.v1`, `mode: "url_ingest"`): `already_stored`, `document`, `article`, `audit_events`, `audit_verification`, `limitations`, `limitations_ref`. `article` carries details, a word count, and a text hash. It never includes the full article text.

Failures return `detail` with `code`, `stage`, `message`, `upstream_status`, and `next_step`. Status is 422 when the caller can fix the input (`invalid_url`, `blocked_url`, `not_html`, `no_main_text`, `too_short`, `unsupported_content_type`) and 502 otherwise.

### POST /ingest/text

Stores text the user pasted: an article, a social post, a transcript or an excerpt. Makes no network calls and no model calls. It is separate from `POST /ingest/manual`, which belongs to the controlled demo path and stores nothing.

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `text` | string | yes | 1 to 200,000 characters. |
| `content_kind` | string | no | `article_text` (default), `social_post`, `transcript` or `excerpt`. |
| `title` | string/null | no | Up to 500 characters. |
| `source_label` | string/null | no | Up to 200 characters. |
| `author` | string/null | no | Up to 200 characters. |
| `published_at` | string/null | no | Up to 100 characters. Kept as typed. |
| `unverified_source_url` | string/null | no | Up to 2,048 characters. Never opened. |

Response (`lumen.ingest.text.v1`, `mode: "text_ingest"`): `already_stored`, `document`, `provenance_notice`, `ignored_details`, `audit_events`, `audit_verification`, `limitations`, `limitations_ref`. It never includes the submitted text.

- NUL characters are removed, then the text is archived as UTF-8 (`raw_sha256`). `document_id` is `doc-` plus the first 16 hex characters of the SHA-256 of `manual_text`, a zero byte and the archived bytes. A fetched page uses `raw_sha256` directly, so pasted text can never take the ID of a fetched page.
- A reading copy with uniform line endings and blank lines is stored separately (`text_sha256`). Claims quote this copy.
- `document.input_method` is `manual_text`. `requested_url` and `final_url` are always null.
- `document.metadata` holds `provenance: "user_supplied_unverified"`, `content_kind`, `source_label`, `unverified_user_supplied_url`, `source_url_fetched: false`, word and character counts, and what was cleaned.
- Submitting identical text again returns the stored document with `already_stored: true`. Its original details are kept, and `ignored_details` names any newly submitted detail that differs. The new details are still recorded in the ledger.

Ledger events: `text_ingested`, then `document_stored` or `document_seen_again`. Refused text is recorded as `text_ingest_failed` with its code and length only.

Failures are 422. Unusable text returns `detail` with `code` (`empty_text`, `no_readable_text`, `invalid_text`, `text_too_long`), `stage` and `message`. The ingestion step also defines `invalid_content_kind` for an unknown `content_kind`; over HTTP, request validation catches that value first. A malformed request, including an unknown `content_kind`, returns a `detail` list of `type`, `loc` and `msg`. Neither repeats what was submitted.

### POST /ingest/screenshot

Stores a user-supplied image and its text, then lists provenance signals. Makes no network calls and no model calls. If neither `ocr_text` nor `vlm_post` holds any words, Lumen reads the image with a local Tesseract program. Supplied words always win, and the image is then not read.

It never says whether an image shows what it appears to show. Every response carries this notice, word for word: "User-supplied screenshot/image; platform UI can be edited or cropped; absence of Content Credentials (C2PA) is normal and is not evidence of manipulation."

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `image_base64` | string | yes | Plain base64, without a `data:` prefix. PNG, JPEG or WebP, up to 10 MB decoded and 40 million pixels. |
| `declared_mime` | string/null | no | Compared with the detected format. |
| `ocr_text` | string/null | no | Up to 200,000 characters. Leave out, or send blank, to have Lumen read the image. |
| `vlm_post` | object/null | no | A vision model's reading. Same fields as `extracted_post` below; only `body_text` is required. |
| `unverified_source_url` | string/null | no | Up to 2,048 characters. Never opened. |
| `title` | string/null | no | Up to 500 characters. |

Response (`lumen.ingest.screenshot.v1`, `mode: "screenshot_ingest"`): `already_stored`, `document`, `provenance`, `read_text`, `provenance_notice`, `ignored_details`, `audit_events`, `audit_verification`, `limitations`, `limitations_ref`. `read_text` is the full text Lumen read from the image, or null if it did not read any.

**Document.** `document_id` is `doc-` plus the first 16 hex characters of the SHA-256 of `screenshot`, a zero byte, the image hash and the text hash, so it cannot be taken for a fetched page or pasted text. `input_method` is `manual_text`, `raw_content_type` is the detected image type, `raw_sha256` is the original image and `text_sha256` is the text. `metadata.provenance` is `user_supplied_screenshot`. The stored text is the OCR text, or the model's `body_text` if there is no OCR text. With no text at all, `text_sha256` is null and only the provenance is available. Every later stage works as for pasted text, with one difference: the evidence stage never treats a screenshot as a primary document, an official statement or direct reporting, whatever link came with it.

**Provenance report.**

| Field | Meaning |
| --- | --- |
| `image_sha256`, `byte_size`, `width`, `height`, `container_format` | Read from the file. |
| `declared_mime`, `mime_mismatch` | The declared type, and whether it differs from the detected one. |
| `perceptual_hash` | `dhash:` plus 16 hex characters if Pillow is installed and can decode the image. Otherwise `byteband:`, a fingerprint of the file's bytes that only helps to spot the same file. |
| `has_exif`, `exif_software` | Whether there is an EXIF block, and a software name from EXIF or from PNG text. PNG text is unpacked within one 64 KiB budget per file, from at most 64 compressed chunks, and the first usable name is kept. |
| `c2pa_present`, `c2pa_note` | Whether a metadata box labeled `c2pa` was found. Other JUMBF boxes do not count. No signature is checked. The note always says: "Absence of Content Credentials (C2PA) is normal and is not evidence of manipulation." |
| `screen_geometry_match` | The size fits a known screen, or a tall phone shape, and EXIF names no camera. |
| `provenance_class` | `screenshot_of_post`, `screenshot_of_headline`, `screenshot_of_article_excerpt`, `chart_or_graphic` or `unknown_image`, from fixed rules over the text. |
| `missing_context[]` | `missing_url`, `missing_timestamp`, `headline_only`, `possible_crop`, `missing_full_thread`. `missing_url` means that no link is visible in the image, even if one was supplied with it. |
| `ocr_vlm_similarity`, `ocr_model_disagreement` | Described below. |
| `extracted_post` | `platform_guess`, `visible_handle`, `handle_disclosure`, `timestamp_text`, `body_text`, `quoted_post_text`, `link_text`, `truncation_cues`. Null if there is no text. Body and quoted text are shortened to 500 characters, so shorter text appears in full. |
| `text_reading` | Where the words came from. Described below. Null in reports stored before this field existed. |
| `signals[]` | `signal_id`, `value`, `explanation` and `limitation` for each signal. |
| `limitations[]` | Always includes the notice above. |

- `handle_disclosure` is always written by code as `handle shown in image: @X (unverified)`. A value sent by the caller is replaced. A handle is never stored as an author.
- **Two readings.** With both an OCR text and a model reading, `ocr_vlm_similarity` is the lower of word overlap and word-order similarity, from 0 to 1. Interface lines such as dates and like counts are left out if that matches better. `ocr_model_disagreement` is true below 0.70. It is also true at any similarity if a figure appears in only one reading, if the number of negations differs, or if the handles differ. Figures are compared by sign, value, scale and unit, so `$1.5M` and `$1.5B` differ while `$1,000` and `$1000`, or `20%` and `20 percent`, agree. Dates, links and bare counts in interface lines of the OCR text may be missing from the model reading. The report then says: "OCR and vision-model text diverged; inspect original screenshot before trusting extracted quotes."
- **Text reading.** `source` is `supplied_text`, `machine_read`, `vision_model` or `none`. `status` is `read`, `not_needed`, `not_tried`, `no_text`, `not_installed`, `turned_off`, `timed_out` or `failed`; the last five store the image without text and are not request errors. `message` says it in plain words. `engine`, `engine_version` and `language` identify the reader. `uncertain_words` are words Tesseract scored below 60 of 100, and `possible_gaps` are unusually wide spaces where a word may have been missed. At most 20 words and 10 gaps are listed.
- **What is left out.** `dropped[]` gives the `text` and `reason` of each line kept out of the stored text: `status_bar`, `address_bar`, `navigation`, `interaction_counts`, `outlet_name`, `side_column` (text beside the story with no full sentence) or `unreadable_marks`. Fixed rules use the wording and position of a line. At most 60 are listed.
- **Headline and outlet.** `headline_shown` is the largest text that looks like a headline, and `outlet_shown` a known outlet name near the top or the address in a browser bar. Both are unverified. Without a supplied `title`, the stored title becomes `<headline> | <outlet>` and `metadata.title_source` is `read_from_image`. Related-coverage search takes its first six useful words, so the outlet is searched only after a short headline. Posts get no title. An address in an image is never opened.
- **Headline-only pictures.** `metadata.headline_only` is true for them. Claim extraction then tells the model that the headline is the text to read, since headlines are otherwise skipped.
- The briefing for a screenshot shows the same notice and limitations. It repeats the divergence warning if any stored report for that document has one.

**Records and replay.** The report is stored as a `screenshot_provenance` record. Ledger events: `screenshot_ingested`, then `document_stored`. An identical request adds nothing, and events missing after an interruption are added next time. The same image and text with a different model reading adds a second report to the same document. The first title and link are kept, and `ignored_details` names any that differ.

Failures are 422 with `code`, `stage` and `message`: `invalid_base64`, `empty_image`, `image_too_large`, `unsupported_image`, `corrupt_image`, `invalid_text`, `no_readable_text` or `text_too_long`. `image_too_large` covers both file size and pixel count, and `corrupt_image` includes files without pixel data. They are recorded as `screenshot_ingest_failed` with the code and size only. A malformed request returns a `detail` list and does not repeat what was sent.

### GET /documents/{document_id}/provenance

Returns `latest`, `report_count`, `any_ocr_model_disagreement` and `limitations`. `latest` is null for a document that is not a screenshot. 404 if the document is unknown.

### GET /documents/{document_id}

Returns `document` and its `audit_events`. 404 if unknown.

### POST /documents/{document_id}/claims

Runs model-assisted claim extraction on a stored document, whether fetched or pasted. Sends its text to the selected model provider and may cost money. Providers are described in `apps/api/README.md`. Identical calls already recorded are replayed without a new request.

The model runs at `low` effort. An article over 600 words is split between paragraphs into parts of similar size, with one model call per part and up to four at once. A single paragraph is never split. If one call fails, no run is stored.

Returns an `ExtractionRun`: `run_id`, `document_id`, `text_sha256`, `method`, `deterministic` (always `false`), `model`, `prompt_id`, `prompt_version`, `claims`, `rejected`, `stats`, `llm_calls`, `limitations`, `created_at`.

- Every claim has a `quote` that is an exact slice of the article text, with `quote_start` and `quote_end` computed by code.
- Every claim has `status: "unchecked"` and a `status_reason`. No confidence is assigned at this stage.
- Every claim also carries signals set by code using fixed word rules. Some rules also read the `kind` or `asserted_by` the model proposed:

| Field | Meaning |
| --- | --- |
| `verifiability` | `checkable`, `checkable_with_missing_context`, `not_checkable_opinion`, `not_checkable_future` or `not_checkable_unfalsifiable`. |
| `anonymous_attribution` | The sentence relies on an unnamed source ("officials said", "reportedly", "was reported") and names no speaker. A name that appears only elsewhere in the article does not clear it. |
| `missing_denominator` | The quote uses a relative figure ("doubled", "12%") and its paragraph gives no baseline, sample or time window. |
| `decontextualized_context` | Reserved for context a reader needs, kept apart from `text`. Always null at present. |

What each signal depends on:

| Signal | Text rules only | Text rules combined with a model field |
| --- | --- | --- |
| `missing_denominator` | Exact relative figures: percentages, "doubled", "threefold", "twice as many". | Looser words such as "surged" or "fell" count only when `kind` is `statistical`. |
| `verifiability` | Strong opinion words, claims no evidence could settle, future wording, a missing baseline, an unresolved "it" or "they". | `kind: "opinion"` gives `not_checkable_opinion`, unless the quote states a measurement or relative figure and contains no judgment word. `kind: "prediction"`, or future wording, gives `not_checkable_future`, unless the claim is a report of speech as described below. |
| `anonymous_attribution` | Whether the sentence relies on an unnamed source. | `asserted_by` clears it only if the sentence names that speaker as the source. For wording such as "was reported", the same paragraph may name them. |

- `kind` is the model's label, except that code changes `factual` or `statistical` to `prediction` when the claim is about the future. A quote that states a fact and goes on to a forecast does not make the fact a forecast.
- A forecast is checkable, as something said, only when all of these hold: the claim's main clause has a subject and then `said`, `says`, `told`, `stated`, `claimed`, `argued`, `warned`, `announced`, `insisted`, `denied`, `vowed`, `pledged`, `promised`, `predicted` or `declared` (some also in the present tense), or ends with ", <speaker> said"; that subject and `asserted_by` share a word and each ends in a capitalized name, not a group, title or stand-in such as "the Kremlin"; the claim has no "that will", "which would" or similar; the paragraph has a speech word; and `anonymous_attribution` and `attribution_warning` are clear. `kind` is not changed by this. A claim can therefore show `kind: "opinion"` with a checkable `verifiability`.
- Every name and identifying word in `asserted_by` must appear in the article. If the sentence credits an unnamed group and the model names someone else, `asserted_by` becomes "an unnamed source quoted in the article" and `attribution_warning` says why.
- `verifiability` is separate from `checkable`, which is the model's own proposal. The two can disagree.
- Runs stored before these fields existed are returned without them by `GET /documents/{document_id}/claims`.
- `rejected[].reason` is one of `empty_claim`, `quote_too_long`, `quote_not_found`, `quote_multi_sentence`, `embedded_instruction`, `unsupported_number`, `unsupported_restatement`, `unsupported_accusation`, `attribution_lost` or `duplicate`. `embedded_instruction` means the quote touches text that reads as a command to a model, such as "ignore previous instructions", or the sentence such a command points at. A claim that names a speaker and reports that the instruction was given is kept. `unsupported_restatement` means the claim text uses a name or acronym that the article never uses, or `asserted_by` uses a name or identifying word that it never uses. `unsupported_accusation` means the claim text accuses someone of something the quoted words do not say. Words for conduct such as "lied", "misled" or "deliberately" must be in the quoted sentence; words such as "fraud" or "propaganda" must be somewhere in the article. A single-letter name must match with its label: "Party A" is not supported by "Party B" or by the word "a". `attribution_lost` means the claim states as fact something the article only reports someone saying.
- `rejected[].text` and `rejected[].quote` are cut to 300 characters, ending in `...` when shortened.
- `llm_calls[].params` records the call settings. For `local` and `openai_compat` providers it includes `base_url` and `response_format`. `cost_basis` and `served_models` describe the response and are left out of `cache_key`.
- `llm_calls[].cost_usd` is an estimate in US dollars, or null when the cost is unknown. Null never means free. `llm_calls[].params.cost_basis` says where it came from:

| `cost_basis` | `cost_usd` | Meaning |
| --- | --- | --- |
| `local_zero_assumed` | 0 | The endpoint is on this machine and is assumed to be free. |
| `published_price_table` | estimate | Priced from Lumen's table, using the model that answered. |
| `unpriced_remote_unknown` | null | Lumen has no price for the remote model that answered. |
| `usage_not_reported_unknown` | null | The remote endpoint did not report token counts. |
| `claude_cli_reported_estimate` | estimate | Reported by the `claude` command. |
| `published_price_table_fallback` | estimate | The `claude` command reported no usable cost, so Lumen's table was used. |
| `unknown` | null | The `claude` command reported no usable cost and Lumen could not estimate one. |

- For `claude_cli`, `llm_calls[].params.served_models` lists every model the command reports using. More than one entry means another model handled part of the call.
- `run_id` is a fingerprint of the run's content: document, text, prompt, model, claims, rejections, limitations, each call's settings and output, and any signal that differs from its default. It leaves out timestamps, latency, and whether a call was replayed. A different result gets a different ID.
- When an identical run is already stored, that run is returned with its original `created_at`. `llm_calls` describes the current request, so replayed calls show `replayed: true`.

Failures return `detail` with `code`, `stage: "claims"`, and `message`. Status is 404 for an unknown document, 503 for `no_credentials`, `rate_limited`, or `overloaded`, 422 for `refused`, and 502 otherwise. These failures are recorded in the ledger. If the server's provider settings are incomplete or conflicting, the response is 503 with `stage: "configuration"` and code `invalid_configuration` or `no_credentials`; no call is attempted and nothing is recorded.

### GET /documents/{document_id}/claims

Returns `latest`, `run_count`, and `limitations`. 404 if no claims have been extracted. `latest` is the run stored most recently. Repeating an older, already stored run does not make it the latest.

### POST /documents/{document_id}/coverage

Compares a stored document with related articles and counts how many separate evidence streams they form. Follows `CONSTITUTION.md` Article VII: many outlets repeating one origin are one stream. Uses fixed rules only and makes no model calls. Makes no network calls unless `related_urls` or `discover` is used.

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `related_document_ids` | list of strings | `[]` | Up to 30 stored documents. |
| `related_urls` | list of strings | `[]` | Up to 10. Each is fetched and stored as by `POST /ingest/url`. |
| `discover` | boolean | `false` | Searches for related articles with built-in news feeds, GDELT, Google News and, if the operator set `LUMEN_SEARCH_URL`, a self-hosted Firecrawl server. |
| `max_candidates` | integer | `10` | 1 to 10. The most search results Lumen will try to fetch. It stops earlier once six related articles that neither copy another article nor repeat its narration have been read. |

Response: an `IndependenceReport` plus `failed_urls`. It never includes full article text.

| Field | Meaning |
| --- | --- |
| `report_id` | `cov-` plus 16 hex characters, a fingerprint of the report's content without its timestamp. Warnings, failed addresses and search results are part of that content; see below. |
| `subject_document_id`, `analyzed_document_ids`, `total_articles` | What was compared. |
| `independent_evidence_streams` | The number of clusters. Never the article count. |
| `streams_may_be_too_high` | True if there is more than one stream and `warnings` gives a reason to doubt they are separate: a wire service or other origin credited or cited in several streams, a passage shared across streams, or a screenshot whose headline is on a page left out because of its date. The page then says "up to" that number. |
| `clusters[]` | `cluster_id`, `root_document_id`, `root_origin_label`, `wire_services`, `member_document_ids`, `dependency_reasons`, `overlap_receipts`. `wire_services` names the wire services credited by articles in the stream. It is for display and does not affect scoring. A social post names a stream in `root_origin_label` only when it is what joined two or more of its articles. One quoted post leaves the outlet's name in place and is still listed in `dependency_signals`. |
| `cross_stream_overlaps[]` | Shared passages between articles that were kept in separate streams. |
| `dependency_signals[]` | `document_id`, `signal_kind`, `matched_text`, `origin_label`, `target_document_id`. |
| `warnings` | What the reader needs to know about this count. When there are more articles than streams, the first states both numbers, with "up to" if `streams_may_be_too_high`. If a search was answered but nothing on the story could be used, `warnings` says so plainly. |
| `rule_version` | `lumen.independence.v0.3`. A report stored under older rules is never used by a new analysis or evidence check: its articles are grouped again first. It can still be read back, with its own version, and stays in the briefing, with a warning, until the document is analyzed again. |
| `limitations`, `created_at` | As elsewhere. |
| `metadata.discovery` | Null when no search was asked for. Otherwise `query` (the first search), `queries` (the title search and the claim searches), `claim_searches[]` (`claim_id` and the `query` made from it), `selected_urls` (the results Lumen tried to fetch) and `services[]`: `name`, `host`, `outcome` (`answered` if at least one search was answered, else `failed`), `sent_queries` (the exact search words sent to that service), `returned_urls`, `hidden_links`, the number of links that did not reveal the publisher, and `unopened_outlets`, up to five outlets whose hidden reports have a similar headline, wire services first. Outlets with an article among those chosen to open are left out. |
| `failed_urls[]` | `url`, `code`, `stage`, `message` for each entry in `related_urls` that could not be read. The rest of the analysis still runs. |

**Overlap receipts.** Text is split into words, ignoring case, punctuation and invisible characters, then into runs of five words (shingles). Jaccard is shared shingles over all shingles. Containment is shared shingles over the shorter article's shingles, so a short reprint of a long story is caught. The first matching row applies:

| `match_kind` | Rule | Joins streams |
| --- | --- | --- |
| `exact_copy` | Same words, or Jaccard of at least 0.92 | yes |
| `near_duplicate` | Jaccard of at least 0.45 | yes |
| `trimmed_reprint` | Containment of at least 0.65 | yes |
| `shared_narration` | Outside quotation marks: containment of at least 0.40, at least 30 shared runs of five words, and an unbroken run of at least 18 shared words | yes |
| `shared_passage` | An unbroken run of at least 18 shared words | no, but disclosed |

Unless the two texts are word for word the same, the first three also need at least 18 shared words. For `shared_narration`, `containment_ratio` and `shingle_jaccard` still describe the whole texts, quotations included. `shared_excerpt` is copied from the source document, at most 240 characters, and never more than half the words of the shorter article. `source_doc_id` is the earlier article.

**Dependency signals.** `matched_text` is the credit, link or sentence that was found, cut to 120 characters and to half the length of the document's text, whichever is shorter.

| `signal_kind` | Found from | Joins streams when |
| --- | --- | --- |
| `wire_credit` | Dateline, byline, "Reporting by" line, closing credit, copyright line or publisher naming Associated Press, Reuters, Agence France-Presse, Bloomberg News, Press Trust of India, Deutsche Presse-Agentur or Storyful. An author field may name a person and then the service. A closing credit may be short, such as `AP/Reuters`, `(Outlet with AFP)` or `REUTERS` after the last sentence, and may be followed by a publication date line. Photo and image credits such as "Credit: Reuters" do not count. | another article has the same credit and shares names. If an article credits several services, only the first one credited in its text joins it to others, or the service whose own site it is on. If all are in one closing line, it is placed with one of them, as a citation |
| `press_release_origin` | PR Newswire, Business Wire or GlobeNewswire credit, or a link to a press release | same credit and shared names, or the same link |
| `syndication_notice` | "Originally published by", "Distributed by" and similar, a canonical link to another site, or two fetched articles with the same address | same notice and shared names, the named outlet is in the set and shares names, or the same address |
| `single_social_origin` | A link to a post, a handle next to wording such as "in a post on X", or words quoted from a post on a named platform | same post; or same handle, shared names and dates not known to be more than 72 hours apart; or same platform, a speaker name in common and the same quoted words |
| `shared_byline_dateline` | The same named author on two articles that share names, published within 48 hours. Both dates must be known. | always |
| `citation_link` | A link to another analyzed article on a related subject, or wording that credits its outlet or wire service | the citing article joins the stream it depends on, but never joins two streams to each other |
| `circular_reference` | Citations that lead back to where they started | always |
| `captured_page` | A page's headline of at least six words, standing on its own line in the words of a screenshot or pasted text that Lumen did not fetch. A title supplied separately does not count. If that text has more than 40 other words, the two must also have a containment of at least 0.20: shared five-word runs over the runs of whichever text is shorter. A link, outlet or date supplied by the user is not checked and never prevents the match. | the page shares text with the capture beyond the headline (at least 10 five-word runs making up 20% of the capture's own), or was published within 30 days of a page that does. If no page shares such text, pages within 30 days of the newest match join. Only the pages' own dates are used, and a page without a date joins. All pages that qualify join. `warnings` names them, and any matching page left out |
| `same_publisher` | Two fetched articles with the same publisher | both credit the same outside origins, or none. Only each article's own address, site name and credits decide this, so no other page can prevent it |

- **Publisher.** Two articles have the same publisher if they have the same host, or if they have the same registrable domain (such as `cnn.com`) and the same site name. Names alone never join: `abcnews.com` and `abc.net.au` stay separate. `bbc.co.uk` and `bbc.com` are treated as one, as are `abcnews.go.com` and `abcnews.com`. Sites on hosts such as `substack.com` are separate publishers. Platforms and aggregators such as `medium.com`, `msn.com` and `yahoo.com` are not publishers. Only addresses Lumen fetched count. An address supplied by the user with pasted text or a screenshot is shown to the reader but never joins anything, keeps anything apart or appears in a receipt. A canonical link is different: a fetched page states it about itself, Lumen does not check it, and it can join that page to the address it names.
- **Outside origin.** A wire credit, a press release service credit, or a republication notice that names someone else. A wire story that carries its credit therefore stays out of its publisher's own stream. A copy without a credit counts with the publisher that printed it, and so links that publisher's other articles to the original. Articles by one publisher that remain in different streams are named in `warnings`.
- "Shares names" means at least three capitalized names in common, making up at least 40% of the names in the article with fewer.
- A link counts as a citation only if the two articles share at least three names making up 20% of the names in the article with fewer, or at least five longer words making up 30% of such words in the article with fewer. A link to a social post always counts. Links that fail this test are listed in `warnings`.
- An article that cites several separate sources, such as a roundup, is placed with the earliest of them. The others stay separate, and `warnings` names them. If a group of articles joined by other signals contains a citation, the whole group depends on the cited source only when the group's own root cites it.
- Posts are recognized on X (Twitter), Truth Social, Bluesky, Threads, Mastodon, Instagram, Facebook and TikTok. If a handle or quotation could refer to different linked posts, it joins nothing and `warnings` says so. Quoted words match when at least six in a row are the same, or when a whole quotation of four or more words is.
- The root of a stream is the earliest dated article that does not cite another article in it. If the citations form a loop, the earliest article is used. Undated articles come last, then document ID decides. Missing, implausible or imprecise dates are disclosed in `warnings`.
- `warnings` also names credits that appear in more than one stream, links to the same page outside the set, and articles that may cover a different event.
- The order of `related_document_ids` and `related_urls` does not change the result or the `report_id`.
- Copying is measured in runs of whole words, so trimmed reprints in Chinese, Japanese, Thai and other text written without spaces can be missed. Names are not recognized in scripts without capital letters. `limitations` says so in every report.

**Search.** With `discover: true`, up to six words from the document's title, or from its strongest usable claim if it has no usable title, are sent to `api.gdeltproject.org` and `news.google.com`. Short names such as UK, US, EU, UN and AI count as words, except "US" in a headline written all in capitals, where it may be the word "us". GDELT refuses words of two letters, so those five are sent to it in longer forms such as `(britain OR british OR "united kingdom")` and other two-letter words are left out, and, if the document has a publication date, the dates 30 days before and after it. If `LUMEN_SEARCH_URL` is set, `POST /v2/search` on that server receives the same words, the same words limited to `reuters.com`, `apnews.com` and `afp.com`, and up to six more searches of at most six words, one for each claim. Checkable claims that the article makes itself come first, then ambiguous and attributed ones. Claims that cannot be checked, or that mostly repeat an earlier search, are not searched. A claim that names no one and nothing gets up to two names from the headline, or the most used names of the article, added to its search. If the first search fails, that server is not asked again in the same request. Full article text is never sent, and only addresses are read from the answers.

- **News feeds.** Unless `LUMEN_NEWS_FEEDS` is `off`, Lumen also reads 45 fixed publisher feeds and matches them locally against the title search and the claim searches. A result must share at least two words with a search, weighted so that rare words count for more. Feeds are kept for ten minutes, a refresh waits at most eight seconds, and unread feeds are counted in `warnings`. They appear in `services` as `Public news feeds`, with an empty `sent_queries` because nothing is sent.

- **Order.** The best result from each wire service site, and from each site whose address marks a wire report, is read first. This changes the reading order only. A feed item whose author is Associated Press, Reuters or Agence France-Presse gets 1.5 times the weight. Other results are ranked by their position in each list. Results of the title search and results found by several searches rank higher, and further results from one publisher, or from the document's own publisher, rank lower.
- **Dropped before fetching:** the document's own address, repeated addresses, home pages, Wikipedia, and video and social sites. Google News links that hide the publisher's address are not opened, but outlets with a similar headline, dated within 30 days of the document, are named in `warnings`.
- **Fetching.** Every result is fetched through the same guard as `POST /ingest/url`. Up to six publishers are read at once, one page at a time from each. Pages are then stored in ranked order, so timing does not change the result. Lumen goes past failed, refused and unrelated results until it has six related articles that are not copies, or has tried `max_candidates`.
- **Left out after fetching,** and listed in `warnings`: the same article under another address; articles published more than 30 days before or after the document, when both dates are known; and articles about something else. To be kept, an article must contain at least half the words of one search, where UK also matches "Britain" or "British", and US, EU, UN and AI match their long forms. It must also pass one of three tests: share names with the document, as defined above; share at least two names and at least 20 longer words that make up 40% of such words in the shorter article; or share at least three different names in the headline or first 150 words of both, one of them in a headline, and at least 10 longer words that make up 25% of such words. Only the first 1,500 words of each document are compared, so names scattered deep in a very long text do not count. Copies published elsewhere are kept, because they show that several outlets repeat one origin.

Failed searches and fetches are also listed in `warnings`. A bad `LUMEN_SEARCH_URL` is reported there without repeating its value, and the server is not contacted.

The report is stored as a `coverage_report` record with a `coverage_clustered` ledger event. Repeating an analysis with the same result returns the stored report and adds no coverage event. If an earlier attempt stored the report but stopped before writing its event, the next identical analysis adds the missing event.

`report_id` covers everything in the report except the timestamp. The same articles can therefore get a new `report_id`, and a new stored report, when an address fails that worked before, fails with a different error, or when a search service fails or returns different results. Compare `clusters`, not `report_id`, to see whether the grouping changed.

The event's metadata repeats `discovery`. `url_fetched` and `url_fetch_failed` events carry `ingest_source`: `user_supplied` or `coverage_discovery`.

Failures: 404 for an unknown document, 422 with code `related_document_not_found` for an unknown related document, and 422 for a malformed request.

### GET /documents/{document_id}/coverage

Returns `latest`, `rules_outdated`, `report_count` and `limitations`. `rules_outdated` is true if `latest` was made under older independence rules. `latest` is null and `report_count` is 0 if no analysis has run. 404 if the document is unknown. `latest` is the report stored most recently. Repeating an older, already stored analysis does not make it the latest.

### POST /documents/{document_id}/evidence

Compares a document's extracted claims with passages quoted from other stored documents. It fetches nothing and does not search the web: it reads only documents already stored. Claims must have been extracted first.

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `evidence_document_ids` | list of strings | `[]` | Up to 30 stored documents. |
| `use_latest_coverage` | boolean | `true` | When no IDs are given, uses the documents in the latest coverage report. |
| `deterministic_only` | boolean | `false` | Uses fixed rules only. Needs no model and no key. |
| `model`, `effort` | string or null | `null` | Passed to the model provider. |

Unless `deterministic_only` is true, the claims and the closest sentences from each document (three per claim, or up to 16 that share at least one key word with a claim that has fewer than three close ones, if the document has a close sentence for any claim) are sent to the selected model provider, one call per document for every 20 claims, with up to four documents compared at once. If one call fails, the run fails, and up to three calls already under way still finish, are recorded and may be billed. This may cost money. Identical calls already recorded are replayed.

Response: an `EvidenceRun`. Each evidence quote is one passage of at most 60 words and 360 characters, and full article text is never included.

| Field | Meaning |
| --- | --- |
| `run_id` | `evid-` plus 16 hex characters, a fingerprint of the content, the texts compared, the prompt and each call's settings and output. |
| `claims_run_id`, `coverage_report_id` | The stored claim list and independence report that were used. `coverage_report_id` is null when no report covered the article and every evidence document, so streams were grouped again for this run. |
| `subject_cluster_id` | The article's own stream in this run. Passages from it are never counted. Null on runs stored before this field existed. |
| `method`, `deterministic` | `model_assisted` and `false`, or `deterministic_rule` and `true`. |
| `model`, `prompt_id`, `prompt_version` | Null when no model was used. |
| `rule_version` | `lumen.evidence.v0.6`. A run stored under older rules is never reused by an analysis. It can still be read back, with its own version, and stays in the briefing until the document is analyzed again. |
| `claim_summaries[]` | One per claim, described below. |
| `rejected_edges[]` | Proposals code refused: `claim_id`, `evidence_document_id`, `proposed_quote` (cut to 300 characters), `proposed_stance`, `reason`. |
| `llm_calls`, `limitations`, `created_at` | As for claim extraction. `limitations` ends with notes specific to the run. |

**Stances.** `supported`, `contradicted`, `conflicting` and `insufficient`. They describe how a passage relates to a claim, not whether the claim is true. No confidence or claim status is set here, and stored claims keep `status: "unchecked"`. The briefing below sets both.

**Claim summary.**

| Field | Meaning |
| --- | --- |
| `overall_stance` | Set by code from the edges. `conflicting` when any passage supports the claim and another contradicts it, when one passage does both, or when the two checkers read a passage in opposite ways. If one checker says `insufficient` and the other gives a side, that side is used and the disagreement stays flagged. |
| `supporting_edges`, `contradicting_edges`, `context_edges` | The passages. `context_edges` holds `conflicting` and `insufficient` ones, and `contradicted` ones with `difference: "part"`. |
| `supporting_independent_streams`, `contradicting_independent_streams` | Distinct streams, never article counts. The article's own stream is always left out, so a reprint of the article adds 0 to either side. Passages with `difference: "part"` add none. Those with `difference: "unconfirmed"` are included, and the briefing counts them apart. |
| `has_primary_support`, `has_primary_contradiction` | A passage on that side comes from a `primary_document` outside the article's own stream. An unconfirmed contradiction does not count here. |
| `any_checker_disagreement` | At least one passage has `checkers_disagree` set. The briefing widens the claim's band and says so. |
| `prior_checks` | Earlier examinations, shown as context. |
| `skipped_passages[]` | Related sentences that were not used because they read like instructions to a model: `evidence_document_id`, `passage_start`, `passage_end` and `reason`, always `embedded_instruction`. The run's `limitations` also name each document with such sentences and how many it has. Empty on runs stored before this field existed. |

**Evidence edge.** `evidence_quote` is an exact slice of the evidence document at `evidence_quote_start` to `evidence_quote_end`, computed by code. `rationale` is at most 280 characters. A model rationale that is empty or uses verdict words is replaced.

**Part of a claim.** `supported_part` is null, or the words of the claim that an `insufficient` passage does state. Fixed rules set it, never the model:

- The claim is split at "and", "but", "because" or "while" where both sides have a verb. A claim that joins no two statements has no parts.
- The passage must carry the part's key words and figures as one unbroken run, in the same order. Small function words are ignored, and so are the words that name the speaker. A linking verb, such as "posed", may differ if the passage has one too, as in "was deemed a serious threat".
- The subject of the statement must come directly before that run, with no comma, "and" or similar word between them, in the same form. It must open its sentence or clause, with nothing before it but "the" or an age, so "rival company", "another officer" and "a man who saw the officer" do not match. A word such as "a" or "two" in the passage must be in the claim too. This is not checked if the claim only says "the man", "a person" or the like.
- Names and dates of the part must be in the passage. A name or noun of the claim must not be only an owner in the passage, as in "Tidewell's rival". The object of a shared action must be the same, and the action must be done, or undergone, in both: "fined" does not match "was fined".
- The claim, the part and the passage must have the same number of negations and denials and the same hedges, so "did not pose a threat" or "may have posed a threat" is not partial support. This also refuses some real matches.
- It is null if the checkers disagree on the passage, or if the passage states every part.

A stated part never counts as support for the claim, and parts from different passages are not added together.

**How a contradiction is weighed.** Code in `apps/api/app/evidence/differences.py` compares the figures, dates, denials and actions of the claim and the full sentence, and may set `difference`, with the reason in `difference_note`:

| `difference` | When | Effect |
| --- | --- | --- |
| null | The rules see a differing figure or date, a denial, an opposite action, or "only one" against several people, or they already read the passage as a contradiction | Counts in full |
| `part` | The claim gives several figures and the passage rules out some, not all, of them. A figure the passage does not give counts as one of them if it is a number of people killed or injured, or, in a claim without such numbers, if an action governs it directly | Keeps `contradicted`, but adds no stream against the claim |
| `other_count` | The passage gives another number for the same thing and both can be true, as with "at least 12" and "at least 20". Also a lower exact count of people killed or injured in a report published up to seven days before the article, if neither sentence names a year. A lower injured count does not qualify if the same report gives a death toll as high as the claim's, or gives one the claim cannot be compared with | Becomes `insufficient` |
| `one_of_several` | The claim counts two or more people and the passage tells of one, with nothing to say there was only one | Becomes `insufficient` |
| `unconfirmed` | Only the model read a contradiction and none of the above applies | Stays `contradicted`, and is counted as possibly against |

`other_counts[]` gives each such count: `direction` (`higher` or `lower`), `figure`, `claim_figure`, `counted` (`killed`, `injured` or null) and `earlier_report`. A `part` passage can have them too. The model may propose a fifth label, `other_count`, which is never stored as a stance: code checks the figures, and the passage is `insufficient` if they do not bear it out, or a contradiction if they rule each other out. A passage that the model or the rules read as support becomes `other_count` only for people killed or injured. An `insufficient` label from the model alone never becomes one, because the passage may be about another event.

A higher exact count in a later report still contradicts an exact count in the claim, because the claim's figure no longer holds.

**Two checkers.** With a model, `checker_method` is `dual_checked`: the model's stance is in `stance`, and the fixed-rule checker's reading of the full sentence around the quote is in `second_checker_stance`. The model's stance is kept, not overridden. `checkers_disagree` is true, and `disagreement_note` says why, when:

- one says `supported` and the other `contradicted`;
- one says `supported` or `contradicted` and the other `conflicting`;
- the model says `insufficient` and the rules say `contradicted`;
- the model picks a side and the rules say `insufficient` after finding a reversed wording or different figure they could not settle.

Any other `insufficient` from the rules means they could not tell, so it is not a disagreement. If the model alone read a contradiction, `difference` says how far it counts. `checkers_disagree` is false on a passage whose `difference` the model's reading was weighed by.

The rules also read every related sentence in each document, not only the ones the model chose. A supporting or contradicting sentence the model did not return is added as its own edge with `checker_method: "deterministic_rule"`, at most three per side for each claim and document.

- If it carries every name, key word and action of the claim, and the claim is not itself a denial, it is listed on its side with a null `second_checker_stance` and counts like any other passage.
- Otherwise it is not counted. It is listed in `context_edges` with `stance: "insufficient"` and the rules' reading in `second_checker_stance`, the same as a passage the model called `insufficient`.

An added contradiction always has `checkers_disagree` set. Added support has it set only if the model labeled another passage in that document `contradicted` or `conflicting`.

Without a model, `checker_method` is `deterministic_rule` and `second_checker_stance` is null. `model_assisted` is reserved for passages the second checker did not read; none are produced today.

**Rejections.** `quote_not_found`, `quote_too_long` (over 60 words or 360 characters, measured on the text found in the document), `quote_too_short` (only filler words, or a single word under 12 characters), `quote_multi_sentence`, `empty_quote`, `unknown_claim` (the model named a claim it was not given), `embedded_instruction` (the passage touches text that reads as a command to a model) and `self_reference` (the article itself, or a stored copy with identical text, was offered as its own evidence). Repeated proposals for one passage are merged. If they carry opposite labels, the passage is `conflicting`.

**Length limits.** Sentences over the quote limits are never shown to the model or compared. `limitations` names documents where a related sentence was left out for this reason.

**Reprints of the article.** Documents in the same stream as the article being checked are listed, but they add 0 to both stream counts and do not affect `overall_stance` or the primary-source flags. For example, an article and three reprints of the same wire story give `supporting_independent_streams: 0`. `limitations` names them.

**Grouping.** The latest independence report is used if it covers the article and every evidence document. Otherwise all of them, plus any other documents in that report, are grouped in memory by the same rules. Nothing is fetched and no report is saved. `limitations` says so.

**Source proximity.** Fixed rules, first match wins:

| `source_proximity` | `primary_hop_distance` | Found from |
| --- | --- | --- |
| `social_post` | 2 | Submitted as a social post, or a social network address |
| `primary_document` | 0 | Court, statute, SEC filing or official data address; a court caption, filing form or enactment wording; or text submitted as a transcript |
| `wire_copy` | 2 | A wire credit, as in the coverage check |
| `official_statement` | 1 | Government address, press-release address or service, or "FOR IMMEDIATE RELEASE" |
| `secondhand` | 2 | Cites another outlet, a press release, a social post or another analyzed article |
| `direct_reporting` | 1 | A named author and none of the above |
| `unknown` | 3 | Anything else |

**Prior checks.** Matched by names, figures and shared words (Jaccard of at least 0.5), at most three per claim. `display_text` always reads "previously examined — <publisher>, <date>, publisher wording: <verbatim>", and `disclaimer` is fixed. They never change a stance or a count. `reviewed_claim` and `publisher_verdict_verbatim` are cut to 300 characters, and `publisher` and `published_at` to 120, ending in "..." when cut. `source_url` is null unless it is an `http://` or `https://` address. An index that is unreadable, nested more than 64 levels deep or over 500,000 entries is not used, and `limitations` says so. `claimreview_local_index` entries come from a local file named in `LUMEN_CLAIMREVIEW_INDEX`. `prior_lumen_run` entries are matching claims from other stored articles, and their wording is that claim's stored status.

Opinions and claims that nothing could settle are listed but not compared.

The run is stored as an `evidence_run` record with an `evidence_checked` ledger event. Repeating an identical run returns the stored one, with `replayed: true` on its calls, and adds no `evidence_checked` event. A missing event from an interrupted run is added next time.

Failures return `detail` with `code`, `stage: "evidence"` and `message`: 404 for an unknown document or `not_extracted`, 422 for `evidence_document_not_found`, for `stored_text_unavailable` when a needed document's stored text is missing or damaged, or for a malformed request, and the same model errors as claim extraction. If that document is found while an older report is being regrouped, `stage` can be `"coverage"`. Model errors are recorded in the ledger as `evidence_check_failed`, and no run is stored.

### GET /documents/{document_id}/evidence

Returns `latest`, `run_count` and `limitations`. `latest` is null and `run_count` is 0 if no check has run. 404 if the document is unknown. `latest` is the run stored most recently. Repeating an older, already stored run does not make it the latest.

### POST /documents/{document_id}/framing

Lists persuasive wording in the article and differences between its headline and its text. Everything returned is labeled `"analysis, not fact"` (Constitution, Article IX). A listed device does not show that anything is untrue and says nothing about anyone's motives.

**Kept apart from scoring.** `affects_claim_scoring` is always `false`; the schema accepts no other value. The scoring, briefing and analysis code never imports this package, and tests check that running it changes no claim status or band. `POST /documents/{document_id}/analyze` does not run it.

Request body, optional:

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `deterministic_only` | boolean | `false` | Fixed rules only. No model, no network. |
| `model`, `effort` | string or null | `null` | Passed to the model provider. |

Response, a `FramingRun`:

| Field | Meaning |
| --- | --- |
| `run_id`, `document_id`, `text_sha256`, `created_at` | `run_id` is `framing-` plus 16 hex characters, a fingerprint of the content. |
| `analysis_label`, `affects_claim_scoring` | Always `"analysis, not fact"` and `false`. |
| `rule_version` | `lumen.framing.v0.3`. A run stored under older rules is never replayed. Reading one back hides its restatements, with the reason `checked_by_older_rules`. |
| `method`, `deterministic`, `model`, `prompt_id`, `prompt_version`, `llm_calls` | How the run was made. |
| `headline_gaps[]` | Described below. Empty if the document has no stored title; `limitations` then says so. |
| `devices[]` | Described below. |
| `rejected[]` | Model proposals that code refused: `proposed_technique`, `proposed_quote` (at most 300 characters), `reason`. Unchecked text is replaced by a placeholder, described below. |
| `limitations` | Always present. |

**Headline gaps.** Found by fixed rules, never by a model. Each has `gap_id`, `gap_type`, `headline_span`, `body_span`, a fixed `explanation` and `analysis_label`. Spans are exact and at most 240 characters. `body_span` is null when no related sentence was found.

| `gap_type` | When |
| --- | --- |
| `number_mismatch` | A number, percentage, amount of money or year in the headline is not in the text. See "Matching figures" below. |
| `attribution_shift` | The headline states something directly, but a matching sentence credits it to unnamed sources, marks it as reported or alleged, or credits it to a speaker from an opposing side. Not reported if the text also states it plainly. |
| `question_headline` | The headline is a yes/no, "why" or "what if" question, or a statement with a question mark, and no sentence in the first paragraph answers it directly. |
| `conditional_omission` | The headline states an outcome, but a matching sentence makes it conditional ("if approved", "could", "might", "would require", "pending"). Not reported if the text also states it without a condition. |
| `entity_absent_from_body` | A name in the headline is not in the text. In headlines that capitalize every word, only acronyms are checked. |

**Matching figures.** Figures are compared after reading both texts the same way:

- Percentages: `20%`, `20 percent`, `20 per cent` and `20 pct`. Percentage points are a separate unit.
- Money: `$5 million`, `US$5 million`, `USD 5 million`, `5 million USD` and `5 million dollars` are the same. Pounds and euros work the same way with their sign, `GBP` or `EUR`. Nothing is converted between currencies. `C$`, `A$` and other dollar signs are read as a bare number, so a different currency is not noticed.
- Scale: `thousand`, `million`, `billion` (or `bn`) and `trillion`. `40k` means 40,000, except in `401k`. `m` means million only after a currency sign, as in `$5m`.
- Number words from two up, "a hundred" to "a billion", and "half" for 50%.
- Rounding to the precision the headline shows, and conversion between common units of length, weight and time.
- Bounds: "more than 20" matches a figure up to 25% above 20.

A bare number matches the same number with any unit. Fractions other than "half", ratios written as words, and figures spread over several sentences are not matched and can be reported wrongly. `headline_span` always shows the figure as the headline writes it.

**Opposing sides.** A speaker's party is compared with parties named in the statement or headline. Forms of one party count as the same: "Labour", "Labor" and "Labour Party"; "Green", "Greens" and "Green Party"; "Democratic" and "Democrats"; "Tory" and "Conservatives". "Green" as a surname is skipped.

**Devices.** Each quotes the article exactly.

| Field | Meaning |
| --- | --- |
| `detection_id`, `technique_id`, `family` | One of 26 fixed techniques, listed below. |
| `span_quote`, `span_start`, `span_end`, `paragraph_index` | The exact text and where it is, computed by code. |
| `device_scope` | `article_device` for the article's own wording. `attributed_device` for words inside quotation marks that the article credits to someone: with a reporting verb, a possessive (`Smith's "reckless plan"`) or a phrase such as "in the view of Republicans". Code decides this, not the model. |
| `speaker_note` | Whose words they are, for quoted speech. Also set when speech is reported without quotation marks. |
| `mechanism_explanation` | One fixed sentence pair per technique. Never written by a model. |
| `detection_method` | `deterministic_rule` or `model_assisted`. |
| `neutral_restatement` | Null, or a plainer version proposed by the model, labeled `"illustrative neutral restatement"`. If it failed a check, `verified` is false, `text` is empty and `rejection_reason` says why. |

| `family` | Techniques |
| --- | --- |
| `reputation` | `name_calling_labeling`, `guilt_by_association`, `doubt_questioning_reputation`, `appeal_to_hypocrisy` |
| `justification` | `appeal_to_authority`, `appeal_to_popularity`, `appeal_to_values`, `appeal_to_fear_prejudice`, `flag_waving`, `bandwagon` |
| `simplification` | `causal_oversimplification`, `false_dilemma`, `consequentialism_slippery_slope` |
| `distraction` | `straw_man`, `red_herring`, `whataboutism` |
| `call` | `slogan`, `conversation_killer`, `appeal_to_time` |
| `wording` | `loaded_language`, `obfuscation_vagueness`, `exaggeration_minimisation`, `repetition` |
| `structure` | `anonymous_attribution`, `missing_denominator`, `headline_body_gap` |

The first six families hold 23 persuasion techniques based on SemEval-2023 Task 3. Only those can be proposed by a model. The fixed rules find `loaded_language`, `appeal_to_fear_prejudice`, `exaggeration_minimisation`, `false_dilemma`, `anonymous_attribution` and `missing_denominator`. `headline_body_gap` never appears in `devices`; those results are in `headline_gaps`.

**What code refuses.** A model proposal is rejected and counted, with the first reason that applies:

| `reason` | When |
| --- | --- |
| `unknown_technique` | Not one of the 23 techniques. |
| `span_not_found` | The quote is not in the article word for word, or cuts through a word. |
| `span_too_long`, `span_too_short` | Over 50 words or 360 characters, or under 2 words. |
| `forbidden_intent_word` | The model's note about the wording accuses someone of an intent or character flaw. |
| `missing_required_cue` | The span lacks wording the technique needs, such as "or" for `false_dilemma`. |
| `duplicate_span` | It overlaps a device of the same technique. If its restatement passes the checks for the device already listed, that device keeps it. |

No generated text may accuse anyone of an intent or character flaw. The blocked words are in `apps/api/app/rhetoric/neutral.py`, and the schema refuses any explanation, note or restatement that contains one. Words are compared after folding lookalike letters from other alphabets, accents and invisible characters, and with hyphens both kept and removed. Words quoted from the article in `devices` are not filtered.

**Refused text is not repeated.** In `rejected`, text that code has not confirmed is replaced before the run is stored:

| Placeholder | When |
| --- | --- |
| `[withheld: ungrounded span]` | The quote of a `span_not_found` proposal. |
| `[withheld: unknown technique]` | The technique and quote of an `unknown_technique` proposal. |
| `[withheld: blocked wording]` | The quote of a `forbidden_intent_word` proposal, and any other quote or technique that contains a blocked word. |

The model's full reply stays in the local `llm_call` record, which replay needs. No framing response returns it.

**Restatement checks.** A restatement is shown only if it passes every check. The first failure is given as `rejection_reason`:

| `rejection_reason` | When |
| --- | --- |
| `empty`, `unchanged` | No text, or the same text as the span. |
| `length_out_of_range` | Not 0.4 to 1.5 times the length of the span. |
| `forbidden_intent_word`, `loaded_wording` | A blocked or judging word. |
| `number_changed` | A figure is added, dropped or changed, or moves to a different role ("from", "to"), period or noun. |
| `number_order_changed` | The figures come in a different order. |
| `unsupported_name`, `name_changed` | A name that neither the span nor its paragraph has, or a name from the paragraph that replaces one in the span. |
| `name_order_changed` | The names come in a different order. |
| `negation_changed` | A different number of negations, or a negation attached to a different word. "Failed to" and "refused to" count. |
| `condition_dropped` | Fewer words such as "if", "pending", "proposed", "would", "may" or "allegedly", or one of them moved to a different statement. |
| `direction_changed` | A word with an opposite (raised and lowered, approved and rejected, won and lost, more and less, before and after) is swapped, added, dropped or reordered. |
| `unsupported_word` | A word that is not in the span, its paragraph or a short list of plain words in `apps/api/app/rhetoric/restatement.py`. New limiting words such as "only", "all" or "because" also count. |

These checks prefer refusing a fair restatement to showing a wrong one. A passive rewrite that reorders names is refused, for example.

**Records and replay.** The run is stored as a `framing_run` record with a `framing_analyzed` ledger event that references it and every model call. Repeating an identical run returns the stored one and adds no event. A missing event from an interrupted run is added next time. A recorded run for the same text, prompt, model and effort is returned without opening the model client. If `model` is not given and no provider is available, the newest recorded model run is returned, and its `model` field names the model that made it.

The model receives the article in parts of up to 8,000 characters, at most 12 parts. For longer articles `limitations` says that the model read only the first part.

Failures: 404 for an unknown document, 422 for a malformed request, and the same model errors as claim extraction. Model errors add a `framing_analysis_failed` event, and no run is stored.

### GET /documents/{document_id}/framing

Returns `analysis_label` (`"analysis, not fact"`), `latest`, `run_count` and `limitations`. `latest` is null and `run_count` is 0 if no run exists. 404 if the document is unknown. `latest` is the run stored most recently. Repeating an older, already stored run does not make it the latest.

### POST /documents/{document_id}/analyze

Runs the stages and returns a `DocumentBriefing`: claims, coverage with background from Wikipedia looked up beside it, then evidence and a comparison with details in other reports side by side, then scoring under `lumen.rules.v0.5`, then the briefing. The body is optional.

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `related_document_ids` | list of strings | `[]` | Up to 30 stored documents to compare. |
| `related_urls` | list of strings | `[]` | Up to 10 articles to fetch and compare. |
| `discover`, `max_candidates` | boolean, integer | `false`, 10 | As for the coverage route. |
| `deterministic_only` | boolean | `false` | Never calls a model. Claims must already have been extracted. |
| `model`, `effort` | string or null | `null` | Passed to the model provider. |

| Stage | What happens |
| --- | --- |
| Claims | The latest stored claim list is reused, whatever model made it. If there is none, a model extracts one, at `low` effort unless `effort` is given. To get a new list, call the claims route first. |
| Coverage | Runs only if related documents, links or `discover` are given. Otherwise the latest stored report is used, if there is one. If it was made under older rules, the same articles are grouped again without a new search, the new report is stored, and a warning names the earlier one. |
| Evidence | Compares the claims with every other document in that report. With no other documents, no model is called. |
| Details in other reports | Runs beside the evidence stage if the report has another independent stream. Makes at most one model call, at `low` effort unless `effort` is given. A failure here does not fail the analysis. Described under "Unmentioned details". |
| Background | Runs beside coverage and evidence if `discover` is true, a model is in use and `LUMEN_BACKGROUND` is not `off`. Makes one model call, at `low` effort unless `effort` is given, then asks Wikipedia. A failure here does not fail the analysis. Described under "Background". |
| Scoring and briefing | Fixed rules over the records above. No network and no model. |

**Replay.** Repeating an analysis with the same inputs returns the same stored briefing, makes no new model call and adds no analysis event to the ledger. `related_urls` and `discover` do contact the network again, so their inputs can change. If a matching earlier claim has since been stored, or the local fact-check index has changed, the evidence record is rebuilt from the recorded model calls. If another run for the same claims and coverage report came in between, for example with a different model, the repeated evidence and comparison runs become current again, and one ledger event for each marks this.

**When a model is needed.** The model client is opened only when claims must be extracted, or when no recorded evidence run fits the request. `deterministic_only` and replays therefore work with no provider configured. If `model` is not given and the client cannot be opened or has no credentials, the newest recorded run for the same claims, documents and effort is reused, whichever model made it, and `model_disclosures` names that model. If there is none, the request fails with 503.

Failures return `detail` with `code`, `stage` and `message`: 404 for an unknown document or `not_extracted`, 422 for `related_document_not_found` or a malformed request, and the same model errors as claim extraction. Model errors are recorded in the ledger, and no briefing is stored.

### GET /documents/{document_id}/briefing

Returns the briefing for the newest stored stages. This route is read-only: it never stores a record or adds a ledger event. If `POST /documents/{document_id}/analyze` has already stored the same briefing, that one is returned. Otherwise it is built for this response only, so `created_at` changes on each read while `briefing_id` stays the same. Makes no network or model calls. 404 if the document is unknown. A document with no claims yet returns an empty `scored_claims` and says so in `limitations`.

It uses the newest claim list, the newest evidence run made for that list, and the independence report that run used. Among evidence runs for the same claims and independence report, it uses the one analyzed most recently, even if an older run was reused. Repeating an analysis that used an older independence report does not make that report the newest. If a newer independence report exists that the scores do not use, `limitations` says so. If the stored text of a compared document is missing or damaged, `coverage_matrix` is null and `limitations` says why.

**Briefing (`lumen.briefing.v1`).**

| Field | Meaning |
| --- | --- |
| `briefing_id` | `brief-` plus 16 hex characters, a fingerprint of everything except `created_at` and `ledger_verified`. |
| `notice`, `limitations`, `limitations_ref` | Shown before the results. `limitations` combines those of every stage used. |
| `document` | Stored details only, never the full text. |
| `provenance_receipt` | How the document arrived: `input_method`, `raw_sha256`, `text_sha256`, `fetched_at`, `url`, `url_was_fetched`, `notice`. For pasted text, `url` is the user's unverified link. |
| `independence_summary` | `report_id`, `total_articles`, `independent_evidence_streams`, `streams_may_be_too_high` (also true for a count of two or more made under older rules), `warnings`. The stream total is null when no stored report covers every evidence document. |
| `scored_claims[]` | Described below. There is no article-level status or score. |
| `coverage_matrix` | Described below. Null when there is nothing to compare, no covering report, or a stored text that cannot be read. |
| `unmentioned_details` | Details in other reports that were not found in this article. Described below. Null only in briefings stored before this field existed. |
| `background` | What Wikipedia says about the article's topics. Described below. Null if no lookup is stored for this document. |
| `unresolved_questions[]` | Built by code. Every claim whose status is `unchecked`, `unknown`, `other_count`, `partly_supported`, `unresolved`, `partly_contradicted`, `contradicted` or `contested` is in at least one question. Others come from unnamed sources, missing comparison bases and checker disagreements. Claims are named by their position in `scored_claims`, starting at 1. |
| `model_assisted`, `model_disclosures` | Which steps used a model, and which model and prompt. |
| `rule_version` | `lumen.rules.v0.5`. |
| `audit_refs` | Stored records as `<kind>/<id>`, and event hashes as `ledger_event/<hash>`. |
| `ledger_verified` | Whether the whole ledger verified when this response was made. |

`POST /documents/{document_id}/analyze` stores the briefing as a `briefing_v1` record with a `briefing_generated` ledger event that references every record it used. Reading a briefing stores nothing.

**Unmentioned details (`lumen.unmentioned.v0.3`).** Sentences from other reports that state something this article does not. They never affect a claim's status or band.

| Field | Meaning |
| --- | --- |
| `status` | `compared` or `not_compared`. |
| `reason` | Null when compared. Otherwise `no_model` (the evidence step used no model either), `not_stored` (a model was used, but no comparison is stored, for example because only the evidence route was called), `model_failed` (the step did not finish, for any reason), `no_other_reports`, `unclear_event` (no other report clearly covers the same event) or `nothing_stood_out` (no sentence passed the fixed rules, so no model was asked). |
| `summary` | Fixed sentences to show with the result. It says when the model did not see the whole article. |
| `details[]` | At most 6. Each has `detail_id`, `independent_sources`, `new_words` (the words in one of the quotes that the article lacks, or null if code split the detail from a larger group), `source_note` ("From one source only." or "Reported by N independent sources.", followed by how many are quoted if not all are) and `quotes[]`. |
| `quotes[]` | At most 3, one per independent stream: `document_id`, `outlet`, `url` (null for pasted text), `published_at`, exact `quote` with `quote_start` and `quote_end`, `cluster_id` and `wire_services`. |
| `details_not_listed` | Details found beyond the first 6. |
| `reports_compared`, `sentences_compared` | Sentences the model was offered, and the reports they came from. A report that added no offered sentence is not counted. |
| `instruction_like_skipped` | Sentences withheld from the model because they read like instructions to one or open by directing a reader to select or skip sentences. Counts the other reports, and this article too if the model was asked. |
| `run_id`, `model`, `prompt_id`, `prompt_version`, `model_latency_ms`, `model_cost_usd` | The stored run and its model call. Null when there was none. The cost is an estimate, and null if unknown. |
| `rule_version`, `limitations` | Shown with the details. |

How it works:

1. Streams that contain the article, and reports that do not clearly share its event, are left out.
2. Fixed rules keep sentences that share a word with the article and add a name or figure it lacks, or have little wording in common with any one of its sentences. They drop sentences that the article already states, that repeat eight or more of its words in a row, that read like instructions to a model or open by directing a reader to select or skip sentences (fixed English wordings only), that are quoted speech with no speaker, a report's opening sentence, or a headline above it, if at least 40% of its key words are in the article, and page furniture such as bylines. A calendar date or a dateline alone does not count as new. Neither does "US" for "U.S." (or UK, UN and EU in the same way), or the full form of a short name the article uses. A denial is dropped if the article reports the same denial by one of the same names. This happens before the model call, so the model cannot bring a dropped sentence back.
3. Up to 36 sentences, at most 12 per stream, go to the model with up to 20,000 characters of the article. The model is told whether that text is complete. Wire reports take the first turn.
4. For each group the model returns what the article says on the point, the sentence numbers, the new words and a kind: `missing_fact`, `same_fact_reworded` or `small_addition`. Unknown and repeated numbers are dropped. So is a group that is not a `missing_fact`, and one whose new words are not in its sentences or hold nothing new to the article (a calendar date alone does not count). All are counted in `rejected_ids` in the stored run and the ledger. The new words are the only model choice of text that is shown, and they are always an exact slice of a quote.
5. Code splits a group unless its sentences share a new word and do not differ in figures or contradict each other. Nearly identical sentences count as one source.
6. Details from more independent streams come first, then those from streams that credit a wire service.

Each run is stored as an `unmentioned_details` record with an `other_reports_compared` ledger event. A matching run is reused without a new call. Any failure in this step adds `other_reports_comparison_failed`, naming the model and prompt tried, and the next analysis tries again. If a matching run is reused after a different outcome, one more `other_reports_compared` event marks it as current. With `deterministic_only`, nothing is stored and `reason` is `no_model`, or `no_other_reports` if there is no other independent report. `GET /documents/{document_id}/briefing` shows the outcome of the newest attempt for the coverage report in use, including a failure, if the evidence run was model-assisted. It never falls back to an older list.

**Background (`lumen.background.v0.4`).** Extracts from English Wikipedia about people, organisations and issues in the article. They never affect a claim's status or band.

| Field | Meaning |
| --- | --- |
| `status` | `looked_up` or `not_looked_up`. |
| `reason` | Null when looked up. Otherwise `model_failed`, `wikipedia_failed` (no page was found and at least one request failed), `unfinished` (an unexpected error), `no_topics` (no proposed topic was grounded in the article) or `no_pages` (no page was clearly about the same subject). |
| `incomplete` | True if the model or any Wikipedia request failed. Topics that were found are still shown, `summary` says something may be missing, and the lookup is not reused. |
| `summary`, `caution` | Fixed sentences to show with the result. |
| `topics[]` | At most 4. Described in the next table. |
| `source`, `license`, `license_url` | `Wikipedia` and `CC BY-SA 4.0`. Show both with any extract. |
| `sent_titles[]` | The exact topic names sent to Wikipedia. |
| `looked_up_at`, `lookup_ms` | When the lookup finished and how long Wikipedia took. |
| `run_id`, `model`, `prompt_id`, `prompt_version`, `model_latency_ms`, `model_cost_usd` | The stored run and its model call. The model fields are null if the call failed. |
| `rule_version`, `limitations` | Shown with the topics. |

| Topic field | Meaning |
| --- | --- |
| `kind` | `person`, `organisation` or `issue`. |
| `title`, `description` | From the page. `description` can be null. |
| `summary` | The first one to three usable sentences of the page's introduction, up to 320 characters unless the first sentence is longer. |
| `more[]` | Further paragraphs of the introduction, up to 800 characters. |
| `history_heading`, `history[]` | Up to three passages from the page that bear on the article, in page order, up to 800 characters together, and the headings they come from, joined with semicolons. `Introduction` means the part of the introduction not already shown. Rule 7 says how they are picked. |
| `shortened` | True if the page or the introduction has more than is shown. |
| `url`, `version_url`, `revision_id`, `last_edited` | The page, the exact version quoted, and when that version was saved. |
| `matched_words[]` | Up to 8 words that tied the page to the article. |
| `references`, `government_references`, `government_by_country[]` | Distinct links to outside sites that were counted, not only references, and how many go to government or state-run sites. The first two are null if the links could not be read. |
| `reference_note`, `reference_warning` | Fixed wording for the count. The warning is set if one country's sites are more than a third. |
| `instruction_like_skipped` | Sentences left out because they read like instructions to a model. |

How it works:

1. The model reads up to 8,000 characters of the article, without sentences that read like instructions, and returns up to six page titles, each with the words in the article that name the topic.
2. Code drops a title unless those words are in the article, at least half of the title's words are too, and a proper name is among them. "UK" and "U.S." count as spelled out only if that accounts for every word of the title. A title must also share a word with the words that name it, except for an issue whose words are all in the article, or an issue with a year that the article states and a proper name the article uses. Whole countries are dropped, as is an election or other repeating event from a year the article does not mention.
3. Wikipedia is asked for all titles at once, and then searched for any title without a usable page. A search result must have a closely matching title and must not name a country that was not asked for. For issues, "war", "conflict" and "insurgency" count as one word, as do "revolution", "uprising", "revolt" and "rebellion", and "relations" and "ties". A dated issue whose page has another title is also accepted if the page's title and description hold every year and every key word of the title asked for, counting the same word pairs and leaving out filler words such as "issue" or "case". If Wikipedia answers 429 or 503, the request is repeated up to twice, after at most 3 seconds each time.
4. A page is kept only if it is not a list of same-name entries and its description and introduction share at least three names or role words with the article, not counting the topic's own name. Two are enough if the page's full title, of two or more words, is in the article. Country words alone are not enough. An organisation needs less if the page has exactly the proposed title. It then needs its name in the headline or the 400 characters after it, and at least three times in the article. The three words before one of those mentions, with no punctuation between, must also give the same nationality as the page's description and share a word for its trade, not a general one such as "company".
5. The main subject comes first: the issue that shares most words with the headline, if at least half of its title does, or else the model's first topic if the headline names it. Then come issues, up to two including the first, and then the model's order, with people and organisations last if the headline does not name them and no name in their title is in the article three times. Repeats and topics beyond the fourth are dropped.
6. Extracts are whole sentences, unchanged except that invisible characters, extra spaces and line breaks inside a sentence are removed. A first sentence over 700 characters is cut and ends with "…".
7. History passages are whole sentences from any section, except those such as references, awards, staff, data tables and personal life, and from the part of the introduction not shown above. A passage is up to 400 characters, or one longer sentence, starts where it can be read alone and ends at a full sentence. It must share at least three words with the article, not counting the page's own title, common words or words that only refer to a table. Words that few paragraphs of the page use count more, as do names and headline words. Later years count more, and passages more than 30 years old are left out if a passage from the last 8 years qualifies. A passage scoring under a quarter of the best one is left out. If none qualifies, the latest paragraphs of the page's history, background, origins, timeline or context section are shown.
8. Archive links are counted under their original address. Library sites, Wikipedia's own sites and archive links that hide the original address are left out of both numbers.

Each lookup is stored as a `background_context` record, with the dropped topics and the reason for each, and a `background_looked_up` or `background_lookup_failed` ledger event. A failed or incomplete lookup adds the second event, and the next analysis tries again. A finished lookup is reused for 24 hours if the prompt, model and effort match. If it is reused after a different outcome, one more `background_looked_up` event marks it as current. `GET /documents/{document_id}/briefing` shows the current lookup, even if it failed. With `discover` false or `LUMEN_BACKGROUND=off`, nothing new is looked up, but a stored lookup is still returned.

**Scored claim.** Repeats the claim's text, quote, offsets, kind, verifiability and speaker, then adds:

| Field | Meaning |
| --- | --- |
| `status` | `unchecked`, `unknown`, `other_count`, `partly_supported`, `unresolved`, `partly_contradicted`, `contradicted`, `contested`, `plausible`, `probable`, `strongly_corroborated` or `not_checkable`. |
| `confidence_band` | `low`, `high`, `point`, `width`, all from 0 to 1. |
| `evidence_state_vector[]` | Chips with `rule_id`, `dimension`, `state`, `label` and `effect`. At least one for each of the eight dimensions. `not_checkable` claims show only verifiability and attribution, plus checker agreement if the checkers disagreed. |
| `confidence_reasons`, `applied_caps`, `what_would_change_this` | Plain-language reasons, caps in force, and what evidence would move the band. A cap is listed even when the point was already below it. |
| `supporting_independent_streams`, `contradicting_independent_streams`, `conflicting_independent_streams` | Distinct streams with a passage of each kind, without the article's own stream. |
| `unconfirmed_contradicting_streams` | How many of `contradicting_independent_streams` rest only on the model's reading. The page shows them as "possibly against". |
| `partly_contradicting_streams`, `partly_contradicting_quotes` | Independent streams, and passages, that differ on some of the claim's figures. They are not in `contradicting_independent_streams`. |
| `other_count_streams`, `other_count_quotes`, `other_count_note` | Independent streams, and passages, that give another count which can also be true, and one plain sentence naming up to three such counts, or null. |
| `undisputed_supporting_streams`, `disputed_supporting_streams` | The supporting streams split in two. A stream is disputed if the second checker read any of its supporting passages as `contradicted` or `conflicting`. Only undisputed streams earn points. |
| `supporting_quotes`, `contradicting_quotes`, `conflicting_quotes` | Exact passages with document, offsets, source type and checker details, including `second_checker_stance`. `conflicting_quotes` holds passages that point both ways. `same_stream_as_article` marks passages that are listed but never counted. |
| `prior_checks` | Earlier examinations as context. They never affect the band. |
| `partial_independent_streams` | Independent streams with a passage that states one part of the claim, without those that already support, contradict or point both ways. They earn no points. |
| `partial_quotes`, `partial_quotes_total` | Passages that state one part of the claim, in the same shape, with the part in `supported_part`: at most five, and the full number of differently worded ones. They are not repeated in `related_quotes`. If the same stream also supports, contradicts or points both ways, the passage is listed in `related_quotes` instead. |
| `disputed_quotes` | Passages the checkers disagree on that count for neither side, in the same shape. All of them are listed. |
| `related_quotes`, `related_quotes_total` | Passages on the same subject that did not settle the claim, in the same shape: at most five, taking one from each stream first, and the full number of differently worded ones. Passages with the same words are listed once. An uncounted supporting passage is listed here unless it is flagged. They never affect a count or the band. |
| `skipped_passages[]` | Related sentences left out of the comparison, copied from the evidence run. They never affect the band. |

**Scoring rules (`lumen.rules.v0.5`).** Code in `apps/api/app/scoring_v3.py`. A checkable claim starts at point 0.20 with 0.12 on each side. "Widens" adds to each side.

| Rule | When | Effect |
| --- | --- | --- |
| `R3_PRIMARY_SUPPORT` | A primary document outside the article's own stream supports it, and its stream is not disputed | +0.25 |
| `R3_INDEPENDENT_STREAMS` | Undisputed independent streams support it | +0.18 for the first, +0.12 for each further one, at most +0.36 |
| `R3_PARTIAL_SUPPORT` | Independent streams state only part of it | No points and no change to the band. Parts are not added together |
| `R3_CONTRADICTION` | Independent streams contradict it, without unconfirmed ones | Cap 0.50, then -0.12 per stream, never below 0.10. Widens 0.08 per stream, for at most 8 streams |
| `R3_PART_DIFFERENCE` | Independent streams rule out some of its figures, not all | Cap 0.50, no other points taken. Widens 0.04 per stream, for at most 8 streams |
| `R3_UNCONFIRMED_CONTRADICTION` | Independent streams contradict it only on the model's reading | Cap 0.60, no other points taken. Widens 0.08 per stream, for at most 3 streams |
| `R3_OTHER_COUNT` | Independent streams give another count that can also be true | No points, no cap and no change to the band |
| `R3_CONFLICTING_EVIDENCE` | An independent stream has a passage that points both ways | Cap 0.50. Widens 0.08 per stream, for at most 3 streams. The claim is `contested` |
| `R3_ANONYMOUS_CAP` | The source is not named | Cap 0.45 unless an undisputed primary document supports it. Widens 0.06 either way |
| `R3_MISSING_DENOMINATOR_CAP` | A figure has no comparison base | Cap 0.40. Widens 0.06 |
| `R3_MISSING_CONTEXT` | Other context is missing | Widens 0.06. Not added on top of the missing comparison base |
| `R3_CHECKER_DISAGREEMENT` | Two checkers disagree on a passage, as defined under "Two checkers" | Cap 0.60. Widens 0.12 |
| `R3_INSUFFICIENT_EVIDENCE` | No independent stream on either side, and no conflicting, partly differing or possibly contradicting passage | Cap 0.25 |
| `R3_UNCHECKED` | No other document has been compared | Fixed band 0.00 to 0.50, point 0.20 |
| `R3_NOT_CHECKABLE` | Opinion, future event or unfalsifiable | Zero band as a placeholder, not a low score |
| `R3_ATTRIBUTION`, `R3_VERIFIABILITY` | Always | Shown for context, no effect |

**Disputed support.** A disputed stream earns no stream or primary points, so `point` and `low` leave it out. `high` is still measured from the point the claim would have if that support held. The band therefore covers both readings and is always wider than if the checkers had agreed. The reasons and chips name the second checker's reading, and the briefing never says that no stream contradicts the claim.

Contradictions stop widening after 8 streams, and contradictions and conflicting passages together also stop at 8, so that a checker disagreement always makes the band strictly wider.

**Exception for claims that cannot be checked.** `not_checkable` claims keep a band of width zero even if the checkers disagreed, because no confidence is given and there is nothing to widen. This can happen for claims about the future, which are still compared with evidence. The disagreement is disclosed by an `R3_CHECKER_DISAGREEMENT` chip and a reason. An evidence run that read no documents counts as `R3_UNCHECKED`.

Status, first match wins:

| Status | Condition |
| --- | --- |
| `contested` | Independent streams on both sides, without unconfirmed contradictions, or an independent passage that points both ways |
| `contradicted` | Independent streams contradict it and none supports it, and in at least one of them the second checker did not read a contradicting passage as `supported` or `conflicting`. If it did in all of them, the claim is `unresolved`. This says what the sources compared show, not that the claim is false |
| `partly_contradicted` | Independent streams rule out some of its figures, not all, and none contradicts the whole. This holds with or without support |
| `strongly_corroborated` | Point at least 0.80, two or more supporting streams, no checker disagreement |
| `probable` | Point at least 0.65 |
| `plausible` | Point at least 0.45 |
| `unresolved` | Point at least 0.26, or only the second checker read an independent passage as `contradicted` or `conflicting`, or only the model read one as `contradicted` |
| `other_count` | No independent stream supports it, and at least one gives another count that can also be true |
| `partly_supported` | No independent stream supports or contradicts all of it, and at least one states part of it |
| `unknown` | Anything lower |

**Coverage matrix.** Rows are this article's claims and columns are the independence report's streams. `contains_subject` marks the article's own stream, whose cells are always `mentioned`.

| Cell field | Meaning |
| --- | --- |
| `state` | `supported`, `contradicted`, `mentioned` or `not_mentioned`. `mentioned` also covers a stream with passages on both sides or with a `conflicting` passage; the passage counts show it. An `insufficient` passage alone does not count as a mention. A contradiction only the model read, or one on part of the claim, counts as `mentioned`. |
| `emphasis` | Strongest place found: `headline` (stored title), `lede` (first paragraph), `body` or `absent`. |
| `supporting_passages`, `contradicting_passages`, `conflicting_passages`, `checkers_disagree`, `mentioned_in_document_ids` | What the cell is based on. |

A claim counts as mentioned when a title, a sentence, or two sentences in a row share at least half of its names, topic words and actions, at least two of them, and at least one name if it has any. Labels such as "Party A" must match exactly.

Each row may carry two signals, always in these words:

- `omission`, when there are at least two other streams and at least half do not mention the claim: "Mentioned in this account; not present in k of M other independent streams."
- `divergence`, when at least two different streams fall on opposing sides: "Independent streams diverge on this claim (S supporting, C contradicting)." If both sides come from a single stream, the text is instead "One independent stream contains both supporting and contradicting passages on this claim."

Code refuses any signal that uses words suggesting intent, such as "hid", "concealed", "omitted", "suppressed", "ignored" or "downplayed".

### POST /challenges

Files a challenge to an output or a rule, or a publisher's reply. This is the API form of the challenge packet in `ADVERSARIAL_REVIEW.md`. Makes no network or model calls.

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `target_kind` | string | yes | `claim`, `evidence_edge`, `coverage_report`, `framing_detection`, `rule_version` or `briefing`. |
| `target_id` | string | yes | Must exist for that document. A headline difference counts as a `framing_detection`. A rule version must be one Lumen uses now (`lumen.rules.v0.2`, `lumen.rules.v0.5`, `lumen.evidence.v0.6`, `lumen.independence.v0.3`, `lumen.matrix.v0.3`, `lumen.framing.v0.3`, `lumen.unmentioned.v0.3`, `lumen.background.v0.4`) or one recorded in the store. |
| `subject_document_id` | string/null | unless `rule_version` | The document the output belongs to. |
| `quoted_text` | string | yes | Up to 300 characters. |
| `failure_mode`, `proposed_correction` | string | yes | Up to 1,000 characters each. |
| `evidence_submitted` | string | yes | Up to 1,000 characters. |
| `rule_version_referenced` | string | yes | Up to 200 characters. |
| `severity` | string | yes | `low`, `medium`, `high` or `blocking`. |
| `reproducible` | boolean | yes | |
| `audit_ref` | string/null | no | Up to 200 characters. |
| `submitted_by_label` | string | no | `public_submitter` (default), `publisher_right_of_reply` or `auditor`. Self-described and not verified. |

Returns the stored challenge: the fields above plus `challenge_id`, `status: "open"` and `created_at`. Text over a limit is refused, never cut. Sending an identical challenge returns the first one.

Failures are 422: `subject_document_not_found`, `subject_document_required`, `target_not_found`, or a malformed request, which returns a `detail` list and does not repeat what was sent.

### GET /challenges

Optional filters: `document_id` and `target_id`. Returns `challenges`, `total` and `limitations`. Each entry has the original `challenge`, its `effective_status` and every entry in `resolutions`, oldest first. The original always shows `status: "open"`; `effective_status` comes from the newest decision. An unknown document returns an empty list. The list is not paginated.

### POST /challenges/{challenge_id}/resolve

Adds a decision. Body: `status` (`accepted`, `partially_accepted`, `rejected_with_reason`, `deferred` or `needs_human_decision`), `reason` (up to 1,000 characters), `resolver_label` (up to 200, not verified) and optional `audit_ref` and `idempotency_key` (up to 200 each). Returns the stored decision with `resolution_id`, `challenge_id` and `resolved_at`, never the key. 404 `challenge_not_found` if unknown.

**Safe retries.** Send an `idempotency_key` and repeat it when retrying. The same key on the same challenge returns the decision it first created and adds nothing, even if a different decision came later. A key already used for a different decision is refused with 409 `idempotency_key_reused`. A new key always adds a decision. Without a key, only a repeat of the newest decision is recognized.

Challenges and decisions are stored as separate insert-only records (`challenge`, `challenge_resolution`) with `challenge_submitted` and `challenge_resolved` ledger events. Each record and its event are written in one database transaction. A new decision never changes the challenge or an earlier decision. No challenge or decision changes a claim, a score or a stored result.

### GET /ledger/verify

Returns `AuditVerification` for the persistent ledger. `GET /audit/verify` covers only the in-memory demo ledger. The verification rules above apply to both.

## Shared response envelope

`GET /sample` and `POST /analyze` return the same top-level `AnalysisResponse` object shape.

Required top-level fields:

```json
{
  "schema_version": "lumen.analysis.v0.3",
  "mode": "fixture_demo",
  "topic": "Fixture: regulation start-date contradiction",
  "claims": [],
  "evidence": [],
  "sources": [],
  "source_graph": {},
  "contradictions": [],
  "briefing": {},
  "audit_trail": [],
  "audit_events": [],
  "audit_verification": {},
  "limitations": [],
  "limitations_ref": "LIMITATIONS.md"
}
```

Top-level fields are intentionally limited to the implemented Pydantic model. The v0.3 envelope does not include `analysis_id`, `rule_version`, `input_document_ids`, `source_dependency_edges`, `narrative_frames`, or `confidence_assessments` as top-level fields.

Field rules:

- `schema_version` must change when breaking response changes are introduced.
- `mode` must be one of `fixture_demo` or `local_input` for v0.3.
- `limitations_ref` is required even when `limitations` contains inline strings.
- `audit_trail` and `audit_events` currently both expose the deterministic audit ledger for compatibility with UI/audit consumers.
- Claims, evidence, and briefing must carry direct audit references so the UI can render traceability without inferring it from the ledger.
- If a module is stubbed/deferred, return a labeled object or empty array plus visible limitation; do not imply completed capability.

## Object contracts

### RawDocument

Conceptual v0.6 fields for the controlled input boundary:

```json
{
  "raw_document_id": "raw-local-001",
  "input_method": "manual_text",
  "state": "normalized",
  "submitted_text": "User supplied local text...",
  "user_source_label": "Optional source label",
  "user_topic_label": "Optional topic label",
  "source_url": null,
  "source_url_fetched": false,
  "received_at": "2026-01-01T00:00:00Z",
  "content_hash": "sha256:...",
  "limitations": ["Manual input is an assertion container, not truth."],
  "audit_reference": "sha256:..."
}
```

Allowed states for v0.6: `received`, `normalized`, `rejected`, `superseded`.

RawDocument records what was supplied locally. It must not claim the source exists, the article is accurate, or any URL was inspected.

### SourceDocument

Conceptual v0.6 fields for the normalized analysis container:

```json
{
  "source_document_id": "doc-local-001",
  "raw_document_id": "raw-local-001",
  "source_id": "src-user-input",
  "state": "ready_for_local_analysis",
  "display_name": "user supplied",
  "topic": "User supplied text",
  "text_for_analysis": "Normalized local text...",
  "source_assertion_type": "user_supplied",
  "analysis_allowed": true,
  "limitations": ["Source labels are user assertions unless backed by supplied evidence."],
  "audit_reference": "sha256:..."
}
```

Allowed states for v0.6: `derived`, `ready_for_local_analysis`, `analysis_completed`, `analysis_failed`, `discarded`.

SourceDocument is a local analysis container derived from RawDocument. It may feed placeholder extraction. It must not certify source truthfulness or publication authenticity.

### Source

Implemented `Source` fields:

```json
{
  "id": "src-demo-wire",
  "name": "Demo Wire Fixture",
  "source_type": "wire_report",
  "url": null,
  "author": null,
  "publisher": "Lumen fixtures",
  "owner": null,
  "country": null,
  "language": "en",
  "funding": null,
  "wire_dependency": null,
  "citation_dependency": [],
  "independence_notes": ["Fixture source; independence is controlled for demo."],
  "reliability_notes": [],
  "anonymous": false,
  "interested_party": false
}
```

Source metadata gaps must remain explicit. Authority, outlet type, or popularity must never substitute for evidence.

### Source graph

Implemented `SourceGraph` fields:

```json
{
  "sources": [],
  "independent_evidence_streams": 1,
  "wire_dependencies": {},
  "citation_dependencies": {},
  "independence_notes": [],
  "warnings": []
}
```

The source graph records dependency and independence signals. It does not certify source truthfulness.

### Claim

Implemented `Claim` fields:

```json
{
  "id": "claim-demo-001",
  "raw_claim_text": "The rule starts on 1 June.",
  "normalized_claim": "rule starts on 2024-06-01",
  "claim_type": "factual_claim",
  "source_document_id": "doc-demo-001",
  "actors": ["Regulator"],
  "targets": ["Rule"],
  "location": null,
  "time_range": "2024-06-01",
  "evidence_refs": ["ev-demo-001"],
  "contradiction_refs": ["contradiction-demo-001"],
  "confidence_score": 0.42,
  "confidence_reason": ["Material fixture contradiction remains unresolved."],
  "status": "contested",
  "limitations": ["Fixture claim; not live analysis."],
  "limitations_ref": "LIMITATIONS.md",
  "audit_reference": "sha256:...",
  "created_at": "2026-01-01T00:00:00Z"
}
```

Display invariants:

- no claim without `status`;
- no claim without `confidence_reason`;
- no claim without at least one `evidence_refs` item or an explicit missing-evidence representation;
- no claim without `audit_reference`;
- no claim without `limitations_ref`;
- claim status is claim-level only and must not be projected onto the whole source/article.

Allowed `claim_type` values for v0.3:

- `factual_claim`
- `causal_claim`
- `legal_claim`
- `statistical_claim`
- `attribution_claim`
- `quote_claim`
- `prediction`
- `speculation`
- `moral_framing`
- `image_video_authenticity_claim`
- `anonymous_source_claim`
- `expert_interpretation`
- `interested_party_claim`

Allowed `status` values for v0.3:

- `confirmed`
- `strongly_corroborated`
- `probable`
- `plausible`
- `contested`
- `unsupported`
- `contradicted`
- `narrative_only`
- `unknown`
- `unresolved`

### Evidence

Implemented `Evidence` fields:

```json
{
  "id": "ev-demo-001",
  "claim_id": "claim-demo-001",
  "source_id": "src-demo-primary",
  "evidence_type": "primary_document",
  "summary": "Fixture primary notice lists a June start date.",
  "url": null,
  "quote": "Effective 1 June...",
  "provenance": "fixture",
  "proximity": "direct",
  "timestamp_quality": "known_fixture_timestamp",
  "primary": true,
  "anonymous": false,
  "limitations": ["Controlled fixture; not a live document."],
  "limitations_ref": "LIMITATIONS.md",
  "audit_reference": "sha256:..."
}
```

Allowed `evidence_type` values for v0.3:

- `primary_document`
- `official_dataset`
- `court_filing`
- `full_transcript`
- `raw_video`
- `raw_image`
- `geolocation_evidence`
- `named_on_record_source`
- `local_direct_reporting`
- `wire_report`
- `anonymous_source`
- `expert_interpretation`
- `social_media_post`
- `opinion_commentary`

Missing expected evidence must remain visible in limitations or missing-information fields; it must not be hidden behind confident language.

### Confidence breakdown

Implemented `ConfidenceBreakdown` fields, nested inside `Briefing.confidence`:

```json
{
  "score": 0.42,
  "status": "contested",
  "reasons": ["Contradictory fixture evidence prevents a higher band."],
  "rule_references": [],
  "caps_applied": [],
  "warnings": []
}
```

Rules:

- Confidence must be explainable, auditable, and contestable.
- Numeric score is for sorting/communication only, not authority.
- Anonymous-source caps and source-dependency warnings must be visible when applied.
- v0.3 does not expose a top-level `confidence_assessments` array; claim-level reasons and briefing confidence carry the implemented confidence contract.

### Contradiction

Implemented `Contradiction` fields:

```json
{
  "id": "contradiction-demo-001",
  "claim_ids": ["claim-demo-001", "claim-demo-002"],
  "contradiction_type": "time",
  "summary": "Fixture sources disagree on whether the start date is June or July.",
  "status": "fixture_detected",
  "limitations": ["Fixture/rule-based contradiction only; no semantic intelligence is claimed."]
}
```

Allowed `status` values:

- `fixture_detected`
- `not_resolved`

Contradictions are exposed, not automatically resolved.

### Briefing

Implemented `Briefing` fields:

```json
{
  "id": "briefing-demo-001",
  "topic": "Fixture: regulation start-date contradiction",
  "bottom_line": "The fixture contains a contested start-date claim; available evidence does not resolve the conflict.",
  "confidence": {},
  "key_claims": [],
  "evidence": [],
  "contradictions": [],
  "missing_information": ["No additional primary notice is present in the fixture."],
  "narrative_frames": ["Fixture-backed narrative analysis is deferred for v0.3."],
  "watch_indicators": ["New primary fixture would change confidence."],
  "unresolved_questions": ["Which fixture date should be treated as operative?"],
  "limitations": ["Controlled fixture only; no live event coverage."],
  "limitations_ref": "LIMITATIONS.md",
  "audit_reference": "sha256:...",
  "generated_at": "2026-01-01T00:00:00Z"
}
```

Display invariants:

- no briefing without `limitations_ref` and `limitations`;
- no briefing without `audit_reference`;
- bottom line must preserve unknown, unresolved, contested, unsupported, and contradicted states where present;
- briefing must not hide limitations behind polish.

### Audit event

Implemented `AuditEvent` fields:

```json
{
  "event_id": "audit-demo-score-001",
  "timestamp": "2026-01-01T00:00:00Z",
  "actor_type": "system",
  "actor_id": "lumen.local.deterministic",
  "operation": "score_assigned",
  "reason": "Applied deterministic confidence rules with visible reasons.",
  "input_hash": "sha256:...",
  "output_hash": "sha256:...",
  "previous_event_hash": "sha256:...",
  "event_hash": "sha256:...",
  "rule_version": "lumen.rules.v0.2",
  "model_version": "none",
  "prompt_hash": "none",
  "code_version": "local",
  "metadata": {}
}
```

Audit events record method traceability. They do not verify real-world correctness.

### Audit verification

Implemented `AuditVerification` fields:

```json
{
  "valid": true,
  "event_count": 6,
  "errors": [],
  "genesis_event_hash": "sha256:...",
  "latest_event_hash": "sha256:..."
}
```

## Frontend compatibility contract

The frontend may consume either:

1. the live local backend response from `/sample`; or
2. a committed static `demo-response.json` that validates as `AnalysisResponse`.

Frontend rendering gates:

- `BriefingPanel` requires briefing `limitations_ref`, `limitations`, and `audit_reference`.
- `ClaimMatrix` rejects or visibly flags any claim missing `status`, `confidence_reason`, `evidence_refs`, `audit_reference`, or `limitations_ref`.
- `EvidenceTrail` shows evidence provenance/proximity, limitations, limitations reference, and audit reference.
- `AuditTrail` shows verification status and latest event hash.
- `NarrativeMap`, `SourceSpread`, and `ContradictionBoard` may render fixture-backed/deferred states only when labeled as such.

### v0.4 panel status contract

| Panel | Contract status | Required behavior |
| --- | --- | --- |
| BriefingPanel | fixture-backed | Render only with briefing limitations, confidence reasons, unresolved questions or missing information, and audit reference. |
| ClaimMatrix | fixture-backed | Render claim-level statuses only; never promote a claim status to article/source truth. |
| EvidenceTrail | fixture-backed | Render evidence provenance, proximity, limitations, and audit reference; do not imply evidence completeness. |
| AuditTrail | fixture-backed | Render verification state and event hashes as method trace consistency only. |
| NarrativeMap | deferred/stub unless richer fixture data exists | Use `briefing.narrative_frames` only with analysis-not-fact and fixture/deferred labels; do not infer intent or deception. |
| SourceSpread | fixture-backed metadata; deferred independence inference | Render `source_graph` and `sources` metadata; do not infer ownership, funding, geography, affiliation, or reliability not present in the fixture. |
| ContradictionBoard | fixture-backed | Render explicit fixture contradictions and unresolved status; do not claim broad semantic contradiction detection. |

## Contract test checklist

Backend/eval tests should verify:

- `/sample` returns the shared `AnalysisResponse` envelope;
- `/analyze` returns the shared `AnalysisResponse` envelope;
- `POST /ingest/manual` documents RawDocument and SourceDocument lifecycle metadata without requiring live retrieval;
- response `mode` is `fixture_demo` for `/sample` and `local_input` for `/analyze`;
- top-level `limitations_ref` and `limitations` exist;
- top-level `audit_trail`, `audit_events`, and `audit_verification` exist;
- briefing includes `limitations_ref`, `limitations`, and `audit_reference`;
- every claim includes `status`, visible confidence reason, evidence reference, limitations reference, and audit reference;
- every evidence item includes limitations reference and audit reference;
- source dependency metadata is present in `source_graph` when dependency exists;
- audit verification returns valid/invalid state with event count, errors, genesis hash, and latest hash;
- no controlled-path route requires paid APIs, external network calls, telemetry, auth/accounts, production databases, or LLM calls;
- submitted URL strings are not fetched or treated as inspected sources in v0.6.

## Explicit non-goals

The controlled v0.6 path does not include:

- live geopolitical analysis;
- URL crawling, URL fetching, scraping, live feeds, or RSS ingestion;
- global source coverage;
- broad semantic contradiction detection;
- production claim extraction;
- hidden scoring;
- user accounts;
- telemetry;
- proprietary hosted dependencies;
- blockchain anchoring;
- final truth determination;
- treating manual input, article text, source labels, or submitted URL strings as verified facts.
