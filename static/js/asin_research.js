// ==========================================
// ファイル名: static/js/asin_research.js
// 目的: 分析タブ「ASIN リサーチ」
//   バッチ（名前＋調べる国）に ASIN を入れ（バイヤー履歴 / CSV）、裏で Amazon から取って、
//   今出品したらいくらで出て利益が出るかを ASIN ごと・商品タイプ別・ブランド別に見る。
//   出品・Pre とは別。中身は amazon/services/asin_research_service.py、API は amazon/routes/routes_asin_research.py
// ==========================================

document.addEventListener("DOMContentLoaded", () => {
  const section = document.getElementById("asin-research-section");
  if (!section) return;

  const $ = (id) => document.getElementById(id);
  const msgEl = $("ar-msg");
  const batchSel = $("ar-batch");
  const table = $("ar-table");
  let batches = [];
  let items = [];
  let batch = null;
  let progress = {};
  let estimate = { unfetched: 0, all: 0 };
  let view = "items";
  let sort = { key: "sold_count", dir: -1 };
  let pollTimer = null;

  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v) => (v == null || v === "" ? "" : Number(v).toLocaleString());
  const money = (v) => (v == null ? "" : Number(v).toFixed(2));
  const pct = (v) => (v == null ? "" : Number(v).toFixed(1) + "%");
  const setMsg = (text, color) => { msgEl.textContent = text || ""; msgEl.style.color = color || "#555"; };
  const DOMAIN = { AU: "com.au", CA: "ca", US: "com", SG: "sg", JP: "co.jp", UK: "co.uk", DE: "de" };

  async function api(url, opts) {
    const res = await fetch(url, opts);
    let json;
    try { json = await res.json(); } catch (e) { throw new Error(`サーバーの返事が読めません（${res.status}）`); }
    if (json.status !== "success") throw new Error(json.message || "失敗しました");
    return json.data;
  }
  const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

  // --- 判定 ---
  const fetched = (it) => !!it.fetched_at;
  const isOk = (it) => fetched(it) && !(it.ng_codes || []).length && it.list_price != null;
  const canWin = (it) => isOk(it) && (it.region_lowest == null || it.min_price <= it.region_lowest + 0.005);

  // --- ▼ バッチ ▼ ---
  async function loadBatches(selectId) {
    try {
      const d = await api(`/research/batches?_=${Date.now()}`);
      batches = d.batches || [];
      $("ar-new-country").innerHTML = (d.countries || []).map(c => `<option value="${esc(c.country_code)}">${esc(c.country_code)}</option>`).join("")
        || `<option value="">（出品先の国がありません）</option>`;
      const keep = selectId || batchSel.value;
      batchSel.innerHTML = batches.length
        ? batches.map(b => `<option value="${b.id}">${esc(b.name)}（${esc(b.country_code)}・${num(b.item_count)}件・取得 ${num(b.fetched_count)}）${b.running ? " 取得中" : ""}</option>`).join("")
        : `<option value="">（バッチがありません。右で作ってください）</option>`;
      if (keep && batches.some(b => String(b.id) === String(keep))) batchSel.value = String(keep);
      await loadItems();
    } catch (e) {
      console.error("[asin_research] batches", e);
      setMsg(e.message, "#c62828");
    }
  }

  async function loadItems() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    const id = batchSel.value;
    if (!id) { batch = null; items = []; progress = {}; render(); updateButtons(); return; }
    try {
      const d = await api(`/research/batches/${id}/items?_=${Date.now()}`);
      batch = d.batch; items = d.items || []; progress = d.progress || {};
      if (d.ng_labels) window.__arNgLabels = d.ng_labels;
      estimate = { unfetched: d.estimate_unfetched_min || 0, all: d.estimate_all_min || 0 };
      fillPtypes();
      render();
      updateButtons();
      showProgress();
      if (progress.running) pollTimer = setTimeout(loadItems, 15000);
    } catch (e) {
      console.error("[asin_research] items", e);
      setMsg(e.message, "#c62828");
    }
  }

  function updateButtons() {
    const running = !!progress.running;
    const has = !!batch;
    $("ar-fetch").disabled = !has || running;
    $("ar-fetch-all").disabled = !has || running;
    $("ar-recalc").disabled = !has || running;
    $("ar-import-history").disabled = !has || running;
    $("ar-import-csv").disabled = !has || running;
    $("ar-export").disabled = !has;
    $("ar-batch-delete").disabled = !has || running;
    $("ar-stop").disabled = !running;
    const unf = items.filter(i => !fetched(i)).length;
    $("ar-fetch").textContent = running ? "取得中..." : `まだ取っていない分を取る（${num(unf)}件・約${estimate.unfetched}分）`;
    $("ar-fetch-all").textContent = `全部取り直す（${num(items.length)}件・約${estimate.all}分）`;
  }

  function showProgress() {
    const p = progress || {};
    if (p.running) {
      setMsg(p.total == null ? "取得を始めています…" : `取得中… ${num(p.done)} / ${num(p.total)} 件（${esc(p.started_at)} 開始）${p.stop_requested ? "・停止します（束の切れ目で止まります）" : ""}`);
    } else if (p.error) {
      setMsg(`取得が止まりました：${p.error}`, "#c62828");
    } else if (p.stopped) {
      setMsg(`停止しました（${num(p.done)} 件まで取得・${p.finished_at}）`);
    } else if (p.finished_at) {
      setMsg(`取得完了（${num(p.done)} 件・${p.finished_at}）`);
    } else {
      setMsg(batch ? `${batch.country_code}・${num(items.length)}件` : "");
    }
  }

  function fillPtypes() {
    const sel = $("ar-filter-ptype");
    const keep = sel.value;
    const types = [...new Set(items.map(i => i.product_type).filter(Boolean))].sort();
    sel.innerHTML = `<option value="">商品タイプ：全部</option>` + types.map(t => `<option value="${esc(t)}">${esc(t)}</option>`).join("");
    if (types.includes(keep)) sel.value = keep;
  }

  // --- ▼ 絞り込み ▼ ---
  function filtered() {
    const q = $("ar-q").value.trim().toLowerCase();
    const minSold = Number($("ar-min-sold").value || 0);
    const st = $("ar-filter-state").value;
    const ls = $("ar-filter-listing").value;
    const pt = $("ar-filter-ptype").value;
    return items.filter(it => {
      if (q && ![it.asin, it.jp_title, it.region_title, it.source_name, it.brand].some(v => (v || "").toLowerCase().includes(q))) return false;
      if (minSold && (it.sold_count || 0) < minSold) return false;
      if (st === "ok" && !isOk(it)) return false;
      if (st === "win" && !canWin(it)) return false;
      if (st === "ng" && !(fetched(it) && (it.ng_codes || []).length)) return false;
      if (st === "unfetched" && fetched(it)) return false;
      if (ls === "none" && it.listing_status) return false;
      if (ls === "LIVE" && it.listing_status !== "LIVE") return false;
      if (ls === "other" && !(it.listing_status && it.listing_status !== "LIVE")) return false;
      if (pt && it.product_type !== pt) return false;
      return true;
    });
  }

  // --- ▼ 表 ▼ ---
  const ITEM_COLS = [
    ["asin", "ASIN"], ["name", "商品名"], ["brand", "ブランド"], ["product_type", "商品タイプ"],
    ["sold_count", "売れた回数", "num"], ["last_sold", "最後に売れた日"], ["sold_markets", "マーケット"],
    ["region_rank", "順位", "num"], ["home_price", "仕入値(円)", "num"], ["billable_weight", "請求重量kg", "num"],
    ["region_lowest", "最安", "num"], ["region_buybox", "カート価格", "num"], ["region_offer_count", "出品者数", "num"],
    ["min_price", "最低出品価格", "num"], ["list_price", "出品価格", "num"], ["profit_rate", "利益率", "num"],
    ["profit_jpy", "利益(円)", "num"], ["lowest_profit_rate", "最安で売った利益率", "num"],
    ["fee_rate", "手数料率", "num"], ["judge", "判定"], ["listing_status", "今の出品"],
  ];
  const GROUP_COLS = [
    ["key", "名前"], ["asins", "ASIN数", "num"], ["sold", "売れた回数の合計", "num"], ["fetched", "取得済み", "num"],
    ["ok", "出せる", "num"], ["win", "最安以下で出せる", "num"], ["ok_rate", "出せる割合", "num"],
    ["med_profit", "利益率の中央値（出せる分）", "num"], ["sum_profit", "利益の合計(円・1個ずつ)", "num"],
    ["live", "今 LIVE", "num"], ["top_ng", "多い理由"],
  ];

  function itemVal(it, key) {
    if (key === "name") return it.jp_title || it.region_title || it.source_name || "";
    if (key === "judge") return !fetched(it) ? 0 : canWin(it) ? 3 : isOk(it) ? 2 : 1;
    return it[key];
  }

  function median(arr) {
    if (!arr.length) return null;
    const s = [...arr].sort((a, b) => a - b);
    const m = Math.floor(s.length / 2);
    return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
  }

  function groups(rows, keyName) {
    const map = new Map();
    rows.forEach(it => {
      const k = (it[keyName] || "").trim() || "（不明）";
      if (!map.has(k)) map.set(k, { key: k, asins: 0, sold: 0, fetched: 0, ok: 0, win: 0, profits: [], sum_profit: 0, live: 0, ng: {} });
      const g = map.get(k);
      g.asins++; g.sold += it.sold_count || 0;
      if (fetched(it)) g.fetched++;
      if (isOk(it)) {
        g.ok++;
        if (it.profit_rate != null) g.profits.push(Number(it.profit_rate));
        g.sum_profit += Number(it.profit_jpy || 0);
      }
      if (canWin(it)) g.win++;
      if (it.listing_status === "LIVE") g.live++;
      if (fetched(it)) (it.ng_codes || []).forEach(c => { g.ng[c] = (g.ng[c] || 0) + 1; });
    });
    const labels = window.__arNgLabels || {};
    return [...map.values()].map(g => {
      const top = Object.entries(g.ng).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([c, n]) => `${labels[c] || c} ${n}`).join(" / ");
      return { ...g, ok_rate: g.fetched ? Math.round(g.ok / g.fetched * 1000) / 10 : null, med_profit: median(g.profits), top_ng: top };
    });
  }

  function sortRows(rows, getter) {
    const { key, dir } = sort;
    return rows.sort((a, b) => {
      const va = getter(a, key), vb = getter(b, key);
      const ea = va == null || va === "", eb = vb == null || vb === "";
      if (ea && eb) return 0;
      if (ea) return 1;
      if (eb) return -1;
      if (typeof va === "number" || typeof vb === "number") return (Number(va) - Number(vb)) * dir;
      return String(va).localeCompare(String(vb)) * dir;
    });
  }

  // ASIN 欄は Pre/ALL と同じ：ASIN を押すとコピー（listing_common.js の .asin-cell 共通処理）、
  // 下の JP / 出品先の国ボタンでそれぞれの Amazon の商品ページを開く
  function asinCell(asin, country, dom) {
    const a = esc(asin);
    return `<strong class="asin-cell" data-asin="${a}" style="color:#007bff; cursor:pointer; text-decoration:underline;">${a}</strong>
      <div style="margin-top:3px;">
        <a href="https://www.amazon.co.jp/dp/${a}" target="_blank" rel="noopener" style="text-decoration:none;"><button type="button"
          style="margin-right:4px; padding:1px 7px; font-size:12px; border:1px solid #f1c694; border-radius:4px; background:#f7f1ea; cursor:pointer;">JP</button></a><a
          href="https://www.amazon.${dom}/dp/${a}" target="_blank" rel="noopener" style="text-decoration:none;"><button type="button"
          style="padding:1px 7px; font-size:12px; border:1px solid #62c0f7; border-radius:4px; background:#62c0f7; color:#fff; cursor:pointer;">${esc(country)}</button></a>
      </div>`;
  }

  function head(cols) {
    table.querySelector("thead").innerHTML = "<tr>" + cols.map(([k, label]) =>
      `<th data-key="${k}">${esc(label)}${sort.key === k ? (sort.dir > 0 ? " ▲" : " ▼") : ""}</th>`).join("") + "</tr>";
  }

  function render() {
    const rows = filtered();
    const country = batch ? batch.country_code : "";
    const dom = DOMAIN[country] || "com";
    const okN = rows.filter(isOk).length, winN = rows.filter(canWin).length, fN = rows.filter(fetched).length;
    $("ar-count").textContent = batch ? `${num(rows.length)} / ${num(items.length)} 件` : "";
    $("ar-summary").innerHTML = batch
      ? `取得済み <b>${num(fN)}</b>　出せる <b class="ar-ok">${num(okN)}</b>　うち最安以下で出せる <b class="ar-ok">${num(winN)}</b>　`
        + `（${esc(country)} の今の設定で計算。値段は取得した時点のもの${batch.fetched_at ? "" : ""}）`
      : "";

    if (view === "items") {
      head(ITEM_COLS);
      const list = sortRows(rows.slice(), itemVal);
      const LIMIT = 3000;
      table.querySelector("tbody").innerHTML = list.slice(0, LIMIT).map(it => {
        const name = itemVal(it, "name");
        const judge = !fetched(it) ? `<span style="color:#999;">未取得</span>`
          : canWin(it) ? `<span class="ar-ok">出せる・最安以下</span>`
          : isOk(it) ? `<span class="ar-ok">出せる</span>`
          : `<span class="ar-ng">${esc(it.ng_labels || "出せない")}</span>`;
        const prColor = it.profit_rate == null ? "" : it.profit_rate < 0 ? ' style="color:#c62828;"' : "";
        return `<tr${it.error_message ? ` title="${esc(it.error_message)}"` : ""}>
          <td>${asinCell(it.asin, country, dom)}</td>
          <td style="max-width:300px; overflow:hidden; text-overflow:ellipsis;" title="${esc(name)}">${esc(name)}</td>
          <td>${esc(it.brand)}</td><td>${esc(it.product_type)}</td>
          <td class="num">${num(it.sold_count)}</td><td>${esc(it.last_sold)}</td><td>${esc(it.sold_markets)}</td>
          <td class="num" title="${esc(it.region_group)}">${num(it.region_rank)}</td>
          <td class="num">${num(it.home_price == null ? null : Math.round(it.home_price))}</td>
          <td class="num">${it.billable_weight == null ? "" : Number(it.billable_weight).toFixed(2)}</td>
          <td class="num">${money(it.region_lowest)}</td><td class="num">${money(it.region_buybox)}</td>
          <td class="num">${num(it.region_offer_count)}</td>
          <td class="num">${money(it.min_price)}</td><td class="num"><b>${money(it.list_price)}</b></td>
          <td class="num"${prColor}>${pct(it.profit_rate)}</td><td class="num"${prColor}>${num(it.profit_jpy)}</td>
          <td class="num"${it.lowest_profit_rate != null && it.lowest_profit_rate < 0 ? ' style="color:#c62828;"' : ""}>${pct(it.lowest_profit_rate)}</td>
          <td class="num">${it.fee_rate == null ? "" : Number(it.fee_rate) + "%"}</td>
          <td>${judge}</td><td>${esc(it.listing_status || "")}</td>
        </tr>`;
      }).join("") + (list.length > LIMIT ? `<tr><td colspan="${ITEM_COLS.length}" style="color:#777;">ほか ${num(list.length - LIMIT)} 件（絞り込んでください）</td></tr>` : "")
        || `<tr><td colspan="${ITEM_COLS.length}" style="color:#777;">${batch ? "該当なし" : "バッチを作ってください"}</td></tr>`;
    } else {
      head(GROUP_COLS);
      const g = sortRows(groups(rows, view), (r, k) => r[k]);
      table.querySelector("tbody").innerHTML = g.map(r => `
        <tr>
          <td>${esc(r.key)}</td><td class="num">${num(r.asins)}</td><td class="num">${num(r.sold)}</td>
          <td class="num">${num(r.fetched)}</td><td class="num ar-ok">${num(r.ok)}</td><td class="num">${num(r.win)}</td>
          <td class="num">${r.ok_rate == null ? "" : r.ok_rate + "%"}</td>
          <td class="num"${r.med_profit != null && r.med_profit < 0 ? ' style="color:#c62828;"' : ""}>${pct(r.med_profit)}</td>
          <td class="num">${num(Math.round(r.sum_profit))}</td><td class="num">${num(r.live)}</td>
          <td style="font-size:11px; color:#777;">${esc(r.top_ng)}</td>
        </tr>`).join("") || `<tr><td colspan="${GROUP_COLS.length}" style="color:#777;">該当なし</td></tr>`;
    }
  }

  // --- ▼ 操作 ▼ ---
  table.querySelector("thead").addEventListener("click", (e) => {
    const th = e.target.closest("th");
    if (!th) return;
    const k = th.dataset.key;
    sort = sort.key === k ? { key: k, dir: -sort.dir } : { key: k, dir: (k === "asin" || k === "name" || k === "key" || k === "brand" || k === "product_type") ? 1 : -1 };
    render();
  });

  section.querySelectorAll(".ar-view-btn").forEach(btn => btn.addEventListener("click", () => {
    section.querySelectorAll(".ar-view-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    view = btn.dataset.view;
    sort = view === "items" ? { key: "sold_count", dir: -1 } : { key: "sold", dir: -1 };
    render();
  }));

  ["ar-q", "ar-min-sold"].forEach(id => $(id).addEventListener("input", render));
  ["ar-filter-state", "ar-filter-listing", "ar-filter-ptype"].forEach(id => $(id).addEventListener("change", render));
  batchSel.addEventListener("change", loadItems);

  $("ar-new-create").addEventListener("click", async () => {
    const name = $("ar-new-name").value.trim();
    const cc = $("ar-new-country").value;
    if (!name) { setMsg("名前を入れてください", "#c62828"); return; }
    if (!cc) { setMsg("国を選んでください", "#c62828"); return; }
    try {
      const d = await post("/research/batches", { name, country_code: cc });
      $("ar-new-name").value = "";
      await loadBatches(d.id);
      setMsg(`「${name}」（${cc}）を作りました。次に ASIN を入れてください`);
    } catch (e) { setMsg(e.message, "#c62828"); }
  });

  $("ar-batch-delete").addEventListener("click", async () => {
    if (!batch) return;
    if (!confirm(`バッチ「${batch.name}」（${num(items.length)}件）を消します。\n取得した結果も消えます（出品には影響しません）。よろしいですか？`)) return;
    try {
      await post(`/research/batches/${batch.id}/delete`);
      await loadBatches();
      setMsg("消しました");
    } catch (e) { setMsg(e.message, "#c62828"); }
  });

  $("ar-import-history").addEventListener("click", async () => {
    if (!batch) return;
    const markets = [...section.querySelectorAll(".ar-market:checked")].map(c => c.value);
    if (!markets.length) { setMsg("売れたマーケットを1つ以上選んでください", "#c62828"); return; }
    const btn = $("ar-import-history");
    btn.disabled = true; btn.textContent = "読み込み中...";
    try {
      const d = await post(`/research/batches/${batch.id}/import_history`, { markets, since: $("ar-since").value });
      await loadBatches(batch.id);
      setMsg(`バイヤー履歴 ${num(d.orders)} 件の注文 → ${num(d.asins)} ASIN（新しく ${num(d.added)}・更新 ${num(d.updated)}）`);
    } catch (e) { setMsg(e.message, "#c62828"); }
    finally { btn.textContent = "バイヤー履歴から読み込む"; updateButtons(); }
  });

  $("ar-import-csv").addEventListener("click", async () => {
    if (!batch) return;
    const f = $("ar-csv-file").files[0];
    if (!f) { setMsg("CSV ファイルを選んでください", "#c62828"); return; }
    const btn = $("ar-import-csv");
    btn.disabled = true; btn.textContent = "読み込み中...";
    try {
      const fd = new FormData();
      fd.append("file", f);
      const d = await api(`/research/batches/${batch.id}/import_csv`, { method: "POST", body: fd });
      $("ar-csv-file").value = "";
      await loadBatches(batch.id);
      setMsg(`CSV → ${num(d.asins)} ASIN（新しく ${num(d.added)}・更新 ${num(d.updated)}${d.bad_rows ? `・ASIN でない行 ${num(d.bad_rows)}` : ""}）`);
    } catch (e) { setMsg(e.message, "#c62828"); }
    finally { btn.textContent = "CSV を読み込む"; updateButtons(); }
  });

  $("ar-export").addEventListener("click", () => {
    if (batch) window.location.href = `/research/batches/${batch.id}/export`;
  });

  async function startFetch(all) {
    if (!batch) return;
    const n = all ? items.length : items.filter(i => !fetched(i)).length;
    if (!n) { setMsg("取る ASIN がありません"); return; }
    const min = all ? estimate.all : estimate.unfetched;
    if (!confirm(`${batch.country_code} の ${num(n)} 件を Amazon から取ります（約${min}分）。\n出品・Pre には何も変わりません。始めますか？`)) return;
    try {
      await post(`/research/batches/${batch.id}/fetch`, { all });
      progress = { running: true };
      updateButtons();
      setMsg("取得を始めています…");
      setTimeout(loadItems, 3000);
    } catch (e) { setMsg(e.message, "#c62828"); }
  }
  $("ar-fetch").addEventListener("click", () => startFetch(false));
  $("ar-fetch-all").addEventListener("click", () => startFetch(true));

  $("ar-stop").addEventListener("click", async () => {
    if (!batch) return;
    try {
      await post(`/research/batches/${batch.id}/stop`);
      setMsg("停止します（今の束が終わったら止まります）");
    } catch (e) { setMsg(e.message, "#c62828"); }
  });

  $("ar-recalc").addEventListener("click", async () => {
    if (!batch) return;
    const btn = $("ar-recalc");
    btn.disabled = true; btn.textContent = "計算中...";
    try {
      const d = await post(`/research/batches/${batch.id}/recalc`);
      await loadItems();
      setMsg(`${num(d.count)} 件を今の設定で計算し直しました`);
    } catch (e) { setMsg(e.message, "#c62828"); }
    finally { btn.textContent = "再計算"; updateButtons(); }
  });

  // サブタブを開いたときに読む（ページを開いただけでは読まない）
  let loaded = false;
  document.querySelector('.st-subtab-btn[data-target="analysis-pane-research"]')?.addEventListener("click", () => {
    if (!loaded) { loaded = true; loadBatches(); }
  });
  window.__arNgLabels = {
    BLACKLIST_BRAND: "ブランドNG", BLACKLIST_ASIN: "ASIN NG", NG_WORD: "NGワード", SIZE_LIMIT: "サイズ上限",
    SHIP_RATIO: "送料比率", NO_CATALOG: "寸法なし", NO_SHIP_RATE: "送料表外", NO_JP_OFFER: "JP出品なし",
    JP_FILTERED: "仕入条件に合うJP出品なし",
    JP_NOT_FOUND: "JPに無い", REGION_NOT_FOUND: "出品先に無い", MAX_PRICE: "上限価格超え",
    COMPETITOR_RATIO: "他社より高すぎ", NOT_FETCHED: "未取得",
  };
});
