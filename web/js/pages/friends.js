/* Friends: who owes whom.
   /friends        "You are owed" and "You owe" in total, then each friend with their one running balance.
   /friends/<id>   one friend: their balance, then the shared costs, repayments and loans that make it, newest first, each with
                   the balance after it. A shared cost says whether it is settled, partly settled or open. Settle up opens the
                   transfer sheet with the direction and the open balance filled in.
   The sums are in js/friends.js; the repayment sheet is js/transfer.js. Friends are the household's, so the person menu says
   Everyone, as Accounts' does. */
import { state, t, tn, esc, f, bigMoney, icon, tile, dlabW, TODAY } from "../core.js";
import { headActions, navigate } from "../shell.js";
import { empty } from "../ui.js";
import { openTransfer } from "../transfer.js";
import { openFriend } from "../friendsheet.js";
import * as FR from "../friends.js";
import * as A from "../accounts.js";

const PAGE = 100;
const ui = { id: null, limit: PAGE };
let root = null;

const bdi = (html) => "<bdi>" + html + "</bdi>";
const m = (cents) => bdi(esc(f(cents / 100)));

export function mount(el, route) {
  root = el;
  ui.id = route.rest[0] || null;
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
  // A friend that is gone (deleted from another device, say): back to the list
  if (ui.id && !FR.friend(ui.id)) { ui.id = null; history.replaceState(history.state, "", "/friends"); }
  const fr = FR.friend(ui.id);
  root.innerHTML =
    (fr ? '<a class="w-link ac-back" href="/friends" data-link>' + icon("left") + esc(t("Friends")) + "</a>" : "") +
    '<header class="w-head s-head ac-head"><div class="s-titlew"><h3 class="s-title">' + esc(fr ? fr.name : t("Friends")) + "</h3></div>" +
    headActions("", { household: true, note: t("Friends are for the whole household.") }) + "</header>" +
    '<div class="ac-page fr-page">' + (fr ? detail(fr) : list()) + "</div>";
}

/* How a balance reads: positive, they owe you */
const owes = (c, name) => (c > 0 ? t("{name} owes you {amount}", { name, amount: f(c / 100) }) : c < 0 ? t("You owe {name} {amount}", { name, amount: f(-c / 100) }) : t("{name} is settled up", { name }));
const short = (c) => (c > 0 ? t("owes you {amount}", { amount: f(c / 100) }) : c < 0 ? t("you owe {amount}", { amount: f(-c / 100) }) : t("Settled up"));

/* ---------- the list ---------- */
function list() {
  if (!state.friends.length) {
    return '<section class="w-panel">' + empty("users", esc(t("No friends yet")),
      esc(t("Share a cost with friends and only your own share counts as spending. Wally keeps one running balance for each friend and shows who owes whom.")),
      '<button type="button" class="w-btn primary" data-act="new">' + icon("plus") + esc(t("New friend")) + "</button>") + "</section>";
  }
  const bal = FR.balances(), { owed, owe } = FR.sums(bal);
  const live = state.friends.filter((x) => !x.archived), old = state.friends.filter((x) => x.archived);
  const row = (x) => {
    const c = bal[x.id] || 0;
    return '<a class="w-li ac-row fr-row" href="/friends/' + esc(x.id) + '" data-link>' + FR.avatar(x) + "<div><h6>" + esc(x.name) + "</h6><p>" + esc(short(c)) + '</p></div><span class="w-amt amt' + (c > 0 ? " pos" : c < 0 ? " neg" : "") + '">' + m(Math.abs(c)) + "</span></a>";
  };
  return '<section class="rec-sum ac-sum ac-card fr-tot" aria-live="polite"><div><span class="rec-eye">' + esc(t("You are owed")) + '</span><b class="rec-big amt pos" id="fr-owed">' + bdi(bigMoney(owed / 100)) + "</b></div>" +
      '<div><span class="rec-eye">' + esc(t("You owe")) + '</span><b class="rec-big amt" id="fr-owe">' + bdi(bigMoney(owe / 100)) + "</b></div></section>" +
    '<div class="ac-acts"><button type="button" class="w-btn primary" data-act="new">' + icon("plus") + "<span>" + esc(t("New friend")) + "</span></button></div>" +
    '<section class="w-panel ac-list" aria-label="' + esc(t("Friends")) + '">' + (live.length ? '<div class="w-list">' + live.map(row).join("") + "</div>"
      : '<div class="w-empty"><b>' + esc(t("Every friend is archived")) + "</b></div>") + "</section>" +
    (old.length ? '<details class="w-panel ac-old"><summary>' + esc(tn(old.length, "{n} archived friend", "{n} archived friends")) + '</summary><div class="w-list">' + old.map(row).join("") + "</div></details>" : "");
}

/* ---------- one friend ---------- */
function detail(fr) {
  const hist = FR.history(fr), shown = hist.slice(0, ui.limit), c = FR.balance(fr.id);
  let html = "", day = null;
  for (const e of shown) {
    if (e.d !== day) { day = e.d; html += '<div class="w-dayh">' + esc(dlabW(e.d)) + "</div>"; }
    html += entry(fr, e);
  }
  const opening = Math.round(Number(fr.opening) * 100);
  if (opening && shown.length === hist.length) html += '<div class="ac-known"><span>' + esc(t("Balance before Wally")) + '</span><b class="amt">' + m(opening) + "</b></div>";
  const more = hist.length > shown.length ? '<button type="button" class="w-link ac-more" data-act="more">' + esc(t("Show {n} more", { n: Math.min(PAGE, hist.length - shown.length) })) + "</button>" : "";
  return '<section class="rec-sum ac-sum ac-card" aria-live="polite"><span class="rec-eye">' + esc(fr.archived ? t("Archived") : t("Balance")) + '</span><b class="rec-big amt' + (c > 0 ? " pos" : "") + '" id="fr-bal">' + bdi(bigMoney(Math.abs(c) / 100)) + "</b>" +
      '<span class="rec-line" id="fr-says">' + esc(owes(c, fr.name)) + "</span></section>" +
    '<div class="ac-acts"><button type="button" class="w-btn primary" data-act="settle">' + icon("swap") + "<span>" + esc(t("Settle up")) + "</span></button>" +
      '<button type="button" class="w-btn ghost" data-act="edit">' + icon("edit") + "<span>" + esc(t("Edit")) + "</span></button></div>" +
    '<section class="w-panel ac-hist" aria-label="' + esc(t("History")) + '">' + (hist.length || opening ? html + more : empty("list", esc(t("Nothing yet")), esc(t("Shared costs, repayments and loans with this friend show here, with the balance after each.")))) + "</section>";
}
/* A shared cost, a cost they paid, a repayment or a loan, with the balance after it */
function entry(fr, e) {
  const pos = e.delta > 0;
  const after = '<small id="fr-run-' + esc(e.id) + '">' + esc(short(e.run)) + "</small>";
  const amount = '<span class="w-amt amt' + (pos ? "" : " pos") + '">' + bdi((pos ? "+" : "−") + esc(f(Math.abs(e.delta) / 100))) + after + "</span>";
  if (e.kind === "share" || e.kind === "paid") {
    const x = e.x, st = FR.status(x, fr.id);
    const word = st === "settled" ? t("Settled") : st === "partly" ? t("Partly settled") : t("Open");
    const what = e.kind === "share" ? t("{name} owes {amount} of {total} paid", { name: fr.name, amount: f(e.delta / 100), total: f(x.paidc / 100) }) : t("{name} paid, your share {amount}", { name: fr.name, amount: f(x.ac / 100) });
    return '<button type="button" class="w-li ac-ent fr-ent" data-ent="tx" data-id="' + esc(x.id) + '">' + tile(x.c) + "<div><h6>" + esc(x.n || x.c) + '</h6><p>' + esc(what) + ' · <span class="fr-st ' + st + '">' + esc(word) + "</span></p></div>" + amount + "</button>";
  }
  // Money that settles a debt is a repayment, whichever way it goes; money that makes one is a loan
  const mm = e.m, back = e.kind === "back", s = A.transferSides(mm), before = e.run - e.delta, settles = back ? before > 0 : before < 0;
  return '<button type="button" class="w-li ac-ent fr-ent" data-ent="transfer" data-id="' + esc(mm.id) + '"><span class="w-ico ac-ico">' + icon("swap") + "</span><div><h6>" + esc(settles ? t("Repayment") : t("Loan")) + (mm.note ? " · " + esc(mm.note) : "") +
    "</h6><p>" + esc(t("{from} → {to}", { from: s.from, to: s.to })) + "</p></div>" + amount + "</button>";
}

/* ---------- events ---------- */
function onClick(ev) {
  const b = ev.target.closest("[data-act],[data-ent]");
  if (!b) return;
  if (b.dataset.act === "new") return openFriend(null, (made) => { if (made) navigate("/friends/" + made.id); });
  if (b.dataset.act === "edit") return openFriend(FR.friend(ui.id));
  if (b.dataset.act === "more") { ui.limit += PAGE; render(); return; }
  if (b.dataset.act === "settle") {
    // What they owe is paid by them to you; what you owe, by you to them. The open balance is filled in.
    const c = FR.balance(ui.id);
    return openTransfer({ friend: ui.id, dir: c < 0 ? "to" : "from", amount: c ? (Math.abs(c) / 100).toFixed(2) : "", date: TODAY });
  }
  if (b.dataset.ent === "tx") { const x = state.tx.find((y) => y.id === b.dataset.id); if (x) import("../add.js").then((mod) => mod.openAdd({ tx: x })); return; }
  if (b.dataset.ent === "transfer") { const tr = state.transfers.find((y) => y.id === b.dataset.id); if (tr) openTransfer({ transfer: tr }); }
}
