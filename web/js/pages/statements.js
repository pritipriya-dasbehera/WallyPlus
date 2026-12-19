/* Statements: /statements is the list and the upload area; /statements/<id> is one statement's scratch pad
   (pages/statements/detail.js, and mapping.js for a file whose columns were not recognised).
   A file is read on the server and kept there, so one uploaded on the phone can be finished on the PC. */
import { state, t, tn, esc, GET, DEL, icon, dlabY } from "../core.js";
import { headActions, navigate, refresh } from "../shell.js";
import { toast, errorToast, empty, confirmDialog } from "../ui.js";
import * as A from "../accounts.js";
import * as ST from "../statements.js";
import * as detail from "./statements/detail.js";

let root = null, mode = "list", list = null, busy = false, accountId = "";

export function mount(el, route) {
  root = el;
  mode = route.rest[0] ? "detail" : "list";
  if (mode === "detail") return detail.mount(el, route.rest[0]);
  root.addEventListener("click", onClick);
  root.addEventListener("change", onChange);
  root.addEventListener("dragover", (ev) => { const d = ev.target.closest(".w-drop"); if (d) { ev.preventDefault(); d.classList.add("over"); } });
  root.addEventListener("dragleave", (ev) => { const d = ev.target.closest(".w-drop"); if (d) d.classList.remove("over"); });
  root.addEventListener("drop", (ev) => { const d = ev.target.closest(".w-drop"); if (!d) return; ev.preventDefault(); d.classList.remove("over"); const fl = ev.dataTransfer.files[0]; if (fl) send(fl); });
  load();
}
export function unmount() {
  if (mode === "detail") detail.unmount();
  else if (root) { root.removeEventListener("click", onClick); root.removeEventListener("change", onChange); }
  root = null;
}
export function update() { if (mode === "detail") detail.update(); }

async function load() {
  render();
  try { list = await GET("/statements"); } catch (e) { errorToast(e); list = []; }
  state.stOpen = list.filter((s) => s.status !== "done").length;
  if (root) render();
  refresh({});
}

function render() {
  if (!root) return;
  const open = (list || []).filter((s) => s.status !== "done"), done = (list || []).filter((s) => s.status === "done");
  const accts = A.active();
  root.innerHTML =
    '<header class="w-head s-head ac-head"><div class="s-titlew"><h3 class="s-title">' + esc(t("Statements")) + "</h3></div>" + headActions("", { household: true, note: t("Statements are for the whole household.") }) + "</header>" +
    '<div class="ac-page st-page">' +
    '<section class="ac-card st-up">' +
    (accts.length ? '<label class="w-sfield"><span>' + esc(t("Account")) + '</span><select id="st-account"><option value="">' + esc(t("Let Wally find out")) + "</option>" +
      accts.map((a) => '<option value="' + esc(a.id) + '"' + (a.id === accountId ? " selected" : "") + ">" + esc(A.label(a)) + "</option>").join("") + "</select></label>" : "") +
    '<label class="w-drop" data-k="drop">' + icon("upload", "w-drop-i") + "<b>" + esc(busy ? t("Reading the file…") : t("Drop a statement here, or choose a file")) + "</b><span>" +
    esc(t("PDF, CSV, XLSX or XLS, also with a password. Nothing is added until you check it and confirm.")) + "</span>" +
    '<input type="file" id="st-file" accept=".pdf,.csv,.xls,.xlsx,application/pdf,text/csv" class="w-vh"' + (busy ? " disabled" : "") + '><span class="w-btn ghost" aria-hidden="true">' + esc(t("Choose a file")) + "</span></label></section>" +
    (list === null ? "" : section(t("Waiting to be checked"), open) + section(t("Added"), done)) +
    (list && !list.length ? '<section class="w-panel">' + empty("file", esc(t("No statements yet")), esc(t("Upload a bank or UPI statement. Wally reads it, you correct it, and only then it is added."))) + "</section>" : "") +
    "</div>";
}

function section(title, items) {
  if (!items.length) return "";
  const row = (s) => {
    const c = s.counts, needs = c.attention, says = s.status === "mapping" ? t("Choose the columns") : s.status === "done" ? tn(c.rows, "{n} row", "{n} rows") : needs ? tn(needs, "{n} row needs a look", "{n} rows need a look") : t("Ready to add");
    const when = s.period_from && s.period_to ? dlabY(s.period_from) + " – " + dlabY(s.period_to) : "";
    return '<a class="w-li ac-row st-row" href="/statements/' + esc(s.id) + '" data-link><span class="w-ico ac-ico">' + icon("file") + "</span><div><h6>" + esc(s.filename || t("Statement")) + "</h6><p>" +
      esc([A.name(s.account_id), when, says].filter(Boolean).join(" · ")) + '</p></div><span class="w-amt amt' + (needs ? " neg" : "") + '">' + (s.status === "done" ? "" : esc(String(needs || ""))) + "</span></a>";
  };
  return '<section class="w-panel ac-list" aria-label="' + esc(title) + '"><div class="w-glh">' + esc(title) + '</div><div class="w-list">' + items.map(row).join("") + "</div></section>";
}

async function send(file) {
  if (busy) return;
  busy = true;
  render();
  try {
    const made = await ST.upload(file, accountId || null);
    if (made) { state.stOpen = (state.stOpen || 0) + 1; navigate("/statements/" + made.id); return; }
  } catch (e) {
    const d = e.detail && typeof e.detail === "object" ? e.detail : {};
    if (e.status === 409 && d.id) { toast(t("This file was uploaded before. Opening it.")); navigate("/statements/" + d.id); return; }
    errorToast({ message: ST.say(e) });
  } finally { busy = false; if (root && mode === "list") render(); }
}

function onChange(ev) {
  if (ev.target.id === "st-file" && ev.target.files[0]) { const fl = ev.target.files[0]; ev.target.value = ""; send(fl); }
  if (ev.target.id === "st-account") accountId = ev.target.value;
}
function onClick() { /* the rows are links */ }
