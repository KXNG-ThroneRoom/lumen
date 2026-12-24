# Lumen Web

Next.js interface for Lumen. The home page is the controlled local demo, with a small v0.6 local/manual-only boundary note. The `/inspect` page works on real articles, pasted text and screenshots, and is described further down.

The home page is intentionally simple: a black-and-white tabbed claim story that helps a reader understand one controlled fixture dispute without pretending to decide reality. It uses local sample data only. v0.6 is local/manual only: any manual input is an assertion container, not a fact. It does not read live news, call paid APIs, call LLMs, produce final verdicts, or replace human judgment.

## Current public demo surface

The current public surface presents one fixture claim in four tabs:

- Story: shows the disagreement in sequence.
- Evidence: compares the news report, the official record, and source-independence warning.
- Why uncertain: explains why the answer remains contested.
- Audit: explains that local checks exist while keeping raw internal fingerprints and machine labels out of the main reader view.

Canonical public copy that should remain visible:

- Main claim: "When does the regulation start?"
- Explanation: "Two sources disagree. A news report says June 1. An official filing says July 1. Lumen marks this as contested instead of guessing."
- Boundary note: "Controlled local demo only. It accepts local/manual inputs as assertions, not facts. It does not read live news, declare truth, or replace human judgment."
- Small version note: "v0.6 local/manual only"
- Manual input affordance: "Manual input area" and "Local assertion container" copy that says staged text is not a verified fact and does not submit anywhere. The page should not echo arbitrary pasted text in the public summary.

Visual language:

- yellow / middle: contested or uncertain;
- blue / good: stronger support;
- red / bad: conflict or weaker/conflicting support.

## Legacy/internal component note

Older component files still exist under `src/components/` as legacy/internal honesty components and contract fixtures. They are useful for regression checks, but they are not the current public launch UX and should not be described as the primary public interface.

Do not promise public display of raw internal fingerprints, internal audit keys, source file names, underscore machine labels, or dense technical language in the simplified demo.

## Run

```bash
cd apps/web
npm install
npm run dev
```

Open the local Next.js URL printed by the dev server, usually `http://localhost:3000`.

## See the evidence behind a story

The `/inspect` page has one main flow. Add an article link, pasted text or a screenshot, press "Show me the evidence", and the page saves it, runs the analysis and shows the briefing.

The result opens with a short summary, and the rest unfolds from it:

- **At a glance** gives the number of claims, articles read and independent sources, then one line each for where reports differ, what others add, what is still open, history, and gaps in the search. Under a line it gives a few short examples in plain words: the claim that differs and the passage against it, a detail another outlet adds, or the main claim left open and the most common reasons. The gaps line names what was missing from the search. Each line links to its section. Fixed rules in `src/app/inspect/glance.ts` take all of this from the stored briefing. No model is called, and nothing rates the article as a whole.
- **Claims** are closed rows: number, status, sources for and against, and up to two lines of the claim. They keep the article's order. Five show at first, those that can be checked before others and then those closest to the headline, with any other where reports differ, may differ or give another count, and a button shows all.
- **A repeated open question shows once,** with the number of claims it applies to and their numbers.
- **Limits stay in reach.** The briefing's notice, the caution about confidence bands and the main cautions are always visible, also while a run is in progress. The full list of limits, the notes on the search, and each claim's reasons are one tap away. If the ledger check fails, the warning is the first thing on the page.
- **Light and dark** follow the device setting on this page. The home page is dark only.

| Part of the page | What it shows | API routes |
| --- | --- | --- |
| Input | Article link, pasted text, or a PNG, JPEG or WebP image up to 7 MB | `POST /ingest/url`, `/ingest/text`, `/ingest/screenshot` |
| In other reports, not found here | Up to six details from other reports, with exact quotes, links and the number of independent sources. Two are open, the rest unfold | `POST /documents/{id}/analyze`, `GET /documents/{id}/briefing` |
| History and context | Up to four topics, closed at first. Each opens to Wikipedia's own words, with history passages that bear on the story, the page link, license, last edit and a count of government sites among its links to outside sites. A warning about one country's sites is always visible. The words sent to Wikipedia unfold too | `POST /documents/{id}/analyze`, `GET /documents/{id}/briefing` |
| Claims and evidence | Closed rows that open to the exact quote, status, confidence band, passages for and against, reasons, what would change it, rule IDs and limits | `POST /documents/{id}/analyze`, `GET /documents/{id}/briefing` |
| Independent sources | The count, shown as "up to" a number when a note says it may be too high, then articles grouped by origin and notes on gaps, which unfold, the words sent out in each search, and a form to compare more links or text | `GET /documents/{id}/coverage` |
| What Lumen did | The recorded steps and the ledger check | `GET /documents/{id}`, `GET /ledger/verify` |
| Look closer | Where the item came from or image details, headline and wording analysis, and challenges | `/provenance`, `/framing`, `/challenges` |

- **Search is on by default.** Up to six words from the headline, or from a claim if there is no headline, go to GDELT and Google News, and GDELT also gets a range of dates around the article's. Lumen also reads public news feeds and matches them locally, sending those publishers no words. If the operator set `LUMEN_SEARCH_URL`, that server gets up to eight short searches made from the headline and separate claims, and may pass them on. Up to 10 of the articles found are opened. The page shows the exact words sent, and says so when no search service answered. For background, the names of up to six topics go to Wikipedia. The checkbox above the button stops all of these searches for the next analysis. Coverage and background already stored are still shown. If a search finds nothing, claims stay unchecked, and the page offers the form for adding other accounts.
- **Screenshots need no typing.** The API reads the words with a local Tesseract program. The page shows how they were read, what was left out and which words are doubtful, and lets the reader correct them and run again. If reading fails, it says why and offers a box for the words. After a reload, the image must be attached again to correct them.
- **Image size.** The API takes images up to 10 MB, but the Next.js forwarding step cuts a request off at 10 MB and an encoded image is a third larger, so the page stops at 7 MB.
- **Long runs.** Claims appear as soon as they are listed. If the local web server stops waiting for the API, the page follows the recorded steps until the briefing is stored.
- **Reopening.** The address keeps the document ID (`/inspect?document=doc-...`), so a reload shows the stored result without a new analysis. Anyone who can open this Lumen can open that link.
- **Wording analysis** is analysis, not fact, and never affects a claim. It uses fixed rules unless the reader also asks for the model.
- **Challenges** are permanent entries and do not change a result.
- **Recorded steps stay current.** After an analysis (failed ones included), a wording analysis or a challenge, the page re-reads the recorded steps and the ledger check, so new steps appear under "What Lumen did".

The page does not show the full article text, or save it in the browser. An analysis starts only when the reader presses a button. It sends the text to the model provider set on the API server (Anthropic by default) and may cost money. Set `LUMEN_LLM_PROVIDER=claude_cli` on the API to use a signed-in Claude Code instead.

1. Start the API from the repository root (port 8000):

   ```bash
   source .venv/bin/activate
   uvicorn app.main:app --app-dir apps/api --port 8000
   ```

2. In a second terminal, start the web app:

   ```bash
   cd apps/web
   npm run dev
   ```

3. Open `http://localhost:3000/inspect`.

The browser only calls same-origin `/api/*`; Next.js forwards those requests to `http://127.0.0.1:8000`. Set `LUMEN_API_URL` before `npm run dev` to point it somewhere else.

## Local verification

```bash
npm run verify:static
npm run typecheck
```

`npm run verify:static` checks that the simplified tabbed page still contains the controlled claim story, required tabs, the small v0.6 local/manual-only boundary, no retired interface wording in the page, backend fixture parity, and demo-doc wording that matches this public surface. For `/inspect` it checks that the summary, limits and warnings are still in place, that differing claims are listed first, and that the summary counts are right on a sample. Every claim status in the API's scoring rules must have a case there.
