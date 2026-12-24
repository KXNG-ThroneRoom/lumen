# Epistemic infrastructure: research and how Lumen maps to it

This document distills the research Lumen's design draws on and checks each architectural choice against the code in `apps/api/app/`. It is not a claim about accuracy: no error rate here describes Lumen on real news. For limits of the running system, see [LIMITATIONS.md](../../LIMITATIONS.md).

**Research basis.** Primary pages, specifications and papers were read on 2026-12-23. Papers were checked against their arXiv or ACL pages, mostly at abstract level. See [Caveats](#caveats-on-the-research) before citing anything.

**Status words.** *Built*: the code does it. *Partly*: a narrower or rule-based version exists. *Not built*: the research recommends or describes it and Lumen does not do it. Paths are relative to `apps/api/app/`. The mapping covers the real-article pipeline, not the fixture-backed demo (`scoring.py`, `source_graph.py`, `contradiction.py`).

## Design position

The research points to showing verifiable structure (claim, quote, provenance, source streams, disagreement, what is missing) in place of an outlet rating or a verdict. Lumen follows this: a model may propose, code accepts or rejects, and every accepted item carries a quote. A quote check shows that words exist in a document. It does not show that they were read correctly or that they are true.

## Claim extraction

| Research | What it says | Lumen | Status |
|---|---|---|---|
| Claimify, https://arxiv.org/abs/2502.10855 | Select, disambiguate, then decompose; drop what cannot be disambiguated with confidence | The prompt asks for select, clarify, split in one model call. Unclear claims are kept with an `ambiguity_note`, not dropped | Partly |
| FActScore, https://arxiv.org/abs/2305.14251 | Score atomic facts, each verifiable alone | Prompt asks for one proposition per claim. Code enforces one sentence and a word cap on the quote, not atomicity | Partly |
| VeriScore, https://arxiv.org/abs/2406.19276 | Extract only verifiable claims; leave out opinions | Opinions are kept and labelled so readers see they were not treated as fact. `verifiability` has five values (`claims/signals.py`) | Built, differently |
| SAFE, https://arxiv.org/abs/2403.18802, code https://github.com/google-deepmind/long-form-factuality | Decompose, then search and reason over several steps | No per-claim search or multi-step verification agent | Not built |
| DnDScore, https://arxiv.org/abs/2412.13175 | Decontextualizing a subclaim can add facts; keep added context apart from the claim | Restatements using names, numbers or acronyms absent from the article are rejected (`claims/grounding.py`). The `decontextualized_context` field is never filled | Partly |
| CheckThat! check-worthiness, https://arxiv.org/abs/1808.05542, https://nlp.unibo.it/publication/barron-etal-20240-overview, https://ceur-ws.org/Vol-3740/paper-24.pdf | Rank claims by whether they merit checking | No priority score and no cap on claim volume | Not built |

Deterministic gates in `claims/extract.py`: the quote must be found in the article (`claims/matching.py`, forgiving typography only), offsets are computed by code, and reported speech restated as bare fact is rejected. Rejected proposals are kept and counted. Hedge-free restatements and real names attached to the wrong action can still pass.

The research suggests a wider kind taxonomy (unattributed report, rhetorical question, definitional claim). Lumen has five kinds plus a separate `attributed` flag: **not built**.

## Source independence and coverage

| Choice in the literature | Lumen | Status |
|---|---|---|
| Near-duplicate detection by shingles, SimHash or MinHash | Exact 5-word shingle Jaccard, containment and longest shared run (`coverage/similarity.py`). A MinHash function exists but grouping does not use it. No SimHash | Built (shingles) |
| Count origins, not articles: wire credits, syndication notices, shared bylines, cite chains, one social post behind many articles | `coverage/origin.py` and `coverage/social.py` group these, with a quoted or named reason per link | Built, English rules, fixed lists |
| Claim clustering by embeddings, with model-proposed same, refines or contradicts edges | Claims are matched to passages by shared words | Not built |
| Coverage matrix and omission signals | `coverage/matrix.py` reports that a claim in this article is not present in other streams. It does not list claims other accounts report that this article lacks | Partly |
| Primary-source distance | `evidence/proximity.py` infers a source type from address, credit and wording, with a fixed hop number per type. It is not measured along a citation graph | Partly |

"Independent" means no dependency was found. Paraphrase, translation, shared ownership, coordination and a common unnamed source are not detected.

## Evidence stance and contradiction

| Research | What it says | Lumen | Status |
|---|---|---|---|
| Local NLI model (for example a DeBERTa-v3 checkpoint trained on MNLI, FEVER and ANLI) | Propose entailed, contradicted or neutral per pair; never let the score set confidence | No NLI model, local or remote. The second checker is a fixed rule set over names, actions, figures, dates and negation (`evidence/deterministic_checker.py`) | Not built |
| AVeriTeC, https://arxiv.org/abs/2305.13117 | Real claims with web evidence; "conflicting" is a real outcome; reported inter-annotator κ=0.619 on verdicts | Stances are `supported`, `contradicted`, `conflicting`, `insufficient`. The label scheme is borrowed; the data is not used | Built (labels only) |
| Span-grounded stance (research design) | Require a verbatim evidence span per edge | An edge needs a quote found in the document; others are rejected and counted (`evidence/check.py`) | Built |
| Checker disagreement (research design) | Disagreement should widen uncertainty | The claim is shown as `conflicting` on opposed readings, and the band is capped and widened | Built |
| Retrieval (research design) | Query generation and evidence retrieval per claim | Compares only documents supplied by the user or found by the opt-in coverage search (GDELT and Google News) | Not built |
| Temporal leakage (AVeriTeC discipline) | Do not treat later evidence as available at the time | Publication dates are not compared between claim and evidence | Not built |
| FEVER, https://arxiv.org/abs/1803.05355; HoVer, https://arxiv.org/abs/2011.03088 | Stance and many-hop benchmarks | Neither is run | Not built |

With a model, only the closest few sentences per claim and document are shown to it. Without one, the rule checker works alone and there is no second opinion.

## Scoring and uncertainty

The research advises against a bare scalar: Ad Fontes separates bias from reliability, and NewsGuard publishes nine named criteria. Lumen's `scoring_v3.py` (`lumen.rules.v0.5`) returns a status, a band, and chips that each name a rule id, with reasons, caps and "what would change this". **Built.** The points, caps and widths are judgment calls, not calibrated, and the band is not a probability. Unnamed sourcing and a missing comparison base cap the point.

## Framing and rhetorical devices

| Research | Finding | Lumen |
|---|---|---|
| Fine-Grained Analysis of Propaganda (18 techniques), https://aclanthology.org/D19-1565.pdf | Fragment-level technique annotation | Device-level, span-level detections only |
| SemEval-2020 Task 11, https://arxiv.org/abs/2009.02696 | Span identification and technique classification | Each device needs a span located in the text |
| Prta, https://aclanthology.org/2020.acl-demos.32.pdf | Highlights techniques in articles | Closest prior art; Lumen adds no supervised classifier |
| SemEval-2023 Task 3, https://aclanthology.org/2023.semeval-1.317, https://propaganda.math.unipd.it/semeval2023task3 | 23 persuasion techniques in six families, plus genre and frames | The 23 technique IDs plus three structural ones (`rhetoric/types.py`). Genre and article-level frames: **not built**, to avoid bias labels |
| CheckThat! 2024 Task 3 overview (URL above) | Best English span-level system reported micro-F1 0.092 against a 0.009 baseline | Favour precision: span gate, required cue, fixed neutral templates, blocked intent words |

The fixed rules cover only a few of the techniques; the rest need a model. Code checks the quote, not whether the technique is named well. Neutral restatements pass rule checks on figures, names, order, negation and vocabulary; an NLI equivalence check is **not built**. `rhetoric/headline_gap.py` compares headline and body by rules. Framing never changes claim status or bands. No labelled framing set exists, and licences of the public datasets must be checked before any use.

## Screenshots and provenance

| Recommendation | Lumen | Status |
|---|---|---|
| Read file metadata and report signals with limitations | EXIF, XMP, software tag, dimensions, screen geometry, perceptual hash (`screenshots/provenance.py`) | Built |
| C2PA, https://c2pa.org/specifications/specifications/2.1/index.html: opt-in, lost on screenshot; absence is not evidence of manipulation | A C2PA marker is detected and the absence note is always attached. Signatures are not validated | Partly |
| OCR pass and a separate vision-model pass, cross-checked | Lumen compares readings the caller supplies and warns on divergence. It runs no OCR or vision model of its own | Partly |
| Accept a claim only if its quote appears in both readings | Claims use one text (OCR if given, else model); divergence warns but does not gate | Not built |
| Chart distortion checks (axis baseline, truncation, scale) | An image may be classed as a chart from its text; axes are not examined | Not built |
| Archive snapshot per capture: https://perma.cc/, https://web.archive.org/ | Receipts hold hashes, fetch time and URL, no snapshot link | Not built |
| Manual verification (reverse image, geolocation, chronology), https://www.bellingcat.com/resources/how-tos/ | None of these | Not built |

A visible handle is always labelled unverified, and screenshots are never counted as primary documents.

## Prior checks, contestability, audit, models

- **ClaimReview** (https://schema.org/ClaimReview, https://www.claimreviewproject.com/, https://developers.google.com/fact-check/tools/api) and **Full Fact** claim matching (https://fullfact.org/ai/). Lumen matches claims by word overlap against a local ClaimReview file the operator supplies and against earlier Lumen runs, and shows the publisher's wording verbatim as context (`evidence/claimreview.py`). Calling the Google API, sentence-vector matching and a check-worthiness classifier (https://idir.uta.edu/claimbuster/; see also https://factiverse.no): **not built**.
- **Right of reply** (NewsGuard practice; Wikipedia talk pages). `challenges/` keeps an append-only record of challenges and decisions tied to targets and rule versions. No accounts, so labels are self-described.
- **Audit.** `storage/store.py` keeps a hash-chained ledger. It is tamper-evident, not tamper-proof.
- **Open and local.** Providers in `llm/factory.py` include a local OpenAI-compatible endpoint, and calls are recorded for replay. The default provider is remote, and local model quality is unmeasured.

## Comparable systems

| System | Primary source | Takeaway for Lumen |
|---|---|---|
| Ground News | https://ground.news/rating-system, https://ground.news/about | Coverage comparison helps; averaged outlet ratings hide disagreement. No outlet ratings |
| AllSides | https://www.allsides.com/media-bias/media-bias-rating-methods, https://www.allsides.com/content/normal/about-allsides-editorial-reviews | Multi-method outlet panels are still judgment |
| Ad Fontes | https://adfontesmedia.com/how-ad-fontes-ranks-news-sources/ | Article-level axes; source weighting is proprietary |
| Verity | https://www.verity.news/faq, https://www.verity.news/about | Separate facts from narratives: Lumen keeps framing apart from claims |
| NewsGuard | https://www.newsguardtech.com/ratings/rating-process-criteria/, https://www.newsguardtech.com/solutions/newsguard/ | Named criteria explain a label; site scores draw political attack |
| Wikipedia NPOV | https://en.wikipedia.org/wiki/Wikipedia:Neutral_point_of_view | Attribute opinions in text; weigh proportionately |
| Community Notes | https://communitynotes.x.com/guide/en/under-the-hood/ranking-notes, https://github.com/twitter/communitynotes, https://arxiv.org/abs/2210.15723 | Cross-viewpoint bridging. Lumen has no voting or bridging: **not built** |
| Polis | https://www.demdis.sk/content/files/2022/11/Polis-manusript.pdf | Group-aware consensus is not factual support. **Not built** |

The research also proposed showing agreement across outlet clusters as a contestedness signal. Lumen shows divergence across independent streams but assigns no viewpoint clusters: **not built**.

## Failure modes

| Failure mode | Guard in code | What stays open |
|---|---|---|
| Source verdicts and hidden composite scores | No outlet rating; rules and chips are visible | Source types are inferred and affect points |
| Perceived partisanship (Meta ended third-party fact-checking: https://about.fb.com/news/2025/01/meta-more-speech-fewer-mistakes/, https://www.reuters.com/technology/meta-ends-third-party-fact-checking-program-adopts-x-like-community-notes-model-2025-01-07/; NewsGuard dispute: https://en.wikipedia.org/wiki/NewsGuard, https://csh.ac.at/news/newsguard-study-finds-no-bias-against-conservative-news-outlets/) | Statuses describe evidence state; party-swap tests | Swap tests cover chosen synthetic cases only |
| Mob or count-based consensus (https://arxiv.org/abs/2602.08970) | Copies count once; no user voting | Undetected copying inflates counts |
| Overconfident automation | `insufficient` and `conflicting` are first-class; wide bands | No measured false-certainty rate on real news |
| Invented or drifted quotes and restatements | Verbatim gate; name and number gate | Misreadings of a real quote |
| Instructions hidden in article text | Prompts mark text untrusted; output schema; a fixed-wording guard refuses embedded instructions; synthetic symmetry, masking and canary cases in `evals/symmetry/` | An injected sentence is in the source, so the quote gate alone does not stop it |
| OCR or model invention from screenshots | Divergence warning | No pixel comparison; both readings can share an error |
| Retrieval bias and absence of evidence | Limitations state only listed documents were read | Unfetchable and paywalled sources are missing |
| Non-English text | Limitations state rules are English | The page's declared language is stored but does not trigger abstention |

## Evaluation

Built: a small synthetic claim set labelled by one person (`evals/claims/`), a small synthetic evidence set with a party-swap gate and a reported false-certainty rate (`evals/evidence/`), and party-swap tests for extraction and framing. See those folders for criteria.

Not built: a labelled set of real articles with dev and holdout split by event; calibration measures (ECE, Brier) and selective risk-coverage; a paired significance test for the asymmetry index; labelled evaluation for independence or framing; published error rates for real news.

## Caveats on the research

- Claimify's stage names come from the abstract and secondary summaries. Read the PDF before citing internals or numbers.
- The research pass did not re-verify SAFE's human-agreement figure, so it is omitted here.
- Prta/Tanbih and PTC data and model licences differ. Confirm them before shipping any pretrained checkpoint.
- Product descriptions reflect vendors' own pages as of the research date and may change. Trade-offs attributed to them are partly the research pass's inference.
- Papers and pages were not all read in full. Treat design suggestions as hypotheses to test, not findings about Lumen.
