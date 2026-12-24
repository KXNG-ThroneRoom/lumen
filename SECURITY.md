# Lumen Security and Threat Model

Last reviewed: 2026-12-23

## Scope

This document covers local operation of the controlled demo path and the real-article path.

Lumen is not a hosted production service. It has no user accounts, no telemetry, and no blockchain anchoring. The controlled demo path makes no network or model calls. The real-article path does both, as described next.

## Real-Article Path

Fetching a user-supplied URL (`apps/api/app/fetch/`):

- only public addresses are allowed, and the connection is pinned to the address that was checked;
- every redirect is checked again, and the address requested is exactly the one that was checked;
- size, time, redirect, and DNS lookup limits apply;
- robots.txt is honored, and paywalls, logins, and bot blocks are not bypassed.

Model calls (`apps/api/app/llm/`):

- claim extraction sends the article text to the model provider chosen with `LUMEN_LLM_PROVIDER`: Anthropic by default, directly or through the `claude` command, a model server on the same machine, or an endpoint the operator names;
- article text is untrusted and may contain instructions aimed at the model. The model has no tools and can only propose claims, and code rejects any claim whose quote is not in the article. This limits prompt injection but does not rule it out;
- prompt and article text are not written to logs. Successful calls, including the model's output, are kept in the local store so they can be replayed.

Evidence comparison (`apps/api/app/evidence/`):

- reads only documents already stored and makes no fetches or searches;
- unless `deterministic_only` is set, sends the claims and the closest sentences from each evidence document to the same model provider;
- treats evidence text and model output as untrusted. Code rejects any quote that is not in the document, and a model cannot set a status, a confidence or an overall stance;
- treats sentences from other reports the same way when it lists details an article does not mention. Sentences that read like instructions to a model, or that open by directing a reader to select or skip sentences, are withheld in fixed English wordings, the model returns only sentence numbers, and code drops any number it did not offer. Hidden wording the fixed rules do not know could still sway which sentences are picked, but every sentence shown is an exact quote with its source;
- reads one optional local file, named by the operator in `LUMEN_CLAIMREVIEW_INDEX`. A request cannot choose it.

Coverage search (`apps/api/app/coverage/`):

- runs only when a request sets `discover` to true;
- contacts two fixed HTTPS hosts, `api.gdeltproject.org` and `news.google.com`, and one Firecrawl server if the operator names it in `LUMEN_SEARCH_URL`. Neither a request nor an article can change them. These calls do not pass through the URL guard, so the operator's server may be on a private address;
- unless `LUMEN_NEWS_FEEDS` is `off`, also reads 45 fixed HTTPS feed addresses on these hosts: `abcnews.com`, `feeds.bbci.co.uk`, `feeds.nbcnews.com`, `feeds.npr.org`, `feeds.skynews.com`, `globalnews.ca`, `moxie.foxnews.com`, `news.un.org`, `rss.dw.com`, `rss.politico.com`, `thehill.com`, `www.abc.net.au`, `www.africanews.com`, `www.cbsnews.com`, `www.cnbc.com`, `www.euronews.com`, `www.france24.com`, `www.independent.co.uk`, `www.irishtimes.com`, `www.japantimes.co.jp`, `www.koreaherald.com`, `www.latimes.com`, `www.pbs.org`, `www.rte.ie`, `www.scmp.com`, `www.straitstimes.com`, `www.theguardian.com`, `www.thehindu.com`. The request carries no search words, and each feed is kept in memory for ten minutes;
- refuses a `LUMEN_SEARCH_URL` that is not http or https or that contains a login, a query string or a fragment, and never repeats its value. Use https for a server on another machine;
- sends each fixed host up to six words from the title or a claim, and the operator's server up to eight such searches, one of them limited to wire service sites. No key and no full article text is sent. The operator's server may pass the words on to outside search engines, even when it runs on the same machine. The report says so each time it is used;
- takes only addresses from the search server. Page text, titles and summaries in its answers are ignored;
- does not follow redirects from any search service and limits response size;
- refuses any feed that declares a document type or entity, whatever its text encoding, before reading its contents;
- fetches every result through the same URL guard as user-supplied addresses, tries at most 10 per request, and reads at most six at once and one at a time from each publisher;
- records the services contacted, the exact words sent to each and the addresses they returned in the report and the ledger.

`related_urls` works without `discover` and accepts up to 10 addresses. One request can therefore fetch up to 20 article pages: 10 supplied and 10 found by search. All of them go through the URL guard. The ledger marks each fetch as `user_supplied` or `coverage_discovery`.

Background lookup (`apps/api/app/background.py`):

- runs only when a request sets `discover` to true, a model is in use and `LUMEN_BACKGROUND` is not `off`;
- sends up to 8,000 characters of the article to the same model provider as claim extraction, which proposes up to six topic names;
- contacts one fixed HTTPS host, `en.wikipedia.org`. Neither a request nor an article can change it. These calls do not pass through the URL guard;
- sends only topic names and the numbers of the pages found. A name is sent only if code finds it grounded in the article, but it can still reveal what the article is about. The page lists the exact names, and they are kept in the briefing and the ledger;
- does not follow redirects to other addresses, reads at most 2 MB per answer, limits how long each answer may take, and makes at most three calls at once in the detail and search steps;
- treats model output and page text as untrusted. Sentences that read like instructions to a model are left out, invisible characters are removed, and page links are built by code. Page text is never sent to a model. It is returned as plain text, so any page that shows it must escape it;
- cannot detect vandalism. A bad edit to a Wikipedia page can appear until the page is fixed and looked up again. The exact version is linked.

Screenshots (`apps/api/app/screenshots/`):

- image files are untrusted. Lumen reads their headers with its own bounds-checked parsers, accepts only PNG, JPEG and WebP up to 10 MB, and refuses damaged files and files without pixel data;
- images over 40 million pixels are refused from their headers, before any hashing, decoding or text reading;
- text unpacked from a PNG shares one 64 KiB budget for the whole file, and at most 64 compressed text chunks are opened. Only a software name is unpacked, and reading stops at the first usable one;
- text rules are built to run in linear time, so long runs of digits or spaces cannot stall a request;
- if Pillow is installed, Lumen uses it for the fingerprint only. Lumen does not install it. Keep it updated, since image decoders are a common target;
- if no words are supplied and Tesseract is installed, that program decodes the image and reads it. It is a separate process, started without a shell, with fixed arguments and only a few environment variables, so keys are not passed on. A request cannot choose the program or its options; the operator can, with `LUMEN_TESSERACT_PATH` and `LUMEN_OCR`;
- Tesseract gets the image only after the checks above, as an unnamed temporary file on standard input. It is stopped after 20 seconds or 4 MB of output, and at most two readings run at once, including the sorting of the words found. It is not sandboxed and has no memory limit of its own, so keep it and its image libraries updated;
- text read from an image is untrusted, like any article. It passes the same instruction and quote checks;
- no network or model calls are made. A supplied link, or an address visible in the image, is never opened;
- the original image is stored unchanged and may hold location or device details. No API response returns the image or those details, except a software name;
- the size limit applies after the request has been read, so a public deployment also needs a request size limit in front of the API.

Challenges (`apps/api/app/challenges/`):

- challenges and decisions are insert-only, and each is referenced by hash from the ledger. The entry and its ledger event are written in one database transaction, so separate server processes cannot duplicate them or leave one without the other;
- a retry that repeats its `idempotency_key` cannot undo a newer decision. The key itself is not stored, only a hash that includes it;
- there is no authentication. Submitter and resolver labels are claims, and anyone who can reach the API can file or resolve a challenge;
- submitted text is untrusted and returned as written, so any page that shows it must escape it;
- `GET /challenges` returns every entry at once. Add pagination before exposing it publicly;
- there is no rate limit and no way to remove an entry. Add access control and moderation before exposing these routes publicly.

Stored data: original pages, screenshots, extracted text, and model outputs are kept in the local data directory, which git ignores.

The API has no authentication. Anyone who can reach it can make it fetch pages and spend model credits, so keep it bound to your own machine. `docker-compose.yml` publishes both ports on `127.0.0.1` only. The web app forwards `/api/*` to the API, so `npm run dev` and `npm run start` also listen on `127.0.0.1` only.

## Assets

Primary assets:

- source/evidence files;
- fixture data;
- audit ledgers;
- governance rules;
- scoring code and docs;
- generated analysis outputs;
- user-supplied local text for analysis.

## Threats

MVP threats include:

- tampering with audit logs;
- modifying fixtures to alter outputs;
- deleting or replacing evidence files;
- introducing hidden scoring rules;
- adding undisclosed network calls;
- leaking local user-supplied text;
- prompt or text injection affecting model-assisted claim extraction;
- a submitted URL being used to reach private or internal addresses;
- dependency compromise;
- interface wording that creates false legitimacy;
- malicious contributions that weaken limitation disclosures.

## MVP Controls

Required controls:

- deterministic local processing, with no paid APIs or LLM calls, on the controlled demo path;
- guarded fetching and recorded model calls on the real-article path;
- no telemetry;
- no secrets in repo;
- local audit-trace primitive;
- public governance docs;
- visible limitation disclosures;
- source/evidence immutability by convention;
- tests for audit-trace and demo-contract behavior;
- review of network dependencies before adding them.

## Audit Security

The MVP audit trace is a method-inspection primitive, not proof that an underlying claim is correct and not a tamper-proof security control.

Where hash-chain verification is used, it can detect inconsistent changes to event content or ordering. It cannot prevent an attacker with filesystem access from deleting, replacing, or regenerating local audit artifacts.

Future hardening may include signed releases, external timestamping, reproducible builds, and optional remote anchoring. These are deferred and must not be implied as implemented.

## Data Handling

MVP should avoid storing unnecessary user data. If user text is analyzed locally, outputs should disclose that analysis is local and deterministic.

No secrets, API keys, tokens, credentials, or private user data should be committed.

## Dependency Policy

Dependencies should be minimal and inspectable.

Before adding dependencies, reviewers should ask:

- Is this needed for the MVP?
- Does it introduce network behavior?
- Does it collect telemetry?
- Does it require credentials?
- Is the license compatible?
- Can the feature work deterministically without it?

## Reporting Security Issues

For MVP development, report security issues through the project issue tracker or maintainer channel once established. Include:

- affected file/component;
- reproduction steps;
- expected impact;
- whether secrets or user data are involved;
- suggested mitigation if known.

Do not publish active exploit details against deployed instances until maintainers have had a reasonable chance to respond. The current repository does not claim a hosted production deployment.
