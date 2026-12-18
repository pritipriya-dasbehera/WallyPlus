/* The transfer sheet: money moved from one of your accounts to another. It is never spending or income.
   Amount, From, To (Swap turns them round), date and a note. Editing adds Delete. Every change has Undo.

   openTransfer()                 a new transfer
   openTransfer({amount, date, note, from, to})   a new one, filled in (from the add sheet)
   openTransfer({transfer})       edit one (from an account's history) */
import { t, esc, f, state, POST, PUT, DEL, TODAY, icon } from "./core.js";
import { openDialog, closeDialog, dialogError, toast } from "./ui.js";
import { refresh } from "./shell.js";
import { active, upsertTransfer, removeTransfer, lastHere, name, parseMoney } from "./accounts.js";
import { pickRow, syncPicks } from "./add/phone.js";
import * as D from "./details.js";

const bodyOf = (m) => ({ date: m.date, amount: m.amount, from_account: m.from_account, to_account: m.to_account, note: m.note || "" });

export function openTransfer(o) {
  o = o || {};
  const edit = o.transfer || null;
  // Accounts in use, and the ones this transfer already has (an archived one stays choosable here)
  const keep = edit ? [edit.from_account, edit.to_account] : [];
  const list = state.accounts.filter((a) => !a.archived || keep.includes(a.id));
  if (list.length < 2) { toast(t("Add a second account to move money between them.")); return; }
  const first = list.find((a) => a.id === (o.from || lastHere())) || active()[0] || list[0];
  const second = list.find((a) => a.id === o.to) || list.find((a) => a.id !== first.id);
  let from = edit ? edit.from_account : first.id, to = edit ? edit.to_account : second.id;
  const opts = (id) => list.map((a) => '<option value="' + esc(a.id) + '"' + (a.id === id ? " selected" : "") + ">" + esc(a.name) + "</option>").join("");
  const start = edit ? edit.amount : o.amount !== undefined && o.amount !== "" ? String(o.amount) : "";
  openDialog({
    title: esc(edit ? t("Edit transfer") : t("New transfer")), ok: t("Save"), kind: "sheet",
    body:
      '<div class="w-gl"><label class="w-gr"><span class="k">' + t("Amount") + '</span><input id="tr-amt" class="w-end" inputmode="decimal" autocomplete="off" value="' + esc(start) +
        '" placeholder="' + esc(t("Amount")) + '" aria-label="' + esc(t("Amount")) + '"></label>' +
      pickRow("", "tr-from", "lbl-trf", t("From"), false, opts(from)) + pickRow("", "tr-to", "lbl-trt", t("To"), false, opts(to)) +
      '<button type="button" class="w-gr acc" id="tr-swap">' + icon("swap") + '<span class="k">' + t("Swap From and To") + "</span></button>" +
      '<label class="w-gr"><span class="k" id="lbl-trd">' + t("Date") + '</span><input type="date" id="tr-date" class="w-adate" aria-labelledby="lbl-trd" value="' + esc(edit ? edit.date : o.date || TODAY) + '"></label>' +
      '<label class="w-gr"><textarea id="tr-note" rows="1" data-grow maxlength="5000" autocomplete="off" placeholder="' + esc(t("Note")) + '" aria-label="' + esc(t("Note")) + '">' + esc(edit ? edit.note : o.note || "") + "</textarea></label></div>" +
      '<p class="w-glf" id="tr-read" aria-live="polite"></p>' +
      '<p class="w-err w-glf" id="tr-err" hidden role="alert"></p>' +
      '<p class="w-glf">' + esc(t("A transfer is not spending or income. It only moves money between your accounts.")) + "</p>" +
      (edit ? D.block("transfer", edit.id) : D.enabled() ? '<p class="w-glf">' + esc(t("References, bills and links can be added after saving.")) + "</p>" : "") +
      (edit ? '<div class="w-gl"><button type="button" class="w-gr red" id="tr-del">' + t("Delete transfer") + "</button></div>" : ""),
    onOpen: (root) => {
      const ok = root.querySelector("[data-dlg-ok]"), amt = root.querySelector("#tr-amt"), err = root.querySelector("#tr-err");
      // Read the way the account sheet reads money: "12,345" is twelve thousand, and the note says so
      const cents = () => { const p = parseMoney(amt.value.trim()); return p && p.cents > 0 ? p.cents : 0; };
      const check = () => {
        const p = parseMoney(amt.value.trim()), bad = amt.value.trim() !== "" && !(p && p.cents > 0);
        root.querySelector("#tr-read").textContent = bad ? t("Can’t read this amount. Use digits and at most two decimals, like 1,234.50.") : p && p.ambiguous ? t("Read as {amount}", { amount: f(p.cents / 100) }) : "";
        amt.setAttribute("aria-invalid", String(bad));
        from = root.querySelector("#tr-from").value; to = root.querySelector("#tr-to").value;
        const same = from === to;
        err.textContent = same ? t("Pick two different accounts.") : "";
        err.hidden = !same;
        ok.disabled = same || !cents() || !root.querySelector("#tr-date").value;
        syncPicks(root);
      };
      root.addEventListener("input", check);
      root.addEventListener("change", check);
      root.querySelector("#tr-swap").addEventListener("click", () => {
        const a = root.querySelector("#tr-from"), b = root.querySelector("#tr-to"), x = a.value;
        a.value = b.value; b.value = x;
        check();
      });
      const del = root.querySelector("#tr-del");
      if (del) del.addEventListener("click", () => removeIt(edit));
      check();
      amt.focus();
      amt.select();
    },
    onOk: async (root) => {
      const body = { date: root.querySelector("#tr-date").value, amount: (parseMoney(root.querySelector("#tr-amt").value.trim()).cents / 100).toFixed(2), from_account: from, to_account: to, note: root.querySelector("#tr-note").value.trim() };
      try {
        if (edit) {
          const prev = bodyOf(edit);
          upsertTransfer(await PUT("/transfers/" + edit.id, body));
          refresh({ transfers: true });
          toast(t("Transfer saved"), async () => { upsertTransfer(await PUT("/transfers/" + edit.id, prev)); refresh({ transfers: true }); });
        } else {
          const made = await POST("/transfers", body);
          upsertTransfer(made);
          refresh({ transfers: true });
          toast(t("Moved {amount} from {from} to {to}", { amount: f(Number(made.amount)), from: name(made.from_account), to: name(made.to_account) }),
            async () => { await DEL("/transfers/" + made.id); removeTransfer(made.id); refresh({ transfers: true }); });
        }
      } catch (e) { dialogError(e.message); return false; }
    },
  });
}

/* Delete, with Undo: the transfer comes back with its own id */
async function removeIt(m) {
  try {
    await DEL("/transfers/" + m.id);
    removeTransfer(m.id);
  } catch (e) { dialogError(e.message); return; }
  closeDialog();
  refresh({ transfers: true });
  const back = Object.assign(bodyOf(m), { id: m.id, created_by: m.created_by, created_date: m.created_date });
  toast(t("Transfer deleted"), async () => { upsertTransfer(await POST("/transfers/restore", [back])); refresh({ transfers: true }); });
}
