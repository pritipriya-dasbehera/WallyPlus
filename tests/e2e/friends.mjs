/* Friends (stage 3) on the demo: a dinner of 120.00 shared with three friends through the add sheet (only the 30.00 own
   share is spending), one full and one partial repayment through Settle up, both balances and the month's spending, a
   cost a friend paid, the account balance (which sees what was really paid), the list and the CSV, and the phone.
     BASE=http://localhost:8891 node friends.mjs   (a demo server: DEMO=true) */
import { chromium } from "playwright";
const BASE = process.env.BASE || "http://localhost:8891";
let fails = 0;
const ok = (c, m, extra) => { console.log((c ? "  ok   " : "  FAIL ") + m + (extra !== undefined && !c ? " — " + JSON.stringify(extra) : "")); if (!c) fails++; };
const browser = await chromium.launch();
async function open(kind = "desktop", path = "/") {
  const opts = kind === "phone" ? { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true } : { viewport: { width: 1440, height: 900 } };
  const ctx = await browser.newContext({ ...opts, serviceWorkers: "block", acceptDownloads: true });
  await ctx.addInitScript(() => { localStorage.setItem("wally.person", "1"); });
  const p = await ctx.newPage();
  p.errors = [];
  p.on("console", (m) => { if (m.type() === "error") p.errors.push(m.text()); });
  p.on("pageerror", (e) => p.errors.push("PAGEERROR " + e.message));
  await p.goto(BASE + path, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
  p.done = () => ctx.close();
  return p;
}
const api = (p, path, method = "GET", body) => p.evaluate(async ([path, method, body]) => { const r = await fetch("/api" + path, { method, headers: { "Content-Type": "application/json", "X-Wally-Person": "1" }, body: body ? JSON.stringify(body) : undefined }); return { s: r.status, j: await r.json().catch(() => null) }; }, [path, method, body]);
const txt = (p, sel) => p.$eval(sel, (e) => e.innerText).catch(() => "");
const cents = (s) => Math.round(parseFloat(s.replace(/[^\d.\-−]/g, "").replace("−", "-")) * 100);
const month = new Date().toISOString().slice(0, 7);
const spent = async (p) => { const m = (await api(p, "/summary/monthly")).j.months.find((x) => x.month === month); return m ? m.expense : 0; };

let p = await open("desktop", "/friends");
// F1 the demo's friends and the totals: Mia settled, Leo owes 18.00 less the 8.50 he paid and was repaid, Zoe owes 30.00
const rows = await p.$$eval(".fr-row h6", (l) => l.map((h) => h.textContent));
ok(rows.join() === "Mia,Leo,Zoe", "F1 the demo's three friends", rows);
const demo = {};
for (const f of (await api(p, "/friends")).j) demo[f.name] = f.id;
const rowOf = async (id) => { const sel = `.fr-row[href="/friends/${id}"]`; return cents(await txt(p, sel + " .amt")) * ((await txt(p, sel + " p")).startsWith("you owe") ? -1 : 1); };
await p.goto(BASE + "/friends", { waitUntil: "networkidle" }); await p.waitForTimeout(400);
// Mia repaid all 30.00; Leo: 30.00 share, less the 8.50 he paid, plus the 8.50 lent back, less 12.00 repaid = 18.00; Zoe 30.00
ok((await rowOf(demo.Mia)) === 0 && (await rowOf(demo.Leo)) === 1800 && (await rowOf(demo.Zoe)) === 3000, "F1 Mia 0.00, Leo 18.00, Zoe 30.00");
const owed = cents(await txt(p, "#fr-owed")), owe = cents(await txt(p, "#fr-owe"));
ok(owed === 4800 && owe === 0, "F1 you are owed 48.00 and owe nothing", { owed, owe });
ok(/Mia/.test(await txt(p, ".fr-row")) && (await p.$$("#side a[href='/friends']")).length === 1, "F1 a sidebar link");

// F2 a dinner of 120.00 for four, through the add sheet
const before = await spent(p);
const incomeBefore = (((await api(p, "/summary/monthly")).j.months.find((x) => x.month === month)) || { income: 0 }).income;
const mine = (await api(p, "/accounts")).j.find((a) => a.name === "Santander");
const names = ["Ann", "Ben", "Cy"];
const ids = {};
for (const n of names) ids[n] = (await api(p, "/friends", "POST", { name: n })).j.id;
await p.goto(BASE + "/transactions", { waitUntil: "networkidle" }); await p.waitForTimeout(400);
await p.evaluate(async () => { const a = await import("/js/add.js"); a.openAdd({}); });
await p.waitForSelector("#add-form"); await p.waitForTimeout(300);
await p.fill("#add-amt", "120"); await p.fill("#add-name", "Group dinner");
await p.click("#add-cat"); await p.fill("#add-cat", "Food"); await p.keyboard.press("Enter");
ok(await p.$eval("#add-pfrow", (e) => e.hidden) && await p.$eval("#add-frbox", (e) => e.hidden), "F7 one row for friends; nothing else of theirs shows until it is opened");
await p.click("#add-frrow"); await p.waitForTimeout(150);
for (const n of names) await p.click(`[data-frp="${ids[n]}"]`);
await p.waitForTimeout(200);
// F1 shared with friends: Income, Transfer, Repeat and Split are not offered (they would lose what the friends owe)
ok(await p.$eval('#add-type [data-at="income"]', (b) => b.disabled) && await p.$eval('#add-type [data-at="transfer"]', (b) => b.disabled), "F1 Income and Transfer are off while friends share it");
ok(await p.$eval("#add-reprow", (e) => e.hidden), "F1 Repeat is not offered while friends share it");
await p.click("#add-cat"); await p.waitForTimeout(150);
ok((await p.$$(".w-cosplit")).length === 0, "F1 the category list has no Split across categories");
await p.click("#add-amt"); await p.waitForTimeout(100);
ok(/30[.,]00/.test(await txt(p, "#add-frcap")), "F2 the caption says the own share is 30.00", await txt(p, "#add-frcap"));
const resp = p.waitForResponse((r) => /\/api\/transactions$/.test(new URL(r.url()).pathname) && r.request().method() === "POST");
await p.click("#add-go");
const made = await (await resp).json();
await p.waitForTimeout(500);
ok(Number(made.amount) === 30 && JSON.stringify(Object.values(made.friend_shares)) === "[3000,3000,3000]", "F2 saved as own share 30.00 and 30.00 each", made);
ok((await spent(p)) - before === 3000, "F2 the month's spending rose by 30.00, not 120.00", (await spent(p)) - before);
const list = await txt(p, "#tx-list, main");
ok(/of .*120[.,]00.* paid/.test(list), "F2 the list row says of 120.00 paid");

// F3 a full repayment from Ann through Settle up
await p.goto(BASE + "/friends/" + ids.Ann, { waitUntil: "networkidle" }); await p.waitForTimeout(400);
ok(/owes you/.test(await txt(p, "#fr-says")) && cents(await txt(p, "#fr-bal")) === 3000, "F3 Ann owes 30.00", await txt(p, "#fr-bal"));
await p.click('[data-act="settle"]'); await p.waitForSelector("#tr-amt"); await p.waitForTimeout(300);
ok((await p.inputValue("#tr-amt")) === "30.00", "F3 Settle up fills the open balance", await p.inputValue("#tr-amt"));
ok((await p.$$eval("#tr-links input[type=checkbox]:checked", (l) => l.length)) === 1, "F3 the dinner is chosen to be settled");
await p.click("[data-dlg-ok]"); await p.waitForTimeout(800);
ok(cents(await txt(p, "#fr-bal")) === 0 && /settled up/.test(await txt(p, "#fr-says")), "F3 Ann is settled up", await txt(p, "#fr-says"));
ok(/Settled/.test(await txt(p, ".fr-st")) , "F3 the dinner shows as settled for Ann");

// F4 a partial repayment from Ben: 12.00 of 30.00
await p.goto(BASE + "/friends/" + ids.Ben, { waitUntil: "networkidle" }); await p.waitForTimeout(400);
await p.click('[data-act="settle"]'); await p.waitForSelector("#tr-amt"); await p.waitForTimeout(300);
await p.fill("#tr-amt", "12"); await p.waitForTimeout(200);
ok(/12[.,]00/.test(await p.inputValue("#tr-links .fr-la:not([disabled])")), "F4 the link follows the amount");
await p.click("[data-dlg-ok]"); await p.waitForTimeout(800);
ok(cents(await txt(p, "#fr-bal")) === 1800 && /owes you/.test(await txt(p, "#fr-says")), "F4 Ben still owes 18.00", await txt(p, "#fr-bal"));
ok(/Partly settled/.test(await txt(p, ".ac-hist")), "F4 the dinner is partly settled");

// F5 balances in the list and the month's spending: repayments are not income, and the spending did not move
await p.goto(BASE + "/friends", { waitUntil: "networkidle" }); await p.waitForTimeout(400);
ok((await rowOf(ids.Ann)) === 0 && (await rowOf(ids.Ben)) === 1800 && (await rowOf(ids.Cy)) === 3000, "F5 Ann 0.00, Ben 18.00, Cy 30.00");
ok((await spent(p)) - before === 3000, "F5 spending is still +30.00 after both repayments");
const inc = async () => { const m = (await api(p, "/summary/monthly")).j.months.find((x) => x.month === month); return m ? m.income : 0; };
ok((await inc()) === incomeBefore, "F5 income is unchanged by repayments");

// F6 a cost a friend paid: Cy paid a 20.00 taxi, 10.00 is mine
const taxi = await api(p, "/transactions", "POST", { name: "Taxi", category: "Transport", amount: 10, type: "expense", date: new Date().toISOString().slice(0, 10), person_id: 1, paid_by_friend: ids.Cy });
ok(taxi.s === 201 || taxi.s === 200, "F6 a cost a friend paid is saved", taxi);
await p.reload({ waitUntil: "networkidle" }); await p.waitForTimeout(500);
ok((await rowOf(ids.Cy)) === 2000, "F6 Cy now owes 20.00: 30.00 less the 10.00 owed to him", await rowOf(ids.Cy));
ok((await spent(p)) - before === 4000, "F6 spending is +40.00 in all");

// F7 CSV: amount is the own share, paid is the whole
await p.goto(BASE + "/transactions", { waitUntil: "networkidle" }); await p.waitForTimeout(500);
const csv = await p.evaluate(async () => { const a = await import("/js/pages/transactions/actions.js"), c = await import("/js/core.js"); return a.csvOf(c.state.tx.filter((x) => x.n === "Group dinner")); });
const line = csv.split("\r\n")[1] || "";
ok(csv.split("\r\n")[0].endsWith("paid,friends,paid_by_friend") && /,30\.00,/.test(line) && /,120\.00,/.test(line), "F7 the CSV has amount 30.00 and paid 120.00", csv);

// F8 the account balance sees what was paid, not the share
const dinnerAcct = await api(p, "/transactions", "POST", { name: "Acct dinner", category: "Food", amount: 20, type: "expense", date: new Date().toISOString().slice(0, 10), person_id: 1, account_id: mine.id, friend_shares: { [ids.Ann]: 2000, [ids.Ben]: 2000 } });
ok(dinnerAcct.s === 200 || dinnerAcct.s === 201, "F8 a shared cost on an account is saved", dinnerAcct);
await p.goto(BASE + "/accounts", { waitUntil: "networkidle" }); await p.waitForTimeout(500);
const shown = cents(await txt(p, `.ac-row[href="/accounts/${mine.id}"] .amt`));
await api(p, "/transactions/" + dinnerAcct.j.id, "DELETE");
await p.goto(BASE + "/accounts", { waitUntil: "networkidle" }); await p.waitForTimeout(500);
const shown2 = cents(await txt(p, `.ac-row[href="/accounts/${mine.id}"] .amt`));
ok(shown2 - shown === 6000, "F8 the account paid 60.00 (20.00 own, 40.00 friends) and gets it back on delete", { shown, shown2 });

// F10 an entry shared with a friend, saved offline: editing it while it waits keeps the friend's part, and so does sending it
await p.goto(BASE + "/transactions", { waitUntil: "networkidle" }); await p.waitForTimeout(400);
await p.route("**/api/transactions", (route) => (route.request().method() === "POST" ? route.abort() : route.continue()));
await p.evaluate(async () => { const a = await import("/js/add.js"); a.openAdd({}); });
await p.waitForSelector("#add-form"); await p.waitForTimeout(300);
await p.fill("#add-amt", "60"); await p.fill("#add-name", "Offline dinner");
await p.click("#add-cat"); await p.fill("#add-cat", "Food"); await p.keyboard.press("Enter");
await p.click("#add-frrow"); await p.click(`[data-frp="${ids.Ann}"]`); await p.waitForTimeout(150);
await p.click("#add-go"); await p.waitForTimeout(800);
const queued = () => p.evaluate(() => JSON.parse(localStorage.getItem("wally.queue") || "[]")[0]);
let q = await queued();
ok(q && q.body.amount === "30.00" && q.body.friend_shares && Object.values(q.body.friend_shares)[0] === 3000, "F10 queued with the own share and Ann's part", q);
await p.evaluate(async () => { const c = await import("/js/core.js"), a = await import("/js/add.js"); a.openAdd({ tx: c.state.tx.find((x) => x.pending) }); });
await p.waitForSelector("#add-form"); await p.waitForTimeout(400);
ok((await p.inputValue("#add-amt")).replace(",", ".") === "60.00" || (await p.inputValue("#add-amt")) === "60", "F10 the waiting entry opens with the whole 60.00", await p.inputValue("#add-amt"));
await p.fill("#add-note", "edited while waiting"); await p.click("#add-go"); await p.waitForTimeout(800);
q = await queued();
ok(q && q.body.note === "edited while waiting" && q.body.amount === "30.00" && Object.values(q.body.friend_shares || {})[0] === 3000, "F10 editing it keeps Ann's part", q);
await p.unroute("**/api/transactions");
const sentResp = p.waitForResponse((r) => /\/api\/transactions$/.test(new URL(r.url()).pathname) && r.request().method() === "POST");
await p.evaluate(() => window.dispatchEvent(new Event("online")));
const sentTx = await (await sentResp).json();
ok(sentTx.name === "Offline dinner" && sentTx.amount === "30.00" && Object.values(sentTx.friend_shares || {})[0] === 3000, "F10 once sent it keeps the friend's part", sentTx);

// F11 Undo of a delete says out loud that a link no longer fit (and not just "Undone")
const today = new Date().toISOString().slice(0, 10);
const dee = (await api(p, "/friends", "POST", { name: "Dee" })).j.id;
const mkd = async (n) => (await api(p, "/transactions", "POST", { name: n, category: "Food", amount: 50, type: "expense", date: today, person_id: 1, friend_shares: { [dee]: 5000 } })).j;
const d1 = await mkd("Link one"), d2 = await mkd("Link two");
const rep = (await api(p, "/transfers", "POST", { date: today, amount: "50.00", from_friend: dee })).j;
await api(p, `/transfers/${rep.id}/settlements`, "PUT", { links: [{ transaction_id: d1.id, cents: 3000 }, { transaction_id: d2.id, cents: 2000 }] });
await p.goto(BASE + "/transactions", { waitUntil: "networkidle" }); await p.waitForTimeout(500);
await p.evaluate(async (id) => { const c = await import("/js/core.js"), a = await import("/js/pages/transactions/actions.js"); await a.deleteTx(c.state.tx.find((x) => x.n === "Link one")); }, d1.id);
await p.waitForTimeout(500);
await api(p, "/transfers/" + rep.id, "PUT", { amount: "30.00" });
await p.click("#toast-undo"); await p.waitForTimeout(900);
ok(/no longer fit/.test(await txt(p, "#toast-t")) && !/^Undone$/.test(await txt(p, "#toast-t")), "F11 the toast after Undo says a link was dropped", await txt(p, "#toast-t"));

// F9 the phone
const ph = await open("phone", "/friends");
ok((await ph.$$(".fr-row")).length >= 3 && !(await ph.evaluate(() => document.documentElement.scrollWidth > innerWidth)), "F9 the phone lists friends without sideways scroll");
await ph.goto(BASE + "/friends/" + ids.Ben, { waitUntil: "networkidle" }); await ph.waitForTimeout(400);
ok(!(await ph.evaluate(() => document.documentElement.scrollWidth > innerWidth)), "F9 and so does one friend's page");
// The offline check aborts its own requests on purpose
const errs = [...p.errors.filter((e) => !/ERR_FAILED/.test(e)), ...ph.errors];
ok(errs.length === 0, "no console errors", errs);
await browser.close();
console.log(fails ? fails + " failed" : "all passed");
process.exit(fails ? 1 : 0);
