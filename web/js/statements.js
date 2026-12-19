/* Statements: uploads that are read into a scratch pad, checked, and only then added. No drawing here: js/pages/statements.js
   draws the list and js/pages/statements/ the one statement. Statements are kept on the server and not for an encrypted
   household: enabled() is false there, and nothing is asked of the server. */
import { state, t, tn, esc, api, GET, vaultOn } from "./core.js";
import { openDialog, closeDialog, dialogError } from "./ui.js";

export const enabled = () => !vaultOn();
/* How many are not finished: the sidebar's count */
export function unfinished() { return state.stOpen || 0; }
export async function loadCount() {
  if (!enabled()) { state.stOpen = 0; return 0; }
  try { state.stOpen = (await GET("/statements")).filter((s) => s.status !== "done").length; } catch (e) { /* the link still works */ }
  return state.stOpen || 0;
}

/* Why a row can't be added yet, in words */
export const WHY = () => ({
  direction: t("Money in or out?"), account: t("Choose the account"), possible: t("Is it already in Wally?"), confirm: t("Check the type"),
  other: t("Choose the other side"), category: t("Pick a category"), amount: t("Check the amount"), undecided: t("Decide what to do"),
  duplicate: t("Already added"), sides: t("Check both sides"), settles: t("Check the repayment links"), shares: t("Check the friends’ parts"), match_gone: t("The match is gone"),
});

/* Ask for a file's password. Resolves to {password, remember}, or null when cancelled. "Remember for this source" only
   when the server can keep it (WALLY_FILE_KEY is set), and off until ticked. */
export function askPassword(o) {
  o = o || {};
  return new Promise((resolve) => {
    let answer = null;
    const body = '<p class="w-glf">' + esc(o.wrong ? t("That password did not open the file. Try again.") : o.savedFailed ? t("The saved password no longer works. Enter the new one.") : t("This file is protected. Enter its password.")) + "</p>" +
      '<label class="w-sfield"><span>' + esc(t("Password")) + '</span><input type="password" id="st-pw" autocomplete="off" autocapitalize="off" spellcheck="false"></label>' +
      (o.canSave ? '<label class="w-sfield st-check"><span>' + esc(o.savedFailed ? t("Replace the saved password") : t("Remember for this source")) + '</span><input type="checkbox" id="st-remember"></label>' : "");
    openDialog({
      title: esc(t("Password")), body, ok: esc(t("Open")),
      onOk: (root) => {
        const pw = root.querySelector("#st-pw").value;
        if (!pw) { dialogError(t("Enter the password.")); return false; }
        answer = { password: pw, remember: !!(root.querySelector("#st-remember") && root.querySelector("#st-remember").checked) };
        resolve(answer);
        return true;
      },
    });
    // Cancel or Escape: no answer was given
    const w = document.getElementById("dlg");
    const done = new MutationObserver(() => { if (w.hidden) { done.disconnect(); if (!answer) resolve(null); } });
    done.observe(w, { attributes: true, attributeFilter: ["hidden"] });
  });
}

/* Send a file. Asks for the password when needed and sends the file again. Resolves to the statement, or null when cancelled;
   throws other errors. A file seen before throws with detail.id. */
export async function upload(file, accountId, parser) {
  let pw = null;
  for (let tries = 0; tries < 6; tries++) {
    const fd = new FormData();
    fd.append("file", file);
    if (accountId) fd.append("account_id", accountId);
    if (parser) fd.append("parser", parser);
    if (pw) { fd.append("password", pw.password); if (pw.remember) fd.append("remember", "true"); }
    try {
      return await api("POST", "/statements", fd);
    } catch (e) {
      const d = e.detail && typeof e.detail === "object" ? e.detail : {};
      if (d.code !== "password_needed" && d.code !== "password_wrong") throw e;
      pw = await askPassword({ wrong: d.code === "password_wrong", savedFailed: !!d.saved_failed, canSave: !!d.can_save });
      if (!pw) return null;
    }
  }
  return null;
}

/* The words for an error from the server: its own message, never a stack */
export function say(e) {
  const d = e && e.detail;
  if (d && typeof d === "object") return d.message || t("Something went wrong.");
  return (e && e.message) || t("Something went wrong.");
}
export { closeDialog, tn };
