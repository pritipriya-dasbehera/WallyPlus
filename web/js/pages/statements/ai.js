/* The AI part of one statement's scratch pad: the "Fill in with AI" bar, the marks on rows AI filled in, and keeping or undoing them.
   AI fills in directly, with marks; the person still checks every row and presses Add. A value the person typed is never touched. */
import { t, tn, esc, POST, icon } from "../../core.js";
import { toast, errorToast } from "../../ui.js";
import * as AI from "../../ai.js";

let ctx = null, job = null, alive = false;

/* ctx: {root(), id(), S(), selected(), reload(quiet), render()} given by the page */
export function init(c) {
  ctx = c; job = null; alive = true;
  AI.status().then((s) => {
    if (!alive || !s) return;
    ctx.render();
    if (s.job && s.job.state === "running" && s.job.statement_id === ctx.id()) watch();
  });
}
export function stop() { alive = false; ctx = null; job = null; }

const ready = () => AI.usable() && ctx && ctx.S() && ctx.S().status === "review";
export const isAi = (r) => Object.values(r.filled || {}).includes("ai");
export const mark = (r) => (isAi(r) ? '<span class="st-ai" title="' + esc(t("Filled in by AI. Check it.")) + '">' + icon("l-sparkles") + "<span>" + esc(t("AI")) + "</span></span>" : "");
export const addNote = (S) => (S.counts && S.counts.ai ? '<small class="st-ainote">' + esc(tn(S.counts.ai, "{n} row filled in by AI", "{n} rows filled in by AI")) + "</small>" : "");

export function bar() {
  if (!ready()) return "";
  const S = ctx.S(), n = ctx.selected().length, c = S.counts || {};
  if (job && job.state === "running") {
    return '<section class="ac-card st-aibar" role="status" aria-live="polite"><div><b>' + icon("l-sparkles") + esc(t("AI is filling in rows")) + "</b> · " + esc(t("{done} of {total}", { done: job.done, total: job.total })) +
      '</div><div class="st-qa"><button type="button" class="w-btn ghost" data-ai="cancel">' + esc(t("Cancel")) + "</button></div></section>";
  }
  return '<section class="ac-card st-aibar"><div><b>' + icon("l-sparkles") + esc(t("AI help")) + "</b><span class=\"st-muted\"> · " +
    esc(c.ai ? tn(c.ai, "{n} row filled in by AI. Check it, then add.", "{n} rows filled in by AI. Check them, then add.") : t("Fills in categories, names and notes for the rows that need attention. You check every row.")) + '</span></div>' +
    '<div class="st-qa"><button type="button" class="w-btn ghost" data-ai="fill">' + esc(n ? tn(n, "Fill in {n} selected row with AI", "Fill in {n} selected rows with AI") : t("Fill in with AI")) + "</button>" +
    (c.ai ? '<button type="button" class="w-btn ghost" data-ai="accept-all">' + esc(t("Keep all")) + '</button><button type="button" class="w-btn ghost" data-ai="undo-all">' + esc(t("Undo all AI values")) + "</button>" : "") +
    "</div></section>";
}

async function watch() {
  const end = await AI.follow((j) => {
    job = j;
    // Only the bar is drawn again while it works: a field being typed in is not disturbed. The rows come once it is over.
    const el = ctx && ctx.root() && ctx.root().querySelector(".st-aibar");
    if (el) el.outerHTML = bar();
  }, () => !alive);
  job = null;
  if (!alive || !end) return;
  await ctx.reload(true);
  AI.status(true);
  if (end.state === "failed") toast(AI.words(end.error && end.error.code) + " " + t("Rows already filled in stay."));
  else if (end.state === "cancelled") toast(t("Cancelled. Rows already filled in stay."));
  else if (end.filled) toast(tn(end.filled, "AI filled in {n} row. Check it, then add.", "AI filled in {n} rows. Check them, then add."), () => change("undo", null));
  else toast(t("AI had nothing to fill in."));
}

async function start() {
  try {
    if (!(await AI.ensureConsent())) return;
    const ids = ctx.selected();
    const out = await POST("/statements/" + ctx.id() + "/ai", ids.length ? { ids } : {});
    if (out.state === "none") { toast(t("AI had nothing to fill in.")); return; }
    job = out;
    ctx.render(true);
    watch();
  } catch (e) { errorToast({ message: AI.say(e) }); }
}

/* Keep or undo what AI filled in: for the rows named, or all of them */
export async function change(what, ids) {
  try {
    const out = await POST("/statements/" + ctx.id() + "/ai/" + what, ids ? { ids } : {});
    await ctx.reload(true);
    if (what === "undo") toast(tn(out.changed, "Took back {n} row.", "Took back {n} rows."));
  } catch (e) { errorToast({ message: AI.say(e) }); }
}

export function onClick(act) {
  if (!ctx) return;
  if (act === "fill") return start();
  if (act === "cancel") return AI.cancel().catch(() => {});
  if (act === "accept-all") return change("accept", null);
  if (act === "undo-all") return change("undo", null);
}

/* In a row's sheet: what AI filled in, with the choice to keep or undo it */
export function sheetNote(r) {
  if (!isAi(r)) return "";
  return '<p class="w-glf st-ai-note">' + icon("l-sparkles") + esc(t("AI filled in some of this row. Check it.")) + ' <button type="button" class="w-link" data-ai-row="accept">' + esc(t("Keep")) +
    '</button> <button type="button" class="w-link" data-ai-row="undo">' + esc(t("Undo")) + "</button></p>";
}
export function bindSheet(root, r, close) {
  root.addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-ai-row]");
    if (!b) return;
    close();
    await change(b.dataset.aiRow, [r.id]);
  });
}
