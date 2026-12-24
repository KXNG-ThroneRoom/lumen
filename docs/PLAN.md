# Lumen MVP Plan

Status: canonical. Adopted 2026-12-09. This file replaces the v0.x scope documents and the earlier roadmap, which now live in `docs/archive/`.

Doctrine, unchanged: methods over conclusions. More informed humans, not a new oracle.

---

## 1. Goal

Give ordinary people the information hygiene normally available to analysts and heads of state, for free, on their phone.

**In:** a news article, supplied as any of

- a URL;
- the phone's Share action;
- a screenshot;
- pasted text.

**Out, within a few minutes:**

- the atomic claims the article makes, each tied to an exact quote;
- evidence for and against each claim;
- which sources are actually independent of each other;
- a confidence level in plain words, with the reasons shown;
- an audit trail anyone can verify.

**Never:** a true/false verdict, an article-level truth label, or a score without visible reasons.

### Owner's requirements

Set by the owner on 2026-12-24. They apply to every phase.

- **All available related coverage.** Search for each claim, not only the headline, and compare the article with everything relevant that can be read.
- **Wire services heavily favored.** Look for Reuters, AP and AFP first. This affects what is searched, read and shown first, never points in the score.
- **History and context (later phase).** Show the record of the people and the background of the issues an article covers. Use very good, credible sources, and never rely mainly on sources from a country or party involved in the claim.
- **Short first, details on request.** Open with a brief summary the reader can take in quickly and expand for more. Never a wall of text.
- **Fast.** Keep the wait short and measure it for each stage.
- **Cheap.** Make no unnecessary model calls and measure the cost per article.
- **Accessible.** Easy for an ordinary person, on a phone first.
- **Still no true/false verdicts.** Show where an article matches, differs from or leaves out what others report, and let the reader judge.

---

## 2. What Lumen owns, and what is commodity

Research on 2026-12-09 looked at existing products and open-source projects.

### Commodity (do not pitch this)

Claim decomposition, web retrieval and "evidence for/against" are widely available. Several open projects already do them. "AI fact-checker" as a pitch gets modest attention and the predictable objection: who decides which sources are credible?

### What nobody does well for the public

1. **Source independence.** Ten outlets reprinting one wire story are one evidence stream, not ten. No public-facing tool was found that collapses syndicated copy this way.
2. **Intelligence-style grading in plain words.** Source reliability grades and calibrated confidence language exist only in analyst tools, not in anything built for news readers.
3. **A tamper-evident audit trail.** None of the tools reviewed has one.

These three are the product. The pipeline around them is necessary plumbing.

### Projects to study

| Project | Why |
|---|---|
| Loki (OpenFactVerification, MIT) | Pipeline shape and prompts for decompose, check-worthiness, query, retrieve, verify. |
| FactHarbor (Swiss non-profit, open source) | Closest in spirit; inspectable evidence matrix. It issues verdicts, which Lumen does not. |
| X Community Notes (Apache-2.0) | Bridging algorithm, for any future human rating layer. |
| ach-workbench (MIT) | Confidence driven by source quality, diagnosticity and single-report sensitivity. |

### Failure modes to design around

- Models misrepresent sources. Every claim must quote exact source text.
- Many authoritative sites block bots, so evidence skews to what can be fetched. Say so in the output.
- Bias accusations. Publish the method, publish the rules, issue no verdicts.
- False authority. The interface must never read as an oracle.
- Funder dependence. Keep self-hosting and own-key paths first-class.

---

## 3. Alignment decisions

These reverse the drift that narrowed Lumen to a fixture-only demo.

### Allowed now

- **Network fetching** of public pages and public data sources.
- **Model help**, under four rules:
  1. Models propose; the deterministic rule engine decides confidence.
  2. Every model call is logged: prompt hash, model version, output hash.
  3. Every claim must quote exact text from its source, or it is rejected.
  4. No paid key is ever required to run Lumen.

### Fixed

- Free forever. Open source. No telemetry. No selling conclusions.
- No verdicts. Unknown, unresolved and contested remain valid outputs.
- Limitations are shown next to outputs, not hidden in a file.
- Non-deterministic steps are labeled as such.

### How it stays free

- A hosted backend with a **capped, maintainer-funded model budget**, so phone users need no key.
- An **own-key option** for anyone who wants no cap.
- **Self-hosting** with a local model for anyone who wants no dependence on the hosted service.

### Will not do

- Bypass paywalls. If a page cannot be fetched, the user shares or screenshots what they can already read.

### Deferred

- Outlet bias ratings (restrictive licenses, and it means owning bias calls).
- Image and video authenticity checks.
- User accounts.
- Full narrative framing analysis (stretch goal for launch, otherwise first follow-up).

---

## 4. Architecture

```
Input (URL / share / screenshot / paste)
  -> Fetch and extract text
  -> Raw evidence archive
  -> Claim extraction
  -> Related coverage search
  -> Source independence
  -> Support / contradiction detection
  -> Rule-based confidence scoring
  -> Audit ledger
  -> Briefing (API and app)
```

### 4.1 Stages and components

| Stage | Component | Needs a language model? |
|---|---|---|
| Fetch | `httpx` behind a URL safety guard | No |
| Extract text | `trafilatura` (Apache-2.0), plus structured metadata when the page provides it | No |
| Preserve | Wayback Machine snapshot request; raw text stored by content hash | No |
| Screenshot input | Text recognition; source marked "user supplied"; search for the published original | No |
| Claim extraction | Claimify-style steps (select, disambiguate, decompose) through Instructor into the existing Pydantic models; exact-quote check | Yes |
| Related coverage | GDELT DOC 2.0 and Google News RSS (both keyless) | No |
| History and context | English Wikipedia through its free API. A model proposes topics; code checks each one | Yes, for topic names only |
| Near-duplicate detection | `datasketch` MinHash over word shingles, plus a containment check for trimmed reprints | No |
| Wire detection | Bylines and datelines, combined with near-duplicate clusters | No |
| Ownership | Wikidata owner and parent-organisation properties (CC0) | No |
| Support / contradiction | DeBERTa-v3 NLI model (MIT), scored per evidence sentence | No |
| Second opinion | A second small checker; disagreement widens the confidence band | No |
| Confidence | The existing deterministic rule engine, extended | No |
| Audit | SQLite, append-only, SHA-256 hash chain | No |

Only one stage requires a language model. Everything else runs on free CPU hosting.

### 4.2 Fetch fallback order

1. Fetch the page directly.
2. If blocked and a self-hosted Firecrawl is configured, try that.
3. If still blocked or paywalled, ask the user to share or screenshot the page.
4. Regardless, search for other outlets' coverage from the headline.

### 4.3 URL safety guard

The server fetches user-supplied URLs, so it must:

- accept `http` and `https` only, on standard ports;
- resolve DNS itself, reject private, loopback, link-local and metadata addresses (IPv4 and IPv6), then connect to the address it checked;
- re-check on every redirect and cap the number of hops;
- cap response size, time and content type;
- honour `robots.txt` and send an honest user agent.

### 4.4 Claim extraction rules

- Each claim carries a verbatim source quote and character offsets.
- A claim whose quote is not an exact substring of the source is rejected.
- Attribution is preserved: "X said Y" stays a claim about what X said.
- Claim type (fact, opinion, prediction, quote and so on) is set in the same call, with a rule layer for quotes and future tense.
- Ambiguous sentences are flagged, not silently dropped.

### 4.5 Source independence

- Cluster related articles by near-duplicate text.
- One cluster is one evidence stream, however many outlets it spans.
- Mark the likely origin (wire service, press release, first publication) where it can be shown.
- Shared ownership is shown as context. It lowers independence; it does not prove coordination.

### 4.6 Confidence

- The existing caps stay: anonymous source, interested party, insufficient evidence, missing statistical context.
- Add source grading and calibrated confidence language in plain words.
- When the two checkers disagree, the band widens and the reason is shown.
- Contradictions are exposed, never auto-resolved.

### 4.7 Audit ledger

- SQLite in WAL mode, with triggers that reject updates and deletes.
- Each row hashes its content and the previous row's hash.
- Raw evidence is stored as content-addressed files, with the hash in the ledger.
- The head hash is published externally on a schedule.
- Described as tamper-evident, not tamper-proof.

### 4.8 Storage and legal posture

- Quote only the sentence that carries a claim. Attribute and link.
- Never display full article text.
- Offer takedown.

---

## 5. Models

### 5.1 Three ways to run

| Mode | Who it is for | Cost to the user |
|---|---|---|
| Hosted default | Phone users with no key | None |
| Own key | Anyone who wants no cap | Their own provider bill |
| Local model (Ollama) | Self-hosters | None |

### 5.2 Hosted default

- Runs on the maintainer's Anthropic account for now.
- The key lives only in the host's secret store. It is never committed, logged or sent to the client.
- **Per-person daily cap.**
- **Per-article caching:** each article is analyzed once and the result is shared with everyone who asks after.
- A hard monthly ceiling. When it is reached, the app says so and offers the own-key path.

### 5.3 Own key and the model picker

- The user's key stays on their device and is sent only with their own requests.
- A picker lists the models Lumen has tested.
- Each model family has its own versioned prompt.
- Untested models run the default prompt and are labeled **untested** in the output.

### 5.4 Prompt registry

- Prompts are files in the repo, versioned, keyed by model family.
- The eval harness scores every model-and-prompt pair.
- The results table is published.
- The prompt version and hash are recorded in the audit trail for every call.
- Launch target: three or four tested models.

### 5.5 Reproducibility

- Temperature zero and a fixed seed where the provider supports it.
- Model calls are cached on prompt hash, input hash and model version, so a replay is exact.
- Outputs from a model are labeled non-deterministic in the audit trail.

---

## 6. Apps

### 6.1 Launch

A mobile-first web app that installs to the home screen. It needs no store review and works on iPhone and Android.

Screens:

- **Input:** URL, paste, screenshot upload.
- **Briefing:** short summary, confidence, what remains unresolved.
- **Claims:** each claim with its quote, type, status and reasons.
- **Evidence:** for and against, grouped by independent stream.
- **Sources:** who is repeating whom.
- **Audit:** the chain, verifiable.

### 6.2 Fast follow

Native iOS and Android apps sharing the web app's code, adding Share integration and on-device screenshot reading.

### 6.3 Languages

Python for the backend, TypeScript for the apps.

- The slow parts are network fetches and model calls, not computation. Research found no evidence that a Rust or Go rewrite helps a pipeline like this.
- Python has the needed libraries ready-made.
- The existing tested code is Python.
- Reliability comes from strict typing, tests, and the rule engine staying in charge of scoring.

Revisit only if profiling shows a real hot spot.

---

## 7. Evals and honesty

No component is above roughly 80% on hard public benchmarks. Lumen says so.

- **Per-stage error rates are published**, not one headline number.
- Claim extraction is measured on entailment, coverage and decontextualization.
- Support/contradiction is measured against labeled datasets.
- The app links to the current numbers.

| Dataset | Use | Redistribution |
|---|---|---|
| FEVER | CI | Allowed (share-alike) |
| WiCE | CI | Allowed (share-alike) |
| AVeriTeC | Run locally | Not redistributed (non-commercial) |
| LLM-AggreFact | Run locally | Not redistributed (no-derivatives) |

The existing 13 golden cases stay as regression tests for the rule engine.

---

## 8. Schedule

**Sprint principle:** core product behaviours at the highest level first; complexity and features after. When a day runs short, cut an add-on, never quality on the core.

**Core (must be excellent before anything else is added):** a URL goes in; out come claims that quote the source exactly, evidence for and against, source independence, confidence with reasons, and a verifiable audit trail, on one hosted model with one prompt, with measured error rates.

**Add-ons (only after the core is measured and good), in order:** pasted text and screenshots, own-key option, model picker and per-model prompts, daily caps and budget display, installable-app polish, local model support.

| Day | Deliverable |
|---|---|
| 0 | Alignment: this plan, constitution amendment, archive of old scope docs, CI |
| 1 | Real article in: URL guard, fetch, extraction, storage, persistent audit ledger |
| 2 | Claim extraction, prompt registry, eval harness, measured cost per article |
| 3 | Related coverage, independence clustering, support/contradiction detection |
| 4 | Scoring and briefing; mobile-first app wired to the API end to end |
| 5 | Published error rates, hosted deployment with caps, install docs, launch |

The launch bar: it works on real articles and publishes honest numbers. Polish slips before that bar does.

### Fast follow

- Native iOS and Android apps.
- Narrative framing analysis, labeled as analysis.
- More tested models in the picker.
- Fact-check and primary-source lookups (ClaimReview, Federal Register, EDGAR, Congress.gov, CourtListener).
- External publication of the audit head hash.

---

## 9. How we work

- **Claude orchestrates** and delegates to subagents, choosing the model by task complexity.
- **GPT does independent code audits.**
- Work lands on `main`, per the owner's choice.
- **One plan file (this one) and one changelog.** No per-phase scope documents, checklists or reports.
- Every change keeps `scripts/verify_lumen.sh` passing.
- Nothing is deleted; superseded documents move to `docs/archive/`.

---

## 10. Risks and open questions

| Risk | Handling |
|---|---|
| Local model quality for claim extraction is unmeasured | Measure on Day 2. If small models are poor, self-hosters are told plainly and pointed at the own-key path. |
| Cost per article is unknown | Measure on Day 2, then set the daily cap and monthly ceiling from the result. |
| Many news sites block automated fetching | Share and screenshot fallback; state coverage gaps in the output. |
| Free hosted inference tiers are too thin for a shared service | Not relied on. Reported limits for Groq and Gemini free tiers are far below what a public app needs. |
| Five days is tight | Hold the launch bar; cut polish and stretch goals first. |
| Screenshot input has no provenance | Label as user supplied; try to locate the published original. |

### Research items not yet verified

- GDELT and Google News RSS terms and reliability under load.
- Google Fact Check Tools quota.
- CPU speed of the NLI models.
- Licenses of some candidate second checkers.
- What has worked on X for comparable open-source launches.

Each is verified when the component that depends on it is built.
