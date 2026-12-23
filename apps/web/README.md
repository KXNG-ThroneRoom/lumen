# Lumen Web

Next.js interface for Lumen. The home page is the controlled local demo, with a small v0.6 local/manual-only boundary note. The `/inspect` page reads real articles and is described further down.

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

## Inspect a real article

The `/inspect` page takes a public news article link, asks the local Lumen API to fetch and read it, and shows the article details and every step Lumen recorded. It does not show the full article text; it links to the source instead. The Claims section lists claims a language model proposed, each with an exact quote from the article. No claim is checked against evidence yet.

Extracting claims sends the article text to the model provider set on the API server (Anthropic by default) and may cost money. Reading an article does not.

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

`npm run verify:static` checks that the simplified tabbed page still contains the controlled claim story, required tabs, the small v0.6 local/manual-only boundary, no retired interface wording in the page, backend fixture parity, and demo-doc wording that matches this public surface.
