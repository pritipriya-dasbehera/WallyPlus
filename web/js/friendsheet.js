/* Two small sheets for friends: the friend itself (name, how a statement names them, what they owed before Wally), and
   "This is a repayment" for an income entry. The friends page and the add sheet open them. */
import { t, esc, f, state, POST, PUT, DEL, toCents, removeTx, upsertTx, loadDetails } from "./core.js";
import { openDialog, closeDialog, dialogError, toast, errorToast, confirmDialog, seg } from "./ui.js";
import { refresh, navigate } from "./shell.js";
import { upsertTransfer, removeTransfer, parseMoney } from "./accounts.js";
import { pickRow, syncPicks } from "./add/phone.js";
import * as FR from "./friends.js";

/* A friend: new (f is null) or edited. The opening balance is asked as an amount with a direction, never a minus sign. */
export function openFriend(fr, done) {
  const edit = !!fr;
  const stored = fr ? toCents(Number(fr.opening)) : 0;
  let theyOwe = stored >= 0;
  openDialog({
    title: esc(edit ? t("Edit friend") : t("New friend")), ok: t("Save"), kind: "sheet",
    body:
      '<div class="w-gl"><label class="w-gr"><span class="k">' + t("Name") + '</span><input id="fr-name" class="w-end" maxlength="60" autocomplete="off" value="' + esc(fr ? fr.name : "") + '" aria-label="' + esc(t("Name")) + '"></label>' +
      '<label class="w-gr"><span class="k">' + t("Named in statements") + '</span><input id="fr-match" class="w-end" maxlength="120" autocomplete="off" value="' + esc(fr ? fr.match : "") +
        '" placeholder="' + esc(t("Optional")) + '" aria-label="' + esc(t("Named in statements")) + '"></label>' +
      '<label class="w-gr"><span class="k">' + t("Balance before Wally") + '</span><input id="fr-open" class="w-end" inputmode="decimal" autocomplete="off" value="' + esc(stored ? (Math.abs(stored) / 100).toFixed(2) : "") + '" placeholder="0" aria-label="' + esc(t("Balance before Wally")) + '"></label>' +
      '<div class="w-gr" id="fr-dirrow"><span class="k">' + t("This is what") + "</span>" + seg("fr-dir", [["owes", esc(t("They owe you"))], ["owed", esc(t("You owe them"))]], theyOwe ? "owes" : "owed", t("This is what"), "sm") + "</div></div>" +
      '<p class="w-err w-glf" id="fr-read" aria-live="polite"></p>' +
      (edit ? '<div class="w-gl"><button type="button" class="w-gr acc" id="fr-arch">' + esc(fr.archived ? t("Use this friend again") : t("Archive")) + '</button><button type="button" class="w-gr red" id="fr-del">' + esc(t("Delete friend")) + "</button></div>" : ""),
    onOpen: (r) => {
      const ok = r.querySelector("[data-dlg-ok]");
      const read = () => {
        const raw = r.querySelector("#fr-open").value.trim();
        if (raw === "") return { cents: 0 };
        const p = parseMoney(raw);
        if (!p || p.cents < 0) return { err: t("Can’t read this amount. Use digits and at most two decimals, like 1,234.50.") };
        return p;
      };
      const paint = () => {
        const p = read();
        r.querySelector("#fr-read").textContent = p.err ? p.err : p.ambiguous ? t("Read as {amount}", { amount: f(p.cents / 100) }) : "";
        r.querySelector("#fr-open").setAttribute("aria-invalid", String(!!p.err));
        ok.disabled = !r.querySelector("#fr-name").value.trim() || !!p.err;
      };
      r.addEventListener("input", paint);
      r.querySelector("#fr-dir").addEventListener("click", (ev) => {
        const x = ev.target.closest("[data-v]");
        if (!x) return;
        r.querySelectorAll("#fr-dir [data-v]").forEach((y) => y.setAttribute("aria-pressed", String(y === x)));
        theyOwe = x.dataset.v === "owes";
      });
      if (edit) {
        r.querySelector("#fr-arch").addEventListener("click", () => archive(fr, !fr.archived, done));
        r.querySelector("#fr-del").addEventListener("click", () => remove(fr, done));
      }
      paint();
      r.querySelector("#fr-name").focus();
    },
    onOk: async (r) => {
      const p = r.querySelector("#fr-open").value.trim() === "" ? { cents: 0 } : parseMoney(r.querySelector("#fr-open").value.trim());
      if (!p || p.cents < 0) return false;
      const body = { name: r.querySelector("#fr-name").value.trim(), match: r.querySelector("#fr-match").value.trim(), opening: ((theyOwe ? 1 : -1) * p.cents / 100).toFixed(2) };
      try {
        const saved = edit ? await PUT("/friends/" + fr.id, body) : await POST("/friends", body);
        FR.upsertFriend(saved);
        refresh({ friends: true });
        toast(edit ? t("Friend saved") : t("Friend added"));
        if (done) done(saved);
      } catch (e) { dialogError(e.message); return false; }
    },
  });
}

/* Archived: out of the lists and the add sheet, with everything they owe or are owed kept */
async function archive(fr, on, done) {
  try { FR.upsertFriend(await PUT("/friends/" + fr.id, { archived: on })); } catch (e) { dialogError(e.message); return; }
  closeDialog();
  refresh({ friends: true });
  toast(on ? t("{name} archived", { name: fr.name }) : t("{name} is in use again", { name: fr.name }), async () => { FR.upsertFriend(await PUT("/friends/" + fr.id, { archived: !on })); refresh({ friends: true }); });
  if (done) done();
}
/* Only a friend nothing refers to: one in use answers with the reason and the way out (archive) */
async function remove(fr, done) {
  if (!(await confirmDialog(esc(t("Delete {name}?", { name: fr.name })), esc(t("This can’t be undone.")), esc(t("Delete")), true))) return;
  try { await DEL("/friends/" + fr.id); } catch (e) { errorToast(e); return; }
  state.friends = state.friends.filter((x) => x.id !== fr.id);
  refresh({ friends: true });
  toast(t("{name} deleted", { name: fr.name }));
  navigate("/friends", { replace: true });
  if (done) done();
}

/* "This is a repayment": an income that was really a friend paying back. One step on the server; its references, bills and
   links move to the repayment. Undo brings the income back with its own id. */
export function openIncomeRepayment(x, closed) {
  const mates = FR.active();
  openDialog({
    title: esc(t("This is a repayment")), ok: t("Make repayment"), kind: "sheet",
    body: '<p class="w-glf">' + esc(t("It stops being income and becomes money a friend paid back. Nothing in your accounts changes.")) + "</p>" +
      '<div class="w-gl">' + (mates.length ? pickRow("", "rp-friend", "lbl-rp", t("Paid back by"), false, mates.map((m) => '<option value="' + esc(m.id) + '">' + esc(m.name) + "</option>").join("")) : "") +
      '<label class="w-gr"><input id="rp-new" class="w-end" maxlength="60" autocomplete="off" placeholder="' + esc(mates.length ? t("Or a new friend’s name") : t("Friend’s name")) + '" aria-label="' + esc(t("Friend’s name")) + '"></label></div>',
    onOpen: (r) => {
      const ok = r.querySelector("[data-dlg-ok]"), sel = r.querySelector("#rp-friend"), name = r.querySelector("#rp-new");
      const paint = () => { ok.disabled = !(name.value.trim() || (sel && sel.value)); syncPicks(r); };
      r.addEventListener("input", paint);
      r.addEventListener("change", paint);
      paint();
    },
    onOk: async (r) => {
      const sel = r.querySelector("#rp-friend"), typed = r.querySelector("#rp-new").value.trim();
      try {
        let friendId = typed ? "" : sel.value;
        if (typed) { const made = await POST("/friends", { name: typed }); FR.upsertFriend(made); friendId = made.id; }
        const res = await POST("/transactions/" + x.id + "/repayment", { friend_id: friendId });
        removeTx([x.id]);
        upsertTransfer(res.transfer);
        await Promise.all([FR.reload(), loadDetails()]);
        refresh({ tx: true, transfers: true });
        if (closed) closed();
        const gone = res.transaction;
        toast(t("Now a repayment from {name}", { name: FR.name(friendId) }), async () => {
          upsertTx(await POST("/transfers/" + res.transfer.id + "/to-income", { transaction: gone, moved: res.moved }));
          removeTransfer(res.transfer.id);
          await Promise.all([FR.reload(), loadDetails()]);
          refresh({ tx: true, transfers: true });
        });
      } catch (e) { dialogError(e.message); return false; }
    },
  });
}
