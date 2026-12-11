"use strict";

// Intake page: run intake, watch it, and re-run pages.

const $ = (s) => document.querySelector(s);
let overview = null;
let timer = null;

async function api(path, body) {
  const res = await fetch(path, body === undefined ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let d = res.statusText;
    try { d = (await res.json()).detail || d; } catch (e) {}
    throw new Error(d);
  }
  return res.json();
}

function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  setTimeout(() => t.classList.add("hidden"), 6000);
}

function chosen() {
  return [...document.querySelectorAll("#pages td input:checked")].map((b) => b.value);
}

function updateButtons(running) {
  $("#run").disabled = running;
  $("#rerun").disabled = running || !chosen().length;
}

async function loadOverview() {
  overview = await api("/api/intake");
  const n = overview.new_photos;
  $("#new-photos").textContent = n.length
    ? `${n.length} waiting: ${n.join(", ")}`
    : "None waiting.";
  $("#images-dir").textContent = overview.images_dir;
  const c = overview.counts;
  $("#to-review").textContent = c.amounts + c.categories
    ? `Review ${c.amounts + c.categories} entries` : "Nothing to review";

  $("#problems-box").classList.toggle("hidden", !overview.problems.length);
  $("#problems").replaceChildren(...overview.problems.map((p) => el("li", p)));

  const rec = Object.entries(overview.track_record).filter(([, r]) => r.approved);
  $("#record-box").classList.toggle("hidden", !rec.length);
  $("#record").replaceChildren(...rec.map(([level, r]) => {
    const tr = el("tr");
    tr.append(el("td", level, `lv ${level}`), el("td", `${r.unchanged} of ${r.approved} unchanged`));
    return tr;
  }));
  renderPages();
}

function renderPages() {
  const head = el("tr");
  const all = el("input");
  all.type = "checkbox";
  all.title = "Choose all pages";
  all.addEventListener("change", () => {
    for (const b of document.querySelectorAll("#pages td input:enabled")) b.checked = all.checked;
    updateButtons(timer !== null);
  });
  const th = el("th");
  th.append(all);
  head.append(th, ...["Page", "Photo", "Dates", "Entries", "Approved"].map((t) => el("th", t)));
  $("#pages").replaceChildren(head, ...overview.pages.map((p) => {
    const tr = el("tr");
    const box = el("input");
    box.type = "checkbox";
    box.value = p.page;
    box.disabled = !p.can_rerun;
    box.title = p.can_rerun ? "" : "No saved reading for this page";
    box.setAttribute("aria-label", `Page ${p.number}`);
    box.addEventListener("change", () => updateButtons(timer !== null));
    const td = el("td");
    td.append(box);
    tr.append(td, el("td", p.number), el("td", p.page),
      el("td", p.first ? `${p.first} to ${p.last}` : ""), el("td", p.entries), el("td", p.approved));
    return tr;
  }));
}

// The job's output: "== " starts a step, "! " marks a problem.
function renderJob(job) {
  const started = job.running || job.ok !== null;
  $("#job").classList.toggle("hidden", !started);
  if (!started) return;
  $("#job-title").textContent = job.title + (job.running ? " is running"
    : job.ok ? " finished" : " failed");
  const steps = [];
  for (const line of job.lines) {
    if (line.startsWith("== ")) steps.push({ name: line.slice(3), lines: [] });
    else {
      if (!steps.length) steps.push({ name: "", lines: [] });
      steps[steps.length - 1].lines.push(line);
    }
  }
  $("#job-steps").replaceChildren(...steps.map((s, i) => {
    const li = el("li");
    const last = i === steps.length - 1;
    if (last && job.running) li.append(el("span", undefined, "spinner"), " ");
    if (s.name) li.append(el("b", s.name));
    for (const l of s.lines) {
      li.append(l.startsWith("! ") ? el("p", l.slice(2), "problem") : el("p", l));
    }
    return li;
  }));
}

async function poll() {
  clearTimeout(timer);
  timer = null;
  let job;
  try {
    job = await api("/api/intake/job");
  } catch (e) {                       // the app is restarting: keep trying
    timer = setTimeout(poll, 3000);
    return;
  }
  renderJob(job);
  if (job.running) timer = setTimeout(poll, 1500);
  else await loadOverview();
  updateButtons(job.running);
}

async function start(path, body) {
  try {
    await api(path, body);
    await poll();
    $("#job").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (e) { toast(e.message); }
}

$("#run").addEventListener("click", () => start("/api/intake/run", {}));
$("#rerun").addEventListener("click", () => {
  const names = chosen();
  const pages = overview.pages.filter((p) => names.includes(p.page));
  const sum = (k) => pages.reduce((a, p) => a + p[k], 0);
  if (confirm(`Delete ${sum("entries")} entries on ${pages.length} page(s), `
      + `${sum("approved")} of them approved, and load them again?\n\n`
      + "You will have to review them again. The register is backed up first.")) {
    start("/api/intake/rerun", { pages: names });
  }
});

loadOverview().then(poll).catch((e) => toast("Error: " + e.message));
