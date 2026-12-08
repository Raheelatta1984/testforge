/* Demo tab: the built-in sample app, public retail learning URLs and synthetic fixtures.
   The local fixtures are deterministic; the external URLs are optional learning targets.
   Loaded after index.html's API helpers. */

const TESTFORGE_LEARNING_SITES = Object.freeze([
  { category: 'Shopping', name: 'Amazon', url: 'https://www.amazon.com/' },
  { category: 'Shopping', name: 'eBay', url: 'https://www.ebay.com/' },
  { category: 'Grocery', name: 'Kroger', url: 'https://www.kroger.com/' },
  { category: 'Grocery', name: 'Instacart', url: 'https://www.instacart.com/' },
  { category: 'Fashion', name: 'Zara', url: 'https://www.zara.com/' },
  { category: 'Fashion', name: 'H&M', url: 'https://www.hm.com/' },
]);
window.TESTFORGE_LEARNING_SITES = TESTFORGE_LEARNING_SITES;
const DEMO_SITE_CATEGORIES = ['Shopping', 'Grocery', 'Fashion'];

const DEMO_PACK_BLURB = {
  commerce: 'Order quantity → line total. Negative row rejects a zero quantity.',
  banking: 'Transfer amount → remaining balance. Negative row trips insufficient funds.',
  insurance: 'Applicant age → quote. Negative row rejects an under-18 applicant.',
  hrms: 'Leave days → remaining balance. Negative row trips insufficient leave.',
  travel: 'Seats requested → booking total. Negative row runs out of seats.',
  oracle_web: 'Purchase order lookup inside nested iframes with an LOV dialog. Negative row finds no record.',
  sap_fiori: 'Sales order lookup with data-sap-ui-id locators, busy indicator and ARIA grid. Negative row finds no record.',
  jd_edwards: 'Fast-path P0411 → order/batch status in the grid. Negative row finds no record.',
  ms_dynamics_fo: 'Dynamics 365 F&O sales order confirmation. Negative row finds no record.',
  ms_dynamics_bc: 'Business Central sales order posting. Negative row finds no record.',
  odoo_erp: 'Many2one partner pick (wait-aware suggestion) → Draft to Confirmed. Negative row finds no record.',
  salesforce_crm: 'Lightning opportunity save with toast assertion. Negative row finds no record.',
};

function DemoStep({ index, title, children }) {
  return e('div', { className: 'bg-slate-900 border border-slate-800 rounded-2xl p-4 flex gap-3' },
    e('span', { className: 'shrink-0 w-6 h-6 rounded-full bg-indigo-600 text-white text-xs font-bold flex items-center justify-center' }, index),
    e('div', { className: 'space-y-2 min-w-0 flex-1' },
      e('p', { className: 'text-sm font-bold text-indigo-300' }, title),
      children));
}

function VoiceDemo() {
  const [text, setText] = useState('');
  const supported = !!(window.SpeechRecognition || window.webkitSpeechRecognition);
  return e('div', { className: 'bg-slate-900 border border-slate-800 rounded-2xl p-4 space-y-2' },
    e('h3', { className: 'text-sm font-bold text-indigo-300' }, '🎤 Voice input and text cleanup · local helpers'),
    e('p', { className: 'text-xs text-slate-400' },
      'The microphone button on this field runs your own browser\u2019s speech recognition — nothing is sent to a server and no paid AI is involved. The sparkle button then applies the deterministic local cleanup (collapse whitespace, capitalise, add a full stop) via /api/ai/rephrase. Tap 🎤, say a sentence, then press ✨.'),
    !supported && e('p', { role: 'alert', className: 'text-xs text-amber-300' },
      'This browser does not expose speech recognition (Chrome and Edge do), so the microphone will not work here. You can still type a sentence and try the cleanup button.'),
    e(AiInput, { value: text, onChange: ev => setText(ev.target.value), placeholder: 'Tap 🎤 and speak, or type here, then press ✨', isArea: true }),
    text && e('button', { type: 'button', className: 'key-btn', onClick: () => setText('') }, 'CLEAR'));
}

/* The ten QA agents shipped in this build, listed with what each one does,
   what to paste in, what it returns and the honest limits. Statuses describe
   the shipped rules engine and its tests (app/qa_agents/), never the roadmap. */
const QA_AGENT_MATRIX = [
  { n: 1, asked: 'Requirement Review Agent', askedFor: 'Missing acceptance criteria, edge cases and unclear requirements in user stories.',
    forge: 'Requirement Review', qaAgent: true, status: 'built',
    note: 'Vague terms, open questions, missing acceptance criteria, cost words without a number, sensitive behaviour without security rules, missing error and edge-case handling. Runs fully offline.' },
  { n: 2, asked: 'Test Case Generation Agent', askedFor: 'Positive, negative, boundary and integration scenarios from requirements.',
    forge: 'Test Case Generation', qaAgent: true, status: 'built',
    note: 'Positive, negative and boundary cases per criterion, with real boundary arithmetic (min-1 / min / max / max+1), a Jira-ready CSV and a Gherkin feature file. Integration cases appear only when the criteria describe them — there is no separate integration-case synthesis.' },
  { n: 3, asked: 'API Contract Agent', askedFor: 'Request validations, negative test cases and schema checks from API specifications.',
    forge: 'API Contract', qaAgent: true, status: 'built',
    note: 'OpenAPI 3 and Swagger 2 (JSON or YAML): missing security schemes, missing error responses, sensitive fields such as passwords in schemas, missing operationIds — plus drafted contract tests with unique IDs.' },
  { n: 4, asked: 'Automation Code Review Agent', askedFor: 'Hardcoded data, weak assertions, unstable locators, fixed waits and duplicate code.',
    forge: 'Automation Code Review', qaAgent: true, status: 'built',
    note: 'Unstable locators (absolute XPath, numeric indexes, nth-child, CSS-in-JS hashes), hard-coded sleeps, hard-coded URLs, credential literals and weak or missing assertions. Duplicate-code detection is not one of its rules.' },
  { n: 5, asked: 'Failure Analysis Agent', askedFor: 'Classify failures as application defects, automation issues, test data problems or environment failures.',
    forge: 'Failure Triage', qaAgent: true, status: 'built',
    note: 'Classifies each failure as product, automation, data or environment — with a confidence score, the signals behind the call, and whether the runner’s own retry bucket agreed. Works on a run or pasted errors.' },
  { n: 6, asked: 'Flaky Test Analysis Agent', askedFor: 'Frequently failing tests, failure patterns and potential root causes from run history.',
    forge: 'Flaky Test Analysis', qaAgent: true, status: 'built',
    note: 'Verdict (stable / flaky / intermittent / clustered / consistently failing), flip rate, timing ratio, the errors that repeat, time-of-day patterns, and likely causes with fixes.' },
  { n: 7, asked: 'Defect Drafting Agent', askedFor: 'Logs, screenshots and API responses converted into structured bug reports with clear reproduction steps.',
    forge: 'Defect Drafting', qaAgent: true, status: 'built',
    note: 'Failed run → defect draft: Markdown, Jira wiki markup and a Jira CSV row; severity from the reporter or inferred (HTTP 500 ⇒ critical); log excerpt with tokens and e-mail addresses scrubbed; evidence filenames attached.' },
  { n: 8, asked: 'Regression Test Selection Agent', askedFor: 'Changed code, affected modules and historical defects analysed to recommend relevant regression cases.',
    forge: 'Regression Selection', qaAgent: true, status: 'built',
    note: 'Changed files (and an optional diff) matched against each test’s name, start URL, tags and step labels — smoke / critical / p1 / always-tagged tests always run. Emits the POST /api/runs/batch payload. Defect history is not a ranking signal yet.' },
  { n: 9, asked: 'Test Execution Reporting Agent', askedFor: 'Execution results, defect status and testing progress combined into clear and concise QA reports.',
    forge: 'Test Execution Reporting', qaAgent: true, status: 'built',
    note: 'Combines execution results (latest run per test, pass rate, failures and flaky tests), defect status (open defects by severity, product-class failures) and testing progress (suite coverage) into one concise Markdown QA report. Run on a pasted window or on a stored project, where the library’s recording count is the progress denominator.' },
  { n: 10, asked: 'Release Quality Analysis Agent', askedFor: 'Test results, unresolved defects and known risks analysed to prepare release-readiness reports.',
    forge: 'Release Summary', qaAgent: true, status: 'built',
    note: 'GO / CONDITIONAL GO / NO-GO / INSUFFICIENT EVIDENCE from the latest run per test, known defects and open risks — with the reasons spelled out and a Markdown stakeholder report.' },
];

/* Capabilities TestForge ships in addition to the ten QA agents. */
const FORGE_EXTRA_GROUPS = [
  { group: 'Record & replay', items: [
    'Built-in browser recorder — live server-side Chromium, click-to-click, no plugin',
    'Deterministic replay with variables substituted at run time ({{user}})',
    'Per-step evidence: one low-quality JPEG per step, optional WebM video, trace.zip',
    'Compare view — step-by-step diff of any two runs; Artifacts gallery; per-run PDF report',
    'Recording editor — reorder, edit, compress repeated steps, accept or reject healed locators',
  ]},
  { group: 'Execution & scale', items: [
    'Execution plans — ordered recordings sharing one session (login → logout → …)',
    'Batch execution with retry buckets, transient-error escalation and queue hygiene',
    'Execution-speed control with a pacing model the timeouts scale against',
    'Multi-browser replay — Chromium, Firefox and WebKit',
    'Self-healing locators — role / label / text / test-id / CSS / XPath candidates, human review required',
  ]},
  { group: 'AI — optional, rules always first', items: [
    'Every QA agent’s rules engine works fully offline — nothing leaves this instance',
    'Optional AI insights via an Anthropic key or a local Ollama model (input stays on your network)',
    'AI import of existing Playwright / Selenium scripts, budgeted and validated step by step',
    'Voice input in the browser plus local deterministic text cleanup — no paid API involved',
  ]},
  { group: 'Integrations & CI/CD', items: [
    'Publish to GitHub from the app — git checkout or API mode, with a token-permission check',
    'tf CI runner, JUnit XML and JSON — GitHub Actions, Jenkins, GitLab and Azure DevOps',
    'MCP server — the QA agents plus read-only tools for Claude Code and other MCP clients',
    'Playwright / Selenium / Gherkin / Jenkins exports; in-app Azure DevOps deployment guide',
  ]},
  { group: 'Beyond the checklist', items: [
    'QA Intel — step catalogue, impact analysis (why was this test selected) and a black-box explorer with receipts',
    'Market position matrix — every Yes claim re-verified by an audit that fails CI when it goes stale',
    'ERP / CRM packs — Oracle, SAP Fiori, JD Edwards, Dynamics 365 F&O & BC, Odoo, Salesforce (deterministic fixtures)',
    'Windows desktop apps (WPF / WinForms / C++) and mobile incl. Zebra — simulator-first, live via agent bridge',
    'Visual regression baselines, accessibility checks (honest WCAG A/AA subset) and a CAPTCHA solver',
    'Encrypted variables at rest, master setup (region / time zone / language) and a hash-chained audit trail',
  ]},
];

function AgentComparisonChip({ text, tone }) {
  const tones = {
    good: 'bg-emerald-950 border-emerald-700 text-emerald-200',
    warn: 'bg-amber-950 border-amber-800 text-amber-200',
    neutral: 'bg-slate-800 border-slate-700 text-slate-200',
  };
  return e('span', { className: 'inline-block text-[10px] font-bold px-2 py-1 rounded border ' + (tones[tone] || tones.neutral) }, text);
}

function AgentComparisonCard({ setTab }) {
  const built = QA_AGENT_MATRIX.filter(row => row.status === 'built').length;
  return e('div', { className: 'bg-slate-900 border border-indigo-800 rounded-2xl p-4 space-y-3' },
    e('div', { className: 'space-y-2' },
      e('h3', { className: 'text-sm font-bold text-indigo-300' }, '📊 The ten QA agents — feature & capability matrix'),
      e('p', { className: 'text-xs text-slate-400' },
        'TestForge ships ten QA agents. This matrix lists, for each one, its input, what it returns and the honest limits — verified against this repository on 8 Dec 2026. Every agent runs on a deterministic rules engine with no network call; a run from a stored project adds testing progress from the library.'),
      e('div', { className: 'flex flex-wrap gap-2' },
        e(AgentComparisonChip, { text: `${built} of 10 built & available`, tone: 'good' }),
        e(AgentComparisonChip, { text: 'Rules engines run offline — no account or key needed', tone: 'neutral' }),
        e(AgentComparisonChip, { text: 'Stored project sources included', tone: 'neutral' }))),

    e('div', { className: 'overflow-x-auto border border-slate-800 rounded-lg' },
      e('table', { className: 'w-full text-[10px]' },
        e('thead', null,
          e('tr', { className: 'bg-slate-950 text-slate-400' },
            ['#', 'What the list asks for', 'In TestForge today', 'Status', 'What to expect'].map(h =>
              e('th', { key: h, scope: 'col', className: 'text-left p-2' }, h)))),
        e('tbody', null, QA_AGENT_MATRIX.map(row =>
          e('tr', { key: row.n, className: 'border-t border-slate-800 align-top' },
            e('td', { className: 'p-2 font-mono text-slate-500' }, row.n),
            e('td', { className: 'p-2' },
              e('div', { className: 'font-bold text-slate-200' }, row.asked),
              e('p', { className: 'text-slate-500' }, row.askedFor)),
            e('td', { className: 'p-2' },
              row.qaAgent
                ? e('button', { type: 'button', className: 'text-indigo-300 underline font-bold text-left',
                    title: 'Open the QA Agents tab', onClick: () => setTab('qa-agents') }, row.forge)
                : e('span', { className: 'text-slate-300' }, row.forge)),
            e('td', { className: 'p-2' },
              row.status === 'built'
                ? e(AgentComparisonChip, { text: '✅ BUILT & AVAILABLE', tone: 'good' })
                : e(AgentComparisonChip, { text: '⚠️ PARTIAL', tone: 'warn' })),
            e('td', { className: 'p-2 text-slate-300' }, row.note)))))),

    e('div', { className: 'space-y-2' },
      e('h4', { className: 'text-xs font-bold uppercase tracking-wide text-slate-300' },
        '＋ Bonus — already in TestForge, not in the list'),
      e('div', { className: 'grid grid-cols-1 md:grid-cols-2 gap-3' },
        FORGE_EXTRA_GROUPS.map(group =>
          e('section', { key: group.group, className: 'bg-slate-950 border border-slate-800 rounded-xl p-3 space-y-1' },
            e('h5', { className: 'text-[10px] font-bold uppercase tracking-wide text-indigo-300' }, group.group),
            group.items.map(item => e('p', { key: item, className: 'text-[10px] text-slate-300' }, '• ' + item)))))),

    e('p', { className: 'text-[10px] text-slate-500' },
      'Statuses reflect the shipped rules engine and its unit tests (see docs/qa-agent-hub.md). ERP/CRM packs and the desktop / mobile runners are deterministic local simulators and authenticated agent bridges, not vendor certifications, real handsets or live tenants; live use needs authorized access. Nothing here is a substitute for reviewing the code before relying on it.'),
    e('div', { className: 'flex flex-wrap gap-2' },
      e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('qa-agents') }, 'OPEN QA AGENTS TAB'),
      e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('market') }, 'OPEN MARKET POSITION TAB'),
      e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('intel') }, 'OPEN QA INTEL TAB')));
}

function DemoFrame({ src, title, height = 320 }) {
  const [nonce, setNonce] = useState(0);
  return e('div', { className: 'browser-shell' },
    e('div', { className: 'browser-bar' },
      e('span', { className: 'dot red' }), e('span', { className: 'dot yellow' }), e('span', { className: 'dot green' }),
      e('span', { className: 'browser-url' }, src),
      e('button', { type: 'button', className: 'key-btn', onClick: () => setNonce(nonce + 1) }, 'RELOAD')),
    // Same-origin page from this instance, so the browser renders it directly;
    // no screencast, no server-side browser and no run budget is consumed.
    e('iframe', { key: nonce, src, title, className: 'w-full bg-white', style: { height: `${height}px`, border: '0' } }));
}

function LearningSitesPanel({ onUse }) {
  return e('div', { className: 'grid grid-cols-1 md:grid-cols-3 gap-3' },
    DEMO_SITE_CATEGORIES.map(category => e('section', {
      key: category, className: 'bg-slate-950 border border-slate-800 rounded-xl p-3 space-y-2'
    },
      e('h4', { className: 'text-xs font-bold uppercase tracking-wide text-slate-300' }, category),
      TESTFORGE_LEARNING_SITES.filter(site => site.category === category).map(site =>
        e('div', { key: site.url, className: 'flex items-center justify-between gap-2 border-t border-slate-800 pt-2' },
          e('div', { className: 'min-w-0' },
            e('a', { href: site.url, target: '_blank', rel: 'noopener noreferrer',
              className: 'text-xs font-bold text-indigo-300 underline' }, site.name),
            e('p', { className: 'text-[10px] text-slate-500 break-all' }, site.url)),
          e('button', { type: 'button', className: 'key-btn shrink-0', onClick: () => onUse(site),
            title: `Use ${site.name} as the AI recording start URL` }, 'USE IN AI RECORDING'))))));
}

function DemoTab({ project, setActiveProject, setTab, liveWindow, onRun }) {
  const [projects, setProjects] = useState([]);
  const [recordings, setRecordings] = useState([]);
  const [packs, setPacks] = useState([]);
  const [pack, setPack] = useState('');
  const [packDetail, setPackDetail] = useState(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');

  const sample = projects.find(p => p.id === 'qa-sample-app')
    || projects.find(p => (p.base_url || '').endsWith('/demo.html'));
  const sampleActive = !!(project && sample && project.id === sample.id);

  const useLearningSite = (site) => {
    if (!project && !sample) {
      setNotice('Choose or create a project before starting a learning-site recording.');
      setTab('projects');
      return;
    }
    if (!project && sample) {
      setActiveProject(sample);
      try { localStorage.setItem('tf_project', JSON.stringify(sample)); } catch (_) {}
    }
    try { localStorage.setItem('tf_pending_recorder_url', site.url); } catch (_) {}
    setTab('record');
  };

  useEffect(() => {
    API.get('/api/projects?fast=true').then(list => setProjects(Array.isArray(list) ? list : []))
      .catch(err => setError(err.message));
    API.get('/api/imports/packs').then(list => setPacks(Array.isArray(list) ? list : [])).catch(() => {});
  }, []);

  useEffect(() => {
    if (!sample) { setRecordings([]); return; }
    API.get(`/api/projects/${sample.id}/recordings?fast=true`)
      .then(list => setRecordings(Array.isArray(list) ? list : [])).catch(() => setRecordings([]));
  }, [sample && sample.id]);

  const chooseSample = () => {
    if (!sample) return;
    setActiveProject(sample);
    localStorage.setItem('tf_project', JSON.stringify(sample));
    setNotice(`“${sample.name}” is now the active project.`);
  };

  // The sample project ships in library/, but an instance pointed at an empty
  // TF_LIBRARY_DIR will not have it. Creating it is an ordinary project save and
  // publishes like one, so it stays an explicit click rather than a side effect.
  const createSample = async () => {
    setBusy('project'); setError('');
    try {
      const created = await API.post('/api/projects', { name: 'TestForge Testing Tool', base_url: '/demo.html' });
      setProjects(prev => [created, ...prev.filter(p => p.id !== created.id)]);
      setActiveProject(created);
      localStorage.setItem('tf_project', JSON.stringify(created));
      setNotice(created.publish_message || `“${created.name}” created and selected.`);
    } catch (err) { setError(err.message); }
    finally { setBusy(''); }
  };

  const replay = async (recording) => {
    setBusy(recording.id); setError('');
    try {
      const result = await API.post('/api/runs', { target_id: recording.id, display_window: liveWindow !== false, execution_speed: window.TESTFORGE_SPEED_FACTOR || 1 });
      onRun(result.run_id);
    } catch (err) { setError(err.message); }
    finally { setBusy(''); }
  };

  const loadPack = async (slug) => {
    setPack(slug); setPackDetail(null); setError('');
    if (!slug) return;
    setBusy('pack');
    try { setPackDetail(await API.get('/api/imports/packs/' + slug)); }
    catch (err) { setError(err.message); }
    finally { setBusy(''); }
  };

  const dataset = (packDetail && packDetail.execution_plan && packDetail.execution_plan.dataset) || [];

  return e('div', { className: 'space-y-4' },
    e(GuideSection, { id: 'demo-intro', label: 'Demo tab · start here',
      action: 'Read this card, then work down steps 1–4. Nothing here touches a real system.' },
    e('div', { className: 'bg-slate-900 border border-indigo-800 rounded-2xl p-4 space-y-2' },
      e('h2', { className: 'font-bold text-lg text-indigo-300' }, '🧪 Demo · try TestForge without a real application'),
      e('p', { className: 'text-xs text-slate-400' },
        'The built-in pages are static files served by this instance. The optional store links farther down open real public sites only when you choose them; no site is contacted automatically. Never use real accounts, submit purchases or enter payment details. Use this tab to prove recording, replay and evidence with the local sample before you point TestForge at your own application.'),
      !sample && e('p', { role: 'alert', className: 'text-xs text-amber-300' },
        'No sample project found in this library. Create it below to follow the walkthrough.'))),

    error && e('p', { role: 'alert', className: 'text-sm text-red-300' }, error),
    notice && e('p', { role: 'status', className: 'text-sm text-emerald-300' }, notice),

    e(GuideSection, { id: 'demo-agents-comparison', label: 'The ten QA agents · feature & capability matrix',
      action: 'Skim the table — all ten are built and can be tried in the QA Agents tab.' },
    e(AgentComparisonCard, { setTab })),

    e(GuideSection, { id: 'demo-step1', label: 'Step 1 · pick the sample project',
      action: 'Press USE THE SAMPLE PROJECT — every other tab then works against it.' },
    e(DemoStep, { index: 1, title: 'Select the sample project' },
      e('p', { className: 'text-xs text-slate-400' },
        sample ? `“${sample.name}” points at the built-in page /demo.html and already holds the variable {{user}} = Ada.`
               : 'The sample project is missing from this library. Creating it saves and publishes exactly like any other project.'),
      sample
        ? e('button', { type: 'button', className: 'key-btn', onClick: chooseSample, disabled: sampleActive },
            sampleActive ? '✓ ACTIVE PROJECT' : 'USE THE SAMPLE PROJECT')
        : e('button', { type: 'button', className: 'key-btn', onClick: createSample, disabled: busy === 'project' },
            busy === 'project' ? 'CREATING…' : 'CREATE SAMPLE PROJECT'))),

    e(GuideSection, { id: 'demo-step2', label: 'Step 2 · replay a ready-made test',
      action: 'Press RUN on “Hello variable” to watch {{user}} get substituted at replay time.' },
    e(DemoStep, { index: 2, title: 'Replay a ready-made test' },
      e('p', { className: 'text-xs text-slate-400' },
        'These two recordings ship with the repository. “Hello literal” types a fixed name; “Hello variable” types {{user}}, so it shows how a variable is substituted at replay time. Each run opens the single server-side Chromium, captures one low-quality JPEG per step, and lands in Runs and Artifacts.'),
      !sampleActive && e('p', { className: 'text-xs text-amber-300' }, 'Select the sample project first.'),
      sampleActive && recordings.length === 0 && e('p', { className: 'text-xs text-slate-500' }, 'No recordings in this project yet — record one in step 3.'),
      sampleActive && recordings.map(r => e('div', { key: r.id, className: 'flex items-center justify-between gap-2 bg-slate-950 border border-slate-800 rounded-lg p-2' },
        e('div', { className: 'min-w-0' },
          e('div', { className: 'text-xs font-bold text-indigo-300 truncate' }, r.name),
          e('div', { className: 'text-[10px] text-slate-500 truncate' }, `${r.step_count != null ? r.step_count + ' steps · ' : ''}${r.start_url || '/demo.html'}`)),
        e('button', { type: 'button', className: 'key-btn shrink-0', disabled: !!busy, onClick: () => replay(r) },
          busy === r.id ? 'QUEUEING…' : 'RUN'))))),

    e(GuideSection, { id: 'demo-step3', label: 'Step 3 · record your own test',
      action: 'Open the ⏺ Record tab, leave the URL blank, press START — that records against the sample app.' },
    e(DemoStep, { index: 3, title: 'Record your own against the sample app' },
      e('p', { className: 'text-xs text-slate-400' },
        'Open the Record tab and press START with the URL left blank — a blank URL opens /demo.html on the server browser. Click the picture to click, type into the text box, then SAVE.'),
      e('div', { className: 'flex flex-wrap gap-2' },
        e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('record') }, 'OPEN RECORD TAB'),
        e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('library') }, 'OPEN LIBRARY TAB')))),

    e(GuideSection, { id: 'demo-step4', label: 'Step 4 · check the evidence',
      action: 'Open ▶ Runs and 🎥 Artifacts for the per-step screenshots and the PDF report.' },
    e(DemoStep, { index: 4, title: 'Check the evidence' },
      e('p', { className: 'text-xs text-slate-400' },
        'Runs shows each step with its status and live picture; Artifacts collects the screenshots and any video; Comparison diffs the step logs of recent runs. A PDF report is available per run.'),
      e('div', { className: 'flex flex-wrap gap-2' },
        e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('runs') }, 'OPEN RUNS TAB'),
        e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('artifacts') }, 'OPEN ARTIFACTS TAB')))),

    e(GuideSection, { id: 'demo-learning-sites', label: 'Online store learning URLs',
      action: 'Open a public site or choose USE IN AI RECORDING to prefill its URL in the recorder.' },
    e('div', { className: 'bg-slate-900 border border-slate-800 rounded-2xl p-4 space-y-3' },
      e('h3', { className: 'text-sm font-bold text-indigo-300' }, '🌐 Shopping, grocery and fashion learning sites'),
      e('p', { className: 'text-xs text-slate-400' },
        'These are public external websites for learning the recorder — they are not stable test fixtures and may vary by region, cookies, sign-in requirements or anti-automation rules.'),
      e(LearningSitesPanel, { onUse: useLearningSite }),
      e('p', { className: 'text-[10px] text-amber-300' },
        'Use only pages and flows you are authorized to test. Do not sign in with customer accounts, place real orders or enter payment details. For deterministic runs, use the local sample app or your own staging site.'))),

    e(GuideSection, { id: 'demo-sample-app', label: 'The sample app itself',
      action: 'Type a name and press Continue — this is the exact page the server browser drives on replay.' },
    e('div', { className: 'bg-slate-900 border border-slate-800 rounded-2xl p-4 space-y-2' },
      e('h3', { className: 'text-sm font-bold text-indigo-300' }, 'TestForge Testing Tool · /demo.html'),
      e('p', { className: 'text-xs text-slate-400' },
        'This is the page your recordings drive. It is rendered here by your own browser so you can see what the steps are doing; replay drives the identical page in the server browser. Type a name and press Continue.'),
      e(DemoFrame, { src: '/demo.html', title: 'TestForge Testing Tool', height: 300 }))),

    e(GuideSection, { id: 'demo-voice', label: 'Voice input + text cleanup',
      action: 'Tap 🎤, speak a sentence, then ✨. Speech recognition runs in your own browser, not here.' },
    e(VoiceDemo, null)),

    e(GuideSection, { id: 'demo-domains', label: 'Synthetic domain fixtures',
      action: 'Pick a domain to see one positive and one negative dataset row, then save it as a real test.' },
    e('div', { className: 'bg-slate-900 border border-slate-800 rounded-2xl p-4 space-y-3' },
      e('h3', { className: 'text-sm font-bold text-indigo-300' }, 'Synthetic domain fixtures · /domain-demo.html'),
      e('p', { className: 'text-xs text-slate-400' },
        'One local page simulating five business domains, each with a positive and a negative dataset row and a teardown that resets the form. Simulation only: no real transaction is performed and no domain certification is implied.'),
      e('label', { className: 'block text-xs text-slate-400' }, 'Choose a domain',
        e('select', {
          'aria-label': 'Demo domain fixture', value: pack, disabled: busy === 'pack',
          className: 'block mt-1 bg-slate-800 p-2 rounded text-xs',
          onChange: ev => loadPack(ev.target.value)
        }, e('option', { value: '' }, 'Choose an example…'),
           packs.map(p => e('option', { key: p.id, value: p.id }, p.name)))),
      pack && e('p', { className: 'text-xs text-slate-400' }, DEMO_PACK_BLURB[pack] || ''),
      pack && e(DemoFrame, { src: `${packDetail && packDetail.demo_url ? new URL(packDetail.demo_url, location.origin).pathname : '/domain-demo.html'}?pack=${encodeURIComponent(pack)}`, title: `Domain fixture ${pack}`, height: 340 }),
      dataset.length > 0 && e('div', { className: 'space-y-1' },
        e('p', { className: 'text-xs font-bold text-slate-300' }, 'Dataset rows this example asserts'),
        e('div', { className: 'overflow-x-auto border border-slate-800 rounded-lg' },
          e('table', { className: 'w-full text-[10px]' },
            e('thead', {}, e('tr', { className: 'bg-slate-950 text-slate-400' },
              e('th', { className: 'text-left p-2' }, 'Input'), e('th', { className: 'text-left p-2' }, 'Expected result'))),
            e('tbody', {}, dataset.map((row, i) => e('tr', { key: i, className: 'border-t border-slate-800' },
              e('td', { className: 'p-2 font-mono' }, row.amount !== undefined ? row.amount : row.input),
              e('td', { className: 'p-2' }, row.expected))))))),
      packDetail && e('p', { className: 'text-xs text-slate-400' },
        `To save this as a real test: Library tab → UPLOAD TEST SCRIPTS → “Or start with a synthetic domain pack” → ${packDetail.name}, then TEST BEFORE PUBLISHING and SAVE TO LIBRARY.`),
      packDetail && e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('library') }, 'OPEN LIBRARY TAB'),
      packDetail && packDetail.notice && e('p', { className: 'text-[10px] text-amber-300' }, packDetail.notice))),

    e(GuideSection, { id: 'demo-erp-crm', label: 'ERP/CRM + desktop & mobile fixtures',
      action: 'Open the deterministic ERP/CRM fixture or the Zebra handheld fixture. Enterprise packs sign in with TF_SECRET_* references only.' },
    e('div', { className: 'bg-slate-900 border border-slate-800 rounded-2xl p-4 space-y-3' },
      e('h3', { className: 'text-sm font-bold text-indigo-300' }, 'Enterprise fixtures · /erp-crm-demo.html · /mobile-zebra-demo.html'),
      e('p', { className: 'text-xs text-slate-400' },
        'The ERP/CRM fixture is multi-tenant (demo/acme/globex) and models Oracle nested iframes and LOV dialogs, SAP Fiori data-sap-ui-id grids with a busy indicator, JD Edwards fast-path and batch status, Dynamics 365 F&O and Business Central forms, Odoo many2one suggestions with Draft to Confirmed status, and Salesforce Lightning toasts. Choose an enterprise pack in the domain selector above to preview it; the seven ERP/CRM packs appear there alongside the five synthetic domains. Windows desktop and mobile plans instead run against the in-process simulators in app/desktop_runner.py and app/mobile_runner.py, with the Zebra fixture mirroring the handheld state machine.'),
      e('div', { className: 'flex flex-wrap gap-2' },
        e('a', { href: '/erp-crm-demo.html', className: 'key-btn' }, 'OPEN ERP/CRM DEMO'),
        e('a', { href: '/mobile-zebra-demo.html', className: 'key-btn' }, 'OPEN MOBILE/ZEBRA DEMO'),
        e('button', { type: 'button', className: 'key-btn', onClick: () => setTab('future') }, 'OPEN SUPPORT MATRIX')))));
}
