"use strict";

// Reports page: approved entries in a date range, sorted by category. The two
// views (summary, transactions) are drawn from the same /api/report answer.

const $ = (s) => document.querySelector(s);
const state = { view: "summary", report: null, asked: 0 };

// --- dates ------------------------------------------------------------------

// Local calendar dates; toISOString() would give the UTC day.
function iso(d) {
  const two = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

function rangeDates(name, now = new Date()) {
  const y = now.getFullYear(), m = now.getMonth(), q = m - (m % 3);
  const span = (a, b) => [iso(a), iso(b)];
  switch (name) {                     // day 0 is the last day of the month before
    case "this-year": return span(new Date(y, 0, 1), new Date(y, 11, 31));
    case "last-year": return span(new Date(y - 1, 0, 1), new Date(y - 1, 11, 31));
    case "this-quarter": return span(new Date(y, q, 1), new Date(y, q + 3, 0));
    case "last-quarter": return span(new Date(y, q - 3, 1), new Date(y, q, 0));
    case "this-month": return span(new Date(y, m, 1), new Date(y, m + 1, 0));
    case "last-month": return span(new Date(y, m - 1, 1), new Date(y, m, 0));
    case "last-12": return span(new Date(y, m - 11, 1), new Date(y, m + 1, 0));
    case "all": return ["", ""];
    default: return null;             // custom: whatever is in the date boxes
  }
}

function longDate(text) {
  const [y, m, d] = text.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-US",
    { year: "numeric", month: "long", day: "numeric" });
}

function period(r) {
  if (r.start && r.end) return `${longDate(r.start)} to ${longDate(r.end)}`;
  if (r.start) return `from ${longDate(r.start)}`;
  if (r.end) return `up to ${longDate(r.end)}`;
  return "all dates";
}

// --- drawing ----------------------------------------------------------------

function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children);
  return node;
}
const money = (cents) => (cents / 100).toLocaleString("en-US",
  { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const num = (cents) => el("td", "num", cents ? money(cents) : "");
const net = (cents) => el("td", "num", money(cents));
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

function head(columns) {
  return el("thead", "", el("tr", "", ...columns.map(([name, cls]) => el("th", cls, name))));
}

function summaryTable(r) {
  const body = el("tbody");
  const row = (cls, name, x) => el("tr", cls, el("td", "", name), el("td", "num", String(x.count)),
    num(x.debit), num(x.credit), net(x.net));
  for (const g of r.groups) {
    const grouped = g.categories.length > 1;
    if (grouped) body.append(row("group", g.group, g));
    for (const c of g.categories) {
      const link = el("a", "", c.category);
      link.href = "#";
      link.title = "Show these transactions";
      link.addEventListener("click", (ev) => { ev.preventDefault(); openCategory(c.category); });
      body.append(row(grouped ? "in-group" : "", link, c));
    }
  }
  body.append(row("total", "Total", r.total));
  return el("table", "", head([["Category"], ["Transactions", "num"], ["Debit", "num"],
    ["Credit", "num"], ["Net", "num"]]), body);
}

function transactionsTable(r) {
  const body = el("tbody");
  const sum = (cls, name, cents) => {
    const label = el("td", "", name);
    label.colSpan = 4;
    return el("tr", cls, label, net(cents));
  };
  for (const c of r.groups.flatMap((g) => g.categories)) {
    const title = el("th", "", c.category);
    title.colSpan = 5;
    const row = el("tr", "category", title);
    row.dataset.category = c.category;
    body.append(row);
    for (const x of c.lines) {
      const tr = el("tr", "", el("td", "date", x.date), el("td", "", x.check_number),
        el("td", "", x.payee), el("td", "", x.notes), net(x.amount));
      tr.title = `Entry ${x.where}`;
      body.append(tr);
    }
    body.append(sum("subtotal", `${c.category}: ${plural(c.count, "transaction", "transactions")}`, c.net));
  }
  body.append(sum("total", "Total", r.total.net));
  return el("table", "", head([["Date"], ["Check #"], ["Payee"], ["Notes"], ["Amount", "num"]]), body);
}

function leftOut(r) {
  const box = $("#left-out");
  box.replaceChildren();
  if (r.undated.length) {
    const list = el("ul", "", ...r.undated.map((x) =>
      el("li", "", `${x.where} ${x.payee}, ${money(x.amount)}` + (x.raw_date ? ` (written as ${x.raw_date})` : ""))));
    box.append(el("div", "problem",
      `Not included: ${plural(r.undated.length, "approved entry has", "approved entries have")} no full date. `
      + "Add the date in Review, under Approved.", list));
  }
  if (r.waiting) {
    box.append(el("p", "problem",
      `Not included: ${plural(r.waiting, "entry is", "entries are")} still waiting for review.`));
  }
}

function draw() {
  for (const b of document.querySelectorAll(".views button")) {
    const on = b.dataset.view === state.view;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on);
  }
  const r = state.report;
  if (!r) return;
  $("#title").textContent = `${state.view === "summary" ? "Summary" : "Transactions"} by category, ${period(r)}`;
  leftOut(r);
  $("#report").replaceChildren(!r.total.count ? el("p", "", "No approved entries in these dates.")
    : state.view === "summary" ? summaryTable(r) : transactionsTable(r));
  const q = new URLSearchParams({ view: state.view, start: r.start || "", end: r.end || "" });
  $("#csv").href = `/api/report.csv?${q}`;
}

function openCategory(name) {
  state.view = "transactions";
  remember();
  draw();
  const row = [...document.querySelectorAll("tr.category")].find((x) => x.dataset.category === name);
  if (row) row.scrollIntoView();
}

// --- loading ----------------------------------------------------------------

// Kept in the address, so a reload or a bookmark opens the same report.
function remember() {
  const q = new URLSearchParams({ view: state.view, range: $("#range").value });
  if ($("#range").value === "custom") {
    q.set("from", $("#from").value);
    q.set("to", $("#to").value);
  }
  history.replaceState(null, "", `?${q}`);
}

async function load() {
  remember();
  const mine = ++state.asked;                  // a slower, older answer is ignored
  const q = new URLSearchParams({ start: $("#from").value, end: $("#to").value });
  let report = null, problem = "";
  try {
    const res = await fetch(`/api/report?${q}`);
    const body = await res.json();
    if (res.ok) report = body; else problem = body.detail || res.statusText;
  } catch (err) { problem = "Could not load the report: " + err.message; }
  if (mine !== state.asked) return;
  state.report = report;
  $("#error").textContent = problem && problem[0].toUpperCase() + problem.slice(1) + ".";
  $("#error").classList.toggle("hidden", !problem);
  $("#csv").classList.toggle("hidden", !report);
  if (!report) for (const id of ["#title", "#left-out", "#report"]) $(id).replaceChildren();
  draw();
}

function setRange(name) {
  $("#range").value = name;
  const dates = rangeDates(name);
  if (dates) [$("#from").value, $("#to").value] = dates;
}

$("#range").addEventListener("change", () => {
  setRange($("#range").value);
  if ($("#range").value === "custom") $("#from").focus();
  load();
});
for (const id of ["#from", "#to"]) {
  $(id).addEventListener("change", () => { $("#range").value = "custom"; load(); });
}
for (const b of document.querySelectorAll(".views button")) {
  b.addEventListener("click", () => { state.view = b.dataset.view; remember(); draw(); });
}
$("#print").addEventListener("click", () => window.print());

const asked = new URLSearchParams(location.search);
if (asked.get("view") === "transactions") state.view = "transactions";
const known = [...$("#range").options].some((o) => o.value === asked.get("range"));
setRange(known ? asked.get("range") : "this-year");
if ($("#range").value === "custom") {
  $("#from").value = asked.get("from") || "";
  $("#to").value = asked.get("to") || "";
}
load();
