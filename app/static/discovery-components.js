/* Dev Lead Q&A tab: the questions a QE engineer asks the development lead
   while planning the in-house QA solution (browser + desktop smoke /
   regression / functional testing to replace TestComplete).

   Every question carries: why ask it, what a complete answer looks like
   (expected answer), how TestComplete behaves today, what TestForge already
   does, and the answer actually received. Paste a meeting transcript into
   the transcript panel and the server matches each spoken question to a
   stored question, refines the following answer, and saves everything in
   the database — questions it cannot match become new catalogue entries
   instead of being forced onto the nearest one. Previous answers are never
   overwritten silently: each save appends to the question's history.

   Loaded before index.html's inline script, like the other components. */

const DISCOVERY_STATUSES = ["not-asked", "asked", "answered", "gap", "risk"];
const DISCOVERY_PRIORITIES = ["must", "should", "nice"];

function discoveryDownload(filename, text, mime) {
  const blob = new Blob([text], { type: mime || "text/plain" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const DISC_INPUT = "w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-xs text-slate-100";
const DISC_LABEL = "text-[10px] font-bold tracking-widest text-slate-400";

function DiscoveryField({ label, value, onChange, rows }) {
  return e("label", { className: "block space-y-1" },
    e("span", { className: DISC_LABEL }, label),
    e("textarea", { className: DISC_INPUT, rows: rows || 2, value: value || "",
      onChange: (ev) => onChange(ev.target.value) }));
}

function DiscoveryQuestionCard({ q, onSaved, onDeleted, simple }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState({
    why_ask: q.why_ask || "", expected_answer: q.expected_answer || "",
    current_behavior: q.current_behavior || "", testforge_today: q.testforge_today || "",
    devlead_answer: q.devlead_answer || "", refined_answer: q.refined_answer || "",
    tags: q.tags || "",
  });
  const [status, setStatus] = useState(q.status);
  const [priority, setPriority] = useState(q.priority);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);

  // Keep the draft in step when a transcript import refreshes the list.
  useEffect(() => {
    setDraft({ why_ask: q.why_ask || "", expected_answer: q.expected_answer || "",
      current_behavior: q.current_behavior || "", testforge_today: q.testforge_today || "",
      devlead_answer: q.devlead_answer || "", refined_answer: q.refined_answer || "",
      tags: q.tags || "" });
    setStatus(q.status); setPriority(q.priority);
  }, [q.updated_at, q.refined_answer, q.devlead_answer]);

  const set = (field) => (value) => setDraft((d) => ({ ...d, [field]: value }));

  async function save() {
    setBusy(true); setNote("");
    try {
      const saved = await API.patch(`/api/discovery/questions/${q.id}`, {
        ...draft, status, priority,
      });
      setNote("Saved ✓ (previous answers stay in History below.)");
      if (onSaved) onSaved(saved);
    } catch (err) {
      setNote("Save failed: " + err.message);
    }
    setBusy(false);
  }

  const history = q.history || [];
  return e("div", { className: "bg-slate-900 border border-slate-800 rounded-2xl p-4 space-y-2" },
    e("div", { className: "flex flex-wrap items-center gap-2" },
      e("span", { className: "text-[10px] font-mono font-bold px-2 py-0.5 rounded bg-indigo-950 border border-indigo-800 text-indigo-300" }, q.code),
      e("span", { className: "text-[9px] px-2 py-0.5 rounded-full bg-slate-800 border border-slate-700 text-slate-300" }, q.category),
      e("span", { className: "text-[9px] px-2 py-0.5 rounded-full border " + (q.priority === "must" ? "bg-red-950/60 border-red-800 text-red-200" : q.priority === "nice" ? "bg-slate-800 border-slate-700 text-slate-400" : "bg-amber-950/60 border-amber-800 text-amber-200") }, q.priority.toUpperCase()),
      q.source && q.source !== "catalogue" && e("span", { className: "text-[9px] px-2 py-0.5 rounded-full bg-emerald-950 border border-emerald-800 text-emerald-300" }, "FROM " + String(q.source).toUpperCase()),
      e("span", { className: "flex-1" }),
      e("select", { "aria-label": "Status for " + q.code, value: status, className: "bg-slate-950 border border-slate-700 rounded-lg px-2 py-1 text-[10px]",
        onChange: (ev) => setStatus(ev.target.value) },
        DISCOVERY_STATUSES.map((s) => e("option", { key: s, value: s }, s))),
      e("select", { "aria-label": "Priority for " + q.code, value: priority, className: "bg-slate-950 border border-slate-700 rounded-lg px-2 py-1 text-[10px]",
        onChange: (ev) => setPriority(ev.target.value) },
        DISCOVERY_PRIORITIES.map((s) => e("option", { key: s, value: s }, s)))),
    e("button", { type: "button", onClick: () => setOpen(!open), className: "w-full text-left" },
      e("p", { className: "text-sm font-bold text-slate-100" }, (open ? "▼ " : "▶ ") + q.question)),
    (q.status === "answered" && q.refined_answer && !open) && e("p", { className: "text-xs text-slate-300 bg-slate-950/70 border border-slate-800 rounded-lg p-3" },
      e("span", { className: "font-bold text-emerald-300" }, "Refined answer: "), q.refined_answer),
    open && e("div", { className: "space-y-3 pt-1" },
      e(DiscoveryField, { label: simple ? "WHY ASK THIS" : "WHY ASK THIS — THE TRAP A VAGUE ANSWER HIDES", value: draft.why_ask, onChange: set("why_ask"), rows: 2 }),
      e(DiscoveryField, { label: simple ? "WHAT TO LISTEN FOR IN THE ANSWER" : "EXPECTED ANSWER — WHAT A COMPLETE ANSWER CONTAINS", value: draft.expected_answer, onChange: set("expected_answer"), rows: 3 }),
      !simple && e("div", { className: "grid md:grid-cols-2 gap-3" },
        e(DiscoveryField, { label: "TESTCOMPLETE TODAY (BASELINE)", value: draft.current_behavior, onChange: set("current_behavior"), rows: 3 }),
        e(DiscoveryField, { label: "TESTFORGE TODAY (EVIDENCE)", value: draft.testforge_today, onChange: set("testforge_today"), rows: 3 })),
      e(DiscoveryField, { label: simple ? "LEAD'S ANSWER / NOTES FROM THE DISCUSSION" : "DEV LEAD ANSWER — AS RECEIVED / PASTED FROM TRANSCRIPT", value: draft.devlead_answer, onChange: set("devlead_answer"), rows: 3 }),
      e(DiscoveryField, { label: "REFINED ANSWER — CLEANED, READY TO SHARE", value: draft.refined_answer, onChange: set("refined_answer"), rows: 3 }),
      !simple && e("label", { className: "block space-y-1" },
        e("span", { className: DISC_LABEL }, "TAGS / KEYWORDS (HELP TRANSCRIPT MATCHING)"),
        e("input", { className: DISC_INPUT, value: draft.tags, onChange: (ev) => set("tags")(ev.target.value) })),
      history.length > 0 && e("div", { className: "space-y-1" },
        e("p", { className: DISC_LABEL }, `ANSWER HISTORY (${history.length}) — NOTHING IS OVERWRITTEN`),
        history.slice(-5).map((h, i) => e("p", { key: i, className: "text-[10px] text-slate-400 bg-slate-950/70 border border-slate-800 rounded-lg p-2" },
          (h.at ? String(h.at).slice(0, 16).replace("T", " ") + " · " : "") + (h.source || ""),
          h.refined ? e("span", { className: "block text-slate-300 mt-0.5" }, h.refined) : null))),
      e("div", { className: "flex flex-wrap items-center gap-2" },
        e("button", { type: "button", disabled: busy, onClick: save,
          className: "text-[11px] font-bold px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50" },
          busy ? "SAVING…" : "SAVE ANSWER"),
        e("span", { className: "flex-1" }),
        confirmDelete
          ? e("span", { className: "flex items-center gap-2" },
              e("span", { className: "text-[11px] text-red-300" }, "Delete permanently?"),
              e("button", { type: "button", className: "text-[10px] font-bold px-3 py-1.5 rounded-lg bg-red-800 hover:bg-red-700",
                onClick: async () => { try { await API.del(`/api/discovery/questions/${q.id}`); if (onDeleted) onDeleted(q.id); } catch (_) {} } }, "YES, DELETE"),
              e("button", { type: "button", className: "text-[10px] font-bold px-3 py-1.5 rounded-lg bg-slate-800 border border-slate-700",
                onClick: () => setConfirmDelete(false) }, "KEEP"))
          : e("button", { type: "button", className: "text-[10px] font-bold px-3 py-1.5 rounded-lg bg-slate-800 border border-slate-700 text-slate-400",
              onClick: () => setConfirmDelete(true) }, "DELETE")),
      note && e("p", { className: "text-[11px] " + (note.includes("failed") ? "text-red-300" : "text-emerald-300") }, note)));
}

function DiscoveryTab() {
  const [questions, setQuestions] = useState([]);
  const [stats, setStats] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [questionMode, setQuestionMode] = useState("simple");
  const [includeExportGuidance, setIncludeExportGuidance] = useState(true);
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [transcriptTitle, setTranscriptTitle] = useState("");
  const [transcript, setTranscript] = useState("");
  const [busy, setBusy] = useState(false);
  const [importResult, setImportResult] = useState(null);
  const [newQuestion, setNewQuestion] = useState("");
  const [newCategory, setNewCategory] = useState("Variables & parameters");
  const [newPriority, setNewPriority] = useState("should");

  async function load() {
    setLoading(true); setError("");
    try {
      const [list, totals] = await Promise.all([
        API.get("/api/discovery/questions"), API.get("/api/discovery/stats"),
      ]);
      setQuestions(list.questions || []);
      setStats(totals);
    } catch (err) {
      setError("Could not load the discovery catalogue: " + err.message);
    }
    setLoading(false);
  }
  useEffect(() => { load(); }, []);

  async function importTranscript() {
    if (!transcript.trim()) return;
    setBusy(true); setImportResult(null);
    try {
      const result = await API.post("/api/discovery/transcripts", {
        title: transcriptTitle.trim() || "Meeting transcript", transcript,
      });
      setImportResult(result);
      await load();
    } catch (err) {
      setImportResult({ error: "Import failed: " + err.message });
    }
    setBusy(false);
  }

  async function addQuestion() {
    if (!newQuestion.trim()) return;
    setBusy(true);
    try {
      await API.post("/api/discovery/questions", {
        question: newQuestion.trim(), category: newCategory, priority: newPriority,
      });
      setNewQuestion("");
      await load();
    } catch (err) {
      setError("Could not add the question: " + err.message);
    }
    setBusy(false);
  }

  async function exportAs(format) {
    try {
      const level = questionMode === "simple" ? "simple" : "detailed";
      const endpoint = `/api/discovery/export?format=${format}&level=${level}&include_details=${includeExportGuidance}`;
      if (format === "pdf" || format === "docx") {
        const response = await fetch(endpoint);
        if (!response.ok) throw new Error(format.toUpperCase() + " export failed (" + response.status + ")");
        const blob = await response.blob();
        const url = URL.createObjectURL(blob); const a = document.createElement("a");
        a.href = url; a.download = `dev-lead-${level}-questions.${format}`; a.click(); URL.revokeObjectURL(url);
      } else { const text = await API.get(endpoint); discoveryDownload(`dev-lead-${level}-questions.${format}`, text,
        format === "csv" ? "text/csv" : "text/markdown"); }
    } catch (err) {
      setError("Export failed: " + err.message);
    }
  }

  const categories = stats && stats.categories ? stats.categories : [];
  const visible = questions.filter((q) => {
    if (questionMode === "simple" && !String(q.code || "").startsWith("SIMPLE-")) return false;
    if (questionMode === "detailed" && String(q.code || "").startsWith("SIMPLE-")) return false;
    if (category && q.category !== category) return false;
    if (statusFilter && q.status !== statusFilter) return false;
    if (search) {
      const needle = search.toLowerCase();
      const hay = `${q.code} ${q.question} ${q.tags || ""} ${q.refined_answer || ""}`.toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    return true;
  });

  return e("div", { className: "space-y-4" },
    e("div", { className: "bg-slate-900 p-5 rounded-3xl border border-slate-800 space-y-2" },
      e("div", { className: "flex justify-between items-start gap-2 flex-wrap" },
        e("div", { className: "space-y-1" },
          e("h2", { className: "font-bold text-lg text-indigo-300" }, "Dev Lead Q&A ❓"),
          e("p", { className: "text-[11px] text-slate-400 max-w-2xl" },
            "Use the simple questions as a QA automation engineer speaking with the development lead: ask what the new solution should let testers do, then record the lead's answer. Switch to detailed questions when you need the technical follow-up. Exports include the selected question set.")),
      questionMode === "simple" && e("p", { className: "text-[11px] text-emerald-200 bg-emerald-950/40 border border-emerald-900 rounded-lg p-3" }, "These are conversation prompts, not an interview of you. Ask the lead the question as written; the guidance shows what to clarify, and the answer field is for notes from that discussion."),
        stats && e("span", { className: "fast-badge whitespace-nowrap" },
          `${stats.answered} / ${stats.total} ANSWERED`)),
      stats && e("div", { className: "flex flex-wrap gap-1.5 pt-1" },
        Object.entries(stats.by_category || {}).map(([name, count]) =>
          e("span", { key: name, className: "text-[9px] px-2 py-1 rounded-full bg-slate-800 border border-slate-700 text-slate-300" }, `${name} · ${count}`)),
        e("span", { className: "text-[9px] px-2 py-1 rounded-full bg-slate-800 border border-slate-700 text-slate-300" },
          `${stats.transcripts || 0} transcript(s) imported`))),
    e("div", { className: "bg-slate-900 border border-emerald-900 rounded-2xl p-4 space-y-2" },
      e("h3", { className: "text-sm font-bold text-emerald-300" }, "🎙 Paste the meeting transcript — answers are matched & saved"),
      e("p", { className: "text-[11px] text-slate-400" },
        "Paste the transcript exactly as you received it. “Name: …” speaker turns, Q:/A: markers and timestamps all work. Each spoken question is matched to the catalogue below; the answer after it is refined and stored on that question. Questions with no match become new entries — nothing is forced onto the wrong question, and earlier answers stay in each question's history."),
      e("input", { className: DISC_INPUT, placeholder: "Meeting title — e.g. Dev lead discovery, 16 Dec 2026",
        value: transcriptTitle, onChange: (ev) => setTranscriptTitle(ev.target.value), "aria-label": "Transcript title" }),
      e("textarea", { className: DISC_INPUT, rows: 8, "aria-label": "Meeting transcript",
        placeholder: "QE: When a recording writes a new global value, do we keep the previous one?\nDev Lead: Yes — the store keeps current and previous, with the run that changed it…",
        value: transcript, onChange: (ev) => setTranscript(ev.target.value) }),
      e("div", { className: "flex flex-wrap items-center gap-2" },
        e("button", { type: "button", disabled: busy || !transcript.trim(), onClick: importTranscript,
          className: "text-[11px] font-bold px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50" },
          busy ? "MATCHING…" : "ANALYSE TRANSCRIPT & SAVE TO DATABASE"),
        e("button", { type: "button", onClick: () => setTranscript(""), className: "text-[10px] font-bold px-3 py-2 rounded-lg bg-slate-800 border border-slate-700" }, "CLEAR")),
      importResult && (importResult.error
        ? e("p", { role: "alert", className: "text-xs text-red-300" }, importResult.error)
        : e("div", { className: "text-xs space-y-1 bg-slate-950/70 border border-slate-800 rounded-xl p-3" },
            e("p", { className: "font-bold text-emerald-300" },
              `Saved ✓ ${importResult.matched_count} matched · ${importResult.created_count} new · ${importResult.unmatched_count} unmatched segment(s)`),
            (importResult.matched || []).map((m, i) =>
              e("p", { key: "m" + i, className: "text-slate-300" },
                e("span", { className: "font-mono text-indigo-300" }, m.code), ` (match ${Math.round((m.score || 0) * 100)}%) — `, m.refined || "(asked, no answer yet)"))),
            (importResult.created || []).map((c, i) =>
              e("p", { key: "c" + i, className: "text-slate-300" },
                e("span", { className: "font-mono text-emerald-300" }, c.code), " NEW — ", c.question))),
      importResult && importResult.unmatched && importResult.unmatched.length > 0 && e("p", { className: "text-[10px] text-amber-300" },
        "Unmatched segments (discussion with no question) were kept in the import record, not turned into questions.")),
    e("div", { className: "bg-slate-900 border border-slate-800 rounded-2xl p-4 space-y-2" },
      e("h3", { className: "text-sm font-bold text-slate-200" }, "Add a question by hand"),
      e("div", { className: "flex flex-wrap gap-2" },
        e("input", { className: "flex-1 min-w-[220px] bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-xs",
          placeholder: "Question to ask the dev lead…", value: newQuestion,
          onChange: (ev) => setNewQuestion(ev.target.value), "aria-label": "New question" }),
        e("select", { className: "bg-slate-950 border border-slate-700 rounded-lg px-2 py-2 text-xs", value: newCategory,
          onChange: (ev) => setNewCategory(ev.target.value), "aria-label": "New question category" },
          categories.map((c) => e("option", { key: c, value: c }, c))),
        e("select", { className: "bg-slate-950 border border-slate-700 rounded-lg px-2 py-2 text-xs", value: newPriority,
          onChange: (ev) => setNewPriority(ev.target.value), "aria-label": "New question priority" },
          DISCOVERY_PRIORITIES.map((p) => e("option", { key: p, value: p }, p))),
        e("button", { type: "button", disabled: busy || !newQuestion.trim(), onClick: addQuestion,
          className: "text-[11px] font-bold px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50" }, "ADD QUESTION"))),
    e("div", { className: "flex flex-wrap gap-2 items-center" },
      e("button", { type: "button", onClick: () => setQuestionMode("simple"), className: "text-[10px] font-bold px-3 py-2 rounded-lg border " + (questionMode === "simple" ? "bg-emerald-700 border-emerald-500" : "bg-slate-800 border-slate-700") }, "SIMPLE QUESTIONS"),
      e("button", { type: "button", onClick: () => setQuestionMode("detailed"), className: "text-[10px] font-bold px-3 py-2 rounded-lg border " + (questionMode === "detailed" ? "bg-indigo-700 border-indigo-500" : "bg-slate-800 border-slate-700") }, "ALL DETAILED QUESTIONS"),
      e("input", { className: "flex-1 min-w-[180px] bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-xs",
        placeholder: "Search questions, codes, tags…", value: search,
        onChange: (ev) => setSearch(ev.target.value), "aria-label": "Search questions" }),
      e("select", { className: "bg-slate-950 border border-slate-700 rounded-lg px-2 py-2 text-xs", value: category,
        onChange: (ev) => setCategory(ev.target.value), "aria-label": "Filter by category" },
        e("option", { value: "" }, "All categories"),
        categories.map((c) => e("option", { key: c, value: c }, c))),
      e("select", { className: "bg-slate-950 border border-slate-700 rounded-lg px-2 py-2 text-xs", value: statusFilter,
        onChange: (ev) => setStatusFilter(ev.target.value), "aria-label": "Filter by status" },
        e("option", { value: "" }, "All statuses"),
        DISCOVERY_STATUSES.map((s) => e("option", { key: s, value: s }, s))),
      e("button", { type: "button", onClick: load, className: "text-[10px] font-bold px-3 py-2 rounded-lg bg-slate-800 border border-slate-700" }, "REFRESH"),
      e("button", { type: "button", onClick: () => exportAs("md"), className: "text-[10px] font-bold px-3 py-2 rounded-lg bg-slate-800 border border-slate-700" }, "EXPORT .MD"),
      e("button", { type: "button", onClick: () => exportAs("csv"), className: "text-[10px] font-bold px-3 py-2 rounded-lg bg-slate-800 border border-slate-700" }, "EXPORT .CSV"),
      e("button", { type: "button", onClick: () => exportAs("pdf"), className: "text-[10px] font-bold px-3 py-2 rounded-lg bg-slate-800 border border-slate-700" }, "EXPORT PDF"),
      e("button", { type: "button", onClick: () => exportAs("docx"), className: "text-[10px] font-bold px-3 py-2 rounded-lg bg-slate-800 border border-slate-700" }, "EXPORT WORD"),
      e("label", { className: "flex items-center gap-2 text-[10px] text-slate-300 px-2" },
        e("input", { type: "checkbox", checked: includeExportGuidance, onChange: (ev) => setIncludeExportGuidance(ev.target.checked) }),
        "Include expected answers and detailed context (PDF / MD / Word)")),
    loading && e("p", { className: "text-sm text-slate-400" }, "Loading the catalogue…"),
    error && e("p", { role: "alert", className: "text-xs text-red-300 bg-red-950/40 border border-red-800/50 rounded-xl p-3" }, error),
    !loading && visible.length === 0 && e("p", { className: "text-sm text-slate-400" },
      "No questions match. Clear the filters, or add one above."),
    e("div", { className: "space-y-3" },
      visible.map((q) => e(DiscoveryQuestionCard, {
        key: q.id, q, simple: questionMode === "simple",
        onSaved: (saved) => setQuestions((list) => list.map((x) => x.id === saved.id ? saved : x)),
        onDeleted: (id) => setQuestions((list) => list.filter((x) => x.id !== id)),
      }))));
}

window.DiscoveryTab = DiscoveryTab;
