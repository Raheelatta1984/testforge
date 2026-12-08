/* Project archive inventory and receipt-gated import; no uploaded source is run. */
function ProjectMigration({project, demo}) {
  const [file, setFile] = useState(null), [report, setReport] = useState(null);
  const [drafts, setDrafts] = useState({}), [saved, setSaved] = useState({});
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [pollError, setPollError] = useState('');
  const generation = useRef(0);
  useEffect(() => { generation.current++; setReport(null); setDrafts({}); setSaved({}); setError(''); setBusy(false); }, [project && project.id]);
  const scan = async () => {
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) { setError('ZIP exceeds 8 MiB'); return; }
    const version = ++generation.current;
    setBusy(true); setError(''); setReport(null); setDrafts({}); setSaved({});
    try {
      const data = await apiRequest('/api/imports/project-archive', {method:'POST', headers:{'Content-Type':'application/zip'}, body:file});
      if (version === generation.current) setReport(data);
    } catch (err) { if (version === generation.current) setError(err.message); }
    finally { if (version === generation.current) setBusy(false); }
  };
  const payload = row => ({project_id:project.id, name:row.preview.name, tags:'imported,testcomplete-migration',
    steps:row.preview.steps, ...(row.preview.execution_plan ? {execution_plan:row.preview.execution_plan} : {})});
  const test = async (row, index) => {
    setError(''); setPollError('');
    const version = generation.current;
    setBusy(true);
    try {
      const d = await API.post('/api/imports/test', payload(row));
      if (version === generation.current) setDrafts(old => ({...old, [index]:d}));
    } catch(err) { if (version === generation.current) setError(err.message); }
    finally { if (version === generation.current) setBusy(false); }
  };
  const active = Object.entries(drafts).find(([,d]) => ['queued','running'].includes(d.status));
  useEffect(() => {
    if (!active) return;
    let cancelled = false, timer;
    const poll = async () => {
      try {
        const d = await API.get('/api/imports/tests/' + active[1].id);
        if (!cancelled) { setPollError(''); setDrafts(old => ({...old, [active[0]]:d})); }
      } catch(err) { if (!cancelled) setPollError('Status unavailable: ' + err.message + '. Retrying.'); }
      if (!cancelled) timer = setTimeout(poll, 1000);
    };
    timer = setTimeout(poll, 300);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [active && active[0], active && active[1].id, active && active[1].status]);
  const save = async (row, index) => {
    setBusy(true); setError(''); const version = generation.current;
    try {
      const result = await API.post('/api/imports/save', {...payload(row), draft_id:drafts[index].id});
      if (version === generation.current) setSaved(old => ({...old,[index]:result}));
    } catch(err) { if (version === generation.current) setError(err.message); }
    finally { if (version === generation.current) setBusy(false); }
  };
  const bar = (label, value, max) => e('div', {className:'space-y-1'},
    e('p', {className:'text-xs text-slate-300'}, label + ' · ' + value + '/' + max),
    e('progress', {'aria-label':label, value, max:Math.max(max, 1), className:'w-full'}));
  return e('section', {className:'max-w-5xl mx-auto space-y-4'},
    e('h2', {className:'text-xl font-bold text-indigo-300'}, 'TestComplete project migration'),
    e('p', {className:'text-sm text-slate-300'}, 'Inventory a ZIP, review each file and statically validated recording, then run and save supported recordings one at a time.'),
    e('p', {className:'text-xs text-amber-300'}, 'Native TestComplete projects, keyword recordings, object maps, variables and execution plans are not converted automatically. Export supported step tables (CSV/XLSX) or canonical JSON for testing. No visual baseline comparison is performed. Unsupported files require manual review.'),
    e('p', {className:'text-xs text-amber-300'}, (demo ? 'Public demo is shared: use synthetic data only. ' : '') + 'Remove credentials and sensitive data before upload. Testing can change the target application; use an authorised non-production environment. Archive previews are not persisted and are lost on leaving this tab.'),
    e('p', {className:'text-xs text-slate-400'}, project ? 'Active project: ' + project.name : 'Select a project in Projects before testing or saving.'),
    e('label', {className:'block text-xs'}, 'Project ZIP (max 8 MiB, 200 entries)',
      e('input', {type:'file', accept:'.zip,application/zip', className:'block mt-2', onChange:ev=>{generation.current++;setBusy(false);setFile(ev.target.files[0] || null);setReport(null);setDrafts({});setSaved({});setError('');}})),
    e('button', {className:'key-btn', disabled:busy || !file, onClick:scan}, busy && !report ? 'INSPECTING…' : 'INSPECT PROJECT ZIP'),
    busy && !report && e('p', {role:'status',className:'text-xs text-slate-400'}, 'Inspecting archive; file totals appear when scanning finishes.'),
    error && e('p', {role:'alert',className:'text-red-300 text-xs'}, error),
    pollError && e('p', {role:'status',className:'text-amber-300 text-xs'}, pollError),
    report && e('div', {className:'space-y-3'},
      bar('Files inventoried', report.total_files, report.total_files),
      e('p', {className:'text-xs text-slate-400'}, report.ready_recordings + ' candidate recording(s) ready for testing; remaining files need manual review. This count is not migration completion.'),
      bar('Candidate recordings saved after a passing test', Object.keys(saved).length, report.ready_recordings),
      report.files.map((row,index) => {
        const d = drafts[index], preview = row.preview, isRunning = d && ['queued','running'].includes(d.status);
        const stepResults = d && d.result && d.result.cases && d.result.cases[0] && d.result.cases[0].attempts && d.result.cases[0].attempts[0] && d.result.cases[0].attempts[0].steps || [];
        return e('div', {key:index,className:'bg-slate-900 border border-slate-700 p-4 rounded-xl space-y-2'},
          e('h3', {className:'font-bold text-sm break-all'}, row.path),
          e('p', {className:'text-xs text-slate-400'}, row.status === 'ready_for_test' ? 'Static validation passed · not yet tested' : 'Manual review required · ' + row.reason),
          row.variables_notice && e('p', {className:'text-xs text-amber-300'}, row.variables_notice),
          preview && e(React.Fragment, null,
            (preview.diagnostics || []).map((diag,i)=>e('p',{key:i,className:'text-xs text-amber-300'}, diag.severity + ' · line ' + diag.line + ': ' + diag.message)),
            bar('Steps statically parsed', preview.steps.length, preview.steps.length),
            e('ol', {className:'text-xs text-slate-300 list-decimal pl-5 space-y-1'}, preview.steps.map((step,i)=> {
              const matches = stepResults.filter(s=>s.stage === 'steps' && s.step === i+1);
              const status = matches.length ? matches.some(s=>s.status !== 'passed') ? 'failed' : matches.length < (step.repeat_count || 1) ? 'partially run' : 'passed' : 'not run';
              return e('li', {key:i}, (step.label || step.action) + ' · ' + status);
            })),
            row.status === 'ready_for_test' && e('div', {className:'flex flex-wrap gap-2'},
              e('button', {className:'key-btn',disabled:busy || !!active || !project,onClick:()=>test(row,index)}, d ? 'RE-TEST RECORDING' : 'TEST RECORDING'),
              e('button', {className:'key-btn',disabled:busy || !!active || !d || d.status !== 'passed' || !!saved[index],onClick:()=>save(row,index)}, 'SAVE TESTED RECORDING')),
            d && e('div', {className:'space-y-1'},
              bar('Draft test progress (%)', d.percent || 0, 100),
              e('p',{className:'text-xs text-slate-300'}, 'Test status: ' + d.status + (d.error ? ' · ' + d.error : '')),
              isRunning && e('button',{className:'key-btn',onClick:async()=>{try {await API.post('/api/imports/tests/'+d.id+'/cancel',{});} catch(err){setError(err.message);}}},'CANCEL TEST')),
            saved[index] && e('p',{className:'text-xs text-emerald-300'}, 'Saved · ' + (saved[index].publish_message || (saved[index].published ? 'Published' : 'Publication not confirmed'))),
            e('p',{className:'text-xs text-slate-500'}, 'Test status reflects the first case/attempt only. Replay validates authored actions and assertions; it does not compare TestComplete screenshots.')));
      })));
}
