// ==========================================
// ファイル名: static/js/pricing_category_fee.js
// 目的: Pricing サブタブ「カテゴリー別手数料率」― 国ごとに、商品タイプ別の手数料率・最低利益率の表。
//   国は上部の #globalRegion（ALL のときは使えない）。保存は「この表を保存」だけで、基本設定の Save とは別。
//   - 値段に効くのは「適用」にチェックして保存した行だけ（国全体の ON/OFF は無い）
//   - 「現在の計算」は保存済みの状態で今その行に使われている率（適用中＝表、それ以外＝基本設定）
//   - 「決済の実績」は Amazon の手数料表と同じ基準（国ごとの税の仕組みはサーバーで直してある）。
//     判定：低い（赤・実績が表より高い＝赤字の危険）＞ 変わったかも（橙・最後の注文の率が真ん中の値と違う）＞ 高め（灰）＞ OK
//   - 判定の幅は国ごとに「この表を保存」で一緒に保存（表示だけ。値段には使わない）
//   - 試算は表の今の内容で全部の行を計算（適用していない行は「未適用」と出す。値段も DB も変えない）
//   - 「決済の実績から追加」は表に無い商品タイプだけを候補に出し、適用なし・未保存で表に足す（既存の行は書き換えない）
//   - 「履歴を見る」は保存のたびに残る採用履歴（見るだけ）
//   値段の計算への適用は amazon/core/category_fee.py
// ==========================================

document.addEventListener("DOMContentLoaded", () => {
  const section = document.getElementById("category-fee-section");
  if (!section) return;

  const $ = (id) => document.getElementById(id);
  const tbody = document.querySelector("#category-fee-rules tbody");
  const msgEl = $("category-fee-msg");
  const countryEl = $("category-fee-country");
  const baseEl = $("category-fee-base");
  const simSummaryEl = $("category-fee-sim-summary");
  const gapEl = $("category-fee-gap");
  const gapSummaryEl = $("category-fee-gap-summary");
  const recentDaysEl = $("category-fee-recent-days");
  const candEl = $("category-fee-cand");
  const candBody = document.querySelector("#category-fee-cand-table tbody");
  const candNoteEl = $("category-fee-cand-note");
  const candDiffOnlyEl = $("category-fee-cand-diff-only");
  const candAllEl = $("category-fee-cand-all");
  const histEl = $("category-fee-history");
  const histBody = document.querySelector("#category-fee-history-table tbody");
  const histTypeEl = $("category-fee-history-type");
  const histNoteEl = $("category-fee-history-note");
  const UNKNOWN_TYPE = "（不明）";

  let country = "";
  let actuals = {};    // {商品タイプ: {rate, min, max, count, raw_rate, last_rate, last_date, stale}}
  let saved = {};      // 保存済みの行 {商品タイプ: {fee_rate, min_profit_rate, applied, applied_at}}
  let baseFee = null;  // 基本設定の Amazon Fee
  let baseMin = null;  // 基本設定の Min Profit Margin
  let histRows = [];

  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const toast = (msg, type) => window.showToast ? window.showToast(msg, type) : alert(msg);
  const setMsg = (text, color) => { msgEl.textContent = text || ""; msgEl.style.color = color || "#555"; };
  const num = (v) => (v === "" || v == null || isNaN(Number(v))) ? null : Number(v);
  const round1 = (v) => Math.round(v * 10) / 10;
  const pct = (v) => v == null ? "—" : `${round1(Number(v))}%`;
  const gap = () => { const g = num(gapEl.value); return g == null || g < 0 ? 0.5 : g; };
  const typeOf = (tr) => tr.querySelector(".cf-type").value.trim().toUpperCase();
  const actualOf = (pt) => actuals[(pt || "").trim().toUpperCase()];
  const shortDate = (d) => d ? String(d).slice(5, 10).replace("-", "/") : "?";
  // DB の日時は UTC（"2026-12-07T02:58:26.123"）。この PC の時刻（日本時間）で出す
  const localDT = (iso, withTime) => {
    if (!iso) return "";
    const t = new Date(String(iso).replace(" ", "T").replace(/Z?$/, "Z"));
    if (isNaN(t)) return String(iso).slice(0, withTime ? 16 : 10);
    const p = (n) => String(n).padStart(2, "0");
    const d = `${t.getFullYear()}-${p(t.getMonth() + 1)}-${p(t.getDate())}`;
    return withTime ? `${d} ${p(t.getHours())}:${p(t.getMinutes())}` : d;
  };
  const sameNum = (a, b) => (a == null && b == null) || (a != null && b != null && Math.abs(a - b) < 1e-9);

  // --- 1行の表示 ---
  function actualHtml(pt) {
    const a = actualOf(pt);
    if (!a) return '<span style="color:#aaa;">—</span>';
    const range = a.min === a.max ? "" : `（${a.min}〜${a.max}%）`;
    const stale = a.stale ? ` <span style="color:#e65100;" title="直近の決済に無いので全期間の値">古い（最終 ${esc(a.last_date || "?")}）</span>` : "";
    const title = a.raw_rate != null && Math.abs(a.raw_rate - a.rate) >= 0.05 ? ` title="実際に引かれた率（税込み）：${a.raw_rate}%"` : "";
    return `<span${title}><b>${esc(a.rate)}%</b> <span style="color:#777;">${a.count}件${range}</span></span>${stale}`;
  }

  // 判定："low"（赤）/ "changed"（橙）/ "high"（灰）/ "ok" / ""（実績なし・率が空）
  function judge(pt, fee) {
    const a = actualOf(pt);
    if (!a || a.rate == null || fee == null) return { kind: "" };
    const g = gap() - 1e-9;
    const d = round1(a.rate - fee);
    if (d > 0 && d >= g) return { kind: "low", text: `低い：実績 ${a.rate}%` };
    // 最後の注文の率がいつもの率（真ん中の値）とズレていたら、Amazon が率を変えたかもしれない。
    // 表の率とは比べない（わざと高めにした行で毎回出ないように）
    if (!a.stale && a.last_rate != null && a.count > 1 && Math.abs(round1(a.last_rate - a.rate)) >= g) {
      return { kind: "changed", text: `変わったかも：最新 ${a.last_rate}%（${shortDate(a.last_date)}）` };
    }
    if (d < 0 && -d >= g) return { kind: "high", text: `高め：実績 ${a.rate}%` };
    return { kind: "ok", text: "OK" };
  }
  const JUDGE_STYLE = {
    low: "background:#c62828; color:#fff;",
    changed: "background:#ef6c00; color:#fff;",
    high: "background:#9e9e9e; color:#fff;",
    ok: "color:#2e7d32;",
  };

  function currentCalcHtml(pt) {
    const s = saved[pt];
    if (s && s.applied) {
      return `${pct(s.fee_rate ?? baseFee)} / ${pct(s.min_profit_rate ?? baseMin)} <span style="color:#1565c0; font-weight:700;">表</span>`;
    }
    return `<span style="color:#777;">${pct(baseFee)} / ${pct(baseMin)} 基本</span>`;
  }

  function updateRow(tr) {
    const pt = typeOf(tr);
    const fee = num(tr.querySelector(".cf-fee").value);
    tr.querySelector(".cf-actual").innerHTML = actualHtml(pt);
    tr.querySelector(".cf-current").innerHTML = currentCalcHtml(pt);
    const j = judge(pt, fee);
    tr.dataset.judge = j.kind;
    tr.querySelector(".cf-judge").innerHTML = j.kind
      ? `<span style="${JUDGE_STYLE[j.kind]} padding:1px 6px; border-radius:3px; white-space:nowrap;">${esc(j.text)}</span>`
      : '<span style="color:#aaa;">—</span>';
    const s = saved[pt];
    tr.querySelector(".cf-applied-at").textContent = s && s.applied && s.applied_at ? localDT(s.applied_at, false) : "";
    // 保存済みと違う行に「未保存」
    const applied = tr.querySelector(".cf-apply").checked;
    const min = num(tr.querySelector(".cf-min").value);
    const dirty = !s || s.applied !== applied || !sameNum(num(s.fee_rate), fee) || !sameNum(num(s.min_profit_rate), min);
    tr.querySelector(".cf-dirty").textContent = pt && dirty ? "未保存" : "";
  }

  function updateAll() {
    const trs = [...tbody.querySelectorAll("tr")];
    trs.forEach(updateRow);
    const n = (k) => trs.filter(tr => tr.dataset.judge === k).length;
    const low = n("low"), changed = n("changed"), high = n("high");
    gapSummaryEl.innerHTML =
      `<span style="color:${low ? "#c62828" : "#555"}; font-weight:${low ? 700 : 400};">低い（実績より安く見積もり）：${low}件</span>` +
      `　<span style="color:${changed ? "#ef6c00" : "#555"}; font-weight:${changed ? 700 : 400};">変わったかも：${changed}件</span>` +
      `　<span style="color:#777;">高め：${high}件</span>`;
  }

  function rowHtml(r) {
    return `
      <tr>
        <td style="text-align:center;"><input type="checkbox" class="cf-apply" ${r.applied ? "checked" : ""}></td>
        <td class="cf-current" style="white-space:nowrap;"></td>
        <td><input type="text" class="input cf-type" value="${esc(r.product_type)}" style="width:300px;">
            <div class="cf-dirty" style="font-size:11px; color:#ef6c00;"></div></td>
        <td><input type="number" class="input cf-fee" step="0.1" value="${esc(r.fee_rate)}" style="width:80px;"></td>
        <td><input type="number" class="input cf-min" step="0.1" value="${esc(r.min_profit_rate)}" style="width:80px;"></td>
        <td class="cf-actual" style="text-align:right; white-space:nowrap;"></td>
        <td class="cf-judge"></td>
        <td class="cf-applied-at" style="white-space:nowrap; color:#555;"></td>
        <td class="cf-live" style="text-align:right;"></td>
        <td class="cf-floor" style="text-align:right;"></td>
        <td class="cf-change" style="text-align:right; white-space:nowrap;"></td>
        <td><button type="button" class="btn-blue cf-del">削除</button></td>
      </tr>`;
  }

  // 表を商品タイプの A→Z に並べ直す（読み込み時と「表に追加」のあと。入力中は動かさない。空の行は最後）
  function sortRows() {
    [...tbody.querySelectorAll("tr")]
      .sort((a, b) => {
        const ka = typeOf(a), kb = typeOf(b);
        if (!ka || !kb) return (ka ? 0 : 1) - (kb ? 0 : 1);
        return ka < kb ? -1 : ka > kb ? 1 : 0;
      })
      .forEach(tr => tbody.appendChild(tr));
  }

  function readRows() {
    return [...tbody.querySelectorAll("tr")].map(tr => ({
      product_type: typeOf(tr),
      fee_rate: tr.querySelector(".cf-fee").value,
      min_profit_rate: tr.querySelector(".cf-min").value,
      applied: tr.querySelector(".cf-apply").checked,
    })).filter(r => r.product_type);
  }

  function render(data) {
    actuals = data.actuals || {};
    baseFee = num(data.base_fee_rate);
    baseMin = num(data.base_min_profit_rate);
    saved = Object.fromEntries((data.rows || []).map(r => [r.product_type, r]));
    if (data.recent_days) recentDaysEl.textContent = data.recent_days;
    baseEl.textContent = `基本設定：Amazon Fee ${pct(baseFee)}・Min Profit Margin ${pct(baseMin)}`;
    gapEl.value = data.gap_threshold != null ? data.gap_threshold : 0.5;
    tbody.innerHTML = (data.rows || []).map(rowHtml).join("");
    sortRows();
    simSummaryEl.textContent = "";
    updateAll();
    if (candEl.style.display !== "none") renderCandidates();
  }

  function setDisabled(disabled) {
    section.querySelectorAll("input, button, select").forEach(el => { el.disabled = disabled; });
  }

  async function load(countryCode) {
    country = (countryCode || $("globalRegion")?.value || "").toUpperCase();
    countryEl.textContent = country ? `対象の国：${country}` : "";
    tbody.innerHTML = "";
    gapSummaryEl.textContent = "";
    baseEl.textContent = "";
    candEl.style.display = "none";
    histEl.style.display = "none";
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
      .filter(([pt, a]) => pt !== UNKNOWN_TYPE && !inTable.has(pt) && a.rate != null)
      .map(([pt, a]) => ({ product_type: pt, ...a }))
      .sort((x, y) => y.count - x.count || x.product_type.localeCompare(y.product_type));
  }

  function renderCandidates() {
    const all = candidates();
    const list = candDiffOnlyEl.checked && baseFee != null
      ? all.filter(c => Math.abs(round1(c.rate - baseFee)) >= gap() - 1e-9)
      : all;
    candNoteEl.textContent =
      `追加した行の手数料率は決済の実績、最低利益率は基本設定の ${pct(baseMin)} が入ります。` +
      `表に無い商品タイプ ${all.length}件のうち ${list.length}件を表示。`;
    candAllEl.checked = false;
    candBody.innerHTML = list.length ? list.map(c => {
      const range = c.min === c.max ? "" : `（${c.min}〜${c.max}%）`;
      const stale = c.stale ? ` <span style="color:#e65100;">古い（最終 ${esc(c.last_date || "?")}）</span>` : "";
      const d = baseFee == null ? null : round1(c.rate - baseFee);
      const dTxt = d == null ? "" : `<span style="color:${d > 0 ? "#c62828" : "#777"};">${d > 0 ? "+" : ""}${d}</span>`;
      return `
        <tr>
          <td><input type="checkbox" class="cand-check" data-type="${esc(c.product_type)}"></td>
          <td>${esc(c.product_type)}</td>
          <td style="text-align:right;">${c.count}</td>
          <td style="text-align:right;"><b>${esc(c.rate)}%</b> <span style="color:#777;">${range}</span>${stale}</td>
          <td style="text-align:right;">${dTxt}</td>
        </tr>`;
    }).join("") : '<tr><td colspan="5" style="color:#777;">表示する候補はありません</td></tr>';
  }

  $("category-fee-from-actuals").addEventListener("click", () => {
    if (!country || country === "ALL") return;
    candEl.style.display = "";
    renderCandidates();
  });
  $("category-fee-cand-close").addEventListener("click", () => { candEl.style.display = "none"; });
  candDiffOnlyEl.addEventListener("change", renderCandidates);
  candAllEl.addEventListener("change", () => {
    candBody.querySelectorAll(".cand-check").forEach(cb => { cb.checked = candAllEl.checked; });
  });

  $("category-fee-cand-apply").addEventListener("click", () => {
    const picked = [...candBody.querySelectorAll(".cand-check:checked")].map(cb => cb.dataset.type);
    if (!picked.length) { toast("追加する商品タイプにチェックを入れてください", "error"); return; }
    const inTable = new Set(readRows().map(r => r.product_type));
    let added = 0;
    picked.forEach(pt => {
      const a = actuals[pt];
      if (!a || inTable.has(pt)) return;
      tbody.insertAdjacentHTML("beforeend", rowHtml({
        product_type: pt, fee_rate: a.rate, min_profit_rate: baseMin ?? "", applied: false,
      }));
      added++;
    });
    sortRows();
    updateAll();
    renderCandidates();
    toast(`${added}件を表に追加しました（適用なし・まだ保存されていません）`, "success");
  });

  // --- 採用履歴 ---
  const ACTION_LABEL = { add: "行を追加", delete: "行を削除", apply: "適用開始", unapply: "適用解除", change: "率の変更" };
  const fromTo = (o, n) => sameNum(num(o), num(n)) ? pct(n) : `${pct(o)} → ${pct(n)}`;

  function renderHistory() {
    const t = histTypeEl.value;
    const list = t ? histRows.filter(r => r.product_type === t) : histRows;
    histNoteEl.textContent = `${list.length}件（新しい順）`;
    histBody.innerHTML = list.length ? list.map(r => {
      const fee = r.action === "add" ? pct(r.new_fee_rate) : r.action === "delete" ? pct(r.old_fee_rate) : fromTo(r.old_fee_rate, r.new_fee_rate);
      const min = r.action === "add" ? pct(r.new_min_profit_rate) : r.action === "delete" ? pct(r.old_min_profit_rate) : fromTo(r.old_min_profit_rate, r.new_min_profit_rate);
      const color = r.action === "apply" ? "#1565c0" : r.action === "unapply" || r.action === "delete" ? "#777" : "#333";
      const actual = r.actual_rate == null ? "—" : `${r.actual_rate}%（${r.actual_count}件）`;
      return `<tr><td style="white-space:nowrap;">${esc(localDT(r.created_at, true))}</td>
        <td>${esc(r.product_type)}</td><td style="color:${color}; font-weight:700;">${esc(ACTION_LABEL[r.action] || r.action)}</td>
        <td>${fee}</td><td>${min}</td><td>${actual}</td></tr>`;
    }).join("") : '<tr><td colspan="6" style="color:#777;">履歴はまだありません（保存すると残ります）</td></tr>';
  }

  $("category-fee-history-btn").addEventListener("click", async () => {
    if (!country || country === "ALL") return;
    histEl.style.display = "";
    histNoteEl.textContent = "読み込み中…";
    try {
      const res = await fetch(`/pricing/category_fee/history?country_code=${encodeURIComponent(country)}&_=${Date.now()}`);
      const json = await res.json();
      if (json.status !== "success") throw new Error(json.message || "履歴の読み込みに失敗しました");
      histRows = json.data.rows || [];
      const keep = histTypeEl.value;
      const types = [...new Set(histRows.map(r => r.product_type))].sort();
      histTypeEl.innerHTML = '<option value="">すべて</option>' + types.map(t => `<option value="${esc(t)}">${esc(t)}</option>`).join("");
      histTypeEl.value = types.includes(keep) ? keep : "";
      renderHistory();
    } catch (e) {
      console.error("[category_fee] history", e);
      histNoteEl.textContent = e.message;
    }
  });
  histTypeEl.addEventListener("change", renderHistory);
  $("category-fee-history-close").addEventListener("click", () => { histEl.style.display = "none"; });

  // --- 表の操作 ---
  $("category-fee-add").addEventListener("click", () => {
    tbody.insertAdjacentHTML("beforeend", rowHtml({ product_type: "", fee_rate: "", min_profit_rate: "", applied: false }));
    updateAll();
  });

  $("category-fee-unapply-all").addEventListener("click", () => {
    tbody.querySelectorAll(".cf-apply").forEach(cb => { cb.checked = false; });
    updateAll();
    toast("全部の適用を外しました（「この表を保存」を押すと、この国は全部基本設定に戻ります）", "success");
  });

  tbody.addEventListener("input", (e) => {
    if (e.target.matches(".cf-type, .cf-fee, .cf-min")) updateAll();
  });
  tbody.addEventListener("change", (e) => {
    if (e.target.matches(".cf-apply")) updateAll();
  });
  tbody.addEventListener("click", (e) => {
    if (e.target.classList.contains("cf-del")) { e.target.closest("tr").remove(); updateAll(); }
  });

  gapEl.addEventListener("input", () => {
    updateAll();
    if (candEl.style.display !== "none") renderCandidates();
  });

  $("category-fee-save").addEventListener("click", async () => {
    if (!country || country === "ALL") return;
    const rows = readRows();
    const newlyApplied = rows.filter(r => r.applied && !(saved[r.product_type] && saved[r.product_type].applied)).length;
    const changedApplied = rows.filter(r => {
      const s = saved[r.product_type];
      return r.applied && s && s.applied && (!sameNum(num(s.fee_rate), num(r.fee_rate)) || !sameNum(num(s.min_profit_rate), num(r.min_profit_rate)));
    }).length;
    if ((newlyApplied || changedApplied) &&
        !confirm(`${country}：適用を始める行 ${newlyApplied}件・適用中で率を変えた行 ${changedApplied}件があります。` +
                 `これらの商品タイプの出品は、次の TTL から値段が変わります。保存しますか？`)) return;
    try {
      const res = await fetch("/pricing/category_fee", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ country_code: country, rows, gap_threshold: gap() }),
      });
      const json = await res.json();
      if (json.status !== "success") throw new Error(json.message || "保存に失敗しました");
      render(json.data);
      document.dispatchEvent(new CustomEvent("zsss:categoryFeeSaved", { detail: { country_code: country } }));
      const nApplied = (json.data.rows || []).filter(r => r.applied).length;
      toast(`${country} のカテゴリー別手数料率を保存しました（適用中 ${nApplied}件）`, "success");
      if (histEl.style.display !== "none") $("category-fee-history-btn").click();
    } catch (e) {
      console.error("[category_fee] save", e);
      toast(e.message, "error");
    }
  });

  $("category-fee-simulate").addEventListener("click", async () => {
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
        const r = byType[typeOf(tr)];
        tr.querySelector(".cf-live").textContent = r ? r.live.toLocaleString() : "";
        tr.querySelector(".cf-floor").textContent = r ? r.at_floor.toLocaleString() : "";
        const c = r && r.change_pct != null ? round1(r.change_pct) : null;
        const applied = tr.querySelector(".cf-apply").checked;
        tr.querySelector(".cf-change").innerHTML = c == null ? "" :
          applied ? `${c > 0 ? "+" : ""}${c}%` : `<span style="color:#999;">${c > 0 ? "+" : ""}${c}%（未適用）</span>`;
      });
      simSummaryEl.textContent =
        `LIVE ${d.live_total.toLocaleString()}件のうち、表の商品タイプ ${d.affected.toLocaleString()}件（最低価格で出品中 ${d.affected_at_floor.toLocaleString()}件）。` +
        `「最低価格の変化」は基本設定（Amazon Fee ${d.base_fee_rate}%・Min Profit Margin ${d.base_min_profit_rate}%）と比べた変化で、` +
        `最低価格で出品中の商品は、適用するとほぼこの分だけ値段が変わります。`;
      setMsg("");
    } catch (e) {
      console.error("[category_fee] simulate", e);
      setMsg(e.message, "#c62828");
    }
  });

  document.addEventListener("zsss:regionChanged", (e) => load(e.detail?.country_code));
  load();
});
