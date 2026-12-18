/* Friends: who owes whom. No drawing here: js/pages/friends.js draws, js/transfer.js is the repayment sheet.

   Each friend has one running balance, in either direction (positive: they owe you):
     opening + their parts of shared costs - costs they paid for you + money you gave them - money they gave you
   A repayment can be linked to the expenses it covers, in full or in part (a settlement). Links say what a payment
   was for and never change a balance, so a missing or wrong link can't make a balance wrong.
   Everything is worked out in whole cents. Friends are not kept for an encrypted household: enabled() is false there,
   and nothing is asked of the server. */
import { state, t, tn, GET, toCents, vaultOn, PCOLORS, esc, initial } from "./core.js";

export const enabled = () => !vaultOn();
export const friend = (id) => (id ? state.friends.find((f) => f.id === id) || null : null);
/* Friends in use, in the order they were added */
export const active = () => (enabled() ? state.friends.filter((f) => !f.archived) : []);
export const any = () => enabled() && state.friends.length > 0;
export const name = (id) => { const f = friend(id); return f ? f.name : id ? t("A friend") : ""; };
const cents = (v) => toCents(Number(v));

/* The friend's color, 1 to 12: the one picked, or from their place in the list as people's are */
export function color(f) { return f.color >= 1 && f.color <= 12 ? f.color : PCOLORS[Math.max(0, state.friends.indexOf(f)) % 6]; }
export function avatar(f, cls) { return '<span class="w-av c' + color(f) + " " + (cls || "") + '" aria-hidden="true">' + esc(initial(f.name)) + "</span>"; }

/* ---------- balances ---------- */
/* Every friend's balance at once, in cents: {friend id: cents}. One pass over the ledger. */
export function balances() {
  const out = {};
  for (const f of state.friends) out[f.id] = cents(f.opening);
  for (const x of state.tx) {
    if (x.fsh) for (const id in x.fsh) if (id in out) out[id] += x.fsh[id];
    if (x.pf && x.pf in out) out[x.pf] -= x.ac;
  }
  for (const m of state.transfers) {
    if (m.to_friend && m.to_friend in out) out[m.to_friend] += cents(m.amount);
    if (m.from_friend && m.from_friend in out) out[m.from_friend] -= cents(m.amount);
  }
  return out;
}
export const balance = (id) => balances()[id] || 0;
/* What friends owe you together, and what you owe them together (both as positive cents) */
export function sums(list) {
  const b = list || balances();
  let owed = 0, owe = 0;
  for (const f of state.friends) { const v = b[f.id] || 0; if (v > 0) owed += v; else owe -= v; }
  return { owed, owe };
}

/* ---------- history ---------- */
const stamp = (s) => String(s || "").replace("T", " ").slice(0, 19);
/* Everything that moved a friend's balance, newest first, each with the balance after it. `delta` is positive when it makes
   them owe you more. */
export function history(f) {
  const list = [];
  for (const x of state.tx) {
    if (x.fsh && x.fsh[f.id]) list.push({ kind: "share", id: x.id, d: x.d, ca: stamp(x.ca), delta: x.fsh[f.id], x });
    if (x.pf === f.id) list.push({ kind: "paid", id: x.id, d: x.d, ca: stamp(x.ca), delta: -x.ac, x });
  }
  for (const m of state.transfers) {
    if (m.to_friend === f.id) list.push({ kind: "gave", id: m.id, d: m.date, ca: stamp(m.created_date), delta: cents(m.amount), m });
    if (m.from_friend === f.id) list.push({ kind: "back", id: m.id, d: m.date, ca: stamp(m.created_date), delta: -cents(m.amount), m });
  }
  list.sort((p, q) => (p.d < q.d ? -1 : p.d > q.d ? 1 : p.ca < q.ca ? -1 : p.ca > q.ca ? 1 : p.id < q.id ? -1 : 1));
  let run = cents(f.opening);
  for (const e of list) { run += e.delta; e.run = run; }
  return list.reverse();
}

/* ---------- settlements ---------- */
/* How many links of these expenses and repayments are in force: counted before a delete and after its Undo, to say how many did not come back */
export const linksIn = (txIds = [], transferIds = []) => state.settlements.filter((s) => txIds.some((i) => hex(i) === s.transaction_id) || transferIds.includes(s.transfer_id)).length;
export const droppedNote = (lost) => (lost > 0 ? tn(lost, "{n} link to a repayment no longer fit and was dropped", "{n} links to repayments no longer fit and were dropped") : "");
export const settlementsOf = (txId) => state.settlements.filter((s) => s.transaction_id === hex(txId));
export const linksOf = (transferId) => state.settlements.filter((s) => s.transfer_id === transferId);
const hex = (id) => String(id).replace(/-/g, "");
/* What a friend owes for an expense, or what you owe them when they paid it (cents) */
export const partOf = (x, fid) => (x.pf === fid ? x.ac : x.fsh ? x.fsh[fid] || 0 : 0);
/* How much of it is settled: the links to it, from this friend, in cents */
export function settled(x, fid) {
  let c = 0;
  for (const s of state.settlements) if (s.transaction_id === hex(x.id) && s.friend_id === fid) c += s.cents;
  return c;
}
/* "settled", "partly" or "open" */
export function status(x, fid) {
  const part = partOf(x, fid), done = settled(x, fid);
  return done >= part && part > 0 ? "settled" : done > 0 ? "partly" : "open";
}
/* The expenses still open with a friend, oldest first. dir "from": they owe you (money from them settles it); "to": they paid, so you owe
   them. `own` is a repayment being edited: what it already covers counts as open, so it can be changed. Each has its open cents. */
export function openCosts(fid, dir, own) {
  const mine = {};
  if (own) for (const s of linksOf(own)) mine[s.transaction_id] = s.cents;
  const out = [];
  for (const x of state.tx) {
    if (dir === "from" ? !(x.fsh && x.fsh[fid]) : x.pf !== fid) continue;
    const open = partOf(x, fid) - settled(x, fid) + (mine[hex(x.id)] || 0);
    if (open > 0) out.push({ x, open, own: mine[hex(x.id)] || 0 });
  }
  out.sort((p, q) => (p.x.d < q.x.d ? -1 : p.x.d > q.x.d ? 1 : stamp(p.x.ca) < stamp(q.x.ca) ? -1 : 1));
  return out;
}
/* The oldest first, up to the amount: [{id, cents}] */
export function suggest(costs, amount) {
  const out = [];
  let left = amount;
  for (const c of costs) {
    if (left <= 0) break;
    const take = Math.min(left, c.open);
    out.push({ id: c.x.id, cents: take });
    left -= take;
  }
  return out;
}

/* ---------- keeping state up to date ---------- */
export async function reload() {
  if (!enabled()) return;
  const [friends, settlements] = await Promise.all([GET("/friends"), GET("/settlements")]);
  state.friends = friends;
  state.settlements = settlements;
}
export function upsertFriend(f) {
  const i = state.friends.findIndex((x) => x.id === f.id);
  if (i >= 0) state.friends[i] = f; else state.friends.push(f);
}
