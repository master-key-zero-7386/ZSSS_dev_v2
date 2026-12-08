// =====================================================
// ファイル名: static/listing_all.js
// ALL-listing 専用処理（出品後管理一覧）
// =====================================================

function renderCatalogProgress(progress) {
    if (!progress) return "ー";
    const icon = (state) => state === "done" ? "✅" : state === "failed" ? "❌" : "⏳";
    const label = (state) => state === "done" ? "取得済み" : state === "failed" ? "未取得（リトライ終了）" : "処理待ち";
    const line = (tag, catalogState, pricingState) => `
        <div>${tag}：<span title="Catalog: ${label(catalogState)}">Catalog${icon(catalogState)}</span>　/　<span title="Pricing: ${label(pricingState)}">Pricing${icon(pricingState)}</span></div>
    `;
    return line("HOME", progress.home_catalog, progress.home_pricing)
        + line("REGION", progress.region_catalog, progress.region_pricing);
}

window.loadalllisting = async function(country_code) {
    document.querySelector("#alllisting")?.removeAttribute("hidden"); 

    if (window.alllistingLoading) 
        return;

    window.alllistingLoading = true;


    // --- ▼ SECTION 01: 既存テーブルの完全初期化 ---
    $("#alllisting").find(".dataTables_wrapper").remove();

    if ($.fn.DataTable.isDataTable("#alllistingtable")) {
        const table = $("#alllistingtable").DataTable(); 
        table.destroy(true); 
        $("#alllistingtable_wrapper").remove(); 
    }

    $("#alllistingtable").remove(); 

    $("#alllisting").append(
        '<table id="alllistingtable" class="display zsss-listing-table"><thead></thead><tbody></tbody></table>'
    );

    // --- ▼ SECTION 01b: 送料区分プルダウン用の重量帯を先読み ---
    // ★注意: ここでawaitするとテーブル初期化（SECTION 02）が遅延し、
    //        ほぼ同時に呼ばれる複数のloadalllisting()が競合して
    //        「Cannot reinitialise DataTable」を引き起こすため、
    //        awaitせず非同期のまま裏で取得する（render関数はletのクロージャなので
    //        取得完了後に値が更新されれば以降の描画から自動的に反映される）
    let shippingRateRowsForOverride = [];
    fetch(`/api/shipping-rates/load?marketplace_id=${encodeURIComponent(country_code)}`)
        .then(res => res.json())
        .then(rateData => {
            if (rateData.status === "success") {
                shippingRateRowsForOverride = (rateData.rows || [])
                    .slice()
                    .sort((a, b) => a.weight_from_g - b.weight_from_g);
            }
        })
        .catch(e => console.error("[weight-override] shipping-rates/load error:", e));

    // --- ▼ SECTION 02: DataTable 再生成 ---
    let allTable;

    // 一括操作・単発最新取得などの「同じ絞り込み条件のままの再読み込み」の場合、
    // 直前のページ番号をsessionStorageから引き継ぐ（無ければ1ページ目から）
    const savedAllPage = sessionStorage.getItem("all_current_page");
    sessionStorage.removeItem("all_current_page");

    try {
        allTable = $("#alllistingtable").DataTable({

            ...window.getCommonDataTableOptions(),

                serverSide: true,
                processing: true,
                displayStart: savedAllPage !== null ? parseInt(savedAllPage, 10) * 100 : 0,

                ajax: function(dt, callback) {

                    const sort = document.getElementById("allListingSort")?.value;
                    const brandgate = document.getElementById("allBrandGateFilter")?.value || 'all';
                    const regionSeller = document.getElementById("allRegionSellerFilter")?.value || 'all';
                    const excludeBooks = document.getElementById("allExcludeBooksFilter")?.checked ? '1' : '0';
                    const overrideFilter = document.getElementById("allOverrideFilter")?.value || 'all';
                    const emsNgOnly = document.getElementById("allEmsNgFilter")?.checked ? '1' : '0';
                    const catfeeOnly = document.getElementById("allCatfeeFilter")?.checked ? '1' : '0';
                    const lengthCmValue = document.getElementById("allLengthCmValue")?.value || '';
                    const lengthCmOp = document.getElementById("allLengthCmOp")?.value || 'gte';
                    const infoStatus = document.querySelector('input[name="allInfoStatus"]:checked')?.value || 'all';
                    const keyword = document.querySelector('#allListingSearchInput')?.value || '';
                    const reason = document.getElementById("allInactiveReason")?.value || 'all';

                    const page = Math.floor((dt.start || 0) / (dt.length || 100)) + 1;

                    // --- サイドバー切替・タブ切替・リージョン変更等、複数の経路から
                    //     ほぼ同時にloadalllisting()が呼ばれても、通信が完了するまでは
                    //     window.alllistingLoadingをtrueに保つ（重複リクエスト防止）
                    window.alllistingLoading = true;

                    fetch(`/listing/get_alllisting?user_id=${ZSSS_USER_ID}&country_code=${country_code}&sort=${sort}&brandgate=${brandgate}&region_seller=${regionSeller}&exclude_books=${excludeBooks}&override_filter=${overrideFilter}&ems_ng_only=${emsNgOnly}&catfee_only=${catfeeOnly}&length_cm_value=${encodeURIComponent(lengthCmValue)}&length_cm_op=${lengthCmOp}&info_status=${infoStatus}&reason=${reason}&page=${page}&keyword=${encodeURIComponent(keyword)}`)
                        .then(res => {

                            return res.json();
                        })
                        .then(json => {

                            window.allGrandTotalCount = json.grand_total_count;

                            callback({
                                data: json.all,
                                recordsTotal: json.total_count,
                                recordsFiltered: json.total_count
                            });
                        })
                        .catch(err => {
                            console.error("get_alllisting error:", err);
                            callback({ data: [], recordsTotal: 0, recordsFiltered: 0 });
                        })
                        .finally(() => {
                            window.alllistingLoading = false;
                        });

                },
                    
                    order: [],
                    orderClasses: false,
                    stripeClasses: ["zsss-odd", "zsss-even"],
                    columns: [
                        {
                            data: null,
                            title: "No.",
                            className: "col-no",
                            orderable: false,
                            render: function (_d, _t, _row, meta) {
                                return meta.row + meta.settings._iDisplayStart + 1;
                            }
                        },

                        { title: "Action", data: null, className: "col-action", defaultContent: "", orderable: false },

                        {
                            data: null,
                            title: '<input type="checkbox" id="toggleAllRows"> 商品情報',
                            className: "col-info",
                            orderable: false,
                            render: function (_d, _t, row) {

                                const asin = row.asin || "";
                                const checked = row.selected ? "checked" : "";
                                const home_host = row.home_marketplace_host;       
                                const region_host = row.marketplace_host;  

                                return `
                                    <div class="row-toggle-wrap">
                                        <input type="checkbox" class="row-select" data-asin="${asin}" ${checked}
                                            style="vertical-align:middle; margin-right:8px;">
                                        
                                        <div class="row-container">
                                            <div>
                                                <strong class="asin-cell" data-asin="${asin}"
                                                    style="
                                                        color:${row.is_black_asin ? 'red' : '#007bff'};
                                                        font-weight:${row.is_black_asin ? 'bold' : 'normal'};
                                                        font-size:${row.is_black_asin ? '16px' : '16px'};
                                                        cursor:pointer;
                                                        text-decoration:underline;
                                                        display:inline-flex; 
                                                        align-items:center;
                                                        margin-bottom:4px;
                                                    ">
                                                    ${asin}
                                                </strong>                                                

                                                <button class="bg-check-btn" data-asin="${asin}"
                                                    style="
                                                        margin-left:8px;
                                                        padding:4px 10px;      /* ←サイズUP */
                                                        font-size:12px;        /* ←サイズUP */
                                                        font-weight:600;
                                                        border-radius:14px;
                                                        border:1px solid #007bff;
                                                        background:#007bff;
                                                        color:#fff;
                                                        cursor:pointer;
                                                        line-height:1;
                                                        vertical-align:middle; /* ←ズレ防止 */
                                                    ">
                                                    Brand CHECK
                                                </button>

                                                <!-- SKU -->
                                                <span class="sku-cell"
                                                    style="font-size:13px; color:#555; margin-left:8px;">
                                                    ${row.sku || ""}
                                                </span>  
                                                                                                
                                                <span class="bg-result" style="margin-left:6px; font-size:16px;"></span>                                                   

                                                <!-- ボタン -->
                                                <div style="margin-top:4px; margin-bottom:6px;">
                                                    <a href="${home_host}/dp/${asin}" target="_blank" style="text-decoration:none;">
                                                        <button style="
                                                            margin-right:6px;
                                                            padding:2px 8px;
                                                            font-size:14px;
                                                            border:1px solid #f7f1ea;
                                                            border-radius:4px;
                                                            background:#f7f1ea;
                                                            cursor:pointer;
                                                        ">${row.home_country_code}</button>
                                                    </a><a href="${region_host}/dp/${asin}" target="_blank" style="text-decoration:none;">
                                                        <button style="
                                                            padding:2px 8px;
                                                            font-size:14px;
                                                            border:1px solid #62c0f7;
                                                            border-radius:4px;
                                                            background:#62c0f7;
                                                            color:#fff;
                                                            cursor:pointer;
                                                        ">${row.region_country_code}</button>
                                                    </a>
                                                    <span class="brand-gate">
                                                        ${
                                                            row.brand_gate_status === "OK" ? "🟢" :
                                                            row.brand_gate_status === "NG" ? "🔴" :
                                                            row.brand_gate_status === "APPROVAL" ? "🟡" :
                                                            row.brand_gate_status === "UNKNOWN" ? "⚪" :
                                                            "⚪"
                                                        }
                                                    </span>
                                                </div>
                                            </div>
                                            
                                            <!-- タイトル -->
                                            <div class="title-cell"
                                                title="${row.home_title || ""}"
                                                style="font-size:15px; font-weight:600; color:#000; margin-bottom:4px;">
                                                ${row.home_title || ""}
                                            </div>
                                            
                                            <div style="font-size:13px; color:#666;">
                                                <span style="display:inline-block; width:70px; font-weight:bold;">Brand</span>
                                                ：${row.home_country_code}：
                                                ${
                                                    row.is_black_brand
                                                        ? `<span class="brand-copy" style="color:red !important; font-weight:bold;cursor:pointer;text-decoration:underline;">${row.home_brand || ""}</span>`
                                                        : `<span class="brand-copy" style="color:#007bff;cursor:pointer;text-decoration:underline;">${row.home_brand || ""}</span>`    
                                                }

                                                &nbsp;&nbsp;

                                                ${row.region_country_code}：
                                                ${
                                                    row.is_black_brand
                                                        ? `<span class="brand-copy" style="color:red !important; font-weight:bold;cursor:pointer;text-decoration:underline;">${row.region_brand || ""}</span>`
                                                        : `<span class="brand-copy" style="color:#007bff;cursor:pointer;text-decoration:underline;">${row.region_brand || ""}</span>`
                                                }
                                            </div>

                                            <div style="font-size:13px; color:#666;">
                                                <span style="display:inline-block; width:70px; font-weight:bold;">RANK</span>
                                                ：${row.home_country_code}：${row.home_rank || "-"}
                                                &nbsp;&nbsp;
                                                ${row.region_country_code}：${row.region_rank || "-"}
                                            </div>

                                            <!--
                                            <div style="font-size:13px; color:#666;">
                                                <span style="display:inline-block; width:70px; font-weight:bold;">Category</span>
                                                ：${row.home_country_code}：${row.home_rank_title || "-"}
                                                &nbsp;&nbsp;
                                                ${row.region_country_code}：${row.region_rank_title || "-"}
                                            </div>  
                                            -->         

                                            <div style="font-size:13px; color:#666;">
                                                <span style="display:inline-block; width:70px; font-weight:bold;">Category</span>
                                                ：${row.region_rank_title || "-"}
                                            </div>                                           
                                        </div>
                                    </div>
                                `;   
                            }
                        },

                        {
                            data: null,
                            title: "画像",                      
                            className: "col-ops",
                            orderable: false,
                            defaultContent: "",
                            render: function (_d, _t, row) {
                                const url = (row.image_url || "").replace(/"/g, "&quot;");

                                if (url) {
                                    return `
                                        <span class="image-container">
                                            <img src="${url}" loading="lazy">
                                        </span>
                                    `;
                                } else {
                                    return `
                                        <span class="image-container">
                                            画像読込中
                                        </span>
                                    `;
                                }
                            },
                        },
                        
                        {
                            title: "出品情報",
                            data: null,
                            orderable: false,
                            render: function (_data, _type, row) {
                                const statusLabel = row.information_status || "ー";

                                return `
                                    <!-- ============================= -->
                                    <!-- 出品戦略サマリー（通常表示） -->
                                    <!-- ============================= -->
                                    <div class="listing-strategy-summary">
                                            ${window.renderListingInfoGrid(row)}
                                        </div>
                                        
                                    <!-- =============================== -->
                                    <!-- 出品戦略 編集UI（✏クリック時） -->
                                    <!-- =============================== -->
                                    <style>
                                    /* 出品戦略 編集UI：number入力のスピン削除 */
                                    .listing-strategy-edit input[type="number"]::-webkit-outer-spin-button,
                                    .listing-strategy-edit input[type="number"]::-webkit-inner-spin-button {
                                        -webkit-appearance: none;
                                        margin: 0;
                                    }

                                    .listing-strategy-edit input[type="number"] {
                                        -moz-appearance: textfield; /* Firefox */
                                    }
                                    </style>
                                    <div class="listing-strategy-edit" style="display:none; margin-top:6px;">
                                        
                                        <div class="strategy-edit-row">
                                            <div class="label">設定価格</div>
                                            <input type="number" class="edit-sale-price" step="0.01">
                                        </div>

                                        <div class="strategy-edit-row">
                                            <div class="label">出品数</div>
                                            <input type="number" class="edit-qty" min="0">
                                        </div>

                                        <div class="strategy-edit-row">
                                            <div class="label">処理時間</div>
                                            <input type="number" class="edit-ht" min="1">
                                        </div>

                                        <div class="strategy-edit-row">
                                            <div class="label">売り切り</div>
                                            <label class="switch">
                                                <input type="checkbox" class="edit-sellout">
                                                <span class="slider"></span>
                                            </label>
                                        </div>

                                        <div class="strategy-edit-actions">
                                            <button class="btn-blue save-edit-btn">更　新</button>
                                            <button class="btn-cancel cancel-edit-btn">キャンセル</button>
                                        </div>
                                    </div>
                                `;
                            }
                        },

                        {
                            title: "出品価格",
                            data: null,
                            orderable: false,
                            render: function (_data, _type, row) {
                                const hasWeightOverride = row.override_weight_class != null && row.override_weight_class !== "";
                                const hasPriceOverride = row.override_price != null && row.override_price !== "";
                                const hasStockZero = row.override_stock_zero != null && Number(row.override_stock_zero) === 1;
                                const hasQtyOverride = row.override_quantity != null && row.override_quantity !== "";

                                const weightOptions = shippingRateRowsForOverride.map(r => {
                                    const g = r.weight_to_g;
                                    const isSelected = hasWeightOverride && Number(row.override_weight_class) === Number(g);
                                    return `<option value="${g}" ${isSelected ? "selected" : ""}>${Number(g).toLocaleString()}g</option>`;
                                }).join("");

                                const priceColor = (() => {
                                    const myPrice = Number(row.override_price ?? row.final_price);
                                    const compPrice =
                                        Number(row.region_price || 0)
                                        + Number(row.region_shipping_amount || 0);

                                    const isWin =
                                        row.region_price == null ||
                                        (myPrice <= compPrice);

                                    return isWin ? '#1c0cfa' : '#cec8c8';
                                })();

                                // --- 手動固定ONの時は、出品価格の表示自体を直接編集できる入力に差し替える
                                //     （枠なし・下線のみで元の表示と見た目を合わせる） ---
                                const priceValueHtml = hasPriceOverride
                                    ? `<input type="number" step="0.01" min="0" class="price-override-input"
                                        value="${row.override_price}"
                                        style="font-size:20px; font-weight:bold; color:${priceColor};
                                               border:none; border-bottom:none; background:transparent;
                                               width:90px; padding:0;">`
                                    : `<span class="disp-sale-price" style="font-size:20px; font-weight:bold; color:${priceColor};">
                                        ${row.final_price ? Number(row.final_price).toLocaleString() : "ー"}
                                       </span>`;

                                return `
                                    <div class="price-override-row" data-asin="${row.asin}" style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                                        <div style="display:inline-block; border-bottom:2px solid #1c0cfa;">
                                            <span style="display:inline-block; width:66px; font-weight:bold;">出品価格</span>
                                            ：${priceValueHtml}
                                        </div>
                                        <label class="switch switch-sm" title="出品価格 手動固定">
                                            <input type="checkbox" class="price-override-toggle" ${hasPriceOverride ? "checked" : ""}>
                                            <span class="slider"></span>
                                        </label>
                                        <button type="button" class="btn-blue price-override-save-btn" ${hasPriceOverride ? "" : "disabled"} style="font-size:11px; padding:2px 8px; opacity:${hasPriceOverride ? "1" : "0.4"};">保存</button>
                                    </div>
                                    <div class="weight-override-row" data-asin="${row.asin}" style="margin-top:6px; display:flex; align-items:center; gap:4px; flex-wrap:wrap;">
                                        <span style="font-size:13px; color:#666; white-space:nowrap;" title="送料区分 手動上書き">手動</span>
                                        <label class="switch switch-sm" title="送料区分 手動上書き">
                                            <input type="checkbox" class="weight-override-toggle" ${hasWeightOverride ? "checked" : ""}>
                                            <span class="slider"></span>
                                        </label>
                                        <select class="weight-override-select" ${hasWeightOverride ? "" : "disabled"} style="font-size:12px; padding:2px 4px; max-width:80px; opacity:${hasWeightOverride ? "1" : "0.4"};">
                                            <option value="">重量区分</option>
                                            ${weightOptions}
                                        </select>
                                        <button type="button" class="btn-blue weight-override-save-btn" ${hasWeightOverride ? "" : "disabled"} style="font-size:11px; padding:2px 8px; opacity:${hasWeightOverride ? "1" : "0.4"};">保存</button>
                                    </div>
                                    <div class="stock-zero-override-row" data-asin="${row.asin}" style="margin-top:4px; display:flex; align-items:center; gap:4px; flex-wrap:wrap;">
                                        <span style="font-size:13px; color:${hasStockZero ? '#dc3545' : '#666'}; white-space:nowrap;" title="在庫0：一時的に出品を取り下げる">在庫0${hasStockZero ? '（停止中）' : ''}</span>
                                        <label class="switch switch-sm" title="在庫0：一時的に出品を取り下げる">
                                            <input type="checkbox" class="stock-zero-toggle" ${hasStockZero ? "checked" : ""}>
                                            <span class="slider"></span>
                                        </label>
                                    </div>
                                    <div class="qty-override-row" data-asin="${row.asin}" style="margin-top:4px; display:flex; align-items:center; gap:4px; flex-wrap:wrap;">
                                        <span style="font-size:13px; color:${hasQtyOverride ? '#1c0cfa' : '#666'}; white-space:nowrap;" title="出品数：ONの間は入れた数で出品し、売れた分はAmazon側で減ります（自動で数を戻したり再出品したりしません）">出品数</span>
                                        <label class="switch switch-sm" title="出品数 手動設定">
                                            <input type="checkbox" class="qty-override-toggle" ${hasQtyOverride ? "checked" : ""}>
                                            <span class="slider"></span>
                                        </label>
                                        <input type="number" class="qty-override-input" min="1" step="1"
                                            value="${hasQtyOverride ? row.override_quantity : ""}" placeholder="1"
                                            ${hasQtyOverride ? "" : "disabled"}
                                            style="font-size:12px; width:52px; padding:2px 4px; opacity:${hasQtyOverride ? "1" : "0.4"};">
                                        <button type="button" class="btn-blue qty-override-save-btn" ${hasQtyOverride ? "" : "disabled"} style="font-size:11px; padding:2px 8px; opacity:${hasQtyOverride ? "1" : "0.4"};">保存</button>
                                    </div>
                                `;
                            }
                        },

                        {
                            title: "セラー情報",
                            data: null,
                            orderable: false,
                            render: function (_data, _type, row) {

                                if (!row.offer_counts) return "";

                                return `
                                    <div style="display:flex; flex-wrap:wrap; gap:10px; font-size:14px; max-width:100%; overflow:hidden;">
                                        <div>
                                            <div style="font-weight:600; color:#f0bc80; font-size:18px;">HOME</div>
                                            <div style="color:#f15106; font-size:16px;"><span style="display:inline-block; width:34px;">Ama</span>：${row.offer_counts.home_amazon ?? 0}</div>
                                            <div style="color:#f0bc80; font-size:16px;"><span style="display:inline-block; width:34px;">FBA</span>：${row.offer_counts.home_fba ?? 0}</div>
                                            <div style="color:#f0bc80; font-size:16px;"><span style="display:inline-block; width:34px;">FBM</span>：${row.offer_counts.home_fbm ?? 0}</div>
                                        </div>

                                        ${(() => {
                                            const regionTotal =
                                                (row.offer_counts.region_amazon ?? 0) +
                                                (row.offer_counts.region_fba ?? 0) +
                                                (row.offer_counts.region_fbm ?? 0);
                                            const isSingleSeller = regionTotal <= 1;
                                            return `
                                                <div style="${isSingleSeller ? 'border:2px solid #dc3545; border-radius:6px; padding:2px 6px;' : ''}">
                                                    <div style="font-weight:600; color:#7162f7; font-size:18px; display:flex; flex-wrap:wrap; align-items:center; gap:4px;">
                                                        REGION
                                                        ${isSingleSeller ? '<span style="display:inline-block; padding:1px 6px; font-size:11px; font-weight:600; border-radius:10px; background:#dc3545; color:#fff;" title="REGIONセラーが0～1人です。メーカー・権利者本人の可能性があるため要注意">⚠ 要注意</span>' : ''}
                                                    </div>
                                                    <div style="color:#1c0cfa; font-size:16px;"><span style="display:inline-block; width:34px;">Ama</span>：${row.offer_counts.region_amazon ?? 0}</div>
                                                    <div style="color:#7162f7; font-size:16px;"><span style="display:inline-block; width:34px;">FBA</span>：${row.offer_counts.region_fba ?? 0}</div>
                                                    <div style="color:#7162f7; font-size:16px;"><span style="display:inline-block; width:34px;">FBM</span>：${row.offer_counts.region_fbm ?? 0}</div>
                                                </div>
                                            `;
                                        })()}
                                    </div>
                                `;
                            }
                        },

                        { 
                            title: "重量・送料情報",
                            data: null,
                            orderable: false,
                            render: function (_data, _type, row) {
                                const len = row.length_cm != null ? parseFloat(row.length_cm).toFixed(1) : "--";
                                const wid = row.width_cm != null ? parseFloat(row.width_cm).toFixed(1) : "--";
                                const hei = row.height_cm != null ? parseFloat(row.height_cm).toFixed(1) : "--";
                                const act = row.actual_weight_kg_corrected != null ? parseFloat(row.actual_weight_kg_corrected).toFixed(3) : "--";
                                const vol = row.volumetric_weight_kg != null ? parseFloat(row.volumetric_weight_kg).toFixed(3) : "--";
                                const bill = row.billable_weight_kg != null ? parseFloat(row.billable_weight_kg).toFixed(3) : "--";
                                const shippingFee = row.shipping_fee != null ? Number(row.shipping_fee).toLocaleString() : "--";
                                const isWeightOverridden = row.override_weight_class != null && row.override_weight_class !== "";
                                const billStyle = isWeightOverridden ? "color:#dc3545;" : "";
                                return `
                                <div>
                                    <div><span style="display:inline-block; width:90px;">サイズ</span>：${len} × ${wid} × ${hei} cm</div>
                                    <div><span style="display:inline-block; width:90px;">実重量</span>：${act} kg</div>
                                    <div><span style="display:inline-block; width:90px;">容積重量</span>：${vol} kg</div>
                                    <div><span style="display:inline-block; width:90px;">請求重量</span>：<b style="${billStyle}">${bill} kg</b>${isWeightOverridden ? ' <span style="font-size:11px; color:#dc3545;" title="送料区分を手動で上書き中">(手動)</span>' : ''}</div>
                                    <div><span style="display:inline-block; width:90px;">補正前送料</span>：<b style="${billStyle}">${shippingFee}</b></div>
                                </div>

                                `;
                            }
                        },

                        { 
                            title: "情　報",
                            data: null,
                            orderable: false,
                            render: function (_data, _type, row) {

                                const fmt = (utc, tz) => {  
                                    if (!utc) return "-";
                                    const d = new Date(utc + "Z");
                                    return d.toLocaleString(undefined, { timeZone: tz });
                                };

                                return `
                                    <div>
                                        <div>更新：${fmt(row.updated_at, row.home_timezone)}</div>
                                        <div>登録：${fmt(row.created_at, row.home_timezone)}</div>
                                        <div>取得状況：${renderCatalogProgress(row.catalog_progress)}</div>
                                        ${
                                            row.information_status === "INACTIVE" && row.inactive_reason
                                                ? `<div style="color:#ff9800;font-weight:bold;">理由：${row.inactive_reason}</div>`
                                                : ""
                                        }
                                    </div>
                                `;
                            }
                        },
                    ]
            });

        } catch(e) {

            return;
        }

        const btn = document.querySelector('#allListingSearchBtn');

        if (btn && !btn.dataset.bound) {
            btn.addEventListener('click', () => {
                $('#alllistingtable').DataTable().ajax.reload();
            });
            btn.dataset.bound = "1";
        }        

        let lastChecked = null; 

        if (!window._alllisting_shift_bind) {
            document.addEventListener('click', function(e) {

                if (!e.target.classList.contains('row-select')) return;

                const checkbox = e.target;
                const checkboxes = Array.from(document.querySelectorAll('.row-select'));

                if (!lastChecked) {
                    lastChecked = checkbox;
                    return;
                }

                if (e.shiftKey) {
                    const start = checkboxes.indexOf(checkbox);
                    const end = checkboxes.indexOf(lastChecked);
                    const [min, max] = [Math.min(start, end), Math.max(start, end)];

                    for (let i = min; i <= max; i++) {
                        checkboxes[i].checked = lastChecked.checked;
                    }
                }

                lastChecked = checkbox;
            });     

            window._alllisting_shift_bind = true;
        }                  

    // --- ▼ SECTION 03: DataTable 再描画時にも削除ボタンを再アタッチ
    if (allTable) { 
        allTable.off("draw").on("draw", function () { 
            const hasRealRows = $("#alllistingtable tbody tr").toArray().some(
                tr => !$(tr).text().includes("No data")
            );
            if (hasRealRows) {
                $("#alllistingtable").off("click", ".delete-btn");
                window.attachRefreshButtons("#alllistingtable"); 
                window.attachDeleteButtons("#alllistingtable");
                window.attachBlacklistButtons("#alllistingtable");
            }
        });
    } 

    window.initCommonHandlers?.();
    
    // --- ▼ SECTION 04: ALL info_status変更時 再読み込み
    if (!window._alllisting_info_bind) {
        document.querySelectorAll('input[name="allInfoStatus"]').forEach(radio => {
            radio.addEventListener("change", () => {

                // --- ▼ INACTIVE選択時だけ理由プルダウンを有効化 ▼ ---
                const reasonSelect = document.getElementById("allInactiveReason");
                if (reasonSelect) {
                    if (radio.value === "INACTIVE" && radio.checked) {
                        reasonSelect.disabled = false;
                    } else {
                        reasonSelect.disabled = true;
                        reasonSelect.value = "all"; // 選択を戻す
                    }
                }

                const region = document.getElementById("globalRegion")?.value;
                if (!region) return;

                loadalllisting(region);
            });
        });

        window._alllisting_info_bind = true;
    }

    // --- ▼ SECTION 04-2: 理由プルダウン変更時も再読み込み ▼ ---
    const allReasonSelect = document.getElementById("allInactiveReason");
    if (allReasonSelect && !allReasonSelect.dataset.bound) {
        allReasonSelect.addEventListener("change", () => {
            const region = document.getElementById("globalRegion")?.value;
            if (!region) return;

            loadalllisting(region);
        });
        allReasonSelect.dataset.bound = "1";
    }

    // --- window.alllistingLoading は ajax() 内のfetch完了時（.finally）で解除する ---
};

// =====================================================
// ✅ ALL専用リージョン切替監視（初回自動発火なし）
// =====================================================
window.addEventListener("load", () => {
    const sel = document.getElementById("globalRegion");
    if (!sel) return;

    sel.addEventListener("change", (e) => {
        const activeTab = document
            .querySelector(".sidebar-btn.active")
            ?.getAttribute("data-target") || "";

        if (activeTab !== "alllisting") {
            return;
        }

        const country_code = e.target.value;
        if (!country_code) return;

        window.loadalllisting(country_code);
    });
});

// --- ▼ SECTION 04: ASIN個別Brandチェック ▼ ---// 
document.addEventListener("click", function(e) {

    const btn = e.target.closest(".bg-check-btn");
    if (!btn) return;

    const asin = btn.dataset.asin;
    const resultEl = btn.parentElement.querySelector(".bg-result");
    const country_code = document.getElementById("globalRegion")?.value;

    resultEl.innerText = "Checking...";
    resultEl.style.color = "#999";

    fetch("/amazon/brand_gate_check", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
            asins: [asin],
            country_code: country_code
        })
    })
    .then(res => {
        return res.json();
    })
    .then(data => {
        const r = data && data[0] ? data[0] : {};
        const status = r.status || "";

        resultEl.innerText = status || "-";

        if (status === "OK") {
            resultEl.style.color = "#28a745";
        } else if (status === "APPROVAL") {
            resultEl.style.color = "#fd7e14";
        } else if (status) {
            resultEl.style.color = "#dc3545";
        } else {
            resultEl.style.color = "#999";
        }

    })
    .catch((err) => {
        resultEl.innerText = "ERR";
        resultEl.style.color = "#dc3545";
    });

});




