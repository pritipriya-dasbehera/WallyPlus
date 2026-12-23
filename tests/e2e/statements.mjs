/* Statements (stage 4) on the demo: upload a CSV at phone size, open the same statement in a separate PC-sized session,
   edit the rows, add them, and check the figures. Also the list and the console. SHOTS is a folder for screenshots.
     BASE=http://localhost:8891 node statements.mjs   (a demo server: DEMO=true) */
import { chromium } from "playwright";
const BASE = process.env.BASE || "http://localhost:8891";
const SHOTS = process.env.SHOTS || "";
let fails = 0;
const ok = (c, m, extra) => { console.log((c ? "  ok   " : "  FAIL ") + m + (extra !== undefined && !c ? " — " + JSON.stringify(extra) : "")); if (!c) fails++; };
const browser = await chromium.launch();
async function open(kind, path, scheme) {
  const opts = kind === "phone" ? { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true } : { viewport: { width: 1440, height: 900 } };
  const ctx = await browser.newContext({ ...opts, serviceWorkers: "block", colorScheme: scheme || "light" });
  await ctx.addInitScript(() => { localStorage.setItem("wally.person", "1"); });
  const p = await ctx.newPage();
  p.errors = [];
  p.on("console", (m) => { if (m.type() === "error") p.errors.push(m.text()); });
  p.on("pageerror", (e) => p.errors.push("PAGEERROR " + e.message));
  await p.goto(BASE + path, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
  p.done = () => ctx.close();
  return p;
}
const shot = (p, name) => (SHOTS ? p.screenshot({ path: SHOTS + "/" + name + ".png" }) : null);
const api = (p, path, method = "GET", body) => p.evaluate(async ([path, method, body]) => { const r = await fetch("/api" + path, { method, headers: { "Content-Type": "application/json", "X-Wally-Person": "1" }, body: body ? JSON.stringify(body) : undefined }); return { s: r.status, j: await r.json().catch(() => null) }; }, [path, method, body]);
const run = String(Date.now() % 100000);
const csv = `Date,Narration,Debit,Credit,Balance\n01/09/2025,UPI/DR/512345678901/TEA HOUSE/t@ybl,40.00,,9${run}.00\n02/09/2025,UPI/DR/512345678902/PAPER SHOP/p@ybl,60.00,,900.00\n`;

// the phone: upload
const phone = await open("phone", "/statements", "dark");
ok((await phone.$$(".st-row")).length === 1, "the demo's statement is listed");
await shot(phone, "list-phone-dark");
await phone.selectOption("#st-account", { index: 1 });
await phone.setInputFiles("#st-file", { name: "invented.csv", mimeType: "text/csv", buffer: Buffer.from(csv) });
await phone.waitForURL(/\/statements\/[0-9a-f]{32}$/, { timeout: 15000 });
const id = phone.url().split("/").pop();
await phone.waitForSelector(".st-card");
ok((await phone.$$(".st-card")).length === 2, "phone: two cards");
ok(!(await phone.$eval(".st-tablew", (e) => e.offsetParent !== null)), "phone: the table is hidden");
await shot(phone, "detail-phone-dark");

// phone cards are searched too
await phone.click("#st-q");
await phone.keyboard.type("tea");
await phone.waitForTimeout(400);
ok((await phone.$$(".st-card")).length === 1, "phone: the search filters the cards");
await phone.fill("#st-q", "");
await phone.waitForTimeout(400);
ok((await phone.$$(".st-card")).length === 2, "phone: clearing brings the cards back");

// the PC: a separate session finishes it
const pc = await open("desktop", "/statements/" + id, "light");
await pc.waitForSelector("tr.st-r");
ok((await pc.$$("tr.st-r")).length === 2, "pc: two table rows");
// ticking a row redraws nothing: the table is the same element, and the bulk bar shows
await pc.evaluate(() => { window.__tbl = document.querySelector(".st-table"); });
await pc.check('tr.st-r:nth-child(1) [data-sel]');
ok(await pc.evaluate(() => window.__tbl === document.querySelector(".st-table") && document.querySelector(".st-bulk") !== null && /1 selected/.test(document.querySelector(".st-bulk b").textContent)), "ticking a row keeps the same table and shows the bar");
await pc.check('tr.st-r:nth-child(2) [data-sel]');
ok(await pc.evaluate(() => window.__tbl === document.querySelector(".st-table") && /2 selected/.test(document.querySelector(".st-bulk b").textContent)), "a second tick keeps the table and counts 2");
await shot(pc, "ticked-pc-light");
await pc.click('[data-bulk="clear"]');
ok(await pc.evaluate(() => window.__tbl === document.querySelector(".st-table") && !document.querySelector(".st-bulk") && !document.querySelector("[data-sel]:checked")), "Clear unticks without a redraw");
// the search box filters the rows, keeps its focus, and clearing brings them all back
await pc.click("#st-q");
await pc.keyboard.type("tea");
await pc.waitForTimeout(400);
ok((await pc.$$("tr.st-r")).length === 1 && /TEA/i.test(await pc.innerText("tr.st-r")) && await pc.evaluate(() => document.activeElement.id === "st-q" && document.activeElement.value === "tea"), "typing in the search box filters the rows and keeps the focus");
await pc.fill("#st-q", "");
await pc.waitForTimeout(400);
ok((await pc.$$("tr.st-r")).length === 2, "clearing the search brings every row back");
await pc.fill("#st-q", "60");
await pc.waitForTimeout(400);
ok((await pc.$$("tr.st-r")).length === 1 && /PAPER/i.test(await pc.innerText("tr.st-r")), "the search matches the amount");
await pc.fill("#st-q", "");
await pc.waitForTimeout(400);
const before = (await api(pc, "/ledger")).j.rows.length;
for (const n of [1, 2]) {
  const sel = `tr.st-r:nth-child(${n}) [data-f="category"]`;
  await pc.fill(sel, "Food");
  await pc.press(sel, "Enter");
  await pc.waitForTimeout(700);
}
ok(/To record as/.test(await pc.innerText(".st-table thead")) && /Expense/.test(await pc.innerText("tr.st-r:nth-child(1) .st-state")), "the result column says what will be recorded");
ok((await api(pc, "/ledger")).j.rows.length === before, "nothing is added before Add");
const btn = await pc.$eval('[data-act="commit"]', (e) => ({ d: e.disabled, t: e.innerText }));
ok(!btn.d && /2/.test(btn.t), "the add button says what will happen", btn);
await shot(pc, "detail-pc-light");
await pc.click('[data-act="commit"]');
await pc.waitForTimeout(1500);
ok((await api(pc, "/ledger")).j.rows.length === before + 2, "two transactions added");
ok((await api(pc, "/statements/" + id)).j.status === "done", "the statement is done");
ok((await api(pc, "/statements/" + id + "/commit", "POST")).s === 409, "a second add is refused");
await pc.goto(BASE + "/transactions?mode=month&month=2025-09&q=tea", { waitUntil: "networkidle" });
await pc.click("#tx-list .w-row");
const panel = await pc.innerText("#tx-insp");
ok(/Imported from/.test(panel) && /invented\.csv/.test(panel) && !/Name on the statement/.test(panel), "Imported from names the statement, not the payee", panel);

// a suggested transfer is confirmed by pressing Save in the sheet without changing anything
const accts = (await api(pc, "/accounts")).j;
const bank = (Array.isArray(accts) ? accts : accts.accounts || []).find((a) => a.kind !== "cash");
const atmCsv = `Date,Narration,Debit,Credit,Balance\n03/09/2025,ATM CASH WITHDRAWAL 4012XXXXXX${run.padStart(4, "0")},500.00,,7${run}.00\n`;
const up2 = await pc.evaluate(async ([csvText, acct]) => { const f = new FormData(); f.append("file", new File([csvText], "atm.csv", { type: "text/csv" })); f.append("account_id", acct); const r = await fetch("/api/statements", { method: "POST", headers: { "X-Wally-Person": "1" }, body: f }); return { s: r.status, j: await r.json().catch(() => null) }; }, [atmCsv, String(bank.id)]);
ok(up2.s === 200, "a second file with a cash withdrawal is read", up2.s);
const atmRow = up2.j.rows_list.find((r) => /ATM/i.test(r.raw + r.name));
ok(atmRow && atmRow.attention.includes("confirm"), "the transfer is only suggested", atmRow && atmRow.attention);
const page2 = await open("phone", "/statements/" + up2.j.id, "light");
await page2.waitForSelector(".st-card");
await page2.click(".st-card");
await page2.getByRole("button", { name: "Save", exact: true }).click();
await page2.waitForTimeout(1200);
const after = (await api(pc, "/statements/" + up2.j.id)).j.rows_list.find((r) => /ATM/i.test(r.raw + r.name));
ok(after && !after.attention.includes("confirm") && after.type === "transfer", "Save without changes confirms the suggestion", after && after.attention);
await page2.done();
const pcDark = await open("desktop", "/statements", "dark");
await shot(pcDark, "list-pc-dark");
const errs = [...pc.errors, ...phone.errors, ...pcDark.errors].filter((e) => !/409/.test(e));  // the refused second add is on purpose
ok(errs.length === 0, "no console errors", errs);
await phone.done(); await pc.done(); await pcDark.done(); await browser.close();
process.exit(fails ? 1 : 0);
