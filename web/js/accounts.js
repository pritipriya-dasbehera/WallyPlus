/* Accounts: what each one holds, who is on each side of an entry, and keeping them up to date.
   No drawing here: js/pages/accounts.js draws, js/transfer.js is the transfer sheet.

   A balance is the one Wally was told, as it was at the end of a day, plus what came in and went out after it:
   income, less spending, plus transfers in, less transfers out. Entries on or before that day are already in it.
   An expense shared with friends takes what was paid (paidc: the own share and the friends' parts) out of its account.
   Everything is worked out in whole cents, so nothing drifts.
   Accounts are not kept for an encrypted household: enabled() is false there, and nothing is asked of the server. */
import { state, t, GET, TODAY, toCents, vaultOn, addD } from "./core.js";

export const KINDS = ["bank", "cash", "card", "wallet"];
export const kindLabel = (k) => (k === "cash" ? t("Cash") : k === "card" ? t("Card") : k === "wallet" ? t("Wallet") : t("Bank"));
/* A landmark for a bank (Wally's "tax" icon), then the notes, the card and the wallet */
export const kindIcon = (k) => ({ bank: "tax", cash: "banknote", card: "card", wallet: "wallet" }[k] || "wallet");

export const enabled = () => !vaultOn();
export const account = (id) => (id ? state.accounts.find((a) => a.id === id) || null : null);
/* Accounts in use, in the order they were arranged in */
export const active = () => (enabled() ? state.accounts.filter((a) => !a.archived) : []);
/* Is there anything to show about accounts? Without any, every page is as it was before them */
export const any = () => enabled() && state.accounts.length > 0;
/* What an account is called wherever it is shown: its name, then ••last 4 digits when it has them */
export const label = (a) => (a.last4 ? a.name + " ••" + a.last4 : a.name);
export const name = (id) => { const a = account(id); return a ? label(a) : id ? t("Another account") : t("No account"); };
const cents = (v) => toCents(Number(v));

/* ---------- balances ---------- */
/* What an account holds at the end of a day (today by default): whole cents, may be negative */
export function balance(a, day) {
  day = day || TODAY;
  let c = cents(a.balance);
  for (const x of state.tx) if (x.acct === a.id && x.d > a.balance_date && x.d <= day) c += x.type === "income" ? x.paidc : -x.paidc;
  for (const m of state.transfers) {
    if (m.date <= a.balance_date || m.date > day) continue;
    if (m.to_account === a.id) c += cents(m.amount);
    if (m.from_account === a.id) c -= cents(m.amount);
  }
  return c;
}
/* What the accounts in use hold together today. Archived ones are left out. */
export function total() { return active().reduce((s, a) => s + balance(a), 0); }

/* Everything that moved an account, newest first, each with the balance after it (null when it is
   on or before the day the balance was known: it is already in that balance) */
const stamp = (s) => String(s || "").replace("T", " ").slice(0, 19);
export function history(a) {
  const list = [];
  for (const x of state.tx) if (x.acct === a.id) list.push({ kind: "tx", id: x.id, d: x.d, ca: stamp(x.ca), cents: x.type === "income" ? x.paidc : -x.paidc, x });
  for (const m of state.transfers) {
    if (m.to_account !== a.id && m.from_account !== a.id) continue;
    list.push({ kind: "transfer", id: m.id, d: m.date, ca: stamp(m.created_date), cents: m.to_account === a.id ? cents(m.amount) : -cents(m.amount), m });
  }
  list.sort((p, q) => (p.d < q.d ? -1 : p.d > q.d ? 1 : p.ca < q.ca ? -1 : p.ca > q.ca ? 1 : p.id < q.id ? -1 : 1));
  let run = cents(a.balance);
  for (const e of list) {
    // Three kinds of entry: already in the balance as it was told, upcoming (after today: not counted yet),
    // and the rest, each with the balance after it
    e.run = null;
    e.included = e.d <= a.balance_date;
    e.upcoming = !e.included && e.d > TODAY;
    if (!e.included && !e.upcoming) { run += e.cents; e.run = run; }
  }
  return list.reverse();
}

/* What moving an account's entries to another does to that account's balance today: the entries after its own
   balance date join it. The account that goes keeps nothing: its own starting balance is not moved. */
export function moveEffect(from, to) {
  let c = 0;
  for (const x of state.tx) if (x.acct === from.id && x.d > to.balance_date && x.d <= TODAY) c += x.type === "income" ? x.paidc : -x.paidc;
  for (const m of state.transfers) {
    if (m.date <= to.balance_date || m.date > TODAY) continue;
    if (m.to_account === from.id) c += cents(m.amount);
    if (m.from_account === from.id) c -= cents(m.amount);
  }
  return c;
}

/* ---------- reading an amount the way people write it ----------
   "-1,234.50", "−1.234,50", "12,34,567" (Indian grouping), "1 234,5", "€ 99". Returns {cents, shown, ambiguous} or null.
   One separator with exactly three digits after it ("12,345") is read as grouping, never as 12.345: money has two
   decimals. It is flagged, so the sheet can say how it was read. */
export function parseMoney(raw) {
  let s = String(raw).trim(), neg = false;
  if (/^[-\u2212\u2012\u2013]/.test(s)) { neg = true; s = s.slice(1).trim(); }
  s = s.replace(/[€$£¥₹]/g, "").trim();
  if (!s || /[^\d.,\s\u00a0\u202f'’]/.test(s)) return null;
  const marks = s.match(/[.,]/g) || [], last = Math.max(s.lastIndexOf("."), s.lastIndexOf(","));
  let whole = s, frac = "", ambiguous = false;
  if (last >= 0) {
    const after = s.slice(last + 1), kinds = new Set(marks);
    if (kinds.size === 2) { if (!/^\d{1,2}$/.test(after)) return null; whole = s.slice(0, last); frac = after; }
    else if (marks.length > 1) { if (!/^\d{3}$/.test(after)) return null; }
    else if (/^\d{1,2}$/.test(after)) { whole = s.slice(0, last); frac = after; }
    // One separator and three digits: grouping (12,345). Not when it is 0.125 or follows a space-grouped number (1 234.567):
    // those can only be a third decimal, which no two-decimal currency has
    else if (/^\d{3}$/.test(after)) { if (/^0/.test(s) || /[\s\u00a0\u202f'’]/.test(s)) return null; ambiguous = true; }
    else return null;
  }
  const g = whole.split(/[.,\s\u00a0\u202f'’]/);
  if (g.length > 1) {
    const rest = g.slice(1), west = /^\d{1,3}$/.test(g[0]) && rest.every((x) => /^\d{3}$/.test(x));
    const india = /^\d{1,2}$/.test(g[0]) && rest.slice(0, -1).every((x) => /^\d{2}$/.test(x)) && /^\d{3}$/.test(rest[rest.length - 1]);
    if (!west && !india) return null;
  } else if (whole && !/^\d+$/.test(whole)) return null;
  const digits = g.join("");
  if (!digits && !frac) return null;
  if (digits.length > 10) return null;
  const c = (Number(digits || "0") * 100 + Number((frac + "0").slice(0, 2))) * (neg ? -1 : 1);
  return { cents: c, ambiguous, shown: c / 100 };
}
/* The day an entry-count rule needs: "Count them" stores the day before */
export const dayBefore = (d) => addD(d, -1);
export const dayAfter = (d) => addD(d, 1);

/* ---------- from and to ----------
   Spending goes from the account to the payee; income comes from the payee to the account. */
export function fromTo(x) {
  const who = x.n || x.c, acct = name(x.acct);
  // A friend who paid for the user is where an expense comes from
  if (x.pf) return { from: friendName(x.pf), to: who };
  return x.type === "income" ? { from: who, to: acct } : { from: acct, to: who };
}
const friendName = (id) => { const f = state.friends.find((x) => x.id === id); return f ? f.name : t("A friend"); };
export function transferSides(m) {
  return { from: m.from_friend ? friendName(m.from_friend) : name(m.from_account), to: m.to_friend ? friendName(m.to_friend) : name(m.to_account) };
}

/* ---------- what is chosen for a new entry ---------- */
const LAST = "wally.account";
/* The account last used for a payee, if it is still in use */
export function lastFor(payee) {
  if (!payee) return "";
  const key = payee.toLowerCase();
  for (const x of state.tx) if (x.acct && x.n && x.n.toLowerCase() === key) return active().some((a) => a.id === x.acct) ? x.acct : "";
  return "";
}
/* The one used last on this device ("" is a choice too: none) */
export function lastHere() {
  let id = "";
  try { id = localStorage.getItem(LAST) || ""; } catch (e) { /* none */ }
  return active().some((a) => a.id === id) ? id : "";
}
export function rememberHere(id) { try { localStorage.setItem(LAST, id || ""); } catch (e) { /* fine */ } }

/* ---------- keeping state up to date ---------- */
export async function reload() {
  if (!enabled()) return;
  const [accounts, transfers] = await Promise.all([GET("/accounts"), GET("/transfers")]);
  state.accounts = accounts;
  state.transfers = transfers;
}
export function upsertAccount(a) {
  const i = state.accounts.findIndex((x) => x.id === a.id);
  if (i >= 0) state.accounts[i] = a; else state.accounts.push(a);
  state.accounts.sort((p, q) => p.position - q.position);
}
export function sortTransfers() { state.transfers.sort((p, q) => (p.date < q.date ? 1 : p.date > q.date ? -1 : stamp(p.created_date) < stamp(q.created_date) ? 1 : -1)); }
export function upsertTransfer(list) {
  for (const m of Array.isArray(list) ? list : [list]) {
    const i = state.transfers.findIndex((x) => x.id === m.id);
    if (i >= 0) state.transfers[i] = m; else state.transfers.push(m);
  }
  sortTransfers();
}
export function removeTransfer(id) { state.transfers = state.transfers.filter((m) => m.id !== id); }
