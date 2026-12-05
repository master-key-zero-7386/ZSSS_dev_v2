// ==========================================
// ファイル名: static/js/foep_stats.js
// 目的: 分析タブ「カート取得状況」― カートを取れる価格（FOEP）
//   ボタンで裏の取得を始め（/pricing/foep/start）、保存済みの結果を分類して出す（/pricing/foep）。
//   取得中は10秒ごとに進み具合を取り直す。国は上部の #globalRegion（ALL は不可）。
//   中身は amazon/services/foep_service.py
// ==========================================

document.addEventListener("DOMContentLoaded", () => {
  const section = document.getElementById("foep-section");
  if (!section) return;

  const msgEl = document.getElementById("foep-msg");
  const btnAll = document.getElementById("foep-start-all");
  const btnTry = document.getElementById("foep-start-try");
  const btnRefresh = document.getElementById("foep-refresh");
  let country = "";
  let pollTimer = null;

  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v) => (v == null ? "" : Number(v).toLocaleString());
  const money = (v) => (v == null ? "—" : Number(v).toFixed(2));
  const setMsg = (text, color) => { msgEl.textContent = text || ""; msgEl.style.color = color || "#555"; };

  const CLASSES = [
    ["A", "今の価格でカート圏内", "出品価格 ≤ カートを取れる価格。値段は問題なし"],
    ["B", "値下げでカートが取れる", "最低出品価格 ≤ カートを取れる価格 < 出品価格。利益の下限を守ったまま下げられる"],
    ["C", "下げても赤字", "カートを取れる価格 < 最低出品価格。値段では勝てない"],
    ["D", "カートの対象外", "自分の出品（または商品）がカートの対象外。値段を下げても取れない"],
    ["E", "競合なし・取得できず", "競合がいない、出品が見つからない、エラーなど"],
  ];

  function setRunning(running) {
    btnAll.disabled = running;
    btnTry.disabled = running;
    btnAll.textContent = running ? "取得中..." : "カート価格を取得（全件）";
  }

  function render(d) {
    const fetched = d.fetched_count || 0;
    document.querySelector("#foep-counts tbody").innerHTML = CLASSES.map(([k, label, note]) => `
      <tr${k === "B" ? ' style="background:#e8f5e9;"' : ""}>
        <td><b>${k}. ${esc(label)}</b></td>
        <td style="font-size:12px; color:#555;">${esc(note)}</td>
        <td style="text-align:right;"><b>${num(d.counts[k])}</b></td>
        <td style="text-align:right;">${fetched ? (Math.round(d.counts[k] / fetched * 1000) / 10) + "%" : "—"}</td>
      </tr>`).join("") + `
      <tr><td colspan="2" style="color:#777;">まだ取っていない出品</td><td style="text-align:right;">${num(d.not_fetched)}</td><td></td></tr>`;

    const st = Object.entries(d.status_counts || {}).map(([k, v]) => `${k}: ${num(v)}`).join(" / ");
    document.getElementById("foep-status").textContent =
      `LIVE ${num(d.live_count)}件中 ${num(fetched)}件取得済み` +
      (d.fetched_from ? `（取得日時 ${d.fetched_from} 〜 ${d.fetched_to}）` : "") +
      (st ? `　Amazon の判定: ${st}` : "");

    const rows = d.b_list || [];
    document.querySelector("#foep-b-list tbody").innerHTML = rows.length
      ? rows.map(r => `
          <tr>
            <td><a href="https://www.amazon.${country === "AU" ? "com.au" : country === "CA" ? "ca" : "com"}/dp/${esc(r.asin)}" target="_blank" rel="noopener">${esc(r.asin)}</a></td>
            <td style="max-width:360px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${esc(r.title)}">${esc(r.title)}</td>
            <td style="text-align:right;">${money(r.final_price)}${r.manual ? ' <span style="color:#c62828; font-size:11px;">手動</span>' : ""}</td>
            <td style="text-align:right;"><b>${money(r.foep)}</b></td>
            <td style="text-align:right;">${r.gap_pct == null ? "—" : "-" + r.gap_pct + "%"}</td>
            <td style="text-align:right;">${money(r.min_price)}</td>
            <td style="text-align:right;">${money(r.current_featured_price)}</td>
          </tr>`).join("") +
        (d.b_total > rows.length ? `<tr><td colspan="7" style="color:#777;">ほか ${num(d.b_total - rows.length)} 件</td></tr>` : "")
      : `<tr><td colspan="7" style="color:#777;">該当なし</td></tr>`;
  }

  function showProgress(p) {
    if (!p || (!p.running && !p.finished_at)) return "";
    if (p.running) {
      return p.total == null ? "取得を始めています…" : `取得中… ${num(p.done)} / ${num(p.total)} 件（${esc(p.started_at)} 開始）`;
    }
    if (p.error) return `取得が止まりました：${p.error}`;
    return `取得完了（${num(p.done)} 件・${p.finished_at}）`;
  }

  async function load(countryCode) {
    country = (countryCode || document.getElementById("globalRegion")?.value || "").toUpperCase();
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    section.querySelectorAll("tbody").forEach(tb => { tb.innerHTML = ""; });
    document.getElementById("foep-status").textContent = "";
    if (!country || country === "ALL") {
      setRunning(false);
      setMsg("上で国を選ぶと出ます");
      return;
    }
    try {
      const res = await fetch(`/pricing/foep?country_code=${encodeURIComponent(country)}&_=${Date.now()}`);
      const json = await res.json();
      if (json.status !== "success") throw new Error(json.message || "集計に失敗しました");
      const d = json.data;
      render(d);
      const p = d.progress || {};
      setRunning(!!p.running);
      const progressText = showProgress(p);
      setMsg(progressText || `対象の国：${country}`, p.error ? "#c62828" : "#555");
      if (p.running) pollTimer = setTimeout(() => load(country), 10000);
    } catch (e) {
      console.error("[foep] load", e);
      setRunning(false);
      setMsg(e.message, "#c62828");
    }
  }

  async function start(limit) {
    if (!country || country === "ALL") { setMsg("上で国を選んでください", "#c62828"); return; }
    const what = limit ? `${country} の先頭 ${limit} 件` : `${country} の出品中の全件`;
    if (!confirm(`${what}のカート価格を Amazon から取得します。\n出品価格は変わりません。始めますか？`)) return;
    setRunning(true);
    setMsg("取得を始めています…");
    try {
      const res = await fetch("/pricing/foep/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ country_code: country, limit: limit || null }),
      });
      const json = await res.json();
      if (json.status !== "success") throw new Error(json.message || "開始できませんでした");
      setTimeout(() => load(country), 2000);
    } catch (e) {
      console.error("[foep] start", e);
      setRunning(false);
      setMsg(e.message, "#c62828");
    }
  }

  btnAll.addEventListener("click", () => start(null));
  btnTry.addEventListener("click", () => start(40));
  btnRefresh.addEventListener("click", () => load(country));
  document.addEventListener("zsss:regionChanged", (e) => load(e.detail?.country_code));
  load();
});
