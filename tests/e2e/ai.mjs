/* AI help (stage 5) in the browser, against a fake OpenAI-style service started here (no real AI is called). The server under test
   is started with WALLY_AI_* pointing at it (run.sh). Checks: the example shown before the first use, filling in a statement's rows
   (marks, nothing added, a typed value kept), Undo, the AI pane in Settings, and no errors in the console.
     BASE=http://localhost:8891 FAKE_PORT=8894 node ai.mjs   (a demo server: DEMO=true) */
import http from "node:http";
import { chromium } from "playwright";
const BASE = process.env.BASE || "http://localhost:8891";
const FAKE_PORT = Number(process.env.FAKE_PORT || 8894);
let fails = 0;
const ok = (c, m, extra) => { console.log((c ? "  ok   " : "  FAIL ") + m + (extra !== undefined && !c ? " — " + JSON.stringify(extra) : "")); if (!c) fails++; };

// The fake service: answers every batch with the first category, a name and a note, and remembers what it was sent
const seen = [];
const fake = http.createServer((req, res) => {
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {
    let prompt = "";
    try { prompt = JSON.parse(body).messages[0].content; } catch (e) { /* the test checks what was seen */ }
    seen.push(prompt);
    let answer = { ok: true };
    const m = prompt.match(/BEGIN ROWS\n([\s\S]*?)\nEND ROWS/);
    if (m) answer = { rows: JSON.parse(m[1]).map((r) => ({ id: r.id, category: "c1", name: "Fake name", note: "Made by the fake service", reason: "Because the fake said so." })) };
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({ choices: [{ message: { content: JSON.stringify(answer) }, finish_reason: "stop" }] }));
  });
});
await new Promise((r) => fake.listen(FAKE_PORT, "127.0.0.1", r));

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, serviceWorkers: "block" });
await ctx.addInitScript(() => { localStorage.setItem("wally.person", "1"); });
const page = await ctx.newPage();
const errors = [];
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
page.on("pageerror", (e) => errors.push("PAGEERROR " + e.message));
const api = (path, method = "GET", body) => page.evaluate(async ([path, method, body]) => { const r = await fetch("/api" + path, { method, headers: { "Content-Type": "application/json", "X-Wally-Person": "1" }, body: body ? JSON.stringify(body) : undefined }); return { s: r.status, j: await r.json().catch(() => null) }; }, [path, method, body]);

await page.goto(BASE + "/statements", { waitUntil: "networkidle" });
const list = (await api("/statements")).j;
const sid = (list.statements || list)[0].id;
const ledgerBefore = (await api("/ledger")).j.rows.length;
await page.goto(BASE + "/statements/" + sid, { waitUntil: "networkidle" });
await page.waitForSelector("tr.st-r");
ok((await page.$$('[data-ai="fill"]')).length === 1, "the Fill in with AI button is there when AI is set up");

// a value typed by the person first: it must stay
const sel = 'tr.st-r:nth-child(2) [data-f="category"]';
await page.fill(sel, "Books");
await page.press(sel, "Enter");
await page.waitForTimeout(700);

// the first use shows exactly what is sent, and nothing is sent before Continue
await page.click('[data-ai="fill"]');
await page.waitForSelector(".ai-pre");
ok(seen.length === 0, "nothing is sent before the person agrees");
const pres = await page.$$eval(".ai-pre", (l) => l.map((e) => e.textContent));
ok(pres.length === 2 && /original/.test(pres[0]) && /candidates/.test(pres[1]), "the example shows the row, its original text and the nearby entries", pres.map((x) => x.slice(0, 80)));
await page.click("[data-dlg-ok]");
await page.waitForSelector(".st-ai", { timeout: 15000 });
await page.waitForTimeout(500);
ok(seen.length >= 1, "the fake service was asked");
ok(!seen.join("\n").includes("412345678901") && !seen.join("\n").includes("cafe@ybl"), "numbers and UPI ids are hidden in what was sent");
ok((await page.$$(".st-ai")).length >= 1, "rows filled in by AI are marked");
ok((await api("/ledger")).j.rows.length === ledgerBefore, "nothing was added");
const rows = (await api("/statements/" + sid)).j.rows_list;
const typed = rows.find((r) => r.category === "Books");
ok(typed && typed.filled.category === "user", "a value typed by the person was kept", typed && typed.filled);
ok(rows.some((r) => r.filled.category === "ai"), "AI filled a category with the mark ai");

// Undo
await page.click('[data-ai="undo-all"]');
await page.waitForTimeout(800);
ok((await page.$$(".st-ai")).length === 0, "Undo all AI values removes the marks");
ok((await api("/statements/" + sid)).j.rows_list.some((r) => r.category === "Books"), "Undo left the typed value");

// Settings
await page.goto(BASE + "/settings/ai", { waitUntil: "networkidle" });
await page.waitForSelector("#set-pane .w-gl");
const pane = await page.$eval("#set-pane", (e) => e.innerText);
ok(/127\.0\.0\.1/.test(pane) && /Set on the server/.test(pane), "Settings shows the service and that a key is set", pane.slice(0, 200));
ok(!pane.includes("e2e-secret-key"), "the key is never shown");
await page.click('[data-ai-act="test"]');
await page.waitForTimeout(800);
ok(/connection works/i.test(await page.innerText("body")), "Test connection works against the fake service");
ok(errors.length === 0, "no console or page errors", errors);

fake.close();
await browser.close();
process.exit(fails ? 1 : 0);
