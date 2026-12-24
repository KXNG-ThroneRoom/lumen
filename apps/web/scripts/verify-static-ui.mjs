import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import ts from 'typescript';

const root = process.cwd();
const requiredFiles = [
  'package.json',
  'src/app/page.tsx',
  'src/app/layout.tsx',
  'src/app/globals.css',
  'src/lib/api-contract.ts',
  'src/data/demo-response.json',
  'src/components/BriefingPanel.tsx',
  'src/components/ClaimMatrix.tsx',
  'src/components/EvidenceTrail.tsx',
  'src/components/NarrativeMap.tsx',
  'src/components/SourceSpread.tsx',
  'src/components/ContradictionBoard.tsx',
  'src/components/AuditTrail.tsx',
];

const requiredPhrases = [
  'When does the regulation start?',
  'Two sources disagree',
  'Lumen marks this as contested',
  'Story',
  'Evidence',
  'Why uncertain',
  'Audit',
  'No final verdict',
  'Controlled local demo only',
  'Methods over conclusions',
  'v0.6 local/manual only',
  'Manual input area',
  'Local assertion container',
  'not a verified fact',
  'does not submit',
];

const requiredImplementationSignals = [
  "'use client'",
  'useState<ViewId>',
  "useState<ViewId>('story')",
  'onClick={() => setActiveView(view.id)}',
  '<details>',
  '<summary>',
  'maxLength={1200}',
  'text stays hidden',
];

const demoDocFiles = [
  '../../docs/demo/README.md',
  '../../docs/demo/LOCAL_DEMO_WALKTHROUGH.md',
  'README.md',
];

const requiredDemoDocPhrases = [
  'simplified',
  'controlled local demo',
  'When does the regulation start?',
  'Two sources disagree',
  'Story',
  'Evidence',
  'Why uncertain',
  'Audit',
  'not the current public launch UX',
];

const requiredOwnedDemoDocPhrases = new Map([
  ['../../docs/demo/LOCAL_DEMO_WALKTHROUGH.md', ['v0.6 local/manual only', 'Manual input is an assertion container, not a fact']],
  ['README.md', ['v0.6 local/manual only', 'manual input is an assertion container, not a fact']],
]);

const retiredDashboardPhrases = [
  'public intelligence terminal',
  'Claim-level analysis scaffold',
  'Visible method chain',
  'Confidence method signal',
  'hash-chain',
  'source proximity',
  'provenance',
];

const publicDocRetiredPhrases = [
  'Static Next.js mock interface for the first Lumen scaffold',
  'public intelligence terminal',
  'seven-panel dashboard',
  'dense dashboard',
  'technical dashboard',
  'provenance-heavy',
  'raw audit identifiers',
  'raw hashes',
  'audit IDs',
  '.md evidence references',
  'provenance strings',
  '## Panels',
  'BriefingPanel:',
  'ClaimMatrix:',
  'EvidenceTrail:',
  'SourceSpread:',
  'NarrativeMap:',
  'ContradictionBoard:',
  'AuditTrail:',
  'hash-chain style transformation log',
];

const missing = requiredFiles.filter((file) => !existsSync(join(root, file)));
if (missing.length > 0) {
  throw new Error(`Missing UI scaffold files: ${missing.join(', ')}`);
}

const packageJson = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
const packageDescription = packageJson.description ?? '';
if (!packageDescription.includes('Controlled local Lumen demo UI')) {
  throw new Error('package.json description must describe the simplified controlled local demo UI');
}
for (const phrase of ['intelligence-dashboard', 'dashboard mock UI', 'narrative, contradiction, briefing, and audit panels']) {
  if (packageDescription.includes(phrase)) {
    throw new Error(`package.json still contains retired public-interface wording: ${phrase}`);
  }
}

const page = readFileSync(join(root, 'src/app/page.tsx'), 'utf8');
for (const phrase of requiredPhrases) {
  if (!page.includes(phrase)) {
    throw new Error(`page.tsx missing simplified UI phrase: ${phrase}`);
  }
}
for (const signal of requiredImplementationSignals) {
  if (!page.includes(signal)) {
    throw new Error(`page.tsx missing simplified UI implementation signal: ${signal}`);
  }
}
for (const phrase of retiredDashboardPhrases) {
  if (page.includes(phrase)) {
    throw new Error(`page.tsx still contains retired dashboard wording: ${phrase}`);
  }
}

for (const file of demoDocFiles) {
  const absolute = join(root, file);
  if (!existsSync(absolute)) {
    throw new Error(`missing simplified public demo doc: ${file}`);
  }
  const body = readFileSync(absolute, 'utf8');
  for (const phrase of requiredDemoDocPhrases) {
    if (!body.includes(phrase)) {
      throw new Error(`${file} missing simplified public demo phrase: ${phrase}`);
    }
  }
  for (const phrase of publicDocRetiredPhrases) {
    if (body.includes(phrase)) {
      throw new Error(`${file} still contains retired public-interface wording: ${phrase}`);
    }
  }

  for (const phrase of requiredOwnedDemoDocPhrases.get(file) ?? []) {
    if (!body.includes(phrase)) {
      throw new Error(`${file} missing v0.6 local/manual-only boundary phrase: ${phrase}`);
    }
  }
}

const styles = readFileSync(join(root, 'src/app/globals.css'), 'utf8');
for (const colorToken of ['--bg: #000000', '--text: #f7f7f7', '--good:', '--bad:', '--middle:', '.tone-good', '.tone-bad', '.tone-middle']) {
  if (!styles.includes(colorToken)) {
    throw new Error(`globals.css missing simplified color token: ${colorToken}`);
  }
}
for (const retiredStyle of ['--cyan', 'radial-gradient', 'ui-monospace']) {
  if (styles.includes(retiredStyle)) {
    throw new Error(`globals.css still contains retired terminal styling: ${retiredStyle}`);
  }
}

const contract = readFileSync(join(root, 'src/lib/api-contract.ts'), 'utf8');
for (const invariant of ['missing status', 'missing confidence reason', 'missing evidence reference', 'missing audit reference']) {
  if (!contract.includes(invariant)) {
    throw new Error(`api-contract.ts missing render invariant: ${invariant}`);
  }
}

const demo = JSON.parse(readFileSync(join(root, 'src/data/demo-response.json'), 'utf8'));

const VOLATILE_AUDIT_FIELDS = new Set([
  'audit_reference',
  'created_at',
  'event_hash',
  'generated_at',
  'genesis_event_hash',
  'input_hash',
  'latest_event_hash',
  'output_hash',
  'previous_event_hash',
  'timestamp',
]);

function normalizeBackendParity(value) {
  if (Array.isArray(value)) {
    return value.map(normalizeBackendParity);
  }
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value)
        .filter(([key]) => !VOLATILE_AUDIT_FIELDS.has(key))
        .map(([key, child]) => [key, normalizeBackendParity(child)]),
    );
  }
  return value;
}

function summarizeMismatch(left, right, path = '$') {
  if (typeof left !== typeof right) {
    return `${path}: type ${typeof left} !== ${typeof right}`;
  }
  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right)) {
      return `${path}: array/non-array mismatch`;
    }
    if (left.length !== right.length) {
      return `${path}: array length ${left.length} !== ${right.length}`;
    }
    for (let index = 0; index < left.length; index += 1) {
      const mismatch = summarizeMismatch(left[index], right[index], `${path}[${index}]`);
      if (mismatch) return mismatch;
    }
    return null;
  }
  if (left && right && typeof left === 'object') {
    const leftKeys = Object.keys(left).sort();
    const rightKeys = Object.keys(right).sort();
    if (leftKeys.join('\u0000') !== rightKeys.join('\u0000')) {
      return `${path}: keys ${leftKeys.join(',')} !== ${rightKeys.join(',')}`;
    }
    for (const key of leftKeys) {
      const mismatch = summarizeMismatch(left[key], right[key], `${path}.${key}`);
      if (mismatch) return mismatch;
    }
    return null;
  }
  if (left !== right) {
    return `${path}: ${JSON.stringify(left)} !== ${JSON.stringify(right)}`;
  }
  return null;
}

function loadBackendSampleIfAvailable() {
  try {
    const repoRoot = join(root, '..', '..');
    const pythonBin = existsSync(join(repoRoot, '.venv/bin/python')) ? join(repoRoot, '.venv/bin/python') : 'python3';
    const output = execFileSync(
      pythonBin,
      [
        '-c',
        [
          'import json',
          'from apps.api.app.main import build_sample_analysis',
          'print(json.dumps(build_sample_analysis().model_dump(mode="json"), sort_keys=True))',
        ].join('; '),
      ],
      { cwd: repoRoot, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
    );
    return JSON.parse(output);
  } catch (error) {
    throw new Error(`unable to load backend sample for fixture parity: ${error.message}`);
  }
}

const backendSample = loadBackendSampleIfAvailable();
const parityMismatch = summarizeMismatch(demo, backendSample);
if (parityMismatch) {
  throw new Error(`demo-response.json drifted from canonical backend /sample fixture: ${parityMismatch}`);
}

const requiredTopLevelFields = [
  'schema_version',
  'mode',
  'claims',
  'evidence',
  'sources',
  'source_graph',
  'contradictions',
  'briefing',
  'audit_trail',
  'audit_events',
  'audit_verification',
  'limitations',
  'limitations_ref',
];
for (const field of requiredTopLevelFields) {
  if (!(field in demo)) {
    throw new Error(`demo-response.json missing top-level backend contract field: ${field}`);
  }
}
if (!Array.isArray(demo.audit_trail) || demo.audit_trail.length === 0) {
  throw new Error('demo-response.json must include non-empty audit_trail');
}
if (!Array.isArray(demo.audit_events) || demo.audit_events.length === 0) {
  throw new Error('demo-response.json must include non-empty audit_events');
}
if (!demo.audit_verification || typeof demo.audit_verification.valid !== 'boolean' || !demo.audit_verification.latest_event_hash) {
  throw new Error('demo-response.json must include audit_verification valid state and latest_event_hash');
}
if (!Array.isArray(demo.claims) || demo.claims.length === 0) {
  throw new Error('demo-response.json must include claims');
}
for (const claim of demo.claims) {
  if (!claim.status || !claim.confidence_reason?.length || !claim.evidence_refs?.length || !claim.audit_reference || !claim.limitations_ref) {
    throw new Error(`demo claim ${claim.id ?? '<missing id>'} lacks status, confidence_reason, evidence_refs, audit_reference, or limitations_ref`);
  }
}
for (const evidence of demo.evidence ?? []) {
  if (!evidence.audit_reference || !evidence.limitations_ref) {
    throw new Error(`demo evidence ${evidence.id ?? '<missing id>'} lacks audit_reference or limitations_ref`);
  }
}
for (const contradiction of demo.contradictions ?? []) {
  if (!contradiction.status || !contradiction.contradiction_type || !contradiction.claim_ids?.length || !contradiction.limitations?.length) {
    throw new Error(`demo contradiction ${contradiction.id ?? '<missing id>'} lacks status, type, linked claims, or limitations`);
  }
}
if (!demo.source_graph?.sources?.length || typeof demo.source_graph.independent_evidence_streams !== 'number') {
  throw new Error('demo-response.json must include source_graph sources and independent_evidence_streams');
}
if (!demo.briefing?.audit_reference || !demo.briefing?.limitations_ref || !demo.briefing?.limitations?.length || !demo.limitations?.length || !demo.limitations_ref) {
  throw new Error('demo-response.json must include briefing audit_reference, briefing limitations_ref, response limitations_ref, and limitations');
}

const componentExpectations = new Map([
  ['src/components/BriefingPanel.tsx', ['Missing information', 'Limitations displayed with briefing', 'Audit reference']],
  ['src/components/ClaimMatrix.tsx', ['Claim audit ref', 'Limitations ref', 'Contradiction refs']],
  ['src/components/EvidenceTrail.tsx', ['Audit reference', 'Limitations']],
  ['src/components/SourceSpread.tsx', ['Source quantity is not source independence', 'Independent evidence streams']],
  ['src/components/NarrativeMap.tsx', ['Narrative analysis, not fact', 'roles are analysis']],
  ['src/components/ContradictionBoard.tsx', ['Contradictions expose', 'Type:', 'Linked claims']],
  ['src/components/AuditTrail.tsx', ['does not', 'prove the underlying claim']],
]);

for (const [file, phrases] of componentExpectations) {
  const body = readFileSync(join(root, file), 'utf8');
  for (const phrase of phrases) {
    if (!body.includes(phrase)) {
      throw new Error(`${file} missing required UI invariant phrase: ${phrase}`);
    }
  }
}

const components = requiredFiles.filter((file) => file.startsWith('src/components/'));
for (const file of components) {
  const body = readFileSync(join(root, file), 'utf8');
  const overclaimingFragments = ['truth score', 'verified as true', `verifies ${'reality'}`];
  if (overclaimingFragments.some((fragment) => body.includes(fragment))) {
    throw new Error(`${file} contains overclaiming language`);
  }
}

const inspectExpectations = new Map([
  [
    'src/app/inspect/GlanceSection.tsx',
    ['At a glance', 'Nothing here rates it as a whole.', '<p>{briefing.notice}</p>', 'A confidence band is not the chance that a claim is right.', 'briefing.limitations.map', 'model_assisted', 'Where reports differ', 'Still open', 'Gaps'],
  ],
  ['src/app/inspect/BriefingSection.tsx', ['CLAIMS_SHOWN', 'aria-expanded={showAll}', 'orderClaims(claims)', 'Show all ', '<Tally', '<LimitsNote', 'alwaysListed(claim)']],
  ['src/app/inspect/ClaimCard.tsx', ['<details', '<summary', 'Why this result', 'What would change this', 'not the chance that the claim is right']],
  ['src/app/inspect/InspectResultView.tsx', ['<GlanceSection', '!ledger.valid', 'it does not replace judgment', 'Unknown, unresolved, and contested are valid outcomes.']],
  ['src/app/inspect/SourcesSection.tsx', ['summary.warnings.map']],
]);

for (const [file, phrases] of inspectExpectations) {
  const body = readFileSync(join(root, file), 'utf8');
  for (const phrase of phrases) {
    if (!body.includes(phrase)) {
      throw new Error(`${file} missing required result-page phrase: ${phrase}`);
    }
  }
  for (const fragment of ['truth score', 'verified as true', 'fact-checked', 'debunked', 'trust score', 'overall score']) {
    if (body.toLowerCase().includes(fragment)) {
      throw new Error(`${file} contains verdict or article-score wording: ${fragment}`);
    }
  }
}

const glanceSource = readFileSync(join(root, 'src/app/inspect/glance.ts'), 'utf8');
const glanceModule = ts.transpileModule(glanceSource, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText;
const { byImportance, differences, groupQuestions, openSummary, orderClaims, searchGaps, shortened, shownFirst, summarize } = await import(`data:text/javascript;base64,${Buffer.from(glanceModule).toString('base64')}`);

function sampleClaim(status, overrides = {}) {
  return { status, supporting_quotes: [], contradicting_quotes: [], conflicting_quotes: [], ...overrides };
}

const glanceClaims = [
  sampleClaim('not_checkable', { verifiability: 'not_checkable_opinion' }),
  sampleClaim('unknown'),
  sampleClaim('plausible', { supporting_quotes: [{}] }),
  sampleClaim('unresolved', { disputed_quotes: [{}] }),
  sampleClaim('not_checkable', { verifiability: 'not_checkable_future', contradicting_quotes: [{}] }),
  sampleClaim('contested', { contradicting_quotes: [{}] }),
  sampleClaim('unresolved', { conflicting_quotes: [{}] }),
  sampleClaim('partly_contradicted', { partly_contradicting_quotes: [{ difference: 'part' }], other_count_note: 'n' }),
  sampleClaim('unresolved', { contradicting_quotes: [{ difference: 'unconfirmed' }] }),
  sampleClaim('other_count', { other_count_note: 'Other reports give a higher count: at least 9.', other_count_quotes: [{}] }),
];
const glanceOrder = orderClaims(glanceClaims).map((item) => item.number).join(',');
if (glanceOrder !== '1,2,3,4,5,6,7,8,9,10') {
  throw new Error(`claims are not listed in the article's order: ${glanceOrder}`);
}
const alwaysShown = shownFirst(orderClaims(glanceClaims), 2).map((item) => item.number).join(',');
if (alwaysShown !== '2,3,5,6,7,8,9,10') {
  throw new Error(`claims where reports differ, or may differ, must show before the list is opened: ${alwaysShown}`);
}
const worded = [
  ['The mayor likes tulips.', 'checkable', 'unknown'],
  ['Oslo harbour ferry fares will rise again.', 'not_checkable_future', 'not_checkable'],
  ['The mayor spoke at noon.', 'checkable', 'unknown'],
  ['Harbour ferry fares rose 12% in Oslo.', 'checkable', 'unknown'],
  ['The ferry company carried fewer riders.', 'checkable', 'unknown'],
].map(([text, verifiability, status]) => sampleClaim(status, { text, verifiability }));
const numbers = (items) => items.map((item) => item.number).join(',');
const headline = 'Oslo\u2019s harbour ferry fares rise again';
const importanceChecks = [
  [numbers(byImportance(orderClaims(worded), headline)), '4,5,1,3,2'],
  [numbers(shownFirst(orderClaims(worded), 2, headline)), '4,5'],
  [numbers(shownFirst(orderClaims(worded), 2, '')), '1,3'],
  [numbers(shownFirst(orderClaims(worded), 9, headline)), '1,2,3,4,5'],
];
for (const [shown, expected] of importanceChecks) {
  if (shown !== expected) throw new Error(`the claims shown first are ${shown}, not ${expected}`);
}

const repeated = groupQuestions([
  'Claim 1: nothing was found. Where could it be checked?',
  'Claim 2: the source is not named. How would they know?',
  'Claim 3: nothing was found. Where could it be checked?',
  'Claims 4, 5 and 6: what do other sources say?',
  'Claim 7: nothing was found. Where could it be checked?',
  'A question with no claim number?',
]);
const groupedMismatch = summarizeMismatch(repeated, [
  { ask: 'nothing was found. Where could it be checked?', claims: [1, 3, 7] },
  { ask: 'the source is not named. How would they know?', claims: [2] },
  { ask: 'what do other sources say?', claims: [4, 5, 6] },
  { ask: 'A question with no claim number?', claims: [] },
]);
if (groupedMismatch) {
  throw new Error(`repeated open questions are not grouped without loss: ${groupedMismatch}`);
}

const told = differences(
  [
    sampleClaim('unknown', { text: 'Nothing differs here.' }),
    sampleClaim('contested', { text: 'The mayor spoke at noon.', conflicting_quotes: [{ quote: 'At noon, and also at one.', document_id: 'doc-b' }] }),
    sampleClaim('contradicted', { text: 'Harbour ferry fares rose 12% in Oslo.', contradicting_quotes: [{ quote: 'Fares rose 8%.', document_id: 'doc-c' }] }),
  ],
  headline,
  5,
);
const differencesMismatch = summarizeMismatch(told, [
  { claim: 'Harbour ferry fares rose 12% in Oslo.', passage: 'Fares rose 8%.', documentId: 'doc-c', bothWays: false, sharedOrigin: false, forecast: false },
  { claim: 'The mayor spoke at noon.', passage: 'At noon, and also at one.', documentId: 'doc-b', bothWays: true, sharedOrigin: false, forecast: false },
]);
if (differencesMismatch) {
  throw new Error(`the summary does not say what differs: ${differencesMismatch}`);
}

const partly = differences(
  [
    sampleClaim('partly_contradicted', {
      text: 'The fire killed at least 4 and hurt 60.',
      partly_contradicting_quotes: [{ quote: 'It hurt 9.', document_id: 'doc-d', difference: 'part', difference_note: 'Differs on only part of the claim: 60 injured in the claim, 9 here. Gives more.' }],
      other_count_note: 'Another report gives a higher count: at least 7 killed.',
    }),
    sampleClaim('other_count', { text: 'At least 4 died.', other_count_note: 'Other reports give a higher count: at least 7 killed.' }),
    sampleClaim('unresolved', { text: 'The mill was sold.', contradicting_quotes: [{ quote: 'The owner keeps the mill.', document_id: 'doc-e', difference: 'unconfirmed' }] }),
  ],
  '',
  5,
);
const partlyShown = partly.map((item) => `${item.documentId}|${item.possible ?? false}|${item.note ?? ''}`).join('\n');
if (
  partlyShown !==
  [
    'doc-d|false|Differs on only part of the claim: 60 injured in the claim, 9 here. Another report gives a higher count: at least 7 killed.',
    'null|false|Other reports give a higher count: at least 7 killed.',
    'doc-e|true|',
  ].join('\n')
) {
  throw new Error(`the summary must say how a passage differs: ${partlyShown}`);
}

const origins = differences(
  [
    sampleClaim('contested', {
      text: 'Fares rose.',
      contradicting_quotes: [{ quote: 'A copy says no.', document_id: 'doc-a', same_stream_as_article: true }],
      conflicting_quotes: [{ quote: 'Another says both.', document_id: 'doc-b', same_stream_as_article: false }],
    }),
    sampleClaim('contested', {
      text: 'Riders fell.',
      contradicting_quotes: [{ quote: 'A copy says they rose.', document_id: 'doc-a', same_stream_as_article: true }],
    }),
  ],
  '',
  5,
);
const originsShown = origins.map((item) => `${item.documentId}:${item.bothWays}:${item.sharedOrigin}`).join(' ');
if (originsShown !== 'doc-b:true:false doc-a:false:true') {
  throw new Error(`a passage that shares the article's origin must be passed over or named: ${originsShown}`);
}

const openMismatch = summarizeMismatch(
  openSummary(
    [sampleClaim('plausible', { text: 'Harbour ferry fares rose.' }), sampleClaim('unknown', { text: 'The ferry company carried fewer riders.' })],
    ['Claim 2: nothing was found. Where could it be checked?', 'Claim 3: nothing was found. Where?', 'Claim 4: nothing was found. Where?'],
    headline,
    1,
  ),
  { claim: 'The ferry company carried fewer riders.', reasons: [{ reason: 'nothing was found.', claims: 2 }] },
);
if (openMismatch) {
  throw new Error(`the summary does not say what is still open: ${openMismatch}`);
}

const gapChecks = [
  [
    searchGaps([
      'GDELT search failed: the service could not be reached. Coverage found this way is missing.',
      'Could not read https://a.example/1 (timeout): The site took too long to respond.',
      'Could not read https://a.example/2 (too_short): Only 5 words were found.',
      'Two articles share a passage but were kept as separate streams.',
    ]).join('; '),
    'a search service did not answer; 2 pages found could not be read',
  ],
  [searchGaps(['5 articles analyzed across 4 independent evidence streams.']).join('; '), ''],
  [
    searchGaps(['The search found no other report on this story that Lumen could open. Other coverage may exist.']).join('; '),
    'the search found no other report it could open',
  ],
  [shortened('One two three four five six', 14), 'One two three\u2026'],
  [shortened('Short.', 14), 'Short.'],
];
for (const [shown, expected] of gapChecks) {
  if (shown !== expected) throw new Error(`a reader would see "${shown}" instead of "${expected}"`);
}

const glance = summarize({
  scored_claims: glanceClaims,
  independence_summary: { total_articles: 3, independent_evidence_streams: 1, warnings: ['a', 'b'] },
  unresolved_questions: ['q'],
  unmentioned_details: { details: [{}, {}], details_not_listed: 5 },
});
const glanceExpected = {
  claims: 10,
  articles: 3,
  independentSources: 1,
  sourcesMayBeTooHigh: false,
  compared: true,
  onlySharedOrigin: true,
  differing: 3,
  possiblyDiffering: 1,
  otherCounts: 1,
  forecastsMayDiffer: 1,
  checkersDisagree: 1,
  openByStatus: [
    { status: 'contested', count: 1 },
    { status: 'partly_contradicted', count: 1 },
    { status: 'other_count', count: 1 },
    { status: 'unresolved', count: 3 },
    { status: 'unknown', count: 1 },
  ],
  notCheckable: 2,
  openQuestions: 1,
  detailsListed: 2,
  detailsNotListed: 5,
  nothingOpen: false,
  searchNotes: 2,
};
const glanceMismatch = summarizeMismatch(glance, glanceExpected);
if (glanceMismatch) {
  throw new Error(`summary counts drifted from the briefing: ${glanceMismatch}`);
}

const glanceNoteSource = readFileSync(join(root, 'src/app/inspect/GlanceSection.tsx'), 'utf8');
if (glanceNoteSource.indexOf('{briefing.notice}') > glanceNoteSource.indexOf('<details>')) {
  throw new Error('the briefing notice must stay visible above the closed list of limits');
}

const statusGroups = new Map([
  ['unchecked', 'open'],
  ['unknown', 'open'],
  ['other_count', 'open'],
  ['partly_contradicted', 'open'],
  ['partly_supported', 'open'],
  ['unresolved', 'open'],
  ['contradicted', 'open'],
  ['contested', 'open'],
  ['plausible', 'supported'],
  ['probable', 'supported'],
  ['strongly_corroborated', 'supported'],
  ['not_checkable', 'not_checkable'],
  ['status_added_later', 'open'],
]);
const scoringSource = readFileSync(join(root, '../api/app/scoring_v3.py'), 'utf8');
const apiStatuses = [...(/ScoredStatus = Literal\[([^\]]*)\]/.exec(scoringSource)?.[1] ?? '').matchAll(/"([a-z_]+)"/g)].map((match) => match[1]);
const formatSource = readFileSync(join(root, 'src/app/inspect/format.ts'), 'utf8');
if (apiStatuses.length === 0) {
  throw new Error('could not read the claim statuses from scoring_v3.py');
}
for (const status of apiStatuses) {
  if (!statusGroups.has(status) || !formatSource.includes(`  ${status}: { label:`)) {
    throw new Error(`the result page does not handle the API claim status: ${status}`);
  }
}

const formatModule = ts.transpileModule(formatSource, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText;
const { claimStatus, joinReason, ruleTopic, sourceCount, withoutRuleCodes } = await import(
  `data:text/javascript;base64,${Buffer.from(formatModule).toString('base64')}`
);
if (new Set(apiStatuses.map((status) => claimStatus(status).label)).size !== apiStatuses.length) {
  throw new Error('two claim statuses share one label, so a reader cannot tell them apart');
}
const plainWordings = [
  [
    joinReason('near_duplicate: doc-a repeats text found in doc-b (containment 0.85, Jaccard 0.66).'),
    'doc-a has nearly the same text as doc-b.',
  ],
  [
    joinReason('some_later_kind: doc-a repeats text found in doc-b (containment 0.85, Jaccard 0.66).'),
    'doc-a repeats text from doc-b.',
  ],
  [joinReason('same_publisher: doc-a, doc-b are linked by the publisher a.com.'), 'doc-a, doc-b are linked by the publisher a.com.'],
  [withoutRuleCodes('counted under R3_CONTRADICTION'), 'counted under contradiction'],
  [withoutRuleCodes('R3_ADDED_LATER: point capped at 0.50'), 'another rule: point capped at 0.50'],
  [ruleTopic('contradiction'), 'Contradiction'],
  [sourceCount(4, true), 'up to 4'],
  [sourceCount(4, false), '4'],
  [sourceCount(1, true), '1'],
];
for (const [shown, expected] of plainWordings) {
  if (shown !== expected) throw new Error(`a reader would see "${shown}" instead of "${expected}"`);
}
const ruleCodes = [...new Set(scoringSource.match(/\bR3_[A-Z_]+/g) ?? [])];
if (ruleCodes.length === 0 || ruleCodes.some((code) => withoutRuleCodes(`${code}: point capped`).includes('R3_'))) {
  throw new Error('a rule code from scoring_v3.py reaches the reader');
}
const resultPageSources = Object.fromEntries(
  ['GlanceSection', 'BriefingSection', 'ClaimCard', 'SourcesSection', 'UnmentionedSection'].map((name) => [
    name,
    readFileSync(join(root, `src/app/inspect/${name}.tsx`), 'utf8'),
  ]),
);
const wordingChecks = [
  ['SourcesSection', 'named(joinReason(reason))', true],
  ['ClaimCard', 'withoutRuleCodes(chip.effect)', true],
  ['ClaimCard', 'withoutRuleCodes(cap)', true],
  ['ClaimCard', '{chip.label} <code', false],
  ['ClaimCard', 'No passage supports the whole claim, but', true],
  ['ClaimCard', 'Supports part of the claim, not counted as For', true],
  ['ClaimCard', 'Differs on part of the claim, not counted against all of it', true],
  ['ClaimCard', 'Gives another count, not counted for or against', true],
  ['ClaimCard', 'possibly against', true],
  ['GlanceSection', "countOf(glance.openQuestions, 'open question', 'open questions')", true],
  ['BriefingSection', "countOf(questions.length, 'open question', 'open questions')", true],
  ['GlanceSection', "countOf(glance.detailsListed, 'detail', 'details')", true],
  ['UnmentionedSection', 'Not in this article: ', true],
  ['GlanceSection', 'sourceCount(glance.independentSources, glance.sourcesMayBeTooHigh)', true],
  ['SourcesSection', 'summary.streams_may_be_too_high', true],
];
for (const [name, fragment, wanted] of wordingChecks) {
  if (resultPageSources[name].includes(fragment) !== wanted) {
    throw new Error(`${name}.tsx ${wanted ? 'is missing' : 'still shows'}: ${fragment}`);
  }
}

function summarizeOne(status, questions = []) {
  return summarize({
    scored_claims: [sampleClaim(status)],
    independence_summary: { total_articles: 2, independent_evidence_streams: 2, warnings: [] },
    unresolved_questions: questions,
  });
}

for (const [status, group] of statusGroups) {
  const single = summarizeOne(status);
  const open = single.openByStatus.map((item) => `${item.status}:${item.count}`).join(',');
  if (
    open !== (group === 'open' ? `${status}:1` : '') ||
    single.notCheckable !== (group === 'not_checkable' ? 1 : 0) ||
    single.nothingOpen !== (group === 'supported')
  ) {
    throw new Error(`the summary miscounts what is still open for a claim that is ${status}`);
  }
}
if (summarizeOne('plausible', ['q']).nothingOpen) {
  throw new Error('the summary must not say nothing is open while open questions are listed');
}

console.log(`Static UI scaffold verified: ${requiredFiles.length} files, ${components.length} support components, simplified tabbed demo.`);
