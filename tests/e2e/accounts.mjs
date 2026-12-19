/* Accounts (stage 1) on the demo: the list and a balance, a new account, a transfer that moves money without
   touching the month's spending, balances that count only what comes after their day, the add sheet, the filter,
   deleting an account in use, and the phone. With EMPTY (a server without demo data): the page for no accounts.
     BASE=http://localhost:8891 node accounts.mjs   (a demo server: DEMO=true) */
import { chromium } from "playwright";
const BASE = process.env.BASE || "http://localhost:8891";
let fails = 0;
const ok = (c, m, extra) => { console.log((c ? "  ok   " : "  FAIL ") + m + (extra !== undefined && !c ? " — " + JSON.stringify(extra) : "")); if (!c) fails++; };
const browser = await chromium.launch();
async function open(kind = "desktop", path = "/", base = BASE, timezoneId) {
  const opts = kind === "phone" ? { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true } : { viewport: { width: 1440, height: 900 } };
  const ctx = await browser.newContext({ ...opts, serviceWorkers: "block", ...(timezoneId ? { timezoneId } : {}) });
  await ctx.addInitScript(() => { localStorage.setItem("wally.person", "1"); });
  const p = await ctx.newPage();
  p.errors = [];
  p.on("console", (m) => { if (m.type() === "error") p.errors.push(m.text()); });
  p.on("pageerror", (e) => p.errors.push("PAGEERROR " + e.message));
  await p.goto(base + path, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
  p.done = () => ctx.close();
  return p;
}
const api = (p, path, method = "GET", body) => p.evaluate(async ([path, method, body]) => { const r = await fetch("/api" + path, { method, headers: { "Content-Type": "application/json", "X-Wally-Person": "1" }, body: body ? JSON.stringify(body) : undefined }); return { s: r.status, j: await r.json().catch(() => null) }; }, [path, method, body]);
const txt = (p, sel) => p.$eval(sel, (e) => e.innerText).catch(() => "");
const cents = (s) => Math.round(parseFloat(s.replace(/[^\d.\-−]/g, "").replace("−", "-")) * 100);

let p = await open("desktop", "/accounts");
// A1 the list
const names = await p.$$eval(".ac-row h6", (l) => l.map((h) => h.textContent));
ok(names.join() === "Santander ••4821,Cash,Visa ••7305,Savings", "A1 the demo's four accounts, in their order", names);
{ const q = await open("desktop", "/accounts"); await q.click(".ac-row"); await q.waitForSelector(".ac-sum .rec-eye");
  const eye = await txt(q, ".ac-sum .rec-eye"); ok(!/\d{4}/.test(eye), "A1 the detail eyebrow does not repeat the digits", eye); await q.close(); }
ok(/Total/.test(await txt(p, ".ac-sum")) && /4 accounts/.test(await txt(p, ".ac-sum")), "A1 a total and how many accounts");
ok((await p.$$("#side a[href='/accounts']")).length === 1 && (await p.$$("#tabbar a")).length === 4, "A1 a sidebar link; the tab bar keeps its four");
await p.click(".w-pswitch-b"); await p.waitForTimeout(150);
ok(/Accounts are for the whole household/.test(await txt(p, ".w-pswitch-m")), "A1 the person menu says accounts are for the household");
await p.keyboard.press("Escape");

// A2 a new account through the sheet, then a transfer into it
const before = await api(p, "/summary/monthly");
await p.click('[data-act="new"]'); await p.waitForTimeout(300);
ok(await p.$eval("[data-dlg-ok]", (b) => b.disabled), "A2 Save waits for a name");
// Its balance is dated the 1st of this month: what is entered after that day counts, what is entered on it is already in it
const first = new Date().toISOString().slice(0, 8) + "01";
await p.fill("#ac-name", "Trip fund"); await p.fill("#ac-bal", "100"); await p.fill("#ac-date", first); await p.click('#ac-kind [data-v="wallet"]');
await p.click('#ac-count [data-v="in"]');
await p.click("[data-dlg-ok]"); await p.waitForTimeout(600);
ok((await p.$$eval(".ac-row h6", (l) => l.map((h) => h.textContent))).includes("Trip fund"), "A2 the new account is in the list");
const accts = (await api(p, "/accounts")).j, trip = accts.find((a) => a.name === "Trip fund"), cash = accts.find((a) => a.name === "Cash");
ok(trip && trip.kind === "wallet" && Number(trip.balance) === 100, "A2 saved with its kind and balance", trip);
const cashBefore = cents(await txt(p, `.ac-row[href="/accounts/${cash.id}"] .amt`));
await p.click('[data-act="transfer"]'); await p.waitForTimeout(300);
ok(await p.$eval("[data-dlg-ok]", (b) => b.disabled), "A2 the transfer waits for an amount");
await p.fill("#tr-amt", "25"); await p.selectOption("#tr-from", cash.id); await p.selectOption("#tr-to", trip.id);
await p.click("[data-dlg-ok]"); await p.waitForTimeout(700);
ok(/Moved/.test(await txt(p, "#toast")), "A2 a toast says what moved, with Undo");
const cashAfter = cents(await txt(p, `.ac-row[href="/accounts/${cash.id}"] .amt`)), tripAfter = cents(await txt(p, `.ac-row[href="/accounts/${trip.id}"] .amt`));
ok(cashAfter === cashBefore - 2500 && tripAfter === 12500, "A2 25.00 left Cash and arrived in Trip fund", { cashBefore, cashAfter, tripAfter });
const after = await api(p, "/summary/monthly");
ok(JSON.stringify(before.j) === JSON.stringify(after.j), "A2 a transfer changes no income or spending");
await p.click("#toast-undo"); await p.waitForTimeout(700);
ok(cents(await txt(p, `.ac-row[href="/accounts/${trip.id}"] .amt`)) === 10000, "A2 Undo takes it back");

// A3 a balance counts what comes after its day: an entry on that day is already in it, the next day's is not
const mk = (d, n, a) => api(p, "/transactions", "POST", { name: n, category: "Food", amount: a, type: "expense", date: d, person_id: 1, account_id: trip.id });
const later = first.slice(0, 8) + "02";
await mk(first, "On the day", 7); await mk(later, "Day after", 3);
await p.goto(BASE + "/accounts/" + trip.id, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
ok(cents(await txt(p, ".ac-sum .rec-big")) === 9700, "A3 only the day after counts: 100.00 less 3.00", await txt(p, ".ac-sum .rec-big"));
const hist = await txt(p, ".ac-hist");
ok(/Day after/.test(hist) && /On the day/.test(hist) && /Balance on/.test(hist), "A3 the history shows both, with the balance as told between them");

// A3b what the page says about entries already in the balance, and nothing it cannot back up
const sum = await txt(p, ".ac-sum"), hist2 = await txt(p, ".ac-hist");
ok(/1 entry on or before .* is already in the balance/.test(sum) && /Already included/.test(hist2), "A3b it says how many are already in the balance and marks them", { sum, hist2 });
ok(!/after everything entered/.test(sum), "A3b and no longer claims everything is counted");
// An upcoming transfer is shown as upcoming, with no running balance, and is not in the headline
const headBefore = cents(await txt(p, ".ac-sum .rec-big"));
const tomorrow = new Date(Date.now() + 864e5).toISOString().slice(0, 10);
await api(p, "/transfers", "POST", { date: tomorrow, amount: "40.00", from_account: trip.id, to_account: cash.id });
await p.goto(BASE + "/accounts/" + trip.id, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
ok(cents(await txt(p, ".ac-sum .rec-big")) === headBefore && /1 upcoming entry is not counted yet/.test(await txt(p, ".ac-sum")) && /Upcoming/.test(await txt(p, ".ac-hist")), "A3b a transfer after today is upcoming: not in the balance, no running balance");
for (const tr of (await api(p, "/transfers")).j.filter((x) => x.date === tomorrow)) await api(p, "/transfers/" + tr.id, "DELETE");

// A3c the default is "Count them": an entry made the same day changes the balance; editing without a change moves nothing
await p.goto(BASE + "/accounts", { waitUntil: "networkidle" }); await p.waitForTimeout(300);
await p.click('[data-act="new"]'); await p.waitForTimeout(300);
await p.click('#ac-kind [data-v="cash"]');
ok(!(await p.isVisible("#ac-last4")), "A3g cash has no last 4 digits row");
await p.click('#ac-kind [data-v="bank"]');
ok(await p.isVisible("#ac-last4"), "A3g it comes back for a bank");
await p.fill("#ac-name", "Fresh"); await p.fill("#ac-bal", "50");
ok(await p.$eval('#ac-count [data-v="count"]', (b) => b.getAttribute("aria-pressed") === "true"), "A3c Count them is chosen to begin with");
await p.click("[data-dlg-ok]"); await p.waitForTimeout(600);
const fresh = (await api(p, "/accounts")).j.find((a) => a.name === "Fresh");
const yesterday = new Date(Date.now() - 864e5).toISOString().slice(0, 10);
ok(fresh.balance_date === yesterday, "A3c the day before is stored", fresh.balance_date);
await api(p, "/transactions", "POST", { name: "Same day", category: "Food", amount: 5, type: "expense", date: new Date().toISOString().slice(0, 10), person_id: 1, account_id: fresh.id });
await p.goto(BASE + "/accounts/" + fresh.id, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
ok(cents(await txt(p, ".ac-sum .rec-big")) === 4500, "A3c spending the same day lowers it: 50.00 less 5.00", await txt(p, ".ac-sum .rec-big"));
await p.click('[data-act="edit"]'); await p.waitForTimeout(300);
const dayAfter = (d) => new Date(Date.parse(d + "T00:00:00Z") + 864e5).toISOString().slice(0, 10);
ok(await p.$eval('#ac-count [data-v="count"]', (b) => b.getAttribute("aria-pressed") === "true") && (await p.inputValue("#ac-date")) === dayAfter(fresh.balance_date), "A3c editing shows the day after the stored one, with Count them");
ok(/before anything you enter for that day/.test(await txt(p, "#ac-help")), "A3c the help text says what Count them means");
await p.click('#ac-count [data-v="in"]'); await p.waitForTimeout(100);
ok(/end of that day/.test(await txt(p, "#ac-help")), "A3c and it follows the choice");
await p.click('#ac-count [data-v="count"]');
await p.click("[data-dlg-ok]"); await p.waitForTimeout(600);
// saving again and again stores the same day
for (let i = 0; i < 3; i++) {
  await p.click('[data-act="edit"]'); await p.waitForTimeout(300);
  await p.click("[data-dlg-ok]"); await p.waitForTimeout(500);
}
const freshAfter = (await api(p, "/accounts")).j.find((a) => a.id === fresh.id);
ok(freshAfter.balance_date === fresh.balance_date && Number(freshAfter.balance) === 50, "A3c saving four times in a row moves nothing", freshAfter);
// F: a new amount with the old day asks whether it is today's balance; the date is not changed by itself
await api(p, "/accounts/" + fresh.id, "PUT", { balance_date: "2026-01-05" });
await p.goto(BASE + "/accounts/" + fresh.id, { waitUntil: "networkidle" }); await p.waitForTimeout(400);
await p.click('[data-act="edit"]'); await p.waitForTimeout(300);
ok(await p.$eval("#ac-today", (e) => e.hidden), "A3f no question while the amount is unchanged");
await p.fill("#ac-bal", "77");
ok(!(await p.$eval("#ac-today", (e) => e.hidden)) && /balance today/.test(await txt(p, "#ac-today")) && (await p.inputValue("#ac-date")) === "2026-01-06", "A3f a new amount on the old day asks: is this the balance today?");
await p.click("#ac-todaybtn");
ok((await p.inputValue("#ac-date")) === new Date().toLocaleDateString("sv") && await p.$eval('#ac-count [data-v="in"]', (b) => b.getAttribute("aria-pressed") === "true") && await p.$eval("#ac-today", (e) => e.hidden), "A3f the button sets today and Already in this balance");
await p.click("[data-dlg-ok]"); await p.waitForTimeout(600);
const upd = (await api(p, "/accounts")).j.find((a) => a.id === fresh.id);
ok(Number(upd.balance) === 77 && upd.balance_date === new Date().toLocaleDateString("sv"), "A3f saved with today's date", upd);

// A3d a card: what you owe is a positive number; In credit the other way; the balance field reads people's writing
await p.goto(BASE + "/accounts", { waitUntil: "networkidle" }); await p.waitForTimeout(300);
await p.click('[data-act="new"]'); await p.waitForTimeout(300);
await p.fill("#ac-name", "Card test"); await p.click('#ac-kind [data-v="card"]');
ok(/Amount you owe/.test(await txt(p, "#dlg")) && !(await p.$eval("#ac-dirrow", (e) => e.hidden)), "A3d a card asks for the amount you owe");
await p.fill("#ac-bal", "1,234.50"); await p.click("[data-dlg-ok]"); await p.waitForTimeout(600);
let card = (await api(p, "/accounts")).j.find((a) => a.name === "Card test");
ok(Number(card.balance) === -1234.5, "A3d 1,234.50 owed is stored as -1234.50", card.balance);
await p.goto(BASE + "/accounts/" + card.id, { waitUntil: "networkidle" }); await p.waitForTimeout(400);
await p.click('[data-act="edit"]'); await p.waitForTimeout(300);
ok((await p.inputValue("#ac-bal")) === "1234.50" && await p.$eval('#ac-dir [data-v="owe"]', (b) => b.getAttribute("aria-pressed") === "true"), "A3d editing shows it as owed");
await p.click('#ac-dir [data-v="credit"]'); await p.click("[data-dlg-ok]"); await p.waitForTimeout(600);
card = (await api(p, "/accounts")).j.find((a) => a.id === card.id);
ok(Number(card.balance) === 1234.5, "A3d In credit stores it positive", card.balance);
// reading amounts (the sheet's own reader)
const reads = await p.evaluate(async () => {
  const { parseMoney } = await import("/js/accounts.js");
  return ["12,345", "1,23,456.5", "−1.234,50", "-12,5", "1 234,56", "12,3456", "abc", "0.125", "1 234.567", "0,5"].map((x) => { const r = parseMoney(x); return r && [r.cents, r.ambiguous]; });
});
ok(JSON.stringify(reads) === JSON.stringify([[1234500, true], [12345650, false], [-123450, false], [-1250, false], [123456, false], null, null, null, null, [50, false]]), "A3d 12,345 is twelve thousand (and says so); Indian grouping and the real minus sign work", reads);
await p.goto(BASE + "/accounts", { waitUntil: "networkidle" }); await p.waitForTimeout(300);
await p.click('[data-act="new"]'); await p.waitForTimeout(300);
await p.fill("#ac-name", "Read test"); await p.fill("#ac-bal", "12,345");
ok(/Read as 12,345\.00/.test(await txt(p, "#ac-read")), "A3d the sheet says how 12,345 was read", await txt(p, "#ac-read"));
await p.fill("#ac-bal", "12,3456");
ok(await p.$eval("[data-dlg-ok]", (b) => b.disabled) && /Can’t read this amount/.test(await txt(p, "#ac-read")), "A3d an amount that cannot be read stops Save, and says why");
await p.fill("#ac-bal", "0.125");
ok(await p.$eval("[data-dlg-ok]", (b) => b.disabled), "A3d 0.125 is refused (three decimals)");
// a card: In credit says so in the label; a minus sign is refused with a message
await p.click('#ac-kind [data-v="card"]'); await p.fill("#ac-bal", "-20");
ok(await p.$eval("[data-dlg-ok]", (b) => b.disabled) && /without a minus sign/.test(await txt(p, "#ac-read")), "A3d a card refuses a minus sign and says why");
await p.fill("#ac-bal", "20"); await p.click('#ac-dir [data-v="credit"]');
ok(/Amount in credit/.test(await txt(p, "#lbl-acb")) && !(await p.$eval("[data-dlg-ok]", (b) => b.disabled)), "A3d In credit relabels the amount");
await p.keyboard.press("Escape"); await p.waitForTimeout(300);

// A4 the add sheet has the account; the transactions page filters by it
await p.keyboard.press("n"); await p.waitForTimeout(500);
ok((await p.$$("#add-acctrow")).length === 1 && !(await p.$eval("#add-acctrow", (e) => e.hidden)), "A4 the add sheet has an Account row");
ok((await p.$$('#add-type [data-at="transfer"]')).length === 1, "A4 and a Transfer choice beside Expense and Income");
await p.keyboard.press("Escape"); await p.waitForTimeout(300);
await p.goto(BASE + "/transactions?acct=" + trip.id, { waitUntil: "networkidle" }); await p.waitForTimeout(600);
const main = await txt(p, "main");
ok(/Day after/.test(main) && !/Bar Pinotxo/.test(main), "A4 the filter shows only that account's entries");

// A5 deleting an account in use: it asks where its entries go, and moves them
await p.goto(BASE + "/accounts/" + trip.id, { waitUntil: "networkidle" }); await p.waitForTimeout(400);
await p.click('[data-act="edit"]'); await p.waitForTimeout(300);
await p.click("#ac-del"); await p.waitForTimeout(500);
ok(/not moved/.test(await txt(p, "#ac-movenote")) && /goes from/.test(await txt(p, "#ac-movenote")), "A5 it says what the move does to the balances", await txt(p, "#ac-movenote"));
ok(/Move them to/.test(await txt(p, "#dlg")) && (await p.$$eval("#ac-move option", (o) => o.map((x) => x.value))).includes("none"), "A5 it asks where its entries go, with No account as a choice (it has no transfers)");
await p.selectOption("#ac-move", cash.id); await p.click("[data-dlg-ok]"); await p.waitForTimeout(900);
ok(!(await api(p, "/accounts")).j.some((a) => a.id === trip.id) && /Accounts/.test(await txt(p, ".s-title")), "A5 deleted, back on the list");
ok((await api(p, "/ledger")).j.rows.filter((r) => r[17] === cash.id && (r[2] === "Day after" || r[2] === "On the day")).length === 2, "A5 its entries moved to Cash");
ok(p.errors.length === 0, "A no console errors on the desktop", p.errors);
await p.done();

// A5b the import preview: Account under Account, Whose under Whose; an unknown name says so
{
  const q = await open("desktop", "/settings/import");
  const csv = "date,name,category,amount,type,tags,person,paid_by,shares,note,account\n2026-12-01,Imp Alpha,Food,9.99,expense,,Alex,,,,Cash\n2026-12-02,Imp Beta,Food,5.00,expense,,Alex,,,,Nowhere\n";
  await q.setInputFiles("#imp-file", { name: "acc.csv", mimeType: "text/csv", buffer: Buffer.from(csv) });
  await q.waitForSelector(".w-imp-map");
  await q.click('[data-act="preview"]'); await q.waitForSelector(".w-imp-prev"); await q.waitForTimeout(300);
  const heads = await q.$$eval(".w-imp-prev thead th", (l) => l.map((h) => h.textContent.trim()));
  const rowCells = await q.$$eval(".w-imp-prev tbody tr", (l) => l.map((r) => [...r.children].map((c) => c.innerText.trim())));
  const iA = heads.indexOf("Account"), iW = heads.indexOf("Whose");
  const alpha = rowCells.find((r) => /Imp Alpha/.test(r[2])), beta = rowCells.find((r) => /Imp Beta/.test(r[2]));
  ok(iA >= 0 && iW >= 0 && alpha && /Cash/.test(alpha[iA]) && !/Cash/.test(alpha[iW]) && beta && /Nowhere/.test(beta[iA]) && /left empty/.test(beta[iA]), "A5b each cell is under its own heading, and an unknown account says so", { heads, alpha, beta });
  await q.done();
}

// A5c editing an entry whose account this device has not heard of (added on another device a moment ago) keeps it
{
  const q = await open("desktop", "/accounts");
  const other = (await api(q, "/accounts", "POST", { name: "Elsewhere", kind: "bank" })).j;
  const made = (await api(q, "/transactions", "POST", { name: "Far away", category: "Food", amount: "3.00", type: "expense", date: new Date().toISOString().slice(0, 10), person_id: 1, account_id: other.id })).j;
  await q.evaluate(async () => { const c = await import("/js/core.js"); await c.reloadLedger(); });
  await q.evaluate(async (id) => { const c = await import("/js/core.js"), a = await import("/js/add.js"); a.openAdd({ tx: c.state.tx.find((x) => x.id === id.replace(/-/g, "")) || c.state.tx.find((x) => x.n === "Far away") }); }, made.id);
  await q.waitForSelector("#add-form"); await q.waitForTimeout(400);
  ok((await q.$eval("#add-acctsel", (e) => e.value)) === other.id, "A5c the sheet keeps the account it does not know");
  await q.fill("#add-note", "edited"); await q.click("#add-go"); await q.waitForTimeout(800);
  const rows = (await api(q, "/ledger")).j.rows;
  ok(rows.find((r) => r[2] === "Far away")[17] === other.id && rows.find((r) => r[2] === "Far away")[13] === "edited", "A5c saving keeps its account");
  await q.done();
}

// A6b the amount of a transfer is read like a balance: 12,345 is twelve thousand and says so; 0.125 is refused
p = await open("desktop", "/accounts");
await p.click('[data-act="transfer"]'); await p.waitForTimeout(300);
await p.fill("#tr-amt", "12,345");
ok(/Read as 12,345\.00/.test(await txt(p, "#tr-read")) && !(await p.$eval("[data-dlg-ok]", (b) => b.disabled)), "A6b a transfer of 12,345 says how it was read", await txt(p, "#tr-read"));
await p.fill("#tr-amt", "0.125");
ok(await p.$eval("[data-dlg-ok]", (b) => b.disabled) && /Can’t read this amount/.test(await txt(p, "#tr-read")), "A6b 0.125 is refused with a reason");
await p.done();

// A6c a browser a day ahead of the server (Kiritimati is UTC+14): the day typed is the browser's, and what is stored is the day before it
p = await open("desktop", "/accounts", BASE, "Pacific/Kiritimati");
await p.click('[data-act="new"]'); await p.waitForTimeout(300);
const typedDay = await p.inputValue("#ac-date");
await p.fill("#ac-name", "Ahead"); await p.fill("#ac-bal", "50");
await p.click("[data-dlg-ok]"); await p.waitForTimeout(600);
const ahead = (await api(p, "/accounts")).j.find((a) => a.name === "Ahead");
ok(ahead.balance_date === new Date(Date.parse(typedDay + "T00:00:00Z") - 864e5).toISOString().slice(0, 10), "A6c the day before the browser's day is stored", { typedDay, stored: ahead.balance_date });
await p.goto(BASE + "/accounts/" + ahead.id, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
ok(cents(await txt(p, ".ac-sum .rec-big")) === 5000, "A6c the balance is shown as typed", await txt(p, ".ac-sum .rec-big"));
await p.click('[data-act="edit"]'); await p.waitForTimeout(300);
ok((await p.inputValue("#ac-date")) === typedDay, "A6c editing shows the same day again");
await p.done();

// A6 the phone: the list fits, the person menu has Accounts, a history fits
p = await open("phone", "/accounts");
ok(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "A6 the list fits the phone");
ok((await p.$$("#tabbar a")).length === 4, "A6 four tabs");
await p.click(".w-pswitch-b"); await p.waitForTimeout(150);
ok((await p.$$('.w-pswitch-m a[href="/accounts"]')).length === 1, "A6 Accounts is in the person menu");
await p.keyboard.press("Escape");
await p.click(".ac-row"); await p.waitForTimeout(500);
ok(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "A6 a history fits the phone");
ok(p.errors.length === 0, "A6 no console errors on the phone", p.errors);
await p.done();

// A7 without any account the Summary is as it was, and the page invites the first
if (process.env.EMPTY) {
  const E = process.env.EMPTY;
  const me = await (await fetch(E + "/api/people", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: "Robin" }) })).json();
  p = await open("desktop", "/", E);
  await p.evaluate((id) => localStorage.setItem("wally.person", String(id)), me.id);
  await p.reload({ waitUntil: "networkidle" }); await p.waitForTimeout(500);
  ok((await p.$$(".s-acct")).length === 0 && (await p.$$("#s-accounts:not([hidden])")).length === 0, "A7 with no accounts the Summary has no Accounts card");
  await p.goto(E + "/accounts", { waitUntil: "networkidle" }); await p.waitForTimeout(400);
  ok(/No accounts yet/.test(await txt(p, "main")), "A7 the page invites the first account");
  await p.done();
}
await browser.close();
console.log(fails ? fails + " failed" : "all passed");
process.exit(fails ? 1 : 0);
