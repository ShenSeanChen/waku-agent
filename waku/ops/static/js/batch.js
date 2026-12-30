// A separate dialog survives the dashboard's periodic view refresh.
function batchRubric(item, shared){
  return shared.trim() || (item.rule.trim() ? "" : "Score correctness (6 points), completeness (2) and clarity (2). Accept equivalent answers.");
}

function batchSummary(run){
  return run.models.map(model => {
    const rows = run.rows.filter(row => row.model === model);
    const graded = rows.filter(row => Number.isFinite(row.score));
    const answered = rows.filter(row => row.reply);
    const sum = (items, field) => items.reduce((total, item) => total + (item[field] || 0), 0);
    const ratio = (num, denom) => denom ? num / denom : null;
    const groups = new Map();
    for (const row of graded){
      if (!groups.has(row.row)) groups.set(row.row, []);
      groups.get(row.row).push(row.correct);
    }
    const repeated = [...groups.values()].filter(group => run.repeats > 1 && group.length === run.repeats);
    const stable = repeated.filter(group => group.every(value => value === group[0]));
    return {
      model, average: ratio(sum(graded, "score"), graded.length),
      accuracy: ratio(graded.filter(row => row.correct).length, graded.length),
      coverage: ratio(graded.length, rows.length), stability: ratio(stable.length, repeated.length),
      seconds: ratio(sum(answered, "seconds"), answered.length),
      tokens: sum(rows, "tokens"), cost: sum(rows, "cost"),
      judgeCost: sum(rows, "judge_cost"), judgeTokens: sum(rows, "judge_tokens"),
    };
  });
}

function batchSheets(run){
  const summary = batchSummary(run);
  const details = [["Excel row", "Question", "Reference answer", "Case rule", "Model", "Trial",
    "Reply", "Score", "Correct", "Reason", "Seconds", "Tokens", "Cost (est.)", "Judge tokens",
    "Judge cost (est.)", "Status"]];
  for (const row of run.rows){
    const item = run.cases[row.index];
    details.push([item.row, item.question, item.reference, item.rule, row.model, row.trial,
      row.reply, row.score, row.correct, row.reason, row.seconds, row.tokens, row.cost,
      row.judge_tokens, row.judge_cost, row.error || row.status]);
  }
  const bad = details.filter((detail, index) => !index || detail[8] !== true || detail[7] < run.threshold);
  const ranking = [["Model", "Avg. Score / 10", "Accuracy (%)", "Coverage (%)", "Stability (%)",
    "Avg. Seconds", "Tokens", "Cost (est. USD)", "Judge tokens", "Judge cost (est. USD)"]];
  const percent = value => value == null ? null : +(value * 100).toFixed(2);
  for (const s of summary){
    ranking.push([s.model, s.average == null ? null : +s.average.toFixed(2),
      percent(s.accuracy), percent(s.coverage), percent(s.stability),
      s.seconds == null ? null : +s.seconds.toFixed(3), s.tokens, s.cost, s.judgeTokens, s.judgeCost]);
  }
  return {Summary: ranking, Details: details, "Bad Cases": bad, Configuration: [
    ["Setting", "Value"], ["Dataset", run.name], ["Started", run.started],
    ["Elapsed seconds", run.elapsed], ["Cases", run.cases.length], ["Trials per question", run.repeats],
    ["Referee", run.judge], ["Rubric", run.rubric || "Excel rules; blank rows use: " + batchRubric({rule:""}, "")], ["Low score below", run.threshold],
    ["Accuracy", "Correct verdicts / graded answers"], ["Coverage", "Graded / planned answers"],
    ["Stability", "Agreement on correctness across fully graded repeats, including consistent errors"],
    ["Total estimated USD", summary.reduce((sum, s) => sum + s.cost + s.judgeCost, 0)],
  ]};
}

function batchTable(rows){
  return '<div class="be-scroll"><table>' + rows.map((row, index) => {
    const tag = index ? "td" : "th";
    return "<tr>" + row.map(value => `<${tag}>${esc(value ?? "N/A")}</${tag}>`).join("") + "</tr>";
  }).join("") + "</table></div>";
}

function batchOverview(run, sheets){
  const stats = batchSummary(run);
  const metrics = [["Avg. Score", "average", 10], ["Accuracy", "accuracy", 1],
    ["Avg. Seconds", "seconds"], ["Estimated USD", "cost"]];
  const charts = metrics.map(([title, field, ceiling]) => {
    const max = ceiling || Math.max(...stats.map(s => s[field]), 0.000001);
    const bars = stats.map(s => {
      const value = s[field];
      const label = value == null ? "N/A" : field === "accuracy" ? (100 * value).toFixed(1) + "%" :
        value.toFixed(field === "cost" ? 5 : 2);
      return `<div class="be-bar"><span>${esc(s.model)}</span><progress max="${max}" value="${value ?? 0}"></progress><b>${label}</b></div>`;
    }).join("");
    return `<section><h3>${title}</h3>${bars}</section>`;
  }).join("");
  const distribution = [["Model", "0–<4", "4–<7", "7–<9", "9–10", "Missing"]];
  for (const model of run.models){
    const counts = [0, 0, 0, 0, 0];
    for (const row of run.rows){
      if (row.model !== model) continue;
      const bin = row.score == null ? 4 : [4, 7, 9, 11].findIndex(limit => row.score < limit);
      counts[bin]++;
    }
    distribution.push([model, ...counts]);
  }
  const complete = stats.filter(s => s.coverage === 1);
  const best = complete.length ? Math.max(...complete.map(s => s.average)) : null;
  const leaders = complete.filter(s => s.average === best).map(s => s.model);
  return `<h2>${esc(run.name)}</h2>
    <p>${run.cases.length} cases · ${run.repeats} trial(s) · Referee ${esc(run.judge)} · ${run.elapsed}s</p>
    <p>${leaders.length ? "Highest average with full coverage · " + esc(leaders.join(", ")) :
      "No model has full grading coverage yet."} · ${sheets["Bad Cases"].length - 1} cases to review</p>
    ${batchTable(sheets.Summary)}
    <div class="be-grid">${charts}</div>
    <h3>Score distribution</h3>${batchTable(distribution)}
    <p>Accuracy uses graded answers. Stability measures agreement across completed repeats. Costs use model price estimates.</p>`;
}

async function openBatchEvaluation(){
  const existing = document.getElementById("batch-evaluation");
  if (existing){ existing.showModal(); return; }
  const dialog = document.createElement("dialog");
  dialog.id = "batch-evaluation";
  dialog.className = "be";
  const models = (D.settings.pinned || []).map(p => p.provider + ":" + p.model);
  const options = models.map(model => `<option value="${esc(model)}">${esc(model)}</option>`).join("");
  const button = (id, label, primary = false) => uiButton(label, {
    level: primary ? "primary" : "secondary", attrs: `id="be-${id}" type="button"`});
  dialog.innerHTML = `<header><h1>Batch evaluation</h1>${button("close", "Back to race")}</header>
    <div class="be-line"><select id="be-history" aria-label="Saved reports"><option value="">Saved reports</option></select>
    ${button("new","New evaluation")}</div>
    <fieldset id="be-form">
    <section><div class="be-line"><h2>Evaluation set</h2>${button("template","Download template")}</div>
    <p>Upload an .xlsx file with these headers in the first row: 评测用例 · 参考答案 · 评分标准. Leave individual rules blank to use the shared rubric.</p>
    <input id="be-file" aria-label="Evaluation set" type="file" accept=".xlsx"><div id="be-preview"></div></section>
    <div class="be-grid"><section><h2>Models</h2>
    ${models.map(model => `<label><input type="checkbox" value="${esc(model)}"> ${esc(model)}</label>`).join("")}
    <label>Referee<select id="be-judge">${options}</select></label></section>
    <section><h2>Scoring</h2>
    <label>Shared rubric · 0–10 (optional)<textarea id="be-rubric" rows="4" placeholder="Leave blank to use the rules in Excel."></textarea></label>
    <p>Excel rules take priority. If both rules are blank, the referee scores correctness (6), completeness (2) and clarity (2).</p>
    <label>Import rubric (.txt or .md)<input type="file" id="be-rules" accept=".txt,.md"></label>
    <div class="be-line"><label>Trials per question<input id="be-repeats" type="number" required min="1" max="10" value="1"></label>
    <label>Flag scores below<input id="be-threshold" type="number" required min="0" max="10" step="0.1" value="7"></label></div></section></div>
    <p id="be-estimate"></p>${button("start", "Run evaluation", true)}</fieldset>
    <p id="be-status" role="status"></p><div id="be-results"></div>`;
  document.body.append(dialog);
  dialog.showModal();
  const field = id => dialog.querySelector("#be-" + id);
  const notify = message => { field("status").textContent = message; };
  const selected = () => [...dialog.querySelectorAll("fieldset input:checked")].map(el => el.value);
  let cases = [], run, busy = false;
  const db = await new Promise((resolve, reject) => {
    const request = indexedDB.open("waku-batch-reports", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("reports", {keyPath:"started"});
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  }).catch(() => null);
  function reports(method, arg){
    return new Promise((resolve, reject) => {
      if (!db) return reject(new Error("Browser storage unavailable. Export your report before closing."));
      const tx = db.transaction("reports", method === "put" ? "readwrite" : "readonly");
      const store = tx.objectStore("reports");
      const request = arg === undefined ? store[method]() : store[method](arg);
      tx.oncomplete = () => resolve(request.result);
      tx.onabort = () => reject(new Error("Report storage failed. Export before closing."));
    });
  }
  async function history(){
    const keys = await reports("getAllKeys");
    field("history").innerHTML = '<option value="">Saved reports</option>';
    for (const key of keys.reverse()) field("history").add(new Option(new Date(key).toLocaleString(), key));
  }
  function download(content, name, mime){
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([content], {type:mime}));
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }
  async function api(action, payload = {}){
    const data = await postJSON("/api/compare/batch", {action, ...payload});
    if (data.error && !["answer", "grade"].includes(action)) throw new Error(data.error);
    return data;
  }
  async function excel(action, sheets){
    try {
      const data = await api(action, {sheets});
      download(Uint8Array.from(atob(data.file), c => c.charCodeAt(0)),
        action === "template" ? "evaluation-template.xlsx" : "evaluation-report.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
    } catch(e){ notify(e.message); }
  }
  field("close").onclick = () => dialog.close();
  field("new").onclick = () => { dialog.remove(); openBatchEvaluation(); };
  field("template").onclick = () => excel("template");
  if (models.includes(compareState.judgeModel)) field("judge").value = compareState.judgeModel;
  function estimate(){
    const count = cases.length * selected().length * Number(field("repeats").value);
    const self = selected().includes(field("judge").value);
    field("estimate").textContent = `${count} answers and up to ${count} grades, plus retries. Keep this tab open.`
      + (self ? " The referee will also grade its own answers." : "");
    field("start").disabled = !count;
  }
  field("form").oninput = estimate;
  field("rules").onchange = async event => {
    const file = event.target.files[0];
    if (file) field("rubric").value = await file.text();
    estimate();
  };
  field("file").onchange = async event => {
    const file = event.target.files[0];
    cases = [];
    field("preview").textContent = "";
    estimate();
    if (!file) return;
    notify("Reading workbook…");
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let text = "";
      for (let i = 0; i < bytes.length; i += 8192) text += String.fromCharCode(...bytes.subarray(i, i + 8192));
      const data = await api("import", {file:btoa(text)});
      if (field("file").files[0] !== file) return;
      cases = data.cases;
      field("preview").innerHTML = batchTable([["Excel row", "Question", "Reference answer", "Case rule"],
        ...cases.slice(0, 3).map(c => [c.row,c.question,c.reference,c.rule])]);
      notify(`${cases.length} cases ready.`);
    } catch(e){ notify(e.message); }
    estimate();
  };
  function showReport(){
    field("form").hidden = true;
    const sheets = batchSheets(run);
    const overview = batchOverview(run, sheets);
    const missing = run.rows.filter(r => r.score == null);
    field("results").innerHTML = `<div class="be-line">
      ${button("xlsx","Export Excel")}${button("html","Export HTML")}
      ${missing.length ? button("retry", "Retry " + missing.length + " missing grades") : ""}</div>
      ${overview}
      <div class="be-line"><h2>Answers</h2>
      <select id="be-filter" aria-label="Filter answers"><option value="all">All answers</option>
      <option value="bad">Bad cases</option><option value="wrong">Incorrect</option>
      <option value="low">Low scores</option><option value="missing">Missing grades</option></select>
      <select id="be-model" aria-label="Filter model"><option value="">All models</option>
      ${run.models.map(m => `<option>${esc(m)}</option>`).join("")}</select></div>
      <div id="be-details"></div><details><summary>Configuration</summary>${batchTable(sheets.Configuration)}</details>`;
    function details(){
      const filter = field("filter").value;
      const model = field("model").value;
      const filtered = run.rows.filter(row => {
        if (model && row.model !== model) return false;
        if (filter === "bad") return row.correct !== true || row.score < run.threshold;
        if (filter === "wrong") return row.correct === false;
        if (filter === "low") return row.score != null && row.score < run.threshold;
        if (filter === "missing") return row.score == null;
        return true;
      });
      const groups = new Map();
      for (const row of filtered){
        if (!groups.has(row.index)) groups.set(row.index, []);
        groups.get(row.index).push([row.model, row.trial, row.reply, row.score, row.correct,
          row.reason || row.error || row.status, row.seconds, row.tokens, row.cost]);
      }
      field("details").innerHTML = Array.from(groups, ([index, entries]) => {
        const item = run.cases[index];
        return `<details open><summary>${index + 1}. ${esc(item.question)}</summary>
          <p>Reference · ${esc(item.reference)}</p><p>${esc(item.rule)}</p>
          ${batchTable([["Model","Trial","Reply","Score","Correct","Reason","Seconds","Tokens","Est. USD"],...entries])}</details>`;
      }).join("") || "No matching answers.";
    }
    details();
    field("model").onchange = field("filter").onchange = details;
    field("xlsx").onclick = () => excel("export", sheets);
    field("html").onclick = () => {
      const content = Object.entries(sheets).slice(1).map(([name, rows]) =>
        `<h2>${name}</h2>${batchTable(rows)}`).join("");
      download(`<!doctype html><meta charset="utf-8"><title>Evaluation report</title>
        <style>body{font:15px system-ui;margin:3%;color:#20312b}table{border-collapse:collapse;width:100%}
        td,th{border:1px solid #ccd4cd;padding:10px;text-align:left;white-space:pre-wrap;min-width:85px}
        td:nth-child(7){min-width:240px}th{background:#eff4ef}.be-scroll{overflow:auto}
        .be-bar{display:grid;grid-template-columns:2fr 1fr 1fr;gap:1em}progress{width:100%}</style>
        <h1>Batch evaluation</h1>${overview}${content}`, "evaluation-report.html", "text/html");
    };
    if (missing.length) field("retry").onclick = () => execute(missing);
  }
  async function execute(rows){
    if (busy) return;
    busy = true;
    field("form").hidden = true;
    field("history").disabled = field("new").disabled = true;
    field("results").innerHTML = '<progress id="be-progress" value="0"></progress>';
    field("progress").max = rows.length;
    const start = performance.now();
    const previous = run.elapsed;
    let storageError = "";
    async function save(){
      run.elapsed = previous + Math.round((performance.now() - start) / 1000);
      try { await reports("put", run); } catch(e){ storageError = e.message; }
    }
    await save();
    for (const [i, row] of rows.entries()){
      const item = run.cases[row.index];
      notify(`Evaluating ${i+1} of ${rows.length} · ${row.model}`);
      row.error = "";
      try {
        if (!row.reply){
          const answer = await api("answer", {model:row.model, question:item.question});
          Object.assign(row, answer);
          if (!row.reply) throw new Error(answer.error || "Empty answer");
          row.status = "Awaiting grade";
          await save();
        }
        const grade = await api("grade", {...item, judge:run.judge, rubric:batchRubric(item, run.rubric), reply:row.reply});
        row.judge_cost = (row.judge_cost || 0) + (grade.judge_cost || 0);
        row.judge_tokens = (row.judge_tokens || 0) + (grade.judge_tokens || 0);
        if (grade.error || !Number.isFinite(grade.score)) throw new Error(grade.error || "Missing grade");
        row.score = grade.score;
        row.correct = grade.correct;
        row.reason = grade.reason;
        row.status = "Graded";
      } catch(e){
        row.status = row.reply ? "Judge failed" : "Answer failed";
        row.error = row.status + " · " + e.message;
      }
      field("progress").value = i + 1;
      await save();
    }
    busy = false;
    field("history").disabled = field("new").disabled = false;
    notify(storageError || "Evaluation finished. Saved in this browser.");
    showReport();
    await history().catch(e => notify(e.message));
  }
  field("history").onchange = async () => {
    const key = field("history").value;
    if (!key || busy) return;
    const saved = await reports("get", key);
    if (!saved || busy || key !== field("history").value) return;
    run = saved;
    notify("");
    showReport();
  };
  field("start").onclick = () => {
    if (busy || !field("repeats").reportValidity() || !field("threshold").reportValidity()) return;
    run = {name:field("file").files[0].name, started:new Date().toISOString(), elapsed:0,
      repeats:Number(field("repeats").value), threshold:Number(field("threshold").value),
      models:selected(), judge:field("judge").value, rubric:field("rubric").value.trim(), cases, rows:[]};
    for (const [index, item] of cases.entries()){
      for (const model of run.models){
        for (let trial = 1; trial <= run.repeats; trial++){
          run.rows.push({index, row:item.row, trial, model, status:"Pending"});
        }
      }
    }
    execute(run.rows);
  };
  estimate();
  await history().catch(e => notify(e.message));
}
