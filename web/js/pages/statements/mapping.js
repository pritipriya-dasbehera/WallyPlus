/* A file whose columns were not recognised: the first rows are shown, the user says which column is which, and the layout can be
   remembered so the next file with the same header skips this step. */
import { t, esc, PUT, DEL, icon } from "../../core.js";
import { toast, errorToast } from "../../ui.js";
import { navigate } from "../../shell.js";
import * as ST from "../../statements.js";

const ROLES = () => [["", t("Not used")], ["date", t("Date")], ["description", t("Description")], ["debit", t("Money out")], ["credit", t("Money in")], ["amount", t("Single amount")], ["balance", t("Balance")], ["reference", t("Reference")], ["direction", t("Debit or credit mark")]];
const ORDERS = () => [["dmy", t("Day/month/year")], ["mdy", t("Month/day/year")], ["ymd", t("Year/month/day")]];

export function draw(root, S, ctx) {
  const info = S.mapping_info, grid = info.grid.slice(0, 15), cols = Math.max(1, ...grid.map((r) => r.length));
  const head = info.header_row == null ? 0 : info.header_row;
  const sel = (j) => '<select data-role="' + j + '" aria-label="' + esc(t("Column {n}", { n: j + 1 })) + '">' + ROLES().map(([k, l]) => '<option value="' + k + '">' + esc(l) + "</option>").join("") + "</select>";
  root.innerHTML = '<a class="w-link ac-back" href="/statements" data-link>' + icon("left") + esc(t("Statements")) + "</a>" +
    '<header class="w-head s-head ac-head"><div class="s-titlew"><h3 class="s-title">' + esc(S.filename) + "</h3></div></header>" +
    '<div class="st-wrap"><section class="ac-card"><b>' + esc(t("Which column is which?")) + "</b><p>" + esc(info.reason || t("Wally could not tell the columns apart.")) + "</p>" +
    '<div class="st-tablew"><table class="st-table st-map"><thead><tr>' + Array.from({ length: cols }, (_, j) => "<th>" + sel(j) + "</th>").join("") + "</tr></thead><tbody>" +
    grid.map((r, i) => '<tr class="' + (i === head ? "hd" : "") + '">' + Array.from({ length: cols }, (_, j) => "<td>" + esc(r[j] || "") + "</td>").join("") + "</tr>").join("") + "</tbody></table></div>" +
    '<label class="w-sfield"><span>' + esc(t("Header row")) + '</span><input id="mp-head" type="number" min="1" value="' + (head + 1) + '"></label>' +
    '<label class="w-sfield"><span>' + esc(t("Date format")) + '</span><select id="mp-order">' + ORDERS().map(([k, l]) => '<option value="' + k + '">' + esc(l) + "</option>").join("") + "</select></label>" +
    '<label class="w-sfield st-check"><input type="checkbox" id="mp-save" checked><span>' + esc(t("Remember this layout for the next file")) + "</span></label>" +
    '<div class="ac-acts"><button type="button" class="w-btn primary" id="mp-go">' + esc(t("Read the file")) + '</button><button type="button" class="w-btn ghost" id="mp-x">' + esc(t("Discard")) + "</button></div></section></div>";
  root.querySelector("#mp-x").onclick = async () => { try { await DEL("/statements/" + ctx.id); navigate("/statements"); } catch (e) { errorToast({ message: ST.say(e) }); } };
  root.querySelector("#mp-go").onclick = async () => {
    const m = { header_row: Math.max(0, Number(root.querySelector("#mp-head").value) - 1), date_order: root.querySelector("#mp-order").value };
    root.querySelectorAll("[data-role]").forEach((s) => { if (s.value) m[s.value] = Number(s.dataset.role); });
    if (m.date === undefined || (m.amount === undefined && m.debit === undefined && m.credit === undefined)) return toast(t("Choose at least the date and an amount."));
    let body = { mapping: m, save_format: root.querySelector("#mp-save").checked };
    for (let i = 0; i < 4; i++) {
      try { await PUT("/statements/" + ctx.id, body); return ctx.reload(); } catch (e) {
        const d = e.detail && typeof e.detail === "object" ? e.detail : {};
        if (d.code !== "password_needed" && d.code !== "password_wrong") return errorToast({ message: ST.say(e) });
        const pw = await ST.askPassword({ wrong: d.code === "password_wrong", canSave: !!d.can_save });
        if (!pw) return;
        body = { ...body, password: pw.password, remember: pw.remember };
      }
    }
  };
}
