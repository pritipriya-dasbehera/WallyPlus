/* The transfer sheet: money moved between your accounts, or between you and a friend (a repayment or a loan). It is never
   spending or income. Amount, From, To (Swap turns them round), date and a note. Editing adds Delete. Every change has Undo.
   With a friend on one side, the expenses it settles are listed: the oldest are chosen first up to the amount, every choice
   can be changed or cleared, and what is left over stays unlinked and still changes the balance.

   openTransfer()                 a new transfer
   openTransfer({amount, date, note, from, to})   a new one, filled in (from the add sheet)
   openTransfer({friend, dir, amount})   settle up: dir "from" is money from the friend, "to" money to them; amount is the open balance
   openTransfer({transfer})       edit one (from an account's or a friend's history)

   A side is an account id, "f:" and a friend's id, or "" for no account (only next to a friend). */
import { t, esc, f, state, POST, PUT, DEL, TODAY, icon, dlab } from "./core.js";
import { openDialog, closeDialog, dialogError, toast } from "./ui.js";
import { refresh } from "./shell.js";
import * as A from "./accounts.js";
import { active, upsertTransfer, removeTransfer, lastHere, name, parseMoney } from "./accounts.js";
import * as FR from "./friends.js";
import { pickRow, syncPicks } from "./add/phone.js";
import * as D from "./details.js";

const bodyOf = (m) => ({ date: m.date, amount: m.amount, from_account: m.from_account || null, to_account: m.to_account || null, from_friend: m.from_friend || null, to_friend: m.to_friend || null, note: m.note || "" });
const sideOf = (account, friend) => (friend ? "f:" + friend : account || "");
const isFriend = (v) => v.startsWith("f:");
const fid = (v) => v.slice(2);
const sideName = (v) => (isFriend(v) ? FR.name(fid(v)) : v ? name(v) : t("No account"));

export function openTransfer(o) {
  o = o || {};
  const edit = o.transfer || null;
  // Accounts in use, and the ones this transfer already has (an archived one stays choosable here)
  const keep = edit ? [edit.from_account, edit.to_account] : [];
  const list = state.accounts.filter((a) => !a.archived || keep.includes(a.id));
  const mates = FR.enabled() ? state.friends.filter((x) => !x.archived || (edit && (edit.from_friend === x.id || edit.to_friend === x.id)) || o.friend === x.id) : [];
  if (list.length < 2 && !mates.length) { toast(t("Add a second account to move money between them.")); return; }
  const first = list.find((a) => a.id === (o.from || lastHere())) || active()[0] || list[0] || null;
  const second = list.find((a) => a.id === o.to) || list.find((a) => !first || a.id !== first.id) || null;
  let from, to;
  if (edit) { from = sideOf(edit.from_account, edit.from_friend); to = sideOf(edit.to_account, edit.to_friend); }
  else if (o.friend) {
    const mine = first ? first.id : "";
    if (o.dir === "to") { from = mine; to = "f:" + o.friend; } else { from = "f:" + o.friend; to = mine; }
  } else { from = first ? first.id : ""; to = second ? second.id : ""; }
  const opts = (id) => list.map((a) => '<option value="' + esc(a.id) + '"' + (a.id === id ? " selected" : "") + ">" + esc(A.label(a)) + "</option>").join("") +
    mates.map((x) => '<option value="f:' + esc(x.id) + '"' + ("f:" + x.id === id ? " selected" : "") + ">" + esc(x.name) + "</option>").join("") +
    (mates.length ? '<option value=""' + (id === "" ? " selected" : "") + ">" + esc(t("No account")) + "</option>" : "");
  const start = edit ? edit.amount : o.amount !== undefined && o.amount !== "" ? String(o.amount) : "";
  // What it settles: the choice per expense, in euros as typed; stays as the oldest-first suggestion until it is changed by hand
  let sel = {}, touched = false, saved = edit;
  if (edit) { for (const s of FR.linksOf(edit.id)) sel[s.transaction_id] = (s.cents / 100).toFixed(2); touched = true; }
  const hex = (id) => String(id).replace(/-/g, "");
  openDialog({
    title: esc(edit ? t("Edit transfer") : o.friend ? t("Settle up") : t("New transfer")), ok: t("Save"), kind: "sheet",
    body:
      '<div class="w-gl"><label class="w-gr"><span class="k">' + t("Amount") + '</span><input id="tr-amt" class="w-end" inputmode="decimal" autocomplete="off" value="' + esc(start) +
        '" placeholder="' + esc(t("Amount")) + '" aria-label="' + esc(t("Amount")) + '"></label>' +
      pickRow("", "tr-from", "lbl-trf", t("From"), false, opts(from)) + pickRow("", "tr-to", "lbl-trt", t("To"), false, opts(to)) +
      '<button type="button" class="w-gr acc" id="tr-swap">' + icon("swap") + '<span class="k">' + t("Swap From and To") + "</span></button>" +
      '<label class="w-gr"><span class="k" id="lbl-trd">' + t("Date") + '</span><input type="date" id="tr-date" class="w-adate" aria-labelledby="lbl-trd" value="' + esc(edit ? edit.date : o.date || TODAY) + '"></label>' +
      '<label class="w-gr"><textarea id="tr-note" rows="1" data-grow maxlength="5000" autocomplete="off" placeholder="' + esc(t("Note")) + '" aria-label="' + esc(t("Note")) + '">' + esc(edit ? edit.note : o.note || "") + "</textarea></label></div>" +
      '<p class="w-glf" id="tr-read" aria-live="polite"></p>' +
      '<p class="w-err w-glf" id="tr-err" hidden role="alert"></p>' +
      '<div id="tr-links" class="fr-links" hidden></div>' +
      '<p class="w-glf">' + esc(t("A transfer is not spending or income. It only moves money between your accounts.")) + "</p>" +
      (edit ? D.block("transfer", edit.id) : D.enabled() ? '<p class="w-glf">' + esc(t("References, bills and links can be added after saving.")) + "</p>" : "") +
      (edit ? '<div class="w-gl"><button type="button" class="w-gr red" id="tr-del">' + t("Delete transfer") + "</button></div>" : ""),
    onOpen: (root) => {
      const ok = root.querySelector("[data-dlg-ok]"), amt = root.querySelector("#tr-amt"), err = root.querySelector("#tr-err"), box = root.querySelector("#tr-links");
      // Read the way the account sheet reads money: "12,345" is twelve thousand, and the note says so
      const cents = () => { const p = parseMoney(amt.value.trim()); return p && p.cents > 0 ? p.cents : 0; };
      // The friend on one side (if any), and which way the money goes: "from" is money from the friend
      const friendSide = () => {
        const a = root.querySelector("#tr-from").value, b = root.querySelector("#tr-to").value;
        return isFriend(a) && !isFriend(b) ? { id: fid(a), dir: "from" } : isFriend(b) && !isFriend(a) ? { id: fid(b), dir: "to" } : null;
      };
      const linkCents = (v) => { const p = parseMoney(String(v).trim()); return p && p.cents > 0 ? p.cents : 0; };
      const problem = () => {
        const a = root.querySelector("#tr-from").value, b = root.querySelector("#tr-to").value;
        if (isFriend(a) && isFriend(b)) return t("Money moves between you and one friend, not two.");
        if (!isFriend(a) && !isFriend(b) && (!a || !b)) return t("Pick an account or a friend on each side.");
        if (a === b) return t("Pick two different accounts.");
        return "";
      };
      let drawn = "";
      const links = () => {
        const fs = friendSide();
        box.hidden = !fs;
        if (!fs) { drawn = ""; return { ok: true, list: [] }; }
        const costs = FR.openCosts(fs.id, fs.dir, edit && edit.id);
        const key = fs.id + fs.dir + "|" + costs.map((c) => c.x.id).join(",");
        if (!touched) sel = Object.fromEntries(FR.suggest(costs, cents()).map((s) => [hex(s.id), (s.cents / 100).toFixed(2)]));
        if (drawn !== key) {
          drawn = key;
          box.innerHTML = '<div class="w-eyebrow">' + esc(t("What it settles")) + "</div>" + (costs.length
            ? '<div class="w-gl">' + costs.map((c) => '<div class="w-gr fr-lk"><input type="checkbox" data-lk="' + esc(hex(c.x.id)) + '" aria-label="' + esc(c.x.n || c.x.c) + '"><span class="k">' + esc(c.x.n || c.x.c) +
              "<small>" + esc(dlab(c.x.d) + " · " + t("{amount} open", { amount: f(c.open / 100) })) + '</small></span><input class="w-end fr-la" data-la="' + esc(hex(c.x.id)) + '" inputmode="decimal" autocomplete="off" aria-label="' + esc(t("Amount")) + '"></div>').join("") + "</div>" +
              '<div class="fr-lkact"><button type="button" class="w-link" data-lkold>' + esc(t("Oldest first")) + '</button><button type="button" class="w-link" data-lkclear>' + esc(t("Clear")) + "</button></div>"
            : '<p class="w-glf">' + esc(t("Nothing is open.")) + "</p>") + '<p class="w-glf" id="tr-left" aria-live="polite"></p>';
        }
        let sum = 0, bad = "";
        for (const c of costs) {
          const id = hex(c.x.id), on = id in sel, row = box.querySelector('[data-lk="' + CSS.escape(id) + '"]'), inp = box.querySelector('[data-la="' + CSS.escape(id) + '"]');
          if (row) row.checked = on;
          if (inp) {
            if (document.activeElement !== inp) inp.value = on ? sel[id] : "";
            inp.disabled = !on;
            const v = on ? linkCents(sel[id]) : 0;
            inp.setAttribute("aria-invalid", String(on && (!v || v > c.open)));
            if (on && !v) bad = t("Write an amount for each expense you pick, or untick it.");
            else if (on && v > c.open) bad = t("A link can’t be more than what is open.");
            sum += v;
          }
        }
        const left = cents() - sum;
        if (!bad && left < 0) bad = t("Linked for more than the repayment.");
        const note = box.querySelector("#tr-left");
        if (note) { note.classList.toggle("w-err", !!bad); note.textContent = bad || (sum && left > 0 ? t("{amount} stays unlinked and still changes the balance.", { amount: f(left / 100) }) : ""); }
        return { ok: !bad, list: costs.filter((c) => hex(c.x.id) in sel).map((c) => ({ transaction_id: hex(c.x.id), cents: linkCents(sel[hex(c.x.id)]) })) };
      };
      const check = () => {
        const p = parseMoney(amt.value.trim()), bad = amt.value.trim() !== "" && !(p && p.cents > 0);
        root.querySelector("#tr-read").textContent = bad ? t("Can’t read this amount. Use digits and at most two decimals, like 1,234.50.") : p && p.ambiguous ? t("Read as {amount}", { amount: f(p.cents / 100) }) : "";
        amt.setAttribute("aria-invalid", String(bad));
        const msg = problem(), lk = links();
        err.textContent = msg;
        err.hidden = !msg;
        ok.disabled = !!msg || !cents() || !root.querySelector("#tr-date").value || !lk.ok;
        syncPicks(root);
      };
      root.addEventListener("input", (ev) => {
        const la = ev.target.closest && ev.target.closest("[data-la]");
        if (la) { sel[la.dataset.la] = la.value; touched = true; }
        check();
      });
      root.addEventListener("change", (ev) => {
        const lk = ev.target.closest && ev.target.closest("[data-lk]");
        if (lk) {
          touched = true;
          const id = lk.dataset.lk;
          if (lk.checked) {
            // Ticked: what is left of the repayment, up to what is open
            const fs = friendSide(), c = fs && FR.openCosts(fs.id, fs.dir, edit && edit.id).find((x) => hex(x.x.id) === id);
            const left = cents() - Object.values(sel).reduce((s, v) => s + linkCents(v), 0);
            if (c) sel[id] = ((left > 0 ? Math.min(c.open, left) : c.open) / 100).toFixed(2);
          } else delete sel[id];
        } else if (ev.target.id === "tr-from" || ev.target.id === "tr-to") { sel = {}; touched = false; }
        check();
      });
      root.addEventListener("click", (ev) => {
        if (ev.target.closest("[data-lkclear]")) { sel = {}; touched = true; check(); }
        else if (ev.target.closest("[data-lkold]")) { touched = false; check(); }
      });
      root.querySelector("#tr-swap").addEventListener("click", () => {
        const a = root.querySelector("#tr-from"), b = root.querySelector("#tr-to"), x = a.value;
        a.value = b.value; b.value = x;
        sel = {}; touched = false;
        check();
      });
      const del = root.querySelector("#tr-del");
      if (del) del.addEventListener("click", () => removeIt(edit));
      check();
      amt.focus();
      amt.select();
      root._links = links;
    },
    onOk: async (root) => {
      const side = (id) => root.querySelector(id).value;
      const a = side("#tr-from"), b = side("#tr-to");
      const body = {
        date: root.querySelector("#tr-date").value, amount: (parseMoney(root.querySelector("#tr-amt").value.trim()).cents / 100).toFixed(2),
        from_account: isFriend(a) || !a ? null : a, to_account: isFriend(b) || !b ? null : b, from_friend: isFriend(a) ? fid(a) : null, to_friend: isFriend(b) ? fid(b) : null,
        note: root.querySelector("#tr-note").value.trim(),
      };
      const lk = root._links();
      const hadLinks = saved ? FR.linksOf(saved.id).map((s) => ({ transaction_id: s.transaction_id, cents: s.cents })) : [];
      try {
        let made;
        if (saved) {
          const prev = bodyOf(saved), mine = saved === edit;
          try { made = await PUT("/transfers/" + saved.id, body); }
          catch (e) {
            // Its links no longer fit the new amount or friend: they are taken off, the change goes through, and new ones are made below
            if (e.status !== 409 || !hadLinks.length) throw e;
            await PUT("/transfers/" + saved.id + "/settlements", { links: [] });
            made = await PUT("/transfers/" + saved.id, body);
          }
          if (lk.list.length || hadLinks.length) await PUT("/transfers/" + made.id + "/settlements", { links: lk.list });
          upsertTransfer(made);
          await FR.reload();
          refresh({ transfers: true });
          if (mine) {
            toast(t("Transfer saved"), async () => {
              // The new links come off first, so the old transfer fits; then the old links go back
              if (FR.linksOf(edit.id).length) await PUT("/transfers/" + edit.id + "/settlements", { links: [] });
              upsertTransfer(await PUT("/transfers/" + edit.id, prev));
              if (hadLinks.length) await PUT("/transfers/" + edit.id + "/settlements", { links: hadLinks });
              await FR.reload();
              refresh({ transfers: true });
            });
          } else toast(t("Transfer saved"));
        } else {
          made = await POST("/transfers", body);
          // The sheet stays on this transfer if the links fail: a second try edits it, it never adds another
          saved = made;
          upsertTransfer(made);
          if (lk.list.length) await PUT("/transfers/" + made.id + "/settlements", { links: lk.list });
          await FR.reload();
          refresh({ transfers: true });
          toast(t("Moved {amount} from {from} to {to}", { amount: f(Number(made.amount)), from: sideName(a), to: sideName(b) }),
            async () => { await DEL("/transfers/" + made.id); removeTransfer(made.id); await FR.reload(); refresh({ transfers: true }); });
        }
      } catch (e) { dialogError(e.message); return false; }
    },
  });
}

/* Delete, with Undo: the transfer comes back with its own id, and what it settled is in force again */
async function removeIt(m) {
  const linked = FR.linksIn([], [m.id]);
  try {
    await DEL("/transfers/" + m.id);
    removeTransfer(m.id);
    await FR.reload();
  } catch (e) { dialogError(e.message); return; }
  closeDialog();
  refresh({ transfers: true });
  const back = Object.assign(bodyOf(m), { id: m.id, created_by: m.created_by, created_date: m.created_date });
  toast(t("Transfer deleted"), async () => {
    upsertTransfer(await POST("/transfers/restore", [back]));
    await FR.reload();
    refresh({ transfers: true });
    return FR.droppedNote(linked - FR.linksIn([], [m.id]));
  });
}
