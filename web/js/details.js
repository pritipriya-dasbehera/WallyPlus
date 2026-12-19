/* What hangs off an entry (a transaction or a transfer): its Wally code, references, bills and photos, and links to
   related entries. One block of markup, drawn into the transaction's panel and the transfer's sheet, and one set of
   delegated listeners for both. The data is state.details (GET /entries/extras): loaded with the ledger, read again
   when any of it changes. Nothing is kept for an encrypted household: enabled() is false and nothing is requested.

   Photos are shrunk here, in the browser, before they are sent: at most 2,000 px on the long side, JPEG, turned the
   right way up, plus a 320 px thumbnail. Drawing the photo again also drops what is hidden in it, such as where it was
   taken. A PDF is sent as it is. The server accepts JPEG, PNG, WebP and PDF, up to 10 MB, 20 for an entry. */
import { state, t, esc, f, dlab, fold, icon, GET, POST, DEL, vaultOn, toCents, loadDetails } from "./core.js";
import { toast, errorToast, openDialog, closeDialog, dialogOpen, holdPage } from "./ui.js";
import { refresh, navigate } from "./shell.js";
import * as A from "./accounts.js";

export const enabled = () => !vaultOn();
/* AI help is set up and this person may use it: the two buttons that ask it about an entry (js/ai.js) */
const aiOn = () => enabled() && !!(state.status && state.status.ai);
const nid = (id) => String(id).replace(/-/g, "");
export const code = (id) => "W-" + nid(id).slice(0, 8).toUpperCase();
const key = (kind, id) => kind + ":" + nid(id);
/* What references are matched on: upper case, letters and digits only */
const normRef = (s) => String(s || "").toUpperCase().replace(/[^\p{L}\p{N}]/gu, "");

/* ---------- reading state.details, by entry ---------- */
let seen = null, idx = null;
function index() {
  const d = state.details;
  if (idx && seen === d) return idx;
  seen = d;
  idx = { refs: new Map(), files: new Map(), links: new Map(), byNorm: new Map(), fileById: new Map() };
  const push = (m, k, v) => { if (!m.has(k)) m.set(k, []); m.get(k).push(v); };
  for (const [id, kind, entry, value, label] of d.refs) {
    const r = { id, kind, entry, value, label, norm: normRef(value) };
    push(idx.refs, key(kind, entry), r);
    push(idx.byNorm, r.norm, r);
  }
  for (const [id, kind, entry, filename, mime, size, thumb, width, height] of d.files) {
    const a = { id, kind, entry, filename, mime, size, thumb, width, height };
    push(idx.files, key(kind, entry), a);
    idx.fileById.set(id, a);
  }
  for (const [id, ak, ae, bk, be, note] of d.links) {
    push(idx.links, key(ak, ae), { id, kind: bk, entry: be, note });
    push(idx.links, key(bk, be), { id, kind: ak, entry: ae, note });
  }
  return idx;
}
export const refsOf = (kind, id) => (enabled() ? index().refs.get(key(kind, id)) || [] : []);
export const filesOf = (kind, id) => (enabled() ? index().files.get(key(kind, id)) || [] : []);
export const hasFiles = (kind, id) => enabled() && index().files.has(key(kind, id));
const fileById = (id) => index().fileById.get(id) || null;
/* Links of an entry that point at an entry that is still there */
const linksOf = (kind, id) => (enabled() ? (index().links.get(key(kind, id)) || []).filter((l) => entryOf(l.kind, l.entry)) : []);
/* Words an entry is found by besides its own fields: the Wally code and every reference as written and as matched */
export function searchText(kind, id) {
  return code(id) + " " + refsOf(kind, id).map((r) => r.value + " " + r.norm).join(" ");
}

/* ---------- one entry, in either table, as the link search needs it ---------- */
const asTransfer = (m) => { const s = A.transferSides(m); return { kind: "transfer", id: m.id, title: s.from + " → " + s.to, date: m.date, cents: toCents(Number(m.amount)), sub: m.note || "", note: m.note || "", transfer: m }; };
const asTx = (x) => ({ kind: "transaction", id: nid(x.id), title: x.n || x.c, date: x.d, cents: x.paidc, sub: x.c, note: x.note || "", x });
/* Where each entry is, by id: one pass over the ledger, then a lookup. It is checked on every use, so an entry
   that was replaced or moved is found again rather than read stale. */
let txAt = null, txOf = null, txN = -1, tfAt = null, tfOf = null, tfN = -1;
function at(list, map, listSeen, nSeen, id, pick) {
  if (!map || listSeen !== list || nSeen !== list.length) { map = new Map(); list.forEach((x, i) => map.set(pick(x), i)); listSeen = list; nSeen = list.length; }
  let i = map.get(id);
  if (i !== undefined && !(list[i] && pick(list[i]) === id)) {
    map = new Map(); list.forEach((x, j) => map.set(pick(x), j)); i = map.get(id);
  }
  return { map, listSeen, nSeen, hit: i === undefined ? null : list[i] };
}
export function entryOf(kind, id) {
  id = nid(id);
  if (kind === "transfer") {
    const r = at(state.transfers, tfAt, tfOf, tfN, id, (x) => x.id);
    tfAt = r.map; tfOf = r.listSeen; tfN = r.nSeen;
    return r.hit ? asTransfer(r.hit) : null;
  }
  const r = at(state.tx, txAt, txOf, txN, id, (x) => nid(x.id));
  txAt = r.map; txOf = r.listSeen; txN = r.nSeen;
  return r.hit ? asTx(r.hit) : null;
}

/* ---------- loading ---------- */
export async function reload() {
  if (!enabled()) return;
  await loadDetails();
}
async function changed() {
  try { await reload(); } catch (e) { errorToast(e); return; }
  // A block in a sheet is not drawn again by the page: do it here
  document.querySelectorAll(".dx").forEach(redraw);
  refresh({ details: true });
}

/* ---------- the block ---------- */
let findTimer = 0;
let findFor = "";   // the entry whose link search is open
const fileName = (a) => esc(a.filename || t("Bill"));
function thumbHtml(a) {
  const pdf = a.mime === "application/pdf";
  return '<span class="dx-th" data-dxfile="' + esc(a.id) + '"><button type="button" class="dx-open" data-dx="view" data-dxid="' + esc(a.id) + '" aria-label="' + esc(t("Open {file}", { file: a.filename || t("Bill") })) + '">' +
    (pdf || !a.thumb ? '<span class="dx-doc">' + icon("l-file-text") + "<small>" + fileName(a) + "</small></span>" : '<img data-thumb="' + esc(a.id) + '" alt="' + esc(a.filename || "") + '" width="72" height="72">') + "</button>" +
    '<button type="button" class="dx-x" data-dx="filedel" data-dxid="' + esc(a.id) + '" aria-label="' + esc(t("Remove {file}", { file: a.filename || t("Bill") })) + '">' + icon("x") + "</button></span>";
}
/* kind: "transaction" or "transfer". Empty for an encrypted household, which keeps none of this. */
export function block(kind, id) {
  if (!enabled() || !id) return "";
  const refs = refsOf(kind, id), files = filesOf(kind, id), links = linksOf(kind, id);
  const k = key(kind, id), finding = findFor === k;
  const also = (r) => (index().byNorm.get(r.norm) || []).filter((o) => key(o.kind, o.entry) !== k && entryOf(o.kind, o.entry));
  const refRows = refs.map((r) => {
    const others = also(r);
    return '<li class="dx-ref"><span class="dx-v">' + esc(r.value) + "</span>" + (r.label ? '<span class="dx-l">' + esc(r.label) + "</span>" : "") +
      '<button type="button" class="dx-x" data-dx="refdel" data-dxid="' + esc(r.id) + '" aria-label="' + esc(t("Remove reference {reference}", { reference: r.value })) + '">' + icon("x") + "</button>" +
      (others.length ? '<span class="dx-also">' + esc(t("Another entry has this reference too.")) + ' <button type="button" class="w-link" data-dx="open" data-dxkind="' + esc(others[0].kind) + '" data-dxentry="' + esc(others[0].entry) + '">' + esc(t("Open it")) + "</button></span>" : "") + "</li>";
  }).join("");
  const linkRows = links.map((l) => {
    const e = entryOf(l.kind, l.entry);
    return '<li class="dx-lk"><button type="button" class="dx-lkb" data-dx="open" data-dxkind="' + esc(e.kind) + '" data-dxentry="' + esc(e.id) + '"><b>' + esc(e.title) + "</b><span>" + esc(dlab(e.date)) + " · " + f(e.cents / 100) + (l.note ? " · " + esc(l.note) : "") + "</span></button>" +
      '<button type="button" class="dx-x" data-dx="unlink" data-dxid="' + esc(l.id) + '" aria-label="' + esc(t("Unlink {name}", { name: e.title })) + '">' + icon("x") + "</button></li>";
  }).join("");
  return '<section class="dx" data-dxkind="' + esc(kind) + '" data-dxentry="' + esc(nid(id)) + '">' +
    '<div class="dx-code"><span>' + esc(t("Wally code")) + "</span><b>" + esc(code(id)) + "</b></div>" +
    (aiOn() ? '<div class="dx-sec"><button type="button" class="w-btn ghost dx-linkb" data-dx="ai-details">' + icon("l-sparkles") + "<span>" + esc(t("Suggest details")) + "</span></button></div>" : "") +
    '<div class="dx-sec"><h6 class="w-eyebrow">' + esc(t("References")) + "</h6>" + (refRows ? '<ul class="dx-list">' + refRows + "</ul>" : "") +
      '<div class="dx-add"><input data-dxin="ref" autocomplete="off" placeholder="' + esc(t("Reference")) + '" aria-label="' + esc(t("Reference")) + '" maxlength="80">' +
      '<input data-dxin="label" autocomplete="off" placeholder="' + esc(t("Kind, like UPI (optional)")) + '" aria-label="' + esc(t("Kind, like UPI (optional)")) + '" maxlength="30">' +
      '<button type="button" class="w-btn ghost" data-dx="refadd">' + esc(t("Add")) + "</button></div></div>" +
    '<div class="dx-sec dx-drop"><h6 class="w-eyebrow">' + esc(t("Bills and photos")) + "</h6>" + (files.length ? '<div class="dx-files">' + files.map(thumbHtml).join("") + "</div>" : "") +
      '<button type="button" class="w-btn ghost dx-bill" data-dx="bill">' + icon("l-paperclip") + "<span>" + esc(t("Add bill")) + '</span></button>' +
      '<input type="file" class="vh" data-dxpick accept="image/*,application/pdf" multiple tabindex="-1" aria-hidden="true"></div>' +
    '<div class="dx-sec"><h6 class="w-eyebrow">' + esc(t("Related entries")) + "</h6>" + (linkRows ? '<ul class="dx-list">' + linkRows + "</ul>" : "") +
      '<button type="button" class="w-btn ghost dx-linkb" data-dx="find">' + icon("l-link") + "<span>" + esc(t("Link an entry")) + "</span></button>" +
      (aiOn() ? '<button type="button" class="w-btn ghost dx-linkb" data-dx="ai-related">' + icon("l-sparkles") + "<span>" + esc(t("Find related")) + "</span></button>" : "") +
      (finding ? '<div class="dx-find"><input data-dxin="find" autocomplete="off" placeholder="' + esc(t("Search by name, amount, date or reference")) + '" aria-label="' + esc(t("Search by name, amount, date or reference")) + '">' +
        '<div class="dx-found" data-dxfound>' + foundHtml(kind, id, "") + "</div></div>" : "") + "</div>" +
    "</section>";
}

/* ---------- the link search: the same amount and nearby days first ---------- */
const days = (a, b) => Math.abs(Math.round((Date.parse(a + "T12:00:00Z") - Date.parse(b + "T12:00:00Z")) / 864e5));
/* What the search looks through is built once, when it is opened (every entry and the words it is found by), and
   kept until the ledger or the details change: typing only filters it */
let pool = null;
function poolFor(kind, id) {
  const k = key(kind, id);
  if (pool && pool.k === k && pool.tx === state.tx && pool.n === state.tx.length && pool.tf === state.transfers && pool.tn === state.transfers.length && pool.d === state.details) return pool.list;
  const list = [];
  const add = (e) => {
    const amount = (e.cents / 100).toFixed(2);
    list.push({ e, key: key(e.kind, e.id), hay: fold([e.title, e.sub, e.note, e.date, dlab(e.date), amount, amount.replace(".", ","), searchText(e.kind, e.id)].join(" ")) });
  };
  for (const x of state.tx) add(asTx(x));
  for (const m of state.transfers) add(asTransfer(m));
  pool = { k, tx: state.tx, n: state.tx.length, tf: state.transfers, tn: state.transfers.length, d: state.details, list };
  return list;
}
function candidates(kind, id, q) {
  const me = entryOf(kind, id);
  if (!me) return [];
  const taken = new Set(linksOf(kind, id).map((l) => key(l.kind, l.entry)));
  const words = fold(q).split(/\s+/).filter(Boolean);
  const mine = key(kind, id), out = [];
  for (const { e, key: ek, hay } of poolFor(kind, id)) {
    if (ek === mine || taken.has(ek)) continue;
    const near = days(e.date, me.date), same = e.cents === me.cents;
    if (words.length) {
      if (!words.every((w) => hay.includes(w))) continue;
    } else if (!(same && near <= 60) && near > 14) continue;
    out.push({ e, score: (same ? 1000 : 0) - Math.min(near, 999) });
  }
  out.sort((a, b) => b.score - a.score || (a.e.date < b.e.date ? 1 : -1));
  return out.slice(0, 8).map((o) => o.e);
}
function foundHtml(kind, id, q) {
  const list = candidates(kind, id, q);
  if (!list.length) return '<p class="dx-none">' + esc(t("Nothing matches.")) + "</p>";
  return (q.trim() ? "" : '<p class="dx-none">' + esc(t("The same amount and nearby days come first.")) + "</p>") +
    list.map((e) => '<button type="button" class="dx-pick" data-dx="link" data-dxkind="' + esc(e.kind) + '" data-dxentry="' + esc(e.id) + '"><b>' + esc(e.title) + "</b><span>" + esc(dlab(e.date)) + " · " + f(e.cents / 100) + "</span></button>").join("");
}

/* ---------- photos: shrunk here ---------- */
const MAX_SIDE = 2000, THUMB_SIDE = 320;
/* The size a photo will have once turned the right way up, from its first bytes (JPEG and PNG), or null. Read so a
   very large photo can be made smaller while it is opened, instead of being held whole in memory first. */
async function peek(file) {
  try {
    const v = new DataView(await file.slice(0, 131072).arrayBuffer());
    if (v.getUint32(0) === 0x89504e47) return { w: v.getUint32(16), h: v.getUint32(20) };
    if (v.getUint16(0) !== 0xffd8) return null;
    let i = 2, turn = 1, size = null;
    while (i + 9 < v.byteLength && v.getUint8(i) === 0xff) {
      const m = v.getUint8(i + 1), len = v.getUint16(i + 2);
      if (m === 0xe1 && v.getUint32(i + 4) === 0x45786966) {
        const t0 = i + 10, le = v.getUint16(t0) === 0x4949, at0 = t0 + v.getUint32(t0 + 4, le), n = v.getUint16(at0, le);
        for (let k = 0; k < n; k++) if (v.getUint16(at0 + 2 + k * 12, le) === 0x0112) turn = v.getUint16(at0 + 2 + k * 12 + 8, le);
      }
      if (m >= 0xc0 && m <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(m)) { size = { h: v.getUint16(i + 5), w: v.getUint16(i + 7) }; break; }
      i += 2 + len;
    }
    return size ? (turn >= 5 && turn <= 8 ? { w: size.h, h: size.w } : size) : null;
  } catch (e) { return null; }
}
async function decode(file) {
  const dims = await peek(file);
  if (dims && Math.max(dims.w, dims.h) > MAX_SIDE) {
    const s = MAX_SIDE / Math.max(dims.w, dims.h);
    // Made smaller while it is opened, where the browser can
    try { return await createImageBitmap(file, { imageOrientation: "from-image", resizeWidth: Math.max(1, Math.round(dims.w * s)), resizeHeight: Math.max(1, Math.round(dims.h * s)), resizeQuality: "high" }); } catch (e) { /* not supported: the plain way */ }
  }
  try { return await createImageBitmap(file, { imageOrientation: "from-image" }); } catch (e) { /* an older browser, or a format it can't read: try the plain way */ }
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
    return img;
  } finally { URL.revokeObjectURL(url); }
}
function jpeg(source, w, h, side, quality) {
  const scale = Math.min(1, side / Math.max(w, h)), cw = Math.max(1, Math.round(w * scale)), ch = Math.max(1, Math.round(h * scale));
  const canvas = document.createElement("canvas");
  canvas.width = cw; canvas.height = ch;
  const g = canvas.getContext("2d");
  // Under a transparent PNG: white, not black
  g.fillStyle = "#fff"; g.fillRect(0, 0, cw, ch);
  g.drawImage(source, 0, 0, cw, ch);
  return new Promise((res, rej) => canvas.toBlob((b) => (b ? res(b) : rej(new Error("no image"))), "image/jpeg", quality));
}
/* {blob, thumb, name, mime}; a PDF goes as it is. Throws a message for something Wally can't take. */
export async function prepare(file) {
  const isPdf = file.type === "application/pdf" || /\.pdf$/i.test(file.name);
  if (isPdf) return { blob: file, thumb: null, name: file.name || "bill.pdf", mime: "application/pdf" };
  if (!file.type.startsWith("image/") && !/\.(jpe?g|png|webp|heic|heif)$/i.test(file.name)) throw new Error(t("Only photos and PDF files can be attached."));
  let bmp;
  try { bmp = await decode(file); } catch (e) { throw new Error(t("This browser can’t open this photo. Try a JPEG.")); }
  const w = bmp.width || bmp.naturalWidth, h = bmp.height || bmp.naturalHeight;
  const blob = await jpeg(bmp, w, h, MAX_SIDE, 0.82), thumb = await jpeg(bmp, w, h, THUMB_SIDE, 0.7);
  if (bmp.close) bmp.close();
  const base = (file.name || "photo").replace(/\.[^.]+$/, "") || "photo";
  return { blob, thumb, name: base + ".jpg", mime: "image/jpeg" };
}
/* Several files, in order. The ones that can't be read are reported, the rest go on. */
export async function prepareAll(files) {
  const out = [];
  for (const file of files) {
    try { out.push(await prepare(file)); } catch (e) { errorToast(e); }
  }
  return out;
}
function send(item, kind, id) {
  const fd = new FormData();
  fd.append("target_kind", kind);
  fd.append("target_id", nid(id));
  fd.append("file", item.blob, item.name);
  if (item.thumb) fd.append("thumb", item.thumb, "thumb.jpg");
  return POST("/attachments", fd);
}
/* Upload prepared files to a saved entry. What fails is offered again: the entry stays as it is. */
export async function uploadAll(items, kind, id) {
  const failed = [], refused = [];
  let done = 0, why = "", whyNot = "";
  for (const item of items) {
    try { await send(item, kind, id); done++; } catch (e) {
      // Trying again helps with a connection or a server that was busy, not with a file that is too big or not accepted
      if (e.status === 0 || e.status >= 500) { failed.push(item); why = e.message; } else { refused.push(item); whyNot = e.message; }
    }
  }
  if (done) await changed();
  if (failed.length) {
    openDialog({
      title: esc(t("Some files weren’t attached")), kind: "alert", ok: t("Try again"), cancel: t("Not now"),
      body: "<p>" + esc(t("The entry is saved. {reason}", { reason: why })) + "</p>" + (refused.length ? "<p>" + esc(t("{file}: {reason}", { file: refused[0].name, reason: whyNot })) + "</p>" : ""),
      onOk: () => { uploadAll(failed, kind, id); },
    });
  } else if (refused.length) {
    openDialog({
      title: esc(t("Some files weren’t attached")), kind: "alert", ok: t("Close"), noCancel: true,
      body: "<p>" + esc(t("The entry is saved. {reason}", { reason: whyNot })) + "</p>" + (refused.length > 1 ? "<p>" + esc(t("{file}: {reason}", { file: refused[refused.length - 1].name, reason: whyNot })) + "</p>" : ""),
    });
  } else if (done) toast(t("Added to this entry"));
  return !failed.length && !refused.length;
}
async function addFiles(files, kind, id) {
  const items = await prepareAll([...files]);
  if (items.length) await uploadAll(items, kind, id);
}

/* ---------- an entry made again under a new id ---------- */
/* Move what hangs off transactions that are being replaced to the one that replaces them. Returns a function that
   moves exactly that back (for Undo), or null when there was nothing to move. A failure is shown, not thrown: the
   save itself goes on. */
export async function carry(oldIds, newId) {
  if (!enabled() || !oldIds.length) return null;
  try {
    const r = await POST("/entries/move", { from_ids: oldIds.map(nid), to: nid(newId) });
    const m = r.moved;
    if (!m.references.length && !m.attachments.length && !m.links.length) return null;
    await changed();
    return async () => {
      await POST("/entries/move", { from_ids: [nid(newId)], to: nid(oldIds[0]), only: m });
      await changed();
    };
  } catch (e) { errorToast(e); return null; }
}
/* Does a transaction have anything that would be lost when it is replaced? */
export const hasDetails = (id) => enabled() && (refsOf("transaction", id).length > 0 || filesOf("transaction", id).length > 0 || (index().links.get(key("transaction", id)) || []).length > 0);

/* ---------- the files themselves ---------- */
async function blob(path) {
  const headers = {};
  const who = localStorage.getItem("wally.person");
  if (who && state.status && !state.status.signin) headers["X-Wally-Person"] = who;
  const r = await fetch("/api" + path, { headers, credentials: "same-origin" });
  if (!r.ok) throw new Error(t("This file can’t be opened."));
  return r.blob();
}
const thumbs = new Map();   // id → object URL, kept: thumbnails are small
async function hydrate(img) {
  const id = img.dataset.thumb;
  if (!id || img.dataset.state) return;
  img.dataset.state = "loading";
  try {
    if (!thumbs.has(id)) thumbs.set(id, URL.createObjectURL(await blob("/attachments/" + id + "/thumb")));
    img.src = thumbs.get(id);
    img.dataset.state = "done";
  } catch (e) { img.dataset.state = "failed"; }
}
new MutationObserver(() => document.querySelectorAll("img[data-thumb]:not([data-state])").forEach(hydrate)).observe(document.documentElement, { childList: true, subtree: true });

function saveAs(name, b) {
  const url = URL.createObjectURL(b), a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
let viewing = null;
async function view(id) {
  const a = fileById(id);
  if (!a) return;
  let b;
  try { b = await blob("/attachments/" + id); } catch (e) { errorToast(e); return; }
  if (a.mime === "application/pdf") { saveAs(a.filename || "bill.pdf", b); return; }
  closeViewer();
  const url = URL.createObjectURL(b), back = document.activeElement;
  const el = document.createElement("div");
  el.className = "dx-view"; el.id = "dx-view"; el.tabIndex = -1;
  el.setAttribute("role", "dialog"); el.setAttribute("aria-modal", "true"); el.setAttribute("aria-label", a.filename || t("Bill"));
  el.innerHTML = '<img src="' + url + '" alt="' + esc(a.filename || "") + '"><div class="dx-vbar"><span>' + esc(a.filename || "") + "</span>" +
    '<button type="button" class="w-btn ghost" data-dx="vsave">' + esc(t("Download")) + '</button><button type="button" class="w-btn ghost danger" data-dx="vdel" data-dxid="' + esc(id) + '">' + esc(t("Delete")) + "</button></div>" +
    '<button type="button" class="dx-vx" data-dx="vclose" aria-label="' + esc(t("Close")) + '">' + icon("x") + "</button>";
  document.body.appendChild(el);
  holdPage("dx", true);
  viewing = { el, url, back, file: a, b };
  el.focus();
}
function closeViewer() {
  if (!viewing) return;
  const { el, url, back } = viewing;
  viewing = null;
  el.remove();
  URL.revokeObjectURL(url);
  holdPage("dx", false);
  if (back && document.contains(back)) back.focus({ preventScroll: true });
}
async function removeFile(id) {
  const a = fileById(id);
  try { await DEL("/attachments/" + id); } catch (e) { errorToast(e); return; }
  closeViewer();
  await changed();
  toast(t("Removed {file}", { file: (a && a.filename) || t("Bill") }), async () => { await POST("/attachments/" + id + "/restore"); await changed(); });
}

/* ---------- one change at a time ---------- */
async function addReference(box) {
  const value = box.querySelector('[data-dxin="ref"]'), label = box.querySelector('[data-dxin="label"]');
  if (!value.value.trim()) { value.focus(); return; }
  try {
    const made = await POST("/references", { target_kind: box.dataset.dxkind, target_id: box.dataset.dxentry, value: value.value, label: label.value });
    await changed();
    if (made.also.length) toast(t("Another entry has this reference too."));
    const again = document.querySelector('.dx[data-dxentry="' + box.dataset.dxentry + '"] [data-dxin="ref"]');
    if (again) again.focus();
  } catch (e) { errorToast(e); }
}
async function removeReference(id) {
  const r = (state.details.refs || []).find((x) => x[0] === id);
  try { await DEL("/references/" + id); } catch (e) { errorToast(e); return; }
  await changed();
  if (r) toast(t("Reference removed"), async () => { await POST("/references", { target_kind: r[1], target_id: r[2], value: r[3], label: r[4] }); await changed(); });
}
async function link(box, kind, entry) {
  try {
    await POST("/links", { a_kind: box.dataset.dxkind, a_id: box.dataset.dxentry, b_kind: kind, b_id: entry });
    findFor = "";
    await changed();
    toast(t("Linked"));
  } catch (e) { errorToast(e); }
}
async function unlink(id) {
  const l = (state.details.links || []).find((x) => x[0] === id);
  try { await DEL("/links/" + id); } catch (e) { errorToast(e); return; }
  await changed();
  if (l) toast(t("Link removed"), async () => { await POST("/links", { a_kind: l[1], a_id: l[2], b_kind: l[3], b_id: l[4], note: l[5] }); await changed(); });
}

/* Open the entry at the other end of a link or a shared reference. A transaction is opened by the page; a transfer opens its sheet. */
async function open(kind, entry) {
  closeViewer();
  if (kind === "transfer") {
    const m = state.transfers.find((x) => x.id === entry);
    if (!m) return;
    if (dialogOpen()) closeDialog();
    const { openTransfer } = await import("./transfer.js");
    openTransfer({ transfer: m });
    return;
  }
  const x = state.tx.find((y) => nid(y.id) === entry);
  if (!x) return;
  if (dialogOpen()) closeDialog();
  navigate("/transactions?id=" + encodeURIComponent(x.id));
}

/* ---------- a text area that grows while typing (notes) ---------- */
export function grow(el) {
  if (!el) return;
  el.style.height = "auto";
  el.style.height = el.scrollHeight + "px";
}
document.addEventListener("input", (ev) => { if (ev.target.matches && ev.target.matches("textarea[data-grow]")) grow(ev.target); });
new MutationObserver((list) => list.forEach((m) => m.addedNodes.forEach((n) => {
  if (n.nodeType === 1) (n.matches("textarea[data-grow]") ? [n] : [...n.querySelectorAll("textarea[data-grow]")]).forEach(grow);
}))).observe(document.documentElement, { childList: true, subtree: true });

/* ---------- listeners, once, for every place the block is drawn ---------- */
let stager = null;
/* The add sheet takes files for an entry that is not saved yet: it holds them and sends them after saving */
export function stageTo(fn) { stager = fn; }
function filesOfEvent(ev) { const l = ev.clipboardData || ev.dataTransfer; return l && l.files ? [...l.files].filter((x) => x.type.startsWith("image/") || x.type === "application/pdf" || /\.(pdf|jpe?g|png|webp|heic|heif)$/i.test(x.name)) : []; }
document.addEventListener("click", (ev) => {
  const a = ev.target.closest && ev.target.closest("[data-dx]");
  if (!a || a.disabled) return;
  const box = a.closest(".dx"), what = a.dataset.dx;
  if (what === "bill") { const pick = box.querySelector("[data-dxpick]"); pick.value = ""; pick.click(); }
  else if (what === "refadd") addReference(box);
  else if (what === "refdel") removeReference(a.dataset.dxid);
  else if (what === "view") view(a.dataset.dxid);
  else if (what === "filedel" || what === "vdel") removeFile(a.dataset.dxid);
  else if (what === "vclose") closeViewer();
  else if (what === "vsave" && viewing) saveAs(viewing.file.filename || "bill.jpg", viewing.b);
  else if (what === "find") {
    const k = key(box.dataset.dxkind, box.dataset.dxentry);
    findFor = findFor === k ? "" : k;
    redraw(box);
    const input = box.querySelector('[data-dxin="find"]');
    if (input) input.focus();
  } else if (what === "link") link(box, a.dataset.dxkind, a.dataset.dxentry);
  else if (what === "unlink") unlink(a.dataset.dxid);
  else if (what === "open") open(a.dataset.dxkind, a.dataset.dxentry);
  else if (what === "ai-details" || what === "ai-related") import("./ai.js").then((AI) => AI.suggestDialog(box.dataset.dxkind, box.dataset.dxentry, what === "ai-related" ? "related" : "details"));
});
/* Draw one block again in place (the link search opening or closing) */
function redraw(box) {
  const tmp = document.createElement("div");
  tmp.innerHTML = block(box.dataset.dxkind, box.dataset.dxentry);
  box.replaceWith(tmp.firstElementChild);
}
document.addEventListener("change", (ev) => {
  const pick = ev.target.closest && ev.target.closest("[data-dxpick]");
  if (!pick) return;
  const box = pick.closest(".dx"), files = [...pick.files];
  pick.value = "";
  if (files.length) addFiles(files, box.dataset.dxkind, box.dataset.dxentry);
});
document.addEventListener("input", (ev) => {
  const input = ev.target.closest && ev.target.closest('[data-dxin="find"]');
  if (!input) return;
  const box = input.closest(".dx");
  // Not on every key: a big ledger is searched once the typing pauses
  clearTimeout(findTimer);
  findTimer = setTimeout(() => {
    const out = box.querySelector("[data-dxfound]");
    if (out && document.contains(out)) { out.innerHTML = foundHtml(box.dataset.dxkind, box.dataset.dxentry, input.value); out.dataset.q = input.value; }
  }, 150);
});
// Before a dialog's own Enter (which would save the transfer behind it) and the page's keys
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && viewing) { ev.stopPropagation(); ev.preventDefault(); closeViewer(); return; }
  const input = ev.target.closest && ev.target.closest(".dx [data-dxin]");
  if (!input) return;
  if (ev.key === "Enter") { ev.stopPropagation(); ev.preventDefault(); if (input.dataset.dxin !== "find") addReference(input.closest(".dx")); }
  else if (ev.key === "Escape" && input.dataset.dxin === "find") { ev.stopPropagation(); findFor = ""; redraw(input.closest(".dx")); }
}, true);
document.addEventListener("dragover", (ev) => {
  if (!ev.dataTransfer || ![...ev.dataTransfer.types].includes("Files")) return;
  const drop = ev.target.closest && ev.target.closest(".dx-drop, #add-form");
  if (drop && (drop.closest(".dx") || stager)) { ev.preventDefault(); drop.classList.add("over"); }
});
document.addEventListener("dragleave", (ev) => { const d = ev.target.closest && ev.target.closest(".dx-drop, #add-form"); if (d) d.classList.remove("over"); });
document.addEventListener("drop", (ev) => {
  const drop = ev.target.closest && ev.target.closest(".dx-drop, #add-form");
  if (!drop) return;
  drop.classList.remove("over");
  const files = filesOfEvent(ev), box = drop.closest(".dx");
  if (!files.length) return;
  if (box) { ev.preventDefault(); addFiles(files, box.dataset.dxkind, box.dataset.dxentry); }
  else if (stager) { ev.preventDefault(); stager(files); }
});
/* A photo pasted on a PC goes to the open add sheet, or to the entry whose details are open */
document.addEventListener("paste", (ev) => {
  const files = filesOfEvent(ev);
  if (!files.length) return;
  const box = document.querySelector(".dx");
  if (stager) { ev.preventDefault(); stager(files); }
  else if (box && enabled()) { ev.preventDefault(); addFiles(files, box.dataset.dxkind, box.dataset.dxentry); }
});
