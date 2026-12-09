// ==========================================
// ファイル名: static/js/table_fit.js
// 目的: 横に長い表に「合わせる」ボタンを自動で付ける（注文管理タブ・分析タブ）。
//   押すと、表だけを縮めて今のブラウザの幅に全列を収める（発注管理の「合わせる」と同じ考え方）。
//   もう一度押すと元の大きさ。ON/OFF は表ごとにブラウザに覚えさせる。
//   見た目だけで、データ・計算・保存には触らない。
//
// - 対象: ROOT_IDS の中の <table> のうち、横スクロールする入れ物（overflow-x: auto/scroll）の中にあるもの
// - ボタンは「はみ出している時」か「合わせる ON の時」だけ出す
// - 自前のボタンがある表（発注管理）は SKIP_TABLE_IDS で外す
// - 表の中身・幅・タブ表示が変わるたびに計り直す
// - 他の画面にも付けたくなったら ROOT_IDS にそのタブの id を足すだけ
// ==========================================
(function () {
  "use strict";

  const ROOT_IDS = ["orbit", "analysis"];
  const SKIP_TABLE_IDS = new Set(["orbit-dispatch-table"]);
  const STORE_PREFIX = "tableFit:";
  const managed = new Map();   // table → { box, btn, wrapper, key }

  function scrollBoxOf(table) {
    for (let el = table.parentElement; el && !ROOT_IDS.includes(el.id); el = el.parentElement) {
      const ox = getComputedStyle(el).overflowX;
      if (ox === "auto" || ox === "scroll") return el;
    }
    return null;
  }

  function keyOf(table, wrapper) {
    return STORE_PREFIX + (table.id || wrapper.id || (table.className || "table").split(" ").join("."));
  }

  function isOn(key) {
    try { return localStorage.getItem(key) === "1"; } catch (e) { return false; }
  }

  function setOn(key, on) {
    try { on ? localStorage.setItem(key, "1") : localStorage.removeItem(key); } catch (e) { /* 覚えられなくても動く */ }
  }

  // 表の上に横スクロールバー（.orbit-top-scroll）がある画面は、その上にボタンを置き、バーの幅も合わせる
  function topScrollOf(wrapper) {
    const prev = wrapper.previousElementSibling;
    return prev && prev.classList.contains("orbit-top-scroll") ? prev : null;
  }

  function attach(table) {
    if (managed.has(table) || SKIP_TABLE_IDS.has(table.id) || table.closest("[data-no-table-fit]")) return;
    const wrapper = scrollBoxOf(table);
    if (!wrapper || wrapper.dataset.tableFitAttached) return;
    wrapper.dataset.tableFitAttached = "1";

    const box = document.createElement("div");
    box.className = "table-fit-bar";
    box.style.cssText = "display:none; justify-content:flex-end; margin:2px 0;";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "table-fit-btn";
    btn.style.cssText = "font-size:12px; padding:2px 10px; cursor:pointer;";
    btn.title = "表を今の画面の幅に収めます（もう一度押すと元の大きさ）";
    box.appendChild(btn);
    const anchor = topScrollOf(wrapper) || wrapper;
    anchor.parentNode.insertBefore(box, anchor);

    const key = keyOf(table, wrapper);
    const item = { box, btn, wrapper, key };
    managed.set(table, item);
    btn.addEventListener("click", () => {
      setOn(key, !isOn(key));
      fit(table);
    });

    if (window.ResizeObserver) {
      const ro = new ResizeObserver(() => schedule(table));
      ro.observe(wrapper);
      ro.observe(table);
    }
    fit(table);
  }

  function fit(table) {
    const item = managed.get(table);
    if (!item) return;
    const { box, btn, wrapper, key } = item;
    if (!table.isConnected) { box.remove(); managed.delete(table); return; }

    const on = isOn(key);
    table.style.zoom = "";
    const avail = wrapper.clientWidth;
    const natural = table.scrollWidth;
    // タブが隠れている間は幅0なので触らない（表示された時に ResizeObserver から計り直す）
    if (avail <= 0) return;

    const overflowing = natural > avail + 1;
    let ratio = 1;
    if (on && overflowing) ratio = Math.floor((avail / natural) * 1000) / 1000;
    if (ratio < 1) {
      table.style.zoom = String(ratio);
      // 枠線や文字の丸めで縮み方がぴったり比例しないので、縮めた後に計り直して、はみ出しが無くなるまで詰める
      for (let i = 0; i < 5; i++) {
        const over = wrapper.scrollWidth - wrapper.clientWidth;
        if (over <= 0) break;
        ratio = Math.floor(ratio * (avail / (avail + over + 2)) * 1000) / 1000;
        table.style.zoom = String(ratio);
      }
    }

    box.style.display = (overflowing || on) ? "flex" : "none";
    btn.textContent = on ? `元に戻す（${Math.round(ratio * 100)}%）` : "合わせる";

    const top = topScrollOf(wrapper);
    if (top && top.firstElementChild) {
      top.firstElementChild.style.width = `${Math.ceil(table.getBoundingClientRect().width)}px`;
    }
  }

  const pending = new Set();
  let timer = null;
  function schedule(table) {
    pending.add(table);
    if (timer) return;
    // requestAnimationFrame は画面が裏に回っている間止まるので、setTimeout で計り直す
    timer = setTimeout(() => {
      timer = null;
      const list = Array.from(pending);
      pending.clear();
      list.forEach(fit);
    }, 50);
  }

  function scan(root) {
    root.querySelectorAll("table").forEach(attach);
    managed.forEach((_, t) => schedule(t));
  }

  function init() {
    ROOT_IDS.forEach((id) => {
      const root = document.getElementById(id);
      if (!root) return;
      scan(root);
      // 表は後から JS で描かれるので、中身が変わったら探し直す（まとめて1回）
      let scanTimer = null;
      new MutationObserver(() => {
        clearTimeout(scanTimer);
        scanTimer = setTimeout(() => scan(root), 150);
      }).observe(root, { childList: true, subtree: true });
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
