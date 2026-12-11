"use strict";

// Ledger page: one row per split in a Jspreadsheet grid. Category and Notes
// are editable and saved immediately; everything else is read-only here.

const $ = (s) => document.querySelector(s);

// Column layout. `key` is the field in /api/ledger rows.
const COLS = [
  { key: "where",        title: "Page",     width: 62,  readOnly: true },
  { key: "date",         title: "Date",     width: 92,  readOnly: true },
  { key: "check_number", title: "Check #",  width: 64,  readOnly: true },
  { key: "payee",        title: "Payee",    width: 220, readOnly: true },
  { key: "split",        title: "Split",    width: 46,  readOnly: true },
  { key: "amount",       title: "Amount",   width: 88,  readOnly: true, align: "right" },
  { key: "balance",      title: "Balance",  width: 92,  readOnly: true, align: "right" },
  { key: "category",     title: "Category", width: 200, type: "dropdown", autocomplete: true },
  { key: "group",        title: "Group",    width: 90,  readOnly: true },
  { key: "status",       title: "Status",   width: 96,  readOnly: true },
  { key: "confidence",   title: "Confidence", width: 84, readOnly: true },
  { key: "notes",        title: "Notes",    width: 240 },
  { key: "intake_notes", title: "Intake notes", width: 360, readOnly: true },
  { key: "split_uid",    title: "id",       type: "hidden" },
];
const COL = Object.fromEntries(COLS.map((c, i) => [c.key, i]));

let grid = null;          // worksheet instance
let meta = {};            // split_uid -> row (for flags)
let ledger = null;        // last /api/ledger response
let groups = {};          // category -> group
let quiet = false;        // true while we set cells ourselves

async function api(path, opts) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (e) {}
    throw new Error(detail);
  }
  return res.json();
}

function toast(text, isError) {
  const el = $("#toast");
  el.textContent = text;
  el.className = "toast " + (isError ? "error" : "ok");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => el.classList.add("hidden"), isError ? 6000 : 2000);
}

// Shade rows that need attention: no category, or splits not adding up.
function paint() {
  if (!grid) return;
  const n = grid.getData().length;
  for (let y = 0; y < n; y++) {
    const uid = grid.getValueFromCoords(COL.split_uid, y);
    const m = meta[uid];
    if (!m) continue;
    const nocat = !grid.getValueFromCoords(COL.category, y);
    for (let x = 0; x < COLS.length - 1; x++) {
      const td = grid.getCellFromCoords(x, y);
      if (!td) continue;
      td.classList.toggle("badsum", !m.splits_ok);
      td.classList.toggle("nocat", m.splits_ok && nocat);
      if (x === COL.confidence) {
        td.title = m.why || "";
        if (m.confidence) td.classList.add(`score-${m.confidence}`);
      }
    }
  }
}

async function onChange(instance, cell, x, y, value, oldValue) {
  if (quiet) return;
  x = Number(x); y = Number(y);
  const field = x === COL.category ? "category" : x === COL.notes ? "notes" : null;
  if (!field) return;
  const uid = grid.getValueFromCoords(COL.split_uid, y);
  try {
    const res = await api("/api/ledger/split", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ split_uid: uid, [field]: value }),
    });
    if (field === "category") {
      quiet = true;
      grid.setValueFromCoords(COL.group, y, res.group || "", true);
      quiet = false;
    }
    if (meta[uid]) meta[uid][field] = value;
    paint();
    toast("Saved");
  } catch (err) {
    quiet = true;
    grid.setValueFromCoords(x, y, oldValue, true);
    quiet = false;
    toast("Not saved: " + err.message, true);
  }
}

async function load() {
  const status = $("#status").value;
  ledger = await api(`/api/ledger?status=${encodeURIComponent(status)}`);
  meta = Object.fromEntries(ledger.rows.map((r) => [r.split_uid, r]));
  groups = Object.fromEntries(ledger.categories.map((c) => [c.name, c.group]));
  render();
}

// "no category" / "splits don't add up" ticked: show only rows with that
// problem (either one, when both are ticked).
function wanted(r) {
  const nocat = $("#only-nocat").checked, badsum = $("#only-badsum").checked;
  if (!nocat && !badsum) return true;
  return (nocat && !r.category) || (badsum && !r.splits_ok);
}

function render() {
  if (!ledger) return;
  const data = ledger;
  const names = data.categories.map((c) => c.name);
  const shown = data.rows.filter(wanted);
  const rows = shown.map((r) => COLS.map((c) => r[c.key] ?? ""));

  $("#count").textContent = shown.length === data.rows.length
    ? `${data.rows.length} split row(s)`
    : `${shown.length} of ${data.rows.length} split row(s)`;

  const el = $("#grid");
  if (grid) jspreadsheet.destroy(el, true);
  el.innerHTML = "";
  const height = Math.max(300, window.innerHeight - el.getBoundingClientRect().top - 40);
  grid = jspreadsheet(el, {
    worksheets: [{
      data: rows.length ? rows : [COLS.map(() => "")],
      columns: COLS.map((c) => ({
        title: c.title, width: c.width, type: c.type || "text",
        readOnly: !!c.readOnly, align: c.align || "left",
        ...(c.key === "category" ? { source: ["", ...names], autocomplete: true } : {}),
      })),
      tableOverflow: true,
      tableHeight: `${height}px`,
      tableWidth: "100%",
      search: true,
      filters: true,
      columnSorting: true,
      parseFormulas: false,          // notes like "=120.00" stay text
      allowInsertRow: false, allowManualInsertRow: false, allowDeleteRow: false,
      allowInsertColumn: false, allowDeleteColumn: false, allowRenameColumn: false,
      columnDrag: false, rowDrag: false,
      freezeColumns: 4,
    }],
    onchange: onChange,
    onsort: () => setTimeout(paint, 0),
    contextMenu: () => false,
  })[0];
  paint();
}

$("#status").addEventListener("change", () => load().catch((e) => toast(e.message, true)));
$("#only-nocat").addEventListener("change", render);
$("#only-badsum").addEventListener("change", render);
$("#export").addEventListener("click", (ev) => {
  ev.preventDefault();
  window.location.href = `/api/export.csv?status=${encodeURIComponent($("#export-status").value)}`;
});
// Filtering/searching redraws rows; re-apply the shading afterwards.
document.addEventListener("keyup", (ev) => {
  if (ev.target.closest && ev.target.closest(".jss_search, .jss_filter")) setTimeout(paint, 50);
});

load().catch((e) => toast("Could not load the ledger: " + e.message, true));
