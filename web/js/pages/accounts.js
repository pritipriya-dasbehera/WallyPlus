/* Accounts: what each of your accounts holds.
   /accounts      the total of the accounts in use, then a row for each with its balance; archived ones are folded
                  away and left out of the total. New account, Transfer, reordering.
   /accounts/<id> one account: its balance, then its transactions and transfers together, newest first, each with
                  the balance after it. Entries on or before the day the balance was known show none: they are
                  already in it. A click opens the entry to edit.
   The sums are in js/accounts.js; the transfer sheet is js/transfer.js. Accounts are the household's: the
   person menu says Everyone, as Budget's does. */
import { state, t, tn, esc, f, bigMoney, icon, tile, dlabW, dlabY, TODAY, GET, POST, PUT, DEL, toCents, reloadLedger, reloadRules } from "../core.js";
import { headActions, navigate, refresh } from "../shell.js";
import { openDialog, closeDialog, dialogError, toast, errorToast, confirmDialog, empty, seg } from "../ui.js";
import { openTransfer } from "../transfer.js";
import * as A from "../accounts.js";
import { hasFiles } from "../details.js";
import { pickRow, syncPicks } from "../add/phone.js";

const PAGE = 100;
const ui = { id: null, order: false, limit: PAGE };
let root = null;

const bdi = (html) => "<bdi>" + html + "</bdi>";
const m = (cents) => bdi(esc(f(cents / 100)));
const bdiText = (cents) => f(cents / 100);

/* ---------- page ---------- */
export function mount(el, route) {
  root = el;
  ui.id = route.rest[0] || null;
  ui.order = false;
  ui.limit = PAGE;
  root.addEventListener("click", onClick);
  render();
}
export function unmount() {
  if (root) root.removeEventListener("click", onClick);
  root = null;
}
export function update() { if (root) render(); }

function render() {
  if (!root) return;
  // An account that is gone (deleted from another device, say): back to the list
  if (ui.id && !A.account(ui.id)) { ui.id = null; history.replaceState(history.state, "", "/accounts"); }
  const a = A.account(ui.id);
  const title = a ? esc(a.name) : t("Accounts");
  root.innerHTML =
    (a ? '<a class="w-link ac-back" href="/accounts" data-link>' + icon("left") + esc(t("Accounts")) + "</a>" : "") +
    '<header class="w-head s-head ac-head"><div class="s-titlew"><h3 class="s-title">' + title + "</h3></div>" +
    // Accounts are the household's: the person menu says Everyone, with the people disabled
    headActions("", { household: true, note: t("Accounts are for the whole household.") }) + "</header>" +
    '<div class="ac-page">' + (a ? detail(a) : list()) + "</div>";
}

/* ---------- the list ---------- */
function list() {
  if (!state.accounts.length) {
    return '<section class="w-panel">' + empty("wallet", esc(t("No accounts yet")),
      esc(t("Add your bank, your cash, cards and wallets to see what each holds. Moving money between them is a transfer: it never counts as spending or income.")),
      '<button type="button" class="w-btn primary" data-act="new">' + icon("plus") + esc(t("New account")) + "</button>") + "</section>";
  }
  const live = state.accounts.filter((a) => !a.archived), old = state.accounts.filter((a) => a.archived);
  const acts = '<div class="ac-acts"><button type="button" class="w-btn primary" data-act="new">' + icon("plus") + "<span>" + esc(t("New account")) + "</span></button>" +
    (live.length >= 2 ? '<button type="button" class="w-btn ghost" data-act="transfer">' + icon("swap") + "<span>" + esc(t("Transfer")) + "</span></button>" : "") +
    '<a class="w-btn ghost" href="/statements" data-link>' + icon("file") + "<span>" + esc(t("Statements")) + "</span></a>" +
    (live.length >= 2 ? '<button type="button" class="w-btn ghost" data-act="order" aria-pressed="' + ui.order + '">' + esc(ui.order ? t("Done") : t("Reorder")) + "</button>" : "") + "</div>";
  return '<section class="rec-sum ac-sum ac-card" aria-live="polite"><span class="rec-eye">' + esc(t("Total")) + '</span><b class="rec-big amt">' + bdi(bigMoney(A.total() / 100)) + "</b>" +
      '<span class="rec-line">' + esc(tn(live.length, "{n} account", "{n} accounts")) + "</span></section>" + acts +
    '<section class="w-panel ac-list" aria-label="' + esc(t("Accounts")) + '">' + (live.length ? '<div class="w-list">' + live.map((a, i) => row(a, i, live.length)).join("") + "</div>"
      : '<div class="w-empty"><b>' + esc(t("Every account is archived")) + "</b></div>") + "</section>" +
    (old.length ? '<details class="w-panel ac-old"><summary>' + esc(tn(old.length, "{n} archived account", "{n} archived accounts")) + '</summary><div class="w-list">' + old.map((a) => row(a, 0, 0, true)).join("") + "</div></details>" : "");
}
function row(a, i, n, archived) {
  const sub = A.kindLabel(a.kind) + (a.last4 ? " ····" + a.last4 : "");
  const inner = '<span class="w-ico ac-ico">' + icon(A.kindIcon(a.kind)) + "</span><div><h6>" + esc(a.name) + "</h6><p>" + esc(sub) + '</p></div><span class="w-amt amt">' + m(A.balance(a)) + "</span>";
  if (!ui.order || archived) return '<a class="w-li ac-row" href="/accounts/' + esc(a.id) + '" data-link>' + inner + "</a>";
  // Reordering: the same row with its own up and down, not a link
  const mv = (k, ic, label) => '<button type="button" class="w-x" data-mv="' + k + '" data-id="' + esc(a.id) + '" aria-label="' + esc(label + ": " + a.name) + '"' + ((k < 0 && i === 0) || (k > 0 && i === n - 1) ? " disabled" : "") + ">" + icon(ic) + "</button>";
  return '<div class="w-li ac-row ac-moving">' + inner + '<span class="ac-mv">' + mv(-1, "up", t("Move up")) + mv(1, "down", t("Move down")) + "</span></div>";
}

/* ---------- one account ---------- */
function detail(a) {
  const hist = A.history(a), shown = hist.slice(0, ui.limit);
  const inc = hist.filter((e) => e.included).length, up = hist.filter((e) => e.upcoming).length;
  const known = '<div class="ac-known"><span>' + esc(t("Balance on {date}", { date: dlabY(a.balance_date) })) + '</span><b class="amt">' + m(toCents(Number(a.balance))) + "</b></div>";
  let html = "", day = null, marked = false;
  for (const e of shown) {
    // The balance as it was told sits where its day begins: what is older is already in it
    if (!marked && e.included) { html += known; marked = true; day = null; }
    if (e.d !== day) { day = e.d; html += '<div class="w-dayh">' + esc(dlabW(e.d)) + "</div>"; }
    html += entry(e);
  }
  if (!marked && shown.length === hist.length) html += known;
  const more = hist.length > shown.length ? '<button type="button" class="w-link ac-more" data-act="more">' + esc(t("Show {n} more", { n: Math.min(PAGE, hist.length - shown.length) })) + "</button>" : "";
  const sub = A.kindLabel(a.kind) + (a.last4 ? " ····" + a.last4 : "") + (a.archived ? " · " + t("Archived") : "");
  // What the figure is, and what it leaves out: nothing here claims more than it counts
  const notes = [t("Balance today")];
  if (inc) notes.push(tn(inc, "{n} entry on or before {date} is already in the balance", "{n} entries on or before {date} are already in the balance", { date: dlabY(a.balance_date) }));
  if (up) notes.push(tn(up, "{n} upcoming entry is not counted yet", "{n} upcoming entries are not counted yet"));
  return '<section class="rec-sum ac-sum ac-card" aria-live="polite"><span class="rec-eye">' + esc(sub) + '</span><b class="rec-big amt">' + bdi(bigMoney(A.balance(a) / 100)) + "</b>" +
      '<span class="rec-line">' + esc(notes.join(" · ")) + "</span></section>" +
    '<div class="ac-acts"><button type="button" class="w-btn ghost" data-act="edit">' + icon("edit") + "<span>" + esc(t("Edit")) + "</span></button>" +
      (A.active().length >= 2 || (a.archived && A.active().length >= 1) ? '<button type="button" class="w-btn ghost" data-act="transfer">' + icon("swap") + "<span>" + esc(t("Transfer")) + "</span></button>" : "") + "</div>" +
    '<section class="w-panel ac-hist" aria-label="' + esc(t("History")) + '">' + (hist.length ? html + more : empty("list", esc(t("Nothing yet")), esc(t("Transactions and transfers in this account show here, with the balance after each.")))) + "</section>";
}
/* A transaction or a transfer, with the balance after it; or why it has none */
function entry(e) {
  const pos = e.cents > 0;
  const after = e.run !== null ? bdi(esc(f(e.run / 100))) : e.included ? esc(t("Already included")) : e.upcoming ? esc(t("Upcoming")) : "";
  const amount = '<span class="w-amt amt' + (pos ? " pos" : "") + '">' + bdi((pos ? "+" : "") + esc(f(e.cents / 100))) + (after ? "<small>" + after + "</small>" : "") + "</span>";
  const clip = (kind, id) => (hasFiles(kind, id) ? '<span class="tx-clip" role="img" aria-label="' + esc(t("Has bills or photos")) + '">' + icon("l-paperclip") + "</span>" : "");
  if (e.kind === "tx") {
    const x = e.x, ft = A.fromTo(x);
    return '<button type="button" class="w-li ac-ent" data-ent="tx" data-id="' + esc(x.id) + '">' + tile(x.c) + "<div><h6>" + esc(x.n || x.c) + clip("transaction", x.id) + "</h6><p>" +
      esc(t("{from} → {to}", { from: ft.from, to: ft.to })) + "</p></div>" + amount + "</button>";
  }
  const s = A.transferSides(e.m);
  return '<button type="button" class="w-li ac-ent" data-ent="transfer" data-id="' + esc(e.m.id) + '"><span class="w-ico ac-ico">' + icon("swap") + "</span><div><h6>" + esc(t("Transfer")) + (e.m.note ? " · " + esc(e.m.note) : "") + clip("transfer", e.m.id) +
    "</h6><p>" + esc(t("{from} → {to}", { from: s.from, to: s.to })) + "</p></div>" + amount + "</button>";
}

/* ---------- events ---------- */
function onClick(ev) {
  const b = ev.target.closest("[data-act],[data-mv],[data-ent]");
  if (!b) return;
  if (b.dataset.act === "new") return openAccount(null);
  if (b.dataset.act === "edit") return openAccount(A.account(ui.id));
  if (b.dataset.act === "transfer") return openTransfer(ui.id ? { from: ui.id } : undefined);
  if (b.dataset.act === "order") { ui.order = !ui.order; render(); return; }
  if (b.dataset.act === "more") { ui.limit += PAGE; render(); return; }
  if (b.dataset.mv) return move(b.dataset.id, +b.dataset.mv);
  if (b.dataset.ent === "tx") { const x = state.tx.find((y) => y.id === b.dataset.id); if (x) import("../add.js").then((mod) => mod.openAdd({ tx: x })); return; }
  if (b.dataset.ent === "transfer") { const tr = state.transfers.find((y) => y.id === b.dataset.id); if (tr) openTransfer({ transfer: tr }); }
}

/* Up or down among the accounts in use (archived ones keep their places) */
async function move(id, k) {
  const ids = state.accounts.map((a) => a.id), i = ids.indexOf(id);
  let j = i + k;
  while (j >= 0 && j < ids.length && A.account(ids[j]).archived) j += k;
  if (i < 0 || j < 0 || j >= ids.length) return;
  [ids[i], ids[j]] = [ids[j], ids[i]];
  try { state.accounts = await PUT("/accounts/order", ids); } catch (e) { errorToast(e); return; }
  render();
  refresh({ accounts: true });
  const again = root && root.querySelector('[data-mv="' + k + '"][data-id="' + id + '"]:not(:disabled)') || (root && root.querySelector('[data-mv][data-id="' + id + '"]:not(:disabled)'));
  if (again) again.focus();
}

/* ---------- the account sheet ----------
   The balance is what the account held at the end of a day. Entries on that day are either added to it ("Count them":
   the day stored is the one before) or already in it ("Already in this balance": the day stored is the one typed).
   What is stored and how balances are worked out do not change. Editing shows the day after the stored one with
   "Count them", so saving again and again stores the same day.
   A card's balance is asked as what you owe, a positive number, with In credit for the other way. */
function openAccount(a) {
  const edit = !!a;
  let kind = a ? a.kind : "bank";
  const stored = a ? toCents(Number(a.balance)) : 0;
  let owe = stored <= 0;      // a card: owing is the usual state
  let count = true;           // "Count them" is the default, also when editing (the day shown is then the stored day + 1)
  const amt = (c) => (c === 0 ? "" : (Math.abs(c) / 100).toFixed(2));
  const first = a ? (kind === "card" ? amt(stored) : stored === 0 ? "" : (stored / 100).toFixed(2)) : "";
  openDialog({
    title: esc(edit ? t("Edit account") : t("New account")), ok: t("Save"), kind: "sheet",
    body:
      '<div class="w-gl"><label class="w-gr"><span class="k">' + t("Name") + '</span><input id="ac-name" class="w-end" maxlength="60" autocomplete="off" value="' + esc(a ? a.name : "") +
        '" placeholder="' + esc(t("Santander, Cash, Visa…")) + '" aria-label="' + esc(t("Name")) + '"></label>' +
      '<div class="w-gr"><span class="k">' + t("Kind") + "</span>" + seg("ac-kind", A.KINDS.map((k) => [k, esc(A.kindLabel(k))]), kind, t("Kind"), "sm") + "</div>" +
      '<label class="w-gr" id="ac-l4row"' + (kind === "cash" ? " hidden" : "") + '><span class="k">' + t("Last 4 digits") + '</span><input id="ac-last4" class="w-end" inputmode="numeric" maxlength="4" autocomplete="off" value="' + esc(a ? a.last4 : "") +
        '" placeholder="' + esc(t("Optional")) + '" aria-label="' + esc(t("Last 4 digits")) + '"></label>' +
      '<label class="w-gr"><span class="k" id="lbl-acb"></span><input id="ac-bal" class="w-end" inputmode="decimal" autocomplete="off" value="' + esc(first) + '" placeholder="0" aria-labelledby="lbl-acb"></label>' +
      '<div class="w-gr" id="ac-dirrow"><span class="k">' + t("The card is") + "</span>" + seg("ac-dir", [["owe", esc(t("Owing"))], ["credit", esc(t("In credit"))]], owe ? "owe" : "credit", t("The card is"), "sm") + "</div>" +
      '<label class="w-gr"><span class="k" id="lbl-acd">' + t("Balance on") + '</span><input type="date" id="ac-date" class="w-adate" aria-labelledby="lbl-acd" value="' + esc(a ? A.dayAfter(a.balance_date) : TODAY) + '"></label>' +
      '<div class="w-gr"><span class="k">' + t("Entries on this day") + "</span>" + seg("ac-count", [["count", esc(t("Count them"))], ["in", esc(t("Already in this balance"))]], count ? "count" : "in", t("Entries on this day"), "sm") + "</div></div>" +
      '<p class="w-err w-glf" id="ac-read" aria-live="polite"></p>' +
      '<div class="w-gl" id="ac-today" hidden><p class="w-glf">' + esc(t("Is this the balance today?")) + '</p><button type="button" class="w-gr acc" id="ac-todaybtn">' + esc(t("Yes, use today’s date")) + "</button></div>" +
      '<p class="w-glf" id="ac-help"></p>' +
      (edit ? '<div class="w-gl"><button type="button" class="w-gr acc" id="ac-arch">' + esc(a.archived ? t("Use this account again") : t("Archive")) + '</button><button type="button" class="w-gr red" id="ac-del">' + esc(t("Delete account")) + "</button></div>" : ""),
    onOpen: (r) => {
      const ok = r.querySelector("[data-dlg-ok]"), val = (id) => r.querySelector("#" + id).value;
      // The balance in cents, the way the sheet reads it; null when it cannot be read
      const read = () => {
        const raw = val("ac-bal").trim();
        if (raw === "") return { cents: 0 };
        const p = A.parseMoney(raw);
        if (!p) return { err: t("Can’t read this amount. Use digits and at most two decimals, like 1,234.50.") };
        // A card's amount has no sign: Owing or In credit says which way
        if (kind === "card" && p.cents < 0) return { err: t("Write a card’s amount without a minus sign. Choose Owing or In credit.") };
        return kind === "card" ? { cents: (owe ? -1 : 1) * p.cents, ambiguous: p.ambiguous } : p;
      };
      const storedDay = () => (count ? A.dayBefore(val("ac-date")) : val("ac-date"));
      const setCount = (v) => { count = v === "count"; r.querySelectorAll("#ac-count [data-v]").forEach((y) => y.setAttribute("aria-pressed", String(y.dataset.v === v))); };
      const paint = () => {
        r.querySelector("#lbl-acb").textContent = kind === "card" ? (owe ? t("Amount you owe") : t("Amount in credit")) : t("Balance");
        r.querySelector("#ac-dirrow").hidden = kind !== "card";
        const p = read();
        const note = r.querySelector("#ac-read");
        // When "12,345" could be 12.345, say how it was read
        note.classList.toggle("w-err", !!(p && p.err));
        note.textContent = p && p.err ? p.err : p && p.ambiguous ? t("Read as {amount}", { amount: f(p.cents / 100) }) : "";
        const bad = !!(p && p.err);
        r.querySelector("#ac-bal").setAttribute("aria-invalid", String(bad));
        r.querySelector("#ac-help").textContent = count ? t("The balance before anything you enter for that day.") : t("The balance at the end of that day. Counting starts the next day.");
        // An older balance with a new amount and the same day: entries since that day would be counted twice
        r.querySelector("#ac-today").hidden = !(edit && p && !p.err && p.cents !== stored && a.balance_date < TODAY && val("ac-date") && storedDay() === a.balance_date);
        ok.disabled = !val("ac-name").trim() || (kind !== "cash" && !/^(\d{4})?$/.test(val("ac-last4").trim())) || bad || !val("ac-date");
      };
      r.addEventListener("input", paint);
      const pick = (id, fn) => r.querySelector("#" + id).addEventListener("click", (ev) => {
        const x = ev.target.closest("[data-v]");
        if (!x) return;
        r.querySelectorAll("#" + id + " [data-v]").forEach((y) => y.setAttribute("aria-pressed", String(y === x)));
        fn(x.dataset.v);
        paint();
      });
      pick("ac-kind", (v) => {
        // Leaving or entering Card: the same money, written the other way (owing is a positive number on a card)
        const p = A.parseMoney(val("ac-bal").trim() || "0");
        if (p && (v === "card") !== (kind === "card")) {
          const input = r.querySelector("#ac-bal");
          if (v === "card") { owe = p.cents <= 0; input.value = amt(p.cents); }
          else { input.value = p.cents === 0 ? "" : ((owe ? -1 : 1) * Math.abs(p.cents) / 100).toFixed(2); }
        }
        kind = v;
        r.querySelector("#ac-l4row").hidden = kind === "cash";
      });
      pick("ac-dir", (v) => { owe = v === "owe"; });
      pick("ac-count", (v) => { count = v === "count"; });
      r.querySelector("#ac-todaybtn").addEventListener("click", () => { r.querySelector("#ac-date").value = TODAY; setCount("in"); paint(); });
      if (edit) {
        r.querySelector("#ac-arch").addEventListener("click", () => archive(a, !a.archived));
        r.querySelector("#ac-del").addEventListener("click", () => removeFlow(a));
      }
      paint();
      r.querySelector("#ac-name").focus();
    },
    onOk: async (r) => {
      const raw = r.querySelector("#ac-bal").value.trim();
      const p = raw === "" ? { cents: 0 } : A.parseMoney(raw);
      if (!p || (kind === "card" && p.cents < 0)) return false;
      const cents = kind === "card" ? (owe ? -1 : 1) * p.cents : p.cents;
      const day = r.querySelector("#ac-date").value;
      // "Count them": the balance was true at the end of the day before
      const body = { name: r.querySelector("#ac-name").value.trim(), kind, last4: kind === "cash" ? "" : r.querySelector("#ac-last4").value.trim(), balance: (cents / 100).toFixed(2), balance_date: count ? A.dayBefore(day) : day };
      try {
        const saved = edit ? await PUT("/accounts/" + a.id, body) : await POST("/accounts", body);
        A.upsertAccount(saved);
        refresh({ accounts: true });
        toast(edit ? t("Account saved") : t("Account added"));
      } catch (e) { dialogError(e.message); return false; }
    },
  });
}

/* Archived: out of the total and out of the add sheet, with everything it holds kept. Undo uses it again. */
async function archive(a, on) {
  try { A.upsertAccount(await PUT("/accounts/" + a.id, { archived: on })); } catch (e) { dialogError(e.message); return; }
  closeDialog();
  refresh({ accounts: true });
  toast(on ? t("{name} archived", { name: a.name }) : t("{name} is in use again", { name: a.name }), async () => { A.upsertAccount(await PUT("/accounts/" + a.id, { archived: !on })); refresh({ accounts: true }); });
}

/* ---------- deleting ---------- */
async function removeFlow(a) {
  let use;
  try { use = await GET("/accounts/" + a.id + "/usage"); } catch (e) { dialogError(e.message); return; }
  closeDialog();
  if (!use.transactions && !use.rules && !use.transfers) {
    if (!(await confirmDialog(esc(t("Delete {name}?", { name: a.name })), esc(t("Nothing is in it. This can’t be undone.")), esc(t("Delete")), true))) return;
    try { await DEL("/accounts/" + a.id); } catch (e) { errorToast(e); return; }
    return afterDelete(a);
  }
  moveSheet(a, use);
}
/* In use: its entries move to another account (or to none) first, or it is archived instead */
function moveSheet(a, use) {
  const what = new Intl.ListFormat(document.documentElement.lang || undefined, { type: "conjunction" }).format([
    use.transactions ? tn(use.transactions, "{n} transaction", "{n} transactions") : "", use.rules ? tn(use.rules, "{n} recurring bill", "{n} recurring bills") : "",
    use.transfers ? tn(use.transfers, "{n} transfer", "{n} transfers") : "",
  ].filter(Boolean));
  // Transfers need an account on both sides: they can only move to another one
  const options = state.accounts.filter((x) => x.id !== a.id).map((x) => '<option value="' + esc(x.id) + '">' + esc(x.name) + "</option>").join("") +
    (use.transfers ? "" : '<option value="none">' + esc(t("No account")) + "</option>");
  // What the move does to the balances, said before it is confirmed: this account's own starting balance goes with it
  const effect = (id) => {
    const to = A.account(id);
    if (!to) return t("{name}’s balance of {balance} is not moved. These entries will have no account.", { name: a.name, balance: bdiText(toCents(Number(a.balance))) });
    const now = A.balance(to), delta = A.moveEffect(a, to);
    return t("{name}’s balance of {balance} is not moved, it goes with the account. {target} goes from {from} to {to}.", { name: a.name, balance: bdiText(toCents(Number(a.balance))), target: to.name, from: bdiText(now), to: bdiText(now + delta) });
  };
  openDialog({
    title: esc(t("Delete {name}?", { name: a.name })), ok: t("Move and delete"), danger: true, kind: "sheet",
    body: '<p class="w-glf">' + esc(t("{list} belong to {name}. Move them to another account, or archive it instead.", { list: what, name: a.name })) + "</p>" +
      '<div class="w-gl">' + pickRow("", "ac-move", "lbl-acm", t("Move them to"), false, options) + "</div>" +
      '<p class="w-glf" id="ac-movenote" aria-live="polite"></p>' +
      '<div class="w-gl"><button type="button" class="w-gr acc" id="ac-arch2">' + esc(t("Archive instead")) + "</button></div>",
    onOpen: (r) => {
      const note = () => { syncPicks(r); r.querySelector("#ac-movenote").textContent = effect(r.querySelector("#ac-move").value); };
      r.addEventListener("change", note);
      note();
      r.querySelector("#ac-arch2").addEventListener("click", () => archive(a, true));
      if (!options) r.querySelector("[data-dlg-ok]").disabled = true;
    },
    onOk: async (r) => {
      try { await DEL("/accounts/" + a.id + "?move_to=" + encodeURIComponent(r.querySelector("#ac-move").value)); }
      catch (e) { dialogError(e.message); return false; }
      closeDialog();
      await afterDelete(a);
      return false;
    },
  });
}
async function afterDelete(a) {
  try { await Promise.all([A.reload(), reloadLedger(), reloadRules()]); } catch (e) { errorToast(e); }
  if (ui.id === a.id) { ui.id = null; navigate("/accounts", { replace: true }); }
  refresh({ accounts: true, tx: true, rules: true });
  toast(t("{name} deleted", { name: a.name }));
}
