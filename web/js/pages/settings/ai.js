/* Settings › AI help: whether it is on, which service, and whether a key is set. There is nowhere to type a key: the settings and
   keys live in the server's own .env file, and nothing here ever shows one. Test connection sends no household data. Below, the
   suggestions AI made for entries, to accept or dismiss. */
import { t, tn, esc, GET, POST, state } from "../../core.js";
import { toast, errorToast } from "../../ui.js";
import * as AI from "../../ai.js";
import { gl, gr, paint } from "./common.js";
import { setAction } from "../settings.js";

let box = null, info = null, list = [], failed = "";

export function mount(el) {
  box = el;
  box.addEventListener("click", onClick);
  AI.listen(box, () => list, (s) => { list = list.filter((x) => x.id !== s.id); render(); });
  render();
  load();
}
export function update() { if (box) render(); }
export function unmount() { box = null; }

async function load() {
  try {
    info = await GET("/ai/status");
    list = info.enabled && info.allowed ? (await GET("/ai/suggestions")).filter((s) => s.status === "open" || s.status === "stale") : [];
    failed = "";
  } catch (e) { info = null; failed = e.message || ""; }
  if (box) render();
}

const NAMES = () => ({ "claude-code": t("Claude Code on this server"), openai: t("An OpenAI-style service"), anthropic: t("The Claude API") });

function render() {
  setAction("");
  if (!AI.enabled() && !(info && info.enabled)) {
    paint(box, '<p class="w-glf">' + esc(t("AI help is off. It is set up on the server, in the .env file next to Wally, never here. While it is off, nothing is sent anywhere.")) + "</p>" +
      (info && info.problems && info.problems.length ? gl(info.problems.map((p) => gr({ k: esc(p) })), esc(t("What is missing"))) : "") + (failed ? '<p class="st-bad">' + esc(failed) + "</p>" : ""));
    return;
  }
  const rows = [gr({ k: t("Service"), v: esc(NAMES()[info ? info.provider : ""] || "") })];
  if (info) {
    if (info.model) rows.push(gr({ k: t("Model"), v: esc(info.model) }));
    if (info.provider !== "claude-code") rows.push(gr({ k: t("Key"), v: esc(info.key_set ? t("Set on the server") : t("Not set")) }));
    rows.push(gr({ k: t("Sends to"), v: esc(info.destination || "") }));
    rows.push(gr({ k: t("Rows sent today"), v: esc(info.used_today + " / " + info.daily_rows) }));
    if (info.provider === "claude-code") rows.push(gr({ k: t("Claude helper"), v: esc(info.helper_running ? t("Running") : t("Not running")) }));
  }
  const actions = info && info.allowed ? '<div class="st-qa"><button type="button" class="w-btn ghost" data-ai-act="test">' + esc(t("Test connection")) + '</button><button type="button" class="w-btn ghost" data-ai-act="preview">' + esc(t("Show what is sent")) + "</button></div>" +
    '<p class="w-glf">' + esc(t("The test sends no household data. AI never adds or deletes anything: it fills in rows you then check, and makes suggestions you accept.")) + "</p>" : "";
  const sugg = info && info.allowed ? '<div class="w-glh">' + esc(t("Suggestions")) + "</div>" + (list.length ? list.map((s) => AI.suggestionHtml(s, true)).join("") : '<p class="w-glf">' + esc(t("No suggestions waiting.")) + "</p>") : "";
  paint(box, gl(rows) + actions + sugg);
}

async function onClick(ev) {
  const b = ev.target.closest("[data-ai-act]");
  if (!b) return;
  if (b.dataset.aiAct === "preview") {
    try { const p = await GET("/ai/preview"); await AI.ensureConsent(); info = await GET("/ai/status"); } catch (e) { errorToast({ message: AI.say(e) }); }
    return;
  }
  b.disabled = true;
  try {
    const r = await POST("/ai/test");
    toast(r.ok ? t("The connection works.") : AI.words(r.code));
  } catch (e) { errorToast({ message: AI.say(e) }); } finally { b.disabled = false; }
}
