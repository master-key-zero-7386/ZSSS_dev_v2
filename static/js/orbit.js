// =====================================================
// ファイル名: static/js/orbit.js
// 目的: ORBIT（注文管理）画面制御
// =====================================================

// --- ▼ SECTION 00-0: order-idセルクリックコピー（Listingの.asin-cellと同じ仕組みを流用） ▼ ---
document.addEventListener("click", function (e) {
    const cell = e.target.closest(".orbit-orderid-cell");
    if (!cell) return;

    const orderId = cell.textContent.trim();
    if (!orderId) return;

    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(orderId).then(() => {
            window.showCopyNotification?.("コピーしました", cell);
        }).catch(err => console.error("コピー失敗:", err));
    } else {
        const tmp = document.createElement("textarea");
        tmp.value = orderId;
        document.body.appendChild(tmp);
        tmp.select();
        document.execCommand("copy");
        document.body.removeChild(tmp);
        window.showCopyNotification?.("コピーしました", cell);
    }
});

// --- ▼ SECTION 00-0b: リンクのコピー（data-url をクリップボードへ。領収書サブタブのリンク列など） ▼ ---
document.addEventListener("click", function (e) {
    const el = e.target.closest(".orbit-link-copy");
    if (!el) return;
    const url = el.dataset.url;
    if (!url) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url)
            .then(() => window.showCopyNotification?.("リンクをコピーしました", el))
            .catch(err => console.error("コピー失敗:", err));
    } else {
        const tmp = document.createElement("textarea");
        tmp.value = url;
        document.body.appendChild(tmp);
        tmp.select();
        document.execCommand("copy");
        document.body.removeChild(tmp);
        window.showCopyNotification?.("リンクをコピーしました", el);
    }
});

// --- ▼ SECTION 00-0c: ASIN発送実績照会（ASIN横の販売回数バッジをクリックで開くモーダル） ▼ ---
document.addEventListener("click", function (e) {
    const badge = e.target.closest(".orbit-asin-count:not(.is-zero)");
    if (!badge) return;
    const asin = badge.dataset.asin;
    if (asin) openAsinShippingHistoryModal(asin);
});

function openAsinShippingHistoryModal(asin) {
    fetch(`/orbit/asin_shipping_history?asin=${encodeURIComponent(asin)}`)
        .then(res => res.json())
        .then(data => {
            const rows = data.rows || [];
            const rowsHtml = rows.length
                ? rows.map(r => {
                    // 出荷前（仕入済のみ）の行は送料・重量がまだ無いので空欄
                    const unconfirmed = r.shipped ? "未確定" : "";
                    const shop = r.supplier_shop_name ? `（${orbitEscapeHtml(r.supplier_shop_name)}）` : "";
                    const price = r.purchase_price != null ? `¥${Math.round(r.purchase_price).toLocaleString()}` : "";
                    // 現行注文はN番クリックで発注管理（仕入管理表示中ならそちら）の該当行へジャンプ。
                    // アーカイブ済みは画面に行が無いので飛べない
                    const serial = orbitEscapeHtml(r.agent_serial_no ?? "");
                    const serialHtml = r.archived
                        ? `${serial} <span style="color:#888; font-size:0.85em;">(アーカイブ)</span>`
                        : (r.order_item_id
                            ? `<button type="button" class="orbit-history-jump" data-confirm="jump:${orbitEscapeHtml(r.order_item_id)}" title="この注文の行へ移動">${serial}</button>`
                            : serial);
                    return `<tr>
                    <td style="padding:4px;">${serialHtml}</td>
                    <td style="padding:4px;">${orbitEscapeHtml(r.carrier ?? "")}</td>
                    <td style="padding:4px;">${r.shipped ? orbitEscapeHtml(r.shipped_date || "") : "出荷前"}</td>
                    <td style="padding:4px; text-align:right;">${r.agent_confirmed_weight ? orbitEscapeHtml(r.agent_confirmed_weight) : unconfirmed}</td>
                    <td style="padding:4px; text-align:right;">${r.agent_shipping_fee_total ? orbitEscapeHtml(r.agent_shipping_fee_total) : unconfirmed}</td>
                    <td style="padding:4px;">${orbitEscapeHtml(r.supplier ?? "")}${shop}</td>
                    <td style="padding:4px; text-align:right;">${price}</td>
                  </tr>`;
                }).join("")
                : `<tr><td colspan="7" style="padding:12px; text-align:center; color:#888;">出荷済み・仕入済みの実績がありません</td></tr>`;

            const html = `
                <h3 style="margin:0 0 10px;">発送・仕入実績照会（ASIN: ${orbitEscapeHtml(asin)}）</h3>
                <div style="max-height:400px; overflow-y:auto;">
                <table style="width:100%; border-collapse:collapse; font-size:1.15em;">
                    <thead>
                        <tr style="border-bottom:1px solid #ccc;">
                            <th style="text-align:left; padding:4px;">N番</th>
                            <th style="text-align:left; padding:4px;">キャリア</th>
                            <th style="text-align:left; padding:4px;">発送日</th>
                            <th style="text-align:right; padding:4px;">確定重量</th>
                            <th style="text-align:right; padding:4px;">確定送料</th>
                            <th style="text-align:left; padding:4px;">仕入先</th>
                            <th style="text-align:right; padding:4px;">仕入価格</th>
                        </tr>
                    </thead>
                    <tbody>${rowsHtml}</tbody>
                </table>
                </div>
                <div class="ui-confirm-actions">
                    <button type="button" class="ui-confirm-btn ui-confirm-btn-cancel" data-confirm="close">閉じる</button>
                </div>
            `;
            const closed = showConfirmModal({ contentHtml: html });
            const modal = document.getElementById("uiConfirmModal");
            if (modal) { modal.style.width = "860px"; modal.style.maxWidth = "95vw"; }
            closed.then(result => {
                if (typeof result === "string" && result.startsWith("jump:")) {
                    jumpToOrbitOrderRow(result.slice("jump:".length));
                }
            });
        })
        .catch(err => console.error("asin_shipping_history error:", err));
}

// 発注管理（仕入管理タブ表示中なら仕入管理）の該当注文行へスクロールし、数秒間黄色く光らせる。
// 検索・マーケット・セラーメモONの絞り込みで隠れていたら、絞り込みを解除してから飛ぶ。
function jumpToOrbitOrderRow(orderItemId) {
    if (!orderItemId) return;
    const procPane = document.getElementById("orbit-pane-procurement");
    const onProcurement = procPane?.classList.contains("active");
    const paneId = onProcurement ? "orbit-pane-procurement" : "orbit-pane-dispatch";
    const pane = document.getElementById(paneId);
    if (!pane) return;

    const esc = CSS.escape(orderItemId);
    const findRow = () => pane.querySelector(
        `table > tbody > tr[data-order-item-id="${esc}"]:not(.orbit-acc-detail)`
    );
    const row = findRow();
    if (!row) {
        alert("この注文の行が見つかりませんでした（再読込すると出ることがあります）");
        return;
    }

    if (!onProcurement) {
        document.querySelector(`.st-subtab-btn[data-target="${paneId}"]`)?.click();
    }

    const go = () => {
        const target = findRow();
        if (!target) return;
        orbitJumpTargetId = orderItemId;
        applyOrbitJumpMark();
        target.scrollIntoView({ behavior: "smooth", block: "center" });
    };

    if (row.classList.contains("orbit-search-hidden")) {
        // クリアボタンの処理（入力・マーケット・セラーメモONを全部解除）を流用。反映は次フレームなので待ってから飛ぶ
        document.getElementById("orbit-search-clear-btn")?.click();
        requestAnimationFrame(() => requestAnimationFrame(go));
    } else {
        requestAnimationFrame(go);
    }
}

// ジャンプ先の印（行を太枠で囲み、N番横に「◀ジャンプ先」）。時間では消さず、次のジャンプかページ再読込まで残す。
// 出荷済み・キャンセル・マーケット色は td 背景を !important で固定しているため、背景色ではなく
// 内側の影（box-shadow）で枠を描く。印は常に1行だけ。行の描き直し（再読込・1行更新・並び替え）で
// 消えないよう、tbody の差し替えを監視して付け直す。
let orbitJumpTargetId = null;

function applyOrbitJumpMark() {
    document.querySelectorAll(".orbit-page tr.orbit-jump-target").forEach(tr => {
        if (tr.dataset.orderItemId !== orbitJumpTargetId) tr.classList.remove("orbit-jump-target");
    });
    document.querySelectorAll(".orbit-page .orbit-jump-label").forEach(el => {
        if (el.closest("tr")?.dataset.orderItemId !== orbitJumpTargetId) el.remove();
    });
    if (!orbitJumpTargetId) return;

    const esc = CSS.escape(orbitJumpTargetId);
    document.querySelectorAll(
        `.orbit-page table > tbody > tr[data-order-item-id="${esc}"]:not(.orbit-acc-detail)`
    ).forEach(tr => {
        tr.classList.add("orbit-jump-target");
        const cell = tr.querySelector("td.orbit-serial-cell");
        if (cell && !cell.querySelector(".orbit-jump-label")) {
            cell.insertAdjacentHTML("beforeend", `<span class="orbit-jump-label">◀ジャンプ先</span>`);
        }
    });
}

(function watchOrbitJumpMark() {
    const page = document.querySelector(".orbit-page");
    if (!page) return;
    let pending = false;
    const observer = new MutationObserver(() => {
        if (!orbitJumpTargetId || pending) return;
        pending = true;
        requestAnimationFrame(() => { pending = false; applyOrbitJumpMark(); });
    });
    page.querySelectorAll(".st-subtab-pane table > tbody").forEach(tbody => {
        observer.observe(tbody, { childList: true });
    });
})();

// --- ▼ SECTION 00: 表示列定義 ▼ ---
// 受注一覧＝Amazonデータの取込・管理専用（市場別）。
// 依頼日・JAN・発送種別・トラッキング・仕入価格・備考など「依頼書シート」形式の列は
// 統合画面（CA/US/AU全市場をまとめる場所）側の担当なので、ここには置かない。
// N番号のみ、取込直後にこの画面で採番したいという運用のため例外的にここで入力する
// （連番は列見出しクリックでの並び替え・↕での手動移動を含む「今の画面の表示順」を基準に振られる）。
const ORBIT_COLUMNS = [
    { key: "delete", label: "", deleteButton: true },

    // --- 買い手照合（住所ベース。過去の購入履歴・返品セキュリティメモとの突き合わせ結果） ---
    { key: "repeat_badge", label: "回", repeatBadge: true },
    { key: "security_badge", label: "⚠要注意", securityBadge: true },

    // --- N番号（発送代行会社の管理連番。↕で並び替えてから先頭行に開始番号を入れると、
    //     以降の行(画面の表示順)に自動で連番が振られる） ---
    { key: "move", label: "↕", moveButtons: true },
    { key: "agent_serial_no", label: "N番号", editable: "number", isSerial: true },

    // --- ZSSS算定（listed_items→catalog_cache→手入力 の順で自動取得。取れない場合のみ下の手入力欄を使う） ---
    { key: "asin", label: "ASIN", copyClass: "asin-cell" },
    { key: "dims_source", label: "寸法取得元" },
    { key: "fetch_catalog", label: "", fetchCatalogButton: true },
    { key: "length_cm", label: "長さ(cm)" },
    { key: "width_cm", label: "幅(cm)" },
    { key: "height_cm", label: "高さ(cm)" },
    { key: "actual_weight_kg", label: "実重量(kg)" },
    { key: "billable_weight_kg", label: "請求重量(kg)" },
    { key: "predicted_shipping_fee", label: "送料", qtyMultMark: true },  // 数量2以上は1個分×数量（×N の印）
    { key: "manual_length_cm", label: "長さ手入力(cm)", editable: "number" },
    { key: "manual_width_cm", label: "幅手入力(cm)", editable: "number" },
    { key: "manual_height_cm", label: "高さ手入力(cm)", editable: "number" },
    { key: "manual_weight_kg", label: "重量手入力(kg)", editable: "number" },

    // --- セラーセントラルCSV由来（右／元の列順のまま） ---
    { key: "order_id", label: "order-id", copyClass: "orbit-orderid-cell" },
    { key: "order_item_id", label: "order-item-id" },
    { key: "purchase_date", label: "purchase-date", dateOnly: true },
    { key: "payments_date", label: "payments-date", dateOnly: true },
    { key: "reporting_date", label: "reporting-date", dateOnly: true },
    { key: "promise_date", label: "promise-date", dateOnly: true, holidayMark: true },
    { key: "days_past_promise", label: "days-past-promise" },
    { key: "buyer_email", label: "buyer-email" },
    { key: "buyer_name", label: "buyer-name" },
    { key: "buyer_phone_number", label: "buyer-phone-number" },
    { key: "sku", label: "sku" },
    { key: "product_name", label: "product-name" },
    { key: "quantity_purchased", label: "quantity-purchased" },
    { key: "quantity_shipped", label: "quantity-shipped" },
    { key: "quantity_to_ship", label: "quantity-to-ship" },
    { key: "ship_service_level", label: "ship-service-level" },
    { key: "recipient_name", label: "recipient-name" },
    { key: "ship_address_1", label: "ship-address-1" },
    { key: "ship_address_2", label: "ship-address-2" },
    { key: "ship_address_3", label: "ship-address-3" },
    { key: "ship_city", label: "ship-city" },
    { key: "ship_state", label: "ship-state" },
    { key: "ship_postal_code", label: "ship-postal-code" },
    { key: "ship_country", label: "ship-country" },
    { key: "is_business_order", label: "is-business-order" },
    { key: "purchase_order_number", label: "purchase-order-number" },
    { key: "price_designation", label: "price-designation" },
    { key: "is_transparency", label: "is-transparency" },
    { key: "verge_of_cancellation", label: "verge-of-cancellation" },
    { key: "verge_of_late_shipment", label: "verge-of-lateShipment" },
    { key: "signature_confirmation_recommended", label: "signature-confirmation-recommended" },
    { key: "buyer_identification_number", label: "buyer-identification-number" },
    { key: "buyer_identification_type", label: "buyer-identification-type" },
];

// --- ▼ SECTION 00-1a: 代行会社シートへの貼り付け前チェック項目（発注管理・電話番号〜郵便番号） ▼ ---
// 電話番号(国番号除去)・州(正式表記化)は/orbit/ordersのAPI側（list_orders_with_calc）で自動補正され、
// 貼り付け用CSV出力にも同じ値が反映される。それ以外（商品名・宛名・住所1〜3）は自動修正しないため
// 必ず人の目で編集する。いずれも編集可能で、まだ条件を満たしていない行だけ黄色でハイライトされ、
// 修正（自動 or 手動）が完了すると次の表示更新でハイライトが消える。
const DISPATCH_ISSUE_FLAGS = [
    { key: "flag_phone_country_code", label: "電話番号(国番号が残っています)" },
    { key: "flag_phone_number_missing", label: "電話番号(未入力)" },
    { key: "flag_product_name", label: "商品名(70字超 or ｜禁止)" },
    { key: "flag_recipient_name", label: "宛名(フルネーム要確認)" },
    { key: "flag_address1_length", label: "住所1(40字超)" },
    { key: "flag_address2_length", label: "住所2(40字超)" },
    { key: "flag_address3_length", label: "住所3(40字超)" },
    { key: "flag_state_expanded", label: "州(正式表記への変換が必要です)" },
    { key: "flag_postal_code_missing", label: "郵便番号(未入力)" },
];

// --- ▼ SECTION 00-1a: 仕入先の選択肢（発注管理・仕入れ管理で共用） ▼ ---
const SUPPLIER_OPTIONS = [
    "-", "Amazon", "Rakuten", "Rakuten2", "Qoo10",
    "marunishi", "marunishi2", "marunishi3",
    "ﾔﾏﾀﾞｳｪﾌﾞｺﾑ", "PayPay", "Yahoo", "au",
];

// 仕入れ利用クレカの選択肢。クレカマスタ(/orbit/credit_cards)から initOrbit 内で取得して
// 中身を入れ替える（DISPATCH_COLUMNS の options がこの配列参照を掴んでいるので、参照は保つ）。
const CREDIT_CARD_OPTIONS = ["-"];

// --- ▼ SECTION 00-1b: 発注管理（＝唯一の作業タブ）列定義 ▼ ---
// アコーディオン行：1注文＝主行1行（±で展開）。展開すると下に「注文者情報／仕入れ情報／…」が段組みで開く。
// 横に伸びない。取込後の確認・チェック・仕入入力・代行会社連絡をこの1タブで完結させる。
//
// 主行↔展開部の振り分け・順番は下記 DISPATCH_PRIMARY_KEYS / DISPATCH_DETAIL_SECTIONS を編集するだけで変えられる。
// 各キーのセルの見た目（編集可否・トグル・色付け等）は DISPATCH_COLUMNS のレジストリで定義。
const DISPATCH_COLUMNS = [
    { key: "agent_serial_no", label: "N番", highlight: true },  // 受注一覧タブで採番
    { key: "order_id", label: "order-id", copyClass: "orbit-orderid-cell", marketColor: true },  // クリックでコピー＋マーケット色
    // ASINの右：同ASINの管理品（保管在庫）が残っていれば紫の「管」、この注文で管理品から出荷済ならグレーの「管」
    { key: "kanrihin_mark", label: "管", kanrihinMark: true },
    // 「管」の右：成分台帳にある商品＝橙の「成」（備考1へ成分を自動記入）。説明（発送不可など）は赤字で横に出す
    { key: "ingredient_mark", label: "成", ingredientMark: true },
    { key: "promise_date", label: "出荷期日", dateOnly: true, deadline: true, holidayMark: true },
    { key: "issue_summary", label: "⚠", issueSummary: true },
    { key: "security_badge", label: "要注意", securityBadge: true },
    { key: "security_note_add", label: "📝", securityNoteButton: true },
    { key: "ship_country", label: "国" },
    { key: "agent_notice_flag", label: "代行連絡", agentNoticeFlag: true },  // 代行会社→セラーの出荷連絡。未完了なら主行に警告
    { key: "quantity_purchased", label: "数量", qtyWarn: true },  // 2以上で色（発注数量チェック）
    // 同梱の親N番。入れると同じ親の行＋親の行を1箱として同梱推定し、全行の備考1に「N5239・5240同梱」を自動で書き足す
    { key: "bundle_parent_no", label: "同梱先", bundleParent: true },
    { key: "product_name_effective", label: "商品名", checkFlagKey: "flag_product_name", editable: "text", saveField: "product_name_override", mid: true },
    { key: "shipping_type", label: "発送種別", editable: "text", datalist: "orbit-dl-shipping-type" },  // 過去入力値をプルダウン候補に。新規も自由入力可
    { key: "agent_tracking_number", label: "トラッキング", copyClass: "orbit-orderid-cell" },  // 通知すべき番号（代行会社読み戻し）
    { key: "agent_weight_recorded_date", label: "代行出荷日", redUntilShipped: true },  // 代行会社がいつ出荷したか
    { key: "shipped_completed", label: "出荷通知", shippedToggle: true, shippedFilterButton: true },  // 自分がAmazon側へ出荷通知＝完了（グレーアウト）。列見出し＝通知済の表示/非表示トグル
    // 商品未着などのトラブル対応中フラグ。ONの間は「通知済を隠す」でも一覧に残し、行を赤系にする。概要は展開部先頭のメモ欄へ
    { key: "trouble_flag", label: "トラブル", flagToggle: true, flagOnLabel: "対応中", flagOffLabel: "-" },
    { key: "purchased", label: "仕入確認", flagToggle: true, flagOnLabel: "仕入済", flagOffLabel: "未仕入" },
    // ※「領収書(invoice_saved)」は専用サブタブ「領収書」に移設（発注管理からは撤去）
    { key: "remarks", label: "備考1", editable: "text", mid: true },
    { key: "remarks_2", label: "備考2", editable: "text", mid: true },
    // 備考3：手入力が無ければ (発送先×販売マーケット) から自動導出したマーケットプレイス税番号を
    // プレースホルダで表示（保存はされず、代行会社シート/ZSSS_RAW には自動値が流れる）。手入力すると上書き。
    { key: "remarks_3", label: "備考3", editable: "text", mid: true, placeholderKey: "remarks_3_effective" },

    // 展開部
    { key: "recipient_name_effective", label: "宛名", checkFlagKey: "flag_recipient_name", editable: "text", saveField: "recipient_name_override" },
    { key: "buyer_phone_number_effective", label: "電話番号", checkFlagKey: ["flag_phone_country_code", "flag_phone_number_missing"], editable: "text", saveField: "buyer_phone_number_override" },
    { key: "buyer_phone_extension_effective", label: "内線", editable: "text", saveField: "buyer_phone_extension_override" },
    { key: "ship_address_1_effective", label: "住所1", checkFlagKey: "flag_address1_length", editable: "text", saveField: "ship_address_1_override", mid: true },
    { key: "ship_address_2_effective", label: "住所2", checkFlagKey: "flag_address2_length", editable: "text", saveField: "ship_address_2_override", mid: true },
    { key: "ship_address_3_effective", label: "住所3", checkFlagKey: "flag_address3_length", editable: "text", saveField: "ship_address_3_override", mid: true },
    { key: "ship_state_effective", label: "州", checkFlagKey: "flag_state_expanded", editable: "text", saveField: "ship_state_override" },
    { key: "ship_postal_code", label: "郵便番号", checkFlagKey: "flag_postal_code_missing", remoteAreaCell: true },

    // 管理品（キャンセル・返送で保管中の在庫）から出荷：同ASINの未処理管理品がある注文だけボタンを出す
    { key: "kanrihin_ship", label: "管理品", kanrihinShip: true },
    { key: "supplier", label: "仕入先", editable: "select", options: SUPPLIER_OPTIONS },
    { key: "procurement_credit_card", label: "利用クレカ", editable: "select", options: CREDIT_CARD_OPTIONS },
    { key: "supplier_order_number", label: "仕入注文番号", editable: "text" },
    { key: "supplier_shop_name", label: "ショップ名", editable: "text" },
    { key: "supplier_link", label: "リンク", computed: true },
    { key: "procurement_date", label: "仕入日", editable: "date" },
    { key: "request_date", label: "依頼日" },  // 仕入日を入れると自動反映
    { key: "arrival_date", label: "到着予定", editable: "date", holidayInput: true },
    { key: "purchase_price", label: "仕入価格(円)", editable: "number" },
    // 空欄＝販売額の97%を自動算定（薄字で表示）。一部返金予定などで実取引額が違う場合だけ手入力。
    // 手入力値は依頼書・ZSSS_RAW の invoice_price_jpy にサーバ側で反映される。
    { key: "invoice_price_override_jpy", label: "インボイス価格(円)", editable: "number", placeholderKey: "invoice_price_auto_jpy" },
    { key: "points", label: "ポイント", editable: "number" },
    { key: "jan_code", label: "JAN", editable: "text" },
    // ASINの右に「過去の販売回数」を表示（0＝初売れは赤。キャンセル時の返品対応でAmazon仕入れが基本になるため仕入先選定の目安）
    { key: "asin", label: "ASIN", copyClass: "asin-cell", asinCount: true },

    { key: "agent_thankyou_letter", label: "出荷に関する通知" },  // 依頼書J列。代行会社→セラーへの連絡内容（出荷前に対応が要ることがある）
    { key: "agent_option_content", label: "オプション内容" },
    { key: "agent_option_fee", label: "オプション料計" },
    { key: "agent_non_deliverable_weight", label: "配送不可重量" },
    // shipWarnKey: 送料検証で想定から大きく外れたら赤字太字（値＝ツールチップ文言。基準は送料検証タブで設定）
    { key: "agent_shipping_weight", label: "発送重量", shipWarnKey: "ship_warn_weight" },
    { key: "agent_confirmed_weight", label: "確定重量", shipWarnKey: "ship_warn_weight" },
    { key: "agent_deadline", label: "期限" },
    { key: "agent_status", label: "状況" },
    { key: "agent_shipping_fee", label: "送料", shipWarnKey: "ship_warn_carrier" },
    { key: "agent_shipping_fee_total", label: "送料合計", shipWarnKey: "ship_warn_fee" },
    { key: "agent_delivery_area", label: "配送エリア" },
    { key: "agent_synced_at", label: "読戻し日時" },

    { key: "agent_shipping_weight_kg", label: "想定重量(kg)" },
    { key: "actual_weight_kg", label: "実重量(kg)" },  // listed_items→catalog_cache→手入力 で取得したカタログ実重量
    { key: "agent_length_cm", label: "長さ" },
    { key: "agent_width_cm", label: "幅" },
    { key: "agent_height_cm", label: "高さ" },
    { key: "bundle_estimate", label: "同梱推定", bundleEstimate: true },  // 数量2以上・同じorder-idに複数商品のときだけ表示

    { key: "fetch_fee_estimate", label: "手数料見積り", fetchFeeEstimateButton: true },
    { key: "sale_price_used", label: "販売額", profitHighlight: true, saleAmountCell: true, currencyKey: "sale_price_used_currency", splitFlagKey: "settlement_is_split" },
    { key: "net_proceeds_used", label: "入金額(現地)", profitHighlight: true, saleAmountCell: true, currencyKey: "net_proceeds_used_currency", estimateFlagKey: "net_proceeds_is_estimate", splitFlagKey: "settlement_is_split" },
    { key: "net_proceeds_used_jpy", label: "入金額(円)", profitHighlight: true, estimateFlagKey: "net_proceeds_is_estimate", splitFlagKey: "settlement_is_split" },
    { key: "shipping_cost_used", label: "送料(円)", profitHighlight: true, estimateFlagKey: "shipping_cost_is_estimate", qtyMultMark: true, shipWarnKey: "ship_warn_fee" },
    { key: "profit_jpy", label: "利益(円)", profitHighlight: true, estimateFlagKey: "profit_is_estimate", splitFlagKey: "settlement_is_split" },
    { key: "profit_rate_pct", label: "利益率(%)", profitHighlight: true, percentCell: true },

    { key: "order_item_id", label: "order-item-id", copyClass: "orbit-orderid-cell" },
    { key: "sku", label: "SKU", copyClass: "orbit-orderid-cell" },
    { key: "purchase_date", label: "注文日", dateOnly: true },
    { key: "sellercentral_link", label: "セラセン", computed: true },  // 該当注文ページ（バイヤー連絡もここから）
];

const DISPATCH_COL_DEFS = Object.fromEntries(DISPATCH_COLUMNS.map(c => [c.key, c]));
const dispatchCol = (key) => DISPATCH_COL_DEFS[key] || { key, label: key };

// 主行に出す列（左から順）。「これ主行に上げて」「順番入れ替え」はこの配列を編集するだけ。
const DISPATCH_PRIMARY_KEYS = [
    "agent_serial_no", "asin", "kanrihin_mark", "ingredient_mark", "order_id", "promise_date", "profit_rate_pct",
    "issue_summary", "security_badge", "security_note_add", "agent_notice_flag",
    "ship_country", "quantity_purchased", "bundle_parent_no", "product_name_effective", "shipping_type",
    "agent_tracking_number", "agent_weight_recorded_date",
    "shipped_completed", "trouble_flag", "purchased",
    "fetch_fee_estimate",  // 主行に配置。列見出し＝「一括取得」ボタン、見出しに「手数料」、セル＝行ごとの「取得/取得済」（取得済も押せば再取得）
    "remarks", "remarks_2", "remarks_3",
];

// 展開部のセクション（ラベル＋列キー）。振り分け・順番はここを編集。
// key はセクション見出しの色分け用（CSS: .orbit-acc-sec-<key>）。
const DISPATCH_DETAIL_SECTIONS = [
    { key: "memo", label: "バイヤーメモ", custom: "buyerMemo" },
    { key: "buyer", label: "注文者情報", keys: [
        "sellercentral_link",
        // 郵便番号は遠隔地ハイライトを見落とさないよう、視線が最初に通る宛名〜電話番号の間に置く。
        "recipient_name_effective", "ship_postal_code", "buyer_phone_number_effective", "buyer_phone_extension_effective",
        "ship_address_1_effective", "ship_address_2_effective", "ship_address_3_effective",
        "ship_state_effective",
    ] },
    { key: "proc", label: "仕入れ情報", keys: [
        "kanrihin_ship",  // 先頭。対象の管理品が無い注文では項目ごと出さない
        "jan_code",  // asin は主行(DISPATCH_PRIMARY_KEYS)の order_id 左へ移動
        "supplier", "supplier_shop_name", "supplier_order_number", "supplier_link",
        "procurement_credit_card",  // リンクと仕入日の間（利用クレカ選択）
        "procurement_date", "request_date", "arrival_date",
        "purchase_price", "invoice_price_override_jpy", "points",
    ] },
    // agent_thankyou_letter（出荷に関する通知）は展開部の先頭に全幅アラートで別表示（長文でも全文が読める）
    { key: "agent", label: "代行会社", keys: [
        "agent_option_content", "agent_option_fee", "agent_non_deliverable_weight",
        "agent_shipping_weight", "agent_confirmed_weight", "agent_deadline", "agent_status",
        "agent_shipping_fee", "agent_shipping_fee_total", "agent_delivery_area", "agent_synced_at",
    ] },
    { key: "dims", label: "サイズ・重量", keys: ["agent_shipping_weight_kg", "actual_weight_kg", "agent_length_cm", "agent_width_cm", "agent_height_cm", "bundle_estimate"] },
    { key: "profit", label: "利益", keys: [
        // fetch_fee_estimate は DISPATCH_PRIMARY_KEYS（主行）へ移動済み
        "sale_price_used", "net_proceeds_used", "net_proceeds_used_jpy",
        "shipping_cost_used", "profit_jpy", "profit_rate_pct",
    ] },
    { key: "ref", label: "参照", keys: ["order_item_id", "sku", "purchase_date"] },
];

// --- ▼ SECTION 00-2: 仕入れ管理 列定義 ▼ ---
// SUPPLIER_OPTIONS は SECTION 00-1a で定義済み（発注管理と共用）。

const PROCUREMENT_COLUMNS = [
    // --- 出荷完了フラグ（押し間違えてもボタンをもう一度押せば解除できる。行全体がグレーアウトされる） ---
    { key: "shipped_completed", label: "出荷完了", shippedToggle: true },

    // --- 仕入れ・出荷時に頻繁にチェックする項目（発注管理側のN番号と対応づけて左端に配置） ---
    { key: "agent_serial_no", label: "N番号", highlight: true },  // 発注管理タブで入力（読取専用）
    { key: "asin", label: "ASIN", copyClass: "asin-cell", highlight: true },
    { key: "procurement_date", label: "仕入日", editable: "date", highlight: true },
    { key: "arrival_date", label: "到着予定日", editable: "date", highlight: true, holidayInput: true },

    { key: "promise_date", label: "出荷期日", dateOnly: true, deadline: true, holidayMark: true },
    { key: "purchase_date", label: "注文日", dateOnly: true },

    // --- 発注管理で代行会社シートを取り込むと入る項目（出荷に必要な情報を1画面で確認できるようここにも表示） ---
    { key: "remarks", label: "備考1(通常通知)" },
    { key: "remarks_2", label: "備考2(仕入追跡)" },
    { key: "remarks_3", label: "備考3(GST/BAT)", displayKey: "remarks_3_effective" },  // 手入力が無ければ自動導出したマーケットプレイス税番号を表示
    { key: "agent_tracking_number", label: "トラッキング(海外向け)", copyClass: "orbit-orderid-cell" },
    { key: "agent_weight_recorded_date", label: "発送重量記入日", redUntilShipped: true },
    { key: "agent_confirmed_weight", label: "確定重量" },
    { key: "agent_shipping_fee_total", label: "送料合計" },

    { key: "order_id", label: "order-id", copyClass: "orbit-orderid-cell", marketColor: true },
    { key: "order_item_id", label: "order-item-id" },
    // JANをグループの先頭にしてトグルボタンを表示（JAN自体はgroupHeadなので折りたたんでも隠れない）。
    // 折りたたみ対象は商品名〜国まで（仕入先以降の入力欄は常に表示する）
    { key: "jan_code", label: "JAN", editable: "text", group: "procShrink", groupHead: true },
    { key: "product_name", label: "商品名", group: "procShrink" },
    { key: "quantity_purchased", label: "数量", group: "procShrink" },
    { key: "ship_country", label: "国", group: "procShrink" },

    { key: "supplier", label: "仕入先", editable: "select", options: SUPPLIER_OPTIONS },
    { key: "supplier_order_number", label: "注文番号", editable: "text" },
    { key: "supplier_shop_name", label: "ショップ名", editable: "text" },
    { key: "supplier_link", label: "注文リンク", computed: true },
    { key: "purchase_price", label: "仕入価格(円)", editable: "number" },

    // --- 実利益。入金額は「決済レポート実績」＞「手数料見積り概算」の順で採用、送料は
    //     「代行会社確定額」＞「ZSSS予測概算」の順で採用（円換算、いずれか概算のときは(概算)と表示） ---
    { key: "fetch_fee_estimate", label: "", fetchFeeEstimateButton: true },
    { key: "sale_price_used", label: "販売額(現地通貨)", profitHighlight: true, saleAmountCell: true, currencyKey: "sale_price_used_currency", splitFlagKey: "settlement_is_split" },
    { key: "net_proceeds_used", label: "入金額(現地通貨)", profitHighlight: true, saleAmountCell: true, currencyKey: "net_proceeds_used_currency", estimateFlagKey: "net_proceeds_is_estimate", splitFlagKey: "settlement_is_split" },
    { key: "net_proceeds_used_jpy", label: "入金額(円)", profitHighlight: true, estimateFlagKey: "net_proceeds_is_estimate", splitFlagKey: "settlement_is_split" },
    { key: "shipping_cost_used", label: "送料(円)", profitHighlight: true, estimateFlagKey: "shipping_cost_is_estimate", qtyMultMark: true },
    { key: "profit_jpy", label: "利益(円)", profitHighlight: true, estimateFlagKey: "profit_is_estimate", splitFlagKey: "settlement_is_split" },
    { key: "profit_rate_pct", label: "利益率(%)", profitHighlight: true, percentCell: true },
];

// --- ▼ SECTION 00-2b: 領収書タブ 列定義 ▼ ---
// 仕入れ領収書の保管チェック専用一覧。照合作業で使う項目だけを N番昇順で並べる。
// データは発注管理と同じ dispatchRowsCache（/orbit/orders）を流用。
const RECEIPT_COLUMNS = [
    { key: "agent_serial_no", label: "N番", highlight: true },
    { key: "procurement_date", label: "仕入日" },
    { key: "asin", label: "ASIN", copyClass: "asin-cell" },
    { key: "jan_code", label: "JAN", copyClass: "orbit-orderid-cell" },
    { key: "supplier", label: "仕入先" },
    { key: "supplier_order_number", label: "仕入注文番号", copyClass: "orbit-orderid-cell" },
    { key: "supplier_shop_name", label: "ショップ名", copyClass: "orbit-orderid-cell" },
    { key: "procurement_credit_card", label: "利用クレカ" },
    { key: "purchase_price", label: "仕入金額(円)" },
    { key: "supplier_link", label: "リンク", linkCopy: true },
    { key: "invoice_saved", label: "領収書", flagToggle: true, flagOnLabel: "保存済", flagOffLabel: "未保存" },
];

// --- ▼ SECTION 00-3: 買い手履歴タブ 列定義 ▼ ---
// 買い手購入履歴はAmazon注文レポートの生データ＋N番だけの一覧（過去に買ったことがあるかの確認用）。
const BUYER_HISTORY_COLUMNS = [
    { key: "agent_serial_no", label: "N番" },
    { key: "purchase_date", label: "購入日", dateOnly: true },
    { key: "order_id", label: "order-id", copyClass: "orbit-orderid-cell" },
    { key: "order_item_id", label: "order-item-id" },
    { key: "buyer_name", label: "buyer-name" },
    { key: "recipient_name", label: "recipient-name" },
    { key: "ship_address_1", label: "住所1" },
    { key: "ship_city", label: "市区町村" },
    { key: "ship_state", label: "州" },
    { key: "ship_postal_code", label: "郵便番号" },
    { key: "ship_country", label: "国" },
    { key: "sku", label: "sku" },
    { key: "product_name", label: "product-name" },
    { key: "quantity_purchased", label: "数量" },
    { key: "source", label: "区分" },
    { key: "archived_at", label: "アーカイブ日時" },
];

// 返品・セキュリティメモ一覧（発注管理タブの「📝メモ追加」で登録した内容の確認用）
const SECURITY_NOTES_COLUMNS = [
    { key: "created_at", label: "登録日時" },
    { key: "recipient_name", label: "recipient-name" },
    { key: "ship_address_1", label: "住所1" },
    { key: "ship_postal_code", label: "郵便番号" },
    { key: "order_id", label: "order-id", copyClass: "orbit-orderid-cell" },
    { key: "order_item_id", label: "order-item-id" },
    { key: "note", label: "メモ", wide: true },
];

// 旧スプレッドシートの仕入先別リンク生成ロジックを移植
function buildSupplierLink(supplier, orderNumber) {
    if (!supplier || !orderNumber || supplier === "-") return "";
    const num = String(orderNumber);

    switch (supplier) {
        case "Amazon":
            return `https://www.amazon.co.jp/gp/your-account/order-details/ref=ppx_yo_dt_b_order_details_o00?ie=UTF8&orderID=${num.slice(0, 19)}`;
        case "Rakuten":
        case "Rakuten2":
            return `https://order.my.rakuten.co.jp/?page=myorder&act=detail_view&shop_id=${num.slice(0, 6)}&order_number=${num.slice(0, 26)}`;
        case "Qoo10":
            return `https://www.qoo10.jp/gmkt.inc/My/BuyerReceiptPop.aspx?pack_no=${num.slice(0, 10)}`;
        case "marunishi":
            return "https://ec2.d-apri.com/receipt/yahoo/login.html?cid=f-marunishi";
        case "marunishi2":
            return "https://ec2.d-apri.com/receipt/yahoo/login.html?cid=f-marunishiweb2nd";
        case "marunishi3":
            return "https://ec2.d-apri.com/receipt/yahoo/login.html?cid=f-marunishi3";
        case "ﾔﾏﾀﾞｳｪﾌﾞｺﾑ":
            return `https://www.yamada-denkiweb.com/shop/customer/historydetail.aspx?order_id=${num.slice(0, 10)}`;
        case "PayPay":
            return `https://www.qoo10.jp/gmkt.inc/My/BuyerReceiptPop.aspx?pack_no=${num.slice(0, 9)}`;
        case "Yahoo":
            return "https://odhistory.shopping.yahoo.co.jp/order-history/list?sc_i=shp_pc_top_searchBox_order_history";
        case "au":
            return `https://wowma.jp/bep/m/sucinfo?id=${num.slice(0, 9)}`;
        default:
            return "";
    }
}

// セラーセントラルの該当注文ページ（バイヤーへの連絡もここから1クリック）。
// 販売マーケット（marketplace_country）で地域ドメインを切り替える。
function buildSellerCentralLink(orderId, country) {
    if (!orderId) return "";
    const domain = {
        US: "sellercentral.amazon.com",
        CA: "sellercentral.amazon.ca",
        AU: "sellercentral.amazon.com.au",
        SG: "sellercentral.amazon.sg",
        JP: "sellercentral.amazon.co.jp",
        UK: "sellercentral.amazon.co.uk",
        DE: "sellercentral.amazon.de",
    }[String(country || "").toUpperCase()] || "sellercentral.amazon.com";
    return `https://${domain}/orders-v3/order/${encodeURIComponent(orderId)}`;
}

// 出荷期日（promise-date）の残り日数に応じた警告クラス（3日前:青／1日前:オレンジ／当日〜超過:赤）
function getDeadlineColorClass(promiseDate) {
    if (!promiseDate) return "";

    const deadline = new Date(String(promiseDate).slice(0, 10));
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    deadline.setHours(0, 0, 0, 0);

    const diffDays = Math.round((deadline - today) / 86400000);

    if (diffDays <= 0) return "orbit-deadline-red";
    if (diffDays === 1) return "orbit-deadline-orange";
    if (diffDays === 2 || diffDays === 3) return "orbit-deadline-blue";
    return "";
}

// --- ▼ SECTION 00-3b: 休業日（発送代行会社の休日）判定 ▼ ---
// 内閣府の祝日(jp_holidays)＋手動登録の長期休業(orbit_agent_closures)＋土日を「休業日」とみなす。
// 商品が休業日に到着すると受け取れない／祝日は出荷できないため、到着予定日・出荷期日に色付けして
// 出荷期限の前倒し依頼に気づけるようにする。データは initOrbit 内の loadHolidays() で取得。
const HOLIDAY_STATE = {
    jpHolidays: new Map(),   // "YYYY-MM-DD" -> 祝日名
    closures: [],            // [{ start_date, end_date, label }]
};

// "YYYY/MM/DD" も "YYYY-MM-DD" も、時刻付きも受けて "YYYY-MM-DD" に正規化（不正なら""）
function orbitHolidayKey(dateStr) {
    if (!dateStr) return "";
    const s = String(dateStr).trim().slice(0, 10).replace(/\//g, "-");
    return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s : "";
}

// 休業日判定。戻り値 { nonWorking: bool, reason: 表示用の理由文 }
function orbitHolidayInfo(dateStr) {
    const key = orbitHolidayKey(dateStr);
    if (!key) return { nonWorking: false, reason: "" };

    const jpName = HOLIDAY_STATE.jpHolidays.get(key);
    if (jpName) return { nonWorking: true, reason: `祝日（${jpName}）` };

    for (const c of HOLIDAY_STATE.closures) {
        if (key >= c.start_date && key <= c.end_date) {
            return { nonWorking: true, reason: c.label ? `休業（${c.label}）` : "休業" };
        }
    }

    // 土日（ローカルタイムのずれを避けるため正午でパース）
    const dow = new Date(`${key}T12:00:00`).getDay();
    if (dow === 0) return { nonWorking: true, reason: "日曜" };
    if (dow === 6) return { nonWorking: true, reason: "土曜" };

    return { nonWorking: false, reason: "" };
}

// 出荷期日など「表示専用の日付セル」用：休業日なら日付の右に付ける「休」マーク
// （土日も含むので「祝」ではなく「休」）
function orbitHolidayMark(dateStr) {
    const info = orbitHolidayInfo(dateStr);
    if (!info.nonWorking) return "";
    return ` <span class="orbit-holiday-mark" title="${orbitEscapeHtml(info.reason)}">休</span>`;
}

// order-idの先頭桁でマーケットプレイスを判定して色分け（旧スプレッドシートと同じ基準）。
// 1→US(白) ／ 7→CA(薄いオレンジ) ／ 2・5→AU(水色)。出荷完了行のグレーアウトが優先される。
function getOrderMarketColorClass(orderId) {
    const s = String(orderId ?? "").trim();
    if (/^1/.test(s)) return "orbit-market-us";
    if (/^7/.test(s)) return "orbit-market-ca";
    if (/^[25]/.test(s)) return "orbit-market-au";
    return "";
}

const JPY_ROUNDED_KEYS = ["net_proceeds_used_jpy", "shipping_cost_used", "profit_jpy", "predicted_shipping_fee"];

// 見積り(概算)・1注文複数商品の按分(按分)の目印。決済実績が確定していれば両方falseになる想定
function estimateSuffix(col, r) {
    if (col.estimateFlagKey && r[col.estimateFlagKey]) return " (概算)" + qtyMultSuffix(col, r);
    if (col.splitFlagKey && r[col.splitFlagKey]) return " (按分)";
    return qtyMultSuffix(col, r);
}

// 予測送料を「1個分×数量」で出している行の目印（×N）。送料(円)は確定送料に切り替わったら付けない。
function qtyMultSuffix(col, r) {
    if (!col.qtyMultMark) return "";
    const n = r.predicted_shipping_qty;
    if (!(n >= 2)) return "";
    if (col.estimateFlagKey && !r[col.estimateFlagKey]) return "";
    if (col.key === "shipping_cost_used" && r.shipping_cost_is_bundle) {
        return ` <span class="orbit-qty-mult" title="${n}個を1箱で送った場合の同梱推定送料（サイズ・重量の段の「同梱推定」）">同梱</span>`;
    }
    return ` <span class="orbit-qty-mult" title="1個分の予測送料 × 数量${n}">×${n}</span>`;
}

// 同梱推定（サイズ・重量の段）。確定送料が出るまでは、この送料（按分後）で利益を見積もる。
function bundleEstimateText(r) {
    const b = r.bundle_estimate;
    if (!b) return "";
    const members = (b.serials || []).length > 1 ? `　同梱 N${b.serials.join("・")}` : "";
    const head = (b.item_count > 1 ? `${b.qty}個（${b.item_count}商品）` : `${b.qty}個`) + members;
    if (b.missing_dims) return `${head}：寸法が分からない商品があるため推定できません`;
    const kg = (v, d) => (v == null ? "-" : `${Number(v).toFixed(d)}kg`);
    const actualNote = b.unit_actual_weight_kg != null ? `（${Number(b.unit_actual_weight_kg)}×${b.qty}）` : "";
    const fee = b.shipping_fee != null
        ? `¥${Math.round(b.shipping_fee).toLocaleString()}`
        : (b.billable_weight_kg != null ? "運賃表の範囲外" : "-");
    const parts = [
        `箱 ${b.length_cm}×${b.width_cm}×${b.height_cm}cm`,
        `実重量 ${b.actual_weight_kg == null ? "-" : `${Math.round(b.actual_weight_kg * 1000) / 1000}kg`}${actualNote}`,
        `容積重量 ${kg(b.volumetric_weight_kg, 2)}`,
        `<b>請求重量 ${kg(b.billable_weight_kg, 1)}</b>`,
        `送料 ${fee}`,
    ];
    const warn = b.weight_override
        ? ` <span class="orbit-text-red" title="重量帯を手動指定している商品は、カタログの寸法・重量が正しくない可能性があります">※重量帯手動指定あり</span>`
        : "";
    return `${head}：${parts.join(" ／ ")}${warn}`;
}

// 日付欄はネイティブ <input type="date"> で扱う。表示は ISO(YYYY-MM-DD) が必須なので
// 保存済みの値（既存データは "YYYY/MM/DD"）を ISO へ変換して value に入れる。
// 保存時は逆変換してスラッシュ区切りへ戻し、DB・代行会社CSV・依頼書シートの形式を従来どおりに保つ。
function orbitDateToISO(v) {
    if (v === null || v === undefined || v === "") return "";
    const s = String(v).trim().slice(0, 10).replace(/\//g, "-");
    return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s : "";
}
function orbitISOToSlash(v) {
    return /^\d{4}-\d{2}-\d{2}$/.test(v || "") ? v.replace(/-/g, "/") : (v || "");
}

function fmtValue(col, value) {
    if (value === null || value === undefined) return "";
    if (col.dateOnly && typeof value === "string") return value.slice(0, 10);
    if (col.key === "notified_at") return value ? "済" : "";
    if (JPY_ROUNDED_KEYS.includes(col.key) && typeof value === "number") return Math.round(value).toLocaleString();
    if (col.key === "actual_weight_kg" && typeof value === "number") return (Math.round(value * 1000) / 1000).toLocaleString();
    return value;
}

// --- ▼ SECTION 00-3: テーブル共通描画・保存処理 ▼ ---
// 列グループの折りたたみ／展開で幅が変わるため、対応する上部スクロールバー（あれば）の内側要素の幅を再計算する
function syncTopScrollWidth(table) {
    if (!table) return;
    const wrapper = table.closest(".table-wrapper");
    const topScroll = wrapper?.previousElementSibling;
    if (!topScroll || !topScroll.classList.contains("orbit-top-scroll")) return;
    const inner = topScroll.firstElementChild;
    if (inner) inner.style.width = `${table.scrollWidth}px`;
}

function renderTableHeader(thead, columns, { sortable, onSort, sortState } = {}) {
    // 折りたたみ可能な列グループ（Excelの列グループ相当）。現在どのグループが
    // 折りたたみ中かは <table> 要素のクラスで管理しているので、再描画時はそれを見て復元する。
    const table = thead.closest("table");
    const collapsedGroups = new Set(
        table ? columns.filter(c => c.group && table.classList.contains(`orbit-collapsed-${c.group}`)).map(c => c.group) : []
    );

    thead.innerHTML = columns.map(col => {
        let extraHeadClass = [
            (col.group && !col.groupHead) ? `orbit-group-${col.group}` : "",
            col.highlight ? "orbit-check-highlight" : "",
            col.profitHighlight ? "orbit-profit-highlight" : "",
            col.deadline ? "orbit-deadline-col" : "",
        ].filter(Boolean).join(" ");
        if (col.key === "agent_serial_no") extraHeadClass = `${extraHeadClass} orbit-serial-cell`.trim();
        const groupClass = extraHeadClass ? ` ${extraHeadClass}` : "";
        const toggleBtn = col.groupHead
            ? `<button type="button" class="orbit-group-toggle-btn" data-group="${col.group}" title="折りたたみ/展開">${collapsedGroups.has(col.group) ? "▸" : "▾"}</button> `
            : "";

        // 手数料見積り列のヘッダーには、表示中の未取得行だけをまとめて取得する一括ボタンを出す
        if (col.fetchFeeEstimateButton) {
            return `<th class="${groupClass.trim()}">手数料<br><button type="button" class="orbit-fetch-fee-all-btn btn-blue" style="margin-top:2px;" title="表示中の未取得（「取得」）行だけをまとめて取得します">一括取得</button></th>`;
        }

        // 出荷通知列のヘッダーには、出荷通知済み（shipped_completed）の行を一覧から隠す/戻すトグルを出す。
        // ボタン文言と色は描画後に updateDispatchHideNotifiedLabel() が現在の状態に合わせて上書きする。
        if (col.shippedFilterButton) {
            return `<th class="${groupClass.trim()}">${col.label}<br><button type="button" class="orbit-dispatch-hide-notified-btn btn-blue" style="margin-top:2px;" title="出荷通知済みの注文を一覧から隠す/表示する">済を隠す</button></th>`;
        }

        if (!sortable || col.blank || col.deleteButton || col.key === "supplier_link") {
            return `<th class="${groupClass.trim()}">${toggleBtn}${col.label}</th>`;
        }
        const arrow = sortState && sortState.key === col.key ? (sortState.dir === "asc" ? " ▲" : " ▼") : "";
        return `<th class="orbit-sortable-th${groupClass}" data-sort-key="${col.key}" style="cursor:pointer;" title="クリックで並び替え">${toggleBtn}${col.label}${arrow}</th>`;
    }).join("");

    if (sortable) {
        thead.querySelectorAll(".orbit-sortable-th").forEach(th => {
            th.addEventListener("click", () => onSort?.(th.dataset.sortKey));
        });
    }

    thead.querySelectorAll(".orbit-group-toggle-btn").forEach(btn => {
        btn.addEventListener("click", (e) => {
            e.stopPropagation();
            const group = btn.dataset.group;
            if (!table || !group) return;
            const collapsed = table.classList.toggle(`orbit-collapsed-${group}`);
            btn.textContent = collapsed ? "▸" : "▾";
            syncTopScrollWidth(table);
        });
    });
}

// 行の並び替え（文字列・数値どちらも簡易比較。空値は末尾に回す）
function sortRowsByKey(rows, key, dir) {
    const sorted = [...rows].sort((a, b) => {
        const av = a[key];
        const bv = b[key];
        if (av === null || av === undefined || av === "") return 1;
        if (bv === null || bv === undefined || bv === "") return -1;
        if (av < bv) return dir === "asc" ? -1 : 1;
        if (av > bv) return dir === "asc" ? 1 : -1;
        return 0;
    });
    return sorted;
}

function renderTableRows(tbody, columns, rows, { grayShipped } = {}) {
    tbody.innerHTML = "";

    rows.forEach(r => {
        const tr = document.createElement("tr");
        tr.dataset.orderItemId = r.order_item_id;
        // キャンセル注文（発送種別＝キャンセル）は仕入れ時の誤発注防止のため全タブで行を緑にする。
        // 出荷完了を押したら、他の完了行と同じくグレーアウトへ切り替える。
        const isCancelOrder = (r.shipping_type || "").trim() === "キャンセル";
        if (r.shipped_completed && (grayShipped || isCancelOrder)) {
            tr.classList.add("orbit-row-shipped");
        } else if (isCancelOrder) {
            tr.classList.add("orbit-row-cancel");
        } else if (!r.purchased && !r.shipped_completed) {
            // 仕入確認が未チェックの行を薄黄色に（仕入れ忘れ防止。キャンセル緑・出荷完了グレーが優先）
            tr.classList.add("orbit-row-unpurchased");
        }

        tr.innerHTML = columns.map(col => {
            let cellClass = col.deadline ? `orbit-deadline-col ${getDeadlineColorClass(r[col.key])}`.trim() : "";
            if (col.group && !col.groupHead) cellClass = `${cellClass} orbit-group-${col.group}`.trim();
            if (col.checkFlagKey && [].concat(col.checkFlagKey).some(k => r[k])) cellClass = `${cellClass} orbit-issue-flag`.trim();
            if (col.highlight) cellClass = `${cellClass} orbit-check-highlight`.trim();
            if (col.profitHighlight) cellClass = `${cellClass} orbit-profit-highlight`.trim();
            if (col.redUntilShipped && r[col.key] && !r.shipped_completed) cellClass = `${cellClass} orbit-text-red`.trim();
            if (col.key === "agent_serial_no") cellClass = `${cellClass} orbit-serial-cell`.trim();
            // JANを取込時に同ASINの過去注文から自動補完した行 → 淡色マーク（手修正すると外れる）
            if (col.key === "jan_code" && r.jan_from_history) cellClass = `${cellClass} orbit-jan-from-history`.trim();
            if (col.marketColor) cellClass = `${cellClass} ${getOrderMarketColorClass(r[col.key])}`.trim();
            if (col.qtyWarn && Number(r[col.key]) >= 2) cellClass = `${cellClass} orbit-qty-warn`.trim();

            if (col.shippedToggle) {
                const done = !!r[col.key];
                return `<td class="${cellClass}" style="text-align:center;"><button type="button" class="orbit-shipped-toggle-btn ${done ? "btn-red" : "btn-blue"}" data-order-item-id="${r.order_item_id}" data-shipped="${done ? 1 : 0}">${done ? "解除" : "出荷完了"}</button></td>`;
            }

            if (col.flagToggle) {
                const on = !!r[col.key];
                return `<td class="${cellClass}" style="text-align:center;"><button type="button" class="orbit-flag-toggle-btn ${on ? "is-on" : "is-off"}" data-order-item-id="${r.order_item_id}" data-field="${col.key}" data-value="${on ? 1 : 0}">${on ? (col.flagOnLabel || "ON") : (col.flagOffLabel || "OFF")}</button></td>`;
            }

            if (col.key === "supplier_link") {
                const link = buildSupplierLink(r.supplier, r.supplier_order_number);
                if (!link) return "<td></td>";
                if (col.linkCopy) {
                    return `<td style="white-space:nowrap;"><a href="${link}" target="_blank" rel="noopener">開く</a> <span class="orbit-link-copy" data-url="${orbitEscapeHtml(link)}" style="color:#007bff;text-decoration:underline;cursor:pointer;" title="リンクをコピー">コピー</span></td>`;
                }
                return `<td><a href="${link}" target="_blank" rel="noopener">開く</a></td>`;
            }

            if (col.deleteButton) {
                return `<td><button type="button" class="orbit-row-delete-btn btn-red" data-order-item-id="${r.order_item_id}">削除</button></td>`;
            }

            if (col.moveButtons) {
                return `<td style="white-space:nowrap;">
                    <button type="button" class="orbit-move-up-btn" data-order-item-id="${r.order_item_id}" title="上へ">▲</button>
                    <button type="button" class="orbit-move-down-btn" data-order-item-id="${r.order_item_id}" title="下へ">▼</button>
                </td>`;
            }

            if (col.fetchCatalogButton) {
                if (r.dims_source || !r.asin) return "<td></td>";
                return `<td><button type="button" class="orbit-fetch-catalog-btn btn-blue" data-asin="${r.asin}" data-order-item-id="${r.order_item_id}">API取得</button></td>`;
            }

            if (col.fetchFeeEstimateButton) {
                // 決済レポート実績が既にあれば手数料見積りは不要。
                // item_priceが無くても、ボタン側でAmazon注文詳細(Orders API)から自動取得する。
                if (r.net_proceeds != null || !r.asin) return "<td></td>";
                const fetched = r.fee_estimate_amount != null;
                const label = fetched ? "取得済" : "取得";
                return `<td><button type="button" class="orbit-fetch-fee-btn btn-blue" data-order-item-id="${r.order_item_id}"${fetched ? ' data-fee-fetched="1"' : ''}>${label}</button></td>`;
            }

            if (col.percentCell) {
                if (r[col.key] == null) return `<td class="${cellClass}"></td>`;
                const negClass = r[col.key] < 0 ? " orbit-text-red" : "";
                return `<td class="${cellClass}${negClass}">${(Math.round(r[col.key] * 10) / 10).toLocaleString()}%</td>`;
            }

            if (col.issueSummary) {
                const active = DISPATCH_ISSUE_FLAGS.filter(f => r[f.key]);
                if (!active.length) return "<td></td>";
                return `<td class="orbit-issue-flag" style="text-align:center;" title="${active.map(f => f.label).join(" / ")}">⚠</td>`;
            }

            if (col.repeatBadge) {
                const count = r.repeat_buyer_count || 0;
                // 初回（履歴0〜1件）は表示しない。2件以上一致したときだけリピーターとして数字を出す。
                if (count < 2) return "<td></td>";
                return `<td class="orbit-repeat-flag" style="text-align:center;" title="過去${count}回購入しています">${count}</td>`;
            }

            if (col.securityBadge) {
                const notes = r.security_notes || [];
                if (!notes.length) return "<td></td>";
                return `<td class="orbit-security-flag" style="text-align:center;" title="${notes.map(n => n.note).join(" / ")}">⚠要注意</td>`;
            }

            if (col.securityNoteButton) {
                return `<td><button type="button" class="orbit-security-note-btn" data-order-item-id="${r.order_item_id}">📝メモ追加</button></td>`;
            }

            if (col.blank) return "<td></td>";

            if (col.saleAmountCell) {
                if (r[col.key] == null) return `<td class="${cellClass}"></td>`;
                const amount = Math.round(r[col.key] * 100) / 100;
                const currency = r[col.currencyKey] || "";
                return `<td class="${cellClass}">${amount.toLocaleString()} ${currency}${estimateSuffix(col, r)}</td>`;
            }

            if (col.estimateFlagKey || col.splitFlagKey || col.qtyMultMark) {
                const suffix = r[col.key] != null ? estimateSuffix(col, r) : "";
                return `<td class="${cellClass}">${fmtValue(col, r[col.key])}${suffix}</td>`;
            }

            if (col.copyClass && !col.editable) {
                return `<td class="${cellClass}"><span class="${col.copyClass}" style="color:#007bff; text-decoration:underline; cursor:pointer;" title="クリックでコピー">${fmtValue(col, r[col.key])}</span></td>`;
            }

            if (col.editable === "select") {
                const current = r[col.key] ?? "";
                const options = col.options.map(opt =>
                    `<option value="${opt}"${opt === current ? " selected" : ""}>${opt}</option>`
                ).join("");
                return `<td class="${cellClass}"><select class="orbit-manual" data-field="${col.key}">${options}</select></td>`;
            }

            if (col.editable) {
                const raw = r[col.key] ?? "";
                const value = col.editable === "date" ? orbitDateToISO(raw) : raw;
                let inputClass = col.wide ? "orbit-manual orbit-manual-wide"
                    : col.mid ? "orbit-manual orbit-manual-mid"
                    : "orbit-manual";
                const phVal = (!value && col.placeholderKey) ? (r[col.placeholderKey] || "") : "";
                const phAttr = phVal ? ` placeholder="${orbitEscapeHtml(phVal)}"` : "";
                // 到着予定日が休業日（土日祝＋長期休業）なら入力欄をグレー＋赤太字にする
                const hol = col.holidayInput ? orbitHolidayInfo(value) : null;
                if (hol && hol.nonWorking) inputClass += " orbit-date-holiday";
                const titleTxt = (hol && hol.nonWorking) ? hol.reason : (value || phVal);
                return `<td class="${cellClass}"><input type="${col.editable}" class="${inputClass}"${phAttr} data-field="${col.saveField || col.key}" value="${orbitEscapeHtml(value)}" title="${orbitEscapeHtml(titleTxt)}"></td>`;
            }

            const holMark = col.holidayMark ? orbitHolidayMark(r[col.key]) : "";
            return `<td class="${cellClass}">${fmtValue(col, r[col.displayKey] ?? r[col.key])}${holMark}</td>`;
        }).join("");

        tbody.appendChild(tr);
    });
}

// ===== 発注管理タブ：アコーディオン行レンダラ =====
// 1注文＝主行1行（±で展開）＋ 隠し詳細行（段組み）。横に伸びない。
// セルの見た目ロジックは renderTableRows と重複するが、詳細部は <td> ではなく label+value の
// インライン要素で描くため専用に持つ（他タブのレンダラには影響させない）。
// 遠隔地（DHL/FedEx）該当時だけ郵便番号セルを着色（案A）。非該当は無着色でクラッターを増やさない。
// DHLのみ＝橙 / FedExのみ＝赤 / 両方＝濃赤。ホバーで該当レンジ（remote_area_note）を表示。
function remoteAreaCellClass(r) {
    const dhl = !!r.flag_remote_area_dhl;
    const fedex = !!r.flag_remote_area_fedex;
    if (dhl && fedex) return " orbit-remote-area is-both";
    if (fedex) return " orbit-remote-area is-fedex";
    if (dhl) return " orbit-remote-area is-dhl";
    return "";
}

function dispCellClass(col, r) {
    let c = col.deadline ? `orbit-deadline-col ${getDeadlineColorClass(r[col.key])}`.trim() : "";
    if (col.checkFlagKey && [].concat(col.checkFlagKey).some(k => r[k])) c += " orbit-issue-flag";
    if (col.remoteAreaCell) c += remoteAreaCellClass(r);
    if (col.highlight) c += " orbit-check-highlight";
    if (col.profitHighlight) c += " orbit-profit-highlight";
    if (col.redUntilShipped && r[col.key] && !r.shipped_completed) c += " orbit-text-red";
    // JANを取込時に同ASINの過去注文から自動補完した行 → 淡色マーク（手修正すると外れる）
    if (col.key === "jan_code" && r.jan_from_history) c += " orbit-jan-from-history";
    if (col.key === "agent_serial_no") c += " orbit-serial-cell";
    if (col.key === "agent_serial_no" && r.seller_memo_flag) c += " orbit-serial-memo-flag";
    if (col.marketColor) c += " " + getOrderMarketColorClass(r[col.key]);
    if (col.qtyWarn && Number(r[col.key]) >= 2) c += " orbit-qty-warn";
    if (col.shipWarnKey && r[col.shipWarnKey] && r[col.key] != null && r[col.key] !== "") c += " orbit-ship-warn";
    return c.trim();
}

function dispCellInner(col, r) {
    const html = dispCellInnerBase(col, r);
    // 送料検証の警告は理由（想定→実際）をツールチップで見せる
    return (col.shipWarnKey && r[col.shipWarnKey] && html !== "")
        ? `<span title="${orbitEscapeHtml(r[col.shipWarnKey])}">${html}</span>`
        : html;
}

function dispCellInnerBase(col, r) {
    if (col.issueSummary) {
        const active = DISPATCH_ISSUE_FLAGS.filter(f => r[f.key]);
        if (!active.length) return "";
        const tip = active.map(f => f.label).join(" / ");
        const n = active.length > 1 ? ` ${active.length}` : "";
        return `<span class="orbit-issue-badge" title="${tip}">⚠ 不備${n}</span>`;
    }
    if (col.securityBadge) {
        const notes = r.security_notes || [];
        return notes.length ? `<span class="orbit-security-flag" title="${notes.map(n => n.note).join(" / ")}">⚠要注意</span>` : "";
    }
    if (col.securityNoteButton) {
        return `<button type="button" class="orbit-security-note-btn" data-order-item-id="${r.order_item_id}">📝</button>`;
    }
    if (col.agentNoticeFlag) {
        const txt = (r.agent_thankyou_letter || "").trim();
        if (!txt || r.shipped_completed) return "";
        return `<span class="orbit-agent-notice" title="${orbitEscapeHtml(txt)}">📩要対応</span>`;
    }
    if (col.shippedToggle) {
        const done = !!r[col.key];
        return `<button type="button" class="orbit-shipped-toggle-btn ${done ? "btn-red" : "btn-blue"}" data-order-item-id="${r.order_item_id}" data-shipped="${done ? 1 : 0}">${done ? "解除" : (col.label || "出荷完了")}</button>`;
    }
    if (col.flagToggle) {
        const on = !!r[col.key];
        return `<button type="button" class="orbit-flag-toggle-btn ${on ? "is-on" : "is-off"}" data-order-item-id="${r.order_item_id}" data-field="${col.key}" data-value="${on ? 1 : 0}">${on ? (col.flagOnLabel || "ON") : (col.flagOffLabel || "OFF")}</button>`;
    }
    if (col.kanrihinMark) {
        if (r.kanrihin_used_management_no) {
            return `<span class="orbit-kanrihin-mark is-used" title="管理品 ${orbitEscapeHtml(r.kanrihin_used_management_no)} から出荷済">管</span>`;
        }
        const nos = r.kanrihin_available_nos || [];
        if (!nos.length) return "";
        return `<span class="orbit-kanrihin-mark" title="管理品あり（在庫${nos.length}）${orbitEscapeHtml(nos.join(" / "))}">管</span>`;
    }
    if (col.ingredientMark) {
        const parts = [];
        if (r.ingredient_listed) {
            parts.push(`<span class="orbit-ingredient-mark" title="成分台帳にあり（備考1に成分を自動記入）
${orbitEscapeHtml(r.ingredient_text || "（成分なし）")}">成</span>`);
        }
        // 文書管理で対象ASINに登録された定型文があれば、説明（なければ「文」マーク）をクリックで開けるようにする
        const docCount = (r.doc_template_ids || []).length;
        const docAttr = docCount
            ? ` data-doc-asin="${orbitEscapeHtml(r.asin || "")}" title="クリックで定型文を開く（${docCount}件）"`
            : ` title="成分台帳の説明"`;
        if (r.ingredient_note) {
            parts.push(`<span class="orbit-ingredient-note${docCount ? " orbit-doc-link" : ""}"${docAttr}>${orbitEscapeHtml(r.ingredient_note)}</span>`);
        } else if (docCount) {
            parts.push(`<span class="orbit-doc-mark orbit-doc-link"${docAttr}>文</span>`);
        }
        if (r.ingredient_remarks_mismatch) {
            parts.push(`<span class="orbit-text-red" title="備考1に自動で書いた成分が見つかりません。備考1を手で直してください">備考1要確認</span>`);
        }
        return parts.join(" ");
    }
    if (col.kanrihinShip) {
        if (r.kanrihin_used_management_no) {
            return `<span class="orbit-kanrihin-used">${orbitEscapeHtml(r.kanrihin_used_management_no)} から出荷済</span>`;
        }
        if (!r.kanrihin_available_count) return "";
        return `<button type="button" class="orbit-kanrihin-ship-btn btn-blue" data-order-item-id="${r.order_item_id}" title="保管中の管理品（N番の古い順）から出荷し、元N番の仕入情報を移植して仕入済にします">管理品から出荷（在庫${r.kanrihin_available_count}）</button>`;
    }
    if (col.key === "supplier_link") {
        const link = buildSupplierLink(r.supplier, r.supplier_order_number);
        return link ? `<a href="${link}" target="_blank" rel="noopener">開く</a>` : "";
    }
    if (col.key === "sellercentral_link") {
        const link = buildSellerCentralLink(r.order_id, r.marketplace_country);
        return link ? `<a href="${link}" target="_blank" rel="noopener">注文ページ→連絡</a>` : "";
    }
    if (col.fetchFeeEstimateButton) {
        if (r.net_proceeds != null || !r.asin) return "";
        const fetched = r.fee_estimate_amount != null;
        return `<button type="button" class="orbit-fetch-fee-btn btn-blue" data-order-item-id="${r.order_item_id}"${fetched ? ' data-fee-fetched="1"' : ""}>${fetched ? "取得済" : "取得"}</button>`;
    }
    if (col.percentCell) {
        if (r[col.key] == null) return "";
        const neg = r[col.key] < 0 ? ' class="orbit-text-red"' : "";
        return `<span${neg}>${(Math.round(r[col.key] * 10) / 10).toLocaleString()}%</span>`;
    }
    if (col.saleAmountCell) {
        if (r[col.key] == null) return "";
        const amount = Math.round(r[col.key] * 100) / 100;
        const currency = r[col.currencyKey] || "";
        return `${amount.toLocaleString()} ${currency}${estimateSuffix(col, r)}`;
    }
    if (col.estimateFlagKey || col.splitFlagKey || col.qtyMultMark) {
        const suffix = r[col.key] != null ? estimateSuffix(col, r) : "";
        return `${fmtValue(col, r[col.key])}${suffix}`;
    }
    if (col.bundleEstimate) return bundleEstimateText(r);
    if (col.bundleParent) {
        const v = r.bundle_parent_no ?? "";
        const cls = `orbit-manual orbit-bundle-input${r.bundle_parent_missing ? " orbit-bundle-missing" : ""}`;
        const missing = r.bundle_parent_missing
            ? ` <span class="orbit-text-red" title="同梱先のN番が発注管理にありません">N${orbitEscapeHtml(v)}なし</span>` : "";
        const mismatch = r.bundle_remarks_mismatch
            ? ` <span class="orbit-text-red" title="備考1に自動で書いた「${orbitEscapeHtml(r.bundle_remarks_auto)}」が見つかりません。備考1を手で直してください">備考1要確認</span>` : "";
        return `<input type="text" class="${cls}" data-field="bundle_parent_no" value="${orbitEscapeHtml(v)}" placeholder="N番" title="同梱する親のN番（空にすると同梱解除）">${missing}${mismatch}`;
    }
    if (col.asinCount) {
        const asin = r.asin;
        if (!asin) return "";
        const link = `<span class="asin-cell" style="color:#007bff;text-decoration:underline;cursor:pointer;" title="クリックでコピー">${orbitEscapeHtml(asin)}</span>`;
        const n = r.asin_sold_count || 0;
        const badge = n === 0
            ? `<span class="orbit-asin-count is-zero" title="この商品は初売れ（この注文以外に販売実績なし）。キャンセル時は返品対応でAmazon仕入れが基本">初売れ</span>`
            : `<span class="orbit-asin-count" data-asin="${orbitEscapeHtml(asin)}" title="クリックで発送実績（キャリア別 確定重量・送料）を照会">×${n}</span>`;
        return `${link} ${badge}`;
    }
    if (col.copyClass && !col.editable) {
        return `<span class="${col.copyClass}" style="color:#007bff;text-decoration:underline;cursor:pointer;" title="クリックでコピー">${fmtValue(col, r[col.key])}</span>`;
    }
    if (col.editable === "select") {
        const current = r[col.key] ?? "";
        const options = col.options.map(o => `<option value="${o}"${o === current ? " selected" : ""}>${o}</option>`).join("");
        return `<select class="orbit-manual" data-field="${col.key}">${options}</select>`;
    }
    if (col.editable) {
        const raw = r[col.key] ?? "";
        const value = col.editable === "date" ? orbitDateToISO(raw) : raw;
        let cls = col.wide ? "orbit-manual orbit-manual-wide" : col.mid ? "orbit-manual orbit-manual-mid" : "orbit-manual";
        const listAttr = col.datalist ? ` list="${col.datalist}"` : "";
        const phVal = (!value && col.placeholderKey) ? (r[col.placeholderKey] || "") : "";
        const phAttr = phVal ? ` placeholder="${orbitEscapeHtml(phVal)}"` : "";
        // 到着予定日が休業日（土日祝＋長期休業）なら入力欄をグレー＋赤太字にする
        const hol = col.holidayInput ? orbitHolidayInfo(value) : null;
        if (hol && hol.nonWorking) cls += " orbit-date-holiday";
        const titleTxt = (hol && hol.nonWorking) ? hol.reason : (value || phVal);
        return `<input type="${col.editable}" class="${cls}"${listAttr}${phAttr} data-field="${col.saveField || col.key}" value="${orbitEscapeHtml(value)}" title="${orbitEscapeHtml(titleTxt)}">`;
    }
    if (col.remoteAreaCell) {
        const val = fmtValue(col, r[col.key]);
        const note = r.remote_area_note || "";
        const dhl = !!r.flag_remote_area_dhl, fedex = !!r.flag_remote_area_fedex;
        // どのキャリアで該当かをバッジ文言で明示（色分けだけだと判別できないため）
        const carrier = dhl && fedex ? "DHL/FedEx" : fedex ? "FedEx" : dhl ? "DHL" : "";
        const badge = carrier
            ? ` <span class="orbit-remote-badge" title="${orbitEscapeHtml(note)}">${carrier}遠隔</span>`
            : "";
        return note ? `<span title="${orbitEscapeHtml(note)}">${val}</span>${badge}` : `${val}${badge}`;
    }
    const holMark = col.holidayMark ? orbitHolidayMark(r[col.key]) : "";
    return `${fmtValue(col, r[col.displayKey] ?? r[col.key])}${holMark}`;
}

function orbitEscapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, c => (
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
}

// --- ▼ 成列の定型文ポップアップ（文書管理で対象ASINに登録した文書を表示・コピー） ▼ ---
//   文書は開くたびに文書管理から読み直す（一覧を読み込んだ後に本文を直していても最新が出る）。
async function orbitCopyText(text) {
    // ★ 外出先から http で開くと navigator.clipboard が使えないため execCommand に切り替える（文書管理と同じ）
    if (navigator.clipboard && window.isSecureContext) {
        try { await navigator.clipboard.writeText(text); return true; } catch (e) { /* 下へ */ }
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-1000px";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    ta.remove();
    return ok;
}

async function orbitOpenDocPopup(asin) {
    let overlay = document.getElementById("orbit-doc-popup");
    if (!overlay) {
        overlay = document.createElement("div");
        overlay.id = "orbit-doc-popup";
        overlay.innerHTML = `
            <div class="odp-box" role="dialog" aria-modal="true">
                <div class="odp-head">
                    <strong class="odp-heading"></strong>
                    <span style="flex:1;"></span>
                    <button type="button" class="odp-close" title="閉じる">×</button>
                </div>
                <div class="odp-main">
                    <ul class="odp-list"></ul>
                    <div class="odp-view">
                        <div class="odp-title"></div>
                        <div class="odp-toolbar">
                            <button type="button" class="btn-blue odp-copy">コピー</button>
                            <span class="odp-char-count"></span>
                            <span class="odp-copy-msg"></span>
                            <span style="flex:1;"></span>
                            <button type="button" class="btn-blue odp-open">文書管理で開く</button>
                        </div>
                        <div class="odp-pair">
                            <div class="odp-col">
                                <div class="odp-label">原文（コピーされるのはこちら）</div>
                                <div class="odp-body"></div>
                            </div>
                            <div class="odp-col">
                                <div class="odp-label">日本語訳（DeepL） <span class="odp-trans-msg"></span></div>
                                <div class="odp-body odp-translated"></div>
                            </div>
                        </div>
                    </div>
                </div>
            </div>`;
        document.body.appendChild(overlay);
        const close = () => { overlay.style.display = "none"; };
        overlay.addEventListener("click", e => { if (e.target === overlay) close(); });
        overlay.querySelector(".odp-close").addEventListener("click", close);
        document.addEventListener("keydown", e => {
            if (e.key === "Escape" && overlay.style.display !== "none") close();
        });
        overlay.querySelector(".odp-copy").addEventListener("click", async () => {
            const t = overlay._current;
            if (!t) return;
            const ok = await orbitCopyText(t.body || "");
            const msg = overlay.querySelector(".odp-copy-msg");
            msg.textContent = ok ? "コピーしました" : "コピーできませんでした。本文を選択して Ctrl+C でコピーしてください。";
            msg.style.color = ok ? "green" : "red";
            if (ok) setTimeout(() => { if (msg.textContent === "コピーしました") msg.textContent = ""; }, 2500);
        });
        overlay.querySelector(".odp-open").addEventListener("click", () => {
            const t = overlay._current;
            if (!t || typeof window.dlOpenTemplate !== "function") return;
            close();
            window.dlOpenTemplate(t.id);
        });
    }

    const heading = overlay.querySelector(".odp-heading");
    const list = overlay.querySelector(".odp-list");
    const view = overlay.querySelector(".odp-view");
    heading.textContent = `定型文：${asin}`;
    list.innerHTML = `<li class="odp-empty">読み込み中…</li>`;
    list.style.display = "";
    view.style.display = "none";
    overlay._current = null;
    overlay.style.display = "flex";

    let docs = [];
    try {
        const resp = await fetch("/tools/doc_library/data");
        const result = await resp.json();
        if (!resp.ok || result.status !== "ok") throw new Error(result.message || "読み込みに失敗しました。");
        const catName = {};
        (result.categories || []).forEach(c => { catName[c.id] = c.name; });
        docs = (result.templates || [])
            .filter(t => (t.asins || []).includes(asin))
            .map(t => ({ ...t, category_name: catName[t.category_id] || "" }));
    } catch (e) {
        console.error("orbit doc popup load error:", e);
        list.innerHTML = `<li class="odp-empty" style="color:red;">定型文を読み込めませんでした：${orbitEscapeHtml(e.message)}</li>`;
        return;
    }
    if (!docs.length) {
        list.innerHTML = `<li class="odp-empty">このASINを対象にした定型文はありません（文書管理で対象ASINから外された可能性があります）。</li>`;
        return;
    }

    list.innerHTML = "";
    const show = (t) => {
        overlay._current = t;
        list.querySelectorAll("li").forEach(li => li.classList.toggle("active", Number(li.dataset.id) === t.id));
        overlay.querySelector(".odp-title").textContent = `${t.title}（${t.category_name}）`;
        overlay.querySelector(".odp-body").textContent = t.body || "";
        // 原文の文字数（送り先ごとに上限が違うので数だけ出す）
        overlay.querySelector(".odp-char-count").textContent = `${[...(t.body || "")].length.toLocaleString()}文字`;
        overlay.querySelector(".odp-copy-msg").textContent = "";
        renderTrans(t);
        view.style.display = "";
        if (t.translation_stale && !t._translating && !t._transError) translateDoc(t);
    };
    // 日本語訳：文書管理で保存済みの訳を出す。無い・古い時だけDeepLで翻訳（結果は文書管理側のDBに残る）
    const renderTrans = (t) => {
        if (overlay._current !== t) return;
        const msg = overlay.querySelector(".odp-trans-msg");
        overlay.querySelector(".odp-translated").textContent = t.body_translated || "";
        msg.style.color = t._transError ? "red" : "";
        msg.textContent = t._translating ? "翻訳中..."
            : t._transError ? t._transError
            : (t.translation_stale && t.body_translated) ? "（本文を直す前の訳です）" : "";
    };
    const translateDoc = async (t) => {
        t._translating = true;
        renderTrans(t);
        try {
            const resp = await fetch("/tools/doc_library/template/translate", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ id: t.id }),
            });
            const result = await resp.json().catch(() => ({}));
            if (!resp.ok || result.status !== "ok") throw new Error(result.message || "翻訳に失敗しました。");
            t.body_translated = result.body_translated;
            t.translation_stale = false;
        } catch (e) {
            t._transError = e.message;
        } finally {
            t._translating = false;
            renderTrans(t);
        }
    };
    docs.forEach(t => {
        const li = document.createElement("li");
        li.dataset.id = t.id;
        li.textContent = t.title;
        li.addEventListener("click", () => show(t));
        list.appendChild(li);
    });
    // 1件だけなら一覧は出さずに本文だけ
    list.style.display = docs.length > 1 ? "" : "none";
    show(docs[0]);
}

// 集計パネル用：発送種別が「キャンセル」の行は売上・未出荷どちらの集計からも外す。
const ORBIT_CANCEL = "キャンセル";

// purchase_date（"2026-08-25" もしくは ISO日時）から年月を取り出す。
function orbitYm(dateStr) {
    const m = /^(\d{4})-(\d{2})-\d{2}/.exec((dateStr || "").slice(0, 10));
    return m ? { y: m[1], m: m[2] } : null;
}

// 展開部「バイヤーメモ」：リピーター購入回数＋返品/セキュリティメモ全文（住所キーで突き合わせ済み）。
function renderBuyerMemoBlock(r) {
    const count = r.repeat_buyer_count || 0;
    const notes = r.security_notes || [];

    const repeatHtml = count >= 2
        ? `<span class="orbit-memo-repeat is-repeat" title="過去${count}回購入しています">リピーター ${count}回</span>`
        : `<span class="orbit-memo-repeat">初回</span>`;

    const notesHtml = notes.length
        ? `<ul class="orbit-memo-list">` + notes.map(n => {
            const d = (n.created_at || "").slice(0, 10);
            return `<li><span class="orbit-memo-date">${orbitEscapeHtml(d)}</span> ${orbitEscapeHtml(n.note)}` +
                `<button type="button" class="orbit-security-note-edit-btn" data-note-id="${n.id}" data-note-text="${orbitEscapeHtml(n.note)}" title="このメモを編集">✏️</button>` +
                `<button type="button" class="orbit-security-note-delete-btn" data-note-id="${n.id}" data-note-text="${orbitEscapeHtml(n.note)}" title="このメモを削除">🗑</button></li>`;
        }).join("") + `</ul>`
        : `<span class="orbit-memo-none">メモなし</span>`;

    return `${repeatHtml}${notesHtml}` +
        `<button type="button" class="orbit-security-note-btn orbit-memo-add-btn" data-order-item-id="${r.order_item_id}">📝メモ追加</button>`;
}

// 展開部「バイヤーメモ」の横：セラー自身用の私的メモ＋手動ON/OFF目印。
// ONの間は主行のN番を赤字表示（消し忘れ防止のためのリマインダーで、自動では消えない）。
function renderSellerMemoBlock(r) {
    const on = !!r.seller_memo_flag;
    const memo = r.seller_memo || "";
    return `<span class="orbit-seller-memo-sep">｜</span>` +
        `<span class="orbit-acc-field-label">セラーメモ</span>` +
        `<input type="text" class="orbit-manual orbit-manual-mid${on ? " orbit-seller-memo-on" : ""}" data-field="seller_memo" value="${orbitEscapeHtml(memo)}" placeholder="自分用メモ" title="${orbitEscapeHtml(memo)}">` +
        `<button type="button" class="orbit-flag-toggle-btn orbit-seller-memo-flag-btn ${on ? "is-on" : "is-off"}" data-order-item-id="${r.order_item_id}" data-field="seller_memo_flag" data-value="${on ? 1 : 0}" title="ONの間はN番を赤字表示します（手動でOFFにするまで消えません）">${on ? "ON" : "OFF"}</button>`;
}

// 1注文ぶんの「主行＋詳細行」HTML。renderDispatchAccordion（全体描画）と
// rerenderDispatchRowInPlace（1行だけ差し替え）で共用する。
function dispatchRowPairHtml(r, primaryCols, colspan, expandedSet) {
        const oid = r.order_item_id;
        const isCancel = (r.shipping_type || "").trim() === "キャンセル";
        // 出荷完了＝グレー、キャンセル＝緑（従来どおり）。未仕入れは「未仕入」ボタンの文字だけ赤字にする（CSS）。
        let rowCls = "orbit-acc-main";
        if (r.shipped_completed) rowCls += " orbit-row-shipped";
        else if (isCancel) rowCls += " orbit-row-cancel";
        // 代行会社からの出荷連絡が入っていて未完了 → 主行を橙背景（閉じていても気づけるように）
        if (!r.shipped_completed && (r.agent_thankyou_letter || "").trim()) rowCls += " orbit-row-agent-notice";
        // 貼り付け前チェックで不備がある未完了行 → 主行を赤背景（閉じていても気づけるように）
        const issueFlags = DISPATCH_ISSUE_FLAGS.filter(f => r[f.key]);
        if (!r.shipped_completed && !isCancel && issueFlags.length) rowCls += " orbit-row-issue";
        // トラブル対応中 → 出荷通知済（グレー）・キャンセル（緑）より優先して赤系に（CSSで後勝ち）
        if (r.trouble_flag) rowCls += " orbit-row-trouble";

        const open = expandedSet.has(oid);

        const mainCells = primaryCols.map(col =>
            `<td class="${dispCellClass(col, r)}">${dispCellInner(col, r)}</td>`
        ).join("");

        const detailBody = DISPATCH_DETAIL_SECTIONS.map(sec => {
            const body = sec.custom === "buyerMemo"
                ? renderBuyerMemoBlock(r) + renderSellerMemoBlock(r)
                : (sec.keys || []).map(dispatchCol)
                    .filter(col => !col.kanrihinShip || r.kanrihin_available_count || r.kanrihin_used_management_no)
                    .filter(col => !col.bundleEstimate || r.bundle_estimate)
                    .map(col => {
                    // 仕入れ情報の手入力欄が未入力なら淡いピンク（入力忘れ防止・見た目のみ）。
                    // リンク・依頼日・インボイス価格は editable が無いので自動的に対象外。
                    const v = r[col.key];
                    // select は placeholder の "-" も未選択扱い
                    const isBlank = v === null || v === undefined || v === ""
                        || (col.editable === "select" && v === "-");
                    const emptyCls = (sec.key === "proc" && col.editable && isBlank) ? " is-empty" : "";
                    return `
                    <span class="orbit-acc-field ${dispCellClass(col, r)}${emptyCls}">
                        <span class="orbit-acc-field-label">${col.label}</span>
                        <span class="orbit-acc-field-value">${dispCellInner(col, r)}</span>
                    </span>`;
                }).join("");
            const hasNotes = sec.custom === "buyerMemo" && (r.security_notes || []).length ? " has-notes" : "";
            return `
                <div class="orbit-acc-section orbit-acc-sec-${sec.key || "x"}${hasNotes}">
                    <span class="orbit-acc-section-label">${sec.label}</span>
                    ${body}
                </div>`;
        }).join("");

        // 貼り付け前チェックの不備は展開部の先頭に赤バナーで列挙（どの項目を直すのか一目で分かるように）。
        const issueBlock = issueFlags.length
            ? `<div class="orbit-acc-issues">
                   <span class="orbit-acc-issues-label">⚠ 要確認項目（発送代行へ出す前に修正）</span>
                   <ul class="orbit-acc-issues-list">${issueFlags.map(f => `<li>${orbitEscapeHtml(f.label)}</li>`).join("")}</ul>
               </div>`
            : "";

        // 出荷に関する通知（agent_thankyou_letter）は展開部の先頭に全幅アラートで。長文でも折り返して全文表示。
        const noticeTxt = (r.agent_thankyou_letter || "").trim();
        const noticeBlock = noticeTxt
            ? `<div class="orbit-acc-notice${r.shipped_completed ? " is-done" : ""}">
                   <span class="orbit-acc-notice-label">📩 出荷に関する通知</span>
                   <span class="orbit-acc-notice-text">${orbitEscapeHtml(noticeTxt)}</span>
               </div>`
            : "";

        // トラブルON（またはOFFでもメモが残っている）行は展開部の先頭にトラブル概要の入力欄を全幅で出す。
        const troubleBlock = (r.trouble_flag || (r.trouble_memo || "").trim())
            ? `<div class="orbit-acc-trouble${r.trouble_flag ? "" : " is-done"}">
                   <span class="orbit-acc-trouble-label">🚨 トラブル${r.trouble_flag ? "対応中" : "（解決済）"}</span>
                   <input type="text" class="orbit-manual orbit-trouble-memo-input" data-field="trouble_memo" list="orbit-dl-trouble-memo" value="${orbitEscapeHtml(r.trouble_memo || "")}" placeholder="概要（例：商品未着）" title="${orbitEscapeHtml(r.trouble_memo || "")}">
               </div>`
            : "";

        return `
            <tr class="${rowCls}" data-order-item-id="${oid}">
                <td class="orbit-acc-toggle-cell"><button type="button" class="orbit-acc-toggle" data-order-item-id="${oid}" title="展開/縮小">${open ? "−" : "＋"}</button></td>
                ${mainCells}
            </tr>
            <tr class="orbit-acc-detail" data-order-item-id="${oid}"${open ? "" : " hidden"}>
                <td class="orbit-acc-detail-cell" colspan="${colspan}">${troubleBlock}${issueBlock}${noticeBlock}${detailBody}</td>
            </tr>`;
}

function renderDispatchAccordion(tbody, rows, expandedSet) {
    if (!tbody) return;
    const primaryCols = DISPATCH_PRIMARY_KEYS.map(dispatchCol);
    const colspan = primaryCols.length + 1;  // ＋トグル列
    tbody.innerHTML = rows.map(r => dispatchRowPairHtml(r, primaryCols, colspan, expandedSet)).join("");
}

// 商品名など「表示用の値＋警告フラグ」だけに影響する手入力欄用。サーバの
// _apply_dispatch_checks のうちクライアントだけで正確に再現できる分を反映する
// （電話番号の国番号判定・州の正式表記・郵便番号・遠隔地はサーバ計算のままなので触らない）。
function orbitEffectiveVal(value, override) {
    return (override !== null && override !== undefined && override !== "") ? override : value;
}

// 電話番号・内線・州の「自動補正後の値」（国番号除去・正式表記化）はサーバでしか作れない。
// overrideが空のうちはサーバの *_effective がそのまま自動補正後の値なので、手入力で書き換える
// 直前に控えておき、recomputeDispatchRowChecks のフォールバック先に使う（DB生値に戻すと国番号が
// 復活して見えるため）。ロード時点で既にoverrideがあった行は自動値が分からないので生値に落ちる。
const DISPATCH_AUTO_FIELDS = [
    ["buyer_phone_number_effective", "buyer_phone_number_override", "buyer_phone_number"],
    ["buyer_phone_extension_effective", "buyer_phone_extension_override", "buyer_phone_extension"],
    ["ship_state_effective", "ship_state_override", "ship_state"],
];

function rememberDispatchAutoValues(r) {
    for (const [eff, ovr] of DISPATCH_AUTO_FIELDS) {
        const key = "_auto_" + eff;
        if (key in r) continue;
        r[key] = (r[ovr] === null || r[ovr] === undefined || r[ovr] === "") ? r[eff] : undefined;
    }
}

function dispatchAutoVal(r, eff, raw) {
    const auto = r["_auto_" + eff];
    return auto !== undefined ? auto : r[raw];
}

function recomputeDispatchRowChecks(r) {
    r.product_name_effective   = orbitEffectiveVal(r.product_name, r.product_name_override);
    r.recipient_name_effective = orbitEffectiveVal(r.recipient_name, r.recipient_name_override);
    r.ship_address_1_effective = orbitEffectiveVal(r.ship_address_1, r.ship_address_1_override);
    r.ship_address_2_effective = orbitEffectiveVal(r.ship_address_2, r.ship_address_2_override);
    r.ship_address_3_effective = orbitEffectiveVal(r.ship_address_3, r.ship_address_3_override);
    r.remarks_3_effective      = orbitEffectiveVal(r.tax_registration_note, r.remarks_3);
    // 電話番号・内線・州：自動判定(国番号除去/正式表記化)まではクライアントで再現しないが、
    // overrideを入力した場合はそちらが必ず優先表示されるべきなので、値自体は反映する。
    // これを怠ると入力欄が保存前の値のまま再描画され、「何度入力しても消える」ように見える。
    // ベースは控えておいた自動補正後の値（rememberDispatchAutoValues）、無ければDB生値。前回計算済みの
    // *_effectiveを使うと、overrideを後から空に戻した際に一つ前のoverride値が自己参照で残り続けてしまうため。
    r.buyer_phone_number_effective    = orbitEffectiveVal(dispatchAutoVal(r, "buyer_phone_number_effective", "buyer_phone_number"), r.buyer_phone_number_override);
    r.buyer_phone_extension_effective = orbitEffectiveVal(dispatchAutoVal(r, "buyer_phone_extension_effective", "buyer_phone_extension"), r.buyer_phone_extension_override);
    r.ship_state_effective            = orbitEffectiveVal(dispatchAutoVal(r, "ship_state_effective", "ship_state"), r.ship_state_override);

    const pn = r.product_name_effective || "";
    const rn = (r.recipient_name_effective || "").trim();
    r.flag_product_name    = !!pn && (pn.length > 70 || pn.indexOf("|") !== -1);
    r.flag_recipient_name  = !!rn && !/[ 　]/.test(rn);
    r.flag_address1_length = (r.ship_address_1_effective || "").length > 40;
    r.flag_address2_length = (r.ship_address_2_effective || "").length > 40;
    r.flag_address3_length = (r.ship_address_3_effective || "").length > 40;

    // 電話番号：未入力判定は値の有無だけなのでクライアントでそのまま再現できる。
    // 国番号判定もサーバ PHONE_COUNTRY_CODE_PATTERN と同じ。自動値が控えられていればサーバと一致し、
    // 控えが無く生値に落ちた場合は国番号付きで警告側に倒れる（見落としはない）。
    const phone = r.buyer_phone_number_effective || "";
    r.flag_phone_number_missing = !phone.trim();
    r.flag_phone_country_code = /^\+\d{1,3}[\s-]*/.test(phone);
}

// 全体リロード不要（サーバ派生値に影響しない）＝その行だけ再描画で済む手入力欄。
// 州は正式表記チェックをクライアントで再現しない（recomputeDispatchRowChecks対象外）ため、
// フラグ表示は次の全体リロードまで編集前の値のまま＝安全側（過剰警告はあっても見落としはない）。
// shipping_type はキャンセル判定・出荷種別集計など他行/サマリ表示にも波及するためここに入れない。
const DISPATCH_INPLACE_FIELDS = new Set([
    "product_name_override",
    "recipient_name_override",
    "buyer_phone_number_override", "buyer_phone_extension_override",
    "ship_address_1_override", "ship_address_2_override", "ship_address_3_override",
    "ship_state_override",
    "remarks", "remarks_2", "remarks_3",
    "jan_code",
    "supplier_order_number", "supplier_shop_name",
    "seller_memo",
    "trouble_memo",
]);

const ORBIT_NUMERIC_MANUAL_FIELDS = new Set(["purchase_price", "points", "invoice_price_override_jpy"]);

function saveManualField(orderItemId, field, value, onDone) {
    const payload = { order_item_id: orderItemId };
    payload[field] = ORBIT_NUMERIC_MANUAL_FIELDS.has(field)
        ? (value ? parseFloat(value) : null)
        : (value || null);

    fetch("/orbit/orders/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
    })
        .then(res => res.json())
        .then(data => {
            if (data.status !== "success") {
                window.showToast?.("保存に失敗しました", "error");
            } else if (onDone) {
                onDone();
            }
        })
        .catch(err => {
            console.error("orbit/orders/update error:", err);
            window.showToast?.("保存に失敗しました", "error");
        });
}

function attachSaveHandlers(tbody, { onSaved } = {}) {
    // フォーカス開始時点の値を覚えておく（focusoutで「本当に変更されたか」を判定するため。
    // クリックしただけで値を変えずにフォーカスが外れた場合の誤保存を防ぐ）。
    tbody.addEventListener("focusin", (e) => {
        const target = e.target;
        if (target.classList?.contains("orbit-manual")) {
            target.dataset.origValue = target.value;
        }
    });

    const handler = (e) => {
        const target = e.target;
        if (!target.classList?.contains("orbit-manual")) return;
        // select と date(カレンダー選択) は change で確定。それ以外のテキスト系は focusout で確定。
        const savesOnChange = target.tagName === "SELECT" || target.type === "date";
        if (savesOnChange && e.type !== "change") return;
        if (!savesOnChange && e.type !== "focusout") return;

        // テキスト系（N番も含む）は値が変わっていなければ何もしない（クリックしただけでの誤保存防止）。
        // select/dateはchangeイベント自体が実際に値が変わった時しか発火しないため対象外。
        if (!savesOnChange && target.value === target.dataset.origValue) return;

        const tr = target.closest("tr");
        const orderItemId = tr?.dataset?.orderItemId;
        const field = target.dataset.field;
        if (!orderItemId || !field) return;

        // N番：編集したその1行だけ変更する。他の行には触らない（連番の一括振り直しは廃止）。
        // この結果 N番が重複することがあるが、重複は画面で赤字警告＋他操作ブロックして気づかせる。
        if (field === "agent_serial_no") {
            const value = target.value;
            if (value === "") return;

            fetch("/orbit/orders/set_serial", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ order_item_id: orderItemId, start_value: value }),
            })
                .then(res => res.json())
                .then(data => {
                    if (data.status === "success") {
                        onSaved?.();
                    } else {
                        window.showToast?.(data.message || "N番の保存に失敗しました", "error");
                    }
                })
                .catch(err => {
                    console.error("orbit/orders/set_serial error:", err);
                    window.showToast?.("N番の保存に失敗しました", "error");
                });
            return;
        }

        // 同梱先：備考1をグループ全行ぶん自動で書き換えるので、成功したら全件リロードする
        if (field === "bundle_parent_no") {
            fetch("/orbit/orders/set_bundle", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ order_item_id: orderItemId, bundle_parent_no: target.value }),
            })
                .then(res => res.json())
                .then(data => {
                    if (data.status === "success") {
                        if ((data.remarks_mismatch || []).length) {
                            window.showToast?.(`備考1の同梱表記が見つからない行があります（N${data.remarks_mismatch.join("・")}）。手で直してください`, "error");
                        }
                        onSaved?.();
                    } else {
                        window.showToast?.(data.message || "同梱先の保存に失敗しました", "error");
                        target.value = target.dataset.origValue ?? "";
                    }
                })
                .catch(err => {
                    console.error("orbit/orders/set_bundle error:", err);
                    window.showToast?.("同梱先の保存に失敗しました", "error");
                });
            return;
        }

        // 到着予定日：選択した時点で休業日なら入力欄を即グレー＋赤太字に（サーバー再取得を待たない）
        if (target.type === "date" && field === "arrival_date") {
            const info = orbitHolidayInfo(target.value);
            target.classList.toggle("orbit-date-holiday", info.nonWorking);
            target.title = info.nonWorking ? info.reason : (target.value || "");
        }

        // date欄はブラウザ内部値がISO。DB・CSV・シートは従来どおり "YYYY/MM/DD" で保存する。
        const outValue = target.type === "date" ? orbitISOToSlash(target.value) : target.value;
        saveManualField(orderItemId, field, outValue, () => onSaved?.(orderItemId, field, outValue));
    };

    tbody.addEventListener("focusout", handler);
    tbody.addEventListener("change", handler);
}

// 管理品タブの状態（initOrbit 再実行をまたいで共有。上記 initOrbit 内のコメント参照）
const kanrihinState = {
    unconfirmedNos: [],
    lastData: { header: [], items: [] },
    // 処理済の行を隠す（出荷通知済を隠す と同じくヘッダーのボタンで切替・ブラウザに記憶）
    hideProcessed: (() => {
        try { return localStorage.getItem("orbitKanrihinHideProcessed") === "1"; } catch { return false; }
    })(),
};

window.initOrbit = function () {
    const table = document.getElementById("orbit-orders-table");
    const thead = table?.querySelector("thead tr");
    const tbody = table?.querySelector("tbody");
    if (!tbody || !thead) return;

    // 受注一覧は行数が少ないと本体の横スクロールバーが画面下に隠れるため、上部に操作用のバーを用意して同期する
    const ordersTopScroll = document.getElementById("orbit-orders-top-scroll");
    const ordersTableWrapper = document.getElementById("orbit-orders-table-wrapper");
    const ordersTopScrollInner = ordersTopScroll?.firstElementChild;

    function syncOrdersTopScrollWidth() {
        if (ordersTopScrollInner) ordersTopScrollInner.style.width = `${table.scrollWidth}px`;
    }

    if (ordersTopScroll && ordersTableWrapper) {
        ordersTopScroll.addEventListener("scroll", () => {
            ordersTableWrapper.scrollLeft = ordersTopScroll.scrollLeft;
        });
        ordersTableWrapper.addEventListener("scroll", () => {
            ordersTopScroll.scrollLeft = ordersTableWrapper.scrollLeft;
        });
    }

    const procTable = document.getElementById("orbit-procurement-table");
    const procThead = procTable?.querySelector("thead tr");
    const procTbody = procTable?.querySelector("tbody");

    // 仕入れ管理も他タブ同様、行数が少ないと本体の横スクロールバーが画面下に隠れるため上部バーを同期する
    const procTopScroll = document.getElementById("orbit-procurement-top-scroll");
    const procTableWrapper = document.getElementById("orbit-procurement-table-wrapper");
    const procTopScrollInner = procTopScroll?.firstElementChild;

    function syncProcurementTopScrollWidth() {
        if (procTopScrollInner && procTable) procTopScrollInner.style.width = `${procTable.scrollWidth}px`;
    }

    if (procTopScroll && procTableWrapper) {
        procTopScroll.addEventListener("scroll", () => {
            procTableWrapper.scrollLeft = procTopScroll.scrollLeft;
        });
        procTableWrapper.addEventListener("scroll", () => {
            procTopScroll.scrollLeft = procTableWrapper.scrollLeft;
        });
    }

    const dispatchTable = document.getElementById("orbit-dispatch-table");
    const dispatchThead = dispatchTable?.querySelector("thead tr");
    const dispatchTbody = dispatchTable?.querySelector("tbody");

    // 領収書タブ（発注管理と同じ dispatchRowsCache を N番昇順で表示。早期returnより前に取得）
    const receiptTable = document.getElementById("orbit-receipt-table");
    const receiptThead = receiptTable?.querySelector("thead tr");
    const receiptTbody = receiptTable?.querySelector("tbody");
    // 既定は全部表示。トグルで「取得済み（保存済）」を隠す。
    let receiptHideSaved = (() => {
        try { return localStorage.getItem("orbitReceiptHideSaved") === "1"; } catch { return false; }
    })();
    function receiptFilterLabel() {
        return receiptHideSaved ? "取得済みを隠しています（クリックで表示）" : "取得済みも表示中（クリックで隠す）";
    }
    function renderReceiptTable() {
        if (!receiptTbody) return;
        let rows = sortRowsByKey(dispatchRowsCache, "agent_serial_no", "asc");
        if (receiptHideSaved) rows = rows.filter(r => !r.invoice_saved);
        renderTableRows(receiptTbody, RECEIPT_COLUMNS, rows, {});
        markSerialDups(receiptTbody);
        const fb = document.getElementById("orbit-receipt-filter-btn");
        if (fb) {
            fb.textContent = receiptFilterLabel();
            fb.classList.toggle("btn-red", receiptHideSaved);
            fb.classList.toggle("btn-blue", !receiptHideSaved);
        }
    }

    // 買い手履歴タブ（買い手購入履歴一覧・返品セキュリティメモ一覧。早期returnより前に取得しておく）
    const buyerHistoryTable = document.getElementById("orbit-buyer-history-table");
    const buyerHistoryThead = buyerHistoryTable?.querySelector("thead tr");
    const buyerHistoryTbody = buyerHistoryTable?.querySelector("tbody");

    const securityNotesTable = document.getElementById("orbit-security-notes-table");
    const securityNotesThead = securityNotesTable?.querySelector("thead tr");
    const securityNotesTbody = securityNotesTable?.querySelector("tbody");

    // 買い手購入履歴テーブルは列見出しクリックで並び替えできる（初期表示はN番の昇順）
    let buyerHistoryRowsCache = [];
    let buyerHistorySortState = { key: "agent_serial_no", dir: "asc" };

    function renderBuyerHistoryTable() {
        const rows = buyerHistorySortState
            ? sortRowsByKey(buyerHistoryRowsCache, buyerHistorySortState.key, buyerHistorySortState.dir)
            : buyerHistoryRowsCache;
        renderTableRows(buyerHistoryTbody, BUYER_HISTORY_COLUMNS, rows);
    }

    function onBuyerHistorySort(key) {
        if (buyerHistorySortState && buyerHistorySortState.key === key) {
            buyerHistorySortState = { key, dir: buyerHistorySortState.dir === "asc" ? "desc" : "asc" };
        } else {
            buyerHistorySortState = { key, dir: "asc" };
        }
        if (buyerHistoryThead) renderTableHeader(buyerHistoryThead, BUYER_HISTORY_COLUMNS, { sortable: true, onSort: onBuyerHistorySort, sortState: buyerHistorySortState });
        renderBuyerHistoryTable();
    }

    function loadBuyerHistory() {
        if (!buyerHistoryTbody) return;
        fetch("/orbit/buyer_history/list")
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    buyerHistoryRowsCache = data.rows;
                    renderBuyerHistoryTable();
                } else {
                    window.showToast?.("バイヤー履歴の取得に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/buyer_history/list error:", err);
                window.showToast?.("バイヤー履歴の取得に失敗しました", "error");
            });
    }

    function loadSecurityNotes() {
        if (!securityNotesTbody) return;
        fetch("/orbit/security_notes/list")
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    renderTableRows(securityNotesTbody, SECURITY_NOTES_COLUMNS, data.rows);
                } else {
                    window.showToast?.("返品・セキュリティメモの取得に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/security_notes/list error:", err);
                window.showToast?.("返品・セキュリティメモの取得に失敗しました", "error");
            });
    }

    // 旧スプレッドシート「返品・セキュリティ」タブからの取込
    document.getElementById("orbit-security-import-btn")?.addEventListener("click", (e) => {
        const spreadsheetUrl = (document.getElementById("orbit-security-sheet-url")?.value || "").trim();
        const sheetName = (document.getElementById("orbit-security-sheet-name")?.value || "").trim();
        const statusEl = document.getElementById("orbit-security-import-status");
        if (!spreadsheetUrl || !sheetName) {
            window.showToast?.("スプレッドシートのURLとタブ名を入力してください", "error");
            return;
        }
        if (!confirm("シートを読み込んで返品・セキュリティメモに取り込みます。よろしいですか？")) return;

        const btn = e.currentTarget;
        btn.disabled = true;
        btn.textContent = "取込中...";
        if (statusEl) statusEl.textContent = "";
        fetch("/orbit/security_notes/import_sheet", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ spreadsheet_url: spreadsheetUrl, sheet_name: sheetName }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success") {
                    window.showToast?.(data.message || "取込に失敗しました", "error");
                    return;
                }
                const unmatched = data.unmatched || [];
                window.showToast?.(`${data.imported}件を取り込みました`, "success");
                if (statusEl) {
                    statusEl.textContent = `シート${data.rows}行 → 取込${data.imported}件・取込済みで省略${data.duplicated}件・注文が見つからず${unmatched.length}件`
                        + (unmatched.length ? `（${unmatched.slice(0, 10).join(", ")}${unmatched.length > 10 ? " ほか" : ""}）` : "");
                }
                if (unmatched.length) console.log("[security_notes/import_sheet] 注文が見つからないorder-id:", unmatched);
                loadSecurityNotes();
            })
            .catch(err => {
                console.error("orbit/security_notes/import_sheet error:", err);
                window.showToast?.("取込に失敗しました", "error");
            })
            .finally(() => {
                btn.disabled = false;
                btn.textContent = "シートから取込";
            });
    });

    // 発注管理も受注一覧と同様、行数が少ないと本体の横スクロールバーが画面下に隠れるため上部バーを同期する
    const dispatchTopScroll = document.getElementById("orbit-dispatch-top-scroll");
    const dispatchTableWrapper = document.getElementById("orbit-dispatch-table-wrapper");
    const dispatchTopScrollInner = dispatchTopScroll?.firstElementChild;

    function syncDispatchTopScrollWidth() {
        if (!dispatchTopScrollInner || !dispatchTable) return;
        // 「合わせる」で表を縮めている間は、表自身の幅ではなく枠側の実際のスクロール幅に合わせる
        const width = dispatchTableWrapper ? dispatchTableWrapper.scrollWidth : dispatchTable.scrollWidth;
        dispatchTopScrollInner.style.width = `${width}px`;
    }

    if (dispatchTopScroll && dispatchTableWrapper) {
        dispatchTopScroll.addEventListener("scroll", () => {
            dispatchTableWrapper.scrollLeft = dispatchTopScroll.scrollLeft;
        });
        dispatchTableWrapper.addEventListener("scroll", () => {
            dispatchTopScroll.scrollLeft = dispatchTableWrapper.scrollLeft;
        });
    }

    // 発注管理タブは初期表示時 display:none のため、初回データ読込時点では table.scrollWidth が
    // 0になってしまう（=上部バーの幅も0で操作不能になる）。タブが実際に表示されて幅が確定した
    // タイミングで再計算できるよう、サイズ変化を監視して都度同期する。
    if (dispatchTable && window.ResizeObserver) {
        new ResizeObserver(() => syncDispatchTopScrollWidth()).observe(dispatchTable);
    }
    if (procTable && window.ResizeObserver) {
        new ResizeObserver(() => syncProcurementTopScrollWidth()).observe(procTable);
    }

    // 受注一覧／発注管理テーブルの状態（並び順キャッシュ・ソート状態）は、早期returnの前に宣言しておく。
    // （2回目以降のinitOrbit()は下の早期returnで抜けるため、ここより後ろで let 宣言すると
    //   loadOrders() の .then が未初期化の変数（TDZ）に触れて ReferenceError となり、
    //   .catch に落ちて「注文一覧の取得に失敗しました」トーストが毎回出てしまう。買い手履歴側と同じ理由。）
    // どちらも初期表示はN番号の昇順（全チェック・出荷チェックの基準がN番号のため）。列見出しクリック等で解除できる。
    let ordersRowsCache = [];
    let ordersSortState = { key: "agent_serial_no", dir: "asc" }; // { key, dir }
    // ORBITタブ再訪のたびにinitOrbit()経由でloadOrders()が呼び直されるため、前回の読み込みが
    // 終わる前に再訪すると複数のfetchが並走し得る。世代カウンタで「自分が最後に開始した
    // 呼び出しか」を判定し、追い越された呼び出しの結果（成功・失敗とも）は画面に反映しない。
    let ordersLoadToken = 0;
    let dispatchRowsCache = [];
    // 列見出しクリックで変えた並び順はPCごとに記憶し、次に開いたときもその順で表示する
    let dispatchSortState = (() => {
        try {
            const saved = JSON.parse(localStorage.getItem("orbitDispatchSortState") || "null");
            if (saved && saved.key && (saved.dir === "asc" || saved.dir === "desc")) return { key: saved.key, dir: saved.dir };
        } catch { /* ignore */ }
        return { key: "agent_serial_no", dir: "asc" };
    })(); // { key, dir }
    // 発注管理：出荷通知済み（shipped_completed）の行を一覧から隠すか。既定は全件表示。
    // renderDispatchTable() から参照されるため（loadOrders().then 経由で早期return時も呼ばれる）ここで宣言する。
    let dispatchHideNotified = (() => {
        try { return localStorage.getItem("orbitDispatchHideNotified") === "1"; } catch { return false; }
    })();
    // 発注管理「合わせる」：表を横スクロールなしで全列が収まる倍率に縮めるか（PCごとに記憶）。
    // renderDispatchTable() → fitDispatchTable() から参照されるため、同じ理由でここで宣言する。
    let dispatchFitWidth = (() => {
        try { return localStorage.getItem("orbitDispatchFitWidth") === "1"; } catch { return false; }
    })();
    // 発注管理アコーディオンの展開中 order_item_id 集合。renderDispatchTable()（＝loadOrders().then）が
    // 参照するので、同じく早期returnより前に初期化しておく（後ろで宣言すると2回目以降のinitOrbitでTDZ）。
    const dispatchExpanded = new Set(
        (() => { try { return JSON.parse(localStorage.getItem("orbitDispatchExpanded") || "[]"); } catch { return []; } })()
    );

    // 管理品タブの要素・状態も、同じ理由（早期return経路のloadKanrihinData()呼び出しがTDZに
    // 触れてReferenceErrorになる）で早期returnより前に宣言する。
    const kanrihinSubtabBtn = document.getElementById("orbit-kanrihin-subtab-btn");
    const kanrihinTable = document.getElementById("orbit-kanrihin-table");
    const kanrihinSheetNameInput = document.getElementById("orbit-kanrihin-sheet-name");
    const kanrihinSettingsSaveBtn = document.getElementById("orbit-kanrihin-settings-save-btn");
    // ※ 管理品の表示データ・未確認リスト・処理済を隠す状態は initOrbit の外（kanrihinState）に置く。
    //   タブ再訪時の initOrbit() は早期returnで loadKanrihinData() だけ呼び直すが、クリック等の
    //   ハンドラは初回の initOrbit() のものが残るため、状態を関数内に持つと両者で食い違う。

    // N番(agent_serial_no)が重複している値の集合。ロードのたびに ordersRowsCache から計算し直す。
    // 空でない＝重複あり。重複中は赤字表示＋ほぼ全操作をブロックする（recomputeDuplicateSerials / markSerialDups /
    // orbitBlockedByDup を参照）。renderDispatchTable() など早期return経路からも参照されるためここで宣言。
    let duplicateSerials = new Set();
    // 月次売上の円換算列用。{ "AUD": 97.3, ... }＝JPY建て・通貨1単位あたりの円（/orbit/fx_rates でその場取得）。
    // renderOrbitSummary()（早期return経路の loadOrders().then からも呼ばれる）が参照するため、
    // 他の状態変数と同じ理由で早期returnより前で宣言する（後ろで宣言するとタブ再訪のたびにTDZの
    // ReferenceErrorとなり、"注文一覧の取得に失敗しました" 表示になっていた）。
    const orbitFxRateCache = {};
    let orbitFxRateFetching = new Set();
    function recomputeDuplicateSerials() {
        const seen = new Map();
        for (const r of ordersRowsCache) {
            const n = r.agent_serial_no;
            if (n === null || n === undefined || n === "") continue;
            seen.set(n, (seen.get(n) || 0) + 1);
        }
        duplicateSerials = new Set([...seen].filter(([, c]) => c > 1).map(([n]) => n));
    }
    // 描画後の tbody を走査し、重複N番のセル（入力欄含む）に orbit-serial-dup を付ける。
    function markSerialDups(tb) {
        if (!tb) return;
        tb.querySelectorAll(".orbit-serial-cell").forEach(el => {
            const input = el.querySelector("input");
            const raw = input ? input.value : el.textContent;
            const n = parseInt(String(raw).replace(/[^0-9]/g, ""), 10);
            const dup = Number.isFinite(n) && duplicateSerials.has(n);
            el.classList.toggle("orbit-serial-dup", dup);
            if (input) input.classList.toggle("orbit-serial-dup", dup);
        });
    }
    function updateDupBanner() {
        const el = document.getElementById("orbit-dup-warning");
        if (el) el.hidden = duplicateSerials.size === 0;
    }
    // 重複中は操作系（ボタン／編集セル保存）をブロック。
    // 常に許可: 未採番採番・全件削除・N番セル編集・タブ切替・集計パネル閲覧・検索・並び替え・アコーディオン開閉。
    function orbitDupGuard(e) {
        if (duplicateSerials.size === 0) return;
        const t = e.target;
        if (!t || !t.closest) return;
        if (t.closest("#orbit-autonumber-btn, #orbit-delete-all-btn, .st-subtab-btn, #orbit-summary, "
                      + "#orbit-dup-warning, .orbit-search-bar, .orbit-sortable-th, .orbit-group-toggle-btn, "
                      + ".orbit-acc-toggle, .orbit-reload-btn")) return;
        if (t.matches && t.matches('input[data-field="agent_serial_no"]')) return;
        const actionable = (t.closest && t.closest("button, a.btn-blue, a.btn-red"))
            || (t.classList && t.classList.contains("orbit-manual"));
        if (!actionable) return;
        e.stopPropagation();
        e.preventDefault();
        window.showToast?.("N番号に重複があるため実行できません。赤字のN番を修正してください。", "error");
    }

    // ORBITタブ再訪時は注文一覧を取り直さない（表示中の表・並び順・スクロール位置をそのまま残す）。
    // 注文が変わるのはORBIT内の操作だけで、その都度その場で反映済みのため。他PCでの変更を見たいときは
    // 検索バー横の「更新」ボタン（またはF5）で取り直す。
    // ※ ここでloadOrders()を呼ぶと、この2回目以降のinitOrbit()の新しいスコープ（ordersRowsCacheが空）で
    //   走るため、毎回「読み込み中…」で表を消してから描き直し、初回スコープのキャッシュとも二重持ちになっていた。
    if (tbody.dataset.orbitInitialized === "true") {
        loadBuyerHistory();
        loadSecurityNotes();
        loadOrbitDeposit();
        loadKanrihinData();
        return;
    }
    tbody.dataset.orbitInitialized = "true";

    // N番重複中の操作ブロック（キャプチャフェーズで各ハンドラより先に握りつぶす）。1回だけ登録。
    const orbitPageEl = document.querySelector(".orbit-page");
    if (orbitPageEl) {
        orbitPageEl.addEventListener("click", orbitDupGuard, true);
        orbitPageEl.addEventListener("change", orbitDupGuard, true);
        orbitPageEl.addEventListener("focusout", orbitDupGuard, true);
    }

    // 検索バー横の「更新」：注文一覧をサーバーから取り直す（タブ再訪では自動で取り直さないため）。
    document.getElementById("orbit-orders-refresh-btn")?.addEventListener("click", () => loadOrders());

    // --- ▼ SECTION 12: 集計パネル（月次売上／未出荷サマリ。サブタブ非依存で常時表示） ▼ ---
    //   loadOrders() で取得済みの ordersRowsCache をその場で集計するだけ（API追加なし）。
    //   ※ 2回目以降の initOrbit() は上の早期returnで抜けるため、ここの登録は初回のみ。
    //     renderOrbitSummary 自体は関数宣言の巻き上げにより早期return経路の loadOrders().then からも呼べる。
    //     orbitFxRateCache/orbitFxRateFetching は早期returnより前（duplicateSerials の隣）で宣言済み。

    function ensureOrbitFxRates(currencies) {
        const missing = [...new Set(currencies)].filter(
            c => c && c !== "?" && c !== "JPY" && !(c in orbitFxRateCache) && !orbitFxRateFetching.has(c)
        );
        if (!missing.length) return;
        missing.forEach(c => orbitFxRateFetching.add(c));
        fetch("/orbit/fx_rates?currencies=" + encodeURIComponent(missing.join(",")))
            .then(r => r.json())
            .then(json => {
                if (json && json.status === "success" && json.rates) {
                    Object.assign(orbitFxRateCache, json.rates);
                }
            })
            .catch(() => { /* 取得失敗時は円換算列を "―" のまま表示 */ })
            .finally(() => {
                missing.forEach(c => orbitFxRateFetching.delete(c));
                renderOrbitSummary(); // 取得できた分を円換算列に反映して再描画
            });
    }

    function renderOrbitSummary() {
        const yearSel = document.getElementById("orbit-summary-year");
        const monthSel = document.getElementById("orbit-summary-month");
        const monthlyEl = document.getElementById("orbit-summary-monthly");
        const unshippedEl = document.getElementById("orbit-summary-unshipped");
        if (!yearSel || !monthSel || !monthlyEl || !unshippedEl) return;

        const rows = ordersRowsCache || [];

        // 年・月プルダウン（purchase_date に存在する年月から。現在の選択は極力維持）
        const yms = rows.map(r => orbitYm(r.purchase_date)).filter(Boolean);
        const years = [...new Set(yms.map(v => v.y))].sort().reverse();
        const months = ["01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12"];
        const prevYear = yearSel.value;
        const prevMonth = monthSel.value;

        yearSel.innerHTML = years.map(y => `<option value="${y}">${y}年</option>`).join("");
        monthSel.innerHTML = months.map(m => `<option value="${m}">${parseInt(m, 10)}月</option>`).join("");

        if (years.includes(prevYear)) yearSel.value = prevYear;
        else if (years.length) yearSel.value = years[0];

        if (prevMonth && months.includes(prevMonth)) {
            monthSel.value = prevMonth;
        } else {
            const latestMonth = yms.filter(v => v.y === yearSel.value).map(v => v.m).sort().pop();
            if (latestMonth) monthSel.value = latestMonth;
        }

        const selY = yearSel.value;
        const selM = monthSel.value;

        // ===== 月次売上（注文日ベース・キャンセル除外） =====
        const monthRows = rows.filter(r => {
            if ((r.shipping_type || "").trim() === ORBIT_CANCEL) return false;
            const ym = orbitYm(r.purchase_date);
            return ym && ym.y === selY && ym.m === selM;
        });

        const mMap = new Map(); // マーケット -> { count, byCcy:{CCY:amount}, profitJpy, saleJpy, profitCnt }
        for (const r of monthRows) {
            const c = (r.marketplace_country || "").trim() || "不明";
            if (!mMap.has(c)) mMap.set(c, { count: 0, byCcy: {}, profitJpy: 0, saleJpy: 0, profitCnt: 0 });
            const e = mMap.get(c);
            e.count += 1;
            const amt = r.item_price;
            if (typeof amt === "number" && !isNaN(amt)) {
                const ccy = (r.order_currency || "").trim() || "?";
                e.byCcy[ccy] = (e.byCcy[ccy] || 0) + amt;
            }
            // 概算利益率の分子・分母（仕入価格＋送料＋入金額が揃った注文だけ算出可＝カバー率は低いことが多い）
            const profitJpy = r.profit_jpy;
            const saleJpy = r.sale_price_used_jpy;
            if (typeof profitJpy === "number" && !isNaN(profitJpy) && typeof saleJpy === "number" && saleJpy) {
                e.profitJpy += profitJpy;
                e.saleJpy += saleJpy;
                e.profitCnt += 1;
            }
        }

        if (!mMap.size) {
            monthlyEl.innerHTML = `<div class="orbit-summary-note">${selY}年${parseInt(selM, 10)}月の注文はありません</div>`;
        } else {
            const usedCcys = [];
            let jpyTotal = 0;
            let jpyTotalHasGap = false;
            let grandProfitJpy = 0;
            let grandSaleJpy = 0;
            let grandProfitCnt = 0;
            const profitRateText = (profitJpy, saleJpy, profitCnt, lineCnt) =>
                saleJpy ? `${(profitJpy / saleJpy * 100).toFixed(1)}%（${profitCnt}/${lineCnt}件）` : "―";
            const profitAmountText = (profitJpy, saleJpy) =>
                saleJpy ? `${Math.round(profitJpy).toLocaleString()}円` : "―";
            const bodyHtml = [...mMap.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([c, e]) => {
                const ccyEntries = Object.entries(e.byCcy).sort();
                const sales = ccyEntries
                    .map(([ccy, v]) => `${Math.round(v).toLocaleString()} ${orbitEscapeHtml(ccy)}`)
                    .join("<br>") || "―";
                const jpyLines = ccyEntries.map(([ccy, v]) => {
                    usedCcys.push(ccy);
                    const rate = ccy === "JPY" ? 1 : orbitFxRateCache[ccy];
                    if (typeof rate !== "number") { jpyTotalHasGap = true; return "―"; }
                    const jpy = v * rate;
                    jpyTotal += jpy;
                    return `${Math.round(jpy).toLocaleString()}円`;
                });
                const jpy = jpyLines.join("<br>") || "―";
                grandProfitJpy += e.profitJpy;
                grandSaleJpy += e.saleJpy;
                grandProfitCnt += e.profitCnt;
                const profitRate = profitRateText(e.profitJpy, e.saleJpy, e.profitCnt, e.count);
                const profitAmount = profitAmountText(e.profitJpy, e.saleJpy);
                return `<tr><td>${orbitEscapeHtml(c)}</td><td class="num">${e.count}</td><td class="num">${sales}</td><td class="num">${jpy}</td><td class="num">${profitRate}</td><td class="num">${profitAmount}</td></tr>`;
            }).join("");
            ensureOrbitFxRates(usedCcys);
            const jpyTotalText = usedCcys.length
                ? `${jpyTotalHasGap ? "≧" : ""}${Math.round(jpyTotal).toLocaleString()}円`
                : "";
            const grandProfitRateText = profitRateText(grandProfitJpy, grandSaleJpy, grandProfitCnt, monthRows.length);
            const grandProfitAmountText = profitAmountText(grandProfitJpy, grandSaleJpy);
            monthlyEl.innerHTML =
                `<table class="orbit-summary-table">` +
                `<thead><tr><th>マーケット</th><th class="num">件数</th><th class="num">販売金額合計(現地通貨)</th><th class="num">円換算(概算)</th><th class="num">概算利益率</th><th class="num">概算利益額(円)</th></tr></thead>` +
                `<tbody>${bodyHtml}</tbody>` +
                `<tfoot><tr><td>合計</td><td class="num">${monthRows.length}</td><td></td><td class="num">${jpyTotalText}</td><td class="num">${grandProfitRateText}</td><td class="num">${grandProfitAmountText}</td></tr></tfoot></table>`;
        }

        // ===== 未出荷サマリ（出荷通知前・キャンセル除外・日付は無関係） =====
        // 「出荷通知済」は shipped_completed 列（発注管理タブの「出荷通知」ボタンでON。
        //   db_migrate.py: 出荷通知したかは shipped_completed で兼ねる）。
        const unshippedRows = rows.filter(r =>
            !r.shipped_completed && (r.shipping_type || "").trim() !== ORBIT_CANCEL);

        // 発送種別の列まとめ：DHL_DDP / DHL_DAP_… →「DHL」、FedEx_DDP / FedEx_DAP_… →「FedEx」に集約。
        // （関税条件 DDP/DAP や荷受人表記の違いはキャリア単位の未発送数チェックには不要）。
        const shipTypeBucket = (v) => {
            const s = (v || "").trim();
            if (!s) return "未設定";
            if (/dhl/i.test(s)) return "DHL";
            if (/fed\s*ex/i.test(s)) return "FedEx";
            return s;
        };

        const typeSet = new Set();
        for (const r of unshippedRows) typeSet.add(shipTypeBucket(r.shipping_type));
        const types = [...typeSet].sort();

        // 合計列は「行数（注文数）」併記：同一order-idは同梱発送され、セラセンの未出荷件数は注文単位のため。
        //   order-id が空の行は1行=1注文として数える。
        const orderKey = (r, i) => (r.order_id || "").trim() || `__noid_${i}`;
        const fmtTotal = (rowsN, ordersN) => rowsN === ordersN ? `${rowsN}` : `${rowsN}（${ordersN}注文）`;

        const uMap = new Map(); // マーケット -> { byType:{type:count}, total, orders:Set, fee }
        const grandOrders = new Set();
        let grandFee = 0;
        unshippedRows.forEach((r, i) => {
            const c = (r.marketplace_country || "").trim() || "不明";
            const t = shipTypeBucket(r.shipping_type);
            if (!uMap.has(c)) uMap.set(c, { byType: {}, total: 0, orders: new Set(), fee: 0 });
            const e = uMap.get(c);
            e.byType[t] = (e.byType[t] || 0) + 1;
            e.total += 1;
            e.orders.add(orderKey(r, i));
            grandOrders.add(orderKey(r, i));
            const f = r.predicted_shipping_fee;
            if (typeof f === "number" && !isNaN(f)) { e.fee += f; grandFee += f; }
        });

        if (!uMap.size) {
            unshippedEl.innerHTML = `<div class="orbit-summary-note">未出荷の注文はありません</div>`;
        } else {
            const headHtml = `<tr><th>マーケット</th>${types.map(t => `<th class="num">${orbitEscapeHtml(t)}</th>`).join("")}` +
                `<th class="num">合計</th><th class="num">未発送 概算送料(¥)</th></tr>`;
            const bodyHtml = [...uMap.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([c, e]) => {
                const tds = types.map(t => `<td class="num">${e.byType[t] || 0}</td>`).join("");
                return `<tr><td>${orbitEscapeHtml(c)}</td>${tds}` +
                    `<td class="num">${fmtTotal(e.total, e.orders.size)}</td><td class="num">${Math.round(e.fee).toLocaleString()}</td></tr>`;
            }).join("");
            const totTds = types.map(t => {
                const s = [...uMap.values()].reduce((acc, e) => acc + (e.byType[t] || 0), 0);
                return `<td class="num">${s}</td>`;
            }).join("");
            unshippedEl.innerHTML =
                `<table class="orbit-summary-table"><thead>${headHtml}</thead><tbody>${bodyHtml}</tbody>` +
                `<tfoot><tr><td>合計</td>${totTds}` +
                `<td class="num">${fmtTotal(unshippedRows.length, grandOrders.size)}</td><td class="num">${Math.round(grandFee).toLocaleString()}</td></tr>` +
                `</table>`;
        }
    }

    document.getElementById("orbit-summary-year")?.addEventListener("change", renderOrbitSummary);
    document.getElementById("orbit-summary-month")?.addEventListener("change", renderOrbitSummary);

    // --- 代行会社に預けているデポジット残高（依頼書シートA1）。2万円未満は太字赤字。 ---
    //   関数宣言の巻き上げにより、早期return経路（再訪）からも呼べる。
    function loadOrbitDeposit() {
        const box = document.getElementById("orbit-deposit-box");
        const valEl = document.getElementById("orbit-deposit-value");
        if (!box || !valEl) return;

        fetch("/orbit/deposit_balance")
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success" || (!data.raw && data.amount == null)) {
                    box.hidden = true;
                    return;
                }
                valEl.textContent = data.raw || `¥${Number(data.amount).toLocaleString()}`;
                box.classList.toggle("is-low", !!data.is_low);
                box.title = data.is_low
                    ? `代行会社デポジットが¥${Number(data.threshold).toLocaleString()}未満です（送金の検討を）`
                    : "代行会社に預けている送金用資金（依頼書シートA1）";
                box.hidden = false;
            })
            .catch(() => { box.hidden = true; });
    }
    loadOrbitDeposit();
    // 集計パネルを開いたタイミングでも最新化（Google APIなので開閉のたびは呼ばない＝開いた時だけ）
    document.getElementById("orbit-summary")?.addEventListener("toggle", (e) => {
        if (e.target.open) loadOrbitDeposit();
    });

    // データ再読込でtbody.innerHTMLを差し替えると、テーブルを囲むtable-wrapperの
    // 横スクロール位置がブラウザによって勝手にリセットされることがあるため、明示的に保持する。
    function renderPreservingScroll(tbodyEl, columns, rows, opts) {
        if (!tbodyEl) return;
        const wrapper = tbodyEl.closest(".table-wrapper");
        const scrollLeft = wrapper ? wrapper.scrollLeft : 0;
        renderTableRows(tbodyEl, columns, rows, opts);
        if (wrapper) wrapper.scrollLeft = scrollLeft;
    }

    // 受注一覧テーブルは列見出しクリックでの並び替え・↕での手動移動ができる
    // （N番号の連番はこの「今の画面の表示順」を基準に振られる）
    // ※ ordersRowsCache / ordersSortState の宣言は早期returnより前へ移動済み（上部参照）

    function renderOrdersTable() {
        const rows = ordersSortState
            ? sortRowsByKey(ordersRowsCache, ordersSortState.key, ordersSortState.dir)
            : ordersRowsCache;
        renderPreservingScroll(tbody, ORBIT_COLUMNS, rows);
        markSerialDups(tbody);
        updateDupBanner();
    }

    function onOrdersSort(key) {
        if (ordersSortState && ordersSortState.key === key) {
            ordersSortState = { key, dir: ordersSortState.dir === "asc" ? "desc" : "asc" };
        } else {
            ordersSortState = { key, dir: "asc" };
        }
        renderTableHeader(thead, ORBIT_COLUMNS, { sortable: true, onSort: onOrdersSort, sortState: ordersSortState });
        renderOrdersTable();
    }

    // 行を1つ上/下へ手動で移動する（表示上の並べ替えのみ。N番は自動で振り直さない）
    function moveOrderRow(orderItemId, direction) {
        const idx = ordersRowsCache.findIndex(r => r.order_item_id === orderItemId);
        if (idx < 0) return;

        const swapIdx = direction === "up" ? idx - 1 : idx + 1;
        if (swapIdx < 0 || swapIdx >= ordersRowsCache.length) return;

        if (ordersSortState) {
            ordersSortState = null;
            renderTableHeader(thead, ORBIT_COLUMNS, { sortable: true, onSort: onOrdersSort, sortState: ordersSortState });
        }

        [ordersRowsCache[idx], ordersRowsCache[swapIdx]] = [ordersRowsCache[swapIdx], ordersRowsCache[idx]];
        renderOrdersTable();
    }

    // 発注管理テーブル＝アコーディオン行（1注文＝主行＋±展開）。列見出しクリックで並び替え可（主行の列）。
    // ※ dispatchRowsCache / dispatchSortState の宣言は早期returnより前へ移動済み（上部参照）

    // 展開中の注文（order_item_id）＝ dispatchExpanded。宣言は早期returnより前へ移動済み（上部参照）。
    function persistDispatchExpanded() {
        try { localStorage.setItem("orbitDispatchExpanded", JSON.stringify([...dispatchExpanded])); } catch { /* ignore */ }
    }

    // 主行ヘッダー用の列定義（先頭に±トグル列を足す）
    const dispatchHeaderCols = [{ key: "__acc", label: "", blank: true }, ...DISPATCH_PRIMARY_KEYS.map(dispatchCol)];

    // 発送種別の入力候補を、これまでに入力された値から都度更新（datalist）。
    function refreshShippingTypeDatalist() {
        const dl = document.getElementById("orbit-dl-shipping-type");
        if (!dl) return;
        const vals = [...new Set(dispatchRowsCache.map(r => (r.shipping_type || "").trim()).filter(Boolean))].sort();
        dl.innerHTML = vals.map(v => `<option value="${orbitEscapeHtml(v)}"></option>`).join("");

        // トラブル概要の入力候補：定番の「商品未着」＋これまでに入力された値
        const tdl = document.getElementById("orbit-dl-trouble-memo");
        if (tdl) {
            const tvals = [...new Set(["商品未着", ...dispatchRowsCache.map(r => (r.trouble_memo || "").trim()).filter(Boolean)])];
            tdl.innerHTML = tvals.map(v => `<option value="${orbitEscapeHtml(v)}"></option>`).join("");
        }
    }

    function renderDispatchTable() {
        const sorted = dispatchSortState
            ? sortRowsByKey(dispatchRowsCache, dispatchSortState.key, dispatchSortState.dir)
            : dispatchRowsCache;
        // 「通知済を隠す」がONのときだけ出荷通知済み（shipped_completed）を一覧から除外する。
        // dispatchRowsCache 自体は絞り込まない（集計パネル・他タブ・全部展開の対象は従来どおり全件）。
        // ただしトラブル対応中（trouble_flag）の行は通知済でも隠さない。
        const rows = dispatchHideNotified ? sorted.filter(r => !r.shipped_completed || r.trouble_flag) : sorted;
        const wrapper = dispatchTbody?.closest(".table-wrapper");
        const scrollLeft = wrapper ? wrapper.scrollLeft : 0;
        refreshShippingTypeDatalist();
        renderDispatchAccordion(dispatchTbody, rows, dispatchExpanded);
        if (wrapper) wrapper.scrollLeft = scrollLeft;
        updateDispatchToggleAllLabel();
        updateDispatchHideNotifiedLabel();
        markSerialDups(dispatchTbody);
        fitDispatchTable();
    }

    // 「合わせる」ON の間は、今の表示幅（＝ブラウザの拡大率・画面の広さ込み）に全列が収まる倍率で
    // 表だけを縮める（Googleスライドの「合わせる」と同じ考え方）。表の中身や画面幅が変わるたびに計り直す。
    function fitDispatchTable() {
        if (!dispatchTable || !dispatchTableWrapper) return;
        dispatchTable.style.zoom = "";
        let ratio = 1;
        if (dispatchFitWidth) {
            const avail = dispatchTableWrapper.clientWidth;
            const natural = dispatchTable.scrollWidth;
            // タブ非表示中は幅0になるので縮めない（表示された時点で ResizeObserver から計り直す）
            if (avail > 0 && natural > avail) ratio = Math.floor((avail / natural) * 1000) / 1000;
        }
        if (ratio < 1) dispatchTable.style.zoom = String(ratio);
        const btn = document.getElementById("orbit-dispatch-fit-btn");
        if (btn) btn.textContent = dispatchFitWidth ? `元に戻す（${Math.round(ratio * 100)}%）` : "合わせる";
        syncDispatchTopScrollWidth();
    }

    // 1注文ぶんの主行＋詳細行だけを差し替える。商品名など「入力しながら何文字か削る」
    // 系の手入力欄で、保存のたびに全体を innerHTML で作り直すと入力欄ごと消えて
    // 続けて直せなくなるため、その行だけを描き直す（スクロール位置・他行・開閉状態は維持）。
    function rerenderDispatchRowInPlace(oid) {
        if (!dispatchTbody) return;
        const r = dispatchRowsCache.find(x => String(x.order_item_id) === String(oid));
        if (!r) return;
        const esc = (window.CSS && CSS.escape) ? CSS.escape(String(oid)) : String(oid).replace(/"/g, '\\"');
        const mainTr = dispatchTbody.querySelector(`tr.orbit-acc-main[data-order-item-id="${esc}"]`);
        const detailTr = dispatchTbody.querySelector(`tr.orbit-acc-detail[data-order-item-id="${esc}"]`);
        if (!mainTr) return;

        // その行の入力欄をまだ触っている（保存の直後にすぐ続きを直している）間は差し替えない。
        // 触り終えて次の保存が走ったタイミングで描き直され、警告表示もそこで最新になる。
        const ae = document.activeElement;
        if (ae && ae.classList?.contains("orbit-manual") &&
            (mainTr.contains(ae) || (detailTr && detailTr.contains(ae)))) {
            return;
        }

        const primaryCols = DISPATCH_PRIMARY_KEYS.map(dispatchCol);
        const colspan = primaryCols.length + 1;
        const tmp = document.createElement("tbody");
        tmp.innerHTML = dispatchRowPairHtml(r, primaryCols, colspan, dispatchExpanded);
        const newMain = tmp.querySelector("tr.orbit-acc-main");
        const newDetail = tmp.querySelector("tr.orbit-acc-detail");
        if (newMain) mainTr.replaceWith(newMain);
        if (detailTr && newDetail) detailTr.replaceWith(newDetail);
        markSerialDups(dispatchTbody);
    }

    function onDispatchSort(key) {
        if (dispatchSortState && dispatchSortState.key === key) {
            dispatchSortState = { key, dir: dispatchSortState.dir === "asc" ? "desc" : "asc" };
        } else {
            dispatchSortState = { key, dir: "asc" };
        }
        try { localStorage.setItem("orbitDispatchSortState", JSON.stringify(dispatchSortState)); } catch { /* ignore */ }
        if (dispatchThead) renderTableHeader(dispatchThead, dispatchHeaderCols, { sortable: true, onSort: onDispatchSort, sortState: dispatchSortState });
        renderDispatchTable();
    }

    // 読み込み中／失敗の状態を、画面を覆わずテーブル内の1行として出す（“固まって見える”対策）。
    // グローバルオーバーレイは過去に不具合が多発したため使わない。
    function setOrdersLoadingState(msg, opts) {
        opts = opts || {};
        const spinner = opts.spin ? '<span class="orbit-load-spinner"></span>' : "";
        const reload = opts.retry
            ? ' <button type="button" class="orbit-reload-btn" style="margin-left:8px;">再読み込み</button>'
            : "";
        const cell = `<td colspan="40" style="text-align:center;padding:16px;color:#666;">${spinner}${msg}${reload}</td>`;
        for (const tb of [tbody, procTbody, dispatchTbody]) {
            if (tb) tb.innerHTML = `<tr class="orbit-state-row">${cell}</tr>`;
        }
        if (opts.retry) {
            document.querySelectorAll(".orbit-reload-btn").forEach(b => {
                b.addEventListener("click", () => loadOrders());
            });
        }
    }

    function loadOrders(attempt, token) {
        attempt = (typeof attempt === "number") ? attempt : 1;  // click ハンドラ等から event が渡るケースを吸収
        // 新規呼び出し（リトライ以外）のたびに世代を進めて自分の世代として持つ。リトライ
        // （setTimeoutからの再帰）は同じ世代を引き継ぎ、世代の異動＝「自分より新しいloadOrders()が
        // 別に開始された」の判定に使う。
        const myToken = (typeof token === "number") ? token : ++ordersLoadToken;

        // 「読み込み中…」でテーブルを空にするのは、まだ1件も表示していないとき（初回・全件削除後・
        // タブ再訪）だけ。発注管理での商品名編集など、既にデータが出ている状態からの再取得では
        // 画面を消さず静かに差し替える（旧挙動）。失敗時のエラー行＋再読み込みボタンは下の catch で常に出す。
        if (ordersRowsCache.length === 0) {
            setOrdersLoadingState(attempt < 2 ? "読み込み中…" : "再試行中…", { spin: true });
        }

        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 90000);

        fetch("/orbit/orders", { signal: ctrl.signal })
            .then(res => {
                if (!res.ok) throw new Error("HTTP " + res.status);
                return res.json();
            })
            .then(data => {
                clearTimeout(timer);
                // 自分より後にORBITタブ再訪等で新しいloadOrders()が始まっていたら、
                // 遅れて届いたこの結果（成功でも）は画面に反映しない＝新しい方の結果を優先する。
                if (myToken !== ordersLoadToken) return;
                if (data.status !== "success") throw new Error(data.message || "status != success");
                ordersRowsCache = data.rows;
                recomputeDuplicateSerials();
                renderOrbitSummary();
                renderOrdersTable();
                // 発注管理・仕入れ管理は出荷チェックを常にN番号で行うため、N番号の昇順で表示する
                // （N番号未設定の行は末尾。受注一覧での並び替えとは独立）
                const serialOrderedRows = sortRowsByKey(data.rows, "agent_serial_no", "asc");
                renderPreservingScroll(procTbody, PROCUREMENT_COLUMNS, serialOrderedRows, { grayShipped: true });
                markSerialDups(procTbody);
                dispatchRowsCache = serialOrderedRows;
                renderDispatchTable();
                renderReceiptTable();
                syncOrdersTopScrollWidth();
                syncDispatchTopScrollWidth();
                syncProcurementTopScrollWidth();
            })
            .catch(err => {
                clearTimeout(timer);
                // 追い越され済みの呼び出しの失敗は、新しい呼び出しの表示を巻き戻さないよう無視する。
                if (myToken !== ordersLoadToken) return;
                console.error("orbit/orders error (attempt " + attempt + "):", err);
                if (attempt < 2) {
                    setTimeout(() => loadOrders(attempt + 1, myToken), 1200);  // 瞬断は自動で1回だけ再試行
                    return;
                }
                setOrdersLoadingState("注文一覧の取得に失敗しました。", { retry: true });
                window.showToast?.("注文一覧の取得に失敗しました", "error");
            });
    }

    // loadOrders()の.thenと同じ再描画シーケンスを、サーバー再取得なし・既にメモリにある
    // ordersRowsCacheのままで行う。出荷完了/仕入確認等、他行の計算結果に影響しないフラグの
    // 更新用（該当行をここを呼ぶ前に自分でordersRowsCache上で書き換えておくこと）。
    function refreshOrdersLocally() {
        recomputeDuplicateSerials();
        renderOrbitSummary();
        renderOrdersTable();
        const serialOrderedRows = sortRowsByKey(ordersRowsCache, "agent_serial_no", "asc");
        renderPreservingScroll(procTbody, PROCUREMENT_COLUMNS, serialOrderedRows, { grayShipped: true });
        markSerialDups(procTbody);
        dispatchRowsCache = serialOrderedRows;
        renderDispatchTable();
        renderReceiptTable();
        syncOrdersTopScrollWidth();
        syncDispatchTopScrollWidth();
        syncProcurementTopScrollWidth();
    }

    // 寸法取得・手数料取得・領収書取込・返品メモ追加など、1商品の更新後に使う。同一order_id内の
    // 他商品も一緒に返ってくる（決済按分の計算に他商品の価格が要るため）ので、対象のorder_idに
    // 属する行だけをキャッシュ内で丸ごと入れ替え、全件リロードなしでその行の計算結果を反映する。
    // ※ ASIN単位の寸法キャッシュ更新など、他のorder_idの行にも本来波及し得る変更は、この方式では
    //   即時反映されない（次回の全件リロードまで旧表示のまま＝古いが誤った値ではない）。
    function fetchOrderGroupRows(orderId) {
        return fetch(`/orbit/orders/recompute_group?order_id=${encodeURIComponent(orderId)}`)
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success") {
                    throw new Error(data.message || "再計算に失敗しました");
                }
                return data.rows;
            });
    }

    function patchOrderGroup(orderId) {
        return fetchOrderGroupRows(orderId).then(rows => {
            const byId = new Map(rows.map(r => [r.order_item_id, r]));
            ordersRowsCache = ordersRowsCache.map(r => byId.get(r.order_item_id) || r);
            refreshOrdersLocally();
        });
    }

    // 一括取得系（表示中の複数件を順番に叩いた後）用。対象になったorder_idの重複を除いてから
    // まとめて取り直し、キャッシュ反映・再描画は最後に1回だけ行う。
    function patchOrderGroups(orderIds) {
        const uniqueIds = [...new Set(orderIds)];
        if (!uniqueIds.length) return Promise.resolve();
        return Promise.all(uniqueIds.map(fetchOrderGroupRows)).then(groups => {
            const byId = new Map();
            groups.forEach(rows => rows.forEach(r => byId.set(r.order_item_id, r)));
            ordersRowsCache = ordersRowsCache.map(r => byId.get(r.order_item_id) || r);
            refreshOrdersLocally();
        });
    }

    // 受注一覧・仕入管理の手入力欄保存用ハンドラを作る。発注管理の入力中断（DOM総入れ替えで
    // 入力欄からフォーカスが飛ぶ）と同じ問題を避けるため、フォーカスが完全にそのテーブルから
    // 抜けるまで再描画・再計算を待つ（scopeTbody内で編集中は先送りする）。
    // DISPATCH_INPLACE_FIELDS対象の項目はサーバー再計算不要（ローカル再描画のみ）、それ以外は
    // 保存対象のorder_idをためておき、確定したタイミングでまとめて1行だけ計算し直す。
    function makeFieldSavedHandler(scopeTbody) {
        let pendingRecomputeOrderIds = new Set();
        let pendingLocalOnly = false;
        let flushTimer = null;

        const flush = () => {
            clearTimeout(flushTimer);
            flushTimer = setTimeout(() => {
                const ae = document.activeElement;
                if (ae && scopeTbody.contains(ae) && ae.classList?.contains("orbit-manual")) {
                    flush();
                    return;
                }
                if (!pendingRecomputeOrderIds.size) {
                    if (pendingLocalOnly) {
                        pendingLocalOnly = false;
                        refreshOrdersLocally();
                    }
                    return;
                }
                const orderIds = [...pendingRecomputeOrderIds];
                pendingRecomputeOrderIds = new Set();
                pendingLocalOnly = false;
                patchOrderGroups(orderIds).catch(err => {
                    console.error("recompute_group error:", err);
                    loadOrders();  // 念のためのフォールバック（通常到達しない）
                });
            }, 400);
        };

        return (orderItemId, field, value) => {
            // N番編集（set_serial成功時）はorderItemId無しで呼ばれる。重複判定・既定ソートが
            // 全行にまたがるため、この場合だけは素直に全件リロードする（従来どおり）。
            if (!orderItemId) { loadOrders(); return; }

            const r = ordersRowsCache.find(x => String(x.order_item_id) === String(orderItemId));
            if (r) {
                rememberDispatchAutoValues(r);  // overrideを書き換える前に自動補正後の値を控える
                r[field] = ORBIT_NUMERIC_MANUAL_FIELDS.has(field)
                    ? (value === "" || value == null ? null : parseFloat(value))
                    : (value || null);
                if (field === "jan_code") r.jan_from_history = false;
            }
            if (r && DISPATCH_INPLACE_FIELDS.has(field)) {
                pendingLocalOnly = true;
            } else if (r?.order_id) {
                pendingRecomputeOrderIds.add(r.order_id);
            }
            flush();
        };
    }

    renderTableHeader(thead, ORBIT_COLUMNS, { sortable: true, onSort: onOrdersSort, sortState: ordersSortState });
    if (procThead) renderTableHeader(procThead, PROCUREMENT_COLUMNS);
    if (dispatchThead) renderTableHeader(dispatchThead, dispatchHeaderCols, { sortable: true, onSort: onDispatchSort, sortState: dispatchSortState });
    if (receiptThead) renderTableHeader(receiptThead, RECEIPT_COLUMNS);
    {
        const _rfb = document.getElementById("orbit-receipt-filter-btn");
        if (_rfb) _rfb.textContent = receiptFilterLabel();
    }
    if (buyerHistoryThead) renderTableHeader(buyerHistoryThead, BUYER_HISTORY_COLUMNS, { sortable: true, onSort: onBuyerHistorySort, sortState: buyerHistorySortState });
    if (securityNotesThead) renderTableHeader(securityNotesThead, SECURITY_NOTES_COLUMNS);

    // --- ▼ SECTION 01: CSVインポート（他画面と同じ file-input-wrapper 方式） ▼ ---
    const orbitFileInput = document.getElementById("orbitFileInput");
    const orbitFileName = document.getElementById("orbitFileName");
    const orbitUploadBtn = document.getElementById("orbitUploadBtn");

    // 枠をクリックしたら file input を開く
    orbitFileName?.addEventListener("click", () => {
        orbitFileInput?.click();
    });

    // ファイル選択したら枠にファイル名を表示
    orbitFileInput?.addEventListener("change", (e) => {
        const fileName = e.target.files.length ? e.target.files[0].name : "";
        if (orbitFileName) orbitFileName.value = fileName;
    });

    orbitUploadBtn?.addEventListener("click", () => {
        if (!orbitFileInput?.files?.length) {
            window.showToast?.("ファイルを選択してください", "error");
            return;
        }

        const formData = new FormData();
        formData.append("file", orbitFileInput.files[0]);

        fetch("/orbit/import", { method: "POST", body: formData })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.(`${data.imported}件インポートしました`, "success");
                    orbitFileInput.value = "";
                    if (orbitFileName) orbitFileName.value = "";
                    loadOrders();
                } else {
                    window.showToast?.(data.message || "インポートに失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/import error:", err);
                window.showToast?.("インポートに失敗しました", "error");
            });
    });

    // --- ▼ SECTION 01-1c: 販売額・手数料見積り結果の機体間受け渡し（ATLAS(AU)⇔ZSSS(CA/US)） ▼ ---
    const orbitFeeDataFileInput = document.getElementById("orbitFeeDataFileInput");
    const orbitFeeDataFileName = document.getElementById("orbitFeeDataFileName");
    const orbitFeeDataUploadBtn = document.getElementById("orbitFeeDataUploadBtn");

    orbitFeeDataFileName?.addEventListener("click", () => {
        orbitFeeDataFileInput?.click();
    });

    orbitFeeDataFileInput?.addEventListener("change", (e) => {
        const fileName = e.target.files.length ? e.target.files[0].name : "";
        if (orbitFeeDataFileName) orbitFeeDataFileName.value = fileName;
    });

    orbitFeeDataUploadBtn?.addEventListener("click", () => {
        if (!orbitFeeDataFileInput?.files?.length) {
            window.showToast?.("ファイルを選択してください", "error");
            return;
        }

        const formData = new FormData();
        formData.append("file", orbitFeeDataFileInput.files[0]);

        fetch("/orbit/fee_data/import", { method: "POST", body: formData })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.(`${data.imported}件反映しました`, "success");
                    showFeeDataImportResult(data);
                    orbitFeeDataFileInput.value = "";
                    if (orbitFeeDataFileName) orbitFeeDataFileName.value = "";
                    loadOrders();
                } else {
                    window.showToast?.(data.message || "取り込みに失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/fee_data/import error:", err);
                window.showToast?.("取り込みに失敗しました", "error");
            });
    });

    // 「入れたのに反映されない」時に原因を追えるよう、件数の内訳と手数料が空のまま残った注文を出す。
    // CSVにあってこちらに無いIDは、こちらでアーカイブ済みの古い注文のことが多い（異常とは限らない）。
    function showFeeDataImportResult(data) {
        const LIST_LIMIT = 20;
        const lines = [
            "【手数料データ取り込み結果】",
            `CSVの件数：${data.csv_count ?? "-"}件`,
            `一致して反映：${data.imported ?? 0}件`,
            `こちらに無かった：${(data.unmatched_ids || []).length}件（アーカイブ済みの古い注文なら問題なし）`,
        ];

        const missing = data.still_missing || [];
        lines.push("", `手数料が空のまま残っている注文：${missing.length}件`);
        missing.slice(0, LIST_LIMIT).forEach(m => {
            const serial = m.agent_serial_no != null ? `N${m.agent_serial_no}` : "N番なし";
            lines.push(`  ${serial}  ${m.country || "?"}  ${m.order_id || ""}  (明細ID ${m.order_item_id})`);
        });
        if (missing.length > LIST_LIMIT) lines.push(`  …ほか${missing.length - LIST_LIMIT}件`);

        alert(lines.join("\n"));
    }

    // --- ▼ SECTION 01-1d: 買い手購入履歴アーカイブへの一括インポート（過去分の一度きりの取込） ▼ ---
    const orbitBuyerHistoryFileInput = document.getElementById("orbitBuyerHistoryFileInput");
    const orbitBuyerHistoryFileName = document.getElementById("orbitBuyerHistoryFileName");
    const orbitBuyerHistoryUploadBtn = document.getElementById("orbitBuyerHistoryUploadBtn");

    orbitBuyerHistoryFileName?.addEventListener("click", () => {
        orbitBuyerHistoryFileInput?.click();
    });

    orbitBuyerHistoryFileInput?.addEventListener("change", (e) => {
        const fileName = e.target.files.length ? e.target.files[0].name : "";
        if (orbitBuyerHistoryFileName) orbitBuyerHistoryFileName.value = fileName;
    });

    orbitBuyerHistoryUploadBtn?.addEventListener("click", () => {
        if (!orbitBuyerHistoryFileInput?.files?.length) {
            window.showToast?.("ファイルを選択してください", "error");
            return;
        }

        const formData = new FormData();
        formData.append("file", orbitBuyerHistoryFileInput.files[0]);

        fetch("/orbit/buyer_history/import", { method: "POST", body: formData })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.(`${data.imported}件インポートしました`, "success");
                    orbitBuyerHistoryFileInput.value = "";
                    if (orbitBuyerHistoryFileName) orbitBuyerHistoryFileName.value = "";
                    loadOrders();
                } else {
                    window.showToast?.(data.message || "インポートに失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/buyer_history/import error:", err);
                window.showToast?.("インポートに失敗しました", "error");
            });
    });

    // 買い手購入履歴のCSVバックアップ出力（上のUPLOADでそのまま取り込み直せる形式）
    document.getElementById("orbitBuyerHistoryExportBtn")?.addEventListener("click", () => {
        window.location.href = "/orbit/buyer_history/export";
    });

    // 未採番の一括採番：N番が空の行を、取込順で既存の最大N番の続きから採番する
    // （採番済みの行は触らない。開始番号の任意指定・欠番の詰め直しは従来のセル入力を使う）
    document.getElementById("orbit-autonumber-btn")?.addEventListener("click", () => {
        fetch("/orbit/orders/autonumber", { method: "POST" })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.(
                        data.updated ? `${data.updated}件を採番しました` : "未採番の行はありませんでした",
                        data.updated ? "success" : "info",
                    );
                    if (data.updated) loadOrders();
                } else {
                    window.showToast?.(data.message || "採番に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/orders/autonumber error:", err);
                window.showToast?.("採番に失敗しました", "error");
            });
    });

    // --- ▼ SECTION 01-2: 行ごとの削除 ▼ ---
    tbody.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-row-delete-btn");
        if (!btn) return;

        const orderItemId = btn.dataset.orderItemId;
        if (!orderItemId) return;
        if (!confirm(`order-item-id: ${orderItemId} を削除します。よろしいですか？`)) return;

        fetch("/orbit/orders/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ order_item_id: orderItemId }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    // 1件削除は他行の計算結果に影響しないため、サーバー再取得なしでキャッシュから
                    // 該当行を除いてローカル再描画するだけで済む。
                    ordersRowsCache = ordersRowsCache.filter(r => r.order_item_id !== orderItemId);
                    refreshOrdersLocally();
                } else {
                    window.showToast?.(data.message || "削除に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/orders/delete error:", err);
                window.showToast?.("削除に失敗しました", "error");
            });
    });

    // --- ▼ SECTION 01-2b: 寸法・重量が無いASINをその場でHOME APIから取得 ▼ ---
    tbody.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-fetch-catalog-btn");
        if (!btn) return;

        const asin = btn.dataset.asin;
        if (!asin) return;

        btn.disabled = true;
        btn.textContent = "取得中...";

        fetch("/orbit/orders/fetch_catalog", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ asin }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.("寸法を取得しました", "success");
                    const orderItemId = btn.dataset.orderItemId;
                    const row = orderItemId && ordersRowsCache.find(r => r.order_item_id === orderItemId);
                    if (row?.order_id) {
                        patchOrderGroup(row.order_id).catch(err => {
                            console.error("recompute_group error:", err);
                            loadOrders();  // 念のためのフォールバック（通常到達しない）
                        });
                    } else {
                        loadOrders();
                    }
                } else {
                    window.showToast?.(data.message || "取得に失敗しました", "error");
                    btn.disabled = false;
                    btn.textContent = "API取得";
                }
            })
            .catch(err => {
                console.error("orbit/orders/fetch_catalog error:", err);
                window.showToast?.("取得に失敗しました", "error");
                btn.disabled = false;
                btn.textContent = "API取得";
            });
    });

    // --- ▼ SECTION 01-2c: 仕入れ管理／発注管理：出荷前の概算利益用に手数料見積りを取得 ▼ ---
    const fetchFeeHandler = (e) => {
        const btn = e.target.closest(".orbit-fetch-fee-btn");
        if (!btn) return;

        const orderItemId = btn.dataset.orderItemId;
        if (!orderItemId) return;

        const originalLabel = btn.textContent;
        btn.disabled = true;
        btn.textContent = "取得中...";

        fetch("/orbit/orders/fetch_fee_estimate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ order_item_id: orderItemId }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.("手数料見積りを取得しました", "success");
                    const row = ordersRowsCache.find(r => r.order_item_id === orderItemId);
                    if (row?.order_id) {
                        patchOrderGroup(row.order_id).catch(err => {
                            console.error("recompute_group error:", err);
                            loadOrders();  // 念のためのフォールバック（通常到達しない）
                        });
                    } else {
                        loadOrders();
                    }
                } else {
                    window.showToast?.(data.message || "取得に失敗しました", "error");
                    btn.disabled = false;
                    btn.textContent = originalLabel;
                }
            })
            .catch(err => {
                console.error("orbit/orders/fetch_fee_estimate error:", err);
                window.showToast?.("取得に失敗しました", "error");
                btn.disabled = false;
                btn.textContent = originalLabel;
            });
    };
    procTbody?.addEventListener("click", fetchFeeHandler);
    dispatchTbody?.addEventListener("click", fetchFeeHandler);

    // --- ▼ SECTION 01-2c-2: 手数料見積りの一括取得（仕入れ管理・発注管理の手数料列ヘッダーのボタン） ▼ ---
    //     表示中の「手数料取得」ボタンを1件ずつ順番に叩く（SP-APIのレート制限対策で直列実行）。
    const fetchFeeAllHandler = (e) => {
        const btn = e.target.closest(".orbit-fetch-fee-all-btn");
        if (!btn) return;

        // クリックされたヘッダーと同じテーブルの tbody を対象にする（仕入れ管理・発注管理の両対応）。
        const ownTbody = btn.closest("table")?.querySelector("tbody");

        // 未取得分（「取得」）のみ対象。既に取得済み（「取得済」）の行はスキップする。
        const rowBtns = Array.from(ownTbody?.querySelectorAll(".orbit-fetch-fee-btn") || [])
            .filter(b => !b.dataset.feeFetched);
        const ids = rowBtns.map(b => b.dataset.orderItemId).filter(Boolean);
        if (!ids.length) {
            window.showToast?.("未取得の行がありません", "error");
            return;
        }
        if (!confirm(`表示中の未取得${ids.length}件の手数料見積りをまとめて取得します。よろしいですか？`)) return;

        const originalLabel = btn.textContent;
        btn.disabled = true;
        rowBtns.forEach(b => { b.disabled = true; });

        let ok = 0;
        let ng = 0;

        const runNext = (i) => {
            if (i >= ids.length) {
                const orderIds = ids
                    .map(id => ordersRowsCache.find(r => r.order_item_id === id)?.order_id)
                    .filter(Boolean);
                patchOrderGroups(orderIds)
                    .catch(err => {
                        console.error("recompute_group (bulk) error:", err);
                        loadOrders();  // 念のためのフォールバック（通常到達しない）
                    })
                    .finally(() => {
                        btn.disabled = false;
                        btn.textContent = originalLabel;
                        window.showToast?.(`手数料一括取得：成功${ok}件 / 失敗${ng}件`, ng ? "error" : "success");
                    });
                return;
            }
            btn.textContent = `取得中... ${i + 1}/${ids.length}`;
            fetch("/orbit/orders/fetch_fee_estimate", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ order_item_id: ids[i] }),
            })
                .then(res => res.json())
                .then(data => { if (data.status === "success") ok++; else ng++; })
                .catch(err => {
                    console.error("orbit/orders/fetch_fee_estimate (bulk) error:", err);
                    ng++;
                })
                .finally(() => runNext(i + 1));
        };

        runNext(0);
    };
    procThead?.addEventListener("click", fetchFeeAllHandler);
    dispatchThead?.addEventListener("click", fetchFeeAllHandler);

    // --- ▼ SECTION 01-2d: 出荷完了フラグの切り替え（仕入れ管理・発注管理共通。再押しで解除） ▼ ---
    const shippedToggleHandler = (e) => {
        const btn = e.target.closest(".orbit-shipped-toggle-btn");
        if (!btn) return;

        const orderItemId = btn.dataset.orderItemId;
        if (!orderItemId) return;
        const next = btn.dataset.shipped === "1" ? 0 : 1;

        btn.disabled = true;

        fetch("/orbit/orders/update", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ order_item_id: orderItemId, shipped_completed: next }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    // shipped_completedは他行・利益計算に波及しないため、サーバー再取得なしで
                    // キャッシュを書き換えてローカル再描画するだけで済む。
                    const row = ordersRowsCache.find(r => r.order_item_id === orderItemId);
                    if (row) row.shipped_completed = next;
                    refreshOrdersLocally();
                } else {
                    window.showToast?.(data.message || "更新に失敗しました", "error");
                    btn.disabled = false;
                }
            })
            .catch(err => {
                console.error("orbit/orders/update (shipped_completed) error:", err);
                window.showToast?.("更新に失敗しました", "error");
                btn.disabled = false;
            });
    };
    procTbody?.addEventListener("click", shippedToggleHandler);
    dispatchTbody?.addEventListener("click", shippedToggleHandler);

    // --- ▼ SECTION 01-2e: 発注管理タブのチェック系トグル（仕入確認 purchased / 領収書 invoice_saved。再押しで解除） ▼ ---
    const flagToggleHandler = (e) => {
        const btn = e.target.closest(".orbit-flag-toggle-btn");
        if (!btn) return;

        const orderItemId = btn.dataset.orderItemId;
        const field = btn.dataset.field;
        if (!orderItemId || !field) return;
        const next = btn.dataset.value === "1" ? 0 : 1;

        // 「仕入済」ON（0→1）時、その商品が出品価格を手入力固定(override_price)している場合は
        // 確認する。複数在庫を抱えていて同じ価格でさばき切りたいケースがあるため、既定は
        // 「そのまま手入力価格で出品」（何もしない＝下の通常フローで override_price が優先されて出品される）。
        // 「いいえ」を選んだ場合だけ、手入力固定を解除してから仕入済を確定する
        // （解除は/listing/update_price_override経由。TTL巡回を待たずその場でHOME/REGIONを
        //   取り直して自動計算に戻す・INACTIVE化する、という既存の「OFF」処理をそのまま使う）。
        const row = ordersRowsCache.find(r2 => r2.order_item_id === orderItemId);
        let clearOverride = false;
        if (field === "purchased" && next === 1 && row && row.override_price) {
            const keepManualPrice = confirm(
                "この商品は手入力価格が設定されています。このままの価格で出品しますか？"
            );
            if (!keepManualPrice) {
                if (!row.asin || !row.marketplace_country) {
                    window.showToast?.("ASIN/マーケットが特定できず手入力価格を解除できません", "error");
                    return;
                }
                clearOverride = true;
            }
        }

        btn.disabled = true;

        // clearOverride時は先に手入力固定を解除（＋自動再計算・再送信）してから、通常どおり
        // 仕入済フラグを立てる（サーバー側で再度 relist_after_purchase が走るが、override_price は
        // 既にNULLなので今度は通常計算の価格で出品/INACTIVEになる）。
        const pre = clearOverride
            ? fetch("/listing/update_price_override", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({
                      asin: row.asin,
                      country_code: row.marketplace_country,
                      override_price: null,
                  }),
              })
                  .then(res => res.json())
                  .then(clearData => {
                      if (clearData.status !== "success") {
                          throw new Error(clearData.message || "手入力価格の解除に失敗しました");
                      }
                      if (row) row.override_price = null;
                  })
            : Promise.resolve();

        pre
            .then(() => fetch("/orbit/orders/update", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ order_item_id: orderItemId, [field]: next }),
            }))
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    // 「仕入済」0→1 のときはサーバ側で再出品を試行している
                    const r = data.restock;
                    if (r && r.status === "ok" && r.price_result && r.price_result.submitted) {
                        window.showToast?.(
                            `再出品を実行しました（${(r.country_code || "").toUpperCase()} ${r.asin || ""}）`,
                            "success"
                        );
                    } else if (r && r.status === "ok") {
                        window.showToast?.(
                            `再出品できませんでした（${(r.country_code || "").toUpperCase()} ${r.asin || ""}：仕入先なし・価格条件外などで停止中）`,
                            "info"
                        );
                    } else if (r && r.status === "skip" && r.reason === "quantity_manual") {
                        window.showToast?.(
                            `出品数を手動設定中のため再出品しません（${(r.country_code || "").toUpperCase()} ${r.asin || ""}）。ALL-Listing で出品数を入れ直してください`,
                            "info"
                        );
                    } else if (r && r.status === "skip") {
                        window.showToast?.("再出品対象の出品が見つかりませんでした", "info");
                    }
                    // purchased/invoice_saved も他行・利益計算に波及しないため、shipped_completed
                    // トグルと同じくローカル再描画で済ませる。
                    const row2 = ordersRowsCache.find(r2 => r2.order_item_id === orderItemId);
                    if (row2) row2[field] = next;
                    // トラブルON時はその行を展開して、先頭の概要メモ欄をすぐ入力できるようにする
                    if (field === "trouble_flag" && next === 1) {
                        dispatchExpanded.add(orderItemId);
                        persistDispatchExpanded();
                    }
                    refreshOrdersLocally();
                } else {
                    window.showToast?.(data.message || "更新に失敗しました", "error");
                    btn.disabled = false;
                }
            })
            .catch(err => {
                console.error("orbit/orders/update (flag toggle) error:", err);
                window.showToast?.(err.message || "更新に失敗しました", "error");
                btn.disabled = false;
            });
    };
    procTbody?.addEventListener("click", flagToggleHandler);
    dispatchTbody?.addEventListener("click", flagToggleHandler);
    receiptTbody?.addEventListener("click", flagToggleHandler);

    // --- ▼ 成列：文書管理の定型文（対象ASINに登録された文書）をポップアップで開く ▼ ---
    const docLinkHandler = (e) => {
        const el = e.target.closest(".orbit-doc-link");
        if (!el) return;
        e.preventDefault();
        orbitOpenDocPopup(el.dataset.docAsin || "");
    };
    procTbody?.addEventListener("click", docLinkHandler);
    dispatchTbody?.addEventListener("click", docLinkHandler);
    receiptTbody?.addEventListener("click", docLinkHandler);

    // --- ▼ SECTION 01-2e2: 発注管理「管理品から出荷」（仕入れ情報の先頭ボタン） ▼ ---
    //   サーバ側で ①同ASINの未処理管理品のうちN番最古を選ぶ ②元N番の仕入情報を移植 ③処理済
    //   ④在庫ゼロなら全マーケットの手入力価格OFF（TTL復帰）⑤仕入済ON（確認ダイアログ無し）まで行う。
    //   同ASINの他の注文の在庫表示も変わるため、完了後は全件リロードする。
    dispatchTbody?.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-kanrihin-ship-btn");
        if (!btn) return;
        const orderItemId = btn.dataset.orderItemId;
        if (!orderItemId) return;
        if (!confirm("管理品から出荷します。元N番の仕入情報でこの注文の仕入情報を上書きし、仕入済にします。よろしいですか？")) return;

        btn.disabled = true;
        fetch("/orbit/orders/ship_from_kanrihin", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ order_item_id: orderItemId }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success") {
                    window.showToast?.(data.message || "管理品から出荷に失敗しました", "error");
                    btn.disabled = false;
                    return;
                }
                window.showToast?.(
                    `管理品 ${data.management_no}（元N${data.source_serial_no}）から出荷しました。残り${data.remaining}個`,
                    "success"
                );
                if ((data.cleared_countries || []).length) {
                    window.showToast?.(
                        `在庫がなくなったため手入力価格をOFFにしました（${data.cleared_countries.join(" / ")}）`,
                        "info"
                    );
                }
                if ((data.other_override_countries || []).length) {
                    alert(`注意：他のマーケットでも手入力価格で出品中です（${data.other_override_countries.join(" / ")}）。\n残りの管理品は${data.remaining}個です。`);
                }
                loadOrders();
            })
            .catch(err => {
                console.error("orbit/orders/ship_from_kanrihin error:", err);
                window.showToast?.("管理品から出荷に失敗しました", "error");
                btn.disabled = false;
            });
    });

    // --- ▼ SECTION 01-2f: 発注管理アコーディオン行の ± 展開/縮小 ▼ ---
    dispatchTbody?.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-acc-toggle");
        if (!btn) return;
        const oid = btn.dataset.orderItemId;
        if (!oid) return;

        const detailRow = dispatchTbody.querySelector(`tr.orbit-acc-detail[data-order-item-id="${CSS.escape(oid)}"]`);
        if (dispatchExpanded.has(oid)) {
            dispatchExpanded.delete(oid);
            if (detailRow) detailRow.hidden = true;
            btn.textContent = "＋";
        } else {
            dispatchExpanded.add(oid);
            if (detailRow) detailRow.hidden = false;
            btn.textContent = "−";
        }
        persistDispatchExpanded();
        updateDispatchToggleAllLabel();
    });

    // 全部展開 ⇔ 全部畳む（1ボタンで切り替え。全行展開済みなら「全部畳む」、それ以外は「全部展開」）
    function isAllDispatchExpanded() {
        return dispatchRowsCache.length > 0
            && dispatchRowsCache.every(r => dispatchExpanded.has(r.order_item_id));
    }
    function updateDispatchToggleAllLabel() {
        const btn = document.getElementById("orbit-dispatch-toggle-all-btn");
        if (btn) btn.textContent = isAllDispatchExpanded() ? "全部畳む" : "全部展開";
    }

    // 出荷通知列ヘッダーの「通知済を隠す/表示」ボタンの文言・色を現在の状態に合わせる。
    // renderTableHeader() が毎回ボタン要素を作り直すため、renderDispatchTable() から都度呼ぶ。
    function updateDispatchHideNotifiedLabel() {
        const btn = document.querySelector(".orbit-dispatch-hide-notified-btn");
        if (!btn) return;
        btn.textContent = dispatchHideNotified ? "済を表示" : "済を隠す";
        btn.classList.toggle("btn-red", dispatchHideNotified);
        btn.classList.toggle("btn-blue", !dispatchHideNotified);
    }
    // クリックは thead への委譲で拾う（ボタンは再描画で作り直されるため個別 addEventListener しない）。
    dispatchThead?.addEventListener("click", (e) => {
        if (!e.target.closest(".orbit-dispatch-hide-notified-btn")) return;
        dispatchHideNotified = !dispatchHideNotified;
        try { localStorage.setItem("orbitDispatchHideNotified", dispatchHideNotified ? "1" : "0"); } catch { /* ignore */ }
        renderDispatchTable();
    });

    // --- ▼ 領収書PDF「一括読込」（領収書列ヘッダーのボタン） ▼ ---
    function renderReceiptResult(data) {
        const box = document.getElementById("orbit-receipt-result");
        if (!box) return;
        box.hidden = false;
        if (data && data.status === "running") {
            box.className = "orbit-receipt-result is-running";
            box.textContent = "領収書PDFを処理中…";
            return;
        }
        const closeBtn = `<button type="button" class="orbit-receipt-result-close" title="閉じる">✕</button>`;
        if (!data || data.status !== "success") {
            box.className = "orbit-receipt-result is-error";
            box.innerHTML = closeBtn + orbitEscapeHtml((data && data.message) || "処理に失敗しました");
        } else {
            const failed = data.failed || [];
            const okFiles = Math.max(0, (data.processed || 0) - failed.length);
            box.className = "orbit-receipt-result " + (failed.length ? "is-warn" : "is-ok");
            let html = closeBtn
                + `<div class="orbit-receipt-result-head">`
                + `対象ファイル ${data.processed}件 ／ 成功 ${okFiles}件（コピー ${data.ok}本・スキップ ${data.skipped}本）／ 失敗 ${failed.length}件`
                + `　領収書フラグ ${data.flagged_rows}行を保存済に</div>`;
            if (data.online_only) {
                html += `<div class="orbit-receipt-result-warn">⚠ ${data.online_only}件がオンラインのみ（実体がPCにありません）。受信フォルダを右クリック →「オフラインで使用可能にする」→ 実体が落ちてから再実行してください。</div>`;
            }
            if (failed.length) {
                html += `<div class="orbit-receipt-result-fail-label">受信フォルダに残ったPDF（要対応）:</div>`
                    + `<ul class="orbit-receipt-result-fail">`
                    + failed.map(f => `<li>${orbitEscapeHtml(f.file)} — ${orbitEscapeHtml(f.reason)}</li>`).join("")
                    + `</ul>`;
            }
            box.innerHTML = html;
        }
        box.querySelector(".orbit-receipt-result-close")?.addEventListener("click", () => { box.hidden = true; });
    }

    function runReceiptImport() {
        const btn = document.getElementById("orbit-receipt-import-btn");
        if (btn && btn.disabled) return;
        if (!confirm("受信フォルダの領収書PDFを、注文番号でZSSSに照合してリネーム・保管します。よろしいですか？")) return;
        if (btn) btn.disabled = true;
        renderReceiptResult({ status: "running" });
        fetch("/orbit/receipt_import", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: "{}",
        })
            .then(res => res.json())
            .then(data => {
                renderReceiptResult(data);
                if (data && data.status === "success") {
                    // invoice_savedは利益計算等に波及しない表示用フラグのため、対象行だけ
                    // キャッシュを書き換えてローカル再描画すれば済む（サーバー再取得は不要）。
                    const flaggedIds = new Set(data.flagged_order_item_ids || []);
                    if (flaggedIds.size) {
                        ordersRowsCache.forEach(r => {
                            if (flaggedIds.has(r.order_item_id)) r.invoice_saved = 1;
                        });
                        refreshOrdersLocally();
                    }
                }
                if (typeof checkReceiptInbox === "function") checkReceiptInbox();
            })
            .catch(err => {
                console.error("receipt_import error:", err);
                renderReceiptResult({ status: "error", message: "通信エラーで処理できませんでした" });
            })
            .finally(() => {
                if (btn) btn.disabled = false;
            });
    }

    document.getElementById("orbit-receipt-import-btn")?.addEventListener("click", runReceiptImport);
    document.getElementById("orbit-receipt-filter-btn")?.addEventListener("click", () => {
        receiptHideSaved = !receiptHideSaved;
        try { localStorage.setItem("orbitReceiptHideSaved", receiptHideSaved ? "1" : "0"); } catch { /* ignore */ }
        renderReceiptTable();
    });
    document.getElementById("orbit-dispatch-fit-btn")?.addEventListener("click", () => {
        dispatchFitWidth = !dispatchFitWidth;
        try { localStorage.setItem("orbitDispatchFitWidth", dispatchFitWidth ? "1" : "0"); } catch { /* ignore */ }
        fitDispatchTable();
    });
    // ウィンドウ幅の変更・ブラウザの拡大率変更・タブ表示（幅0→実幅）のたびに計り直す
    if (dispatchTableWrapper && window.ResizeObserver) {
        let fitRaf = 0;
        new ResizeObserver(() => {
            cancelAnimationFrame(fitRaf);
            fitRaf = requestAnimationFrame(fitDispatchTable);
        }).observe(dispatchTableWrapper);
    }
    document.getElementById("orbit-dispatch-toggle-all-btn")?.addEventListener("click", () => {
        if (isAllDispatchExpanded()) {
            dispatchExpanded.clear();
        } else {
            dispatchRowsCache.forEach(r => dispatchExpanded.add(r.order_item_id));
        }
        persistDispatchExpanded();
        renderDispatchTable();
        updateDispatchToggleAllLabel();
    });

    // --- ▼ SECTION 01-3: 全件削除（リセット） ▼ ---
    document.getElementById("orbit-delete-all-btn")?.addEventListener("click", () => {
        const typed = prompt("受注一覧の全データを削除します。元に戻せません。\n続行するには「DELETE」と入力してください。");
        if (typed !== "DELETE") return;

        fetch("/orbit/orders/delete_all", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ confirm: "DELETE" }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.(`${data.deleted}件削除しました`, "success");
                    loadOrders();
                } else {
                    window.showToast?.(data.message || "削除に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/orders/delete_all error:", err);
                window.showToast?.("削除に失敗しました", "error");
            });
    });

    // --- ▼ SECTION 01-3b: 買い手購入履歴アーカイブへの移動（半自動：候補確認→実行）。
    //     対象＝出荷完了 かつ 決済レポートで入金額・手数料が確定した注文。移動後もデータは消えず
    //     orbit_buyer_historyへ引き継がれる（元に戻せないのは注文明細そのものだけで、
    //     返品・セキュリティのメモはアーカイブ後でも別途追加できる）。 ▼ ---
    let archiveCandidateIds = [];

    document.getElementById("orbit-archive-check-btn")?.addEventListener("click", () => {
        fetch("/orbit/archive/candidates")
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success") {
                    window.showToast?.(data.message || "確認に失敗しました", "error");
                    return;
                }
                archiveCandidateIds = data.rows.map(r => r.order_item_id);
                const summary = document.getElementById("orbit-archive-summary");
                if (summary) {
                    summary.textContent = archiveCandidateIds.length
                        ? `アーカイブ対象: ${archiveCandidateIds.length}件（出荷完了＋決済確定済み）`
                        : "アーカイブ対象はありません";
                }
            })
            .catch(err => {
                console.error("orbit/archive/candidates error:", err);
                window.showToast?.("確認に失敗しました", "error");
            });
    });

    document.getElementById("orbit-archive-run-btn")?.addEventListener("click", () => {
        if (!archiveCandidateIds.length) {
            window.showToast?.("先に「アーカイブ対象を確認」を押してください", "error");
            return;
        }
        if (!confirm(`${archiveCandidateIds.length}件をバイヤー履歴へアーカイブします。よろしいですか？`)) return;

        fetch("/orbit/archive/run", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ order_item_ids: archiveCandidateIds }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.(`${data.archived}件アーカイブしました`, "success");
                    archiveCandidateIds = [];
                    const summary = document.getElementById("orbit-archive-summary");
                    if (summary) summary.textContent = "";
                    loadOrders();
                    loadBuyerHistory();
                } else {
                    window.showToast?.(data.message || "アーカイブに失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/archive/run error:", err);
                window.showToast?.("アーカイブに失敗しました", "error");
            });
    });

    // --- ▼ SECTION 01-3c: 返品・セキュリティメモの追加（発注管理タブ。アーカイブ後の注文でも追加可能） ▼ ---
    dispatchTbody?.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-security-note-btn");
        if (!btn) return;

        const orderItemId = btn.dataset.orderItemId;
        if (!orderItemId) return;

        const note = prompt("返品・キャンセル理由等のメモを入力してください（このバイヤーの住所に記録されます）");
        if (!note || !note.trim()) return;

        fetch("/orbit/security_notes/add", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ order_item_id: orderItemId, note: note.trim() }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.("メモを追加しました", "success");
                    loadOrders();
                    loadSecurityNotes();
                } else {
                    window.showToast?.(data.message || "追加に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/security_notes/add error:", err);
                window.showToast?.("追加に失敗しました", "error");
            });
    });

    // --- ▼ SECTION 01-3e: 返品・セキュリティメモの削除（入力ミスの取り消し用） ▼ ---
    dispatchTbody?.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-security-note-delete-btn");
        if (!btn) return;

        const noteId = btn.dataset.noteId;
        if (!noteId) return;
        if (!confirm(`このメモを削除しますか？（元に戻せません）\n\n${btn.dataset.noteText || ""}`)) return;

        btn.disabled = true;
        fetch("/orbit/security_notes/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ note_id: noteId }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.("メモを削除しました", "success");
                    loadOrders();
                    loadSecurityNotes();
                } else {
                    btn.disabled = false;
                    window.showToast?.(data.message || "削除に失敗しました", "error");
                }
            })
            .catch(err => {
                btn.disabled = false;
                console.error("orbit/security_notes/delete error:", err);
                window.showToast?.("削除に失敗しました", "error");
            });
    });

    // --- ▼ SECTION 01-3d: 返品・セキュリティメモの編集（誤字修正用） ▼ ---
    dispatchTbody?.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-security-note-edit-btn");
        if (!btn) return;

        const noteId = btn.dataset.noteId;
        if (!noteId) return;

        const note = prompt("メモを編集してください", btn.dataset.noteText || "");
        if (note === null || !note.trim()) return;

        fetch("/orbit/security_notes/update", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ note_id: noteId, note: note.trim() }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.("メモを更新しました", "success");
                    loadOrders();
                    loadSecurityNotes();
                } else {
                    window.showToast?.(data.message || "更新に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("orbit/security_notes/update error:", err);
                window.showToast?.("更新に失敗しました", "error");
            });
    });

    // --- ▼ SECTION 02: 発送代行への出力 ▼ ---
    document.getElementById("orbit-export-btn")?.addEventListener("click", () => {
        window.location.href = "/orbit/export";
    });

    // --- ▼ SECTION 02-1b: Google連携状態の表示（連携/再連携ボタンは常に表示） ▼ ---
    const googleConnectLink = document.getElementById("orbit-google-connect-link");
    const googleConnectStatus = document.getElementById("orbit-google-connect-status");

    fetch("/orbit/google_oauth/status")
        .then(res => res.json())
        .then(data => {
            if (data.status !== "success") return;
            // 連携済みでも「Google再連携」として常に出す（スコープ変更・トークン失効時に押せる導線が必要なため）
            if (googleConnectLink) {
                googleConnectLink.textContent = data.connected ? "Google再連携" : "Googleアカウント連携";
                googleConnectLink.style.display = "inline-block";
            }
            if (googleConnectStatus) googleConnectStatus.textContent = data.connected ? "Google連携済み" : "未連携";
        })
        .catch(err => console.error("google_oauth/status error:", err));

    // --- ▼ SECTION 02-2: 代行会社シートから読み戻し（N番号で突き合わせ） ▼ ---
    const syncBtn = document.getElementById("orbit-dispatch-sync-btn");
    const syncStatus = document.getElementById("orbit-dispatch-sync-status");

    syncBtn?.addEventListener("click", () => {
        if (syncStatus) syncStatus.textContent = "取り込み中...";

        fetch("/orbit/dispatch_sheet_sync", { method: "POST" })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    if (syncStatus) syncStatus.textContent = `${data.matched}件を反映しました`;
                    loadOrders();
                } else {
                    if (syncStatus) syncStatus.textContent = data.message || "取り込みに失敗しました";
                }
            })
            .catch(err => {
                console.error("dispatch_sheet_sync error:", err);
                if (syncStatus) syncStatus.textContent = "取り込みに失敗しました";
            });
    });

    // --- ▼ SECTION 03: 手入力項目の保存（全テーブル共通） ▼ ---
    attachSaveHandlers(tbody, { onSaved: makeFieldSavedHandler(tbody) });
    if (procTbody) attachSaveHandlers(procTbody, { onSaved: makeFieldSavedHandler(procTbody) });

    // 発注管理アコーディオンだけは、欄を保存するたびに全体を innerHTML で作り直すと入力中の
    // DOM ごと差し替わって「入れ終わる前にリロードされて入力できない」状態になる。
    // そこで保存直後はキャッシュへ値を反映するだけに留め、編集欄からフォーカスが完全に抜けて
    // 落ち着いたタイミングで1回だけ全体を取り直す（仕入日→依頼日の自動反映・利益の再計算など
    // サーバ側の派生値をまとめて更新する）。
    if (dispatchTbody) {
        // ※入力欄へのドラッグ＆ドロップ禁止は全画面共通で layout.html に置いている
        let pendingReloadOrderIds = new Set();
        let dispatchReloadTimer = null;

        const scheduleDispatchReload = () => {
            clearTimeout(dispatchReloadTimer);
            dispatchReloadTimer = setTimeout(() => {
                if (!pendingReloadOrderIds.size) return;
                const ae = document.activeElement;
                // まだ発注管理の入力欄を触っている間は再描画せず、さらに先送りする
                if (ae && dispatchTbody.contains(ae) && ae.classList?.contains("orbit-manual")) {
                    scheduleDispatchReload();
                    return;
                }
                const orderIds = [...pendingReloadOrderIds];
                pendingReloadOrderIds = new Set();
                // 仕入価格・寸法・トラッキング等は利益/送料計算に波及するため、サーバー側で
                // その注文（複数商品なら決済按分の関係で同じorder_idの全商品）だけ計算し直す。
                // 全件リロードよりずっと軽い（他の注文の再計算・4テーブル丸ごと再取得を省ける）。
                patchOrderGroups(orderIds).catch(err => {
                    console.error("recompute_group error:", err);
                    loadOrders();  // 念のためのフォールバック（通常到達しない）
                });
            }, 400);
        };

        const onDispatchFieldSaved = (orderItemId, field, value) => {
            // N番編集（set_serial成功時）はorderItemId無しで呼ばれる。重複判定・既定ソートが
            // 全行にまたがるため、この場合だけは素直に全件リロードする（従来どおり）。
            if (!orderItemId) { loadOrders(); return; }

            const r = dispatchRowsCache.find(x => String(x.order_item_id) === String(orderItemId));
            if (r) {
                rememberDispatchAutoValues(r);  // overrideを書き換える前に自動補正後の値を控える
                r[field] = ORBIT_NUMERIC_MANUAL_FIELDS.has(field)
                    ? (value === "" || value == null ? null : parseFloat(value))
                    : (value || null);
                // JANを手入力したらサーバ側で jan_from_history が False になる（淡色マークが外れる）
                if (field === "jan_code") r.jan_from_history = false;
            }

            // DISPATCH_INPLACE_FIELDS の項目は「表示値＋警告フラグ」しか変わらず、依頼日や
            // 利益などサーバ派生値には影響しない。全体リロードすると入力欄ごとDOMが差し替わって
            // 「1・2文字消すたびにリロードされて直せない」状態になるため、その行だけ再描画する。
            if (r && DISPATCH_INPLACE_FIELDS.has(field)) {
                recomputeDispatchRowChecks(r);
                rerenderDispatchRowInPlace(orderItemId);
                return;
            }

            if (r?.order_id) pendingReloadOrderIds.add(r.order_id);
            scheduleDispatchReload();
        };

        attachSaveHandlers(dispatchTbody, { onSaved: onDispatchFieldSaved });

        // 仕入れ情報の未入力ピンクを、入力・選択のたびに即座に付け外し（保存・再描画を待たない）
        const refreshProcEmptyHighlight = (el) => {
            const field = el.closest(".orbit-acc-sec-proc .orbit-acc-field");
            if (!field) return;
            const input = field.querySelector("input, select");
            if (!input) return;
            const val = (input.value ?? "").trim();
            const blank = val === "" || (input.tagName === "SELECT" && val === "-");
            field.classList.toggle("is-empty", blank);
        };
        const procHighlightHandler = (e) => {
            if (e.target.classList?.contains("orbit-manual")) refreshProcEmptyHighlight(e.target);
        };
        dispatchTbody.addEventListener("input", procHighlightHandler);
        dispatchTbody.addEventListener("change", procHighlightHandler);
    }

    // --- ▼ 受注一覧: 行ごとの上下移動 ▼ ---
    tbody.addEventListener("click", (e) => {
        const upBtn = e.target.closest(".orbit-move-up-btn");
        const downBtn = e.target.closest(".orbit-move-down-btn");
        const btn = upBtn || downBtn;
        if (!btn) return;

        moveOrderRow(btn.dataset.orderItemId, upBtn ? "up" : "down");
    });

    // --- ▼ SECTION 04: 依頼書スプレッドシートの設定（URL・シート名） ▼ ---
    const sheetUrlInput = document.getElementById("orbit-dispatch-sheet-url");
    const sheetNameInput = document.getElementById("orbit-dispatch-sheet-name");
    const sheetSettingsSaveBtn = document.getElementById("orbit-dispatch-sheet-settings-save-btn");

    // 依頼書スプレッドシートの設定を読み込んで欄に反映
    fetch("/orbit/dispatch_sheet_settings")
        .then(res => res.json())
        .then(data => {
            if (data.status !== "success") return;
            if (sheetUrlInput) sheetUrlInput.value = data.spreadsheet_url || "";
            if (sheetNameInput) sheetNameInput.value = data.sheet_name || "";
        })
        .catch(err => console.error("dispatch_sheet_settings load error:", err));

    sheetSettingsSaveBtn?.addEventListener("click", () => {
        fetch("/orbit/dispatch_sheet_settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                spreadsheet_url: sheetUrlInput?.value || "",
                sheet_name: sheetNameInput?.value || "",
            }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.("設定を保存しました", "success");
                } else {
                    window.showToast?.(data.message || "保存に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("dispatch_sheet_settings save error:", err);
                window.showToast?.("保存に失敗しました", "error");
            });
    });

    // --- ▼ SECTION 04-1b: 領収書PDF取込のフォルダ設定（受信フォルダ／保管先フォルダ） ▼ ---
    const receiptInboxInput = document.getElementById("orbit-receipt-inbox-dir");
    const receiptStoreInput = document.getElementById("orbit-receipt-store-dir");
    const receiptSettingsSaveBtn = document.getElementById("orbit-receipt-settings-save-btn");

    // 受信フォルダの状態（オフライン未設定＝オンラインのみファイルあり／フォルダ不在）を上部バナーで知らせる
    function checkReceiptInbox() {
        const warn = document.getElementById("orbit-receipt-inbox-warn");
        if (!warn) return;
        fetch("/orbit/receipt_inbox_status")
            .then(res => res.json())
            .then(d => {
                if (d.status !== "success" || !d.configured) { warn.hidden = true; return; }
                if (!d.exists) {
                    warn.hidden = false;
                    warn.textContent = `⚠ 受信フォルダが見つかりません（${d.inbox}）。パスを確認してください。`;
                } else if (d.online_only > 0) {
                    warn.hidden = false;
                    warn.textContent = `⚠ 受信フォルダの ${d.online_only}/${d.total} 件が「オンラインのみ」（実体がPCにありません）。フォルダを右クリック →「オフラインで使用可能にする」にして、実体が落ちてから一括読込してください。`;
                } else {
                    warn.hidden = true;
                }
            })
            .catch(() => { warn.hidden = true; });
    }

    fetch("/orbit/receipt_settings")
        .then(res => res.json())
        .then(data => {
            if (data.status !== "success") return;
            if (receiptInboxInput) receiptInboxInput.value = data.inbox_dir || "";
            if (receiptStoreInput) receiptStoreInput.value = data.store_dir || "";
        })
        .catch(err => console.error("receipt_settings load error:", err))
        .finally(checkReceiptInbox);

    receiptSettingsSaveBtn?.addEventListener("click", () => {
        fetch("/orbit/receipt_settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                inbox_dir: receiptInboxInput?.value || "",
                store_dir: receiptStoreInput?.value || "",
            }),
        })
            .then(res => res.json())
            .then(data => {
                window.showToast?.(
                    data.status === "success" ? "設定を保存しました" : (data.message || "保存に失敗しました"),
                    data.status === "success" ? "success" : "error",
                );
                if (data.status === "success") checkReceiptInbox();
            })
            .catch(err => {
                console.error("receipt_settings save error:", err);
                window.showToast?.("保存に失敗しました", "error");
            });
    });

    // --- ▼ SECTION 04-1c: 依頼フォームURL（発注管理・管理品タブ共通の「依頼フォーム」ボタン。設定は1つを共有） ▼ ---
    const requestFormUrlInputs = [
        document.getElementById("orbit-request-form-url"),
        document.getElementById("orbit-kanrihin-request-form-url"),
    ].filter(Boolean);
    const requestFormJumpBtns = [
        document.getElementById("orbit-request-form-jump-btn"),
        document.getElementById("orbit-kanrihin-request-form-jump-btn"),
    ].filter(Boolean);

    fetch("/orbit/request_form_url")
        .then(res => res.json())
        .then(data => {
            if (data.status !== "success") return;
            requestFormUrlInputs.forEach(el => { el.value = data.request_form_url || ""; });
        })
        .catch(err => console.error("request_form_url load error:", err));

    requestFormUrlInputs.forEach(input => {
        input.addEventListener("change", () => {
            const url = input.value || "";
            requestFormUrlInputs.forEach(el => { if (el !== input) el.value = url; });
            fetch("/orbit/request_form_url", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ request_form_url: url }),
            }).catch(err => console.error("request_form_url save error:", err));
        });
    });

    requestFormJumpBtns.forEach(btn => {
        btn.addEventListener("click", () => {
            const ownInput = btn.closest(".file-input-row")?.querySelector("input[id$='request-form-url']");
            const url = (ownInput?.value || requestFormUrlInputs[0]?.value || "").trim();
            if (!url) {
                window.showToast?.("依頼フォームのURLを入力してください", "error");
                return;
            }
            window.open(url, "_blank", "noopener");
        });
    });

    // --- ▼ SECTION 04-1d: 管理品タブ（代行会社シート「管理品」タブの読み戻し＋確認状態）▼ ---
    //   注文管理タブを開くたび（=initOrbit再実行のたび）に再取得する。
    //   kanrihinSubtabBtn/kanrihinTable等はさらに上（早期returnより前）で宣言済み。

    // JAN不明などで管理No.しか分からない行に、後から突き止めたN番を手動でリンクしたときの
    // 仕入情報表示（ASIN・商品名・仕入先・仕入価格）。リンク先が見つからない場合はエラー表示。
    function kanrihinOrderInfoHtml(item) {
        if (!item.linked_agent_serial_no) return "";
        const info = item.linked_order_info;
        if (!info) return `<span style="color:#c62828;">N${item.linked_agent_serial_no}: 見つかりません</span>`;
        const priceText = info.purchase_price != null ? `¥${Math.round(info.purchase_price).toLocaleString()}` : "-";
        const supplierText = [info.supplier_shop_name, info.supplier_order_number].filter(Boolean).join(" / ") || "-";
        const archivedBadge = info.archived ? ' <span style="color:#888;">(アーカイブ済)</span>' : "";
        return `<div style="font-size:12px; line-height:1.4;">`
            + `${orbitEscapeHtml(info.asin || "-")}${archivedBadge}<br>`
            + `${orbitEscapeHtml(info.product_name || "-")}<br>`
            + `${orbitEscapeHtml(supplierText)} / ${priceText}`
            + `</div>`;
    }

    function renderKanrihinTable(header, items) {
        const thead = kanrihinTable?.querySelector("thead tr");
        const tbody = kanrihinTable?.querySelector("tbody");
        if (!thead || !tbody) return;

        const hideBtn = `<button type="button" id="orbit-kanrihin-hide-processed-btn" class="${kanrihinState.hideProcessed ? "btn-red" : "btn-blue"}" `
            + `style="margin-top:2px;" title="処理済（保管在庫なし）の行を一覧から隠す/表示する">${kanrihinState.hideProcessed ? "処理済を表示" : "処理済を隠す"}</button>`;
        thead.innerHTML = header.map(h => `<th>${orbitEscapeHtml(h)}</th>`).join("")
            + `<th>N番</th><th>仕入情報</th>`
            + `<th><button type="button" id="orbit-kanrihin-confirm-all-btn" class="btn-blue">一括確認</button></th>`
            + `<th>処理済<br>${hideBtn}</th>`;

        const visibleItems = kanrihinState.hideProcessed ? items.filter(i => !i.processed) : items;
        if (!visibleItems.length) {
            tbody.innerHTML = `<tr><td colspan="${header.length + 4}" style="text-align:center; color:#888;">管理品はありません</td></tr>`;
            return;
        }

        tbody.innerHTML = visibleItems.map(item => {
            const cells = header.map((_, i) => `<td>${orbitEscapeHtml(item.cells[i])}</td>`).join("");
            const serialCell = `<td><input type="text" class="orbit-kanrihin-serial-input" inputmode="numeric" `
                + `data-management-no="${orbitEscapeHtml(item.management_no)}" `
                + `value="${item.linked_agent_serial_no ?? ""}" placeholder="N番" style="width:70px;"></td>`;
            const infoCell = `<td>${kanrihinOrderInfoHtml(item)}</td>`;
            const btnClass = `orbit-kanrihin-confirm-btn${item.confirmed ? "" : " btn-blue"}`;
            const actionCell = `<td><button type="button" class="${btnClass}" data-management-no="${orbitEscapeHtml(item.management_no)}" data-confirmed="${item.confirmed ? "1" : "0"}">${item.confirmed ? "確認済み" : "確認"}</button></td>`;
            // 処理済：「管理品から出荷」で使われた行は出荷先のN番、手動で処理済にした行は「手動」を添える
            const usedText = item.processed
                ? (item.used_order_item_id ? `→ N${item.used_agent_serial_no ?? "?"}` : "手動")
                : "";
            const processedCell = `<td><button type="button" class="orbit-kanrihin-processed-btn${item.processed ? "" : " btn-blue"}" `
                + `data-management-no="${orbitEscapeHtml(item.management_no)}" data-processed="${item.processed ? "1" : "0"}">`
                + `${item.processed ? "処理済" : "未処理"}</button>`
                + (usedText ? `<br><span style="font-size:12px; color:#666;">${orbitEscapeHtml(usedText)}</span>` : "")
                + `</td>`;
            const rowClass = item.confirmed ? "" : ' class="orbit-row-kanrihin-unconfirmed"';
            return `<tr${rowClass}>${cells}${serialCell}${infoCell}${actionCell}${processedCell}</tr>`;
        }).join("");
    }

    function loadKanrihinData() {
        fetch("/orbit/kanrihin_items")
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success") {
                    kanrihinSubtabBtn?.classList.remove("orbit-kanrihin-alert");
                    const thead = kanrihinTable?.querySelector("thead tr");
                    const tbody = kanrihinTable?.querySelector("tbody");
                    if (thead) thead.innerHTML = "";
                    if (tbody) tbody.innerHTML = `<tr><td style="color:#c62828;">${orbitEscapeHtml(data.message || "取得に失敗しました")}</td></tr>`;
                    return;
                }
                kanrihinState.lastData = { header: data.header || [], items: data.items || [] };
                renderKanrihinTable(kanrihinState.lastData.header, kanrihinState.lastData.items);
                kanrihinState.unconfirmedNos = (data.items || []).filter(i => !i.confirmed).map(i => i.management_no);
                kanrihinSubtabBtn?.classList.toggle("orbit-kanrihin-alert", kanrihinState.unconfirmedNos.length > 0);
            })
            .catch(err => console.error("kanrihin_items load error:", err));
    }

    kanrihinTable?.addEventListener("click", (e) => {
        if (e.target.closest("#orbit-kanrihin-hide-processed-btn")) {
            kanrihinState.hideProcessed = !kanrihinState.hideProcessed;
            try { localStorage.setItem("orbitKanrihinHideProcessed", kanrihinState.hideProcessed ? "1" : "0"); } catch { /* ignore */ }
            renderKanrihinTable(kanrihinState.lastData.header, kanrihinState.lastData.items);
            return;
        }

        const processedBtn = e.target.closest(".orbit-kanrihin-processed-btn");
        if (processedBtn) {
            const managementNo = processedBtn.dataset.managementNo;
            if (!managementNo) return;
            const next = processedBtn.dataset.processed !== "1";
            if (!next && !confirm("未処理に戻すと、保管在庫が残っている扱いになり「管理品から出荷」の候補に戻ります。よろしいですか？")) return;
            processedBtn.disabled = true;
            fetch("/orbit/kanrihin_processed", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ management_no: managementNo, processed: next }),
            })
                .then(res => res.json())
                .then(data => {
                    if (data.status === "success") loadKanrihinData();
                    else { window.showToast?.(data.message || "更新に失敗しました", "error"); processedBtn.disabled = false; }
                })
                .catch(err => {
                    console.error("kanrihin_processed error:", err);
                    window.showToast?.("更新に失敗しました", "error");
                    processedBtn.disabled = false;
                });
            return;
        }

        const bulkBtn = e.target.closest("#orbit-kanrihin-confirm-all-btn");
        if (bulkBtn) {
            if (!kanrihinState.unconfirmedNos.length) {
                window.showToast?.("未確認の行がありません", "error");
                return;
            }
            bulkBtn.disabled = true;
            fetch("/orbit/kanrihin_confirm", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ management_nos: kanrihinState.unconfirmedNos }),
            })
                .then(res => res.json())
                .then(data => {
                    if (data.status === "success") loadKanrihinData();
                    else window.showToast?.(data.message || "確認に失敗しました", "error");
                })
                .catch(err => {
                    console.error("kanrihin_confirm (bulk) error:", err);
                    window.showToast?.("確認に失敗しました", "error");
                })
                .finally(() => { bulkBtn.disabled = false; });
            return;
        }

        const btn = e.target.closest(".orbit-kanrihin-confirm-btn");
        if (btn) {
            const managementNo = btn.dataset.managementNo;
            if (!managementNo) return;
            const isConfirmed = btn.dataset.confirmed === "1";
            btn.disabled = true;
            fetch("/orbit/kanrihin_confirm", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(
                    isConfirmed
                        ? { management_no: managementNo, confirmed: false }
                        : { management_nos: [managementNo] }
                ),
            })
                .then(res => res.json())
                .then(data => {
                    if (data.status === "success") loadKanrihinData();
                    else { window.showToast?.(data.message || "更新に失敗しました", "error"); btn.disabled = false; }
                })
                .catch(err => {
                    console.error("kanrihin_confirm error:", err);
                    window.showToast?.("更新に失敗しました", "error");
                    btn.disabled = false;
                });
        }
    });

    // JAN不明品などにN番を手動リンク。保存後はシート全体を読み直さず、その行の仕入情報欄
    // だけをレスポンスの内容で書き換える（軽い）。
    kanrihinTable?.addEventListener("focusout", (e) => {
        const input = e.target.closest(".orbit-kanrihin-serial-input");
        if (!input) return;

        const managementNo = input.dataset.managementNo;
        if (!managementNo) return;
        const raw = input.value.trim();

        input.disabled = true;
        fetch("/orbit/kanrihin_link", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ management_no: managementNo, agent_serial_no: raw || null }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success") {
                    window.showToast?.(data.message || "保存に失敗しました", "error");
                    return;
                }
                const infoCell = input.closest("td")?.nextElementSibling;
                if (infoCell) {
                    infoCell.innerHTML = kanrihinOrderInfoHtml({
                        linked_agent_serial_no: raw ? Number(raw) : null,
                        linked_order_info: data.order_info,
                    });
                }
                const cached = kanrihinState.lastData.items.find(i => i.management_no === managementNo);
                if (cached) {
                    cached.linked_agent_serial_no = raw ? Number(raw) : null;
                    cached.linked_order_info = data.order_info;
                }
                // N番を入れたらサーバ側で自動的に確認済になる → 画面の確認ボタン・未確認警告も合わせる
                // （N番を消しても確認済は戻さない）
                if (raw) {
                    if (cached) cached.confirmed = true;
                    const tr = input.closest("tr");
                    tr?.classList.remove("orbit-row-kanrihin-unconfirmed");
                    const confirmBtn = tr?.querySelector(".orbit-kanrihin-confirm-btn");
                    if (confirmBtn) {
                        confirmBtn.dataset.confirmed = "1";
                        confirmBtn.classList.remove("btn-blue");
                        confirmBtn.textContent = "確認済み";
                    }
                    kanrihinState.unconfirmedNos = kanrihinState.unconfirmedNos.filter(n => n !== managementNo);
                    kanrihinSubtabBtn?.classList.toggle("orbit-kanrihin-alert", kanrihinState.unconfirmedNos.length > 0);
                }
            })
            .catch(err => {
                console.error("kanrihin_link error:", err);
                window.showToast?.("保存に失敗しました", "error");
            })
            .finally(() => { input.disabled = false; });
    });

    fetch("/orbit/kanrihin_settings")
        .then(res => res.json())
        .then(data => {
            if (data.status !== "success") return;
            if (kanrihinSheetNameInput) kanrihinSheetNameInput.value = data.sheet_name || "";
        })
        .catch(err => console.error("kanrihin_settings load error:", err));

    kanrihinSettingsSaveBtn?.addEventListener("click", () => {
        fetch("/orbit/kanrihin_settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ sheet_name: kanrihinSheetNameInput?.value || "" }),
        })
            .then(res => res.json())
            .then(data => {
                window.showToast?.(
                    data.status === "success" ? "設定を保存しました" : (data.message || "保存に失敗しました"),
                    data.status === "success" ? "success" : "error",
                );
                if (data.status === "success") loadKanrihinData();
            })
            .catch(err => {
                console.error("kanrihin_settings save error:", err);
                window.showToast?.("保存に失敗しました", "error");
            });
    });

    loadKanrihinData();

    // --- ▼ SECTION 04-2: 管理シート（書き出し先スプレッドシートURL・タブ名は設定必須）への書き出し（手動コピペの置き換え） ▼ ---
    const rawSheetUrlInput = document.getElementById("orbit-raw-sheet-url");
    const rawSheetNameInput = document.getElementById("orbit-raw-sheet-name");
    const rawMirrorUrlInput = document.getElementById("orbit-raw-mirror-url");
    const rawMirrorNameInput = document.getElementById("orbit-raw-mirror-name");
    const rawSheetSettingsSaveBtn = document.getElementById("orbit-raw-sheet-settings-save-btn");
    const rawPushBtn = document.getElementById("orbit-raw-push-btn");
    const rawPushStatus = document.getElementById("orbit-raw-push-status");

    fetch("/orbit/raw_sheet_settings")
        .then(res => res.json())
        .then(data => {
            if (data.status !== "success") return;
            if (rawSheetUrlInput) rawSheetUrlInput.value = data.spreadsheet_url || "";
            if (rawSheetNameInput) rawSheetNameInput.value = data.sheet_name || "";
            if (rawMirrorUrlInput) rawMirrorUrlInput.value = data.mirror_spreadsheet_url || "";
            if (rawMirrorNameInput) rawMirrorNameInput.value = data.mirror_sheet_name || "";
        })
        .catch(err => console.error("raw_sheet_settings load error:", err));

    rawSheetSettingsSaveBtn?.addEventListener("click", () => {
        if (!(rawSheetUrlInput?.value || "").trim()) {
            window.showToast?.("書き出し先スプレッドシートのURLを入力してください", "error");
            return;
        }
        if (!(rawSheetNameInput?.value || "").trim()) {
            window.showToast?.("書き込み先のタブ名を入力してください", "error");
            return;
        }
        const mirrorUrl = (rawMirrorUrlInput?.value || "").trim();
        const mirrorName = (rawMirrorNameInput?.value || "").trim();
        if (!!mirrorUrl !== !!mirrorName) {
            window.showToast?.("ミラー先はURLとタブ名の両方を入力してください（不要なら両方空に）", "error");
            return;
        }
        fetch("/orbit/raw_sheet_settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                spreadsheet_url: rawSheetUrlInput?.value || "",
                sheet_name: rawSheetNameInput?.value || "",
                mirror_spreadsheet_url: mirrorUrl,
                mirror_sheet_name: mirrorName,
            }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    window.showToast?.("設定を保存しました", "success");
                } else {
                    window.showToast?.(data.message || "保存に失敗しました", "error");
                }
            })
            .catch(err => {
                console.error("raw_sheet_settings save error:", err);
                window.showToast?.("保存に失敗しました", "error");
            });
    });

    rawPushBtn?.addEventListener("click", () => {
        if (rawPushStatus) rawPushStatus.textContent = "書き込み中...";
        rawPushBtn.disabled = true;

        fetch("/orbit/raw_sheet_push", { method: "POST" })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    let msg = `${data.sheet_name}: 更新 ${data.updated}件 / 追加 ${data.appended}件`;
                    if (data.skipped_notified) msg += ` / 通知済スキップ ${data.skipped_notified}件`;
                    if (data.skipped_no_serial) msg += ` / N番なしスキップ ${data.skipped_no_serial}件`;
                    if (data.mirror_error) msg += ` ／ ミラー失敗: ${data.mirror_error}`;
                    else if (data.mirror_sheet_name) msg += ` ／ ミラー(${data.mirror_sheet_name}) ${data.mirrored_rows}行`;
                    if (rawPushStatus) rawPushStatus.textContent = msg;
                } else {
                    if (rawPushStatus) rawPushStatus.textContent = data.message || "書き込みに失敗しました";
                }
            })
            .catch(err => {
                console.error("raw_sheet_push error:", err);
                if (rawPushStatus) rawPushStatus.textContent = "書き込みに失敗しました";
            })
            .finally(() => { rawPushBtn.disabled = false; });
    });

    // --- ▼ SECTION 05: クレジットカードマスタ（仕入れ利用カードの選択肢＋締め日/支払日） ▼ ---
    const ccTbody = document.getElementById("orbit-credit-cards-table")?.querySelector("tbody");
    const ccNewName = document.getElementById("orbit-cc-new-name");
    const ccNewClosing = document.getElementById("orbit-cc-new-closing");
    const ccNewPayment = document.getElementById("orbit-cc-new-payment");
    const ccAddBtn = document.getElementById("orbit-cc-add-btn");
    let creditCardsCache = [];

    function applyCreditCardOptions() {
        // 参照は保ったまま中身だけ入れ替える（DISPATCH_COLUMNS の利用クレカ列がこの配列を掴んでいる）
        CREDIT_CARD_OPTIONS.length = 0;
        CREDIT_CARD_OPTIONS.push("-", ...creditCardsCache.map(c => c.card_name).filter(Boolean));
    }

    function renderCreditCardsTable() {
        if (!ccTbody) return;
        if (!creditCardsCache.length) {
            ccTbody.innerHTML = `<tr><td colspan="4" style="color:#888;">カード未登録です。上のフォームから追加してください。</td></tr>`;
            return;
        }
        ccTbody.innerHTML = creditCardsCache.map(c => `
            <tr data-id="${c.id}">
                <td><input type="text" class="orbit-cc-edit file-input-text" data-field="card_name" value="${orbitEscapeHtml(c.card_name || "")}" style="width:200px;"></td>
                <td><input type="text" class="orbit-cc-edit file-input-text" data-field="closing_day" list="orbit-dl-cc-closing" value="${orbitEscapeHtml(c.closing_day || "")}" style="width:150px;"></td>
                <td><input type="text" class="orbit-cc-edit file-input-text" data-field="payment_day" list="orbit-dl-cc-payment" value="${orbitEscapeHtml(c.payment_day || "")}" style="width:170px;"></td>
                <td><button type="button" class="orbit-cc-delete-btn btn-red" data-id="${c.id}">削除</button></td>
            </tr>`).join("");
    }

    function loadCreditCards() {
        return fetch("/orbit/credit_cards")
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success") return;
                creditCardsCache = data.cards || [];
                applyCreditCardOptions();
                renderCreditCardsTable();
                if (dispatchTbody) renderDispatchTable();
                // クレカ別の支払い予定（orbit_card_payments.js）に締め日・支払日の変更を知らせる
                document.dispatchEvent(new CustomEvent("orbit:credit-cards-changed"));
            })
            .catch(err => console.error("credit_cards load error:", err));
    }

    ccAddBtn?.addEventListener("click", () => {
        const name = (ccNewName?.value || "").trim();
        if (!name) { window.showToast?.("カード名を入力してください", "error"); return; }
        fetch("/orbit/credit_cards/insert", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                card_name: name,
                closing_day: ccNewClosing?.value || "",
                payment_day: ccNewPayment?.value || "",
            }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    if (ccNewName) ccNewName.value = "";
                    if (ccNewClosing) ccNewClosing.value = "";
                    if (ccNewPayment) ccNewPayment.value = "";
                    loadCreditCards();
                } else {
                    window.showToast?.(data.message || "追加に失敗しました", "error");
                }
            })
            .catch(err => { console.error("credit_cards insert error:", err); window.showToast?.("追加に失敗しました", "error"); });
    });

    ccTbody?.addEventListener("focusout", (e) => {
        const input = e.target;
        if (!input.classList?.contains("orbit-cc-edit")) return;
        const tr = input.closest("tr");
        const id = tr?.dataset?.id;
        if (!id) return;
        const cardName = (tr.querySelector('[data-field="card_name"]')?.value || "").trim();
        if (!cardName) { window.showToast?.("カード名は空にできません", "error"); loadCreditCards(); return; }
        fetch("/orbit/credit_cards/update", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                id: Number(id),
                card_name: cardName,
                closing_day: (tr.querySelector('[data-field="closing_day"]')?.value || "").trim(),
                payment_day: (tr.querySelector('[data-field="payment_day"]')?.value || "").trim(),
            }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") { loadCreditCards(); }
                else { window.showToast?.(data.message || "保存に失敗しました", "error"); }
            })
            .catch(err => { console.error("credit_cards update error:", err); window.showToast?.("保存に失敗しました", "error"); });
    });

    ccTbody?.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-cc-delete-btn");
        if (!btn) return;
        if (!confirm("このカードを削除しますか？（既存の注文に入力済みのカード名はそのまま残ります）")) return;
        fetch("/orbit/credit_cards/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: Number(btn.dataset.id) }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") { loadCreditCards(); }
                else { window.showToast?.(data.message || "削除に失敗しました", "error"); }
            })
            .catch(err => { console.error("credit_cards delete error:", err); window.showToast?.("削除に失敗しました", "error"); });
    });

    // --- ▼ SECTION 06: 休日設定（発送代行会社の休業日：日本の祝日＋長期休業） ▼ ---
    const closuresTbody = document.getElementById("orbit-closures-table")?.querySelector("tbody");
    const jpHolidaysTbody = document.getElementById("orbit-jp-holidays-table")?.querySelector("tbody");
    const closureNewStart = document.getElementById("orbit-closure-new-start");
    const closureNewEnd = document.getElementById("orbit-closure-new-end");
    const closureNewLabel = document.getElementById("orbit-closure-new-label");
    const closureAddBtn = document.getElementById("orbit-closure-add-btn");

    const WEEKDAY_JP = ["日", "月", "火", "水", "木", "金", "土"];
    function weekdayJp(isoDate) {
        const d = new Date(`${isoDate}T12:00:00`);
        return isNaN(d) ? "" : `${WEEKDAY_JP[d.getDay()]}曜`;
    }

    function renderClosuresTable() {
        if (!closuresTbody) return;
        const rows = HOLIDAY_STATE.closures;
        if (!rows.length) {
            closuresTbody.innerHTML = `<tr><td colspan="4" style="color:#888;">長期休業は未登録です。夏季休暇・年末年始などがあれば上のフォームから追加してください。</td></tr>`;
            return;
        }
        closuresTbody.innerHTML = rows.map(c => `
            <tr data-id="${c.id}">
                <td>${orbitEscapeHtml(c.start_date || "")}</td>
                <td>${orbitEscapeHtml(c.end_date || "")}</td>
                <td>${orbitEscapeHtml(c.label || "")}</td>
                <td><button type="button" class="orbit-closure-delete-btn btn-red" data-id="${c.id}">削除</button></td>
            </tr>`).join("");
    }

    function renderJpHolidaysTable() {
        if (!jpHolidaysTbody) return;
        const todayKey = new Date().toISOString().slice(0, 10);
        // 直近（今日の30日前）以降だけ一覧に出す。全期間は多すぎて実用にならない。
        const cutoff = new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);
        const rows = [...HOLIDAY_STATE.jpHolidays.entries()]
            .filter(([d]) => d >= cutoff)
            .sort((a, b) => (a[0] < b[0] ? -1 : 1));
        if (!rows.length) {
            jpHolidaysTbody.innerHTML = `<tr><td colspan="3" style="color:#888;">祝日データはまだ取得されていません（起動直後は数十秒お待ちください）。</td></tr>`;
            return;
        }
        jpHolidaysTbody.innerHTML = rows.map(([d, name]) => {
            const isPast = d < todayKey;
            const style = isPast ? ' style="color:#999;"' : "";
            return `<tr${style}><td>${orbitEscapeHtml(d)}</td><td>${weekdayJp(d)}</td><td>${orbitEscapeHtml(name)}</td></tr>`;
        }).join("");
    }

    function loadHolidays() {
        return fetch("/orbit/holidays")
            .then(res => res.json())
            .then(data => {
                if (data.status !== "success") return;
                HOLIDAY_STATE.jpHolidays = new Map((data.jp_holidays || []).map(h => [h.date, h.name]));
                HOLIDAY_STATE.closures = data.closures || [];
                renderClosuresTable();
                renderJpHolidaysTable();
                // 祝日データは注文一覧より後に届くことがある。既に描画済みなら、
                // 到着予定日のグレー＋赤太字／出荷期日の「休」マークを反映するため描き直す。
                if (ordersRowsCache.length) renderOrdersTable();
                if (dispatchRowsCache.length) renderDispatchTable();
                if (procTbody && ordersRowsCache.length) {
                    renderPreservingScroll(
                        procTbody, PROCUREMENT_COLUMNS,
                        sortRowsByKey(ordersRowsCache, "agent_serial_no", "asc"),
                        { grayShipped: true },
                    );
                    markSerialDups(procTbody);
                }
            })
            .catch(err => console.error("holidays load error:", err));
    }

    closureAddBtn?.addEventListener("click", () => {
        const start = (closureNewStart?.value || "").trim();
        const end = (closureNewEnd?.value || "").trim() || start;
        if (!start) { window.showToast?.("開始日を入力してください", "error"); return; }
        fetch("/orbit/agent_closures/insert", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ start_date: start, end_date: end, label: closureNewLabel?.value || "" }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") {
                    if (closureNewStart) closureNewStart.value = "";
                    if (closureNewEnd) closureNewEnd.value = "";
                    if (closureNewLabel) closureNewLabel.value = "";
                    loadHolidays();  // 休業日リスト更新＋注文テーブルの色付けを描き直す
                } else {
                    window.showToast?.(data.message || "追加に失敗しました", "error");
                }
            })
            .catch(err => { console.error("agent_closures insert error:", err); window.showToast?.("追加に失敗しました", "error"); });
    });

    closuresTbody?.addEventListener("click", (e) => {
        const btn = e.target.closest(".orbit-closure-delete-btn");
        if (!btn) return;
        if (!confirm("この休業期間を削除しますか？")) return;
        fetch("/orbit/agent_closures/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: Number(btn.dataset.id) }),
        })
            .then(res => res.json())
            .then(data => {
                if (data.status === "success") { loadHolidays(); }
                else { window.showToast?.(data.message || "削除に失敗しました", "error"); }
            })
            .catch(err => { console.error("agent_closures delete error:", err); window.showToast?.("削除に失敗しました", "error"); });
    });

    // 祝日データと注文一覧は並行取得。どちらが先でも loadHolidays 側が届いた時点で
    // 注文テーブルを描き直すので、到着予定・出荷期日の色付けは初回表示から反映される。
    loadHolidays();
    loadOrders();
    loadBuyerHistory();
    loadSecurityNotes();
    loadCreditCards();
};

// =====================================================================
// 共通の検索・絞り込み（サブタブ共通）
// ---------------------------------------------------------------------
// 各テーブルの描画処理には手を入れず、描画済みの行（DOM）に対して表示/非表示を切り替える。
// tbody の差し替え（再読込・並び替え・1行更新）は MutationObserver で拾って掛け直すので、
// どのサブタブ・どの描画経路でも同じ条件が効き続ける。
//   - 検索語: 行の表示テキスト＋入力欄の値に部分一致（全角半角・大小文字は区別しない）。スペース区切りはAND。
//   - マーケット: 行内の order-id の先頭桁で判定（getOrderMarketColorClass と同じ基準）。
//     order-id を1件も含まないテーブル（クレカ・休日など）にはマーケット条件を掛けない。
//   - セラーメモONのみ: N番セルの赤字目印（orbit-serial-memo-flag）か、展開行のセラーメモONボタンで判定。
//     N番もセラーメモ欄も無いテーブル（クレカ・休日など）には掛けない。
//   - 発注管理のアコーディオンは 主行＋展開行 をひとまとまりとして判定する。
// =====================================================================
(function setupOrbitSearch() {
    const input = document.getElementById("orbit-search-input");
    const marketSel = document.getElementById("orbit-search-market");
    const clearBtn = document.getElementById("orbit-search-clear-btn");
    const memoOnChk = document.getElementById("orbit-search-memo-on");
    const countEl = document.getElementById("orbit-search-count");
    const page = document.querySelector(".orbit-page");
    if (!input || !marketSel || !page) return;

    const ORDER_ID_RE = /\b(\d)\d{2}-\d{7}-\d{7}\b/;

    function norm(s) {
        return String(s || "").normalize("NFKC").toLowerCase();
    }

    function marketOfDigit(d) {
        if (d === "1") return "US";
        if (d === "7") return "CA";
        if (d === "2" || d === "5") return "AU";
        return "OTHER";
    }

    // 1テーブル分の行を「判定単位」にまとめる（展開行は直前の主行にぶら下げる）。
    // 読み込み中・空表示などの状態行は対象外（常に表示）。
    function groupRows(tbody) {
        const groups = [];
        for (const tr of tbody.rows) {
            if (tr.classList.contains("orbit-state-row")) continue;
            if (tr.classList.contains("orbit-acc-detail") && groups.length) {
                groups[groups.length - 1].push(tr);
            } else {
                groups.push([tr]);
            }
        }
        return groups;
    }

    function groupText(group) {
        let text = "";
        for (const tr of group) {
            // セル同士がくっついて別の値に見えないよう、セル単位で区切って連結する
            for (const td of tr.cells) text += " " + td.textContent;
            tr.querySelectorAll("input, select, textarea").forEach(el => {
                if (el.type === "checkbox" || el.type === "button") return;
                text += " " + el.value;
            });
        }
        return text;
    }

    const MEMO_ON_SEL = ".orbit-serial-memo-flag, .orbit-seller-memo-flag-btn.is-on";
    const MEMO_INFO_SEL = ".orbit-serial-cell, .orbit-seller-memo-flag-btn";

    function filterActive() {
        return !!(input.value.trim() || marketSel.value || memoOnChk?.checked);
    }

    let scheduled = false;
    function apply() {
        scheduled = false;
        const terms = norm(input.value).split(/\s+/).filter(Boolean);
        const market = marketSel.value;
        const memoOnly = !!memoOnChk?.checked;
        const active = terms.length > 0 || market !== "" || memoOnly;
        const activePane = page.querySelector(".st-subtab-pane.active");
        let shown = 0, total = 0;

        page.querySelectorAll(".st-subtab-pane table > tbody").forEach(tbody => {
            const groups = groupRows(tbody).map(g => {
                const raw = groupText(g);
                const m = raw.match(ORDER_ID_RE);
                return {
                    rows: g, text: norm(raw), market: m ? marketOfDigit(m[1]) : null,
                    memoOn: g.some(tr => tr.querySelector(MEMO_ON_SEL)),
                };
            });
            const hasOrderIds = groups.some(g => g.market);
            const hasMemoInfo = !!tbody.querySelector(MEMO_INFO_SEL);
            const inActivePane = activePane && activePane.contains(tbody);
            for (const g of groups) {
                let ok = true;
                if (active) {
                    ok = terms.every(t => g.text.includes(t));
                    if (ok && market && hasOrderIds) ok = g.market === market;
                    if (ok && memoOnly && hasMemoInfo) ok = g.memoOn;
                }
                g.rows.forEach(tr => tr.classList.toggle("orbit-search-hidden", !ok));
                if (inActivePane) {
                    total++;
                    if (ok) shown++;
                }
            }
        });

        if (countEl) countEl.textContent = active ? `${shown} / ${total} 件` : "";
    }

    function schedule() {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(apply);
    }

    input.addEventListener("input", schedule);
    marketSel.addEventListener("change", schedule);
    memoOnChk?.addEventListener("change", schedule);
    input.addEventListener("keydown", (e) => {
        if (e.key === "Escape") { input.value = ""; schedule(); }
    });
    clearBtn?.addEventListener("click", () => {
        input.value = "";
        marketSel.value = "";
        if (memoOnChk) memoOnChk.checked = false;
        schedule();
        input.focus();
    });
    // サブタブ切替で件数表示を切り替える（main.js 側の active 付け替えの後に数える）
    page.querySelectorAll(".st-subtab-btn").forEach(btn => btn.addEventListener("click", schedule));

    // 行の差し替え（再読込・並び替え・1行更新）に追従する。自分が付けるのは class だけなので
    // childList 監視ならループしない。
    const observer = new MutationObserver(() => {
        if (filterActive()) schedule();
    });
    page.querySelectorAll(".st-subtab-pane table > tbody").forEach(tbody => {
        observer.observe(tbody, { childList: true });
    });
})();
