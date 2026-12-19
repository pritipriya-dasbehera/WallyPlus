/* Optional AI help. Off unless the server is set up for it (state.status.ai), and never for an encrypted household: enabled() is
   false then and nothing is asked of the server. There is no screen to type a key into: that is set on the server. AI fills in the
   scratch pad directly, with marks (js/pages/statements/ai.js); everywhere else it only suggests, and nothing changes until accepted. */
import { state, t, tn, esc, GET, POST, PUT, DEL, f, dlab, vaultOn, reloadAll } from "./core.js";
import { openDialog, closeDialog, dialogError, toast, errorToast } from "./ui.js";
import { refresh } from "./shell.js";
import * as D from "./details.js";

/* state.status.ai is true when AI is set up on the server, this household is not encrypted and this person may use it */
export const enabled = () => !vaultOn() && !!(state.status && state.status.ai);
let cache = null;
/* The server's answer about AI: provider, model, whether a key is set, who may use it, the job that is running */
export async function status(fresh) {
  if (!enabled()) return null;
  if (!cache || fresh) { try { cache = await GET("/ai/status"); } catch (e) { cache = null; } }
  return cache;
}
export const usable = () => enabled();

/* An error in words, never a stack. `code` is what went wrong (the server's message is English; these are translated) */
export function words(code) {
  return ({
    unavailable: t("The AI could not be reached. If you use Claude Code, check that the helper is running on the server."),
    auth: t("The AI service did not accept the request. Check its key, or sign Claude Code in again on the server."),
    rate_limit: t("A limit was reached: the service’s, your plan’s, or Wally’s daily limit. Try again later."),
    timeout: t("The AI did not answer in time."),
    bad_answer: t("The AI’s answer could not be used."),
    not_configured: t("AI is not set up completely. See Settings › AI."),
    busy: t("AI is working on something else. Wait for it, or cancel it."),
    not_allowed: t("You are not allowed to use AI here."),
    off: t("AI is off."),
  })[code] || t("The AI could not finish.");
}
export function say(e) {
  const d = e && e.detail;
  if (d && typeof d === "object" && d.code) return words(d.code);
  return (e && e.message) || t("Something went wrong.");
}

/* Before the first use: exactly what will be sent, made from invented rows, and where it goes. Resolves true when it is fine. */
export async function ensureConsent() {
  let p;
  try { p = await GET("/ai/preview"); } catch (e) { throw e; }
  if (p.consented) return true;
  return new Promise((resolve) => {
    let ok = false;
    const body = '<p class="w-glf">' + esc(t("Wally sends only the rows you ask about, with their numbers, ids and personal details hidden. This is an example of exactly what is sent, made from invented rows.")) + "</p>" +
      '<p><b>' + esc(t("It goes to")) + ":</b> " + esc(p.destination) + (p.model ? " (" + esc(p.model) + ")" : "") + "</p>" +
      '<pre class="ai-pre" tabindex="0">' + esc(p.prompt) + "</pre>" +
      '<p class="w-glf">' + esc(t("The same goes for a statement row with a friend, an account and the earlier entries that look alike. When you ask about one entry, the entries near it by date and amount are sent too, like this:")) + "</p>" +
      '<pre class="ai-pre" tabindex="0">' + esc(p.related_prompt) + "</pre>" +
      '<p class="w-glf">' + esc(t("The answer is checked before anything is filled in. Nothing is added until you press Add.")) + "</p>";
    openDialog({ title: esc(t("What will be sent")), body, ok: esc(t("Continue")), wide: true, onOk: async () => {
      try { await POST("/ai/consent"); ok = true; resolve(true); return true; } catch (e) { dialogError(say(e)); return false; }
    } });
    const w = document.getElementById("dlg");
    const done = new MutationObserver(() => { if (w.hidden) { done.disconnect(); if (!ok) resolve(false); } });
    done.observe(w, { attributes: true, attributeFilter: ["hidden"] });
  });
}

/* Wait for the running job, calling `tick(job)` about once a second. Resolves to the job when it is no longer running. */
export function follow(tick, stopped) {
  return new Promise((resolve) => {
    const step = async () => {
      if (stopped && stopped()) return resolve(null);
      let job = null;
      try { job = await GET("/ai/job"); } catch (e) { return setTimeout(step, 2000); }
      if (tick) tick(job);
      if (job.state === "running") setTimeout(step, 1000); else resolve(job);
    };
    step();
  });
}
export const cancel = () => POST("/ai/job/cancel");


/* ---------- suggestions for entries that exist: nothing changes until one is accepted, and Undo takes it back ---------- */
const FIELD = () => ({ category: t("Category"), name: t("Name"), note: t("Note") });
const nid = (id) => String(id).replace(/-/g, "");
function title(kind, id) { const e = D.entryOf(kind, id); return e ? e.title : ""; }
export function suggestionHtml(s, withEntry) {
  const stale = s.status === "stale";
  let what = "";
  if (s.changes.fields) what = Object.entries(s.changes.fields).map(([k, v]) => "<li><b>" + esc(FIELD()[k] || k) + ":</b> " + esc(v) + "</li>").join("");
  else if (s.changes.link) {
    const e = D.entryOf(s.changes.link.kind, s.changes.link.id);
    what = "<li>" + esc(t("Link to")) + " <b>" + esc(e ? e.title : "—") + "</b>" + (e ? " · " + esc(dlab(e.date)) + " · " + esc(f(e.cents / 100)) : "") + "</li>";
  }
  return '<div class="ai-sug' + (stale ? " stale" : "") + '" data-sug="' + esc(s.id) + '">' + (withEntry ? "<b>" + esc(title(s.target_kind, s.target_id) || "—") + "</b>" : "") +
    "<ul>" + what + "</ul>" + (s.reason ? '<small class="st-muted">' + esc(s.reason) + "</small>" : "") +
    '<div class="st-qa">' + (stale ? "<span class=\"st-muted\">" + esc(t("Out of date: the entry changed since.")) + "</span>" : '<button type="button" class="w-btn ghost" data-sug-do="accept">' + esc(t("Accept")) + "</button>") +
    '<button type="button" class="w-link" data-sug-do="dismiss">' + esc(t("Dismiss")) + "</button></div></div>";
}
async function setStatus(s, status) { try { await PUT("/ai/suggestions/" + s.id, { status }); } catch (e) { /* the list shows the truth next time */ } }
async function reloadData() { try { await reloadAll(); } catch (e) { /* the next load shows it */ } refresh({ data: true }); }

/* Accept: the normal endpoints do the change, so it is one Undo like any other edit */
export async function accept(s) {
  try {
    if (s.changes.fields) {
      const x = state.tx.find((y) => nid(y.id) === s.target_id);
      if (!x) throw new Error(t("This entry does not exist."));
      const before = {};
      for (const k of Object.keys(s.changes.fields)) before[k] = x[k];
      await PUT("/transactions/" + x.id, s.changes.fields);
      await setStatus(s, "accepted");
      await reloadData();
      toast(t("Suggestion applied."), async () => { await PUT("/transactions/" + x.id, before); await setStatus(s, "open"); await reloadData(); });
    } else if (s.changes.link) {
      const made = await POST("/links", { a_kind: s.target_kind, a_id: s.target_id, b_kind: s.changes.link.kind, b_id: s.changes.link.id });
      await setStatus(s, "accepted");
      await D.reload();
      refresh({ data: true });
      toast(t("Linked."), async () => { await DEL("/links/" + made.id); await setStatus(s, "open"); await D.reload(); refresh({ data: true }); });
    }
    return true;
  } catch (e) { errorToast({ message: say(e) }); return false; }
}
export async function dismiss(s) { await setStatus(s, "dismissed"); }

/* One handler for the buttons of a list of suggestions, wherever it is drawn */
export function listen(box, getList, redraw) {
  box.addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-sug-do]");
    if (!b) return;
    const s = getList().find((x) => x.id === b.closest("[data-sug]").dataset.sug);
    if (!s) return;
    if (b.dataset.sugDo === "accept") { if (!(await accept(s))) return; } else await dismiss(s);
    redraw(s);
  });
}

/* "Suggest details" and "Find related" on an entry: ask, wait, show what came back */
export async function suggestDialog(kind, entryId, what) {
  if (!enabled()) return;
  let stopped = false;
  try {
    if (!(await ensureConsent())) return;
    await POST("/ai/suggest", { what, target_kind: kind, target_id: entryId });
  } catch (e) { errorToast({ message: say(e) }); return; }
  openDialog({ title: esc(what === "related" ? t("Find related") : t("Suggest details")), body: '<p role="status">' + esc(t("AI is looking at this entry…")) + "</p>", cancel: esc(t("Cancel")), kind: "alert" });
  const w = document.getElementById("dlg");
  const closed = new MutationObserver(() => { if (w.hidden) { closed.disconnect(); stopped = true; cancel().catch(() => {}); } });
  closed.observe(w, { attributes: true, attributeFilter: ["hidden"] });
  const job = await follow(null, () => stopped);
  if (stopped) return;
  closed.disconnect();
  closeDialog();
  if (job.state !== "done") { errorToast({ message: job.state === "failed" ? words(job.error && job.error.code) : t("Cancelled.") }); return; }
  let list = [];
  try { list = (await GET("/ai/suggestions?target_kind=" + kind + "&target_id=" + encodeURIComponent(entryId))).filter((s) => s.status === "open" && job.suggestions.includes(s.id)); } catch (e) { errorToast(e); return; }
  const draw = () => (list.length ? list.map((s) => suggestionHtml(s, false)).join("") : "<p>" + esc(what === "related" ? t("AI found nothing related.") : t("AI has no suggestion for this entry.")) + "</p>");
  openDialog({ title: esc(what === "related" ? t("Find related") : t("Suggest details")), body: '<div id="ai-sugs">' + draw() + "</div>", cancel: esc(t("Close")), kind: "alert", wide: true, onOpen: (root) => {
    listen(root, () => list, (s) => { list = list.filter((x) => x.id !== s.id); const box = root.querySelector("#ai-sugs"); if (box) box.innerHTML = draw(); });
  } });
}
