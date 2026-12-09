// ==========================================
// ファイル名: static/js/login_accounts.js
// 目的: ☰ メニューの「パスワード変更」と、管理者 > ログインアカウント
// サーバー: auth/routes_auth.py（/auth/change_password, /auth/accounts...）
// ==========================================
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const toast = (m, t) => (window.showToast ? window.showToast(m, t) : alert(m));
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.status !== "ok") throw new Error(data.message || `エラー（${res.status}）`);
    return data;
  }

  // ---------- パスワード変更（全員） ----------
  function openPwModal() {
    ["pw-current", "pw-new", "pw-new2"].forEach((id) => { $(id).value = ""; });
    $("pw-change-error").textContent = "";
    $("pw-change-modal").style.display = "flex";
    $("pw-current").focus();
  }
  function closePwModal() { $("pw-change-modal").style.display = "none"; }

  async function savePassword() {
    const cur = $("pw-current").value, nw = $("pw-new").value, nw2 = $("pw-new2").value;
    const err = $("pw-change-error");
    if (!cur) { err.textContent = "今のパスワードを入れてください"; return; }
    if (nw.length < 8) { err.textContent = "新しいパスワードは 8 文字以上にしてください"; return; }
    if (nw !== nw2) { err.textContent = "新しいパスワードが2回とも同じになっていません"; return; }
    const btn = $("pw-save-btn");
    btn.disabled = true; btn.textContent = "変更中...";
    try {
      await postJson("/auth/change_password", { current_password: cur, new_password: nw });
      closePwModal();
      toast("パスワードを変更しました", "success");
    } catch (e) {
      err.textContent = e.message;
    } finally {
      btn.disabled = false; btn.textContent = "変更する";
    }
  }

  // ---------- ログインアカウント（管理者） ----------
  let state = { accounts: [], codes: [], envCodes: [], me: null };
  let editingId = null;   // null = 追加

  async function loadAccounts() {
    const tbody = document.querySelector("#la-table tbody");
    try {
      const res = await fetch("/auth/accounts");
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.status !== "ok") throw new Error(data.message || `エラー（${res.status}）`);
      state = { accounts: data.accounts, codes: data.country_codes, envCodes: data.environment_country_codes, me: data.me };
      renderTable();
    } catch (e) {
      tbody.innerHTML = `<tr><td colspan="8" style="color:#c62828;">読み込めませんでした：${esc(e.message)}</td></tr>`;
    }
  }

  function fmtTime(s) {
    if (!s) return "-";
    const d = new Date(s.endsWith("Z") || s.includes("+") ? s : s + "Z");
    return isNaN(d) ? s : d.toLocaleString("ja-JP", { hour12: false });
  }

  function renderTable() {
    const tbody = document.querySelector("#la-table tbody");
    tbody.innerHTML = state.accounts.map((a, i) => {
      const me = a.id === state.me;
      const active = a.status === "active";
      const job = a.listing_job || {};
      const running = !!job.running;
      let jobLine = "";
      if (job.message) {
        const per = (job.results || []).map((r) => `${esc(r.country)} ${r.sent}件${r.error ? "（失敗）" : ""}`).join(" / ");
        jobLine = `<div class="la-job">${esc(job.message)}${per ? "：" + per : ""}</div>`;
      }
      let ops = `<button type="button" class="la-edit">編集</button>
          <button type="button" class="la-pw">パスワード再設定</button>`;
      if (!me && active) ops += '<button type="button" class="la-off-btn">無効にする</button>';
      if (!me && !active) {
        ops += `<button type="button" class="la-on-btn" ${running ? "disabled" : ""}>有効に戻す</button>
          <button type="button" class="la-danger la-dellist-btn" ${running || !a.listed_count ? "disabled" : ""}
            title="${a.listed_count ? "" : "出品中の商品はありません"}">${running ? "取り下げ中..." : "出品商品 Delete 実行"}</button>
          <button type="button" class="la-danger la-purge-btn" ${running ? "disabled" : ""}>アカウント完全削除</button>`;
      }
      return `<tr class="${active ? "" : "la-disabled"}" data-id="${a.id}">
        <td>${i + 1}</td>
        <td>${a.id}</td>
        <td>${esc(a.email)}${me ? ' <span style="color:#888;">（自分）</span>' : ""}</td>
        <td>${esc(a.user_display_name || "")}</td>
        <td><span class="la-badge ${a.role === "admin" ? "la-admin" : "la-user"}">${a.role === "admin" ? "管理者" : "一般"}</span></td>
        <td>${esc(a.countries.join(", "))}</td>
        <td><span class="la-badge ${active ? "la-on" : "la-off"}">${active ? "有効" : "無効"}</span></td>
        <td>${a.listed_count || 0}</td>
        <td>${esc(fmtTime(a.last_login_at))}</td>
        <td>${ops}${jobLine}</td>
      </tr>`;
    }).join("") || '<tr><td colspan="10">アカウントがありません</td></tr>';

    // 取り下げが動いている間は、15秒ごとに読み直して進み具合を出す
    clearTimeout(pollTimer);
    if (state.accounts.some((a) => a.listing_job && a.listing_job.running)) {
      pollTimer = setTimeout(loadAccounts, 15000);
    }
  }
  let pollTimer = null;

  function renderCountries(selected) {
    const sel = new Set(selected || []);
    $("la-countries").innerHTML = state.codes.map((c) => {
      const env = state.envCodes.includes(c);
      return `<label class="${env ? "la-env" : ""}" title="${env ? "この環境にあるマーケット" : ""}">
        <input type="checkbox" value="${esc(c)}" ${sel.has(c) ? "checked" : ""}> ${esc(c)}</label>`;
    }).join("");
  }

  function openForm(acc) {
    editingId = acc ? acc.id : null;
    $("la-form-title").textContent = acc ? `アカウントを編集（ID ${acc.id}）` : "アカウントを追加";
    $("la-email").value = acc ? acc.email : "";
    $("la-name").value = acc ? (acc.user_display_name || "") : "";
    document.querySelectorAll('input[name="la-role"]').forEach((r) => { r.checked = r.value === (acc ? acc.role : "user"); });
    renderCountries(acc ? acc.countries : state.envCodes);
    $("la-pw").value = "";
    $("la-pw-row").style.display = acc ? "none" : "";
    $("la-form").style.display = "";
    $("la-email").focus();
  }
  function closeForm() { $("la-form").style.display = "none"; editingId = null; }

  async function saveForm() {
    const body = {
      email: $("la-email").value.trim(),
      user_display_name: $("la-name").value.trim(),
      role: document.querySelector('input[name="la-role"]:checked')?.value,
      countries: [...$("la-countries").querySelectorAll("input:checked")].map((i) => i.value),
    };
    if (editingId == null) {
      body.password = $("la-pw").value;
      if (body.password.length < 8) { toast("パスワードは 8 文字以上にしてください", "error"); return; }
    }
    const btn = $("la-save-btn");
    btn.disabled = true;
    try {
      if (editingId == null) await postJson("/auth/accounts", body);
      else await postJson(`/auth/accounts/${editingId}/update`, body);
      toast(editingId == null ? "アカウントを追加しました" : "保存しました", "success");
      closeForm();
      await loadAccounts();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function onTableClick(e) {
    const tr = e.target.closest("tr[data-id]");
    if (!tr) return;
    const acc = state.accounts.find((a) => a.id === Number(tr.dataset.id));
    if (!acc) return;

    if (e.target.closest(".la-edit")) { openForm(acc); return; }

    if (e.target.closest(".la-pw")) {
      const pw = window.prompt(`${acc.email} の新しいパスワード（8文字以上）`, "");
      if (pw === null) return;
      if (pw.length < 8) { toast("パスワードは 8 文字以上にしてください", "error"); return; }
      try {
        await postJson(`/auth/accounts/${acc.id}/password`, { password: pw });
        toast("パスワードを再設定しました", "success");
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    if (e.target.closest(".la-dellist-btn")) {
      if (!window.confirm(
        `${acc.email}（ID ${acc.id}）の出品 ${acc.listed_count}件 を Amazon から取り下げます。\n` +
        "取り下げを送れた分は、この画面の出品データからも消えます。元に戻せません。よろしいですか？")) return;
      try {
        await postJson(`/auth/accounts/${acc.id}/delete_listings`, {});
        toast("取り下げを始めました", "success");
        await loadAccounts();
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    if (e.target.closest(".la-purge-btn")) {
      let msg = `${acc.email}（ID ${acc.id}）のアカウントを完全に削除します。\n` +
        "このアカウントのデータ（出品・注文・設定など）を書き出して保存してから、全部消します。元に戻せません。";
      if (acc.listed_count) {
        msg += `\n\n⚠ まだ出品が ${acc.listed_count}件 残っています。Amazon に出品が残り、値段も更新されないまま売れ続けます。` +
          "セラーセントラルでの対応が必要です。";
      }
      if (!window.confirm(msg + "\n\nよろしいですか？")) return;
      const typed = window.prompt(`最後の確認です。削除するアカウントの ID（${acc.id}）を入力してください`, "");
      if (typed === null) return;
      if (typed.trim() !== String(acc.id)) { toast("ID が一致しないので中止しました", "error"); return; }
      try {
        const r = await postJson(`/auth/accounts/${acc.id}/purge`, { confirm_id: typed.trim() });
        toast(`削除しました（${r.deleted_rows}行。書き出し：${r.backup_file}）`, "success");
        await loadAccounts();
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    const off = e.target.closest(".la-off-btn"), on = e.target.closest(".la-on-btn");
    if (off || on) {
      const status = off ? "disabled" : "active";
      const msg = off
        ? `${acc.email} を無効にします。\nログインできなくなり、このアカウントの TTL など裏の処理もすぐ止まります。` +
          (acc.live_count ? `\n出品中 ${acc.live_count}件 は Amazon に残り、値段は更新されなくなります。` : "") +
          "\nよろしいですか？"
        : `${acc.email} を有効に戻します。ログインと TTL などの処理が再開します。よろしいですか？`;
      if (!window.confirm(msg)) return;
      try {
        await postJson(`/auth/accounts/${acc.id}/status`, { status });
        toast(off ? "無効にしました" : "有効に戻しました", "success");
        await loadAccounts();
      } catch (err) { toast(err.message, "error"); }
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    // パスワード変更
    document.querySelector('#user-dropdown .menuitem[data-action="change-password"]')
      ?.addEventListener("click", openPwModal);
    $("pw-cancel-btn")?.addEventListener("click", closePwModal);
    $("pw-save-btn")?.addEventListener("click", savePassword);
    $("pw-change-modal")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") savePassword();
      if (e.key === "Escape") closePwModal();
    });

    // ログインアカウント（管理者タブがある時だけ）
    if (!$("la-table")) return;
    let loaded = false;
    document.querySelector('.st-subtab-btn[data-target="admin-pane-login-accounts"]')
      ?.addEventListener("click", () => { if (!loaded) { loaded = true; loadAccounts(); } });
    $("la-add-btn").addEventListener("click", () => openForm(null));
    $("la-cancel-btn").addEventListener("click", closeForm);
    $("la-save-btn").addEventListener("click", saveForm);
    $("la-table").addEventListener("click", onTableClick);
  });
})();
