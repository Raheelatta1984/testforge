"""Dev-lead discovery catalogue and transcript matching (pure, no I/O).

The catalogue is the set of questions a QE engineer asks the development lead
before building an in-house QA solution (browser + desktop smoke, regression
and functional testing) to replace or complement TestComplete. Every entry
carries five texts so the QE can walk into the meeting able to explain the
current way of working without revealing it as a sales pitch:

* ``question``         — what to ask, phrased in the lead's language.
* ``why_ask``          — why it matters; the trap a vague answer hides.
* ``expected_answer``  — what a complete answer contains (the grading rubric).
* ``current_behavior`` — how TestComplete behaves today (the baseline).
* ``testforge_today``  — what this tool already does (the evidence).

Transcript matching is deterministic and offline (no paid AI): the pasted
meeting text is split into speaker turns, question turns are scored against
every stored question by token overlap plus catalogue keyword phrases, and
the following answer turn is cleaned into ``refined_answer``. Questions that
score below the threshold are created as new catalogue entries instead of
being forced onto the nearest one. ``analyse_transcript`` is pure so the
whole behaviour is unit-testable without a database.
"""
from __future__ import annotations

import re

CATEGORIES = [
    "Variables & parameters",
    "Recording & locators",
    "Execution suites",
    "Desktop solution",
    "Data, ERP & D365",
    "Reporting & CI",
    "Programme & non-technical",
    "From transcript",
]

STATUSES = ["not-asked", "asked", "answered", "gap", "risk"]
PRIORITIES = ["must", "should", "nice"]

# code, category, priority, question, why, expected, testcomplete, testforge, keywords
_CATALOGUE = [
    # --- Variables & parameters: the heart of the current TestComplete setup.
    ("VAR-01", "Variables & parameters", "must",
     "At which levels can a value live — recording, project, or global — and which level wins when the same name exists at more than one?",
     "Every suite design depends on scoping. If precedence is implicit, a recording quietly reads the wrong quotation number.",
     "Three explicit scopes with a stated precedence (recording input overrides project, project overrides global), visible in the UI, and a warning when a name is shadowed at two levels.",
     "Recording-level variables/parameters, project-level parameters and global parameters all exist and are reused during execution; the effective value is the recording's own parameter.",
     "Project variables (Variables tab, {{name}} interpolation) plus per-recording input defaults; recordings also snapshot the values a run used.",
     "scope level precedence recording project global override shadow same name"),
    ("VAR-02", "Variables & parameters", "must",
     "When a recording writes a new value into a global during execution, where does the previous value go — can we always see what it was before?",
     "The old/new pair is how the team proves 'someone changed this yesterday'. Losing the previous value makes every shared variable unauditable.",
     "Each global keeps current value AND previous value, plus who/when changed it (run id). Restoring the previous value is one action, and the history is never overwritten silently.",
     "Global parameters persist in the database until execution replaces them; the team keeps the last value as well, so old and new are both known for reference.",
     "Variables hold one current value today; run snapshots freeze what a run used. The discovery design must add previous-value/history explicitly (see expected answer).",
     "previous value old new replace overwrite history restore last value changed"),
    ("VAR-03", "Variables & parameters", "must",
     "Can recording A capture a value the system generates (for example a quotation number) and recording B reuse it later — for example to find and validate that quotation in ERP/D365?",
     "This chained flow — create in one system, verify in another — is the main reason globals exist. If capture/reuse needs code, most testers will not do it.",
     "A 'save captured value as variable' step anywhere in a recording; the value persists after the run in the shared store; any later recording inserts it with {{name}} (e.g. into a D365 filter/search field) with no code change.",
     "Yes: the generated quotation is saved into a global parameter/variable during one recording and reused in the next recording, including filtering for it in ERP (Dynamics 365).",
     "Yes, natively: save_variable steps capture field values as project variables and later steps interpolate {{name}}; the Variables tab also edits them by hand.",
     "capture generated quotation reuse later recording filter search save value generated number"),
    ("VAR-04", "Variables & parameters", "must",
     "How is the same recording run many times with different data (data-driven), and how is each row's pass/fail reported?",
     "Regression suites collapse into manual editing without data-driven execution; per-row results are what make failures actionable.",
     "A bounded dataset (table/CSV) bound to the recording's parameters; one result per row; a failing row never stops the remaining rows.",
     "Parameters exist per recording, but data sets are applied by editing values between runs.",
     "Execution plans carry bounded datasets with per-row results and named flows; single recordings use input defaults/overrides.",
     "data driven dataset rows csv excel table multiple values per row"),
    ("VAR-05", "Variables & parameters", "must",
     "How are secrets (passwords, tokens) stored so they never appear in recordings, exports, logs or Git?",
     "A recorded password committed to a repository is a security incident, not a test bug. This decides whether sign-off is even possible.",
     "Secrets are encrypted at rest, masked in every UI/report/log/export, referenced as {{env:NAME}} or a secret store entry, and excluded from Git publishing by design.",
     "TestComplete parameters can hold credentials in the project files — the risk the in-house design must remove.",
     "Variables support secret values encrypted with a managed keyring, env: references, and exports stay redacted; publishing never includes plaintext secrets.",
     "secret password credential token encrypt mask plaintext"),
    ("VAR-06", "Variables & parameters", "should",
     "Are variables typed and validated (text, number, date, required), and is a bad or missing value caught before the browser opens?",
     "A missing global discovered halfway through a 40-recording chain costs a full re-run and a confused failure.",
     "Declared type + required flag per variable; a pre-flight check lists every unresolved {{name}} before execution starts; empty-vs-unset is a deliberate, visible state.",
     "Values are stored as text parameters; a missing parameter fails at the step that needs it.",
     "Interpolation leaves unresolved {{name}} visible instead of inventing a value; plan validation flags missing inputs before a run.",
     "type validation required missing invalid before execution preflight"),
    ("VAR-07", "Variables & parameters", "should",
     "How are globals reset between runs/suites, and can two projects or environments leak values into each other?",
     "Stale values from yesterday's run are the classic 'passes alone, fails in the suite' cause.",
     "Per-project (and per-environment) stores, a one-click reset to declared defaults, and a per-run snapshot of exactly which values the run read/wrote.",
     "Globals persist until replaced by a later execution — convenient, but a suite can inherit yesterday's quotation number.",
     "Variables are per-project; each run stores a variable_snapshot of the values it executed with.",
     "reset cleanup isolation environment project leak between runs default values"),
    # --- Recording & locators.
    ("REC-01", "Recording & locators", "must",
     "What does browser recording capture for each click/type — the X/Y pixel position, or the page element (DOM identity) it acted on?",
     "X/Y recording breaks on any window resize, scroll or layout change. The answer decides whether recordings survive normal use at all.",
     "Element-first capture (role, accessible label, text, test id) with several strategies recorded per step; coordinates at most a last-resort fallback. Resizing the window must not break replay.",
     "Browser recording captures page/element data, not X/Y: steps replay against the element, independent of screen coordinates.",
     "Browser steps store multi-strategy selectors (role/label/text/test-id/css) and replay through Playwright actionability checks, never raw coordinates.",
     "coordinates pixel position dom element selector locator capture click based on page"),
    ("REC-02", "Recording & locators", "must",
     "When is X/Y (or image-based) recording acceptable, and how is that risk made visible instead of silent?",
     "Some surfaces have no DOM (canvas, legacy desktop). Pretending X/Y is as reliable as DOM capture creates unmaintainable suites.",
     "X/Y/image steps are allowed but flagged in the step list, anchored to a screenshot, and reported as higher-risk in maintenance views; the recorder always prefers the element when one exists.",
     "X/Y-based recording exists as a separate mode with the known fragility that implies; browser recording is element-based.",
     "Desktop recording is control-first with coordinates only as fallback hints; browser recording never falls back to pixels.",
     "fallback image canvas legacy coordinates acceptable risk flag"),
    ("REC-03", "Recording & locators", "must",
     "When an element changes and replay cannot find it, what happens — fail, heal automatically, or heal with human review?",
     "Silent auto-healing can turn a real product change into a green test that verified nothing.",
     "Replay fails with evidence first; any healed locator is queued for one-click human review before it becomes the saved step; the report says which steps healed.",
     "Object identification is by mapped element; a changed UI typically needs re-mapping of the object repository.",
     "Locator healing proposes alternates and records the heal for review in the run evidence instead of silently rewriting the recording.",
     "element changed not found heal self healing broken locator review"),
    ("REC-04", "Recording & locators", "should",
     "How does replay wait for dynamic pages — fixed sleeps, or waiting for the element/network to be ready?",
     "Fixed sleeps are the top cause of slow, flaky suites; waiting strategy is a design decision, not a recorder detail.",
     "Bounded auto-wait for actionability (visible, enabled, stable) and optional network-idle/load waits; no fixed sleeps in recorded steps; timeouts are explicit per step.",
     "Waits are largely scripted/manual in TestComplete projects, so suites inherit each author's habits.",
     "Playwright actionability waits with learned timeouts; recorded steps carry no artificial typing or sleep delays.",
     "wait sleep dynamic page load timeout flaky timing network idle"),
    ("REC-05", "Recording & locators", "should",
     "How are frames, popups, new windows/tabs, dialogs and file upload/download handled in recording and replay?",
     "ERP flows live in iframes and pop-ups; unsupported targets turn into manual workarounds per recording.",
     "Frame/page/dialog targets are recorded as first-class step attributes, downloads are captured as artifacts, uploads come from managed fixtures.",
     "Supported, but each target type is configured per project and easy to miss when recording quickly.",
     "Recorder/editor support frame/page targets, dialogs, synthetic file fixtures and download capture.",
     "iframe frame popup window tab dialog upload download file"),
    ("REC-06", "Recording & locators", "should",
     "Can a recording be run inside another recording, and can common flows (login, create quotation) be reused as named chunks?",
     "Login and data-entry flows repeated in 40 recordings means one UI change breaks 40 recordings instead of one.",
     "Recordings compose: a saved recording can be replayed inside a live session and its steps inlined (or referenced), parent/child chunk tree visible in the library.",
     "Shared sub-flows exist via project units/includes, with effort to factor them out of already-recorded scripts.",
     "Replay-inside-recording inlines the other recording's steps; library keeps parent/child chunk hierarchy and resume/append.",
     "reuse sub recording inside another login chunk flow repeat validate replay"),
    # --- Execution suites.
    ("EXE-01", "Execution suites", "must",
     "What do smoke, regression and functional mean here — which recordings/tags form each suite, and who changes the membership?",
     "Without agreed suite definitions the in-house tool will be asked to 'run everything' every time and prove nothing.",
     "Suites are named, ordered lists selected by tags/project, editable in the UI, with smoke kept to a small fast subset that always runs first.",
     "Suites are project folders/test items run in TestComplete's runner order; membership is a project-structure decision.",
     "Batches select by recording ids/project/tags with one browser at a time; plans add setup/teardown and datasets.",
     "smoke regression functional suite definition tags membership which tests run"),
    ("EXE-02", "Execution suites", "must",
     "Can recordings be chained in one job (create quotation → validate it in D365), sharing variables, and what happens when the first step fails?",
     "Chained cross-system flows are the real workflow; running recordings one by one by hand loses the shared-value story.",
     "A batch/plan runs recordings sequentially sharing the variable store; fail-fast is optional per suite; the report shows the chain as one story with per-recording results.",
     "Chaining is done by ordering test items and relying on persisted globals between them.",
     "Batch execution shares one browser/session and the project variables across recordings; plans add explicit setup/teardown steps.",
     "chain order sequence dependent fail fast stop on failure shared between recordings"),
    ("EXE-03", "Execution suites", "should",
     "What are the retry and flaky-test rules: what is retried, how often, and how does a test become 'known flaky' instead of silently green?",
     "Unbounded retries hide real regressions and double runtime; no retry policy makes environment noise look like product bugs.",
     "Only transient failures retry (bounded, recorded on the run); a pass-after-retry is marked flaky, never a clean pass; flaky history is visible per recording.",
     "Retries are script-level settings; flaky visibility depends on the team's own reporting discipline.",
     "Transient-failure retries exist in batch/plan runs and mark retry-passed runs flaky rather than passed.",
     "retry flaky transient quarantine intermittent passes second time"),
    ("EXE-04", "Execution suites", "should",
     "How do environments work — can the same recording run against dev/test/UAT without editing steps or variables?",
     "Hard-coded URLs force a copy of the suite per environment and guarantee drift.",
     "Base URL and environment variables are configuration, selected per run; recordings never contain environment URLs; the report names the environment used.",
     "Environment differences are handled with URL variables/parameters per project configuration.",
     "Start URL is per recording/run input and variables support env: references; reports record what ran where.",
     "environment dev test uat url staging hard coded per environment"),
    ("EXE-05", "Execution suites", "should",
     "How many recordings/browsers can run at once, and what is the scaling path when the regression suite outgrows one machine?",
     "'Run everything in parallel' is the expensive answer; the lead must state the real concurrency budget and its cost.",
     "Sequential single-browser execution first (predictable, cheap); parallelism is an explicit, sized option with per-worker isolation of runs and artifacts.",
     "TestComplete execution is licence- and machine-bound; parallel nodes multiply cost.",
     "One browser at a time by design on small deployments; queue hygiene cancels orphans/duplicates instead of stacking runs.",
     "parallel concurrency how many at once scale machines workers performance"),
    ("EXE-06", "Execution suites", "must",
     "What can a step assert (text, control state, backend/API result), and what evidence is kept when an assertion fails?",
     "A recording without assertions proves the clicks happened, not that the business result is right — the quotation-in-D365 check is the example that matters.",
     "Assertions are first-class steps (page text, control state, API checks) distinct from actions; failure keeps screenshot/video/trace/log so the failure is debuggable without re-running.",
     "Checkpoint/verification points exist in TestComplete recordings and scripts.",
     "Assertion and API-check steps live in the recorder/editor; runs keep per-step screenshots, video and Playwright traces.",
     "assert verification checkpoint expected result evidence screenshot fail"),
    # --- Desktop.
    ("DESK-01", "Desktop solution", "must",
     "Which desktop applications must be covered (for example .NET WinForms/WPF, C++, legacy), and how does recording identify their controls?",
     "'Desktop support' can mean anything from UI Automation to blind pixel clicking; the frameworks list decides the whole recorder design.",
     "Control-tree identification first (automation id, name, class) for WinForms/WPF/UWP-style apps; X/Y or image matching only as an explicit fallback for apps with no accessible tree.",
     "Name mapping/object repository over the accessibility tree where available, X/Y where not — the same split the in-house design must make deliberately.",
     "Windows desktop recording targets the control tree via the desktop runner/agent model; coordinate steps are fallback hints.",
     "desktop windows winforms wpf cpp application control tree uiautomation"),
    ("DESK-02", "Desktop solution", "should",
     "Where does the desktop recorder/runner execute — an agent on a Windows host — and who installs, updates and authenticates it?",
     "An unowned agent on someone's PC becomes the next 'only works on Priya's laptop' problem.",
     "A named agent service on a designated Windows host, token-authenticated, versioned, with a visible connected/not-connected state in the UI.",
     "Executes on the Windows machine running TestComplete; licence per machine.",
     "Desktop recording/runner model is agent-based (Windows agent URL+token); without it runs use the local simulator and say so.",
     "agent windows host install update authenticate connected machine"),
    ("DESK-03", "Desktop solution", "should",
     "Do browser and desktop recordings share one variable store, suite/batch runner and report format?",
     "Two tools with two reporting styles means regression evidence can never be read as one story.",
     "Yes: same variables, same batch execution, same run report; a mixed suite result is one document.",
     "One tool, but browser and desktop projects are managed as separate projects with separate parameters.",
     "Shared project variables, batches and reports across browser and desktop recordings; desktop steps normalise into the same step model.",
     "same variables shared suite mixed browser desktop report together"),
    ("DESK-04", "Desktop solution", "nice",
     "How are desktop steps anchored when the window moves or resizes — control identity, image anchor, or raw coordinates?",
     "Raw coordinates are the desktop equivalent of the REC-01 problem, worse because windows move constantly.",
     "Control identity primary; image/screenshot anchors secondary; raw coordinates last-resort and flagged like REC-02.",
     "Coordinate recording exists for controls without an object map, with the usual fragility.",
     "Control names/automation ids are captured as hints with screenshot evidence per step.",
     "window moves resize anchor image match coordinates desktop"),
    # --- Data / ERP.
    ("DATA-01", "Data, ERP & D365", "must",
     "What is the canonical cross-system flow — create a quotation in the web app, then find and validate it in D365/ERP — and which steps capture vs verify?",
     "Naming the flow explicitly (capture step → persisted global → filter/search step → assertion) is the difference between a design and a demo.",
     "Capture generated numbers into named globals at creation; retrieve by filtering on that value in the ERP; assert the retrieved record's fields; all in one chained suite.",
     "Exactly today's practice: save the quotation number globally, then filter for it in Dynamics 365 in the next recording to validate.",
     "save_variable + {{name}} filters + assert steps already express this flow today.",
     "erp dynamics 365 quotation invoice order validate retrieve filter cross system"),
    ("DATA-02", "Data, ERP & D365", "should",
     "How is test data created and cleaned up so runs do not pollute shared environments or collide with each other?",
     "Generated quotations/orders left behind accumulate into production-like noise and eventually break other teams' filters.",
     "Unique values per run (timestamp/suffix where the business allows), teardown steps that remove or void created records, and a naming convention for test data.",
     "Cleanup is manual or per-script; generated records remain unless a recording removes them.",
     "Plans support setup/teardown steps and per-run variable snapshots; unique-prefix conventions are a suite-design choice the tool should make easy.",
     "cleanup test data created records pollute unique teardown delete"),
    ("DATA-03", "Data, ERP & D365", "should",
     "Can a run verify backend/API state directly (not only through the UI), and where do its credentials live?",
     "UI-only verification misses the state the business actually checks in the ERP database/API.",
     "API-check steps with env-referenced credentials, recorded in the same run report as UI assertions.",
     "Possible via scripted web-service calls, outside the recorded flow.",
     "API assertion steps exist alongside UI steps; credentials resolve from secret/env references.",
     "api backend database verify direct service call"),
    ("DATA-04", "Data, ERP & D365", "nice",
     "Where do recordings, variables and run history live long-term — database, files, Git — and what is the backup/retention story?",
     "If the database is the only copy of the globals, 'the value persisted' and 'we lost last month' are the same sentence.",
     "Database is the system of record with export/backup; recordings publish to Git for review; retention for run artifacts is stated in days, not hope.",
     "Project files on disk/shared folders; globals persist inside the project store.",
     "SQLite/PostgreSQL (DATABASE_URL) stores entities; library/ publishes recordings to Git with a publish plan and health checks.",
     "backup retention store where saved database git history long term"),
    # --- Reporting & CI.
    ("REP-01", "Reporting & CI", "must",
     "What does one run's report contain — step pass/fail, screenshots/video, variable values used, timings — and who can open it later?",
     "A pass/fail badge without evidence starts an argument instead of ending one.",
     "Self-contained report: every step result, evidence frames, the variable/input snapshot, timings and environment; accessible after the worker that ran it is gone.",
     "TestComplete logs plus manual screenshots; evidence depends on project setup.",
     "Runs keep execution log, per-step JPEG evidence, video/trace artifacts and PDF/HTML/JSON reports, served from stored artifacts.",
     "report evidence screenshot video trace log after run contains"),
    ("REP-02", "Reporting & CI", "should",
     "How does a suite/batch result become a release decision (go/no-go) a manager can read in one page?",
     "Raw pass counts hide which failures matter; the release conversation needs severity and flakiness context.",
     "Batch report with pass rate, failures by recording, flaky marks and a plain-language summary exportable as Markdown/PDF.",
     "Summaries are assembled by hand from TestComplete logs.",
     "Batch reports plus the QA Agents release-summary agent summarise stored runs into a go/conditional/no-go decision.",
     "release go no go summary manager decision batch report"),
    ("REP-03", "Reporting & CI", "should",
     "How is this triggered from CI or on a schedule, and what exit behaviour does the pipeline get on failure?",
     "A regression suite nobody can schedule or gate on is only a demo.",
     "Documented invocation (API/CLI) returning machine-readable results (JUnit/JSON) and a non-zero outcome mapped to pipeline failure; schedules live in the pipeline, not the tool.",
     "Command-line execution exists and integrates with Jenkins/build agents per licence.",
     "JUnit/JSON endpoints per run/batch exist for CI consumption; scheduling stays with the external pipeline.",
     "ci pipeline jenkins schedule trigger exit code junit"),
    ("REP-04", "Reporting & CI", "nice",
     "What history is kept across runs — flaky trends, value changes (old/new), who ran what — and how is it exported?",
     "Without cross-run history every failure investigation starts from zero and global-value changes are undiscoverable.",
     "Per-recording run history with verdict/flip visibility; variable old/new preserved in run snapshots; CSV/JSON/Markdown exports.",
     "History lives in project logs and the team's own spreadsheets.",
     "Runs/batches are stored rows with logs and snapshots; exports cover plans, reports and library ZIPs.",
     "history trend audit who changed export across runs"),
    # --- Programme / non-technical.
    ("PROG-01", "Programme & non-technical", "must",
     "Why build in-house instead of keeping/extending TestComplete — what licence, seat and machine costs disappear, and what do we accept instead?",
     "This is the business case. 'Build it' without a costed alternative becomes an open-ended project nobody can cancel.",
     "A written comparison: licences per seat/execution machine and renewal risk vs build+maintain cost, with the features we must match (this catalogue) priced in.",
     "Commercial per-seat/per-machine licensing is the cost driver being replaced.",
     "TestForge is the in-house candidate: no licence seats, one worker deployment, SQLite/PostgreSQL storage.",
     "cost licence licenses seats machines why build in house buy commercial price"),
    ("PROG-02", "Programme & non-technical", "must",
     "What happens to the existing TestComplete recordings — convert, rewrite, or record fresh — and what effort estimate backs that?",
     "Migration is usually the largest hidden cost; promising conversion where none exists destroys the timeline.",
     "An honest inventory: recordings are re-recorded or manually ported (no trustworthy automatic converter), piloted on the smoke suite first with a measured per-recording effort.",
     "The existing estate is the migration source: recorded browser/desktop flows plus their globals knowledge.",
     "Import accepts Playwright/Selenium-style scripts and bundles; TestComplete scripts are not executed — browser flows are re-recorded in the guided recorder.",
     "migration existing recordings convert rewrite effort estimate hours port"),
    ("PROG-03", "Programme & non-technical", "must",
     "Who owns and maintains the in-house solution after go-live — support, fixes, roadmap — and what is the bus factor?",
     "Tools die when their one author leaves; ownership must be a named team with time allocated, not a side project.",
     "Named owners + backup, a support route (issues), and maintenance time in the plan; the dashboard itself carries support links per tab.",
     "Vendor support today; in-house ownership replaces it and must be staffed.",
     "Single-repo codebase with tests, guides in the Dev & Deploy tab, and per-tab support footer linking to issues.",
     "owner maintenance support who maintains long term team bus factor"),
    ("PROG-04", "Programme & non-technical", "should",
     "What skills does the QE team need day-to-day — record-and-replay only, or scripting as well — and what training is budgeted?",
     "A design only three people can operate will not be operated; the recorder's step model decides the skill floor.",
     "Record → edit steps → parameters/globals as the daily path (no code required); scripting optional for API/custom steps; training time estimated per tester.",
     "Record-and-replay plus script edits in the project units; parameter/globals handling is the core skill being transferred.",
     "Recorder-first with editable steps, variables and {{name}} reuse; uploaded Playwright/Selenium scripts also supported for coders.",
     "skills training coding script who can use team learn level"),
    ("PROG-05", "Programme & non-technical", "must",
     "What is the phased plan — what is v1 (browser first?), what is explicitly later, and what dates commit us to what?",
     "Big-bang promises fail; a phased scope (smoke suite pilot → regression → desktop) makes progress provable.",
     "Phases with exit criteria: pilot smoke suite in browser, then chained ERP flows, then desktop; each phase's non-goals stated.",
     "Current estate mixes browser and desktop recording needs today.",
     "Roadmap is tracked in the Future release planning tab; this discovery catalogue is the acceptance checklist per phase.",
     "timeline phases roadmap v1 first later milestones when deliver"),
    ("PROG-06", "Programme & non-technical", "should",
     "What security/compliance approval is needed — where do secrets and ERP data live, who gets access, and what is audited?",
     "Security review after build costs more than before; the storage answers (VAR-05, DATA-04) are its inputs.",
     "Access token gate, encrypted secrets, audited run/variable history, and a data-residency statement for the chosen database/hosting.",
     "Project files with credentials are the current exposure being designed out.",
     "TF_ACCESS_TOKEN gate with HttpOnly session cookie, encrypted secret variables, audit summaries per run; deployment guides cover Azure hosting.",
     "security compliance approval access permission audit sensitive data residency"),
    ("PROG-07", "Programme & non-technical", "should",
     "How will we judge success after go-live — coverage, flaky rate, execution time, manual hours saved — measured from what baseline?",
     "Without a baseline the tool 'works' forever and proves nothing at budget reviews.",
     "Baseline now (TestComplete suite runtime, flaky rate, manual regression hours) and target numbers reviewed per phase against stored run history.",
     "Today's numbers are the baseline: suite duration, failure triage time, licence cost (PROG-01).",
     "Runs/batches store timings and verdicts; QA reporting summarises pass rate/flakiness so before/after is computable.",
     "success criteria measure baseline metrics hours saved flaky rate goals"),
]

# Plain-language questions shown first for non-technical stakeholders.
_SIMPLE_QUESTIONS = [
    ("SIMPLE-01", "Expectations", "must", "Can a value captured in one recording be saved and reused in another recording?", "Checks whether a tester can carry a value, such as an order number, from one test to the next.", "Whether this is expected, how easy it should be, and any limits on where the value can be reused.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "save capture value reuse recording order number"),
    ("SIMPLE-02", "Expectations", "must", "Can we save values for just one recording, for a whole project, or for everyone to reuse?", "Clarifies where saved values should be available.", "Which kinds of saved values are needed and who should be able to use each one.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "recording project global shared variable parameter scope"),
    ("SIMPLE-03", "Expectations", "must", "Can the next recording use a value created by an earlier recording without someone typing it in again?", "Checks whether linked tests can pass information along automatically.", "A clear expectation for passing values between recordings and any approval or safety rules.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "next earlier recording pass value automatic"),
    ("SIMPLE-04", "Expectations", "must", "If a saved value changes, can we see the old value and who or what changed it?", "Checks that shared test data can be trusted and traced.", "Whether change history, the previous value, and the reason or run should be visible.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "change previous old history who audit"),
    ("SIMPLE-05", "Expectations", "must", "Can the solution keep passwords and other sensitive values safe and hidden?", "Confirms expectations for protecting credentials and private data.", "Where sensitive values may be used and that they must not appear in screens, reports, or shared files.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "password secret sensitive hidden safe"),
    ("SIMPLE-06", "Expectations", "should", "Can we run the same recording with different sets of information, such as several customers or orders?", "Checks whether repeated tests can cover different examples without editing each time.", "Whether multiple data sets are needed and how each result should be shown.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "different data sets customer order repeat"),
    ("SIMPLE-07", "Expectations", "should", "Can we group recordings and run them together in a chosen order?", "Checks expectations for running a full business process or a set of tests.", "How recordings should be grouped, ordered, and reported when run together.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "group suite order run together"),
    ("SIMPLE-08", "Expectations", "should", "If one recording fails, should the rest continue, or should the whole run stop?", "Makes the preferred response to a failure clear.", "Which failures should stop a run and which should allow remaining tests to continue.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "failure stop continue run"),
    ("SIMPLE-09", "Expectations", "should", "Can a tester easily see what passed, what failed, and where it failed?", "Checks that results will be useful to testers and the wider team.", "The level of detail needed in results, evidence, and summaries.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "results pass fail evidence report"),
    ("SIMPLE-10", "Expectations", "should", "Can we expect the solution to work with the browser and desktop applications our team uses?", "Confirms which kinds of applications need support.", "The key browsers and desktop applications that must be supported, now or later.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "browser desktop application support"),
    ("SIMPLE-11", "Expectations", "nice", "Can a tester update a recording when a screen or business process changes, without needing to write code?", "Checks how approachable routine maintenance should be.", "Who should be able to make updates and whether coding should be required.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "update change recording no code maintain"),
    ("SIMPLE-12", "Expectations", "nice", "Which of these capabilities are essential for the first release, and which can come later?", "Helps agree priorities without making every request a launch blocker.", "A clear first-release list and a later list.", "Not applicable — stakeholder expectation.", "Not applicable — stakeholder expectation.", "essential first release later priority"),
]
_CATALOGUE.extend(_SIMPLE_QUESTIONS)

CATALOGUE = [
    {
        "code": code, "category": category, "priority": priority,
        "question": question, "why_ask": why, "expected_answer": expected,
        "current_behavior": current, "testforge_today": testforge,
        "keywords": keywords.split(),
    }
    for code, category, priority, question, why, expected, current, testforge, keywords in _CATALOGUE
]

# ---------------------------------------------------------------------------
# Tokenisation / matching
# ---------------------------------------------------------------------------
_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are",
    "be", "been", "it", "its", "this", "that", "these", "those", "we", "you",
    "they", "i", "me", "my", "our", "your", "what", "which", "when", "how",
    "can", "could", "would", "should", "do", "does", "did", "will", "with",
    "without", "from", "at", "by", "as", "if", "then", "than", "so", "such",
    "any", "all", "each", "per", "into", "over", "under", "about", "there",
    "here", "who", "whom", "why", "where", "please", "tell", "explain",
    "going", "gonna", "want", "wanted", "need", "needed", "like", "just",
    "really", "actually", "basically", "means", "mean", "thing", "things",
}

_SYNONYMS = {
    "coordinates": "xy", "coordinate": "xy", "coords": "xy",
    "selector": "locator", "selectors": "locator", "locators": "locator",
    "params": "parameter", "parameters": "parameter", "vars": "variable",
    "variables": "variable", "configurations": "configuration",
    "configs": "configuration", "credentials": "credential",
    "passwords": "password", "recordings": "recording",
    "suites": "suite", "recordings": "recording", "runs": "run",
    "runs.": "run", "tests": "test", "testing": "test",
    "erp": "erp", "365": "365",
}

MATCH_THRESHOLD = 0.30


def tokens(text: str) -> set:
    out = set()
    for raw in re.findall(r"[a-z0-9]+", str(text or "").lower()):
        word = _SYNONYMS.get(raw, raw)
        if len(word) < 2 or word in _STOPWORDS:
            continue
        out.add(word)
    # "x and y" / "x/y" phrasing survives stopword removal as the token xy.
    lowered = str(text or "").lower()
    if re.search(r"\bx\s*(?:and|/|,)\s*y\b|\bxy\b|pixel", lowered):
        out.add("xy")
    if "d365" in lowered or "dynamics" in lowered:
        out.update({"365", "erp"})
    return out


def _score(question_tokens: set, item: dict) -> float:
    item_tokens = tokens(item.get("question", "")) | set(item.get("keywords") or [])
    if not question_tokens or not item_tokens:
        return 0.0
    overlap = len(question_tokens & item_tokens)
    if not overlap:
        return 0.0
    containment = overlap / min(len(question_tokens), len(item_tokens))
    jaccard = overlap / len(question_tokens | item_tokens)
    score = 0.65 * containment + 0.35 * jaccard
    # Catalogue keyword phrases are the author's own shorthand for the topic;
    # each distinct keyword present in the spoken question is strong evidence.
    lowered = " ".join(sorted(question_tokens))
    hits = sum(1 for kw in (item.get("keywords") or []) if kw in lowered.split())
    if hits:
        score += min(0.30, 0.07 * hits)
    return min(1.0, score)


def best_match(question_text: str, catalogue: list) -> tuple:
    """Return (item_or_None, score) for the closest catalogue question."""
    q_tokens = tokens(question_text)
    best_item, best_score = None, 0.0
    for item in catalogue:
        score = _score(q_tokens, item)
        if score > best_score:
            best_item, best_score = item, score
    if best_score < MATCH_THRESHOLD:
        return None, best_score
    return best_item, round(best_score, 3)


# ---------------------------------------------------------------------------
# Transcript segmentation
# ---------------------------------------------------------------------------
_SPEAKER_RE = re.compile(
    r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)?"
    r"([A-Za-z][A-Za-z0-9 _.'\-]{0,39}?):\s+(.*)$"
)
_QUESTION_SPEAKERS = {"q", "question", "qe", "qa", "ask", "asked", "you"}


def _clean_turn(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    return text


def refine_answer(text: str) -> str:
    """Tidy a spoken answer into a readable stored answer without inventing
    content: collapse whitespace, drop leading filler, keep word order."""
    cleaned = _clean_turn(text)
    cleaned = re.sub(
        r"^(yeah|yes|so|well|basically|actually|right)[,\s]+(?=[A-Za-z0-9])", "", cleaned
    )
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    # Sentence-case the opening so the refined text reads as a statement.
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def _turns_from_lines(lines: list) -> list:
    turns = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(("http://", "https://")):
            if turns:
                turns[-1][1] += " " + stripped
            continue
        match = _SPEAKER_RE.match(stripped)
        # A "Label: rest" line is a speaker turn only when the label looks
        # like a name/marker (short, no sentence punctuation before the colon).
        if match and "://" not in match.group(1) and len(match.group(1)) <= 40:
            turns.append([match.group(1).strip(), match.group(2).strip()])
        elif turns:
            turns[-1][1] += " " + stripped
        else:
            turns.append(["", stripped])
    return [(speaker, _clean_turn(text)) for speaker, text in turns if text]


def _is_question_turn(speaker: str, text: str) -> bool:
    if "?" in text:
        return True
    return speaker.strip().lower().split()[0] in _QUESTION_SPEAKERS if speaker.strip() else False


def segment_transcript(transcript: str) -> list:
    """Split pasted meeting text into [{question, answer, speaker_q, speaker_a}].

    Handles, in order: explicit ``Q:``/``A:`` markers (even inline on one
    line), ``Name:`` speaker turns, timestamped turns, and finally bare
    paragraphs where a sentence ending in ``?`` starts a question and the
    following paragraph is its answer.
    """
    raw = str(transcript or "")
    # Inline "Q: ... A: ..." on one line becomes two lines the turn parser
    # already understands.
    raw = re.sub(r"\s+(?=(?:A|Answer)\s*:)", "\n", raw, flags=re.IGNORECASE)
    turns = _turns_from_lines(raw.splitlines())

    segments = []
    current = None
    for speaker, text in turns:
        if _is_question_turn(speaker, text):
            if current:
                segments.append(current)
            current = {"question": text, "answer": "", "speaker_q": speaker, "speaker_a": ""}
        elif current is not None:
            if current["answer"]:
                current["answer"] = (current["answer"] + " " + text).strip()
            else:
                current["answer"] = text
                current["speaker_a"] = speaker
        else:
            # Discussion before the first question: keep it visible as an
            # unmatched segment rather than dropping the words.
            segments.append({"question": "", "answer": text,
                             "speaker_q": "", "speaker_a": speaker})
    if current:
        segments.append(current)
    return segments


_FLAG_PATTERNS = [
    ("decision", re.compile(r"\b(decided|decision|agreed|we will|we'll|going to build|plan is)\b", re.I)),
    ("risk", re.compile(r"\b(risk|won't|wont|cannot|can't|not possible|too expensive|no capacity)\b", re.I)),
    ("open", re.compile(r"\b(open question|still open|to be decided|tbd|follow up|follow-up|need to check)\b", re.I)),
    ("cost", re.compile(r"\b(cost|licen[cs]e|price|budget|expensive|free)\b", re.I)),
]


def answer_flags(answer: str) -> list:
    return [name for name, pattern in _FLAG_PATTERNS if pattern.search(str(answer or ""))]


def infer_category(question_text: str, answer_text: str = "") -> str:
    """Best-effort category for a brand-new question found in a transcript."""
    probe = tokens(question_text + " " + answer_text)
    best_category, best_score = "From transcript", 0.0
    probe_text = " ".join(sorted(probe))
    for category in CATEGORIES[:-1]:
        hits = sum(1 for item in CATALOGUE
                   if item["category"] == category
                   and (tokens(item["question"]) & probe))
        kw_hits = 0
        for item in CATALOGUE:
            if item["category"] == category:
                kw_hits += sum(1 for kw in item["keywords"] if kw in probe_text.split())
        score = hits + kw_hits
        if score > best_score:
            best_category, best_score = category, score
    return best_category


def analyse_transcript(transcript: str, questions: list) -> dict:
    """Match every question segment in ``transcript`` against ``questions``
    (the currently stored catalogue dicts). Pure: no database access.

    Returns {matches, created, unmatched, segments} where a match is
    {question_id, code, score, answer, refined, flags} and a created entry is
    {question, answer, refined, category, flags, score}.
    """
    segments = segment_transcript(transcript)
    # Score against the stored question text plus its tags (tags act as the
    # keyword shorthand for questions created from earlier transcripts).
    plain = [{
        "question": (q.get("question", "") + " " + q.get("tags", "")),
        "keywords": sorted(tokens(q.get("tags", ""))),
        "_source": q,
    } for q in questions]

    matches, created, unmatched = [], [], []
    for segment in segments:
        question_text = segment["question"].strip()
        answer_text = segment["answer"].strip()
        if not question_text:
            if answer_text:
                unmatched.append({"text": answer_text[:300], "reason": "no question before this text"})
            continue
        item, score = best_match(question_text, plain)
        refined = refine_answer(answer_text)
        if item is not None:
            source = item["_source"]
            matches.append({
                "question_id": source.get("id"),
                "code": source.get("code"),
                "question": source.get("question"),
                "asked": question_text,
                "score": score,
                "answer": answer_text,
                "refined": refined,
                "flags": answer_flags(answer_text),
            })
        else:
            created.append({
                "question": question_text,
                "answer": answer_text,
                "refined": refined,
                "category": infer_category(question_text, answer_text),
                "flags": answer_flags(answer_text),
                "score": score,
            })
    return {"matches": matches, "created": created, "unmatched": unmatched,
            "segments": len(segments)}
