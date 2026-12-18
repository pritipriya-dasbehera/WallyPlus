/* Stage 2, details of an entry, on the demo: the Wally code, references (also searchable), a longer note, bills and
   photos (a large photo shrunk on a phone, a PDF kept as it is, a photo the browser cannot read), related links,
   the transfer sheet, and Undo for what is removed.
     BASE=http://localhost:8891 node details.mjs   (a demo server: DEMO=true) */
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
const dashed = (h) => h.slice(0, 8) + "-" + h.slice(8, 12) + "-" + h.slice(12, 16) + "-" + h.slice(16, 20) + "-" + h.slice(20);
/* A large photo made in the page: noise, so it does not compress to nothing */
const bigPhoto = (p, w, h) => p.evaluate(async ([w, h]) => {
  const c = document.createElement("canvas"); c.width = w; c.height = h;
  const g = c.getContext("2d");
  for (let i = 0; i < 400; i++) { g.fillStyle = `hsl(${(i * 37) % 360} 70% ${20 + (i % 50)}%)`; g.fillRect(Math.random() * w, Math.random() * h, 40 + Math.random() * 300, 40 + Math.random() * 300); }
  const b = await new Promise((r) => c.toBlob(r, "image/jpeg", 0.95));
  const buf = new Uint8Array(await b.arrayBuffer());
  let s = ""; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  return btoa(s);
}, [w, h]).then((b64) => Buffer.from(b64, "base64"));
const PDF = Buffer.from("%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n");

const extras = async (p) => (await api(p, "/entries/extras")).j;
const base = await open("desktop", "/");
const seed = await extras(base);
const withPng = seed.files.find((f) => f[4] === "image/png");
const withRef = seed.refs[0];
await base.done();
ok(!!withPng && !!withRef, "D0 the demo has a bill, a photo and references");

// D1 the panel: code, references, thumbnail, paperclip
let p = await open("desktop", "/transactions?id=" + dashed(withPng[2]));
ok((await p.$$(".dx")).length === 1, "D1 the panel has the details block");
ok((await txt(p, ".dx-code b")) === "W-" + withPng[2].slice(0, 8).toUpperCase(), "D1 the Wally code is the first 8 characters of the id, upper case", await txt(p, ".dx-code b"));
await p.waitForFunction(() => { const i = document.querySelector("img[data-thumb]"); return i && i.complete && i.naturalWidth > 0; }, null, { timeout: 5000 }).catch(() => {});
ok(await p.$eval("img[data-thumb]", (i) => i.naturalWidth > 0).catch(() => false), "D1 the thumbnail loads (through the signed-in fetch)");
ok((await p.$$(".tx-clip")).length >= 1, "D1 the list shows a paperclip on entries with files");
// the viewer
await p.click(".dx-open");
await p.waitForSelector("#dx-view img", { timeout: 4000 });
ok(await p.$eval("#dx-view img", (i) => i.complete && i.naturalWidth > 0), "D1 tapping a thumbnail opens the full-size viewer");
await p.keyboard.press("Escape"); await p.waitForTimeout(150);
ok((await p.$$("#dx-view")).length === 0, "D1 Escape closes the viewer");

// D2 a reference is added, listed, found by search and by code; the same reference on another entry says so
const target = (await api(p, "/transactions/id/" + dashed(withPng[2]))).j[0];
await p.fill('.dx [data-dxin="ref"]', "ubi 7781-aa"); await p.fill('.dx [data-dxin="label"]', "UPI");
await p.keyboard.press("Enter"); await p.waitForTimeout(600);
ok(/ubi 7781-aa/.test(await txt(p, ".dx")) && /UPI/.test(await txt(p, ".dx")), "D2 Enter adds the reference with its kind");
ok((await extras(p)).refs.some((r) => r[3] === "ubi 7781-aa"), "D2 and the server has it");
await p.goto(BASE + "/transactions?q=UBI7781AA", { waitUntil: "networkidle" }); await p.waitForTimeout(600);
ok((await p.$$("#tx-list .w-row")).length === 1, "D2 searching the reference as one word finds only that entry", (await p.$$("#tx-list .w-row")).length);
await p.goto(BASE + "/transactions?q=" + encodeURIComponent("W-" + withPng[2].slice(0, 8)), { waitUntil: "networkidle" }); await p.waitForTimeout(600);
ok((await p.$$("#tx-list .w-row")).length === 1, "D2 searching the Wally code finds it");
// the same reference on another entry
const other = (await api(p, "/transactions")).j.find((t) => t.id !== target.id);
await api(p, "/references", "POST", { target_kind: "transaction", target_id: other.id, value: "UBI-7781-AA" });
await p.goto(BASE + "/transactions?id=" + target.id, { waitUntil: "networkidle" }); await p.waitForTimeout(600);
ok(/Another entry has this reference too/.test(await txt(p, ".dx")), "D2 the panel notes that another entry has it too");
await p.click('.dx [data-dx="refdel"]'); await p.waitForTimeout(600);
ok(!/ubi 7781-aa/.test(await txt(p, ".dx")), "D2 removing a reference");
await p.click("#toast-undo"); await p.waitForTimeout(700);
ok(/ubi 7781-aa/.test(await txt(p, ".dx")), "D2 Undo puts it back");

// D3 links: search puts the same amount first; linking shows on both; Undo of unlinking
await p.click('.dx [data-dx="find"]'); await p.waitForTimeout(300);
ok((await p.$$(".dx-pick")).length > 0, "D3 the link search offers entries before anything is typed");
await p.fill('.dx [data-dxin="find"]', "ubi-7781"); await p.waitForTimeout(250);
ok((await p.$$eval(".dx-pick", (l) => l.length)) === 1, "D3 typing a reference narrows it to the entry that has it");
await p.click(".dx-pick"); await p.waitForTimeout(700);
ok((await p.$$(".dx-lk")).length === 1 && (await extras(p)).links.some((l) => l.includes(target.id.replaceAll("-", ""))), "D3 the link shows in the panel and is stored");
await p.click(".dx-lkb"); await p.waitForTimeout(900);
ok((await p.$$eval(".dx-lk", (l) => l.length)) === 1 && /ubi|Same|\d/.test(await txt(p, ".dx-lkb")), "D3 opening the other end shows the link back");
ok((await txt(p, ".dx-code b")) === "W-" + other.id.replaceAll("-", "").slice(0, 8).toUpperCase(), "D3 and the panel now shows the other entry", await txt(p, ".dx-code b"));
await p.click('.dx [data-dx="unlink"]'); await p.waitForTimeout(600);
ok((await p.$$(".dx-lk")).length === 0, "D3 unlinking");
await p.click("#toast-undo"); await p.waitForTimeout(700);
ok((await p.$$(".dx-lk")).length === 1, "D3 Undo puts the link back");

// D4 a longer note: a text area that grows; line breaks kept; one line in the list
await p.goto(BASE + "/transactions?id=" + target.id, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
await p.click('[data-act="edit"]'); await p.waitForTimeout(400);
ok(await p.$eval("#add-note", (n) => n.tagName === "TEXTAREA"), "D4 the note is a text area");
const h0 = await p.$eval("#add-note", (n) => n.offsetHeight);
await p.fill("#add-note", "line one\nline two\nline three\nline four <b>x</b>");
await p.waitForTimeout(200);
const h1 = await p.$eval("#add-note", (n) => n.offsetHeight);
ok(h1 > h0 + 20, "D4 it grows while typing", [h0, h1]);
await p.click("#add-go"); await p.waitForTimeout(800);
const saved = (await api(p, "/transactions/id/" + target.id)).j[0];
ok(saved.note === "line one\nline two\nline three\nline four <b>x</b>", "D4 saved with its line breaks and its markup as text", saved.note);
await p.waitForSelector(".tx-pnote p");
ok((await txt(p, ".tx-pnote p")).includes("line two") && (await p.$$(".tx-pnote p b")).length === 0, "D4 the panel shows the lines and the HTML as text");
const row = await p.$eval('#tx-list [data-id="' + target.id + '"]', (r) => r.getBoundingClientRect().height);
ok(row < 70, "D4 the list row stays one line", row);

// D5 a PDF kept as it is: it downloads; removing and Undo
const inputBox = await p.$("[data-dxpick]");
await inputBox.setInputFiles({ name: "bill.pdf", mimeType: "application/pdf", buffer: PDF });
await p.waitForTimeout(900);
const pdf = (await extras(p)).files.find((f) => f[4] === "application/pdf" && f[2] === target.id.replaceAll("-", ""));
ok(!!pdf && pdf[5] === PDF.length, "D5 a PDF is stored unchanged", pdf);
const [dl] = await Promise.all([p.waitForEvent("download", { timeout: 4000 }).catch(() => null), p.click('.dx-doc')]);
ok(dl && dl.suggestedFilename() === "bill.pdf", "D5 tapping a PDF downloads it", dl && dl.suggestedFilename());
await p.click('.dx-th:has(.dx-doc) [data-dx="filedel"]'); await p.waitForTimeout(700);
ok(!(await extras(p)).files.some((f) => f[0] === pdf[0]), "D5 removing it");
await p.click("#toast-undo"); await p.waitForTimeout(800);
ok((await extras(p)).files.some((f) => f[0] === pdf[0]) && (await p.$$(".dx-doc")).length >= 1, "D5 Undo brings it back");
// a photo the browser cannot read is not sent as it is
await (await p.$("[data-dxpick]")).setInputFiles({ name: "photo.heic", mimeType: "image/heic", buffer: Buffer.from("not an image the browser can open") });
await p.waitForTimeout(900);
ok(/can’t open this photo/.test(await txt(p, "#toast")) && !(await extras(p)).files.some((f) => f[3] === "photo.heic" || f[3] === "photo.jpg"), "D5 an unreadable photo says so and nothing is uploaded", await txt(p, "#toast"));
ok(p.errors.length === 0, "D5 no console errors on the desktop", p.errors);
await p.done();

// D6 the transfer sheet: its code, a reference, Enter does not save the transfer
p = await open("desktop", "/accounts");
const tr = (await api(p, "/transfers")).j[0];
await p.goto(BASE + "/accounts/" + tr.from_account, { waitUntil: "networkidle" }); await p.waitForTimeout(500);
await p.click('.ac-ent[data-ent="transfer"][data-id="' + tr.id + '"]'); await p.waitForTimeout(500);
ok((await p.$$("#dlg .dx")).length === 1, "D6 an open transfer has the details block");
const tcode = await txt(p, "#dlg .dx-code b");
ok(/^W-[0-9A-F]{8}$/.test(tcode), "D6 with its Wally code", tcode);
await p.fill("#dlg .dx [data-dxin=\"ref\"]", "NEFT 5521"); await p.keyboard.press("Enter"); await p.waitForTimeout(700);
ok(!(await p.$eval("#dlg", (d) => d.hidden)) && /NEFT 5521/.test(await txt(p, "#dlg .dx")), "D6 Enter adds the reference and leaves the sheet open");
ok((await extras(p)).refs.some((r) => r[1] === "transfer" && r[3] === "NEFT 5521"), "D6 stored on the transfer");
await p.fill("#tr-note", "first\nsecond"); await p.click("[data-dlg-ok]"); await p.waitForTimeout(700);
ok((await api(p, "/transfers")).j.find((x) => x.id === tr.id).note === "first\nsecond", "D6 the transfer's note keeps its line break");
ok(p.errors.length === 0, "D6 no console errors", p.errors);
await p.done();

// D7 a phone: add an expense with a large photo; stored size, thumbnail, viewer
p = await open("phone", "/transactions");
const before = (await extras(p)).files.length;
const photo = await bigPhoto(p, 3600, 2600);
await p.click(".w-tabadd"); await p.waitForTimeout(500);
await p.click("#add-amt"); await p.keyboard.type("12.50"); await p.waitForTimeout(150);
await p.fill("#add-name", "Photo shop"); await p.waitForTimeout(200);
await p.click("#add-catrow"); await p.click('[data-pcat="Shopping"]'); await p.waitForTimeout(300);
const pick = await p.$("#add-bill-in");
ok(!!pick && !(await p.$eval("#add-billb", (r) => r.hidden)), "D7 the add sheet has Add bill");
await pick.setInputFiles({ name: "IMG_0001.JPG", mimeType: "image/jpeg", buffer: photo });
await p.waitForSelector("#add-bills .w-chip", { timeout: 8000 });
ok(/IMG_0001\.jpg/.test(await txt(p, "#add-bills")), "D7 the shrunk photo waits beside the entry, named .jpg");
await p.waitForTimeout(200);
const missing = await p.$eval("#add-go", (b) => b.textContent).catch(() => "");
await p.click("#add-go"); await p.waitForTimeout(1500);
const made = (await api(p, "/transactions")).j.find((t) => t.name === "Photo shop");
ok(!!made, "D7 the expense was saved", missing);
const ex = await extras(p);
const file = ex.files.find((f) => f[2] === made.id.replaceAll("-", ""));
ok(!!file && ex.files.length === before + 1, "D7 and the photo was attached to it after saving");
const info = await p.evaluate(async (id) => {
  const get = async (path) => { const r = await fetch("/api" + path, { headers: { "X-Wally-Person": "1" } }); return r.blob(); };
  const full = await get("/attachments/" + id), th = await get("/attachments/" + id + "/thumb");
  const a = await createImageBitmap(full), b = await createImageBitmap(th);
  const head = new Uint8Array(await full.slice(0, 3).arrayBuffer());
  return { size: full.size, w: a.width, h: a.height, tw: b.width, th: b.height, tsize: th.size, jpeg: head[0] === 0xff && head[1] === 0xd8, tjpeg: th.type };
}, file[0]);
ok(info.jpeg && Math.max(info.w, info.h) === 2000 && info.w / info.h > 1.3, "D7 stored as a JPEG, 2,000 px on the long side, same shape", info);
ok(info.size < photo.length, "D7 smaller than the original", [info.size, photo.length]);
ok(Math.max(info.tw, info.th) === 320 && info.tsize < 60000, "D7 with a 320 px thumbnail", info);
ok(file[7] === info.w && file[8] === info.h, "D7 the server knows its size", file);
await p.goto(BASE + "/transactions?id=" + made.id, { waitUntil: "networkidle" }); await p.waitForTimeout(800);
if (!(await p.$(".dx"))) { await p.click('#tx-list [data-id="' + made.id + '"]'); await p.waitForTimeout(600); }
await p.waitForSelector(".dx img[data-thumb]", { timeout: 4000 });
await p.waitForFunction(() => { const i = document.querySelector("img[data-thumb]"); return i && i.naturalWidth > 0; }, null, { timeout: 5000 }).catch(() => {});
ok(await p.$eval("img[data-thumb]", (i) => i.naturalWidth > 0), "D7 the thumbnail shows in the phone's detail page");
await p.tap(".dx-open"); await p.waitForSelector("#dx-view img", { timeout: 4000 });
await p.waitForFunction(() => document.querySelector("#dx-view img").naturalWidth > 0);
const vw = await p.$eval("#dx-view img", (i) => [i.naturalWidth, i.naturalHeight, i.getBoundingClientRect().width]);
ok(vw[0] === 2000 && vw[2] <= 390, "D7 the viewer shows the full 2,000 px photo, fitted to the phone", vw);
await p.screenshot({ path: process.env.SHOTS ? process.env.SHOTS + "/details-viewer-phone.png" : undefined }).catch(() => {});
await p.tap('.dx-vx'); await p.waitForTimeout(200);
ok((await p.$$("#dx-view")).length === 0, "D7 closing the viewer");
ok(p.errors.length === 0, "D7 no console errors on the phone", p.errors);
await p.done();

// D8 an entry with details becomes a split receipt, and then a repeating rule: its details go with it
const fresh = async (p, name) => {
  const day = new Date().toISOString().slice(0, 10);
  const t0 = (await api(p, "/transactions", "POST", { name, category: "Groceries", amount: "20.00", date: day })).j;
  await api(p, "/references", "POST", { target_kind: "transaction", target_id: t0.id, value: "KEEP-" + name.slice(-1) });
  await p.evaluate(async ([id, bytes]) => {
    const fd = new FormData(); fd.append("target_kind", "transaction"); fd.append("target_id", id); fd.append("file", new Blob([new Uint8Array(bytes)], { type: "application/pdf" }), "keep.pdf");
    await fetch("/api/attachments", { method: "POST", headers: { "X-Wally-Person": "1" }, body: fd });
  }, [t0.id, [...PDF]]);
  return t0;
};
const onEntry = async (p, id, what) => (await extras(p))[what].filter((x) => x[2] === id.replaceAll("-", "")).length;
p = await open("phone", "/transactions");
const sp = await fresh(p, "Split A");
await p.goto(BASE + "/transactions", { waitUntil: "networkidle" }); await p.waitForTimeout(500);
await p.evaluate(async (id) => { const m = await import("/js/add.js"), c = await import("/js/core.js"); m.openAdd({ tx: c.state.tx.find((x) => x.id === id) }); }, sp.id);
await p.waitForTimeout(500);
await p.click("#add-catrow"); await p.click("[data-psplit]"); await p.waitForTimeout(300);
await p.selectOption('[data-pc="0"]', "Groceries"); await p.selectOption('[data-pc="1"]', "Shopping");
await p.fill('[data-pa="0"]', "12"); await p.fill('[data-pa="1"]', "8"); await p.waitForTimeout(200);
await p.click("#add-go"); await p.waitForTimeout(1500);
const parts = (await api(p, "/transactions")).j.filter((t) => t.name === "Split A");
ok(parts.length === 2 && !parts.some((t) => t.id === sp.id), "D8 the entry became two parts", parts.length);
const firstPart = parts.find((t) => t.amount === "12.00" || Number(t.amount) === 12);
ok(!!firstPart && (await onEntry(p, firstPart.id, "refs")) === 1 && (await onEntry(p, firstPart.id, "files")) === 1, "D8 its reference and bill are on the first part");
ok((await onEntry(p, sp.id, "refs")) === 0 && (await onEntry(p, sp.id, "files")) === 0, "D8 and no longer on the old, deleted entry");
await p.click("#toast-undo"); await p.waitForTimeout(1200);
ok((await onEntry(p, sp.id, "refs")) === 1 && (await onEntry(p, sp.id, "files")) === 1, "D8 Undo gives them back to the original entry");
await p.done();

p = await open("phone", "/transactions");
const rp = await fresh(p, "Repeat B");
await p.goto(BASE + "/transactions", { waitUntil: "networkidle" }); await p.waitForTimeout(500);
await p.evaluate(async (id) => { const m = await import("/js/add.js"), c = await import("/js/core.js"); m.openAdd({ tx: c.state.tx.find((x) => x.id === id) }); }, rp.id);
await p.waitForTimeout(500);
await p.click("#add-reprow"); await p.click('[data-pfq="monthly"]'); await p.click('#add-form section:not([hidden]) .w-aback'); await p.waitForTimeout(200);
await p.click("#add-go"); await p.waitForTimeout(1500);
const rule = (await api(p, "/recurring")).j.find((r) => r.name === "Repeat B");
const charge = (await api(p, "/transactions")).j.find((t) => t.recurringID === (rule && rule.id));
ok(!!charge && (await onEntry(p, charge.id, "refs")) === 1 && (await onEntry(p, charge.id, "files")) === 1, "D8 turned into a repeating rule: its details are on the charge of that day");
await p.click("#toast-undo"); await p.waitForTimeout(1200);
ok((await onEntry(p, rp.id, "refs")) === 1 && (await onEntry(p, rp.id, "files")) === 1, "D8 Undo gives them back to the original entry");
await p.done();

// D8 bills staged for an entry that is then made repeating: said plainly, not as if Wally were offline
p = await open("phone", "/transactions");
await p.click(".w-tabadd"); await p.waitForTimeout(500);
await p.click("#add-amt"); await p.keyboard.type("9.00"); await p.fill("#add-name", "Rent B"); await p.waitForTimeout(200);
await p.click("#add-catrow"); await p.click('[data-pcat="Shopping"]'); await p.waitForTimeout(300);
await (await p.$("#add-bill-in")).setInputFiles({ name: "r.pdf", mimeType: "application/pdf", buffer: PDF });
await p.waitForSelector("#add-bills .w-chip", { timeout: 5000 });
await p.click("#add-reprow"); await p.click('[data-pfq="monthly"]'); await p.click('#add-form section:not([hidden]) .w-aback'); await p.waitForTimeout(200);
await p.click("#add-go"); await p.waitForTimeout(1500);
const said = await txt(p, "#toast");
ok(/repeating entry can’t have any/.test(said) && !/can’t be reached/.test(said), "D8 bills on a repeating entry: the toast says they weren’t added, not that Wally is offline", said);
await p.done();

// D9 uploads that fail: a refusal is not offered again, a network or server error is
p = await open("desktop", "/transactions?id=" + dashed(withPng[2]));
await p.waitForSelector(".dx");
const seenTry = () => p.$$eval("#dlg button", (bs) => bs.some((b) => /Try again/.test(b.textContent)));
const big = Buffer.concat([PDF, Buffer.alloc(11 * 1024 * 1024)]);
await (await p.$("[data-dxpick]")).setInputFiles({ name: "huge.pdf", mimeType: "application/pdf", buffer: big });
await p.waitForSelector("#dlg:not([hidden]) .w-alg", { timeout: 15000 });
ok(/Some files weren’t attached/.test(await txt(p, "#dlg")) && !(await seenTry()), "D9 a file over 10 MB is refused with a reason and no Try again", await txt(p, "#dlg"));
await p.keyboard.press("Escape"); await p.waitForTimeout(300);
await (await p.$("[data-dxpick]")).setInputFiles({ name: "notes.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4 x") });
await p.waitForTimeout(800);
let calls = 0;
await p.route("**/api/attachments", (route) => { calls++; if (route.request().method() !== "POST") return route.continue(); return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "Wally is busy" }) }); });
await (await p.$("[data-dxpick]")).setInputFiles({ name: "later.pdf", mimeType: "application/pdf", buffer: PDF });
await p.waitForSelector("#dlg:not([hidden]) .w-alg", { timeout: 8000 });
ok(await seenTry(), "D9 a server error offers Try again", await txt(p, "#dlg"));
await p.unroute("**/api/attachments");
const nBefore = (await extras(p)).files.length;
await p.click("#dlg [data-dlg-ok]"); await p.waitForTimeout(1200);
ok((await extras(p)).files.length === nBefore + 1, "D9 Try again sends it, now that Wally answers");
await p.route("**/api/attachments", (route) => (route.request().method() === "POST" ? route.abort("failed") : route.continue()));
await (await p.$("[data-dxpick]")).setInputFiles({ name: "offline.pdf", mimeType: "application/pdf", buffer: PDF });
await p.waitForSelector("#dlg:not([hidden]) .w-alg", { timeout: 8000 });
ok(await seenTry(), "D9 a lost connection offers Try again", await txt(p, "#dlg"));
await p.unroute("**/api/attachments");
await p.done();

await browser.close();
console.log(fails ? fails + " failed" : "all passed");
process.exit(fails ? 1 : 0);
