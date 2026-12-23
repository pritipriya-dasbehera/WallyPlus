/* One statement's scratch pad: /statements/<id>.
   Top: the account, the period, the balances, which parser read it and whether it adds up. Then what Wally could not decide for
   the whole file (unmarked amounts, day or month, which account a text in the file is), lines it could not read, and the rows.
   On a PC the rows are a table whose cells are fields: Enter and the arrow keys move between rows, Tab between cells, Escape puts
   a cell back. On a phone each row is a card that opens a sheet. Every edit is saved on its own. Nothing here changes any figure
   until Add is pressed (and Undo takes it back). */
import { state, t, tn, esc, GET, PUT, POST, DEL, f, dlab, icon, couple, pname, parseAmt, toCents } from "../../core.js";
import { navigate, refresh } from "../../shell.js";
import { toast, errorToast, empty, confirmDialog, openDialog, closeDialog, dialogError } from "../../ui.js";
import * as A from "../../accounts.js";
import * as FR from "../../friends.js";
import * as ST from "../../statements.js";
import * as mapping from "./mapping.js";
import * as stAI from "./ai.js";

const FILTERS = () => [["all", t("All")], ["attention", t("Needs attention")], ["new", t("New")], ["added", t("Already added")], ["skipped", t("Skipped")]];
const PAGE = 200;
let root = null, id = null, S = null, filter = "all", query = "", limit = PAGE, selected = new Set(), last = null, same = null, busy = 0, failed = new Map();
let onVisible = null;

export function mount(el, sid) {
  root = el; id = sid; S = null; filter = "all"; query = ""; limit = PAGE; selected = new Set(); last = null; same = null; failed = new Map();
  root.addEventListener("click", onClick);
  root.addEventListener("change", onChange);
  root.addEventListener("keydown", onKey);
  root.addEventListener("input", onInput);
  // Back on this tab: what another device changed is shown, unless something here is being edited or saved
  onVisible = () => { if (!document.hidden && root && !busy && !root.contains(document.activeElement && document.activeElement.matches("input,select") ? document.activeElement : null)) load(true); };
  document.addEventListener("visibilitychange", onVisible);
  stAI.init({ root: () => root, id: () => id, S: () => S, selected: () => [...selected], reload: load, render: (keep) => { if (root && S && S.status !== "mapping") render(keep !== false); } });
  load();
}
export function unmount() {
  if (root) { root.removeEventListener("click", onClick); root.removeEventListener("change", onChange); root.removeEventListener("keydown", onKey); root.removeEventListener("input", onInput); }
  clearTimeout(searchTimer);
  document.removeEventListener("visibilitychange", onVisible);
  stAI.stop();
  root = null;
}
export function update() { if (root && S && S.status !== "mapping") render(true); }

async function load(quiet) {
  try { S = await GET("/statements/" + id); } catch (e) {
    if (e.status === 404) { navigate("/statements", { replace: true }); return; }
    if (!quiet) errorToast(e);
    return;
  }
  if (root) render();
}

/* ---------- helpers ---------- */
const rowsOf = () => S.rows_list;
const byId = (rid) => rowsOf().find((r) => r.id === rid);
const money = (v) => f(Number(v));
const accts = () => A.active();
const accName = (aid) => (aid ? A.name(aid) : t("No account"));
const needs = (r) => r.attention.length > 0;
function visible() {
  const q = query.trim().toLowerCase();
  return rowsOf().filter((r) => {
    if (filter === "attention" && !needs(r)) return false;
    if (filter === "new" && r.status !== "new") return false;
    if (filter === "added" && r.status !== "matched" && !(r.status === "skipped" && r.action === "skip" && r.match_kind)) return false;
    if (filter === "skipped" && r.action !== "skip") return false;
    if (q && !([r.raw, r.name, r.amount, money(r.amount), r.category || (r.type === "transfer" ? "" : t("Uncategorised")), r.note].join(" ").toLowerCase().includes(q))) return false;
    return true;
  });
}
function balanceLine() {
  const b = (S.info && S.info.balance) || {};
  if (b.status === "ok") return ['<span class="st-ok">' + icon("check") + esc(t("Everything adds up")) + "</span>"];
  if (b.status === "broken") {
    const first = b.breaks && b.breaks.length ? rowsOf().filter((r) => r.from_file)[b.breaks[0]] : null;
    return ['<span class="st-bad">' + icon("alert") + esc(t("The balances do not add up")) + "</span>" + (first ? ' <button type="button" class="w-link" data-jump="' + esc(first.id) + '">' + esc(t("Go to the first row that breaks")) + "</button>" : "")];
  }
  if (b.rest_ok) return ['<span class="st-ok">' + icon("check") + esc(t("Everything after the first row adds up")) + "</span>"];
  return ['<span class="st-muted">' + icon("info") + esc(t("Not checked: this file gives no way to tell whether it adds up")) + "</span>"];
}

/* ---------- drawing ---------- */
function render(keep) {
  if (!root || !S) return;
  if (S.status === "mapping") { mapping.draw(root, S, { reload: load, id }); return; }
  const y = keep ? window.scrollY : 0;
  const done = S.status === "done";
  root.innerHTML =
    '<a class="w-link ac-back" href="/statements" data-link>' + icon("left") + esc(t("Statements")) + "</a>" +
    '<header class="w-head s-head ac-head"><div class="s-titlew"><h3 class="s-title">' + esc(S.filename || t("Statement")) + "</h3></div>" +
    '<div class="w-hact"><button type="button" class="w-btn ghost" data-act="discard">' + icon("trash") + "<span>" + esc(done ? t("Remove from the list") : t("Discard")) + "</span></button></div></header>" +
    '<div class="st-wrap">' + top() + questions() + (done ? doneBar() : stAI.bar() + filters() + bulk() + same_() + '<div class="st-list">' + table() + cards() + "</div>" + addBar()) + "</div>";
  if (keep) window.scrollTo(0, y);
}

function top() {
  const c = S.counts, chooser = S.status === "done" ? "<b>" + esc(accName(S.account_id)) + "</b>" :
    '<select id="st-acct" aria-label="' + esc(t("Account")) + '"><option value="">' + esc(t("No account")) + "</option>" + accts().map((a) => '<option value="' + esc(a.id) + '"' + (a.id === S.account_id ? " selected" : "") + ">" + esc(A.label(a)) + "</option>").join("") + "</select>";
  // A file that names its own accounts (UPI) is answered line by line in questions(); only a one-account file asks here
  const several = S.status !== "done" && (S.accounts_in_file || []).length > 0;
  const period = S.period_from && S.period_to ? dlab(S.period_from) + " – " + dlab(S.period_to) : "—";
  const parser = S.status === "done" ? esc(S.parser) : '<button type="button" class="w-link" data-act="parser">' + esc(S.info.source || S.parser || t("Generic reader")) + "</button>";
  return '<section class="ac-card st-top"><dl class="st-dl">' + (several ? "" : "<div><dt>" + esc(t("Account")) + "</dt><dd>" + chooser + "</dd></div>") + "<div><dt>" + esc(t("Period")) + "</dt><dd>" + esc(period) + "</dd></div>" +
    "<div><dt>" + esc(t("Opening balance")) + "</dt><dd>" + (S.opening == null ? "—" : esc(money(S.opening))) + "</dd></div><div><dt>" + esc(t("Closing balance")) + "</dt><dd>" + (S.closing == null ? "—" : esc(money(S.closing))) + "</dd></div>" +
    "<div><dt>" + esc(t("Read by")) + "</dt><dd>" + parser + "</dd></div></dl><p class=\"st-bal\">" + balanceLine().join("") + "</p>" +
    (S.warnings.length ? '<ul class="st-warn">' + S.warnings.map((w) => "<li>" + esc(w) + "</li>").join("") + "</ul>" : "") +
    '<p class="st-count">' + esc(tn(c.rows, "{n} row", "{n} rows")) + " · " + esc(tn(c.attention, "{n} needs a look", "{n} need a look")) + "</p></section>";
}

/* What Wally could not decide for the whole file */
function questions() {
  if (S.status === "done") return "";
  let html = "";
  const info = S.info || {};
  if (info.needs_direction && info.direction_question) {
    const minus = info.direction_question === "minus";
    html += '<section class="ac-card st-q" role="group"><b>' + esc(minus ? t("What does a minus sign mean in this file?") : t("What do the amounts without a sign mean in this file?")) + "</b><div class=\"st-qa\">" +
      '<button type="button" class="w-btn ghost" data-answer="out">' + esc(minus ? t("A minus is money out") : t("Money out")) + '</button><button type="button" class="w-btn ghost" data-answer="in">' + esc(minus ? t("A minus is money in") : t("Money in")) + "</button></div></section>";
  }
  if (info.date_order_ambiguous) {
    const first = rowsOf().find((r) => r.from_file);
    html += '<section class="ac-card st-q" role="group"><b>' + esc(t("Are the dates day/month or month/day?")) + "</b><p>" + esc(first ? t("The first date is {date}.", { date: first.date }) : "") + '</p><div class="st-qa">' +
      '<button type="button" class="w-btn ghost" data-order="dmy">' + esc(t("Day first")) + '</button><button type="button" class="w-btn ghost" data-order="mdy">' + esc(t("Month first")) + "</button></div></section>";
  }
  const hints = S.accounts_in_file || [];
  if (hints.length) {
    const count = (n) => '<small class="st-cnt">' + esc(tn(n, "{n} row", "{n} rows")) + "</small>";
    const noHint = rowsOf().filter((r) => !r.account_hint).length;
    html += '<section class="ac-card st-q"><b>' + esc(t("Accounts in this file")) + "</b><p>" + esc(t("This file names the account of each payment. Say which of yours each one is.")) + "</p>" + hints.map((h) => {
      const cur = S.account_map[h] || "";
      return '<label class="w-sfield st-acc"><span>' + esc(h) + " " + count(rowsOf().filter((r) => r.account_hint === h).length) + '</span><select data-hint="' + esc(h) + '"><option value=""' + (cur ? "" : " selected") + ">" + esc(t("Not one of mine yet")) + "</option>" +
        accts().map((a) => '<option value="' + esc(a.id) + '"' + (a.id === cur ? " selected" : "") + ">" + esc(A.label(a)) + "</option>").join("") + "</select>" +
        (cur ? "" : '<button type="button" class="w-link" data-newacct="' + esc(h) + '">' + esc(t("Create it")) + "</button>") + "</label>";
    }).join("") +
      // Rows that name no account go to the statement's own account
      (noHint ? '<label class="w-sfield st-acc"><span>' + esc(t("Rows that name no account")) + " " + count(noHint) + '</span><select id="st-acct" aria-label="' + esc(t("Account")) + '"><option value="">' + esc(t("No account")) + "</option>" +
        accts().map((a) => '<option value="' + esc(a.id) + '"' + (a.id === S.account_id ? " selected" : "") + ">" + esc(A.label(a)) + "</option>").join("") + "</select></label>" : "") + "</section>";
  }
  if (S.unread && S.unread.length) {
    html += '<section class="ac-card st-unread"><b>' + icon("alert") + esc(tn(S.unread.length, "{n} line could not be read", "{n} lines could not be read")) + "</b><p>" +
      esc(t("Turn each into a row, or dismiss it. The statement can’t be added while any are left.")) + "</p>" +
      S.unread.map((u, i) => '<div class="st-ur"><code>' + esc(u.text) + "</code><small>" + esc(u.reason || "") + '</small><span><button type="button" class="w-link" data-unread-row="' + i + '">' + esc(t("Make a row")) + '</button> <button type="button" class="w-link" data-unread-x="' + i + '">' + esc(t("Dismiss")) + "</button></span></div>").join("") + "</section>";
  }
  return html;
}

function filters() {
  return '<div class="st-filters"><div class="w-seg" role="group" aria-label="' + esc(t("Show")) + '">' + FILTERS().map(([k, l]) => '<button type="button" data-filter="' + k + '" aria-pressed="' + (filter === k) + '">' + esc(l) + "</button>").join("") + "</div>" +
    '<input type="search" id="st-q" value="' + esc(query) + '" placeholder="' + esc(t("Search")) + '" aria-label="' + esc(t("Search")) + '"></div>';
}

function bulk() {
  if (!selected.size) return "";
  const cats = state.categories || [];
  return '<div class="st-bulk" role="group" aria-label="' + esc(t("Change several rows")) + '"><b>' + esc(tn(selected.size, "{n} selected", "{n} selected")) + "</b>" +
    '<input id="st-bcat" list="st-cats" placeholder="' + esc(t("Category")) + '" aria-label="' + esc(t("Category")) + '"><button type="button" class="w-btn ghost" data-bulk="category">' + esc(t("Set")) + "</button>" +
    '<select id="st-btype" aria-label="' + esc(t("Type")) + '"><option value="">' + esc(t("Type")) + '</option><option value="expense">' + esc(t("Expense")) + '</option><option value="income">' + esc(t("Income")) + '</option><option value="transfer">' + esc(t("Transfer")) + "</option></select>" +
    (couple() ? '<select id="st-bperson" aria-label="' + esc(t("Whose")) + '"><option value="">' + esc(t("Whose")) + '</option><option value="shared">' + esc(t("Shared")) + "</option>" + state.people.map((p) => '<option value="' + p.id + '">' + esc(p.name) + "</option>").join("") + "</select>" : "") +
    '<input id="st-btags" placeholder="' + esc(t("Tags")) + '" aria-label="' + esc(t("Tags")) + '"><button type="button" class="w-btn ghost" data-bulk="tags">' + esc(t("Set")) + "</button>" +
    '<button type="button" class="w-btn ghost" data-bulk="skip">' + esc(t("Skip")) + '</button><button type="button" class="w-link" data-bulk="clear">' + esc(t("Clear")) + "</button>" +
    '<datalist id="st-cats">' + cats.map((c) => '<option value="' + esc(c) + '">').join("") + "</datalist></div>";
}

function same_() {
  if (!same) return "";
  return '<div class="st-same" role="status"><span>' + esc(tn(same.ids.length, "Use this for {n} other row with the same payee?", "Use this for {n} other rows with the same payee?")) + '</span> <button type="button" class="w-btn ghost" data-same="yes">' + esc(t("Apply")) + '</button> <button type="button" class="w-link" data-same="no">' + esc(t("Not now")) + "</button></div>";
}

/* Only the types the direction allows: money in is not an expense, money out is not income */
function typeOptions(v, dir) { return [["expense", t("Expense")], ["income", t("Income")], ["transfer", t("Transfer")]].filter(([k]) => !(dir === "in" && k === "expense") && !(dir === "out" && k === "income")).map(([k, l]) => '<option value="' + k + '"' + (k === v ? " selected" : "") + ">" + esc(l) + "</option>").join(""); }
function sideOptions(r) {
  const own = accts().filter((a) => a.id !== r.account_id), fr = FR.active();
  return '<option value="">' + esc(t("Choose")) + "</option>" + (own.length ? '<optgroup label="' + esc(t("Accounts")) + '">' + own.map((a) => '<option value="a:' + esc(a.id) + '"' + (r.other_account === a.id ? " selected" : "") + ">" + esc(A.label(a)) + "</option>").join("") + "</optgroup>" : "") +
    (fr.length ? '<optgroup label="' + esc(t("Friends")) + '">' + fr.map((x) => '<option value="f:' + esc(x.id) + '"' + (r.other_friend === x.id ? " selected" : "") + ">" + esc(x.name) + "</option>").join("") + "</optgroup>" : "");
}
function statusText(r) {
  if (r.status === "skipped") return t("Already in Wally");
  if (r.status === "matched" || r.action === "match") return t("Same as an existing entry");
  if (r.action === "skip") return t("Not recorded");
  if (r.action === "add") return r.type === "transfer" ? t("Transfer") : r.type === "income" ? t("Income") : t("Expense");
  return t("Needs a decision");
}
function why(r) { const W = ST.WHY(); return r.attention.map((a) => W[a] || a).join(" · "); }
const dirMark = (r) => (r.direction === "in" ? "+" : r.direction === "out" ? "−" : "?");
const dirNote = (r) => (r.answered ? t("As you answered") : "");

/* A suggested type (a transfer, or a type the direction overruled) is confirmed as it stands: it is sent, so it becomes the person's own */
async function confirmType(r) {
  if (!r) return;
  const b = { type: r.type };
  if (r.type === "transfer") { b.other_account = r.other_account || null; b.other_friend = r.other_friend || null; }
  try { const out = await PUT("/statements/" + id + "/rows/" + r.id, b); Object.assign(r, out.row); await load(true); } catch (e) { errorToast({ message: ST.say(e) }); }
}

/* Skip (or Undo, for a row the person skipped) in one click; rows already in Wally get none */
function skipBtn(r, cls) {
  const undo = r.action === "skip" && r.filled.action === "user";
  if (!undo && (r.status === "skipped" || r.action === "skip")) return "";
  const label = esc(t(undo ? "Undo" : "Skip"));
  return '<button type="button" class="' + cls + '" data-skip="' + esc(r.id) + '" data-to="' + (undo ? "" : "skip") + '" aria-label="' + label + '">' + label + "</button> ";
}

/* A table row: cells that are fields. A field is not rebuilt while it has the focus (patch) */
function tr(r) {
  const done = S.status === "done", dis = done ? " disabled" : "";
  const transfer = r.type === "transfer";
  return '<tr data-id="' + esc(r.id) + '" class="st-r' + (needs(r) ? " warn" : "") + (r.action === "skip" ? " skip" : "") + (selected.has(r.id) ? " sel" : "") + '">' +
    '<td class="st-c"><input type="checkbox" data-sel="' + esc(r.id) + '" aria-label="' + esc(t("Select")) + '"' + (selected.has(r.id) ? " checked" : "") + dis + "></td>" +
    '<td><input type="date" data-f="date" value="' + esc(r.date || "") + '" aria-label="' + esc(t("Date")) + '"' + dis + "></td>" +
    '<td class="st-n"><input data-f="name" value="' + esc(r.name) + '" aria-label="' + esc(t("Name")) + '"' + dis + "><small class=\"st-raw\" title=\"" + esc(r.raw) + "\">" + esc(r.raw) + "</small></td>" +
    '<td class="st-a"><span class="st-dir ' + r.direction + '" title="' + esc(dirNote(r)) + '">' + esc(dirMark(r)) + '</span><input data-f="amount" inputmode="decimal" value="' + esc(r.amount) + '" aria-label="' + esc(t("Amount")) + '"' + dis + "></td>" +
    '<td><select data-f="type" aria-label="' + esc(t("Type")) + '"' + dis + ">" + typeOptions(r.type, r.direction) + "</select></td>" +
    "<td>" + (transfer ? '<select data-f="other" aria-label="' + esc(t("The other side")) + '"' + dis + ">" + sideOptions(r) + "</select>"
      : '<input data-f="category" list="st-cats" value="' + esc(r.category || "") + '" placeholder="' + esc(t("Uncategorised")) + '" aria-label="' + esc(t("Category")) + '"' + dis + ">") + "</td>" +
    '<td class="st-s"><span class="st-state">' + esc(statusText(r)) + "</span>" + stAI.mark(r) + '<small class="st-why">' + esc(why(r)) + '</small><span class="st-sv" data-sv></span>' +
    (done ? "" : (r.filled.type === "suggest" || r.filled.type === "check" ? '<button type="button" class="w-link" data-confirm="' + esc(r.id) + '">' + esc(t("Confirm")) + "</button> " : "") +
      skipBtn(r, "w-link") + '<button type="button" class="w-link" data-more="' + esc(r.id) + '">' + esc(t("More")) + "</button>") + "</td></tr>";
}
function table() {
  const rows = visible(), shown = rows.slice(0, limit);
  if (!rows.length) return '<section class="w-panel st-none">' + empty("list", esc(t("Nothing to show")), esc(t("No row fits this filter."))) + "</section>";
  const cats = (state.categories || []).map((c) => '<option value="' + esc(c) + '">').join("");
  return '<div class="st-tablew"><table class="st-table"><thead><tr><th></th><th>' + esc(t("Date")) + "</th><th>" + esc(t("Name")) + "</th><th>" + esc(t("Amount")) + "</th><th>" + esc(t("Type")) + "</th><th>" + esc(t("Category")) +
    "</th><th>" + esc(t("To record as")) + "</th></tr></thead><tbody>" + shown.map(tr).join("") + '</tbody></table><datalist id="st-cats">' + cats + "</datalist></div>" +
    (rows.length > shown.length ? '<button type="button" class="w-link ac-more" data-act="more">' + esc(t("Show {n} more", { n: Math.min(PAGE, rows.length - shown.length) })) + "</button>" : "");
}
function cardHtml(r) {
  const done = S.status === "done";
  return '<div class="st-cardw' + (needs(r) ? " warn" : "") + (r.action === "skip" ? " skip" : "") + '" data-cardw="' + esc(r.id) + '"><button type="button" class="w-li st-card" data-card="' + esc(r.id) + '"><div><h6>' + esc(r.name || r.raw) + stAI.mark(r) + "</h6><p>" + esc(dlab(r.date)) + " · " + esc([statusText(r), why(r)].filter(Boolean).join(" · ")) +
    '</p><small class="st-raw">' + esc(r.raw) + '</small></div><span class="w-amt amt' + (r.direction === "in" ? " pos" : "") + '">' + esc(dirMark(r) + money(r.amount)) + "</span></button>" + (done ? "" : skipBtn(r, "w-link st-cskip")) + "</div>";
}
function cards() {
  return '<div class="st-cards">' + visible().slice(0, limit).map(cardHtml).join("") + "</div>";
}

function addBar() {
  const c = S.counts, bad = c.attention + (S.unread ? S.unread.length : 0);
  const links = rowsOf().filter((r) => r.action === "match").length;   // also a possible match the person chose to link
  let label, ok = true;
  if (bad) { ok = false; label = S.unread && S.unread.length ? t("Settle the lines that could not be read") : tn(c.attention, "Check {n} row first", "Check {n} rows first"); }
  else if (!c.add && !c.transfers && !links) { ok = false; label = t("There is nothing to add"); }
  else {
    const parts = [];
    if (c.add) parts.push(tn(c.add, "{n} transaction", "{n} transactions"));
    if (c.transfers) parts.push(tn(c.transfers, "{n} transfer", "{n} transfers"));
    label = parts.length ? t("Add {what}", { what: parts.join(" " + t("and") + " ") }) : t("Link {n} rows", { n: links });
  }
  return '<div class="st-addbar"><span class="st-sv" id="st-global" role="status"></span><button type="button" class="w-btn primary" data-act="commit"' + (ok ? "" : " disabled") + ">" + esc(label) + "</button>" + stAI.addNote(S) + "</div>";
}
function doneBar() {
  return '<div class="st-addbar"><span>' + esc(t("This statement was added.")) + '</span><button type="button" class="w-btn ghost" data-act="undo">' + icon("back") + "<span>" + esc(t("Undo")) + "</span></button></div>" +
    '<section class="ac-card"><p class="st-count">' + esc(tn(S.counts.rows, "{n} row", "{n} rows")) + "</p></section>";
}

/* ---------- saving ---------- */
function mark(rid, text, bad) {
  const cell = root && root.querySelector('tr[data-id="' + CSS.escape(rid) + '"] [data-sv]');
  if (cell) { cell.textContent = text; cell.className = "st-sv" + (bad ? " bad" : ""); }
}
async function save(rid, body, opts) {
  const row = byId(rid);
  if (!row || S.status !== "review") return;
  busy++;
  mark(rid, t("Saving…"));
  try {
    const out = await PUT("/statements/" + id + "/rows/" + rid, body);
    Object.assign(row, out.row);
    S.counts = out.counts;
    failed.delete(rid);
    mark(rid, t("Saved"));
    const wide = opts && opts.reload;
    if (wide) await load(true); else patch(row);
    if (opts && opts.same) offerSame(row, opts.same);
    patchTop();
  } catch (e) {
    failed.set(rid, body);
    mark(rid, t("Couldn’t save"), true);
    errorToast({ message: ST.say(e) });
    if (opts && opts.revert) opts.revert();
  } finally { busy--; }
}
/* Fields that are not being typed in are brought up to date; the one with the focus is left alone */
function patch(r) {
  if (!root) return;
  const rowEl = root.querySelector('tr[data-id="' + CSS.escape(r.id) + '"]');
  if (rowEl) {
    const typeChanged = rowEl.querySelector('[data-f="type"]') && rowEl.querySelector('[data-f="type"]').value !== r.type;
    if (typeChanged && !rowEl.contains(document.activeElement)) { rowEl.outerHTML = tr(r); }
    else {
      rowEl.classList.toggle("warn", needs(r));
      rowEl.classList.toggle("skip", r.action === "skip");
      rowEl.querySelector(".st-state").textContent = statusText(r);
      const aiMark = rowEl.querySelector(".st-ai");
      if (aiMark && !stAI.isAi(r)) aiMark.remove();      // typing over what AI filled in makes it the person's own
      rowEl.querySelector(".st-why").textContent = why(r);
      for (const [k, v] of [["date", r.date || ""], ["name", r.name], ["amount", r.amount], ["category", r.category || ""]]) {
        const el = rowEl.querySelector('[data-f="' + k + '"]');
        if (el && el !== document.activeElement) el.value = v;
      }
    }
  }
  const card = root.querySelector('[data-cardw="' + CSS.escape(r.id) + '"]');
  if (card) card.outerHTML = cardHtml(r);
}
function patchTop() {
  if (!root) return;
  const bar = root.querySelector(".st-addbar");
  if (bar) bar.outerHTML = addBar();
  const c = root.querySelector(".st-count");
  if (c) c.textContent = tn(S.counts.rows, "{n} row", "{n} rows") + " · " + tn(S.counts.attention, "{n} needs a look", "{n} need a look");
}
function offerSame(row, field) {
  const ids = rowsOf().filter((r) => r.id !== row.id && r.raw_name === row.raw_name && r.filled[field === "name" ? "name" : "category"] !== "user" && (r[field] || "") !== (row[field] || "")).map((r) => r.id);
  same = ids.length ? { ids, field, value: row[field] } : null;
  const old = root.querySelector(".st-same");
  if (old) old.remove();
  if (same) root.querySelector(".st-filters").insertAdjacentHTML("afterend", same_());
}

/* ---------- events ---------- */
function field(el) { const r = el.closest("tr[data-id]"); return r ? { rid: r.dataset.id, key: el.dataset.f } : null; }
function onChange(ev) {
  const el = ev.target;
  if (el.id === "st-acct") return put({ account_id: el.value || null });
  if (el.dataset.hint !== undefined) return put({ account_map: { [el.dataset.hint]: el.value } });
  if (el.dataset.sel) return select(el.dataset.sel, el.checked, ev.shiftKey || shiftHeld);
  const loc = el.dataset.f && field(el);
  if (!loc) return;
  const { rid, key } = loc, row = byId(rid);
  if (key === "amount") {
    const v = parseAmt(el.value);
    if (!(v > 0)) { el.value = row.amount; return toast(t("Enter an amount.")); }
    return save(rid, { amount: v.toFixed(2) }, { reload: true, revert: () => { el.value = row.amount; } });
  }
  if (key === "date") return save(rid, { date: el.value }, { reload: true });
  if (key === "type") return save(rid, { type: el.value }, { reload: true, revert: () => { el.value = row.type; } });
  if (key === "other") { const [k, v] = el.value ? el.value.split(":") : ["", ""]; return save(rid, k === "f" ? { other_friend: v, other_account: null } : { other_account: v || null, other_friend: null }, {}); }
  if (key === "name" || key === "category") return save(rid, { [key]: el.value }, { same: key });
}
let shiftHeld = false;
let searchTimer = 0;
/* Typing in a row is saved when the field is left; typing in the search box filters the list, and only the list is redrawn so the box keeps its focus */
function onInput(ev) {
  if (!ev.target || ev.target.id !== "st-q") return;
  query = ev.target.value; limit = PAGE;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    const list = root && root.querySelector(".st-list");
    if (list) list.innerHTML = table() + cards();
  }, 150);
}
async function put(body) {
  busy++;
  try { S = await PUT("/statements/" + id, body); render(true); } catch (e) { errorToast({ message: ST.say(e) }); load(true); } finally { busy--; }
}
function select(rid, on, range) {
  const list = visible().map((r) => r.id);
  let ids = [rid];
  if (range && last && list.includes(last)) {
    const [a, b] = [list.indexOf(last), list.indexOf(rid)].sort((x, y) => x - y);
    ids = list.slice(a, b + 1);
  }
  for (const k of ids) on ? selected.add(k) : selected.delete(k);
  last = rid;
  paintSelection(ids);
}
/* Ticking changes the ticks and the bulk bar, nothing else: no redraw, so the table does not flash or lose its place */
function paintSelection(ids) {
  for (const k of ids) {
    const on = selected.has(k), tr = root.querySelector('tr[data-id="' + CSS.escape(k) + '"]');
    if (tr) { tr.classList.toggle("sel", on); const box = tr.querySelector("[data-sel]"); if (box) box.checked = on; }
  }
  const ai = root.querySelector(".st-aibar");
  if (ai) ai.outerHTML = stAI.bar();   // its button says how many rows are selected
  const bar = root.querySelector(".st-bulk");
  if (!selected.size) { if (bar) bar.remove(); return; }
  if (bar) bar.querySelector("b").textContent = tn(selected.size, "{n} selected", "{n} selected");   // what was typed in the bar stays
  else { const f = root.querySelector(".st-filters"); if (f) f.insertAdjacentHTML("afterend", bulk()); }
}

function onKey(ev) {
  shiftHeld = ev.shiftKey;
  const el = ev.target;
  if (!(el instanceof HTMLElement) || !el.dataset.f) return;
  const rowEl = el.closest("tr");
  if (ev.key === "Escape") { const r = byId(rowEl.dataset.id); const k = el.dataset.f; if (r && k in r) el.value = r[k] == null ? "" : r[k]; el.blur(); return; }
  const move = ev.key === "Enter" ? 1 : ev.key === "ArrowDown" ? 1 : ev.key === "ArrowUp" ? -1 : 0;
  if (!move || (el.tagName === "SELECT" && ev.key !== "Enter")) return;
  ev.preventDefault();
  if (el.value !== undefined) el.dispatchEvent(new Event("change", { bubbles: true }));
  const rows = [...root.querySelectorAll("tr.st-r")], at = rows.indexOf(rowEl), next = rows[at + move];
  const target = next && next.querySelector('[data-f="' + el.dataset.f + '"]');
  if (target) { target.focus(); if (target.select) target.select(); }
}
document.addEventListener("keyup", (ev) => { shiftHeld = ev.shiftKey; });

async function onClick(ev) {
  shiftHeld = ev.shiftKey;
  const b = ev.target.closest("[data-act],[data-filter],[data-answer],[data-order],[data-bulk],[data-more],[data-confirm],[data-skip],[data-card],[data-jump],[data-same],[data-unread-row],[data-unread-x],[data-newacct],[data-ai]");
  if (!b) return;
  const d = b.dataset;
  if (d.filter) { filter = d.filter; limit = PAGE; return render(true); }
  if (d.answer) return put({ unmarked: d.answer });
  if (d.order) return put({ date_order: d.order });
  if (d.jump) { filter = "all"; limit = 1e9; render(); const el = root.querySelector('[data-id="' + CSS.escape(d.jump) + '"]'); if (el) { el.scrollIntoView({ block: "center" }); el.classList.add("flash"); } return; }
  if (d.more) return sheet(byId(d.more));
  if (d.skip) return save(d.skip, { action: d.to }, { reload: true });
  if (d.confirm) return confirmType(byId(d.confirm));
  if (d.card) return sheet(byId(d.card));
  if (d.same) { const s = same; same = null; if (d.same === "yes" && s) await bulkApply(s.ids, s.field === "name" ? { name: s.value } : { category: s.value }); else root.querySelector(".st-same")?.remove(); return; }
  if (d.bulk) return doBulk(d.bulk);
  if (d.unreadRow !== undefined) return unreadSheet(Number(d.unreadRow));
  if (d.unreadX !== undefined) return unreadDismiss(Number(d.unreadX));
  if (d.newacct) return newAccount(d.newacct);
  if (d.ai) return stAI.onClick(d.ai);
  const act = d.act;
  if (act === "more") { limit += PAGE; return render(true); }
  if (act === "parser") return pickParser();
  if (act === "commit") return commit();
  if (act === "undo") return undo();
  if (act === "discard") return discard();
}

async function bulkApply(ids, changes) {
  busy++;
  try { S = await POST("/statements/" + id + "/rows/bulk", { ids, changes }); if (S.skipped) toast(tn(S.skipped, "{n} row was left as it is: its type does not fit its direction.", "{n} rows were left as they are: their type does not fit their direction.", { n: S.skipped })); render(true); } catch (e) { errorToast({ message: ST.say(e) }); } finally { busy--; }
}
async function doBulk(kind) {
  const ids = [...selected];
  if (kind === "clear") { selected.clear(); return paintSelection(ids); }
  const v = (i) => root.querySelector("#" + i);
  let changes = null;
  if (kind === "category" && v("st-bcat").value.trim()) changes = { category: v("st-bcat").value.trim() };
  else if (kind === "skip") changes = { action: "skip" };
  else if (kind === "tags") changes = { tags: v("st-btags").value.split(",").map((x) => x.trim()).filter(Boolean) };
  else if (v("st-btype") && v("st-btype").value && kind === "type") changes = { type: v("st-btype").value };
  if (!changes) return;
  await bulkApply(ids, changes);
  selected.clear();
  render(true);
}
/* Type and person are chosen in the bar and applied at once */
document.addEventListener("change", (ev) => {
  const el = ev.target;
  if (!root || !root.contains(el) || !selected.size) return;
  if (el.id === "st-btype" && el.value) { bulkApply([...selected], { type: el.value }).then(() => { selected.clear(); render(true); }); }
  if (el.id === "st-bperson" && el.value) { bulkApply([...selected], el.value === "shared" ? { shared: true, person_id: null } : { person_id: Number(el.value) }).then(() => { selected.clear(); render(true); }); }
});

async function commit() {
  busy++;
  try {
    const out = await POST("/statements/" + id + "/commit");
    S = out.statement;
    state.stOpen = Math.max(0, (state.stOpen || 1) - 1);
    await reloadLedgers();
    render();
    toast(t("Statement added."), async () => { await undo(true); });
  } catch (e) {
    const d = e.detail && typeof e.detail === "object" ? e.detail : {};
    errorToast({ message: ST.say(e) });
    if (d.rows) await load(true);
  } finally { busy--; }
}
async function undo(quiet) {
  busy++;
  try {
    S = await POST("/statements/" + id + "/undo");
    state.stOpen = (state.stOpen || 0) + 1;
    await reloadLedgers();
    render();
    if (!quiet) toast(t("Statement taken back. Nothing from it is in your transactions now."));
  } catch (e) { errorToast({ message: ST.say(e) }); await load(true); } finally { busy--; }
}
async function reloadLedgers() {
  const core = await import("../../core.js");
  try { await core.reloadAll(); } catch (e) { /* the next load shows it */ }
  refresh({ data: true });
}
async function discard() {
  const ok = await confirmDialog(esc(S.status === "done" ? t("Remove from the list?") : t("Discard this statement?")), "<p>" + esc(S.status === "done" ? t("Nothing that was added changes.") : t("The file and what you changed here are deleted. Nothing was added.")) + "</p>", esc(t("Discard")), true);
  if (!ok) return;
  try { await DEL("/statements/" + id); state.stOpen = Math.max(0, (state.stOpen || 1) - (S.status === "done" ? 0 : 1)); navigate("/statements"); } catch (e) { errorToast({ message: ST.say(e) }); }
}
async function pickParser() {
  let list = [];
  try { list = await GET("/statements/parsers"); } catch (e) { return errorToast(e); }
  const body = '<label class="w-sfield"><span>' + esc(t("Read this file with")) + '</span><select id="st-parser">' + list.map((p) => '<option value="' + esc(p.id) + '"' + (p.id === S.parser ? " selected" : "") + ">" + esc(p.label) + "</option>").join("") + "</select></label>" +
    '<p class="w-glf">' + esc(t("The file is read again, and what you changed in the rows is lost.")) + "</p>";
  openDialog({ title: esc(t("Parser")), body, ok: esc(t("Read again")), onOk: async (r) => {
    const pid = r.querySelector("#st-parser").value;
    closeDialog();
    await reread({ parser: pid });
    return true;
  } });
}
/* Reading the file again may need its password again */
async function reread(body) {
  busy++;
  try {
    for (let i = 0; i < 4; i++) {
      try { S = await PUT("/statements/" + id, body); render(); return; } catch (e) {
        const d = e.detail && typeof e.detail === "object" ? e.detail : {};
        if (d.code !== "password_needed" && d.code !== "password_wrong") throw e;
        const pw = await ST.askPassword({ wrong: d.code === "password_wrong", savedFailed: !!d.saved_failed, canSave: !!d.can_save });
        if (!pw) return;
        body = { ...body, password: pw.password, remember: pw.remember };
      }
    }
  } catch (e) { errorToast({ message: ST.say(e) }); } finally { busy--; }
}
async function unreadDismiss(i) {
  try { S = await DEL("/statements/" + id + "/unread/" + i); render(true); } catch (e) { errorToast({ message: ST.say(e) }); }
}
function unreadSheet(i) {
  const u = S.unread[i];
  const body = '<p class="w-glf"><code>' + esc(u.text) + "</code></p>" +
    '<label class="w-sfield"><span>' + esc(t("Date")) + '</span><input type="date" id="ur-date"></label><label class="w-sfield"><span>' + esc(t("Name")) + '</span><input id="ur-name"></label>' +
    '<label class="w-sfield"><span>' + esc(t("Amount")) + '</span><input id="ur-amount" inputmode="decimal"></label>' +
    '<label class="w-sfield"><span>' + esc(t("Money")) + '</span><select id="ur-dir"><option value="out">' + esc(t("Money out")) + '</option><option value="in">' + esc(t("Money in")) + "</option></select></label>";
  openDialog({ title: esc(t("Make a row")), body, ok: esc(t("Add row")), onOk: async (r) => {
    const amount = parseAmt(r.querySelector("#ur-amount").value), date = r.querySelector("#ur-date").value;
    if (!date || !(amount > 0)) { dialogError(t("Enter a date and an amount.")); return false; }
    try { S = await POST("/statements/" + id + "/rows?unread=" + i, { date, amount: amount.toFixed(2), name: r.querySelector("#ur-name").value, direction: r.querySelector("#ur-dir").value }); render(true); return true; } catch (e) { dialogError(ST.say(e)); return false; }
  } });
}
async function newAccount(hint) {
  const name = hint.replace(/\s+/g, " ").slice(0, 60);
  await put({ create_accounts: { [hint]: name } });
  const core = await import("../../core.js");
  try { state.accounts = await GET("/accounts"); } catch (e) { /* shown next time */ }
  render(true);
}

/* The edit sheet: everything about one row, on a phone and from "More" on a PC */
function sheet(r) {
  if (!r) return;
  const done = S.status === "done";
  const cats = (state.categories || []).map((c) => '<option value="' + esc(c) + '">').join("");
  const friends = FR.active();
  const shares = r.friend_shares || {};
  const costs = r.type === "transfer" && r.other_friend ? FR.openCosts(r.other_friend, r.direction === "in" ? "from" : "to") : [];
  const links = new Map((r.settles || []).map((s) => [s.transaction_id, s.cents]));
  const body = '<p class="w-glf st-orig"><b>' + esc(t("Original text")) + ":</b> <code>" + esc(r.raw) + "</code></p>" + (r.reason ? '<p class="w-glf">' + esc(r.reason) + "</p>" : "") + stAI.sheetNote(r) +
    (r.attention.length ? '<p class="w-glf st-bad">' + esc(why(r)) + "</p>" : "") +
    '<label class="w-sfield"><span>' + esc(t("Date")) + '</span><input type="date" id="sh-date" value="' + esc(r.date || "") + '"></label>' +
    '<label class="w-sfield"><span>' + esc(t("Name")) + '</span><input id="sh-name" value="' + esc(r.name) + '"></label>' +
    '<label class="w-sfield"><span>' + esc(t("Amount")) + '</span><input id="sh-amount" inputmode="decimal" value="' + esc(r.amount) + '"></label>' +
    (r.direction ? "" : '<label class="w-sfield"><span>' + esc(t("Money")) + '</span><select id="sh-dir"><option value="">' + esc(t("Choose")) + '</option><option value="out">' + esc(t("Money out")) + '</option><option value="in">' + esc(t("Money in")) + "</option></select></label>") +
    '<label class="w-sfield"><span>' + esc(t("Type")) + '</span><select id="sh-type">' + typeOptions(r.type, r.direction) + "</select></label>" +
    (accts().length ? '<label class="w-sfield"><span>' + esc(t("Account")) + '</span><select id="sh-acct"><option value="">' + esc(t("No account")) + "</option>" + accts().map((a) => '<option value="' + esc(a.id) + '"' + (a.id === r.account_id ? " selected" : "") + ">" + esc(A.label(a)) + "</option>").join("") + "</select></label>" : "") +
    (r.type === "transfer" ? '<label class="w-sfield"><span>' + esc(r.direction === "in" ? t("From") : t("To")) + '</span><select id="sh-other">' + sideOptions(r) + "</select></label>"
      : '<label class="w-sfield"><span>' + esc(t("Category")) + '</span><input id="sh-cat" list="sh-cats" value="' + esc(r.category || "") + '"><datalist id="sh-cats">' + cats + "</datalist></label>") +
    (couple() && r.type !== "transfer" ? '<label class="w-sfield"><span>' + esc(t("Whose")) + '</span><select id="sh-person"><option value="shared"' + (r.shared || r.person_id == null ? " selected" : "") + ">" + esc(t("Shared")) + "</option>" + state.people.map((p) => '<option value="' + p.id + '"' + (r.person_id === p.id ? " selected" : "") + ">" + esc(p.name) + "</option>").join("") + "</select></label>" : "") +
    (r.type === "expense" ? '<label class="w-sfield"><span>' + esc(t("Tags")) + '</span><input id="sh-tags" value="' + esc((r.tags || []).join(", ")) + '"></label>' : "") +
    (r.type === "expense" && friends.length ? '<div class="w-glh">' + esc(t("Shared with friends")) + "</div>" + friends.map((x) => '<label class="w-sfield st-fs"><span>' + esc(x.name) + '</span><input data-fs="' + esc(x.id) + '" inputmode="decimal" placeholder="0" value="' + (shares[x.id] ? (shares[x.id] / 100).toFixed(2) : "") + '"></label>').join("") +
      '<p class="w-glf">' + esc(t("What each friend owes. Only the rest counts as your spending.")) + "</p>" : "") +
    (costs.length ? '<div class="w-glh">' + esc(t("Repayment for")) + "</div>" + costs.map((c) => '<label class="w-sfield st-fs"><span>' + esc((c.x.n || c.x.c) + " · " + dlab(c.x.d) + " · " + f(c.open / 100)) + '</span><input data-lk="' + esc(String(c.x.id).replace(/-/g, "")) + '" data-open="' + c.open + '" inputmode="decimal" placeholder="0" value="' +
      (links.has(String(c.x.id).replace(/-/g, "")) ? (links.get(String(c.x.id).replace(/-/g, "")) / 100).toFixed(2) : "") + '"></label>').join("") : "") +
    '<label class="w-sfield"><span>' + esc(t("Note")) + '</span><input id="sh-note" value="' + esc(r.note || "") + '"></label>' +
    (done ? "" : '<label class="w-sfield"><span>' + esc(t("What to do")) + '</span><select id="sh-action">' + [["", t("Decide later")], ["add", t("Add")], ["skip", t("Skip")]].concat(r.match_id ? [["match", t("Link to the matching entry")]] : []).map(([k, l]) => '<option value="' + k + '"' + ((r.filled.action === "user" ? r.action : "") === k ? " selected" : "") + ">" + esc(l) + "</option>").join("") + "</select></label>") +
    (r.from_file ? "" : '<button type="button" class="w-link" id="sh-del">' + esc(t("Remove this row")) + "</button>");
  openDialog({ title: esc(t("Row")), body, ok: done ? null : esc(t("Save")), wide: true, onOk: async (root) => {
    const q = (i) => root.querySelector("#" + i);
    const amount = parseAmt(q("sh-amount").value);
    if (!(amount > 0)) { dialogError(t("Enter an amount.")); return false; }
    const b = { date: q("sh-date").value, name: q("sh-name").value, amount: amount.toFixed(2), type: q("sh-type").value, note: q("sh-note").value };
    if (q("sh-dir") && q("sh-dir").value) b.direction = q("sh-dir").value;
    if (q("sh-acct")) b.account_id = q("sh-acct").value || null;
    if (q("sh-cat")) b.category = q("sh-cat").value;
    if (q("sh-other")) { const v = q("sh-other").value; if (v.startsWith("a:")) { b.other_account = v.slice(2); b.other_friend = null; } else if (v.startsWith("f:")) { b.other_friend = v.slice(2); b.other_account = null; } }
    if (q("sh-person")) { if (q("sh-person").value === "shared") { b.shared = true; b.person_id = null; } else b.person_id = Number(q("sh-person").value); }
    if (q("sh-tags")) b.tags = q("sh-tags").value.split(",").map((x) => x.trim()).filter(Boolean);
    const fs = {};
    root.querySelectorAll("[data-fs]").forEach((i) => { const v = parseAmt(i.value); if (v > 0) fs[i.dataset.fs] = toCents(v); });
    if (root.querySelector("[data-fs]")) b.friend_shares = fs;
    const lk = [];
    root.querySelectorAll("[data-lk]").forEach((i) => { const v = parseAmt(i.value); if (v > 0) lk.push({ transaction_id: i.dataset.lk, cents: Math.min(toCents(v), Number(i.dataset.open)) }); });
    if (root.querySelector("[data-lk]")) b.settles = lk;
    if (q("sh-action") && q("sh-action").value !== (r.filled.action === "user" ? r.action : "")) b.action = q("sh-action").value;
    // Only what was changed is sent, so what the sheet did not touch is not marked as the user's own
    const same = { date: r.date || "", name: r.name, amount: Number(r.amount).toFixed(2), type: r.type, note: r.note || "", account_id: r.account_id || null, category: r.category || "",
      other_account: r.other_account || null, other_friend: r.other_friend || null, tags: JSON.stringify(r.tags || []), friend_shares: JSON.stringify(r.friend_shares || {}),
      settles: JSON.stringify(r.settles || []), shared: !!(r.shared || r.person_id == null), person_id: r.person_id == null ? null : r.person_id };
    const suggested = r.filled.type === "suggest";
    for (const k of Object.keys(b)) {
      if (k === "direction" || k === "action") continue;
      const cur = same[k], now = k === "tags" || k === "friend_shares" || k === "settles" ? JSON.stringify(b[k] || (k === "tags" ? [] : k === "settles" ? [] : {})) : b[k];
      // A suggested transfer is confirmed by saving: its type and other side are always sent
      if (suggested && (k === "type" || k === "other_account" || k === "other_friend")) continue;
      if (k in same && cur === now) delete b[k];
    }
    if (b.shared && b.person_id === null && same.shared && same.person_id === null) { delete b.shared; delete b.person_id; }
    if (!Object.keys(b).length) return true;
    try {
      const out = await PUT("/statements/" + id + "/rows/" + r.id, b);
      Object.assign(r, out.row);
      await load(true);
      return true;
    } catch (e) { dialogError(ST.say(e)); return false; }
  }, onOpen: (root) => {
    stAI.bindSheet(root, r, closeDialog);
    const del = root.querySelector("#sh-del");
    if (del) del.addEventListener("click", async () => { closeDialog(); try { S = await DEL("/statements/" + id + "/rows/" + r.id); render(true); } catch (e) { errorToast({ message: ST.say(e) }); } });
  } });
}
