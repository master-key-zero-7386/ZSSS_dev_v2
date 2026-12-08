# ==========================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ----------------------------------------------------------
# ファイル名: amazon\routes\routes_pricing_v2.py
# 目的: pricing用統括ファイル
# ==========================================================

import os
import json
import traceback
from datetime import datetime
from datetime import datetime, timedelta
from flask import Blueprint, request, jsonify, session
from amazon.core.fx_rate import get_exchange_rate

from amazon.adapters.amazon_adapter import AmazonAdapter
from amazon.adapters.pricing_adapter_home import PricingAdapterHome
from amazon.adapters.pricing_adapter_region import PricingAdapterRegion

from amazon.adapters.pricing_normalized_adapter import NormalizedPricingAdapter
from amazon.adapters.pricing_batch import fetch_item_offers_batch, BATCH_MAX as PRICING_BATCH_MAX
from amazon.adapters.listed_items_update_adapter import ListedItemsUpdate
from amazon.db import get_conn
from amazon.adapters.pricing_rules_adapter import PricingRulesAdapter
from amazon.core.price_calculator import (calculate_listing_price, calculate_shipping_result, get_shipping_rate, get_shipping_config, get_pricing_master_rule)
from amazon.core.pricing_strategy import decide_listing_price
from amazon.shipping_calc import get_ems_limits, find_size_limit_hits, get_ship_ratio_limit, calc_ship_ratio
from amazon.core.category_fee import (apply_category_fee, get_category_fee_settings, save_category_fee_settings,
                                      simulate_category_fee, to_setting_basis, get_category_fee_history)
from amazon.adapters.orbit_category_fee import get_category_fee_rates_recent_and_all
from amazon.services.buybox_stats_service import get_buybox_overview
from amazon.services.foep_service import get_foep_overview, start_foep_fetch
from amazon.core.fx_rate import get_exchange_rate
from amazon.adapters.pricing_normalized_adapter import NormalizedPricingAdapter
from amazon.adapters.listings_items import put_listings_item, patch_listings_item_price
from amazon.services.listing_submit_service import delete_listings_item
from amazon.guard.guard_429 import is_blocked 
from amazon.routes.routes_blacklist import _get_blacklist_db
from amazon.services.blacklist_service import get_word_blacklist, find_ng_word


DB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "db")
pricing_v2_bp = Blueprint("pricing_v2_bp", __name__)

# --- ▼ SECTION 01: blacklist取得（From：routes_pricing_v2.py） ▼ ---
def get_brand_blacklist(user_id, region_marketplace_id, country_code):
    db_name = _get_blacklist_db(country_code, "brand")

    conn = get_conn(db_name)
    cur = conn.cursor()

    cur.execute(
        """
        SELECT brand
        FROM blacklist_brand
        WHERE user_id = %s
        AND region_marketplace_id = %s
        """,
        (user_id, region_marketplace_id)
    )

    rows = cur.fetchall()

    conn.close()

    return [r["brand"] for r in rows]

def get_asin_blacklist(user_id, region_marketplace_id, country_code):
    db_name = _get_blacklist_db(country_code, "asin")

    conn = get_conn(db_name)
    cur = conn.cursor()

    cur.execute(
        """
        SELECT asin
        FROM blacklist_asin
        WHERE user_id = %s
        AND region_marketplace_id = %s
        """,
        (user_id, region_marketplace_id)
    )

    rows = cur.fetchall()

    conn.close()

    return [r["asin"] for r in rows]

# --- ▼ SECTION 01-B: INACTIVE時のAmazon出品取り下げ / 再出品状態の管理 ▼ ---
# listed_items.listing_status を「Amazon側に出品が生きているか」のフラグとして使う:
#   'LIVE'    … Amazonに出品が生きている（put_listings_item 成功後にセット）
#   'REMOVED' … Amazonから取り下げ済み（delete_listings_item 成功後にセット）
#   ''        … 未確定（移行前の既存データ）
# どの理由であれ listed 商品が INACTIVE 化されたら必ずここを通し、
# 'REMOVED' になるまで毎サイクル delete を再送する（1回失敗して放置＝出品が生き残る、を防ぐ）。
def _ensure_amazon_offer_removed(*, user_id, asin, country_code, region_marketplace_id=None):
    """listed 状態の出品を Amazon から取り下げ、成功したら listing_status='REMOVED' を記録する。
    既に 'REMOVED' / 未出品なら何もしない（毎サイクルの無駄打ち・429誘発を避ける）。
    delete がエラーを返したら listing_status は据え置き → 次サイクルで自動的に再試行される。"""
    listed_db = f"a_{country_code.lower()}_listed_items.db"

    if not region_marketplace_id:
        conn = get_conn("a_marketplaces.db")
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT marketplace_id
                FROM marketplaces
                WHERE user_id = %s AND UPPER(country_code) = UPPER(%s)
                LIMIT 1
            """, (user_id, country_code))
            mp = cur.fetchone()
        finally:
            conn.close()
        if not mp:
            return
        region_marketplace_id = mp["marketplace_id"]

    conn = get_conn(listed_db)
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT sku, status, COALESCE(listing_status, '') AS listing_status
            FROM listed_items
            WHERE user_id = %s AND asin = %s AND region_marketplace_id = %s
            LIMIT 1
        """, (user_id, asin, region_marketplace_id))
        row = cur.fetchone()
    finally:
        conn.close()

    if not row or row["status"] != "listed" or not row["sku"]:
        return
    if row["listing_status"] == "REMOVED":
        return

    try:
        resp = delete_listings_item(
            user_id=user_id,
            country_code=country_code,
            marketplace_id=region_marketplace_id,
            seller_sku=row["sku"],
        )
    except Exception as e:
        print(f"[OFFER_REMOVE][ERR] asin={asin} mp={region_marketplace_id}: {e}", flush=True)
        return

    # Amazon側に既に無い(NOT_FOUND)は「取り下げ成功」と同じ扱いにする
    errors = resp.get("errors") if isinstance(resp, dict) else None
    if errors and not all(e.get("code") == "NOT_FOUND" for e in errors):
        print(f"[OFFER_REMOVE][NG] asin={asin} mp={region_marketplace_id}: {errors}", flush=True)
        return

    conn = get_conn(listed_db)
    try:
        cur = conn.cursor()
        cur.execute("""
            UPDATE listed_items
            SET listing_status = 'REMOVED',
                updated_at = %s
            WHERE user_id = %s AND asin = %s AND region_marketplace_id = %s
        """, (datetime.utcnow().isoformat(), user_id, asin, region_marketplace_id))
        conn.commit()
    finally:
        conn.close()
    print(f"[OFFER_REMOVE][OK] asin={asin} mp={region_marketplace_id} sku={row['sku']}", flush=True)


def _mark_amazon_offer_live(*, user_id, asin, region_marketplace_id, country_code):
    """put_listings_item 成功後に listing_status='LIVE' を記録（再出品の確定）。"""
    listed_db = f"a_{country_code.lower()}_listed_items.db"
    conn = get_conn(listed_db)
    try:
        cur = conn.cursor()
        cur.execute("""
            UPDATE listed_items
            SET listing_status = 'LIVE'
            WHERE user_id = %s AND asin = %s AND region_marketplace_id = %s
        """, (user_id, asin, region_marketplace_id))
        conn.commit()
    finally:
        conn.close()

# --- ▼ SECTION 02:HOME Pricing 正規更新 ▼ ---
def update_home_pricing(*, user_id: int, asin: str, country_code: str, prefetched_raw: dict = None):
    # prefetched_raw: TTL のまとめ取り（prefetch_pricing_batch）で取得済みの getItemOffers 結果。
    #   渡されたら API は呼ばない。それ以外の処理は1件ずつ取ったときと同じ

    # === 02-01: HOME marketplace_id 確定（marketplacesマスタ基準） ===
    # ★修正: 従来はlisted_itemsをasin+user_idだけでLIMIT 1して取得していたため、
    #        複数国に出品している場合にどの行を引くか不定だった。home_marketplace_id
    #        はユーザーごとに一意（HOMEは1人1件）なので、marketplacesから直接確定させる。
    #        ※ HOME仕入元の情報はASIN単位で全リージョン共通のため、region_marketplace_id
    #          によるスコープはあえて行わない（first_loopがHOME国コードで呼ぶため）。
    db_name = f"a_{country_code.lower()}_listed_items.db"
    listed_db = db_name

    conn = get_conn("a_marketplaces.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id = %s AND home_flag = 1
            LIMIT 1
        """, (user_id,))
        home_row = cur.fetchone()
    finally:
        conn.close()

    if not home_row:
        raise RuntimeError("home marketplace not found in marketplaces")

    home_marketplace_id = home_row["marketplace_id"]

    # === 02-02: HOME Pricing raw 取得（API） ===
    base = AmazonAdapter(
        user_id=user_id,
        country_code=country_code,
        marketplace_id=home_marketplace_id,
    )
    adapter = PricingAdapterHome(parent_adapter=base)
    result = adapter.get_full_pricing_item(asin, raw=prefetched_raw)
    raw = result.get("raw")

    # ★追加: 確定でゴミASINと判断できるケースを検知
    # ★修正: NOT_FOUND(404)だけでなくInvalidInput(400 = このマーケットプレイスに
    #        存在しない/無効なASIN)も同じく恒久NG。ここで拾わないとttl_stopされず、
    #        同じ無効ASINが毎TTLサイクル無駄に再試行され続ける。
    errors = raw.get("errors") if isinstance(raw, dict) else None

    if errors and any(e.get("code") in ("NOT_FOUND", "InvalidInput") for e in errors):
        reason = "HOME_PRICE_NOT_FOUND"   # 404/400: そもそも存在しない・無効
    else:
        offers = raw.get("payload", {}).get("Offers", []) if isinstance(raw, dict) else []
        reason = "HOME_NO_OFFERS" if (not errors and len(offers) == 0) else None  # 200だが出品者0件

    if reason:
        conn = get_conn(listed_db)
        try:
            cur = conn.cursor()
            # ★修正: 従来はINACTIVE化するだけで home_price（仕入価格）を消して
            #        いなかったため、JP新品の出品者が0件になっても画面には
            #        「消えた過去の仕入価格」がそのまま残り、しかも他系統の
            #        更新で updated_at だけ進むので鮮度も誤認させていた。
            #        出品者0件＝有効な仕入価格なし、なので home_price と
            #        そこから算出される min/max/final/利益率も併せてNULL化する。
            cur.execute("""
                UPDATE listed_items
                SET information_status = 'INACTIVE',
                    inactive_reason = %s,
                    ttl_stop_status = %s,
                    home_price = NULL,
                    min_price = NULL,
                    max_price = NULL,
                    final_price = NULL,
                    profit_rate = NULL,
                    updated_at = %s
                WHERE user_id = %s
                AND asin = %s
            """, (
                reason,
                1 if reason == "HOME_PRICE_NOT_FOUND" else None,  # ★変更: 404だけ停止、200は継続監視
                datetime.utcnow().isoformat(),
                user_id,
                asin,
            ))
            conn.commit()
        finally:
            conn.close()

        return {
            "status": reason.lower(),
            "asin": asin,
            "country_code": country_code,
        }

    # ★追加: NOT_FOUND以外のエラー（429ブロック・5xx・タイムアウト等）はAPIに
    #        問い合わせできていないだけなので、ここで打ち切る。このまま下の
    #        NORMALIZEに進むと、payload無し＝offers空と区別がつかず「出品者0件」
    #        と誤判定してHOME_NO_OFFERSでINACTIVE化してしまうため。
    if errors:
        return {
            "status": "api_error",
            "asin": asin,
            "country_code": country_code,
            "errors": errors,
        }

    # === 02-03: NORMALIZE（HOME / 暫定） ===
    normalizer = NormalizedPricingAdapter(parent_adapter=adapter)
    normalized = normalizer.normalize_home_offers(raw)

    # === 02-04: 仕入条件取得 ===
    rules = _get_offer_filter_rules(user_id, "ALL")

    # === 02-05: HOME 原価確定（フィルタ＋最安） ===
    adapter_rules = PricingRulesAdapter(rules)
    result_select = adapter_rules.select_home_cost_offer(normalized)
    min_offer = result_select.get("selected") if result_select else None

    # === 02-06: listed_items 更新（HOME / SELECTED 原価） ===
    if min_offer:
        updater = ListedItemsUpdate(base_dir=DB_DIR)

        price = float(min_offer.get("price_amount") or 0)
        shipping = float(min_offer.get("shipping_amount") or 0)
        points = float(min_offer.get("points_amount") or 0)

        home_price = price + shipping

        # --- ポイント加味 ---
        if rules.get("consider_points") == 1:
            home_price -= points

        # --- 仕入価格が変わったか（変わった国の出品価格を TTL がその場で計算し直すため） ---
        # HOME の更新は ASIN 単位で全リージョン共通なので、行ごとの旧値と比べる
        conn = get_conn(listed_db)
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT DISTINCT region_marketplace_id
                FROM listed_items
                WHERE user_id = %s
                AND asin = %s
                AND region_marketplace_id IS NOT NULL
                AND (home_price IS NULL OR ABS(home_price - %s) >= 1)
            """, (user_id, asin, home_price))
            changed_region_marketplace_ids = [r["region_marketplace_id"] for r in cur.fetchall()]
        finally:
            conn.close()

        updater.update_home_from_pricing_normalized(
            listed_db=listed_db,
            user_id=user_id,
            asin=asin,
            marketplace_id=home_marketplace_id,
            normalized={
                "home_price": home_price
            },
        )

        # 出品再開
        conn = get_conn(listed_db)
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE listed_items
                SET updated_at = %s
                WHERE user_id = %s
                AND asin = %s
            """, (
                datetime.utcnow().isoformat(),
                user_id,
                asin,
            ))
            conn.commit()
        finally:
            conn.close()

    else:
        updater = ListedItemsUpdate(base_dir=DB_DIR)

        updater.update_home_from_pricing_normalized(
            listed_db=listed_db,
            user_id=user_id,
            asin=asin,
            marketplace_id=home_marketplace_id,
            normalized={
                "home_price": None
            },
        )

        # 出品停止
        # ★修正: home_priceはNoneにしていたのにinformation_statusがACTIVEのまま残り、
        #        古いstatus/価格が固まってしまっていたため、他のNG理由と同様にINACTIVE化する
        conn = get_conn(listed_db)
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE listed_items
                SET information_status = 'INACTIVE',
                    inactive_reason = 'HOME_NO_OFFERS',
                    updated_at = %s
                WHERE user_id = %s
                AND asin = %s
            """, (
                datetime.utcnow().isoformat(),
                user_id,
                asin,
            ))
            conn.commit()
        finally:
            conn.close()

        # ★追加: HOME仕入が無くなった＝REGIONの出品も止めるべき。呼び出し側
        #        （TTLループ / 最新取得）が即座に取り下げへ進めるよう明示的に返す。
        return {
            "status": "home_no_offers",
            "asin": asin,
            "country_code": country_code,
        }

    # --- ▼ TTL更新（HOME PRICING） ▼ ---
    # ★修正: 仕入価格が見つからなかった場合（min_offerが無い）はTTL日付を更新しない
    #        → 次の巡回ですぐ再チェックされるようにする
    if min_offer:
        conn = get_conn("a_pricing_cache.db") 
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE pricing_cache
                SET h_pricing_ttl_at = %s
                WHERE asin = %s
                AND home_marketplace_id = %s
            """, (
                datetime.utcnow().isoformat(),
                asin,
                home_marketplace_id
            ))
            conn.commit()
        finally:
            conn.close()
            
    return {
        "status": "ok",
        "asin": asin,
        "country_code": country_code,
        "source": result.get("source"),
        "debug": result_select,
        "offers": raw.get("payload", {}).get("Offers", []),
        # 仕入価格が変わった出品先（region_marketplace_id）。TTL はこの国の出品価格をすぐ計算し直す
        "changed_region_marketplace_ids": changed_region_marketplace_ids,
    }

# --- ▼ SECTION 03: 手動最新取得（From：listing_all.js） ▼ ---
@pricing_v2_bp.route("/run_refresh_now", methods=["POST"])
def run_refresh_now():

    data = request.get_json()

    asin = data.get("asin")
    country_code = data.get("country_code")
    user_id = session.get("user_id")

    if not asin or not country_code:
        return jsonify({
            "status": "error",
            "message": "asin/country_code required"
        }), 400

    try:

        update_home_pricing(
            user_id=user_id,
            asin=asin,
            country_code=country_code,
        )

        update_region_pricing(
            user_id=user_id,
            asin=asin,
            country_code=country_code,
        )

        return jsonify({
            "status": "ok"
        })

    except Exception as e:

        traceback.print_exc()

        return jsonify({
            "status": "error",
            "message": str(e)
        }), 500

# --- ▼ SECTION 04: 内部用 仕入条件取得（From：update_home_pricing） ▼ ---
def _get_offer_filter_rules(user_id: int, country_code: str):
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT *
            FROM offer_filter_rules
            WHERE user_id=%s AND UPPER(country_code)=UPPER(%s)
            LIMIT 1
        """, (user_id, country_code))
        row = cur.fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()

# --- ▼ SECTION 05:REGION Pricing 正規更新 ▼ ---
def update_region_pricing(*, user_id: int, asin: str, country_code: str, home_price: float = 0, force_quantity: int = None, prefetched_raw: dict = None):
    # prefetched_raw: TTL のまとめ取り（prefetch_pricing_batch）で取得済みの getItemOffers 結果。
    #   渡されたら API は呼ばない。それ以外の処理は1件ずつ取ったときと同じ

    # === 05-01: REGION marketplace_id 確定（marketplacesマスタ基準） ===
    # ★修正: 従来はlisted_itemsをasin+user_idだけでLIMIT 1して取得していたため、
    #        同一ASINを複数国に出品している場合にどの国の行か特定できなかった。
    #        marketplacesはuser_id+country_codeで一意なので、ここから確定させる。
    db_name = f"a_{country_code.lower()}_listed_items.db"
    listed_db = db_name
    conn = get_conn("a_marketplaces.db")

    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id = %s
              AND UPPER(country_code) = UPPER(%s)
            LIMIT 1
        """, (user_id, country_code))
        row = cur.fetchone()
    finally:
        conn.close()

    if not row:
        raise RuntimeError("region marketplace not found in marketplaces")

    region_marketplace_id = row["marketplace_id"]

    # === 05-02: REGION Pricing raw 取得（API） ===
    base = AmazonAdapter(
        user_id=user_id,
        country_code=country_code,
        marketplace_id=region_marketplace_id,
    )
    adapter = PricingAdapterRegion(parent_adapter=base)
    result = adapter.get_full_pricing_item(asin, raw=prefetched_raw)

    raw = result.get("raw")

    # ★追加: エラー（429ブロック・5xx・NOT_FOUND等）はAPIに問い合わせできて
    #        いないだけなので、ここで打ち切る。このまま進むとpayload無し＝
    #        競合0件と区別がつかず、region_priceを誤ってNULLで上書きし、
    #        画面の取得進捗が「未取得」に後退して見えてしまうため。
    errors = raw.get("errors") if isinstance(raw, dict) else None

    # ★修正: NOT_FOUND(404)/InvalidInput(400)はこのマーケットプレイスに
    #        存在しない/無効なASINという恒久NGなので、429・5xx等の一時的エラーと
    #        区別してttl_stopする。区別しないと同じ無効ASINが毎TTLサイクル
    #        無駄に再試行され続ける。
    if errors and any(e.get("code") in ("NOT_FOUND", "InvalidInput") for e in errors):
        conn_stop = get_conn(listed_db)
        try:
            cur_stop = conn_stop.cursor()
            cur_stop.execute("""
                UPDATE listed_items
                SET information_status = 'INACTIVE',
                    inactive_reason = 'REGION_PRICE_NOT_FOUND',
                    ttl_stop_status = '1',
                    updated_at = %s
                WHERE user_id = %s
                AND asin = %s
                AND region_marketplace_id = %s
            """, (
                datetime.utcnow().isoformat(),
                user_id,
                asin,
                region_marketplace_id,
            ))
            conn_stop.commit()
        finally:
            conn_stop.close()

        # ★追加: INACTIVE化したので、出品済みなら Amazon からも取り下げる
        _ensure_amazon_offer_removed(
            user_id=user_id,
            asin=asin,
            country_code=country_code,
            region_marketplace_id=region_marketplace_id,
        )

        return {
            "status": "region_price_not_found",
            "asin": asin,
            "country_code": country_code,
            "errors": errors,
        }

    if errors:
        return {
            "status": "api_error",
            "asin": asin,
            "country_code": country_code,
            "errors": errors,
        }

    # === 05-03: NORMALIZE（REGION） ===
    normalizer = NormalizedPricingAdapter(parent_adapter=adapter)
    normalized = normalizer.normalize_region_offers(raw)

    # === 05-04: REGION 競合価格選択 ===
    rules = get_pricing_master_rule(user_id=user_id, country_code=country_code)

    # --- 自分ID取得（ここ追加） ---
    conn_acc = get_conn("a_account_master.db")
    cur_acc = conn_acc.cursor()

    cur_acc.execute("""
        SELECT account_seller_id
        FROM account_master
        WHERE user_id = %s
        AND UPPER(country_code) = UPPER(%s)
        LIMIT 1
    """, (user_id, country_code))

    acc = cur_acc.fetchone()
    conn_acc.close()

    my_seller_id = acc["account_seller_id"] if acc else None

    # --- rulesへ渡す ---
    rules["my_seller_id"] = my_seller_id    
    
    adapter_rules = PricingRulesAdapter(rules)
    result_select = adapter_rules.select_region_price_offer(normalized)
    selected = result_select.get("selected") if result_select else None
    region_price = selected.get("price_amount") if selected else None

    # === 05-05: listed_items 更新（REGION競合価格） ===
    updater = ListedItemsUpdate(base_dir=DB_DIR)

    region_shipping_amount = (
        float(selected.get("shipping_amount") or 0)
        if selected else None
    ) 

    updater.update_region_from_pricing_normalized(
        listed_db=listed_db,
        user_id=user_id,
        asin=asin,
        region_marketplace_id=region_marketplace_id,
        normalized={
            "region_price": region_price,
            "region_shipping_amount": region_shipping_amount, 
        },
    )

    price_result = update_listing_price(
        user_id=user_id,
        asin=asin,
        country_code=country_code,
        force_quantity=force_quantity,
    )

    # --- ▼ TTL更新（REGION PRICING） ▼ ---
    # ★修正: NO_CATALOG（HOME側の寸法・重量が未取得）だった場合は
    #        TTL日付を更新しない → 次の巡回（数秒後）ですぐ再チェックされるようにする
    is_no_catalog = isinstance(price_result, dict) and price_result.get("status") == "no_catalog_skip"

    if not is_no_catalog:
        conn = get_conn("a_pricing_cache.db") 

        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE pricing_cache
                SET r_pricing_ttl_at = %s
                WHERE asin = %s
                AND region_marketplace_id = %s
            """, (
                datetime.utcnow().isoformat(),
                asin,
                region_marketplace_id
            ))
            conn.commit()
        finally:
            conn.close()

    return {
        "status": "ok",
        "asin": asin,
        "country_code": country_code,
        "source": result.get("source"),
        "debug": result_select,
        "offers": raw.get("payload", {}).get("Offers", []),
        "submitted": bool(isinstance(price_result, dict) and price_result.get("submitted")),
        "final_price": price_result.get("final_price") if isinstance(price_result, dict) else None,
    }

# --- ▼ SECTION 05-2: TTL 用 まとめ取り（getItemOffersBatch・最大20件） ▼ ---
def prefetch_pricing_batch(*, user_id: int, country_code: str, scope: str, asins) -> dict:
    """TTL の値段の定期更新用。asins（最大20件）を1リクエストで取り、{ASIN: raw} を返す。
    raw は update_home_pricing / update_region_pricing の prefetched_raw にそのまま渡す。
    marketplace の決め方は update_*_pricing と同じ（HOME＝home_flag の行、REGION＝その国の行）。
    scope: "home" / "region" """
    conn = get_conn("a_marketplaces.db")
    try:
        cur = conn.cursor()
        if scope == "home":
            cur.execute("""
                SELECT marketplace_id FROM marketplaces
                WHERE user_id = %s AND home_flag = 1
                LIMIT 1
            """, (user_id,))
        else:
            cur.execute("""
                SELECT marketplace_id FROM marketplaces
                WHERE user_id = %s AND UPPER(country_code) = UPPER(%s)
                LIMIT 1
            """, (user_id, country_code))
        row = cur.fetchone()
    finally:
        conn.close()

    if not row:
        raise RuntimeError(f"{scope} marketplace not found in marketplaces")

    marketplace_id = row["marketplace_id"]
    base = AmazonAdapter(
        user_id=user_id,
        country_code=country_code,
        marketplace_id=marketplace_id,
    )
    return fetch_item_offers_batch(base, asins, marketplace_id)

# --- ▼ SECTION 06 : 販売条件取得（UI用API） ▼ ---
@pricing_v2_bp.route("/pricing/get_pricing_master_rules", methods=["GET"]) 
def get_pricing_master_rules():

    user_id = request.args.get("user_id")
    country_code = request.args.get("country_code")

    data = get_pricing_master_rule(user_id=int(user_id), country_code=country_code)     

    return jsonify({
        "status": "success",
        "data": data
    })

# --- ▼ SECTION 07 : 販売条件更新（UI用API） ▼ ---
@pricing_v2_bp.route("/pricing/update_pricing_master_rules", methods=["POST"])
def update_pricing_master_rules():

    body = request.get_json(force=True) or {}

    user_id = body.get("user_id")
    country_code = body.get("country_code").upper() 

    conn = get_conn("a_pricing_settings.db")
    cur = conn.cursor()

    # --- ▼ レコードが無ければインサート ▼ ---
    now_utc = datetime.utcnow().isoformat() 

    cur.execute("""
        INSERT INTO pricing_master_rules (user_id, country_code, created_at, updated_at)
        SELECT %s, %s, %s, %s
        WHERE NOT EXISTS (
            SELECT 1 FROM pricing_master_rules
            WHERE user_id = %s 
            AND UPPER(country_code)=UPPER(%s)
        )
    """, (user_id, country_code, now_utc, now_utc, user_id, country_code))

    now_utc = datetime.utcnow().isoformat()   

    cur.execute("""
    UPDATE pricing_master_rules
        SET
            pricing_competitor_min_rating_percent = %s,
            pricing_competitor_min_rating_count = %s,
            max_competitor_price_ratio = %s,
            max_listing_price_limit = %s,
            discount_rate = %s,
            min_profit_rate = %s,
            max_profit_rate = %s,
            amazon_fee_rate = %s,
            gst_rate = %s,
            customs_duty_rate = %s,
            oversea_remittance_fee_rate = %s,
            fuel_surcharge_rate = %s,
            shipping_outsource_cost = %s,
            extra_cost = %s,

            default_handling_time = %s,
            updated_at = %s
        WHERE user_id = %s
        AND UPPER(country_code)=UPPER(%s)
    """, (
        body.get("pricing_competitor_min_rating_percent"),
        body.get("pricing_competitor_min_rating_count"),
        body.get("max_competitor_price_ratio"),
        body.get("max_listing_price_limit"),
        body.get("discount_rate"),
        body.get("min_profit_rate"),
        body.get("max_profit_rate"),
        body.get("amazon_fee_rate"),
        body.get("gst_rate"),
        body.get("customs_duty_rate"),
        body.get("oversea_remittance_fee_rate"),
        body.get("fuel_surcharge_rate"),
        body.get("shipping_outsource_cost"),        
        body.get("extra_cost"),
        body.get("default_handling_time"),
        now_utc,
        user_id,
        country_code
    ))
    conn.commit()
    conn.close()

    data = get_pricing_master_rule(user_id=user_id, country_code=country_code) 

    return jsonify({
        "status": "success",
        "data": data
    })

# --- ▼ SECTION 07-2 : カテゴリ別手数料率（UI用API。値段の計算への適用は update_listing_price） ▼ ---
def _region_marketplace_id(country_code):
    conn = get_conn("a_marketplaces_master.db")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT marketplace_id FROM marketplaces_master WHERE UPPER(country_code) = UPPER(%s) LIMIT 1",
            (country_code,),
        )
        row = cur.fetchone()
    finally:
        conn.close()
    return row["marketplace_id"] if row else None


@pricing_v2_bp.route("/pricing/category_fee", methods=["GET"])
def get_category_fee():
    user_id = session.get("user_id")
    country_code = (request.args.get("country_code") or "").upper()
    if not user_id or not country_code or country_code == "ALL":
        return jsonify({"status": "error", "message": "国を選んでください"}), 400
    data = get_category_fee_settings(int(user_id), country_code, seed=True)
    _add_category_fee_extras(data, int(user_id), country_code)
    return jsonify({"status": "success", "data": data})


# 決済の実績（商品タイプごとの実際の手数料率）。表の数字を書き換えても元の値がわかるように横に出す。
# Amazon の手数料率は変わるので、直近 CATEGORY_FEE_RECENT_DAYS 日の決済だけで集計する。
# その期間に決済が無い商品タイプは全期間の値で、stale=True（画面で「古い」と出す）。
# 画面に出す率は Amazon の手数料表と同じ基準に直す（category_fee.to_setting_basis。AU は裏で ÷1.21）。
# 実際に引かれた率は raw_rate（マウスを乗せたときだけ出す）。last_rate は最後に決済された注文の率。
# 分析タブ「手数料率」は全期間・実際に引かれた率のまま（get_category_fee_rates）
CATEGORY_FEE_RECENT_DAYS = 90


def _category_fee_actuals(user_id, country_code):
    since = (datetime.utcnow() - timedelta(days=CATEGORY_FEE_RECENT_DAYS)).strftime("%Y-%m-%d")
    try:
        recent, all_time = get_category_fee_rates_recent_and_all(user_id, since)
    except Exception as e:
        print(f"[pricing/category_fee] actuals skipped: {e}")
        return {}
    conv = lambda v: to_setting_basis(country_code, v)
    out = {}
    for stale, res in ((True, all_time), (False, recent)):  # 直近の値で上書き
        for r in res["rows"]:
            if r["market"] != country_code:
                continue
            out[r["product_type"]] = {
                "rate": conv(r["median"]), "min": conv(r["min"]), "max": conv(r["max"]), "count": r["count"],
                "raw_rate": r["median"],
                "last_rate": conv(r.get("last_rate")), "last_date": r["last_date"], "stale": stale,
            }
    return out


# 画面用の付け足し：決済の実績と、今の基本設定（Amazon Fee・Min Profit Margin）
def _add_category_fee_extras(data, user_id, country_code, actuals=None):
    data["actuals"] = actuals if actuals is not None else _category_fee_actuals(user_id, country_code)
    try:
        base_rules = get_pricing_master_rule(user_id=user_id, country_code=country_code) or {}
    except Exception as e:
        print(f"[pricing/category_fee] base rules skipped: {e}")
        base_rules = {}
    data["base_fee_rate"] = base_rules.get("amazon_fee_rate")
    data["base_min_profit_rate"] = base_rules.get("min_profit_rate")
    data["recent_days"] = CATEGORY_FEE_RECENT_DAYS


@pricing_v2_bp.route("/pricing/category_fee", methods=["POST"])
def update_category_fee():
    user_id = session.get("user_id")
    body = request.get_json(force=True) or {}
    country_code = (body.get("country_code") or "").upper()
    if not user_id or not country_code or country_code == "ALL":
        return jsonify({"status": "error", "message": "国を選んでください"}), 400
    actuals = _category_fee_actuals(int(user_id), country_code)
    data = save_category_fee_settings(
        int(user_id), country_code, body.get("rows") or [],
        gap_threshold=body.get("gap_threshold"),
        actuals={pt: {"rate": a["rate"], "count": a["count"]} for pt, a in actuals.items()},
    )
    _add_category_fee_extras(data, int(user_id), country_code, actuals)
    return jsonify({"status": "success", "data": data})


# 採用履歴（新しい順。見るだけ）
@pricing_v2_bp.route("/pricing/category_fee/history", methods=["GET"])
def get_category_fee_history_route():
    user_id = session.get("user_id")
    country_code = (request.args.get("country_code") or "").upper()
    if not user_id or not country_code or country_code == "ALL":
        return jsonify({"status": "error", "message": "国を選んでください"}), 400
    return jsonify({"status": "success", "data": {"rows": get_category_fee_history(int(user_id), country_code)}})


# 試算：表の行を使ったら対象の出品が何件で、最低価格が何%変わるか（適用の有無に関係なく全部の行。値段も DB も変えない）
@pricing_v2_bp.route("/pricing/category_fee/simulate", methods=["POST"])
def simulate_category_fee_route():
    user_id = session.get("user_id")
    body = request.get_json(force=True) or {}
    country_code = (body.get("country_code") or "").upper()
    if not user_id or not country_code or country_code == "ALL":
        return jsonify({"status": "error", "message": "国を選んでください"}), 400
    marketplace_id = _region_marketplace_id(country_code)
    if not marketplace_id:
        return jsonify({"status": "error", "message": "マーケットプレイスが見つかりません"}), 400
    base_rules = get_pricing_master_rule(user_id=int(user_id), country_code=country_code)
    data = simulate_category_fee(int(user_id), country_code, marketplace_id, body.get("rows") or [], base_rules)
    data["base_fee_rate"] = base_rules.get("amazon_fee_rate")
    data["base_min_profit_rate"] = base_rules.get("min_profit_rate")
    return jsonify({"status": "success", "data": data})

# --- ▼ SECTION 07-3 : カート取得状況（UI用API。今の数字はその場で集計、推移は1日1回の記録） ▼ ---
@pricing_v2_bp.route("/pricing/buybox_stats", methods=["GET"])
def get_buybox_stats():
    user_id = session.get("user_id")
    country_code = (request.args.get("country_code") or "").upper()
    if not user_id or not country_code or country_code == "ALL":
        return jsonify({"status": "error", "message": "国を選んでください"}), 400
    marketplace_id = _region_marketplace_id(country_code)
    if not marketplace_id:
        return jsonify({"status": "error", "message": "マーケットプレイスが見つかりません"}), 400
    try:
        data = get_buybox_overview(int(user_id), country_code, marketplace_id,
                                   base_date=(request.args.get("base_date") or "").strip() or None)
    except Exception:
        traceback.print_exc()
        return jsonify({"status": "error", "message": "カート取得状況の集計でエラーが発生しました"}), 500
    return jsonify({"status": "success", "data": data})

# --- ▼ SECTION 07-3b : カートを取れる価格（FOEP）― 取得はボタンで裏のスレッド、画面は保存済みの結果を分類して出す ▼ ---
@pricing_v2_bp.route("/pricing/foep", methods=["GET"])
def get_foep():
    user_id = session.get("user_id")
    country_code = (request.args.get("country_code") or "").upper()
    if not user_id or not country_code or country_code == "ALL":
        return jsonify({"status": "error", "message": "国を選んでください"}), 400
    marketplace_id = _region_marketplace_id(country_code)
    if not marketplace_id:
        return jsonify({"status": "error", "message": "マーケットプレイスが見つかりません"}), 400
    try:
        data = get_foep_overview(int(user_id), marketplace_id)
    except Exception:
        traceback.print_exc()
        return jsonify({"status": "error", "message": "カート価格の集計でエラーが発生しました"}), 500
    return jsonify({"status": "success", "data": data})


@pricing_v2_bp.route("/pricing/foep/start", methods=["POST"])
def post_foep_start():
    from flask import current_app
    user_id = session.get("user_id")
    body = request.get_json(silent=True) or {}
    country_code = (body.get("country_code") or "").upper()
    if not user_id or not country_code or country_code == "ALL":
        return jsonify({"status": "error", "message": "国を選んでください"}), 400
    marketplace_id = _region_marketplace_id(country_code)
    if not marketplace_id:
        return jsonify({"status": "error", "message": "マーケットプレイスが見つかりません"}), 400
    try:
        limit = int(body.get("limit")) if body.get("limit") else None
    except (TypeError, ValueError):
        limit = None
    started = start_foep_fetch(current_app._get_current_object(), int(user_id), country_code, marketplace_id, limit=limit)
    if not started:
        return jsonify({"status": "error", "message": "取得中です。終わるまでお待ちください"}), 409
    return jsonify({"status": "success"})

# --- ▼ SECTION 07-3 : 送料比率の上限 ― ON にしたら何件が止まるか（読むだけ。値段の計算への適用は update_listing_price） ▼ ---
@pricing_v2_bp.route("/pricing/ship_ratio_preview", methods=["GET"])
def get_ship_ratio_preview():
    user_id = session.get("user_id")
    country_code = (request.args.get("country_code") or "").upper()
    if not user_id or not country_code or country_code == "ALL":
        return jsonify({"status": "error", "message": "国を選んでください"}), 400
    try:
        limit = float(request.args.get("percent") or 0)
    except ValueError:
        limit = 0
    if limit <= 0:
        return jsonify({"status": "error", "message": "上限（%）を入れてください"}), 400
    marketplace_id = _region_marketplace_id(country_code)
    if not marketplace_id:
        return jsonify({"status": "error", "message": "マーケットプレイスが見つかりません"}), 400
    try:
        data = _ship_ratio_preview(int(user_id), country_code, marketplace_id, limit)
    except Exception:
        traceback.print_exc()
        return jsonify({"status": "error", "message": "送料比率の集計でエラーが発生しました"}), 500
    return jsonify({"status": "success", "data": data})


def _ship_ratio_preview(user_id, country_code, marketplace_id, limit):
    """今の出品価格（final_price）と今の送料設定で送料比率を出し、上限を超える件数を数える。
    対象は今 ACTIVE の行（出品中 listed と、出品前 pre に分けて数える）"""
    conn = get_conn("a_marketplaces_master.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT currency FROM marketplaces_master WHERE marketplace_id = %s LIMIT 1", (marketplace_id,))
        region_currency = cur.fetchone()["currency"]
    finally:
        conn.close()
    conn = get_conn("a_marketplaces.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT currency FROM marketplaces WHERE user_id = %s AND home_flag = 1 LIMIT 1", (user_id,))
        home_currency = cur.fetchone()["currency"]
    finally:
        conn.close()
    exchange_rate = get_exchange_rate(home_currency, region_currency)

    rules = get_pricing_master_rule(user_id=user_id, country_code=country_code)
    fuel = float(rules.get("fuel_surcharge_rate") or 0) / 100
    fixed = float(rules.get("shipping_outsource_cost") or 0) + float(rules.get("extra_cost") or 0)
    cfg = get_shipping_config(user_id)
    shipping_config = {
        "volumetric_divisor": cfg["volumetric_divisor"] if cfg else 5000,
        "padding_cm": cfg["padding_cm"] if cfg else 0,
        "pack_ratio": cfg["pack_ratio"] if cfg else 1.0,
    }
    rate_rows = get_shipping_rate(user_id, marketplace_id)

    conn = get_conn("listed_items")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT status, final_price, length_cm, width_cm, height_cm, actual_weight_kg, override_weight_class
            FROM listed_items
            WHERE user_id = %s AND region_marketplace_id = %s AND information_status = 'ACTIVE'
        """, (user_id, marketplace_id))
        rows = cur.fetchall()
    finally:
        conn.close()

    out = {"limit": limit, "listed_total": 0, "listed_over": 0, "pre_total": 0, "pre_over": 0, "unknown": 0}
    for r in rows:
        kind = "listed" if r["status"] == "listed" else "pre"
        out[f"{kind}_total"] += 1
        ship = calculate_shipping_result(
            {"length_cm": r["length_cm"], "width_cm": r["width_cm"], "height_cm": r["height_cm"],
             "actual_weight_kg": r["actual_weight_kg"]},
            shipping_config, user_id, marketplace_id, rate_rows,
            override_weight_g=r["override_weight_class"],
        )["shipping_fee"]
        ratio = None
        if ship is not None:
            ratio = calc_ship_ratio(float(ship) * (1 + fuel) + fixed, r["final_price"], exchange_rate, rules.get("gst_rate"))
        if ratio is None:
            out["unknown"] += 1
        elif ratio > limit:
            out[f"{kind}_over"] += 1
    return out

# --- ▼ SECTION 08 : 競合条件取得（UI用API） ▼ ---
@pricing_v2_bp.route("/pricing/get_offer_filter_rules", methods=["GET"])
def get_offer_filter_rules():

    user_id = request.args.get("user_id")
    country_code = request.args.get("country_code")

    data = _get_offer_filter_rules(user_id, country_code)

    return jsonify({
        "status": "success",
        "data": data
    })

# --- ▼ SECTION 09 : 競合条件更新（UI用API） ▼ ---
@pricing_v2_bp.route("/pricing/update_offer_filter_rules", methods=["POST"])
def update_offer_filter_rules():

    body = request.get_json(force=True) or {}
    user_id = str(body.get("user_id") or "admin").strip()
    country_code = body.get("country_code").upper() 

    conn = get_conn("a_pricing_settings.db")
    cur = conn.cursor()

    # --- ▼ レコードが無ければインサート ▼ ---
    now_utc = datetime.utcnow().isoformat() 
    
    cur.execute("""
        INSERT INTO offer_filter_rules (user_id, country_code, created_at, updated_at)
        SELECT %s, %s, %s, %s
        WHERE NOT EXISTS (
            SELECT 1 FROM offer_filter_rules
            WHERE user_id = %s 
            AND UPPER(country_code)=UPPER(%s)
        )
    """, (user_id, country_code, now_utc, now_utc, user_id, country_code))  

    # --- ▼ bool → int 正規化 ▼ ---
    exclude_non_home_ship = 1 if body.get("exclude_non_home_ship") else 0
    exclude_future_offer = 1 if body.get("exclude_future_offer") else 0
    consider_points = 1 if body.get("consider_points") else 0
    exclude_non_buybox = 1 if body.get("exclude_non_buybox") else 0

    cur.execute("""
        UPDATE offer_filter_rules
        SET
            min_rating_percent = %s,
            min_rating_count = %s,
            max_handling_days = %s,
            min_stock_qty = %s,
            exclude_non_home_ship = %s,
            exclude_future_offer = %s,
            consider_points = %s,  
            exclude_non_buybox = %s,
            updated_at = %s
        WHERE user_id = %s
        AND UPPER(country_code)=UPPER(%s)
    """, (
        body.get("min_rating_percent"),
        body.get("min_rating_count"),
        body.get("max_handling_days"),
        body.get("min_stock_qty"),
        exclude_non_home_ship,
        exclude_future_offer,
        consider_points,
        exclude_non_buybox,
        now_utc,
        user_id,
        country_code
    ))

    conn.commit()
    conn.close()

    data = _get_offer_filter_rules(user_id, country_code)

    return jsonify({
        "status": "success",
        "data": data
    })

# --- ▼ SECTION 10: Listing Price 計算（From：FIRST / TTL 共通） ▼ ---
def update_listing_price(*, user_id: int, asin: str, country_code: str, force_quantity: int = None):
    # force_quantity: その数量で出品し直す時だけ指定する（ALL-Listing の出品数の保存・OFF）。
    #                 None（TTL・最新取得・仕入済など）の時は通常どおり（出品数ONの商品だけ価格のみ送信）。
    # === -00: REGION marketplace_id 確定（marketplacesマスタ基準） ===
    # ★修正: 従来はlisted_itemsをasin+user_idだけでLIMIT 1して取得していたため、
    #        同一ASINを複数国に出品している場合にどの国の行か特定できず、
    #        後続のUPDATEが他国の行まで巻き込んで上書きしてしまっていた。
    #        marketplacesはuser_id+country_codeで一意なので、ここから確定させる。
    db_name = f"a_{country_code.lower()}_listed_items.db"
    listed_db = db_name

    conn_mp = get_conn("a_marketplaces.db")
    try:
        cur_mp = conn_mp.cursor()
        cur_mp.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id = %s AND UPPER(country_code) = UPPER(%s)
            LIMIT 1
        """, (user_id, country_code))
        mp_row = cur_mp.fetchone()
    finally:
        conn_mp.close()

    if not mp_row:
        raise RuntimeError("region marketplace not found in marketplaces")

    region_marketplace_id = mp_row["marketplace_id"]

    # === -01: listed_items取得 ===
    conn = get_conn(db_name)

    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT
                id,
                sku,
                region_marketplace_id,
                home_price,
                length_cm,
                width_cm,
                height_cm,
                actual_weight_kg,
                override_weight_class,
                override_price,
                override_stock_zero,
                override_quantity,
                COALESCE(listing_status, '') AS listing_status,
                status,
                strategy_quantity,
                information_status,
                home_brand,
                region_brand,
                home_title,
                first_try_count
            FROM listed_items
            WHERE user_id = %s
              AND asin = %s
              AND region_marketplace_id = %s
            LIMIT 1
        """, (user_id, asin, region_marketplace_id))
        row = cur.fetchone()
    finally:
        conn.close()

    if not row:

        return

    # --- ▼ 在庫0 手動一時停止中は価格計算・API送信を一切行わない ▼ ---
    # TTL側は override_stock_zero がある間そもそも対象から除外しているが、
    # 「最新取得」ボタン等の手動トリガー経由で呼ばれた場合の保険として、ここでも止める。
    if row["override_stock_zero"]:
        return {
            "status": "stock_zero_skip",
            "final_price": None,
            "submitted": False
        }

    # --- ▼▼▼ カタログ情報チェック(揃うまでACTIVE化しない) ▼▼▼ ---
    # ★修正: 0（またはNone）は「未取得」扱い。0kg・0cmは実在しないため、
    #        Amazon側が重量だけ0を返してきた場合でも寸法未取得と同様にNO_CATALOGとする
    if (
        not row["length_cm"]
        or not row["width_cm"]
        or not row["height_cm"]
        or not row["actual_weight_kg"]
    ):
        conn = get_conn(listed_db)
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE listed_items
                SET information_status = 'INACTIVE',
                    inactive_reason = 'NO_CATALOG'
                WHERE user_id = %s
                AND asin = %s
                AND region_marketplace_id = %s
            """, (user_id, asin, region_marketplace_id))
            conn.commit()
        finally:
            conn.close()

        # ★追加: INACTIVE化したので、出品済みなら Amazon からも取り下げる
        if row["status"] == "listed":
            _ensure_amazon_offer_removed(
                user_id=user_id,
                asin=asin,
                country_code=country_code,
                region_marketplace_id=region_marketplace_id,
            )

        return {
            "status": "no_catalog_skip",
            "final_price": None,
            "submitted": False
        }
    # --- ▲▲▲ ここまで ▲▲▲ ---

    home_price = row["home_price"]
    if home_price is None:
        final_price = None
    else:
        home_price = float(home_price)        

    # === -02: tax_mode取得 ===
    conn_mid = get_conn("a_marketplaces_master.db") 
    
    cur_mid = conn_mid.cursor()

    cur_mid.execute("""
        SELECT tax_mode, currency
        FROM marketplaces_master
        WHERE marketplace_id = %s
        LIMIT 1
    """, (region_marketplace_id,))

    row_mid = cur_mid.fetchone()
    conn_mid.close()

    if not row_mid:
        raise RuntimeError("tax_mode not found")

    tax_mode = row_mid["tax_mode"]
    currency = row_mid["currency"]

    # === -03: HOME通貨取得 === 
    conn_home = get_conn("a_marketplaces.db")

    cur_home = conn_home.cursor()

    cur_home.execute("""
    SELECT currency
    FROM marketplaces
    WHERE user_id = %s
    AND home_flag = 1
    LIMIT 1
    """, (user_id,))

    home_row = cur_home.fetchone()
    conn_home.close()

    home_currency = home_row["currency"]

    # === -04: shipping_config取得 ===
    cfg = get_shipping_config(user_id) 

    padding_cm = cfg["padding_cm"] if cfg else 0 
    pack_ratio = cfg["pack_ratio"] if cfg else 1.0  
    volum_div = cfg["volumetric_divisor"] if cfg else 5000  

    SHIPPING_RATE_ROWS = get_shipping_rate(user_id, region_marketplace_id)    

    # === -05: shipping計算 ===
    normalized = {
        "length_cm": row["length_cm"],
        "width_cm": row["width_cm"],
        "height_cm": row["height_cm"],
        "actual_weight_kg": row["actual_weight_kg"],
    }

    shipping_config = {
        "volumetric_divisor": volum_div,
        "padding_cm": padding_cm,
        "pack_ratio": pack_ratio,
    }

    shipping_result = calculate_shipping_result(
        normalized,
        shipping_config,
        user_id,
        region_marketplace_id,
        SHIPPING_RATE_ROWS,
        override_weight_g=row["override_weight_class"]
    )

    calc_result = shipping_result["calc_result"]

    billable_weight = shipping_result["billable_weight"]

    shipping_fee = shipping_result["shipping_fee"]

    # === -06: pricing_rules取得 ===
    rules = get_pricing_master_rule(user_id=user_id, country_code=country_code) 
    # カテゴリ別手数料率が ON の国・対象の商品タイプだけ、手数料率と最低利益率を置き換える（利益率の表示も同じ rules）
    rules = apply_category_fee(rules, user_id=user_id, country_code=country_code, asin=asin, marketplace_id=region_marketplace_id)

    # === -07: FX取得 ===
    exchange_rate = get_exchange_rate(home_currency, currency)

    # === -08: 価格計算 ===
    if home_price is None:
        P_min = None
        P_max = None
    else:
        calc_result = calculate_listing_price(
            country_code=country_code,
            exchange_rate=exchange_rate,
            home_price=home_price,
            shipping_fee=shipping_fee,
            amazon_fee_rate=rules["amazon_fee_rate"],
            min_profit_rate=rules["min_profit_rate"],
            max_profit_rate=rules["max_profit_rate"],
            gst_rate=rules["gst_rate"],
            tax_mode=tax_mode,
            customs_duty_rate=rules["customs_duty_rate"],
            oversea_remittance_fee_rate=rules["oversea_remittance_fee_rate"],
            fuel_surcharge_rate=rules["fuel_surcharge_rate"],
            shipping_outsource_cost=rules["shipping_outsource_cost"],        
            extra_cost=rules["extra_cost"],
        )

        P_min = calc_result["P_min"]
        P_max = calc_result["P_max"]

        # --- ▼ min/max 保存（ここに追加） ---
        try:
            conn_li = get_conn(f"a_{country_code.lower()}_listed_items.db")
            cur_li = conn_li.cursor()

            cur_li.execute("""
                UPDATE listed_items
                SET min_price = %s, max_price = %s
                WHERE user_id = %s AND asin = %s AND region_marketplace_id = %s
            """, (P_min, P_max, user_id, asin, region_marketplace_id))

            conn_li.commit()
            conn_li.close()
        except Exception:
            pass

    # === -08.5: 競合価格取得 ===
    selected_offer = None
    fallback_competitor_price = None  # 評価条件で全員除外されたときの最安他社価格

    try:
        conn_cache = get_conn("a_pricing_cache.db") 

        cur_cache = conn_cache.cursor()

        cur_cache.execute("""
            SELECT region_offers_json
            FROM pricing_cache
            WHERE asin = %s
                AND region_marketplace_id = %s
            LIMIT 1
        """, (asin, region_marketplace_id))

        row_cache = cur_cache.fetchone()

        conn_cache.close()

        conn_ps = get_conn("a_pricing_settings.db") 
        cur_ps = conn_ps.cursor()

        cur_ps.execute("""
            SELECT seller_id, shipping_amount
            FROM shipping_override_master
            WHERE marketplace_id = %s
        """, (region_marketplace_id,))

        SHIPPING_OVERRIDE_SET = set()
        SHIPPING_OVERRIDE_SELLER_ONLY = set()
        for r in cur_ps.fetchall():
            if r["shipping_amount"] is None:
                SHIPPING_OVERRIDE_SELLER_ONLY.add(r["seller_id"])
            else:
                SHIPPING_OVERRIDE_SET.add((r["seller_id"], float(r["shipping_amount"])))

        conn_ps.close()


        if row_cache and row_cache["region_offers_json"]:

            region_offers_json = json.loads(row_cache["region_offers_json"])
            normalized = NormalizedPricingAdapter.normalize_region_offers(None, region_offers_json)           

            # --- ▼ 自分ID取得（選定前に渡す・ここを修正） ---
            conn_acc = get_conn("a_account_master.db") 
            cur_acc = conn_acc.cursor()
            cur_acc.execute("""
                SELECT account_seller_id
                FROM account_master
                WHERE user_id = %s
                AND UPPER(country_code) = UPPER(%s)
                LIMIT 1
            """, (user_id, country_code))
            acc = cur_acc.fetchone()
            conn_acc.close()

            rules["my_seller_id"] = acc["account_seller_id"] if acc else None
            # --- ▲ ここまで ▲ ---

            pricing_rules_adapter = PricingRulesAdapter(
                rules,
                marketplace_id=region_marketplace_id,
                shipping_override_set=SHIPPING_OVERRIDE_SET,
                shipping_override_seller_only=SHIPPING_OVERRIDE_SELLER_ONLY
            )
            result = pricing_rules_adapter.select_region_price_offer(normalized)

            selected_offer = result.get("selected") if result else None

            # --- ▼ 評価条件で全員除外された場合の保険 ▼ ---
            # 評価率・評価数の条件を満たすセラーがいなくても、他セラーが出品している以上
            # Amazon はその価格と比べて価格異常を検知する。ここで「他社なし」扱いにすると
            # P_max で出してしまい、他社より極端に安く（＝low-pricing error）なりうるため、
            # 評価に関係なく一番安い他社価格（自分除外・本体+送料）に沿わせる。
            if not selected_offer:
                my_seller_id_fb = rules.get("my_seller_id")
                for offer in normalized:
                    if my_seller_id_fb and offer.get("seller_id") == my_seller_id_fb:
                        continue
                    total_fb = float(offer.get("price_amount") or 0) + float(offer.get("shipping_amount") or 0)
                    if total_fb <= 0:
                        continue
                    if fallback_competitor_price is None or total_fb < fallback_competitor_price:
                        fallback_competitor_price = total_fb

    except Exception:
        selected_offer = None

    # --- competitor price ---
    competitor_price = None

    region_price = None  

    if selected_offer:
        # price_amount = float(selected_offer.get("price_amount") or 0) 
        # shipping_amount = float(selected_offer.get("shipping_amount") or 0) 
        # region_price = price_amount + shipping_amount  

        region_price = result.get("compare_price")
    elif fallback_competitor_price is not None:
        region_price = fallback_competitor_price

    # === -09: 出品価格決定 ===
    discount_rate = rules.get("discount_rate") or 0

    final_price = decide_listing_price(
        P_min=P_min,
        P_max=P_max,
        competitor_price=region_price,
        competitor_api_enabled=(region_price is not None),
        discount_rate=discount_rate,
    )

    # --- ▼ 出品価格 手動固定（override_price） ▼ ---
    # 在庫を早くはきたい等、一時的に任意の価格へ固定したい場合の上書き。
    # ユーザーがOFFにするまでTTLの対象からも外れる（ttl_loop.py側で除外）。
    price_override_active = bool(row["override_price"]) and float(row["override_price"]) > 0

    if price_override_active:
        final_price = float(row["override_price"])

    # === -10: 利益率計算 ===
    profit_rate = None

    try:

        if final_price and calc_result:

            total_cost_local = (
                float(calc_result["total_cost"])
                / float(exchange_rate)
            )

            r = float(rules["amazon_fee_rate"] or 0) / 100
            g = float(rules["gst_rate"] or 0) / 100
            rem = float(rules["oversea_remittance_fee_rate"] or 0) / 100

            profit_amount = (
                float(final_price)
                * (1 - r - g - rem)
                - total_cost_local
            )

            profit_rate = round(
                (profit_amount / float(final_price)) * 100,
                1
            )

    except Exception:
        profit_rate = None

    # === -11: 上限価格チェック ===
    max_price = rules.get("max_listing_price_limit")

    # --- PREはAPI叩かない（←ここ追加） ---
    is_listed = (row["status"] == "listed")
    
    # --- ▼ ブラック取得 ---
    brand_ng_list = get_brand_blacklist(
        user_id,
        row["region_marketplace_id"],
        country_code
    )
    asin_ng_list = get_asin_blacklist(
        user_id,
        row["region_marketplace_id"],
        country_code
    )

    # --- ▼ ブランド判定 ---
    brand_list = []

    if "home_brand" in row.keys() and row["home_brand"]:
        brand_list.append(row["home_brand"])

    if "region_brand" in row.keys() and row["region_brand"]:
        brand_list.append(row["region_brand"])

    brand_ng_flag = any(
        bl.lower() == b.lower()
        for b in brand_list
        for bl in brand_ng_list
    )

    # --- ▼ ASIN判定 ---
    asin_ng_flag = asin in asin_ng_list 

    # --- ▼ 統合 ---
    brand_ng_flag = brand_ng_flag or asin_ng_flag

    # --- ▼ NGワード判定（JP側タイトルの部分一致。並行輸入品・逆輸入品など） ---
    ng_word_hit = None
    try:
        ng_word_hit = find_ng_word(
            row["home_title"],
            get_word_blacklist(user_id, row["region_marketplace_id"])
        )
    except Exception as e:
        print(f"[WARN] ng word check failed asin={asin}: {e}")
        ng_word_hit = None

    # --- ▼ キャリア別サイズ上限（EMS/FedEx/DHL）判定 ---
    # 長尺・大型商品は追加料金で大幅な赤字、または発送不可になるため、
    # Pricing設定で入力した上限をどれか1つでも超えたら必ずINACTIVE（手動固定価格でも例外なし）。
    # 空欄の上限は判定しない。寸法はこの手前のNO_CATALOGチェックで揃っていることが保証済み。
    size_limit_hits = []
    try:
        size_limits = get_ems_limits(user_id, country_code)
        size_limit_hits = find_size_limit_hits(
            row["length_cm"], row["width_cm"], row["height_cm"], size_limits
        )
    except Exception as e:
        print(f"[WARN] size limit check failed asin={asin}: {e}")
        size_limit_hits = []

    # --- ▼ 送料比率の上限（送料の合計 ÷ 税抜の出品価格）判定 ---
    # Pricing設定で ON にした国だけ。安くて重い商品は送料が少し上振れしただけで赤字になるため、
    # 上限を超えたら INACTIVE（手動固定価格でも例外なし）。値段や為替が動いて下回れば次の計算で戻る。
    # 失敗したら判定しない（値段の計算は止めない）。
    ship_ratio = None
    ship_ratio_over = False
    try:
        ship_ratio_limit = get_ship_ratio_limit(user_id, country_code)
        if ship_ratio_limit is not None and final_price and calc_result and calc_result.get("breakdown"):
            bd = calc_result["breakdown"]
            if bd.get("intl_shipping") is not None:
                ship_total_home = float(bd["intl_shipping"]) + float(bd.get("packing") or 0) + float(bd.get("outsource") or 0)
                ship_ratio = calc_ship_ratio(ship_total_home, final_price, exchange_rate, rules.get("gst_rate"))
                ship_ratio_over = ship_ratio is not None and ship_ratio > ship_ratio_limit
    except Exception as e:
        print(f"[WARN] ship ratio check failed asin={asin}: {e}")
        ship_ratio_over = False

    # --- ▼ status判定 ---
    inactive_reason = ""
    raw_min_price = None
    
    status_value = 'INACTIVE' if brand_ng_flag else 'ACTIVE'

    sku = row["sku"]

    # INACTIVEの理由
    # --- ▼ ブラックリスト該当 ▼ ---
    # ★変更: ここで個別に delete_listings_item を呼んでいたが、ガードが
    #        「information_status がまだ INACTIVE でない瞬間」限定だったため、
    #        先に別経路(HOME_NO_OFFERS等)で INACTIVE 化されると取り下げが一度も
    #        走らなかった。取り下げは下部の共通処理(_ensure_amazon_offer_removed)
    #        に一本化し、'REMOVED' になるまで毎サイクル再送する方式にした。
    if brand_ng_flag:
        status_value = 'INACTIVE'
        inactive_reason = "BLACKLIST"

    # --- ▼ NGワード該当（手動固定価格でも例外なし） ▼ ---
    elif ng_word_hit:
        status_value = 'INACTIVE'
        inactive_reason = "NG_WORD"

    # --- ▼ キャリア別サイズ上限オーバー（追加料金で大赤字 or 発送不可） ▼ ---
    elif size_limit_hits:
        status_value = 'INACTIVE'
        inactive_reason = "SIZE_LIMIT"

    # --- ▼ 仕入HOEMPric対象なし ▼ ---
    elif final_price is None or final_price == 0:
        status_value = 'INACTIVE'

        # --- ▼ まだfirst_loopの再試行予算が残っている間は「価格取得の見込みなし」を
        #     意味するNO_PRICEを確定させず、再試行待ちであることが分かる理由にする。
        #     予算を使い切って（first_try_count <= 0）もなお価格が無ければ確定NGとする ▼ ---
        still_retrying = row["status"] == "pre" and (row["first_try_count"] or 0) > 0
        inactive_reason = "PRICE_PENDING" if still_retrying else "NO_PRICE"

    # --- ▼ 送料比率の上限オーバー（売れても赤字になりやすい） ▼ ---
    elif ship_ratio_over:
        status_value = 'INACTIVE'
        inactive_reason = "SHIP_RATIO"

    # --- ▼ Pricing設定のMAX Priceオーバー（手動固定価格は無条件でそのまま出品するためスキップ） ▼ ---
    elif max_price and final_price and float(final_price) > float(max_price) and not price_override_active:
        status_value = 'INACTIVE'
        inactive_reason = "Setting MAX_PRICE"

    # --- ▼ RAW最安競合との差チェック（手動固定価格は無条件でそのまま出品するためスキップ） ▼ ---
    elif rules.get("max_competitor_price_ratio") and final_price and not price_override_active:

        raw_min_price = None

        try:

            conn_acc = get_conn("a_account_master.db")
            
            cur_acc = conn_acc.cursor()

            cur_acc.execute("""
                SELECT account_seller_id
                FROM account_master
                WHERE user_id = %s
                AND UPPER(country_code) = UPPER(%s)
                LIMIT 1
            """, (user_id, country_code))

            acc = cur_acc.fetchone()
            conn_acc.close()

            my_seller_id = acc["account_seller_id"] if acc else None

            for offer in normalized:

                # --- 自分除外 ---
                if my_seller_id and offer.get("seller_id") == my_seller_id:
                    continue

                price_amount = float(offer.get("price_amount") or 0)
                shipping_amount = float(offer.get("shipping_amount") or 0)

                total_price = price_amount + shipping_amount

                if total_price <= 0:
                    continue

                if raw_min_price is None or total_price < raw_min_price:
                    raw_min_price = total_price

            if raw_min_price is not None:

                max_allowed_price = raw_min_price * (
                    1 + (float(rules.get("max_competitor_price_ratio")) / 100)
                )

                if float(final_price) > float(max_allowed_price):

                    status_value = 'INACTIVE'
                    inactive_reason = "COMPETITOR_RATIO"

        except Exception:
            pass
               
    # === -12: DB更新 ===
    # カテゴリー別手数料率が使われたときだけ、使った率と商品タイプを残す（Pre/ALL の札・絞り込み用。基本設定なら NULL）
    catfee_type = rules.get("category_fee_product_type")
    catfee_fee = rules.get("amazon_fee_rate") if catfee_type else None
    catfee_min = rules.get("min_profit_rate") if catfee_type else None

    conn = get_conn(listed_db)

    try:
        cur = conn.cursor()
        cur.execute("""
            UPDATE listed_items
            SET final_price = %s,
                profit_rate = %s,
                information_status = %s,
                inactive_reason = %s,
                raw_min_price = %s,
                catfee_product_type = %s,
                catfee_fee_rate = %s,
                catfee_min_profit_rate = %s,
                updated_at = %s
            WHERE user_id = %s
            AND asin = %s
            AND region_marketplace_id = %s
        """, (
            final_price,
            profit_rate,
            status_value,
            inactive_reason,
            raw_min_price,
            catfee_type,
            catfee_fee,
            catfee_min,
            datetime.utcnow().isoformat(),
            user_id,
            asin,
            region_marketplace_id,
        ))
        conn.commit()
    finally:
        conn.close()

    # --- PREはAPI叩かない ---
    if row["status"] != "listed":
        return {
            "status": "ok",
            "final_price": final_price,
            "submitted": False
        }

    # --- ▼ Status INACTIVE: 出品APIは送らず、既存の出品は Amazon から取り下げる ---
    #     どの理由(BLACKLIST / NO_PRICE / MAX_PRICE / COMPETITOR_RATIO / HOME_NO_OFFERS /
    #     NO_CATALOG 等)であっても、listed のまま INACTIVE になったら必ず取り下げる。
    #     取り下げ済み('REMOVED')になるまで毎サイクルここで再送される。
    if status_value == 'INACTIVE':
        _ensure_amazon_offer_removed(
            user_id=user_id,
            asin=asin,
            country_code=country_code,
            region_marketplace_id=region_marketplace_id,
        )
        return {
            "status": "inactive_skip",
            "final_price": final_price,
            "submitted": False
        }

    # --- ▼ Listings API送信 ▼ ---
    #     出品数OFF（通常）：従来どおり毎回 数量込みで PUT（売れて0になっても次の更新で1に戻る）。
    #       ※ AU は ATLAS（別DB）で稼働しており ORBIT の仕入済で再出品できないため、
    #         通常商品は「TTL更新で数量を戻す」動きを変えてはいけない。
    #     出品数ON（override_quantity あり）：在庫数は Amazon 側の値を正とし、価格だけ PATCH する
    #       （売れて減った数を戻さない）。取り下げ後も自動では再出品しない
    #       （止めるのは自動・再開は手動＝出品数を保存した時か、出品数をOFFにした時だけ）。
    #     force_quantity 指定（出品数の保存・OFF）は ON/OFF に関わらずその数で PUT。
    sku = row["sku"]
    quantity_manual = row["override_quantity"] is not None
    removed = row["listing_status"] == "REMOVED"

    def _put(quantity):
        response = put_listings_item(
            user_id=user_id,
            country_code=country_code,
            marketplace_id=region_marketplace_id,
            seller_sku=sku,
            asin=asin,
            price=final_price,
            quantity=quantity,
            handling_time=rules["default_handling_time"]
        )
        # put成功なら「再出品済み」として listing_status='LIVE' に戻す。
        put_errors = response.get("errors") if isinstance(response, dict) else None
        if not put_errors:
            _mark_amazon_offer_live(
                user_id=user_id,
                asin=asin,
                region_marketplace_id=region_marketplace_id,
                country_code=country_code,
            )
        return not put_errors

    if force_quantity is not None:
        submitted = _put(int(force_quantity))
        return {"status": "ok", "final_price": final_price, "submitted": submitted}

    # --- 出品数OFF（通常）：従来どおり ---
    if not quantity_manual:
        submitted = _put(row["strategy_quantity"])
        return {"status": "ok", "final_price": final_price, "submitted": submitted}

    # --- 出品数ON：取り下げ済みなら自動では再出品しない ---
    if removed:
        return {"status": "quantity_manual_hold", "final_price": final_price, "submitted": False}

    response = patch_listings_item_price(
        user_id=user_id,
        country_code=country_code,
        marketplace_id=region_marketplace_id,
        seller_sku=sku,
        asin=asin,
        price=final_price,
    )
    patch_errors = response.get("errors") if isinstance(response, dict) else None
    patch_invalid = isinstance(response, dict) and response.get("status") == "INVALID"
    if not patch_errors and not patch_invalid:
        return {"status": "ok", "final_price": final_price, "submitted": True}

    print(f"[PRICE_PATCH][NG] asin={asin} mp={region_marketplace_id} sku={sku}: {patch_errors or response.get('issues')}", flush=True)

    # 価格だけの更新ができなかった時も、出品数ONなので数量込みの PUT には切り替えない
    #（数量を送ると売れて減った数を上書きしてしまう）。次のサイクルで再試行される。
    return {"status": "patch_failed", "final_price": final_price, "submitted": False}

# --- ▼ SECTION 11 : HOME通貨取得（UI表示用） ▼ ---
@pricing_v2_bp.route("/pricing/get_home_currency", methods=["GET"])
def get_home_currency():

    user_id = request.args.get("user_id")

    conn = get_conn("a_marketplaces.db")
    
    cur = conn.cursor()

    cur.execute("""
        SELECT currency
        FROM marketplaces
        WHERE user_id = %s
        AND home_flag = 1
        LIMIT 1
    """, (user_id,))

    row = cur.fetchone()
    conn.close()

    return jsonify({
        "currency": row["currency"] if row else ""
    })

