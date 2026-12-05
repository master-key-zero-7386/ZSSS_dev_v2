// =====================================================
// ファイル名: static/js/admin/admin_tools.js
// 目的:管理者用ツール類
// =====================================================

// --- ▼ SECTION 01: 初期読込（全部まとめる） ▼ ---
document.addEventListener("DOMContentLoaded", () => {
    fetch("/admin/get_bg_scan_settings")
        .then(res => res.json())
        .then(data => {
            console.log("TTL:", data.ttl_sleep_sec);
            if (data.status !== "ok") return;

            document.getElementById("bg_scan_interval_min").value = data.interval_min;
            document.getElementById("bg_scan_limit").value        = data.scan_limit;
            document.getElementById("ttl_sleep_sec").value        = data.ttl_sleep_sec ?? 0.2;
            document.getElementById("first_asin_sleep_sec").value = data.first_asin_sleep_sec ?? 1.0;

            // ▼ TTL項目別 上限件数を画面に表示
            document.getElementById("ttl_limit_home_pricing").value   = data.ttl_limit_home_pricing;
            document.getElementById("ttl_limit_region_pricing").value = data.ttl_limit_region_pricing;
            document.getElementById("ttl_limit_home_catalog").value   = data.ttl_limit_home_catalog;
            document.getElementById("ttl_limit_region_catalog").value = data.ttl_limit_region_catalog;

            // ▼ API種別ごとのsleep・旧ハードコード値
            document.getElementById("ttl_sleep_sec_catalog").value = data.ttl_sleep_sec_catalog ?? 0.2;
            document.getElementById("ttl_sleep_sec_pricing").value = data.ttl_sleep_sec_pricing ?? 0.2;
            document.getElementById("ttl_batch_interval_sec_pricing").value = data.ttl_batch_interval_sec_pricing ?? 10;
            document.getElementById("ttl_cycle_sleep_sec").value   = data.ttl_cycle_sleep_sec ?? 3;
            document.getElementById("api_block_sec").value         = data.api_block_sec ?? 8;

            // ▼ REGIONCHECK専用の巡回設定
            document.getElementById("regioncheck_interval_min").value = data.regioncheck_interval_min;
            document.getElementById("regioncheck_scan_limit").value   = data.regioncheck_scan_limit;
        });

  // --- ▼ SECTION 02: ▼ First 巡回設定 保存（時間 + LIMIT） ▼ ---
  document.getElementById("save_bg_scan_interval")?.addEventListener("click", () => {

    // ① 巡回間隔（分）
    const intervalEl = document.getElementById("bg_scan_interval_min");
    const intervalVal = Number(intervalEl.value);

    if (!intervalVal || intervalVal <= 0) {
      alert("巡回間隔は 0.1 以上を入力してください");
      return;
    }

    // ② 巡回件数 LIMIT
    const limitEl = document.getElementById("bg_scan_limit");
    const limitVal = Number(limitEl.value);

    if (!limitVal || limitVal <= 0) {
      alert("巡回件数は 1 以上を入力してください");
      return;
    }

    // ③ ASIN間 追加Sleep（旧ハードコード）
    const firstAsinSleepEl = document.getElementById("first_asin_sleep_sec");
    const firstAsinSleepVal = Number(firstAsinSleepEl.value);

    if (firstAsinSleepVal < 0) {
      alert("ASIN間 追加Sleep は 0 以上を入力してください");
      return;
    }

    // ④ 保存API呼び出し
    fetch("/admin/save_bg_scan_settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        interval_min: intervalVal,
        scan_limit: limitVal,
        first_asin_sleep_sec: firstAsinSleepVal
      })
    })
      .then(res => res.json())
      .then(data => {
        if (data.status === "ok") {
          showToast("FIRST Cycle 保存完了", "success")
        } else {
          showToast("保存失敗", "error")
        }
      })
      .catch(() => {
        document.getElementById("bg_scan_interval_msg").textContent = "通信エラー";
      });
  });

  // --- ▼ SECTION 03: TTL 保存 ▼ ---
  document.getElementById("save_ttl_settings")?.addEventListener("click", () => {

    const ttlEl = document.getElementById("ttl_sleep_sec");
    const ttlVal = Number(ttlEl.value);

    if (ttlVal < 0) {
      alert("TTL Sleep は 0 以上");
      return;
    }

    // ▼ 4つの上限件数を取得
    const homePriceLimit   = Number(document.getElementById("ttl_limit_home_pricing").value);
    const regionPriceLimit = Number(document.getElementById("ttl_limit_region_pricing").value);
    const homeCatalogLimit = Number(document.getElementById("ttl_limit_home_catalog").value);
    const regionCatalogLimit = Number(document.getElementById("ttl_limit_region_catalog").value);

    // ▼ API種別ごとのsleep・旧ハードコード値を取得
    const catalogSleepVal = Number(document.getElementById("ttl_sleep_sec_catalog").value);
    const pricingSleepVal = Number(document.getElementById("ttl_sleep_sec_pricing").value);
    const cycleSleepVal   = Number(document.getElementById("ttl_cycle_sleep_sec").value);
    const blockSecVal     = Number(document.getElementById("api_block_sec").value);
    const batchIntervalVal = Number(document.getElementById("ttl_batch_interval_sec_pricing").value);

    if (catalogSleepVal < 0 || pricingSleepVal < 0 || cycleSleepVal < 0 || blockSecVal < 0) {
      alert("sleep秒数・ブロック秒数は 0 以上を入力してください");
      return;
    }
    // Amazon の上限は 10秒に1回。これより短いと 429 になるので止める
    if (!(batchIntervalVal >= 10)) {
      alert("価格まとめ取りの間隔は 10 秒以上を入力してください（Amazon の上限が10秒に1回のため）");
      return;
    }

    fetch("/admin/save_bg_scan_settings", {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        ttl_sleep_sec: ttlVal,
        ttl_limit_home_pricing: homePriceLimit,
        ttl_limit_region_pricing: regionPriceLimit,
        ttl_limit_home_catalog: homeCatalogLimit,
        ttl_limit_region_catalog: regionCatalogLimit,
        ttl_sleep_sec_catalog: catalogSleepVal,
        ttl_sleep_sec_pricing: pricingSleepVal,
        ttl_batch_interval_sec_pricing: batchIntervalVal,
        ttl_cycle_sleep_sec: cycleSleepVal,
        api_block_sec: blockSecVal
      })
    })
    .then(res => res.json())
    .then(data => {
      if (data.status === "ok") {
        showToast("TTL TIME 保存完了", "success")
      } else {
        showToast("保存失敗", "error")
      }
    });
  });

  // --- ▼ SECTION 03-1: REGIONCHECK Cycle Settings 保存（first_loopから分離） ▼ ---
  document.getElementById("save_regioncheck_settings")?.addEventListener("click", () => {

    const intervalEl = document.getElementById("regioncheck_interval_min");
    const intervalVal = Number(intervalEl.value);

    if (!intervalVal || intervalVal <= 0) {
      alert("巡回間隔は 0.1 以上を入力してください");
      return;
    }

    const limitEl = document.getElementById("regioncheck_scan_limit");
    const limitVal = Number(limitEl.value);

    if (!limitVal || limitVal <= 0) {
      alert("巡回件数は 1 以上を入力してください");
      return;
    }

    fetch("/admin/save_bg_scan_settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        regioncheck_interval_min: intervalVal,
        regioncheck_scan_limit: limitVal
      })
    })
      .then(res => res.json())
      .then(data => {
        if (data.status === "ok") {
          showToast("REGIONCHECK Cycle 保存完了", "success")
        } else {
          showToast("保存失敗", "error")
        }
      })
      .catch(() => {
        document.getElementById("regioncheck_msg").textContent = "通信エラー";
      });
  });

  // --- ▼ SECTION 04: RAWチェックツール ▼ ---
  document.getElementById("raw_check_btn")?.addEventListener("click", async () => {

      const asin = document.getElementById("raw_asin").value.trim();
      if (!asin) return;

      const region = document.getElementById("globalRegion")?.value;
      if (!region) return;

      try {
          const res = await fetch(`/admin/debug/get_raw_by_asin?asin=${asin}&country_code=${region}`);
          const data = await res.json();

          // TTL ID
          const ttlRes = await fetch(`/admin/debug/get_ttl_state?country_code=${region}`);
          const ttlData = await ttlRes.json();
          document.getElementById("ttl_last_id").textContent = ttlData.last_id ?? "";

          document.getElementById("raw-id").textContent =
            "listed_id: " + (data.id_listed ?? "なし") +
            " / catalog_id: " + (data.id_catalog ?? "なし") +
            " / pricing_id: " + (data.id_pricing ?? "なし");

          document.getElementById("raw_home_catalog").textContent =
              JSON.stringify(data.home_catalog, null, 2);

          document.getElementById("raw_region_catalog").textContent =
              JSON.stringify(data.region_catalog, null, 2);

          document.getElementById("raw_home_pricing").textContent =
              JSON.stringify(data.home_pricing, null, 2);

          document.getElementById("raw_region_pricing").textContent =
              JSON.stringify(data.region_pricing, null, 2);

      } catch (e) {
          console.error("RAWチェックエラー", e);
      }
  });

}); //DOMC 終了




