// ==========================================
// ファイル名: static/js/pricing_category_fee.js
// 目的: Pricing サブタブ「カテゴリー別手数料率」― 商品タイプごとの手数料率・最低利益率の表と、国ごとの ON/OFF。
//   国は上部の #globalRegion（ALL のときは使えない）。保存は「この表を保存」だけで、基本設定の Save とは別。
//   試算は表の今の内容で計算する（保存しなくてよい・値段も DB も変えない）。
//   「決済の実績」は直近N日の決済の集計（無い商品タイプは全期間で「古い」）。表を書き換えても変わらない。
//   「実績の候補」は実績を表に入れる率に直したもの（AU は ÷1.21。サーバーの category_fee.suggest_fee_rate）。
//   設定と候補の差が「印を付けるズレ」以上なら印：赤＝設定が低い（赤字の危険）、灰＝設定が高い（安全側）。
//   印の幅は国ごとに「この表を保存」で一緒に保存。表示だけで、値段には使わない。
//   「決済の実績から追加」は表に無い商品タイプだけを候補に出し、選んだものを表に足す（保存はしない・既存の行は書き換えない）。
//   値段の計算への適用は amazon/core/category_fee.py
// ==========================================

document.addEventListener("DOMContentLoaded", () => {
  const section = document.getElementById("category-fee-section");
  if (!section) return;

  const tbody = document.querySelector("#category-fee-rules tbody");
  const enabledEl = document.getElementById("category-fee-enabled");
  const msgEl = document.getElementById("category-fee-msg");
  const countryEl = document.getElementById("category-fee-country");
  const simSummaryEl = document.getElementById("category-fee-sim-summary");
  const gapEl = document.getElementById("category-fee-gap");
  const gapSummaryEl = document.getElementById("category-fee-gap-summary");
  const recentDaysEl = document.getElementById("category-fee-recent-days");
  const candEl = document.getElementById("category-fee-cand");
  const candBody = document.querySelector("#category-fee-cand-table tbody");
  const candNoteEl = document.getElementById("category-fee-cand-note");
  const candDiffOnlyEl = document.getElementById("category-fee-cand-diff-only");
  const candAllEl = document.getElementById("category-fee-cand-all");
  const UNKNOWN_TYPE = "（不明）";

  let country = "";
  let actuals = {};       // 決済の実績 {商品タイプ: {median, min, max, count, last_date, stale, suggested_fee_rate}}
  let baseFee = null;     // 基本設定の Amazon Fee
  let baseMin = null;     // 基本設定の Min Profit Margin

  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const toast = (msg, type) => window.showToast ? window.showToast(msg, type) : alert(msg);
  const setMsg = (text, color) => { msgEl.textContent = text || ""; msgEl.style.color = color || "#555"; };
  const num = (v) => (v === "" || v == null || isNaN(Number(v))) ? null : Number(v);
  const round1 = (v) => Math.round(v * 10) / 10;
  const gap = () => { const g = num(gapEl.value); return g == null || g < 0 ? 0.5 : g; };
  const actualOf = (pt) => actuals[(pt || "").trim().toUpperCase()];

  function actualHtml(productType) {
    const a = actualOf(productType);
    if (!a) return '<span style="color:#aaa;">—</span>';
    const range = a.min === a.max ? "" : `（${a.min}〜${a.max}%）`;
    const stale = a.stale ? ` <span style="color:#e65100;" title="直近の決済に無いので全期間の値">古い（最終 ${esc(a.last_date || "?")}）</span>` : "";
    return `<b>${esc(a.median)}%</b> <span style="color:#777;">${a.count}件${range}</span>${stale}`;
  }

  // 設定（fee）と候補（sugg）のズレの印。"red"＝設定が低い、"gray"＝設定が高い、""＝印なし
  function gapMark(fee, sugg) {
    if (fee == null || sugg == null) return "";
    const d = round1(sugg - fee);
    if (d >= gap() - 1e-9 && d > 0) return "red";
    if (-d >= gap() - 1e-9 && d < 0) return "gray";
    return "";
  }

  function updateRowMark(tr) {
    const a = actualOf(tr.querySelector(".cf-type").value);
    const cell = tr.querySelector(".cf-sugg");
    const sugg = a ? a.suggested_fee_rate : null;
    const fee = num(tr.querySelector(".cf-fee").value);
    const mark = gapMark(fee, sugg);
    tr.dataset.mark = mark;
    if (sugg == null) { cell.innerHTML = '<span style="color:#aaa;">—</span>'; return; }
    const d = fee == null ? "" : `（${sugg - fee > 0 ? "+" : ""}${round1(sugg - fee)}）`;
    if (mark === "red") {
      cell.innerHTML = `<span style="background:#c62828; color:#fff; padding:1px 6px; border-radius:3px;" title="設定が実績より低い（手数料を安く見積もっている）">${esc(sugg)}%${d}</span>`;
    } else if (mark === "gray") {
      cell.innerHTML = `<span style="background:#9e9e9e; color:#fff; padding:1px 6px; border-radius:3px;" title="設定が実績より高い（安全側）">${esc(sugg)}%${d}</span>`;
    } else {
      cell.innerHTML = `${esc(sugg)}%<span style="color:#777;">${d}</span>`;
    }
  }

  function updateMarks() {
    const trs = [...tbody.querySelectorAll("tr")];
    trs.forEach(updateRowMark);
    const red = trs.filter(tr => tr.dataset.mark === "red").length;
    const gray = trs.filter(tr => tr.dataset.mark === "gray").length;
    gapSummaryEl.innerHTML =
      `<span style="color:${red ? "#c62828" : "#555"}; font-weight:${red ? 700 : 400};">実績より低く設定している行：${red}件</span>` +
      `　<span style="color:#777;">実績より高く設定している行：${gray}件</span>`;
  }

  function rowHtml(r) {
    return `
      <tr>
        <td><input type="text" class="input cf-type" value="${esc(r.product_type)}" style="width:320px;"></td>
        <td><input type="number" class="input cf-fee" step="0.01" value="${esc(r.fee_rate)}" style="width:90px;"></td>
        <td><input type="number" class="input cf-min" step="0.01" value="${esc(r.min_profit_rate)}" style="width:90px;"></td>
        <td class="cf-actual" style="text-align:right;">${actualHtml(r.product_type)}</td>
        <td class="cf-sugg" style="text-align:right; white-space:nowrap;"></td>
        <td class="cf-live" style="text-align:right;"></td>
        <td class="cf-floor" style="text-align:right;"></td>
        <td class="cf-change" style="text-align:right;"></td>
        <td><button type="button" class="btn-blue cf-del">削除</button></td>
      </tr>`;
  }

  // 表を商品タイプの A→Z に並べ直す（読み込み時と「表に追加」のあと。入力中は動かさない。空の行は最後）
  function sortRows() {
    const key = (tr) => tr.querySelector(".cf-type").value.trim().toUpperCase();
    [...tbody.querySelectorAll("tr")]
      .sort((a, b) => {
        const ka = key(a), kb = key(b);
        if (!ka || !kb) return (ka ? 0 : 1) - (kb ? 0 : 1);
        return ka < kb ? -1 : ka > kb ? 1 : 0;
      })
      .forEach(tr => tbody.appendChild(tr));
  }

  function readRows() {
    return [...tbody.querySelectorAll("tr")].map(tr => ({
      product_type: tr.querySelector(".cf-type").value.trim().toUpperCase(),
      fee_rate: tr.querySelector(".cf-fee").value,
      min_profit_rate: tr.querySelector(".cf-min").value,
    })).filter(r => r.product_type);
  }

  function render(data) {
    actuals = data.actuals || {};
    baseFee = num(data.base_fee_rate);
    baseMin = num(data.base_min_profit_rate);
    if (data.recent_days) recentDaysEl.textContent = data.recent_days;
    enabledEl.checked = !!data.enabled;
    gapEl.value = data.gap_threshold != null ? data.gap_threshold : 0.5;
    tbody.innerHTML = (data.rows || []).map(rowHtml).join("");
    sortRows();
    simSummaryEl.textContent = "";
    updateMarks();
    if (candEl.style.display !== "none") renderCandidates();
  }

  function setDisabled(disabled) {
    section.querySelectorAll("input, button").forEach(el => { el.disabled = disabled; });
  }

  async function load(countryCode) {
    country = (countryCode || document.getElementById("globalRegion")?.value || "").toUpperCase();
    countryEl.textContent = country ? `（対象の国：${country}）` : "";
    tbody.innerHTML = "";
    gapSummaryEl.textContent = "";
    candEl.style.display = "none";
    if (!country || country === "ALL") {
      setDisabled(true);
      setMsg("上で国を選ぶと使えます");
      return;
    }
    setDisabled(false);
    setMsg("読み込み中…");
    try {
      const res = await fetch(`/pricing/category_fee?country_code=${encodeURIComponent(country)}&_=${Date.now()}`);
      const json = await res.json();
      if (json.status !== "success") throw new Error(json.message || "読み込みに失敗しました");
      render(json.data);
      setMsg("");
    } catch (e) {
      console.error("[category_fee] load", e);
      setMsg(e.message, "#c62828");
    }
  }

  // --- 決済の実績から追加（候補一覧） ---
  function candidates() {
    const inTable = new Set(readRows().map(r => r.product_type));
    return Object.entries(actuals)
      .filter(([pt, a]) => pt !== UNKNOWN_TYPE && !inTable.has(pt) && a.suggested_fee_rate != null)
      .map(([pt, a]) => ({ product_type: pt, ...a }))
      .sort((x, y) => y.count - x.count || x.product_type.localeCompare(y.product_type));
  }

  function renderCandidates() {
    const all = candidates();
    const diffOnly = candDiffOnlyEl.checked;
    const list = diffOnly && baseFee != null
      ? all.filter(c => Math.abs(round1(c.suggested_fee_rate - baseFee)) >= gap() - 1e-9)
      : all;
    candNoteEl.textContent =
      `基本設定：Amazon Fee ${baseFee ?? "?"}%・Min Profit Margin ${baseMin ?? "?"}%（追加する行の最低利益率はこの値）。` +
      `表に無い商品タイプ ${all.length}件のうち ${list.length}件を表示。`;
    candAllEl.checked = false;
    candBody.innerHTML = list.length ? list.map(c => {
      const range = c.min === c.max ? "" : `（${c.min}〜${c.max}%）`;
      const stale = c.stale ? ` <span style="color:#e65100;">古い（最終 ${esc(c.last_date || "?")}）</span>` : "";
      const d = baseFee == null ? "" : round1(c.suggested_fee_rate - baseFee);
      const dTxt = d === "" ? "" : `<span style="color:${d > 0 ? "#c62828" : "#777"};">（基本 ${d > 0 ? "+" : ""}${d}）</span>`;
      return `
        <tr>
          <td><input type="checkbox" class="cand-check" data-type="${esc(c.product_type)}"></td>
          <td>${esc(c.product_type)}</td>
          <td style="text-align:right;">${c.count}</td>
          <td style="text-align:right;"><b>${esc(c.median)}%</b> <span style="color:#777;">${range}</span>${stale}</td>
          <td style="text-align:right; white-space:nowrap;"><b>${esc(c.suggested_fee_rate)}%</b> ${dTxt}</td>
        </tr>`;
    }).join("") : '<tr><td colspan="5" style="color:#777;">表示する候補はありません</td></tr>';
  }

  document.getElementById("category-fee-from-actuals").addEventListener("click", () => {
    if (!country || country === "ALL") return;
    candEl.style.display = "";
    renderCandidates();
  });
  document.getElementById("category-fee-cand-close").addEventListener("click", () => { candEl.style.display = "none"; });
  candDiffOnlyEl.addEventListener("change", renderCandidates);
  candAllEl.addEventListener("change", () => {
    candBody.querySelectorAll(".cand-check").forEach(cb => { cb.checked = candAllEl.checked; });
  });

  document.getElementById("category-fee-cand-apply").addEventListener("click", () => {
    const picked = [...candBody.querySelectorAll(".cand-check:checked")].map(cb => cb.dataset.type);
    if (!picked.length) { toast("追加する商品タイプにチェックを入れてください", "error"); return; }
    const inTable = new Set(readRows().map(r => r.product_type));
    let added = 0;
    picked.forEach(pt => {
      const a = actuals[pt];
      if (!a || inTable.has(pt)) return;
      tbody.insertAdjacentHTML("beforeend", rowHtml({
        product_type: pt, fee_rate: a.suggested_fee_rate, min_profit_rate: baseMin ?? "",
      }));
      added++;
    });
    sortRows();
    updateMarks();
    renderCandidates();
    toast(`${added}件を表に追加しました（まだ保存されていません。確認して「この表を保存」を押してください）`, "success");
  });

  // --- 表の操作 ---
  document.getElementById("category-fee-add").addEventListener("click", () => {
    tbody.insertAdjacentHTML("beforeend", rowHtml({ product_type: "", fee_rate: "", min_profit_rate: "" }));
    updateMarks();
  });

  // 商品タイプ・手数料率を書き換えたら、その行の実績と印を出し直す
  tbody.addEventListener("input", (e) => {
    const tr = e.target.closest("tr");
    if (e.target.classList.contains("cf-type")) {
      tr.querySelector(".cf-actual").innerHTML = actualHtml(e.target.value);
    }
    if (e.target.classList.contains("cf-type") || e.target.classList.contains("cf-fee")) updateMarks();
  });

  tbody.addEventListener("click", (e) => {
    if (e.target.classList.contains("cf-del")) { e.target.closest("tr").remove(); updateMarks(); }
  });

  gapEl.addEventListener("input", () => {
    updateMarks();
    if (candEl.style.display !== "none") renderCandidates();
  });

  document.getElementById("category-fee-save").addEventListener("click", async () => {
    if (!country || country === "ALL") return;
    const enabled = enabledEl.checked;
    if (enabled && !confirm(`${country} でカテゴリ別手数料率を ON にします。表の商品タイプの出品は、次の TTL から値段が変わります。よろしいですか？`)) return;
    try {
      const res = await fetch("/pricing/category_fee", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ country_code: country, enabled, rows: readRows(), gap_threshold: gap() }),
      });
      const json = await res.json();
      if (json.status !== "success") throw new Error(json.message || "保存に失敗しました");
      render(json.data);
      document.dispatchEvent(new CustomEvent("zsss:categoryFeeSaved", { detail: { country_code: country } }));
      toast(`${country} のカテゴリ別手数料率を保存しました（${json.data.enabled ? "ON" : "OFF"}）`, "success");
    } catch (e) {
      console.error("[category_fee] save", e);
      toast(e.message, "error");
    }
  });

  document.getElementById("category-fee-simulate").addEventListener("click", async () => {
    if (!country || country === "ALL") return;
    setMsg("試算中…");
    try {
      const res = await fetch("/pricing/category_fee/simulate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ country_code: country, rows: readRows() }),
      });
      const json = await res.json();
      if (json.status !== "success") throw new Error(json.message || "試算に失敗しました");
      const d = json.data;
      const byType = Object.fromEntries((d.rows || []).map(r => [r.product_type, r]));
      tbody.querySelectorAll("tr").forEach(tr => {
        const r = byType[tr.querySelector(".cf-type").value.trim().toUpperCase()];
        tr.querySelector(".cf-live").textContent = r ? r.live.toLocaleString() : "";
        tr.querySelector(".cf-floor").textContent = r ? r.at_floor.toLocaleString() : "";
        const c = r ? r.change_pct : null;
        tr.querySelector(".cf-change").textContent = c == null ? "" : (c > 0 ? "+" : "") + c + "%";
      });
      simSummaryEl.textContent =
        `LIVE ${d.live_total.toLocaleString()}件のうち、対象 ${d.affected.toLocaleString()}件（最低価格で出品中 ${d.affected_at_floor.toLocaleString()}件）。` +
        `基本設定：Amazon Fee ${d.base_fee_rate}%・Min Profit Margin ${d.base_min_profit_rate}%。` +
        `最低価格で出品中の商品は、ほぼ「最低価格の変化」の分だけ値段が変わります。`;
      setMsg("");
    } catch (e) {
      console.error("[category_fee] simulate", e);
      setMsg(e.message, "#c62828");
    }
  });

  document.addEventListener("zsss:regionChanged", (e) => load(e.detail?.country_code));
  load();
});
