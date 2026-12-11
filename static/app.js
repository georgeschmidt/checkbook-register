"use strict";

// Review page. Two steps: Totals (make the running balance match),
// then Categories (confirm the category or splits, then approve).
// No build step, no framework.

const state = {
  entries: [],
  categories: [],
  groups: {},           // category name -> group
  current: null,        // row_uid
  status: "amounts",    // amounts | categories | approved | rejected | all
  view: "marked",       // marked | crop | full
};

const $ = (sel) => document.querySelector(sel);

async function api(path, opts) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (e) {}
    throw new Error(detail);
  }
  return res.status === 204 ? null : res.json();
}

function fmtConfidence(entry, field) {
  const fc = entry.confidence && entry.confidence.fields;
  return fc && fc[field] ? fc[field] : "";
}

const LABELS = { amounts: "Totals", categories: "Categories", approved: "Approved",
                 rejected: "Rejected", all: "All", pushed: "Pushed" };

async function loadAll() {
  const summary = await api("/api/summary");
  // Totals come first; when they're done, move on to the categories.
  if (state.status === "amounts" && !summary.amounts && summary.categories) {
    state.status = "categories";
  }
  const [entries, categories, groups] = await Promise.all([
    api(`/api/entries?status=${state.status}`),
    api("/api/category-names"),
    api("/api/groups"),
  ]);
  state.groups = groups || {};
  state.entries = entries;
  state.categories = categories;
  renderTabs(summary);
  $("#list-label").textContent = LABELS[state.status];
  renderList();

  if (entries.find((e) => e.row_uid === state.current)) {
    select(state.current);                 // keep current selection
  } else if (entries.length) {
    select(entries[0].row_uid);
  } else {
    clearSelection(summary);
  }
}

function renderTabs(summary) {
  for (const b of document.querySelectorAll("#tabs button")) {
    b.classList.toggle("active", b.dataset.view === state.status);
    const n = b.querySelector(".n");
    if (n) n.textContent = summary[b.dataset.view] || 0;
  }
}

function show(view, uid) {
  state.status = view;
  if (uid) state.current = uid;
  return loadAll().catch((err) => flash("Error: " + err.message, true));
}

function clearSelection(summary) {
  state.current = null;
  $("#editor").classList.add("hidden");
  $("#empty").classList.remove("hidden");
  $("#empty").textContent = !summary.amounts && !summary.categories
    ? "Nothing left to review." : `Nothing under ${LABELS[state.status]}.`;
}

function renderList() {
  $("#count").textContent = state.entries.length;
  const ul = $("#entries");
  ul.innerHTML = "";
  for (const e of state.entries) {
    const li = document.createElement("li");
    li.dataset.uid = e.row_uid;
    if (e.row_uid === state.current) li.classList.add("active");
    const flag = (e.balance_ok === 0 ? ' <span class="warn">⚠ balance</span>' : "")
      + (e.needs_date ? ' <span class="warn">⚠ date</span>' : "");
    li.innerHTML =
      `<span class="li-payee">${escapeHtml(e.payee || "(no payee)")}</span>` +
      `<span class="li-meta">p${e.page_sequence}.${e.entry_index} · ` +
      `${escapeHtml(e.amount || "?")}` +
      (state.status === "all" ? ` · ${escapeHtml(LABELS[e.status])}` : "") +
      (e.score ? ` · <span class="lv ${e.score.level}">${e.score.level}</span>` : "") +
      `${flag}</span>`;
    li.addEventListener("click", () => select(e.row_uid));
    ul.appendChild(li);
  }
}

function select(uid) {
  state.current = uid;
  renderList();
  const e = state.entries.find((x) => x.row_uid === uid);
  if (!e) return;

  $("#empty").classList.add("hidden");
  $("#editor").classList.remove("hidden");

  setVal("date", e.date);
  setVal("check_number", e.check_number);
  setVal("payee", e.payee);
  setVal("amount", e.amount);
  setVal("balance", e.balance);
  setVal("amount_kind", e.amount_kind || "");
  setVal("intake_notes", e.intake_notes);
  setVal("adjustment", e.adjustment);
  $("#start-ok-box").checked = false;

  $("#raw-date").textContent = e.raw_date ? `raw: ${e.raw_date}` : "";
  $("#raw-amount").textContent = e.first_amount ? `first read as ${e.first_amount}` : "";
  $("#raw-balance").textContent = e.first_balance ? `first read as ${e.first_balance}` : "";

  markConfidence(e);
  renderScore(e);
  renderSplits(e);
  renderStep(e);
  renderBalanceFlag(e);
  loadImage();
  loadRegion();
  $("#msg").textContent = "";
}

function markConfidence(e) {
  for (const f of ["date", "check_number", "payee", "amount", "balance"]) {
    const input = document.querySelector(`[name="${f}"]`);
    if (!input) continue;
    input.classList.remove("conf-low", "conf-medium", "conf-high");
    const c = fmtConfidence(e, f);
    if (c) input.classList.add(`conf-${c}`);
  }
}

function renderScore(e) {
  const el = $("#score");
  el.classList.toggle("hidden", !e.score);
  if (!e.score) return;
  el.innerHTML = `<b class="lv ${e.score.level}">${e.score.level} confidence</b> `
    + escapeHtml(e.score.why);
}

// --- the two steps ---------------------------------------------------------

function renderStep(e) {
  const amounts = e.status === "amounts";
  const locked = !amounts;
  for (const el of $("#amount-fields").querySelectorAll("input, select")) el.disabled = locked;
  $("#amount-fields").classList.toggle("locked", locked);
  $("#adjustment-field").classList.toggle("hidden", locked && !e.adjustment);
  $("#splits-panel").classList.toggle("hidden", amounts);
  $("#start-ok").classList.toggle("hidden", !(amounts && e.start));
  $("#next").classList.toggle("hidden", !["amounts", "categories"].includes(e.status));
  $("#next").textContent = amounts ? "Lock total »" : "Approve »";
  $("#unlock").classList.toggle("hidden", !["categories", "approved"].includes(e.status));
  $("#reopen").classList.toggle("hidden", !["approved", "rejected"].includes(e.status));
  $("#reject").classList.toggle("hidden", e.status === "rejected");
  $("#save").classList.toggle("hidden", e.status === "rejected");
  renderFixes(amounts ? e.fixes : []);
  updateCheck();
}

function money(text) {               // "1,203.55" -> 120355 cents; NaN if unreadable
  const s = String(text || "").replace(/[$,\s]/g, "");
  return /^[+-]?(\d+\.?\d*|\.\d+)$/.test(s) ? Math.round(parseFloat(s) * 100) : NaN;
}
function fmt(cents) {
  return (cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2 });
}

// Live arithmetic for the Totals step: before + amount (+ adjustment) = balance.
function updateCheck() {
  const e = current();
  const el = $("#check");
  if (!e) return;
  el.classList.toggle("hidden", e.status !== "amounts");
  if (e.status !== "amounts") {
    $("#date-check").classList.add("hidden");
    $("#next").disabled = false;
    return;
  }
  let amount = money(getVal("amount"));
  const kind = getVal("amount_kind");
  if (kind) amount = kind === "debit" ? -Math.abs(amount) : Math.abs(amount);
  const dated = amount === 0 || getVal("date") !== "";
  $("#date-check").classList.toggle("hidden", dated);
  if (amount === 0 && !getVal("balance")) {       // a void with no balance written
    el.textContent = "Voided, with no balance written: nothing to check.";
    $("#next").disabled = false;
    return;
  }
  const balance = money(getVal("balance"));
  const adjText = getVal("adjustment");
  const adj = adjText ? money(adjText) : 0;
  const readable = ![amount, balance, adj].some(Number.isNaN);
  if (e.start) {
    el.innerHTML = "";
    $("#next").disabled = !(readable && dated && $("#start-ok-box").checked);
    return;
  }
  const before = money(e.prev_balance);
  const expected = before + amount + adj;
  const diff = balance - expected;
  const ok = readable && diff === 0;
  const row = (label, v, cls) =>
    `<span>${label}</span><span class="num ${cls || ""}">${Number.isNaN(v) ? "?" : fmt(v)}</span>`;
  el.innerHTML = row("Balance before", before) + row("Amount", amount)
    + (adj ? row("Adjustment", adj) : "") + row("Should be", expected, "sum")
    + row("Written", balance)
    + (ok ? '<b class="good">✓ Matches</b><span></span>' : row("Off by", diff, "bad"));
  $("#next").disabled = !(ok && dated);
}

function renderFixes(fixes) {
  const box = $("#fixes");
  box.innerHTML = "";
  for (const f of fixes) {
    const div = document.createElement("div");
    div.className = "fix";
    if (f.label) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = f.label;
      b.addEventListener("click", () => applyFix(f));
      div.appendChild(b);
    }
    const p = document.createElement("p");
    p.textContent = f.why;
    div.appendChild(p);
    box.appendChild(div);
  }
}

// Every fix is stored at once, so the entries after this one are re-checked.
async function applyFix(f) {
  if (f.goto) { show("amounts", f.goto); return; }
  for (const k of ["amount", "amount_kind", "adjustment"]) {   // never the written balance
    if (k in f) setVal(k, f[k]);
  }
  updateCheck();
  saveAmounts();
}

// --- saving amounts as they change ------------------------------------------

// Each entry is checked against the balance before it, so a changed number is
// stored when you leave the field and the whole list is re-checked.
let saving = Promise.resolve();      // saves run one at a time, in order
let pointerUp = Promise.resolve();   // don't redraw a list halfway through a click

document.addEventListener("pointerdown", () => {
  pointerUp = new Promise((resolve) => {
    for (const type of ["pointerup", "pointercancel"]) {
      document.addEventListener(type, () => setTimeout(resolve), { once: true, capture: true });
    }
  });
}, true);

function saveAmounts() {
  const e = current();
  if (!e || e.status !== "amounts") return saving;
  const body = {};
  for (const k of ["amount", "balance", "amount_kind", "adjustment"]) body[k] = getVal(k);
  if (Number.isNaN(money(body.amount)) || Number.isNaN(money(body.balance))
      || (body.adjustment && Number.isNaN(money(body.adjustment)))) return saving;
  return store(e, body);
}

function saveDate() {
  const e = current();
  if (!e || e.status !== "amounts" || !getVal("date")) return saving;
  return store(e, { date: getVal("date") });
}

function store(e, body) {
  saving = saving.then(async () => {
    const res = await api(`/api/entries/${e.row_uid}/edit`, jsonBody(body));
    if (res.changed.length) await refreshAfterSave(e);
  }).catch((err) => flash("Error: " + err.message, true));
  return saving;
}

// Like loadAll, but leaves whatever is being typed alone.
async function refreshAfterSave(saved) {
  const view = state.status;
  const [summary, entries] = await Promise.all([
    api("/api/summary"), api(`/api/entries?status=${view}`)]);
  await pointerUp;
  if (state.status !== view) return;           // another list was opened meanwhile
  const idx = state.entries.findIndex((x) => x.row_uid === saved.row_uid);
  state.entries = entries;
  renderTabs(summary);
  const now = current();
  if (now) {
    renderList();
    if (now.row_uid === saved.row_uid && now.status !== saved.status) select(now.row_uid);
    renderStep(now);
    renderScore(now);
    renderBalanceFlag(now);
    const date = $("[name=date]");               // "5/11" was completed to a full date
    if (now.row_uid === saved.row_uid && document.activeElement !== date) setVal("date", now.date);
    if (now.row_uid === saved.row_uid) flash("Saved");
    return;
  }
  // Nothing is wrong with it now, so it isn't in this list any more.
  const next = entries[idx] || entries[entries.length - 1];
  state.current = next ? next.row_uid : null;
  if (next) select(next.row_uid); else await loadAll();
  flash(`p${saved.page_sequence}.${saved.entry_index} saved. Nothing left to fix, so it has left Totals.`);
}

// Wait for a save in progress. False if that moved on to another entry, so a
// button never acts on an entry other than the one it was pressed for.
async function settled() {
  const uid = state.current;
  await saving;
  return state.current === uid;
}

function current() { return state.entries.find((x) => x.row_uid === state.current); }

// --- splits editor --------------------------------------------------------

function renderSplits(entry) {
  const box = $("#split-rows");
  box.innerHTML = "";
  const splits = entry.splits && entry.splits.length
    ? entry.splits
    : [{ amount: entry.amount, category: "", notes: "" }];
  for (const s of splits) addSplitRow(s);
  updateTally();
}

function addSplitRow(split) {
  const row = document.createElement("div");
  row.className = "split-row";

  const amount = document.createElement("input");
  amount.name = "split-amount";
  amount.autocomplete = "off";
  amount.inputMode = "decimal";
  amount.placeholder = "0.00";
  amount.value = split && split.amount != null ? split.amount : "";
  amount.addEventListener("input", updateTally);

  const cat = document.createElement("select");
  cat.name = "split-category";
  cat.innerHTML = '<option value="">(none)</option>';
  const names = [...state.categories];       // keep a retired category selectable here
  if (split && split.category && !names.includes(split.category)) names.push(split.category);
  for (const c of names) {
    const opt = document.createElement("option");
    opt.value = c;
    opt.textContent = c;
    if (split && c === split.category) opt.selected = true;
    cat.appendChild(opt);
  }

  const group = document.createElement("span");
  group.className = "split-group";
  const setGroup = () => { group.textContent = state.groups[cat.value] || ""; };
  cat.addEventListener("change", setGroup);
  setGroup();

  const notes = document.createElement("input");
  notes.name = "split-notes";
  notes.autocomplete = "off";
  notes.placeholder = "notes";
  notes.value = split && split.notes ? split.notes : "";

  const del = document.createElement("button");
  del.type = "button";
  del.className = "split-del";
  del.textContent = "✕";
  del.title = "Remove split";
  del.addEventListener("click", () => {
    if (document.querySelectorAll("#split-rows .split-row").length <= 1) return;
    row.remove();
    updateTally();
  });

  row.append(amount, cat, group, notes, del);
  $("#split-rows").appendChild(row);
}

function collectSplits() {
  const rows = document.querySelectorAll("#split-rows .split-row");
  return Array.from(rows).map((row) => ({
    amount: row.querySelector('[name="split-amount"]').value.trim(),
    category: row.querySelector('[name="split-category"]').value || null,
    notes: row.querySelector('[name="split-notes"]').value.trim() || null,
  }));
}

function updateTally() {
  const e = state.entries.find((x) => x.row_uid === state.current);
  const total = e ? parseFloat(e.amount) : NaN;
  let sum = 0;
  for (const row of document.querySelectorAll("#split-rows .split-row")) {
    const v = parseFloat(row.querySelector('[name="split-amount"]').value);
    if (!isNaN(v)) sum += v;
  }
  const el = $("#split-tally");
  const okd = !isNaN(total) && Math.abs(sum - total) < 0.005;
  el.textContent = `Σ ${sum.toFixed(2)} / total ${isNaN(total) ? "?" : total.toFixed(2)}`;
  el.className = "tally " + (okd ? "good" : "bad");
}

function renderBalanceFlag(e) {
  const el = $("#balance-flag");
  if (e.balance_ok === 0) {
    el.textContent = "⚠ running balance does not reconcile";
    el.className = "flag bad";
  } else if (e.balance_ok === 1) {
    el.textContent = "✓ balance reconciles";
    el.className = "flag good";
  } else {
    el.textContent = "balance not checked";
    el.className = "flag";
  }
}

function loadImage() {
  if (!state.current) return;
  const img = $("#crop");
  const route = { marked: "marked", crop: "crop", full: "page" }[state.view];
  img.onerror = () => { img.alt = "no image available"; img.removeAttribute("src"); };
  img.src = `/api/${route}/${state.current}?t=` + Date.now();
  for (const v of ["marked", "crop", "full"]) {
    $(`#view-${v}`).classList.toggle("active", state.view === v);
  }
}

// --- where the entry sits on the page ----------------------------------------

function renderRegion(region) {
  const bar = $("#region-toolbar");
  const sel = $("#region-sections");
  const info = $("#region-info");
  bar.classList.toggle("disabled", !region);
  for (const el of bar.querySelectorAll("select, button")) el.disabled = !region;
  if (!region) {
    sel.value = "auto";
    info.textContent = "ruled lines not found: showing Claude's estimate";
    return;
  }
  sel.value = region.sections == null ? "auto" : String(region.sections);
  const first = region.section + 1;
  const last = region.section + region.span;
  const where = region.span > 1 ? `sections ${first}–${last}` : `section ${first}`;
  const how = region.pin != null ? "moved by you" : (region.sections != null ? "set by you" : "auto");
  info.textContent = `${where} of ${region.section_count} · ${how}`;
}

async function loadRegion() {
  if (!state.current) return;
  const uid = state.current;
  try {
    const res = await api(`/api/layout/${uid}`);
    if (uid === state.current) renderRegion(res.region);
  } catch (err) { renderRegion(null); }
}

async function changeRegion(body) {
  if (!requireCurrent()) return;
  try {
    const res = await api(`/api/entries/${state.current}/layout`, jsonBody(body));
    renderRegion(res.region);
    loadImage();
  } catch (err) { flash("Error: " + err.message, true); }
}

function collectEdits() {
  const out = {
    date: getVal("date"),
    check_number: getVal("check_number"),
    payee: getVal("payee"),
    intake_notes: getVal("intake_notes"),
  };
  if (current().status === "amounts") {
    for (const k of ["amount", "balance", "amount_kind", "adjustment"]) out[k] = getVal(k);
  }
  return out;
}

function splitsBody() {
  return jsonBody({ splits: collectSplits() });
}

function requireCurrent() {
  if (!state.current) {
    flash("No entry selected.", true);
    return false;
  }
  return true;
}

async function storeEdits() {
  const e = current();
  await api(`/api/entries/${e.row_uid}/edit`, jsonBody(collectEdits()));
  if (e.status !== "amounts") {
    await api(`/api/entries/${e.row_uid}/splits`, splitsBody());
  }
}

async function saveEdits() {
  if (!requireCurrent() || !(await settled())) return;
  try {
    await storeEdits();
    await loadAll();
    flash("Saved");
  } catch (err) { flash("Error: " + err.message, true); }
}

let busy = false;                    // a double click or held Enter must not skip an entry
async function next() {
  if (busy || !requireCurrent()) return;
  const step = current().status;
  if (!["amounts", "categories"].includes(step)) return;
  busy = true;
  try {
    if (!(await settled())) return;
    const e = current();
    if (e.status !== step) return;
    await storeEdits();
    if (e.status === "amounts") {
      await api(`/api/entries/${e.row_uid}/lock`, jsonBody({ start_ok: $("#start-ok-box").checked }));
      await advanceAfterAction("Total locked");
    } else {
      await api(`/api/entries/${e.row_uid}/approve`, jsonBody({}));
      await advanceAfterAction("Approved");
    }
  } catch (err) { flash("Error: " + err.message, true); } finally { busy = false; }
}

async function unlock() {
  if (!requireCurrent()) return;
  try {
    const uid = state.current;
    await api(`/api/entries/${uid}/unlock`, jsonBody({}));
    await show("amounts", uid);
    flash("Total unlocked");
  } catch (err) { flash("Error: " + err.message, true); }
}

async function reject() {
  if (!requireCurrent() || !(await settled())) return;
  try {
    await api(`/api/entries/${state.current}/reject`, jsonBody({}));
    advanceAfterAction("Rejected");
  } catch (err) { flash("Error: " + err.message, true); }
}

async function reopen() {
  if (!requireCurrent()) return;
  try {
    await api(`/api/entries/${state.current}/reopen`, jsonBody({}));
    advanceAfterAction("Back in review");
  } catch (err) { flash("Error: " + err.message, true); }
}

async function removeEntry() {
  if (!requireCurrent() || !(await settled())) return;
  const e = state.entries.find((x) => x.row_uid === state.current);
  const label = e ? (e.payee || `p${e.page_sequence}.${e.entry_index}`) : "this entry";
  if (!confirm(`Delete ${label}? This permanently removes the row.`)) return;
  try {
    await api(`/api/entries/${state.current}`, { method: "DELETE" });
    advanceAfterAction("Deleted");
  } catch (err) { flash("Error: " + err.message, true); }
}

// After an action that may remove the current row from the list, select the
// next item (by its old position) instead of jumping to the top.
async function advanceAfterAction(message) {
  const idx = state.entries.findIndex((x) => x.row_uid === state.current);
  const next = state.entries[idx + 1] || state.entries[idx - 1];
  state.current = next ? next.row_uid : null;
  await loadAll();
  flash(message);
}

// --- small helpers --------------------------------------------------------

function jsonBody(obj) {
  return { method: "POST", headers: { "Content-Type": "application/json" },
           body: JSON.stringify(obj) };
}
function setVal(name, v) {
  const el = document.querySelector(`[name="${name}"]`);
  if (el) el.value = v == null ? "" : v;
}
function getVal(name) {
  const el = document.querySelector(`[name="${name}"]`);
  return el ? el.value.trim() : "";
}
function flash(text, isError) {
  const el = $("#msg");
  el.textContent = text;
  el.className = "msg" + (isError ? " error" : " ok");
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// --- wire up --------------------------------------------------------------

for (const b of document.querySelectorAll("#tabs button")) {
  b.addEventListener("click", () => show(b.dataset.view));
}
$("#amount-fields").addEventListener("input", updateCheck);
$("#amount-fields").addEventListener("change", saveAmounts);
$("[name=date]").addEventListener("input", updateCheck);
$("[name=date]").addEventListener("change", saveDate);
$("#start-ok-box").addEventListener("change", updateCheck);
$("#fields").addEventListener("submit", (ev) => {     // Enter does the main action
  ev.preventDefault();
  if (!$("#next").disabled) next();
});
$("#add-split").addEventListener("click", () => {
  // Prefill the new split with whatever amount is still unallocated.
  const e = state.entries.find((x) => x.row_uid === state.current);
  const total = e ? parseFloat(e.amount) : NaN;
  let sum = 0;
  for (const row of document.querySelectorAll("#split-rows .split-row")) {
    const v = parseFloat(row.querySelector('[name="split-amount"]').value);
    if (!isNaN(v)) sum += v;
  }
  const remainder = isNaN(total) ? "" : (total - sum).toFixed(2);
  addSplitRow({ amount: remainder, category: "", notes: "" });
  updateTally();
});
$("#suggest-splits").addEventListener("click", async () => {
  if (!requireCurrent()) return;
  try {
    const res = await api(`/api/entries/${state.current}/suggest-splits`);
    if (!res.splits.length) { flash("No breakdown found in the intake notes.", true); return; }
    $("#split-rows").innerHTML = "";
    for (const s of res.splits) addSplitRow(s);
    updateTally();
    flash("Splits filled from the intake notes: check them, then Save.");
  } catch (err) { flash("Error: " + err.message, true); }
});
$("#save").addEventListener("click", saveEdits);
$("#unlock").addEventListener("click", unlock);
$("#reject").addEventListener("click", reject);
$("#reopen").addEventListener("click", reopen);
$("#delete").addEventListener("click", removeEntry);
$("#region-sections").addEventListener("change", (ev) => {
  const v = ev.target.value;
  changeRegion({ sections: v === "auto" ? null : Number(v) });
});
$("#region-up").addEventListener("click", () => changeRegion({ move: -1 }));
$("#region-down").addEventListener("click", () => changeRegion({ move: 1 }));
$("#region-reset").addEventListener("click", () => changeRegion({ reset_page: true }));
for (const v of ["marked", "crop", "full"]) {
  $(`#view-${v}`).addEventListener("click", () => { state.view = v; loadImage(); });
}

loadAll().catch((err) => flash("Error: " + err.message, true));
