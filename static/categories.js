"use strict";

// Categories page: name / group / description in a Jspreadsheet grid, saved
// as a whole with the Save button. A hidden "original" column remembers each
// row's name as loaded, so the server can tell a rename from a new category.

const $ = (s) => document.querySelector(s);
const C = { name: 0, group: 1, description: 2, original: 3 };

let grid = null;
let loaded = [];          // categories as last loaded (for remove warnings)
let dirty = false;
let lastSel = null;       // [firstRow, lastRow] of the most recent selection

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
  toast.t = setTimeout(() => el.classList.add("hidden"), isError ? 7000 : 3500);
}

function setDirty(v) {
  dirty = v;
  $("#dirty").textContent = v ? "Unsaved changes" : "";
  $("#save").disabled = !v;
  $("#revert").disabled = !v;
}

function rows() {
  return grid.getData().map((r) => ({
    name: String(r[C.name] ?? "").trim(),
    group: String(r[C.group] ?? "").trim(),
    description: String(r[C.description] ?? "").trim(),
    original: String(r[C.original] ?? "").trim(),
  }));
}

async function load() {
  const data = await api("/api/categories");
  loaded = data.categories;
  const el = $("#grid");
  if (grid) jspreadsheet.destroy(el, true);
  el.innerHTML = "";
  const height = Math.max(300, window.innerHeight - el.getBoundingClientRect().top - 40);
  grid = jspreadsheet(el, {
    worksheets: [{
      data: loaded.map((c) => [c.name, c.group, c.description, c.name]),
      columns: [
        { title: "Category", width: 260, align: "left" },
        { title: "Group", width: 140, align: "left" },
        { title: "Description (helps matching)", width: 420, align: "left" },
        { title: "original", type: "hidden" },
      ],
      minSpareRows: 1,
      tableOverflow: true,
      tableHeight: `${height}px`,
      search: true,
      columnSorting: true,
      parseFormulas: false,
      allowInsertColumn: false, allowDeleteColumn: false, allowRenameColumn: false,
      columnDrag: false,
    }],
    onselection: (ws, x1, y1, x2, y2) => { lastSel = [Math.min(y1, y2), Math.max(y1, y2)]; },
    onchange: () => setDirty(true),
    onafterchanges: () => setDirty(true),
    ondeleterow: () => setDirty(true),
    oninsertrow: () => setDirty(true),
  })[0];
  $("#count").textContent = `${loaded.length} categories`;
  lastSel = null;
  setDirty(false);
}

async function save() {
  const items = rows();
  const kept = new Set(items.map((r) => r.original).filter(Boolean));
  const gone = loaded.filter((c) => !kept.has(c.name) && c.used > 0);
  if (gone.length && !confirm(
      "These categories are used by existing splits and will be hidden from the lists " +
      "(the splits keep them):\n\n" + gone.map((c) => `${c.name} (${c.used})`).join("\n") +
      "\n\nSave anyway?")) return;
  try {
    const res = await api("/api/categories", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ categories: items }),
    });
    await load();
    toast(`Saved ${res.saved} categories` + (res.renamed ? `, renamed ${res.renamed}` : ""));
  } catch (err) { toast("Not saved: " + err.message, true); }
}

$("#add").addEventListener("click", () => {
  // The spare row at the bottom is the place to type; jump to it.
  const n = grid.getData().length;
  grid.updateSelectionFromCoords(0, n - 1, 0, n - 1);
  grid.getCellFromCoords(0, n - 1).scrollIntoView({ block: "center" });
});
$("#delete").addEventListener("click", () => {
  if (!lastSel) { toast("Click a row (or drag over several) first, then Remove.", true); return; }
  const [a, b] = lastSel;
  const names = grid.getData().slice(a, b + 1).map((r) => r[C.name]).filter(Boolean);
  if (!names.length) { toast("Those rows are empty.", true); return; }
  grid.deleteRow(a, b - a + 1);
  lastSel = null;
  setDirty(true);
  toast(`Removed ${names.join(", ")}. Save to keep the change, or Undo changes.`);
});
$("#save").addEventListener("click", save);
$("#revert").addEventListener("click", () => load().catch((e) => toast(e.message, true)));
window.addEventListener("beforeunload", (ev) => { if (dirty) { ev.preventDefault(); ev.returnValue = ""; } });

load().catch((e) => toast("Could not load categories: " + e.message, true));
