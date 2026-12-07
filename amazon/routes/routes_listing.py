# ==========================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ----------------------------------------------------------
# ファイル名: amazon\routes\routes_listing.py
# 目的: Listing（Pre/ALL）管理API
#      - ASINとSKUの登録・削除
#      - HOME/regionのカタログ情報をSP-APIで取得してDBへ反映
#      - Pre Listing / ALL Listing の一覧データを返す
# ==========================================================

from flask import Blueprint, request, jsonify, current_app, session

import os
import re
import json
import psycopg2
import traceback
import time
import threading
from datetime import datetime

from amazon.db import get_conn
from amazon.adapters import (AmazonAdapter, CatalogAdapterHome, CatalogAdapterRegion)
from amazon.adapters.catalog_image_extractor import CatalogImageExtractor
from amazon.adapters.pricing_adapter_home import PricingAdapterHome
from amazon.adapters.pricing_adapter_region import PricingAdapterRegion
from amazon.core.price_calculator import (calculate_shipping_result, get_shipping_rate, get_shipping_config)
from amazon.shipping_calc import get_ems_limits, has_any_size_limit, CARRIER_LIMIT_FIELDS
from amazon.services.listing_submit_service import submit_listing_service
from amazon.adapters.amazon_adapter import AmazonAdapter
from amazon.services.listing_submit_service import delete_listing_item
from amazon.services.listing_submit_service import bulk_delete_listing_item
from amazon.services.listing_submit_service import bulk_submit_listing_service
from amazon.adapters.pricing_adapter_home import get_retail_seller_ids
from amazon.adapters.pricing_normalized_adapter import NormalizedPricingAdapter 
from amazon.core.price_calculator import get_pricing_master_rule
from amazon.adapters.pricing_rules_adapter import PricingRulesAdapter
from amazon.routes.routes_pricing_v2 import _get_offer_filter_rules
from amazon.routes.routes_pricing_v2 import get_asin_blacklist, get_brand_blacklist
from amazon.services.blacklist_service import get_word_blacklist, find_ng_word
from amazon.routes.routes_pricing_v2 import update_listing_price
from amazon.routes.routes_pricing_v2 import update_home_pricing, update_region_pricing
from amazon.services.listing_submit_service import delete_listings_item
from amazon.utils.brand_gate_store import NO_BRAND_VALUES


listing_bp = Blueprint("listing_bp", __name__)

# --- ▼ SECTION 01: HOME専用：ブランド・タイトル・価格・寸法更新処理 ▼ ---
def update_home_info(asin: str, user_id: int, home_data: dict, country_code: str):

    """
    HOME専用：
    globalRegion（= region）で指定された listed_items DB に HOME 情報を書く。
    ※ もう home_flag は一切参照しない！！
    """

    db_name = f"a_{country_code.lower()}_listed_items.db" 

    try:
        conn = get_conn("listed_items")
    except FileNotFoundError:
        print(f"[WARN] target listed_items DB not found") 
        return False    

    try:
        # --- 値取り出し ---
        home_title  = (home_data.get("home_title") or "").strip() if home_data else ""
        home_brand  = (home_data.get("home_brand") or "").strip() if home_data else ""
        length_cm   = home_data.get("length_cm")
        width_cm    = home_data.get("width_cm")
        height_cm   = home_data.get("height_cm")
        actual_wt   = home_data.get("actual_weight_kg")
        vol_wt      = home_data.get("volumetric_weight_kg")
        bill_wt     = home_data.get("billable_weight_kg")

        cur = conn.cursor()

        res = cur.execute("""
            UPDATE listed_items
               SET
                   home_title          = COALESCE(%s, home_title),
                   home_brand          = COALESCE(%s, home_brand),
                   length_cm           = COALESCE(%s, length_cm),
                   width_cm            = COALESCE(%s, width_cm),
                   height_cm           = COALESCE(%s, height_cm),
                   actual_weight_kg    = COALESCE(%s, actual_weight_kg),
                   volumetric_weight_kg= COALESCE(%s, volumetric_weight_kg),
                   billable_weight_kg  = COALESCE(%s, billable_weight_kg)
             WHERE asin = %s AND user_id = %s
        """, (home_title, home_brand,
              length_cm, width_cm, height_cm,
              actual_wt, vol_wt, bill_wt, asin, user_id))

        conn.commit()
        conn.close()

        print(f"[OK] HOME info updated for {asin}")
        return True

    except Exception as e:
        print(f"[ERR] HOME info update failed for {asin}: {e}")
        return False

# --- ▼ SECTION 02: region専用：ブランド・メーカー更新処理 ▼ ---
def update_region_info(asin: str, user_id: int, catalog_data: dict, country_code: str):
    """
    REGION専用：
    globalRegion（= region）で指定された listed_items DB に 情報を書く。
    """

    db_name = f"a_{country_code.lower()}_listed_items.db" 

    try:
        conn = get_conn("listed_items")
    except FileNotFoundError:
        print(f"[WARN] target listed_items DB not found")
        return False
        
    try:
        # --- region 用値取り出し ---
        region_brand        = (catalog_data.get("brand") or "").strip() if catalog_data else "" 
        region_manufacturer = (catalog_data.get("manufacturer") or "").strip() if catalog_data else ""  
        image_url           = (catalog_data.get("image_url") or "").strip() if catalog_data else ""  

        cur = conn.cursor()

        res = cur.execute("""
            UPDATE listed_items
               SET
                   region_brand        = COALESCE(%s, region_brand),
                   region_manufacturer = COALESCE(%s, region_manufacturer),
                   image_url           = COALESCE(%s, image_url)
             WHERE asin = %s AND user_id = %s
        """, 
        (
            region_brand,
            region_manufacturer,
            image_url,
            asin,
            user_id
        ))
            
        conn.commit()
        conn.close()

        print(f"[OK] REGION info updated for {asin}")
        return True

    except Exception as e:
        print(f"[ERR] REGION info update failed for {asin}: {e}") 
        return False

# --- ▼ SECTION 03: チェックセクション ▼ ---
@listing_bp.post("/listing/add")
def add_listing():
    try:
        data = request.get_json(force=True, silent=True) or {}
        items  = data.get("items") or []
        country_code = (data.get("country_code") or "").strip()
        user_id = session.get("user_id")

        if not items:
            return jsonify({"status": "error", "message": "No items provided"}), 400

        # --- 新DB：a_marketplaces.db から region を検証 ---
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__))) 
        db_market = os.path.join(base_dir, "db", "a_marketplaces.db")  

        conn = get_conn("a_marketplaces.db")
        cur = conn.cursor()

        cur.execute("SELECT country_code FROM marketplaces WHERE user_id = %s", (user_id,))
        valid_country_codes = [str(r[0]).strip().lower() for r in cur.fetchall()]
        conn.close()

        if country_code.lower() not in valid_country_codes:
            return jsonify({"status": "error", "message": f"Invalid country_code: {country_code}"}), 400

        # DBファイル名を決定
        conn = get_conn("listed_items")
        cur = conn.cursor()

        ok = []
        listed = []
        blacklist = []
        errors = []

        for item in items:
            asin = re.sub(r"[^A-Z0-9]", "", (item.get("asin") or "").strip().upper())
            sku = re.sub(r"[^\w\-]", "", (item.get("sku") or "").strip())
            if not asin or not sku:
                errors.append({"asin": asin, "sku": sku, "reason": "ASIN or SKU missing"})
                continue

            # 重複チェックはASINだけ
            cur.execute("SELECT 1 FROM listed_items WHERE asin=%s AND user_id=%s", (asin, user_id)) 
            row = cur.fetchone()

            if row:
                listed.append({"asin": asin, "sku": sku})
                continue

            now_utc = datetime.utcnow().isoformat()

            # 登録（catalog 情報のみ・価格は扱わない）
            cur.execute(
                """
                INSERT INTO listed_items 
                    (user_id, asin, sku, home_title, home_brand, image_url, region_brand, status, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (user_id, asin, sku, "", "", "", "", "pre", now_utc, now_utc)
            )
            ok.append({"asin": asin, "sku": sku})

        conn.commit()

        # Pre-Listing 一覧を取得（価格は含めない）
        cur.execute("""
            SELECT asin, sku, home_title, home_brand, image_url, region_brand, region_manufacturer
            FROM listed_items
            WHERE status='pre' AND user_id=%s
        """, (user_id,))
        pre_items = [{
            "asin": r[0],
            "sku": r[1],
            "home_title": r[2] or "",
            "home_brand": r[3] or "",
            "image_url": r[4] or "",
            "region_brand": r[5] or "",
            "region_manufacturer": r[6] or "",
        } for r in cur.fetchall()]
        
        return jsonify({
            "status": "success",
            "ok": ok,
            "listed": listed,
            "blacklist": blacklist,
            "errors": errors,
            "pre": pre_items
        })

    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

def _compute_catalog_progress(first_try_count, row):
    # --- ▼ catalog_cache/pricing_cache はASIN単位の共有キャッシュのため、
    #     「他のリスティングが取得済み」でも"done"になってしまい、
    #     このlisted_items行自体へのUPDATEが未完了でも見分けがつかない。
    #     そのため判定はlisted_items自身の値を見る ▼ ---
    try_count = first_try_count if first_try_count is not None else 0

    has_home_catalog = bool((row.get("home_title") or "").strip())
    has_region_catalog = bool((row.get("region_title") or "").strip())
    has_home_pricing = row.get("home_price") is not None
    has_region_pricing = row.get("region_price") is not None

    def home_leg(has_data):
        if has_data:
            return "done"
        return "pending" if try_count > 0 else "failed"

    def region_leg(has_data):
        if has_data:
            return "done"
        return "pending" if try_count >= 0 else "failed"

    return {
        "home_catalog": home_leg(has_home_catalog),
        "home_pricing": home_leg(has_home_pricing),
        "region_catalog": region_leg(has_region_catalog),
        "region_pricing": region_leg(has_region_pricing),
    }

# --- ▼ SECTION 04: 共通 Shipping補正・設定 + Fee算定処理 ▼ ---
def _build_listing_row_with_shipping(
    row, user_id, marketplace_id, country_code, timezone, 
    black_asin_set=None, black_brand_set=None, 
    RETAIL_SELLER_IDS=None, 
    SHIPPING_CONFIG=None, 
    SHIPPING_RATE_ROWS=None,
    PRICING_CACHE_ROWS=None,
    CATALOG_CACHE_ROWS=None, 
    MARKETPLACE_HOST=None, 
    HOME_MARKETPLACE_HOST=None, 
    OFFER_FILTER_RULES=None, 
    PRICING_MASTER_RULES=None, 
    ACCOUNT_SELLER_ID=None,
    BRAND_GATE_MAP=None,
    ASIN_GATE_MAP=None,
    SHIPPING_OVERRIDE_SET=None,
    SHIPPING_OVERRIDE_SELLER_ONLY=None,
    LISTED_BRAND_SET=None,
    P_min=None, P_max=None):

    # --- shipping_config取得 ---
    padding_cm = SHIPPING_CONFIG["padding_cm"] if SHIPPING_CONFIG else 0
    pack_ratio = SHIPPING_CONFIG["pack_ratio"] if SHIPPING_CONFIG else 1.0
    volum_div  = SHIPPING_CONFIG["volumetric_divisor"] if SHIPPING_CONFIG else 5000 

    # --- normalized ---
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
        marketplace_id,
        SHIPPING_RATE_ROWS,
        override_weight_g=row.get("override_weight_class")
    )

    calc_result = shipping_result["calc_result"]

    billable_weight = shipping_result["billable_weight"]

    shipping_fee = shipping_result["shipping_fee"]

    # --- Black ASIN Brand用 ---
    is_black_asin = (
        row["asin"].strip().lower() in black_asin_set
    )

    is_black_brand = (
        (row.get("home_brand") or "").strip().lower() in black_brand_set
        or
        (row.get("region_brand") or "").strip().lower() in black_brand_set
    )

    cache_row = PRICING_CACHE_ROWS.get(row["asin"])

    catalog_row = CATALOG_CACHE_ROWS.get(row["asin"])

    home_rank = None
    home_rank_title = None

    region_rank = None
    region_rank_title = None

    if catalog_row:

        # --- HOME --- # ここを修正

        home_data = json.loads(
            catalog_row["home_raw_json"] or "{}"
        )

        sales_ranks = home_data.get("salesRanks") or []

        try:

            cls = sales_ranks[0]["classificationRanks"]

            if cls:
                home_rank = cls[0].get("rank")
                home_rank_title = cls[0].get("title")

        except Exception:
            pass

        # --- REGION --- # ここを修正

        region_data = json.loads(
            catalog_row["region_raw_json"] or "{}"
        )

        sales_ranks = region_data.get("salesRanks") or []

        try:

            cls = sales_ranks[0]["classificationRanks"]

            if cls:
                region_rank = cls[0].get("rank")
                region_rank_title = cls[0].get("title")

        except Exception:
            pass        

    if cache_row and cache_row["home_offers_json"]:
        home_data = json.loads(cache_row["home_offers_json"])
    else:
        home_data = {"payload": {}}

    home_offers = (home_data.get("payload") or {}).get("Offers", [])

    if cache_row and cache_row["region_offers_json"]:  
        data = json.loads(cache_row["region_offers_json"])
        
        offer_count = (data.get("payload") or {}).get("Summary", {}).get("TotalOfferCount", 0)
    else:
        offer_count = 0
        data = {"payload": {}}

    home_amazon = 0
    home_fba = 0
    home_fbm = 0
    region_amazon = 0
    region_fba = 0
    region_fbm = 0

    offers = (data.get("payload") or {}).get("Offers", [])

    for o in home_offers:
        seller_id = o.get("SellerId")
        is_fba = o.get("IsFulfilledByAmazon", False)

        if seller_id and seller_id in RETAIL_SELLER_IDS:
            home_amazon += 1
        elif is_fba:
            home_fba += 1
        else:
            home_fbm += 1

    for o in offers:
        seller_id = o.get("SellerId")
        is_fba = o.get("IsFulfilledByAmazon", False)

        if seller_id and seller_id in RETAIL_SELLER_IDS:
            region_amazon += 1
        elif is_fba:
            region_fba += 1
        else:
            region_fbm += 1

    # --- host取得 ---
    marketplace_host = MARKETPLACE_HOST 
    home_marketplace_host = HOME_MARKETPLACE_HOST 

    # --- ▼ BrandGate取得 ▼ ---
    # brandが実質空("-"/空欄/UNKNOWN)の商品はブランド単位のキャッシュを共有できないため、ASIN単位で引く
    brand = str(row["region_brand"] or "").strip().lower()

    if brand and brand not in NO_BRAND_VALUES:
        bg_row = BRAND_GATE_MAP.get(brand)
    else:
        bg_row = (ASIN_GATE_MAP or {}).get(row["asin"])

    brand_gate_status = bg_row["status"] if bg_row else None
    brand_gate_reason = bg_row["reason"] if bg_row else None

    # --- ▼ 出品実績ブランド判定（未出品ブランド警告用） ▼ ---
    if not brand:
        brand_listed_before = None
    else:
        brand_listed_before = brand in (LISTED_BRAND_SET or set())

    # --- ▼ HOME送料取得 ▼ ---
    home_shipping_amount = 0

    try:
        normalizer_home = NormalizedPricingAdapter(parent_adapter=None) 

        normalized_home = normalizer_home.normalize_home_offers(
            home_data
        )

        rules_home = OFFER_FILTER_RULES 

        pricing_rules_adapter_home = PricingRulesAdapter(rules_home, retail_seller_ids=RETAIL_SELLER_IDS)

        result_home = pricing_rules_adapter_home.select_home_cost_offer(
            normalized_home
        )

        selected_home = result_home.get("selected") if result_home else None

        if selected_home:
            home_shipping_amount = float(
                selected_home.get("shipping_amount") or 0
            )

    except Exception:
        home_shipping_amount = 0
        
    # --- ▼ REGION競合送料取得 ▼ ---
    region_shipping_amount = 0

    try:
        normalized_region = NormalizedPricingAdapter.normalize_region_offers(
            None,
            data
        )

        rules = dict(PRICING_MASTER_RULES or {}) 

        # --- 自分ID取得 ---
        my_seller_id = ACCOUNT_SELLER_ID

        rules["my_seller_id"] = my_seller_id  

        pricing_rules_adapter = PricingRulesAdapter(rules, marketplace_id=marketplace_id, shipping_override_set=SHIPPING_OVERRIDE_SET, shipping_override_seller_only=SHIPPING_OVERRIDE_SELLER_ONLY, retail_seller_ids=RETAIL_SELLER_IDS)

        result_offer = pricing_rules_adapter.select_region_price_offer(normalized_region        )

        selected_offer = result_offer.get("selected") if result_offer else None

        if selected_offer:
            region_shipping_amount = float(
                selected_offer.get("shipping_amount") or 0
            )

    except Exception:
        region_shipping_amount = 0 
    
    return {
        "asin": row["asin"],
        "sku": row["sku"],
        "home_title": row["home_title"],
        "home_brand": row["home_brand"],
        "image_url": row["image_url"],
        "length_cm": row["length_cm"],
        "width_cm": row["width_cm"],
        "height_cm": row["height_cm"],
        "actual_weight_kg": row["actual_weight_kg"],

        "actual_weight_kg_corrected": calc_result["actual_weight_kg_corrected"],
        "volumetric_weight_kg": calc_result["volumetric_weight_kg"],
        "billable_weight_kg": billable_weight,
        "shipping_fee": shipping_fee,

        "home_price": row["home_price"],
        "home_shipping_amount": home_shipping_amount,
        "region_price": row["region_price"], 
        "region_shipping_amount": region_shipping_amount,
        
        "final_price": row["final_price"],
        "override_price": row["override_price"],
        "override_weight_class": row["override_weight_class"],
        "override_stock_zero": row["override_stock_zero"],
        "override_quantity": row["override_quantity"],
        "profit_rate": row["profit_rate"],
        "min_price": row["min_price"], 
        "max_price": row["max_price"],
        "raw_min_price": row["raw_min_price"],
        # カテゴリー別手数料率が使われたときだけ値がある（出品情報欄の札「カテ 12%」用）
        "catfee_product_type": row.get("catfee_product_type"),
        "catfee_fee_rate": row.get("catfee_fee_rate"),
        "catfee_min_profit_rate": row.get("catfee_min_profit_rate"),
        "region_brand": row["region_brand"],
        "region_manufacturer": row["region_manufacturer"],
        "information_status": row["information_status"],
        "inactive_reason": row["inactive_reason"],
        "listing_status": row["listing_status"],

        "updated_at": row["updated_at"],
        "created_at": row["created_at"],   
        "home_timezone": timezone,   

        "is_black_asin": is_black_asin,
        "is_black_brand": is_black_brand,
        "offer_counts": {
            "home_amazon": home_amazon,
            "home_fba": home_fba,
            "home_fbm": home_fbm,        
            "region_amazon": region_amazon,
            "region_fba": region_fba,
            "region_fbm": region_fbm,
        },

        "home_marketplace_host": home_marketplace_host,
        "marketplace_host": marketplace_host,   

        "home_country_code": row["home_country_code"],
        "region_country_code": row["region_country_code"],        

        "brand_gate_status": brand_gate_status,
        "brand_gate_reason": brand_gate_reason,
        "brand_listed_before": brand_listed_before,

        "home_rank": home_rank,
        "home_rank_title": home_rank_title,
        "region_rank": region_rank,
        "region_rank_title": region_rank_title,

        "catalog_progress": _compute_catalog_progress(
            row.get("first_try_count"), row
        ),
    }
    
# --- ▼ SECTION 04-2: 絞り込み条件（WHERE句）共通ビルド処理 ▼ ---
# Pre/ALL一覧取得（_get_listing_by_status）と、絞り込み条件に一致する全件削除
# （bulk_delete_all_pre）の双方から、同じ絞り込み条件を再現するために共通化。
def _build_listing_query_filter(status_value, user_id, marketplace_id, info_status="all", reason="all", keyword="", brandgate_filter="all", brand_status_filter="all", region_seller_filter="all", exclude_books=False, override_filter="all", ems_ng_only=False, size_limits=None, length_cm_value=None, length_cm_op="gte", catfee_only=False):
    query_filter = " AND region_marketplace_id = %s"
    params_base = [status_value, user_id, marketplace_id]

    # --- グループ1: ブランドゲート（他グループとAND併用可） ---
    # brandが実質空("-"/空欄/UNKNOWN)の商品はASIN単位でキャッシュされているため、
    # 「実ブランドはbrand列で判定／プレースホルダーはasin列で判定」の2系統をORでつなぐ
    NO_BRAND_SQL = "('', '-', 'unknown')"

    if brandgate_filter == "brandgate_ok":
        query_filter += f"""
            AND (
                (
                    LOWER(TRIM(COALESCE(region_brand, ''))) NOT IN {NO_BRAND_SQL}
                    AND LOWER(region_brand) IN (
                        SELECT LOWER(brand) FROM brand_gate_result
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND brand IS NOT NULL AND status = 'OK'
                    )
                )
                OR
                (
                    LOWER(TRIM(COALESCE(region_brand, ''))) IN {NO_BRAND_SQL}
                    AND asin IN (
                        SELECT asin FROM brand_gate_result
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND asin IS NOT NULL AND status = 'OK'
                    )
                )
            )
        """
        params_base.extend([user_id, marketplace_id, user_id, marketplace_id])

    elif brandgate_filter == "brandgate_approval":
        query_filter += f"""
            AND (
                (
                    LOWER(TRIM(COALESCE(region_brand, ''))) NOT IN {NO_BRAND_SQL}
                    AND LOWER(region_brand) IN (
                        SELECT LOWER(brand) FROM brand_gate_result
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND brand IS NOT NULL AND status = 'APPROVAL'
                    )
                )
                OR
                (
                    LOWER(TRIM(COALESCE(region_brand, ''))) IN {NO_BRAND_SQL}
                    AND asin IN (
                        SELECT asin FROM brand_gate_result
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND asin IS NOT NULL AND status = 'APPROVAL'
                    )
                )
            )
        """
        params_base.extend([user_id, marketplace_id, user_id, marketplace_id])

    elif brandgate_filter == "brandgate_ng":
        query_filter += f"""
            AND (
                (
                    LOWER(TRIM(COALESCE(region_brand, ''))) NOT IN {NO_BRAND_SQL}
                    AND LOWER(region_brand) IN (
                        SELECT LOWER(brand) FROM brand_gate_result
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND brand IS NOT NULL AND status = 'NG'
                    )
                )
                OR
                (
                    LOWER(TRIM(COALESCE(region_brand, ''))) IN {NO_BRAND_SQL}
                    AND asin IN (
                        SELECT asin FROM brand_gate_result
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND asin IS NOT NULL AND status = 'NG'
                    )
                )
            )
        """
        params_base.extend([user_id, marketplace_id, user_id, marketplace_id])

    elif brandgate_filter == "brandgate_unknown":
        query_filter += f"""
            AND (
                (
                    LOWER(TRIM(COALESCE(region_brand, ''))) NOT IN {NO_BRAND_SQL}
                    AND LOWER(region_brand) NOT IN (
                        SELECT LOWER(brand) FROM brand_gate_result
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND brand IS NOT NULL
                    )
                )
                OR
                (
                    LOWER(TRIM(COALESCE(region_brand, ''))) IN {NO_BRAND_SQL}
                    AND asin NOT IN (
                        SELECT asin FROM brand_gate_result
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND asin IS NOT NULL
                    )
                )
            )
        """
        params_base.extend([user_id, marketplace_id, user_id, marketplace_id])

    # --- グループ2: 既出品/未出品ブランド（他グループとAND併用可） ---
    if brand_status_filter == "brand_listed":
        query_filter += """
            AND region_brand IS NOT NULL AND TRIM(region_brand) <> ''
            AND LOWER(TRIM(region_brand)) IN (
                SELECT LOWER(TRIM(region_brand))
                FROM listed_items
                WHERE user_id = %s
                AND region_marketplace_id = %s
                AND LOWER(status) = 'listed'
                AND region_brand IS NOT NULL
                AND TRIM(region_brand) <> ''
            )
        """
        params_base.extend([user_id, marketplace_id])

    elif brand_status_filter == "brand_unlisted":
        query_filter += """
            AND region_brand IS NOT NULL AND TRIM(region_brand) <> ''
            AND LOWER(TRIM(region_brand)) NOT IN (
                SELECT LOWER(TRIM(region_brand))
                FROM listed_items
                WHERE user_id = %s
                AND region_marketplace_id = %s
                AND LOWER(status) = 'listed'
                AND region_brand IS NOT NULL
                AND TRIM(region_brand) <> ''
            )
        """
        params_base.extend([user_id, marketplace_id])

    # --- グループ3: REGIONセラー数（他グループとAND併用可） ---
    if region_seller_filter == "region_single_seller":
        # --- REGIONセラーが合計0～1人（メーカー/権利者本人の可能性があり要注意） ---
        query_filter += """
            AND asin IN (
                SELECT pc.asin
                FROM pricing_cache pc
                WHERE pc.region_marketplace_id = %s
                AND pc.region_offers_json IS NOT NULL
                AND jsonb_array_length(
                    COALESCE(pc.region_offers_json::jsonb -> 'payload' -> 'Offers', '[]'::jsonb)
                ) <= 1
            )
        """
        params_base.append(marketplace_id)

    elif region_seller_filter == "region_two_sellers":
        # --- REGIONセラーが合計2人のみ ---
        query_filter += """
            AND asin IN (
                SELECT pc.asin
                FROM pricing_cache pc
                WHERE pc.region_marketplace_id = %s
                AND pc.region_offers_json IS NOT NULL
                AND jsonb_array_length(
                    COALESCE(pc.region_offers_json::jsonb -> 'payload' -> 'Offers', '[]'::jsonb)
                ) = 2
            )
        """
        params_base.append(marketplace_id)

    elif region_seller_filter == "region_three_plus_sellers":
        # --- REGIONセラーが合計3人以上 ---
        query_filter += """
            AND asin IN (
                SELECT pc.asin
                FROM pricing_cache pc
                WHERE pc.region_marketplace_id = %s
                AND pc.region_offers_json IS NOT NULL
                AND jsonb_array_length(
                    COALESCE(pc.region_offers_json::jsonb -> 'payload' -> 'Offers', '[]'::jsonb)
                ) >= 3
            )
        """
        params_base.append(marketplace_id)

    # --- 本除外：ASINが"B"始まりでない商品（本類はブランド未登録が多くソート条件に合わないため除外） ---
    # psycopg2はクエリ文字列中の%をプレースホルダとして解釈するため、リテラルの%は%%にエスケープする
    if exclude_books:
        query_filter += " AND asin LIKE 'B%%'"

    # --- サイズ制限NG（EMS/FedEx/DHLのどれか1つでも上限を超える商品）：梱包補正後の寸法で判定 ---
    # pricing の INACTIVE(SIZE_LIMIT) 判定（shipping_calc.find_size_limit_hits）と同じ基準。
    # 補正後寸法 = 各辺 + padding_cm（緩衝材・段ボール厚み分の補正。二重補正を避けるため生データに1回だけ加算）
    # 2番目に長い辺 = 3辺合計 − 最長辺 − 最短辺
    # 最長辺+胴回り = 最長辺 + 2×(残り2辺の合計) = 2×(3辺合計) − 最長辺
    size_limits = size_limits or {}
    if ems_ng_only and has_any_size_limit(size_limits):
        padding = float(size_limits.get("padding_cm") or 0.0)
        corrected_l = f"(length_cm + {padding})"
        corrected_w = f"(width_cm + {padding})"
        corrected_h = f"(height_cm + {padding})"
        longest_expr = f"GREATEST({corrected_l}, {corrected_w}, {corrected_h})"
        shortest_expr = f"LEAST({corrected_l}, {corrected_w}, {corrected_h})"
        total_expr = f"({corrected_l} + {corrected_w} + {corrected_h})"
        measured_expr = {
            "longest": longest_expr,
            "second": f"({total_expr} - {longest_expr} - {shortest_expr})",
            "girth": f"(2 * {total_expr} - {longest_expr})",
        }

        ng_conditions = []
        for _carrier, kind, col in CARRIER_LIMIT_FIELDS:
            limit = size_limits.get(col)
            if limit is not None:
                ng_conditions.append(f"{measured_expr[kind]} > {float(limit)}")

        query_filter += f"""
            AND length_cm IS NOT NULL AND width_cm IS NOT NULL AND height_cm IS NOT NULL
            AND ({' OR '.join(ng_conditions)})
        """

    # --- 長尺絞り込み（最長辺 length_cm が指定値以上/以下） ---
    if length_cm_value is not None:
        op_sql = "<=" if length_cm_op == "lte" else ">="
        query_filter += f" AND length_cm IS NOT NULL AND length_cm {op_sql} %s"
        params_base.append(float(length_cm_value))

    # --- カテゴリー別手数料率が使われている商品だけ（値段の計算で保存した catfee_product_type がある行） ---
    if catfee_only:
        query_filter += " AND catfee_product_type IS NOT NULL"

    # --- 独自設定の絞り込み（プルダウンで1つだけ選ぶ） ---
    if override_filter == "weight":
        query_filter += " AND override_weight_class IS NOT NULL"
    elif override_filter == "price":
        query_filter += " AND override_price IS NOT NULL"
    elif override_filter == "quantity":
        query_filter += " AND override_quantity IS NOT NULL"
    elif override_filter == "stock_zero":
        query_filter += " AND override_stock_zero IS NOT NULL"

    if info_status != "all":
        query_filter += " AND information_status = %s"
        params_base.append(info_status)

    # --- INACTIVE理由での絞り込み ---
    if reason and reason != "all":
        query_filter += " AND inactive_reason = %s"
        params_base.append(reason)

    if keyword:
        query_filter += """
            AND (
                asin ILIKE %s
                OR sku ILIKE %s
                OR home_title ILIKE %s
                OR home_brand ILIKE %s
                OR home_manufacturer ILIKE %s
                OR region_brand ILIKE %s
                OR region_manufacturer ILIKE %s
            )
        """
        params_base.extend([
            f"%{keyword}%",
            f"%{keyword}%",
            f"%{keyword}%",
            f"%{keyword}%",
            f"%{keyword}%",
            f"%{keyword}%",
            f"%{keyword}%"
        ])

    return query_filter, params_base

# --- ▼ SECTION 05: 共通 Listing取得処理（status別） ▼ ---
def _get_listing_by_status(user_id, country_code, status_value, sort="created_desc", info_status="all", page=1, limit=100, keyword="", reason="all", brandgate_filter="all", brand_status_filter="all", region_seller_filter="all", exclude_books=False, override_filter="all", ems_ng_only=False, length_cm_value=None, length_cm_op="gte", catfee_only=False):
    # --- marketplace_id + timezone取得 ---
    conn_mid = get_conn("a_marketplaces.db")
    cur_mid = conn_mid.cursor()

    cur_mid.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))
    row_mid = cur_mid.fetchone()

    cur_mid.execute("""
        SELECT timezone, country_code
        FROM marketplaces
        WHERE user_id = %s
        AND home_flag = 1
        LIMIT 1
    """, (user_id,))
    row_tz = cur_mid.fetchone()

    HOME_COUNTRY = row_tz["country_code"] if row_tz else None

    conn_mid.close()

    if not row_mid:
        return None, 0, 0, "marketplace_id not found"

    marketplace_id = row_mid["marketplace_id"]

    timezone = row_tz["timezone"] if row_tz else "UTC"

    db_name = f"a_{country_code.lower()}_listed_items.db"

    try:
        conn = get_conn("listed_items") 
    except FileNotFoundError:
        return None, 0, 0, "DB not found: listed_items"

    cur = conn.cursor() 

    offset = (page - 1) * limit  

    # 標準ソート登録日順       
    order_by = "created_at DESC"

    # ソート種類       
    if sort == "created_asc":               # 登録日
        order_by = "created_at ASC"
    elif sort == "updated_asc":             # 更新日
        order_by = "updated_at ASC"
    elif sort == "updated_desc":
        order_by = "updated_at DESC"    
    elif sort == "brand_asc":               # ブランド名
        order_by = "home_brand ASC NULLS LAST"
    elif sort == "brand_desc":
        order_by = "home_brand DESC NULLS LAST"       
    elif sort == "price_asc":               # 価格
        order_by = "final_price ASC NULLS LAST"
    elif sort == "price_desc":
        order_by = "final_price DESC NULLS LAST"
    elif sort == "weight_asc":              # 請求重量
        order_by = "billable_weight_kg ASC NULLS LAST"
    elif sort == "weight_desc":
        order_by = "billable_weight_kg DESC NULLS LAST"  

    if info_status == "INACTIVE" and sort == "created_desc":
        order_by = """
            CASE
                WHEN inactive_reason = 'BLACKLIST' THEN 1
                WHEN inactive_reason = 'NG_WORD' THEN 1
                WHEN inactive_reason = 'COMPETITOR_RATIO' THEN 2
                WHEN inactive_reason = 'NO_PRICE' THEN 3
                WHEN inactive_reason = 'Setting MAX_PRICE' THEN 4
                WHEN inactive_reason = 'NO_CATALOG' THEN 5
                WHEN inactive_reason = 'HOME_NOT_FOUND' THEN 6
                WHEN inactive_reason = 'REGION_NOT_FOUND' THEN 6
                WHEN inactive_reason = 'HOME_PRICE_NOT_FOUND' THEN 7
                WHEN inactive_reason = 'REGION_PRICE_NOT_FOUND' THEN 7
                WHEN inactive_reason = 'HOME_NO_OFFERS' THEN 8
                WHEN inactive_reason = 'PRICE_PENDING' THEN 9
                WHEN inactive_reason IS NULL OR inactive_reason = '' THEN 10
                WHEN inactive_reason IS NULL OR inactive_reason = '' THEN 6
                ELSE 99
            END,
            created_at DESC
        """       

    # --- サイズ制限NG絞り込み用：配送先国のキャリア別サイズ上限を取得（チェック時のみDBアクセス） ---
    size_limits = get_ems_limits(user_id, country_code) if ems_ng_only else None

    # --- フィルタ条件 ---
    query_filter, params_base = _build_listing_query_filter(
        status_value, user_id, marketplace_id,
        info_status=info_status, reason=reason, keyword=keyword,
        brandgate_filter=brandgate_filter, brand_status_filter=brand_status_filter, region_seller_filter=region_seller_filter,
        exclude_books=exclude_books, override_filter=override_filter,
        ems_ng_only=ems_ng_only, size_limits=size_limits,
        length_cm_value=length_cm_value, length_cm_op=length_cm_op,
        catfee_only=catfee_only
    )

    # --- データ取得 ---
    params_data = params_base + [limit, offset]

    cur.execute(f"""
        SELECT
            asin, sku,
            home_marketplace_id,
            first_try_count,
            hm.country_code AS home_country_code,
            rm.country_code AS region_country_code,
            COALESCE(home_title, '') AS home_title,
            COALESCE(home_brand, '') AS home_brand,
            COALESCE(image_url, '') AS image_url,
            length_cm,
            width_cm,
            height_cm,
            actual_weight_kg,
            volumetric_weight_kg,
            billable_weight_kg,
            COALESCE(home_price, NULL) AS home_price,
            COALESCE(region_price, NULL) AS region_price,
            COALESCE(final_price, NULL) AS final_price,
            COALESCE(override_price, NULL) AS override_price,
            override_weight_class,
            override_stock_zero,
            override_quantity,
            COALESCE(profit_rate, NULL) AS profit_rate,
            COALESCE(min_price, NULL) AS min_price,
            COALESCE(max_price, NULL) AS max_price,
            COALESCE(raw_min_price, NULL) AS raw_min_price,
            catfee_product_type,
            catfee_fee_rate,
            catfee_min_profit_rate,
            COALESCE(region_brand, '') AS region_brand,
            COALESCE(region_manufacturer, '') AS region_manufacturer,
            COALESCE(region_title, '') AS region_title,
            COALESCE(information_status, '') AS information_status,
            COALESCE(listing_status, '') AS listing_status,
            COALESCE(inactive_reason, '') AS inactive_reason,
            li.updated_at,
            li.created_at
        FROM listed_items li

        LEFT JOIN marketplaces_master hm
            ON li.home_marketplace_id = hm.marketplace_id

        LEFT JOIN marketplaces_master rm
            ON li.region_marketplace_id = rm.marketplace_id
        WHERE LOWER(li.status) = %s
        AND li.user_id = %s
        {query_filter}
        ORDER BY {order_by}
        LIMIT %s OFFSET %s
    """, params_data)

    rows = cur.fetchall()

    # --- 件数取得 ---
    cur.execute(f"""
        SELECT COUNT(*) AS count
        FROM listed_items
        WHERE LOWER(status) = %s
        AND user_id = %s
        {query_filter}
    """, params_base)

    total_count = cur.fetchone()["count"]

    # --- ▼ 登録総数（絞り込み無視・Pre/ALL全体件数） ▼ ---
    cur.execute("""
        SELECT COUNT(*) AS count
        FROM listed_items
        WHERE LOWER(status) = %s
        AND user_id = %s
        AND region_marketplace_id = %s
    """, (status_value, user_id, marketplace_id))

    grand_total_count = cur.fetchone()["count"]

    # --- ▼ 出品実績ブランド（未出品ブランド警告用） ▼ ---
    cur.execute("""
        SELECT DISTINCT LOWER(TRIM(region_brand)) AS brand
        FROM listed_items
        WHERE user_id = %s
        AND region_marketplace_id = %s
        AND LOWER(status) = 'listed'
        AND region_brand IS NOT NULL
        AND TRIM(region_brand) <> ''
    """, (user_id, marketplace_id))

    LISTED_BRAND_SET = {r["brand"] for r in cur.fetchall()}

    conn.close()

    result = []

    black_asin_set = set()
    black_brand_set = set()  

    conn_bl = get_conn("a_all_blacklist_asin.db")
    cur_bl = conn_bl.cursor()         

    cur_bl.execute("""
        SELECT asin
        FROM blacklist_asin
        WHERE user_id = %s
        AND region_marketplace_id = %s
    """, (user_id, marketplace_id)) 

    black_asin_set = {
        str(r["asin"]).strip().lower()
        for r in cur_bl.fetchall()
    }

    conn_bl.close()
    
    conn_brand = get_conn(f"a_{country_code}_blacklist_brand.db") 
    cur_brand = conn_brand.cursor()  

    cur_brand.execute("""  
        SELECT brand
        FROM blacklist_brand
        WHERE user_id = %s
        AND region_marketplace_id = %s
    """, (user_id, marketplace_id))

    black_brand_set = {  
        str(r["brand"]).strip().lower()
        for r in cur_brand.fetchall()
    }

    conn_brand.close()     

    RETAIL_SELLER_IDS = get_retail_seller_ids()

    SHIPPING_CONFIG = get_shipping_config(user_id) 

    SHIPPING_RATE_ROWS = get_shipping_rate(user_id, marketplace_id)

    # --- ページに表示する分（rows）のASINだけに絞る ---
    # 以前はmarketplace全件（8000〜20000件規模）を毎回丸ごと読んでいたが、
    # 実際に使うのはこのページ分（最大limit件）のみのため、asin=ANY(%s)で絞り込む
    page_asins = [r["asin"] for r in rows]

    PRICING_CACHE_ROWS = {}
    CATALOG_CACHE_ROWS = {}

    if page_asins:
        conn_cache = get_conn("a_pricing_cache.db")
        cur_cache = conn_cache.cursor()

        cur_cache.execute("""
            SELECT
                asin,
                home_offers_json,
                region_offers_json
            FROM pricing_cache
            WHERE region_marketplace_id = %s
            AND asin = ANY(%s)
        """, (marketplace_id, page_asins))

        PRICING_CACHE_ROWS = {
            r["asin"]: r
            for r in cur_cache.fetchall()
        }

        conn_cache.close()

        conn_cat = get_conn("a_catalog_cache.db")
        cur_cat = conn_cat.cursor()

        cur_cat.execute("""
            SELECT
                asin,
                home_raw_json,
                region_raw_json
            FROM catalog_cache
            WHERE region_marketplace_id = %s
            AND asin = ANY(%s)
        """, (marketplace_id, page_asins))

        CATALOG_CACHE_ROWS = {
            r["asin"]: r
            for r in cur_cat.fetchall()
        }

        conn_cat.close()

    conn_mst = get_conn("a_marketplaces_master.db")
    cur_mst = conn_mst.cursor()

    cur_mst.execute("""
        SELECT host
        FROM marketplaces_master
        WHERE marketplace_id = %s
        LIMIT 1
    """, (marketplace_id,))

    row_region = cur_mst.fetchone()

    row_home = None

    if rows:
        cur_mst.execute("""
            SELECT host
            FROM marketplaces_master
            WHERE marketplace_id = %s
            LIMIT 1
        """, (rows[0]["home_marketplace_id"],)) 

        row_home = cur_mst.fetchone() 

    conn_mst.close()

    MARKETPLACE_HOST = row_region["host"] if row_region else None
    HOME_MARKETPLACE_HOST = row_home["host"] if row_home else None

    OFFER_FILTER_RULES = _get_offer_filter_rules(user_id, "ALL")

    OFFER_FILTER_RULES["home_country"] = HOME_COUNTRY

    PRICING_MASTER_RULES = get_pricing_master_rule(user_id=user_id, country_code=country_code) 

    conn_acc = get_conn("a_account_master.db")

    cur_acc = conn_acc.cursor()

    cur_acc.execute("""
        SELECT account_seller_id
        FROM account_master
        WHERE user_id = %s
        AND country_code = %s
        LIMIT 1
    """, (user_id, country_code))

    acc = cur_acc.fetchone()

    conn_acc.close()

    ACCOUNT_SELLER_ID = acc["account_seller_id"] if acc else None    

    conn_bg = get_conn("a_brand_gate_result.db")
    cur_bg = conn_bg.cursor()

    cur_bg.execute("""
        SELECT brand, asin, status, reason
        FROM brand_gate_result
        WHERE user_id = %s
        AND region_marketplace_id = %s
    """, (user_id, marketplace_id))

    BRAND_GATE_MAP = {}
    ASIN_GATE_MAP = {}

    for r in cur_bg.fetchall():
        if r["brand"]:
            BRAND_GATE_MAP[str(r["brand"]).strip().lower()] = r
        elif r["asin"]:
            ASIN_GATE_MAP[r["asin"]] = r

    conn_bg.close()

    conn_ps = get_conn("a_pricing_settings.db")
    cur_ps = conn_ps.cursor()

    cur_ps.execute("""
        SELECT seller_id, shipping_amount
        FROM shipping_override_master
        WHERE marketplace_id = %s
    """, (marketplace_id,))

    SHIPPING_OVERRIDE_SET = set()
    SHIPPING_OVERRIDE_SELLER_ONLY = set()
    for r in cur_ps.fetchall():
        if r["shipping_amount"] is None:
            SHIPPING_OVERRIDE_SELLER_ONLY.add(r["seller_id"])
        else:
            SHIPPING_OVERRIDE_SET.add((r["seller_id"], float(r["shipping_amount"])))

    conn_ps.close()

    for row in rows:
        result.append(
            _build_listing_row_with_shipping(
                row,
                user_id,
                marketplace_id,
                country_code,
                timezone,
                black_asin_set,
                black_brand_set,
                RETAIL_SELLER_IDS=RETAIL_SELLER_IDS,
                SHIPPING_CONFIG=SHIPPING_CONFIG,
                SHIPPING_RATE_ROWS=SHIPPING_RATE_ROWS,
                PRICING_CACHE_ROWS=PRICING_CACHE_ROWS,
                CATALOG_CACHE_ROWS=CATALOG_CACHE_ROWS,
                MARKETPLACE_HOST=MARKETPLACE_HOST,
                HOME_MARKETPLACE_HOST=HOME_MARKETPLACE_HOST,
                OFFER_FILTER_RULES=OFFER_FILTER_RULES,
                PRICING_MASTER_RULES=PRICING_MASTER_RULES,
                ACCOUNT_SELLER_ID=ACCOUNT_SELLER_ID,
                BRAND_GATE_MAP=BRAND_GATE_MAP,
                ASIN_GATE_MAP=ASIN_GATE_MAP,
                SHIPPING_OVERRIDE_SET=SHIPPING_OVERRIDE_SET,
                SHIPPING_OVERRIDE_SELLER_ONLY=SHIPPING_OVERRIDE_SELLER_ONLY,
                LISTED_BRAND_SET=LISTED_BRAND_SET
            )
        )
        
    return result, total_count, grand_total_count, None

# --- ▼ SECTION 06: Pre Listing 取得処理 ▼ ---
@listing_bp.route("/get_prelisting", methods=["GET"])
def get_prelisting():
    try:
        keyword = (request.args.get("keyword") or "").strip().lower()
        keyword = re.sub(r"[ 　]+", "", keyword)   # スペース削除
        keyword = re.sub(r"[^a-z0-9ぁ-んァ-ン一-龥]", "", keyword)  # 記号削除

        country_code = (request.args.get("country_code") or "").strip().lower()
        user_id = request.args.get("user_id") or session.get("user_id")

        if not country_code:
            return jsonify({"status": "error", "message": "country_code is required"}), 400

        sort = request.args.get("sort") or "created_desc"
        brandgate_filter = request.args.get("brandgate") or "all"
        brand_status_filter = request.args.get("brand_status") or "all"
        region_seller_filter = request.args.get("region_seller") or "all"
        exclude_books = (request.args.get("exclude_books") or "0") == "1"
        ems_ng_only = (request.args.get("ems_ng_only") or "0") == "1"
        catfee_only = (request.args.get("catfee_only") or "0") == "1"

        info_status = request.args.get("info_status") or "all"
        reason = request.args.get("reason") or "all"

        page = int(request.args.get("page") or 1)
        keyword = request.args.get("keyword") or ""
        rows, total_count, grand_total_count, err = _get_listing_by_status(user_id, country_code, "pre", sort, info_status, page=page, keyword=keyword, reason=reason, brandgate_filter=brandgate_filter, brand_status_filter=brand_status_filter, region_seller_filter=region_seller_filter, exclude_books=exclude_books, ems_ng_only=ems_ng_only, catfee_only=catfee_only)

        if err:
            return jsonify({"status": "error", "message": err}), 400

        return jsonify({"status": "success", "pre": rows, "total_count": total_count, "grand_total_count": grand_total_count})

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500

# --- ▼ SECTION 06-1: リーサルウエポン（Pre絞込み条件の規定登録・復元） ▼ ---
@listing_bp.route("/lethal_weapon/save", methods=["POST"])
def save_lethal_weapon_preset():
    try:
        user_id = session.get("user_id")
        if not user_id:
            return jsonify({"status": "error", "message": "not logged in"}), 401

        body = request.get_json(force=True) or {}
        filters = body.get("filters") or {}
        filters_json = json.dumps(filters, ensure_ascii=False)
        now_utc = datetime.utcnow().isoformat()

        conn = get_conn("a_lethal_weapon_preset.db")
        cur = conn.cursor()

        cur.execute("""
            INSERT INTO lethal_weapon_preset (user_id, filters_json, created_at, updated_at)
            SELECT %s, %s, %s, %s
            WHERE NOT EXISTS (
                SELECT 1 FROM lethal_weapon_preset WHERE user_id = %s
            )
        """, (user_id, filters_json, now_utc, now_utc, user_id))

        cur.execute("""
            UPDATE lethal_weapon_preset
            SET filters_json = %s, updated_at = %s
            WHERE user_id = %s
        """, (filters_json, now_utc, user_id))

        conn.commit()
        conn.close()

        return jsonify({"status": "success"})

    except Exception as e:
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500

@listing_bp.route("/lethal_weapon/load", methods=["GET"])
def load_lethal_weapon_preset():
    try:
        user_id = request.args.get("user_id") or session.get("user_id")
        if not user_id:
            return jsonify({"status": "error", "message": "not logged in"}), 401

        conn = get_conn("a_lethal_weapon_preset.db")
        cur = conn.cursor()
        cur.execute("SELECT filters_json FROM lethal_weapon_preset WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        conn.close()

        filters = json.loads(row["filters_json"]) if row and row["filters_json"] else {}
        return jsonify({"status": "success", "filters": filters})

    except Exception as e:
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500

# --- ▼ SECTION 07: Pre → ALL 移動処理 ▼ ---
@listing_bp.route("/get_alllisting", methods=["GET"])
def get_alllisting():
    try:
        country_code = (request.args.get("country_code") or "").strip().lower()
        user_id = request.args.get("user_id") or session.get("user_id")

        if not country_code:
            return jsonify({"status": "error", "message": "country_code is required"}), 400

        sort = request.args.get("sort") or "created_desc"
        brandgate_filter = request.args.get("brandgate") or "all"
        region_seller_filter = request.args.get("region_seller") or "all"
        exclude_books = (request.args.get("exclude_books") or "0") == "1"
        override_filter = request.args.get("override_filter") or "all"
        ems_ng_only = (request.args.get("ems_ng_only") or "0") == "1"
        catfee_only = (request.args.get("catfee_only") or "0") == "1"

        length_cm_value_raw = request.args.get("length_cm_value") or ""
        length_cm_value = float(length_cm_value_raw) if length_cm_value_raw.strip() != "" else None
        length_cm_op = request.args.get("length_cm_op") or "gte"

        info_status = request.args.get("info_status") or "all"
        reason = request.args.get("reason") or "all"

        page = int(request.args.get("page") or 1)
        keyword = request.args.get("keyword") or ""
        rows, total_count, grand_total_count, err = _get_listing_by_status(user_id, country_code, "listed", sort, info_status, page=page, keyword=keyword, reason=reason, brandgate_filter=brandgate_filter, region_seller_filter=region_seller_filter, exclude_books=exclude_books, override_filter=override_filter, ems_ng_only=ems_ng_only, length_cm_value=length_cm_value, length_cm_op=length_cm_op, catfee_only=catfee_only)

        if err:
            return jsonify({"status": "error", "message": err}), 400

        return jsonify({"status": "success", "all": rows, "total_count": total_count, "grand_total_count": grand_total_count})
        

    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

# --- ▼ SECTION 08: Listing DB検索（Pre / All 共通） ▼ ---
@listing_bp.route("/search_listing", methods=["GET"])
def search_listing():

    try:
        country_code = (request.args.get("country_code") or "").strip().lower()
        user_id = request.args.get("user_id") or session.get("user_id")

        mode = request.args.get("mode")
        keyword = (request.args.get("keyword") or "").strip()
        detail = request.args.get("detail") == "true"

        sort = request.args.get("sort") or "created_desc"  
     
        # 標準ソート登録日順       
        order_by = "li.created_at DESC"

        # ソート種類       
        if sort == "created_asc":               # 登録日
            order_by = "li.created_at ASC"
        elif sort == "brand_asc":               # ブランド名
            order_by = "li.region_brand ASC NULLS LAST"
        elif sort == "brand_desc":
            order_by = "li.region_brand DESC NULLS LAST"        
        elif sort == "price_asc":               # 価格
            order_by = "li.final_price ASC NULLS LAST"
        elif sort == "price_desc":
            order_by = "li.final_price DESC NULLS LAST"
        elif sort == "weight_asc":              # 請求重量
            order_by = "li.billable_weight_kg ASC NULLS LAST"
        elif sort == "weight_desc":
            order_by = "li.billable_weight_kg DESC NULLS LAST"
          

        status_value = "pre" if mode == "pre" else "listed"
        
        db_name = f"a_{country_code}_listed_items.db" 

        try:
            conn = get_conn(db_name) 
        except FileNotFoundError:
            return jsonify({"status": "error", "message": f"DB not found: {db_name}"}), 500 

        cur = conn.cursor()


        if detail:

            info_status = request.args.get("info_status") or "all"

            query_filter = ""
            params = [
                user_id,
                status_value,
                f"%{keyword}%",
                f"%{keyword}%",
                f"%{keyword}%",
                f"%{keyword}%",
                f"%{keyword}%",
                f"%{keyword}%",
                f"%{keyword}%"
            ]

            if info_status != "all":
                query_filter = " AND information_status = %s"
                params.append(info_status)

            reason = request.args.get("reason") or "all"
            if reason != "all":
                query_filter += " AND inactive_reason = %s"
                params.append(reason)

            cur.execute(f"""
                SELECT li.*,
                    hm.country_code AS home_country_code,
                    rm.country_code AS region_country_code
                FROM listed_items li
                LEFT JOIN marketplaces_master hm
                    ON li.home_marketplace_id = hm.marketplace_id
                LEFT JOIN marketplaces_master rm
                    ON li.region_marketplace_id = rm.marketplace_id
                WHERE li.user_id = %s
                AND LOWER(li.status) = %s
                AND (
                    LOWER(li.asin) LIKE LOWER(%s)
                    OR LOWER(li.sku) LIKE LOWER(%s)
                    OR LOWER(li.home_title) LIKE LOWER(%s)
                    OR LOWER(li.home_brand) LIKE LOWER(%s)
                    OR LOWER(li.region_title) LIKE LOWER(%s)
                    OR LOWER(li.region_brand) LIKE LOWER(%s)
                    OR LOWER(li.region_manufacturer) LIKE LOWER(%s)
                )
                {query_filter}
                ORDER BY {order_by}
                LIMIT 200
            """, params)            

        else:

            info_status = request.args.get("info_status") or "all"

            query_filter = ""
            params = [
                user_id,
                status_value,
                f"%{keyword}%"
            ]

            if info_status != "all":
                query_filter = " AND information_status = %s"
                params.append(info_status)

            reason = request.args.get("reason") or "all"
            if reason != "all":
                query_filter += " AND inactive_reason = %s"
                params.append(reason)

            cur.execute(f"""
                SELECT li.*,
                    hm.country_code AS home_country_code,
                    rm.country_code AS region_country_code
                FROM listed_items li
                LEFT JOIN marketplaces_master hm
                    ON li.home_marketplace_id = hm.marketplace_id
                LEFT JOIN marketplaces_master rm
                    ON li.region_marketplace_id = rm.marketplace_id
                WHERE li.user_id = %s
                AND LOWER(li.status) = %s
                AND li.asin LIKE %s
                {query_filter}
                ORDER BY {order_by}
                LIMIT 200
            """, params)

        rows = cur.fetchall()
        conn.close()

        conn_m = get_conn("a_marketplaces.db") 
        cur_m = conn_m.cursor() 

        cur_m.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id=%s AND UPPER(country_code)=UPPER(%s)
            LIMIT 1
        """, (user_id, country_code))
        r = cur_m.fetchone()
        marketplace_id = r["marketplace_id"] if r else None 

        cur_m.execute("""
            SELECT timezone
            FROM marketplaces
            WHERE user_id=%s AND UPPER(country_code)=UPPER(%s)
            LIMIT 1
        """, (user_id, country_code))
        r_tz = cur_m.fetchone()
        timezone = r_tz["timezone"] if r_tz else "UTC"

        cur_m.execute("""
            SELECT timezone, country_code
            FROM marketplaces
            WHERE user_id = %s
            AND home_flag = 1
            LIMIT 1
        """, (user_id,))
        row_tz_home = cur_m.fetchone()

        HOME_COUNTRY = row_tz_home["country_code"] if row_tz_home else None
        
        conn_m.close()

        black_asin_set = set()
        black_brand_set = set()

        conn_bl = get_conn("a_all_blacklist_asin.db")
        cur_bl = conn_bl.cursor()

        cur_bl.execute("""
            SELECT asin
            FROM blacklist_asin
            WHERE user_id = %s
            AND region_marketplace_id = %s
        """, (user_id, marketplace_id))

        black_asin_set = {
            str(r["asin"]).strip().lower()
            for r in cur_bl.fetchall()
        }

        conn_bl.close()

        conn_brand = get_conn(f"a_{country_code}_blacklist_brand.db")
        cur_brand = conn_brand.cursor()

        cur_brand.execute("""
            SELECT brand
            FROM blacklist_brand
            WHERE user_id = %s
            AND region_marketplace_id = %s
        """, (user_id, marketplace_id))

        black_brand_set = {
            str(r["brand"]).strip().lower()
            for r in cur_brand.fetchall()
        }

        conn_brand.close()

        RETAIL_SELLER_IDS = get_retail_seller_ids()

        SHIPPING_CONFIG = get_shipping_config(user_id) 
        
        SHIPPING_RATE_ROWS = get_shipping_rate(user_id, marketplace_id)        

        # --- 検索結果（rows、最大200件）のASINだけに絞る（marketplace全件走査を回避） ---
        page_asins = [r["asin"] for r in rows]

        PRICING_CACHE_ROWS = {}
        CATALOG_CACHE_ROWS = {}

        if page_asins:
            conn_cache = get_conn("a_pricing_cache.db")
            cur_cache = conn_cache.cursor()

            cur_cache.execute("""
                SELECT
                    asin,
                    home_offers_json,
                    region_offers_json
                FROM pricing_cache
                WHERE region_marketplace_id = %s
                AND asin = ANY(%s)
            """, (marketplace_id, page_asins))

            PRICING_CACHE_ROWS = {
                r["asin"]: r
                for r in cur_cache.fetchall()
            }

            conn_cache.close()

            conn_cat = get_conn("a_catalog_cache.db")
            cur_cat = conn_cat.cursor()

            cur_cat.execute("""
                SELECT
                    asin,
                    home_raw_json,
                    region_raw_json
                FROM catalog_cache
                WHERE region_marketplace_id = %s
                AND asin = ANY(%s)
            """, (marketplace_id, page_asins))

            CATALOG_CACHE_ROWS = {
                r["asin"]: r
                for r in cur_cat.fetchall()
            }

            conn_cat.close()

        conn_mst = get_conn("a_marketplaces_master.db")
        cur_mst = conn_mst.cursor()

        cur_mst.execute("""
            SELECT host
            FROM marketplaces_master
            WHERE marketplace_id = %s
            LIMIT 1
        """, (marketplace_id,))

        row_region = cur_mst.fetchone()

        row_home = None

        if rows:
            cur_mst.execute("""
                SELECT host
                FROM marketplaces_master
                WHERE marketplace_id = %s
                LIMIT 1
            """, (rows[0]["home_marketplace_id"],))

            row_home = cur_mst.fetchone()

        conn_mst.close()

        MARKETPLACE_HOST = row_region["host"] if row_region else None
        HOME_MARKETPLACE_HOST = row_home["host"] if row_home else None

        OFFER_FILTER_RULES = _get_offer_filter_rules(user_id, "ALL")
        OFFER_FILTER_RULES["home_country"] = HOME_COUNTRY

        PRICING_MASTER_RULES = get_pricing_master_rule(user_id=user_id, country_code=country_code) 

        conn_acc = get_conn("a_account_master.db")
        cur_acc = conn_acc.cursor()

        cur_acc.execute("""
            SELECT account_seller_id
            FROM account_master
            WHERE user_id = %s
            AND country_code = %s
            LIMIT 1
        """, (user_id, country_code))

        acc = cur_acc.fetchone()

        conn_acc.close()

        ACCOUNT_SELLER_ID = acc["account_seller_id"] if acc else None

        conn_bg = get_conn("a_brand_gate_result.db")
        cur_bg = conn_bg.cursor()

        cur_bg.execute("""
            SELECT brand, asin, status, reason
            FROM brand_gate_result
            WHERE user_id = %s
            AND region_marketplace_id = %s
        """, (user_id, marketplace_id))

        BRAND_GATE_MAP = {}
        ASIN_GATE_MAP = {}

        for r in cur_bg.fetchall():
            if r["brand"]:
                BRAND_GATE_MAP[str(r["brand"]).strip().lower()] = r
            elif r["asin"]:
                ASIN_GATE_MAP[r["asin"]] = r

        conn_bg.close()

        result = []
        for row in rows:
            result.append(
                _build_listing_row_with_shipping(
                    row,
                    user_id,
                    marketplace_id,
                    country_code,
                    timezone,
                    black_asin_set,
                    black_brand_set,
                    RETAIL_SELLER_IDS=RETAIL_SELLER_IDS,
                    SHIPPING_CONFIG=SHIPPING_CONFIG,
                    SHIPPING_RATE_ROWS=SHIPPING_RATE_ROWS,
                    PRICING_CACHE_ROWS=PRICING_CACHE_ROWS,
                    CATALOG_CACHE_ROWS=CATALOG_CACHE_ROWS,
                    MARKETPLACE_HOST=MARKETPLACE_HOST,
                    HOME_MARKETPLACE_HOST=HOME_MARKETPLACE_HOST,
                    OFFER_FILTER_RULES=OFFER_FILTER_RULES,
                    PRICING_MASTER_RULES=PRICING_MASTER_RULES,
                    ACCOUNT_SELLER_ID=ACCOUNT_SELLER_ID,
                    BRAND_GATE_MAP=BRAND_GATE_MAP,
                    ASIN_GATE_MAP=ASIN_GATE_MAP
                )
            )

        return jsonify(result)

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500

# --- ▼ SECTION 09: UI表示用（APIは叩かない / DB参照＋画像補完のみ） ▼ ---
@listing_bp.post("/fetch_item_info")
def fetch_item_info():
    data = request.get_json(force=True)

    asin   = (data.get("asin") or "").strip().upper()
    country_code = (data.get("country_code") or "").strip().lower()

    if not asin or not country_code:
        return jsonify({"status": "error", "message": "asin and country_code required"}), 400

    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"status": "error", "message": "not logged in"}), 401

    # --- region 正当性チェック（user_id ベース） ---
    conn_market = get_conn("a_marketplaces.db")
    cur_market = conn_market.cursor()
    cur_market.execute(
        "SELECT country_code FROM marketplaces WHERE user_id = %s", (user_id,)
    )
    valid_country_codes = [str(r[0]).strip().lower() for r in cur_market.fetchall()]
    conn_market.close()

    if country_code not in valid_country_codes:
        return jsonify({
            "status": "error",
            "message": f"Invalid country_code: {country_code}"
        }), 400

    # --- listed_items DB 読み込み ---
    db_name = f"a_{country_code}_listed_items.db"  

    try:
        conn = get_conn(db_name) 
    except FileNotFoundError:
        return jsonify({"status": "error", "message": f"DB not found: {db_name}"}), 500

    cur = conn.cursor() 

    cur.execute("""
        SELECT
            home_brand,
            home_title,
            length_cm,
            width_cm,
            height_cm,
            actual_weight_kg
        FROM listed_items
        WHERE asin = %s AND user_id = %s
    """, (asin, user_id))
    row = cur.fetchone()
    conn.close()

    ui_home_brand = ""
    ui_home_title = ""
    ui_length_cm = None
    ui_width_cm = None
    ui_height_cm = None
    ui_actual_weight_kg = None

    if row:
        (
            ui_home_brand,
            ui_home_title,
            ui_length_cm,
            ui_width_cm,
            ui_height_cm,
            ui_actual_weight_kg,
        ) = row

    # --- REGION 画像補完（catalog とは別ルート） ---
    extractor = CatalogImageExtractor(
        user_id=user_id,
        country_code=country_code.upper()
    )
    region_image_url = extractor.get_image_url(asin) or ""

    # --- REGION 情報更新（画像のみ） ---
    region_data = {
        "image_url": region_image_url,
    }

    update_region_info(
        asin=asin,
        user_id=user_id,
        catalog_data=region_data,
        country_code=country_code
    )

    # --- UI 返却 ---
    return jsonify({
        "status": "ok",
        "asin": asin,
        "home_brand": ui_home_brand,
        "home_title": ui_home_title,
        "image_url": region_image_url,
        "length_cm": ui_length_cm,
        "width_cm": ui_width_cm,
        "height_cm": ui_height_cm,
        "actual_weight_kg": ui_actual_weight_kg,
    })

# --- ▼ SECTION 10: Delete Listing DBリストから削除処理 ▼ ---
@listing_bp.route("/delete_item", methods=["POST"])
def delete_item():
    """Pre/ALL Listing から ASIN単体削除 + cache同期削除（ユーザー別処理版）"""

    data = request.get_json()

    asin = data.get("asin")
    sku  = data.get("sku")

    # --- list対応 ---
    if isinstance(sku, list):
        sku = sku[0]

    # --- 文字列 ['SKU'] 対応 ---
    if isinstance(sku, str) and sku.startswith("["):
        sku = sku.strip("[]'\"")

    asin = (asin or "").strip()
    sku  = (sku or "").strip()
    
    country_code = (data.get("country_code") or "").strip().lower() 
    user_id = session.get("user_id")     

    # status判定（pre / all）
    status = "listed" if (data.get("status") or "").lower() == "all" else "pre"

    # --- Amazon削除API（ALLのみ） ---
    if status == "listed":

        conn = get_conn("a_marketplaces.db")
        cur = conn.cursor()

        cur.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id=%s AND UPPER(country_code)=UPPER(%s)
        """, (user_id, country_code))

        row = cur.fetchone()
        conn.close()

        if row and sku:

            marketplace_id = row["marketplace_id"]

            delete_listing_item(
                user_id=user_id,
                country_code=country_code,
                marketplace_id=marketplace_id,
                seller_sku=sku
            )
            
    try:
        # ============================================================
        # ★ listed_items 削除処理（ユーザーID条件を追加） 
        # ============================================================
        db_name = f"a_{country_code}_listed_items.db"

        try:
            conn = get_conn(db_name) 
        except FileNotFoundError:
            return jsonify({"status": "error", "message": f"database not found: {db_name}"}), 500

        cur = conn.cursor()         

        if sku:
            cur.execute("""
                DELETE FROM listed_items
                WHERE asin=%s AND sku=%s AND user_id=%s      
            """, (asin, sku, user_id))
        else:
            cur.execute("""
                DELETE FROM listed_items
                WHERE asin=%s AND user_id=%s     
            """, (asin, user_id))

        deleted_main = cur.rowcount
        conn.commit()
        conn.close()

        return jsonify({
            "status": "success",
            "asin": asin,
            "sku": sku
        })

    except Exception as e:
        print("[ERR] delete_item failed:", e)
        print(traceback.format_exc())
        return jsonify({"status": "error", "message": str(e)})

# --- ▼ SECTION 11: Bulk Delete（From：ALL / Pre 一括削除） ▼ ---
@listing_bp.route("/bulk_delete_items", methods=["POST"])
def bulk_delete_items():

    data = request.get_json()
    items = data.get("items") or []
    status = data.get("status")

    user_id = session.get("user_id")

    if not items:
        return jsonify({"status": "success", "results": []}) 

    country_code = (items[0].get("country_code") or "").strip().lower()

    db_name = f"a_{country_code}_listed_items.db"

    # --- deleting_flag一括セット（フィード送信前のガード。1件ずつではなくANY(%s)でまとめて1クエリ） ---
    flag_skus = [(item.get("sku") or "").strip() for item in items]
    flag_skus = [s for s in flag_skus if s]

    if flag_skus:
        try:
            conn = get_conn(db_name)
        except FileNotFoundError:
            return jsonify({"status": "error", "message": f"database not found: {db_name}"}), 500

        cur = conn.cursor()
        cur.execute("""
            UPDATE listed_items
            SET deleting_flag = 1
            WHERE sku = ANY(%s)
        """, (flag_skus,))
        conn.commit()
        conn.close()

    results = []

    # --- country_codeごとに sku_list をまとめる ---
    country_sku_map = {}
    for item in items:
        country_code = (item.get("country_code") or "").strip().lower()
        sku = item.get("sku")

        # --- list対応 ---
        if isinstance(sku, list):
            sku = sku[0]

        # --- 文字列 ['SKU'] 対応 ---
        if isinstance(sku, str) and sku.startswith("["):
            sku = sku.strip("[]'\"")

        sku = (sku or "").strip()

        # ★sku無しはスキップ（以前はここが空skuで「user_id全件削除」に落ちる危険な分岐だった）
        if not sku:
            continue

        country_sku_map.setdefault(country_code, []).append(sku)

    # --- Bulk処理 ---
    # ★変更: 従来は「Feed送信 → DB削除」の順で、しかも Feed送信(bulk_delete_listing_item)を
    #        try で囲っていなかったため、Feed側で1つでも例外が出ると
    #        エンドポイント全体が500になり DB削除まで到達せず、画面上は
    #        「何回削除しても消えない」状態になっていた。さらに DB削除は
    #        実際の削除件数(rowcount)を見ずに sku_list 全件を無条件で "ok" と
    #        返していたため、user_id不一致等で0件削除でも画面には成功と表示されていた。
    #        → ①DB削除を先に確実に実行し RETURNING で「実際に消えたSKU」を確定
    #          ②Amazon側のFeed取り下げは「レスポンスを返した後」にバックグラウンドで実行。
    #            ATLAS(セルラー回線)だとFeed送信(doc作成→S3アップロード→submit)に数分
    #            かかることがあり、同期実行だと画面が数分固まって「削除できてない」ように
    #            見えていた。DB削除さえ終われば一覧からは即消せるので、Feedは待たない。
    total_deleted = 0
    feed_jobs = []   # [(country_code, marketplace_id, [sku, ...]), ...]

    for country_code, sku_list in country_sku_map.items():

        # marketplace_id取得
        conn = get_conn("a_marketplaces.db")
        cur = conn.cursor()
        cur.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id=%s AND UPPER(country_code)=UPPER(%s)
        """, (user_id, country_code))
        row = cur.fetchone()
        conn.close()

        if not row:
            for sku in sku_list:
                results.append({"sku": sku, "status": "error",
                                "message": f"marketplace not found: user_id={user_id} country={country_code}"})
            continue
        marketplace_id = row["marketplace_id"]

        # --- ① DB削除（先に実行。RETURNING で実際に消えたSKUを取得） ---
        db_name = f"a_{country_code}_listed_items.db"
        deleted_skus = set()

        try:
            conn = get_conn(db_name)
        except FileNotFoundError:
            for sku in sku_list:
                results.append({"sku": sku, "status": "error", "message": f"database not found: {db_name}"})
            continue

        cur = conn.cursor()
        db_error = None
        try:
            cur.execute("""
                DELETE FROM listed_items
                WHERE sku = ANY(%s) AND user_id=%s
                RETURNING sku
            """, (sku_list, user_id))
            deleted_skus = {r["sku"] for r in cur.fetchall()}
            conn.commit()
        except Exception as e:
            conn.rollback()
            db_error = str(e)
            print(f"[DB DELETE ERROR] country={country_code} → {e}", flush=True)
        finally:
            conn.close()

        if db_error is not None:
            for sku in sku_list:
                results.append({"sku": sku, "status": "error", "message": db_error})
            continue

        total_deleted += len(deleted_skus)
        print(f"[DB DELETE] country={country_code} requested={len(sku_list)} deleted={len(deleted_skus)}", flush=True)

        for sku in sku_list:
            if sku in deleted_skus:
                results.append({"sku": sku, "status": "ok"})
            else:
                results.append({"sku": sku, "status": "error",
                                "message": "対象行なし（user_id/sku不一致 または既に削除済み）"})

        # --- ② Amazon側のFeed取り下げはバックグラウンドへ回す（下でまとめて実行） ---
        if str(status).lower() == "listed" and deleted_skus:
            feed_jobs.append((country_code, marketplace_id, list(deleted_skus)))

    # --- ③ Feed取り下げをレスポンス後にバックグラウンド実行（画面を待たせない） ---
    if feed_jobs:
        _app = current_app._get_current_object()
        _uid = user_id

        def _run_feed_jobs(app, uid, jobs):
            with app.app_context():
                for cc, mp, skus in jobs:
                    try:
                        resp = bulk_delete_listing_item(
                            user_id=uid, country_code=cc, marketplace_id=mp, sku_list=skus
                        )
                        print(f"[BULK FEED bg] country={cc} count={len(skus)} resp={resp}", flush=True)
                    except Exception as e:
                        # DB上は既に消えており、standaloneスクリプト/TTLで再取り下げ可能
                        print(f"[BULK FEED bg ERROR] country={cc} count={len(skus)} → {e}", flush=True)

        threading.Thread(
            target=_run_feed_jobs, args=(_app, _uid, feed_jobs), daemon=True
        ).start()

    return jsonify({
        "status": "success",
        "deleted_count": total_deleted,
        "results": results
    })

# --- ▼ SECTION 11-2: 該当ASIN全一括削除（Pre専用／絞り込み条件に一致する全件をDB削除） ▼ ---
# ALLは出品済み実データのため誤削除リスク回避の観点からPreのみ対応。
# ページ内チェック選択に依存せず、現在の絞り込み条件（検索キーワード／各種フィルタ）に
# 一致する全件（複数ページ分）を一括でDB削除する。
@listing_bp.route("/bulk_delete_all_pre", methods=["POST"])
def bulk_delete_all_pre():
    try:
        data = request.get_json() or {}

        country_code = (data.get("country_code") or "").strip().lower()
        user_id = session.get("user_id")

        if not country_code:
            return jsonify({"status": "error", "message": "country_code is required"}), 400

        brandgate_filter = data.get("brandgate") or "all"
        brand_status_filter = data.get("brand_status") or "all"
        region_seller_filter = data.get("region_seller") or "all"
        exclude_books = bool(data.get("exclude_books"))
        ems_ng_only = bool(data.get("ems_ng_only"))
        catfee_only = bool(data.get("catfee_only"))
        info_status = data.get("info_status") or "all"
        reason = data.get("reason") or "all"
        keyword = data.get("keyword") or ""

        # --- marketplace_id取得 ---
        conn_mid = get_conn("a_marketplaces.db")
        cur_mid = conn_mid.cursor()

        cur_mid.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id = %s
            AND LOWER(country_code) = %s
            LIMIT 1
        """, (user_id, country_code))
        row_mid = cur_mid.fetchone()
        conn_mid.close()

        if not row_mid:
            return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

        marketplace_id = row_mid["marketplace_id"]

        # --- サイズ制限NG絞り込み用：配送先国のキャリア別サイズ上限を取得（チェック時のみDBアクセス） ---
        size_limits = get_ems_limits(user_id, country_code) if ems_ng_only else None

        # --- Pre一覧取得と同一ロジックで絞り込み条件を再現 ---
        query_filter, params_base = _build_listing_query_filter(
            "pre", user_id, marketplace_id,
            info_status=info_status, reason=reason, keyword=keyword,
            brandgate_filter=brandgate_filter, brand_status_filter=brand_status_filter, region_seller_filter=region_seller_filter,
            exclude_books=exclude_books,
            ems_ng_only=ems_ng_only, size_limits=size_limits,
            catfee_only=catfee_only
        )

        db_name = f"a_{country_code}_listed_items.db"

        try:
            conn = get_conn(db_name)
        except FileNotFoundError:
            return jsonify({"status": "error", "message": f"database not found: {db_name}"}), 500

        cur = conn.cursor()

        cur.execute(f"""
            DELETE FROM listed_items
            WHERE LOWER(status) = %s
            AND user_id = %s
            {query_filter}
        """, params_base)

        deleted_count = cur.rowcount
        conn.commit()
        conn.close()

        return jsonify({"status": "success", "deleted_count": deleted_count})

    except Exception as e:
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500

# --- ▼ SECTION 12: Pre → ALL 移動処理 ▼ ---
@listing_bp.route("/move_to_all", methods=["POST"])
def move_to_all():
    """Pre-Listing の ASIN を ALL（出品済）へ移動"""

    try:
        data = request.get_json()
        asin = (data.get("asin") or "").strip().upper()
        country_code = (data.get("country_code") or "").strip()   
        user_id = session.get("user_id")  

        conn_m = get_conn("a_marketplaces.db") 
        cur_m = conn_m.cursor()  

        cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id=%s AND UPPER(country_code)=UPPER(%s)
        LIMIT 1
        """, (user_id, country_code))

        r = cur_m.fetchone()
        marketplace_id = r["marketplace_id"] if r else None

        conn_m.close()      

        if not asin:
            return jsonify({"status": "error", "message": "ASINが指定されていません"})

        # リトライ付きでロック回避
        max_retry = 5
        for attempt in range(max_retry):
            try:
                conn = get_conn(f"a_{country_code}_listed_items.db") 
                cur = conn.cursor()                  

                # --- ▼ 出品用データ取得 ▼ ---
                cur.execute("""
                    SELECT
                        sku,
                        final_price,
                        strategy_quantity,
                        strategy_handling_time,
                        home_brand,
                        region_brand,
                        home_title
                    FROM listed_items
                    WHERE asin=%s AND user_id=%s
                """, (asin, user_id))

                row = cur.fetchone()

                if not row:
                    conn.close()
                    return jsonify({"status": "error", "message": "listing data not found"})

                seller_sku = row["sku"]
                price = row["final_price"]
                strategy_quantity = row["strategy_quantity"]
                strategy_handling_time = row["strategy_handling_time"]

                # --- ▼ ブラックリストチェック（ASIN / Brand） 出品直前ガード ▼ ---
                asin_ng_list = get_asin_blacklist(user_id, marketplace_id, country_code)
                brand_ng_list = get_brand_blacklist(user_id, marketplace_id, country_code)

                brand_candidates = [b for b in (row["home_brand"], row["region_brand"]) if b]

                is_blacklisted_item = (
                    asin in asin_ng_list
                    or any(
                        b.strip().lower() == ng.strip().lower()
                        for b in brand_candidates
                        for ng in brand_ng_list
                    )
                )

                if is_blacklisted_item:
                    conn.close()
                    return jsonify({
                        "status": "error",
                        "message": f"ブラックリスト該当のため出品できません（ASIN: {asin}）"
                    })

                # --- ▼ NGワードチェック（JP側タイトル） 出品直前ガード ▼ ---
                ng_word = find_ng_word(row["home_title"], get_word_blacklist(user_id, marketplace_id))
                if ng_word:
                    conn.close()
                    return jsonify({
                        "status": "error",
                        "message": f"NGワード「{ng_word}」該当のため出品できません（ASIN: {asin}）"
                    })

                # --- ▼ quantity決定 ▼ ---
                strategy_quantity = int(strategy_quantity or 0)

                if strategy_quantity >= 1:
                    quantity = strategy_quantity
                else:
                    quantity = 1           # 出品在庫数量

                # --- ▼ handling_time決定 ▼ ---
                rules = get_pricing_master_rule( 
                    user_id=user_id,    
                    country_code=country_code 
                )    

                if rules and rules.get("default_handling_time") and int(rules["default_handling_time"]) >= 1: 
                    handling_time = int(rules["default_handling_time"])                     
                else:
                    handling_time = strategy_handling_time
                    

                now_utc = datetime.utcnow().isoformat()  

                # ★ ステータス更新（価格は一切触らない）
                cur.execute("""
                    UPDATE listed_items
                    SET
                        status = 'listed',
                        updated_at = %s,
                        h_catalog_ttl_at = NULL,
                        r_catalog_ttl_at = NULL,
                        h_pricing_ttl_at = NULL,
                        r_pricing_ttl_at = NULL
                    WHERE asin=%s AND status='pre' AND user_id=%s
                """, (now_utc, asin, user_id))

                if cur.rowcount == 0:
                    conn.close()
                    return jsonify({"status": "error", "message": "該当ASINが見つかりません"})

                conn.commit()

                # --- ▼ Amazon出品 ▼ ---
                # --- ▼ brand取得（catalog_cache） ▼ ---
                base = AmazonAdapter(
                    user_id=user_id,
                    country_code=country_code,
                    marketplace_id=marketplace_id
                )
                adapter = CatalogAdapterRegion(parent_adapter=base)

                cache = adapter._get_cached_catalog(asin)

                brand = "UNKNOWN"

                if cache and cache.get("region_raw_json"):
                    try:
                        data = json.loads(cache["region_raw_json"])
                        brand_list = data.get("attributes", {}).get("brand", [])
                        if brand_list and isinstance(brand_list, list):
                            brand = brand_list[0].get("value") or "UNKNOWN"
                    except:
                        pass

                submit_listing_service(
                    user_id,  
                    country_code,
                    marketplace_id,
                    seller_sku,
                    asin,
                    price,
                    quantity,
                    handling_time,
                    brand
                )

                conn.close()

                return jsonify({
                    "status": "success",
                    "asin": asin
                })

            except psycopg2.OperationalError as e:
                time.sleep(0.5)
                continue

        return jsonify({"status": "error", "message": "DBロックが解除されませんでした"})

    except Exception as e:
        import traceback
        print("move_to_all error:", traceback.format_exc())
        return jsonify({"status": "error", "message": str(e)})

# --- ▼ SECTION 13: Bulk PRE → ALL ▼ ---
@listing_bp.route("/bulk_move_to_all", methods=["POST"])
def bulk_move_to_all():

    data = request.get_json()

    asins = data.get("asins", [])
    country_code = data.get("country_code")
    user_id = session.get("user_id")

    # --- ▼ marketplace_id取得 ▼ --- 
    conn_mid = get_conn("a_marketplaces.db") 
    cur_mid = conn_mid.cursor() 

    cur_mid.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code.lower())) 

    row_mid = cur_mid.fetchone() 
    conn_mid.close() 

    if not row_mid: 
        return jsonify({"status": "error", "message": "marketplace_id not found"}) 

    marketplace_id = row_mid["marketplace_id"]     

    db_name = f"a_{country_code}_listed_items.db"

    try:
        conn = get_conn(db_name)
    except FileNotFoundError:
        return jsonify({"status": "error", "message": f"database not found: {db_name}"}), 500

    cur = conn.cursor()

    # --- ▼ ブラックリストチェック（ASIN / Brand） 出品直前ガード ▼ ---
    asin_ng_list = get_asin_blacklist(user_id, marketplace_id, country_code)
    brand_ng_list = get_brand_blacklist(user_id, marketplace_id, country_code)
    ng_word_list = get_word_blacklist(user_id, marketplace_id)

    rules = get_pricing_master_rule(
        user_id=user_id,
        country_code=country_code
    )

    blocked_asins = []
    submit_items = []

    if not asins:
        conn.close()
        return jsonify({"status": "success", "blocked_asins": blocked_asins})

    # --- ▼ 出品用データを1件ずつではなくANY(%s)でまとめて1クエリ取得 ▼ ---
    cur.execute("""
        SELECT
            asin,
            sku,
            final_price,
            strategy_quantity,
            strategy_handling_time,
            home_brand,
            region_brand,
            home_title
        FROM listed_items
        WHERE asin = ANY(%s) AND user_id=%s
    """, (asins, user_id))

    rows_by_asin = {r["asin"]: r for r in cur.fetchall()}

    candidate_data = {}
    to_activate = []

    for asin in asins:

        print(f"[BULK MOVE] ASIN:{asin}", flush=True)  # 一括処理確認ログ削除NG

        row = rows_by_asin.get(asin)

        if not row:
            continue

        brand_candidates = [b for b in (row["home_brand"], row["region_brand"]) if b]

        is_blacklisted_item = (
            asin in asin_ng_list
            or any(
                b.strip().lower() == ng.strip().lower()
                for b in brand_candidates
                for ng in brand_ng_list
            )
        )

        if is_blacklisted_item:
            print(f"[BULK MOVE] SKIP (BLACKLIST) ASIN:{asin}", flush=True)
            blocked_asins.append(asin)
            continue

        if find_ng_word(row["home_title"], ng_word_list):
            print(f"[BULK MOVE] SKIP (NG_WORD) ASIN:{asin}", flush=True)
            blocked_asins.append(asin)
            continue

        # --- ▼ quantity決定 ▼ ---
        strategy_quantity = int(row["strategy_quantity"] or 0)
        quantity = strategy_quantity if strategy_quantity >= 1 else 1

        # --- ▼ handling_time決定 ▼ ---
        if rules and rules.get("default_handling_time") and int(rules["default_handling_time"]) >= 1:
            handling_time = int(rules["default_handling_time"])
        else:
            handling_time = row["strategy_handling_time"]

        candidate_data[asin] = {
            "seller_sku": row["sku"],
            "price": row["final_price"],
            "quantity": quantity,
            "handling_time": handling_time,
        }
        to_activate.append(asin)

    # --- ▼ ステータス一括更新（1件ずつではなくANY(%s)でまとめて1クエリ。
    #        RETURNINGで実際にpre→listedへ遷移できたASINだけ受け取る） ▼ ---
    activated_asins = set()

    if to_activate:
        now_utc = datetime.utcnow().isoformat()

        cur.execute("""
            UPDATE listed_items
            SET
                status='listed',
                updated_at=%s,
                h_catalog_ttl_at = NULL,
                r_catalog_ttl_at = NULL,
                h_pricing_ttl_at = NULL,
                r_pricing_ttl_at = NULL
            WHERE asin = ANY(%s) AND status='pre' AND user_id=%s
            RETURNING asin
        """, (now_utc, to_activate, user_id))

        activated_asins = {r["asin"] for r in cur.fetchall()}
        conn.commit()

    conn.close()

    for asin in to_activate:

        if asin not in activated_asins:
            continue

        info = candidate_data[asin]

        if info["price"] is None or info["quantity"] is None or info["handling_time"] is None:
            print(f"[BULK MOVE] SKIP (MISSING FIELD) ASIN:{asin}", flush=True)
            continue

        submit_items.append({
            "seller_sku": info["seller_sku"],
            "asin": asin,
            "price": info["price"],
            "quantity": info["quantity"],
            "handling_time": info["handling_time"],
        })

    # --- ▼ 出品API（Bulk Feed・1リクエストでまとめて送信） ▼ ---
    if submit_items:
        print(f"[BULK SUBMIT FEED] COUNT:{len(submit_items)}", flush=True)  # 一括処理確認ログ削除NG

        feed_response = bulk_submit_listing_service(
            user_id=user_id,
            country_code=country_code,
            marketplace_id=marketplace_id,
            items=submit_items
        )

        if isinstance(feed_response, dict):
            print("FEED ID:", feed_response.get("feedId"), flush=True)  # 一括処理確認ログ削除NG

    return jsonify({
        "status": "success",
        "blocked_asins": blocked_asins
    })

# --- ▼ SECTION 14 ALL 出品戦略 保存処理 ▼ ---
@listing_bp.route("/update_strategy", methods=["POST"])
def update_strategy():
    """
    ALL Listing：出品戦略（価格・在庫・売り切り・HT）保存
    """
    try:
        data = request.get_json() or {}

        asin   = (data.get("asin") or "").strip()
        country_code = (data.get("country_code") or "").strip()
        user_id = session.get("user_id")   # ★ SaaS必須

        if not asin or not country_code or not user_id:
            return jsonify({"status": "error", "message": "missing parameter"})

        # --- 正規化 ---
        override_price = data.get("override_price")
        if override_price in ("", None):
            override_price = None
        else:
            override_price = float(override_price)

        strategy_quantity = data.get("strategy_quantity")
        strategy_quantity = int(strategy_quantity) if str(strategy_quantity).isdigit() else 0

        strategy_sellout = 1 if data.get("strategy_sellout") else 0

        strategy_handling_time = data.get("strategy_handling_time")
        strategy_handling_time = int(strategy_handling_time) if str(strategy_handling_time).isdigit() and int(strategy_handling_time) > 0 else 7

        db_name = f"a_{country_code}_listed_items.db"

        try:
            conn = get_conn(db_name)  
        except FileNotFoundError:
            return jsonify({"status": "error", "message": f"DB not found: {db_name}"}), 500  

        cur = conn.cursor() 

        now_utc = datetime.utcnow().isoformat()
        # --- 更新 ---
        cur.execute("""
            UPDATE listed_items
            SET
                override_price = %s,
                strategy_quantity = %s,
                strategy_sellout = %s,
                strategy_handling_time = %s,
                updated_at = %s
            WHERE asin = %s AND user_id = %s
        """, (
            override_price,
            strategy_quantity,
            strategy_sellout,
            strategy_handling_time,
            now_utc,
            asin,
            user_id
        ))

        conn.commit()
        conn.close()

        return jsonify({"status": "success"})

    except Exception as e:
        import traceback
        print("[update_strategy ERROR]")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)})

# --- ▼ SECTION 14-1 独自設定の対象行（国）を特定する共通処理 ▼ ---
# listed_items は全マーケット共通の1テーブルのため、asin+user_id だけで UPDATE すると
# 同じASINを他国にも出品している場合にその国の行まで書き換えてしまう。
# 画面で選んでいる国（country_code）→ marketplace_id を引いて、その国の行だけを対象にする。
def _resolve_region_marketplace_id(user_id, country_code):
    conn = get_conn("a_marketplaces.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id = %s AND UPPER(country_code) = UPPER(%s)
            LIMIT 1
        """, (user_id, country_code))
        row = cur.fetchone()
    finally:
        conn.close()
    return row["marketplace_id"] if row else None

# --- ▼ SECTION 15 送料区分 手動上書き 保存処理 ▼ ---
@listing_bp.route("/update_shipping_override", methods=["POST"])
def update_shipping_override():
    """
    ALL Listing：送料区分（override_weight_class）手動上書きの保存
    - ONにしてプルダウンで選んだ重量帯の To(g) をそのまま保存
    - OFFにした場合は None（自動計算に戻す）
    - 請求重量はどの国で売っても同じなので、国に関係なく ASIN 単位で効かせる：
      このDBにある同じASINの全マーケットの行を書き換え、それぞれ価格を再計算・送信する
      （値は重量(g)なので、国ごとに送料表の重量帯が違っても請求重量としてそのまま使える）。
      ※ AU は ATLAS（別DB）で動いているため、ここからは届かない。
    """
    try:
        data = request.get_json() or {}

        asin = (data.get("asin") or "").strip()
        country_code = (data.get("country_code") or "").strip()
        user_id = session.get("user_id")

        if not asin or not country_code or not user_id:
            return jsonify({"status": "error", "message": "missing parameter"})

        region_marketplace_id = _resolve_region_marketplace_id(user_id, country_code)
        if not region_marketplace_id:
            return jsonify({"status": "error", "message": "marketplace not found"})

        # --- 正規化 ---
        override_weight_class = data.get("override_weight_class")
        if override_weight_class in ("", None):
            override_weight_class = None
        else:
            override_weight_class = int(override_weight_class)

        db_name = f"a_{country_code}_listed_items.db"

        try:
            conn = get_conn(db_name)
        except FileNotFoundError:
            return jsonify({"status": "error", "message": f"DB not found: {db_name}"}), 500

        cur = conn.cursor()

        now_utc = datetime.utcnow().isoformat()
        cur.execute("""
            UPDATE listed_items
            SET
                override_weight_class = %s,
                updated_at = %s
            WHERE asin = %s AND user_id = %s
            RETURNING region_marketplace_id
        """, (
            override_weight_class,
            now_utc,
            asin,
            user_id,
        ))
        touched_marketplace_ids = {r["region_marketplace_id"] for r in cur.fetchall() if r["region_marketplace_id"]}

        cur.execute("""
            SELECT marketplace_id, UPPER(country_code) AS country_code
            FROM marketplaces
            WHERE user_id = %s AND marketplace_id = ANY(%s)
        """, (user_id, list(touched_marketplace_ids)))
        touched_countries = sorted({r["country_code"] for r in cur.fetchall() if r["country_code"]})

        conn.commit()
        conn.close()

        # --- 保存と同時に請求重量・送料・出品価格を再計算し、SP-APIへ即時反映 ---
        # TTL巡回を待たず、このASINだけその場でSeller Centralへ最新価格を送信する（書き換えた全マーケット分）
        price_result = None
        other_results = {}
        for cc in [country_code.upper()] + [c for c in touched_countries if c != country_code.upper()]:
            try:
                result = update_listing_price(
                    user_id=user_id,
                    asin=asin,
                    country_code=cc
                )
            except Exception:
                import traceback
                print(f"[update_shipping_override] update_listing_price ERROR ({cc})")
                traceback.print_exc()
                result = None
            if cc == country_code.upper():
                price_result = result
            else:
                other_results[cc] = bool(result and result.get("submitted"))

        return jsonify({
            "status": "success",
            "override_weight_class": override_weight_class,
            "price_result": price_result,
            "countries": touched_countries,
            "other_submitted": other_results,
        })

    except Exception as e:
        import traceback
        print("[update_shipping_override ERROR]")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)})

# --- ▼ SECTION 16 出品価格 手動固定（override_price） 保存処理 ▼ ---
@listing_bp.route("/update_price_override", methods=["POST"])
def update_price_override():
    """
    ALL Listing：出品価格 手動固定（override_price）の保存
    - ONにして入力した価格をそのまま保存（ガードレール無視で無条件出品）
    - OFFにした場合は None（自動計算・TTL対象に復帰）
    """
    try:
        data = request.get_json() or {}

        asin = (data.get("asin") or "").strip()
        country_code = (data.get("country_code") or "").strip()
        user_id = session.get("user_id")

        if not asin or not country_code or not user_id:
            return jsonify({"status": "error", "message": "missing parameter"})

        region_marketplace_id = _resolve_region_marketplace_id(user_id, country_code)
        if not region_marketplace_id:
            return jsonify({"status": "error", "message": "marketplace not found"})

        # --- 正規化 ---
        override_price = data.get("override_price")
        if override_price in ("", None):
            override_price = None
        else:
            override_price = float(override_price)
            if override_price <= 0:
                return jsonify({"status": "error", "message": "invalid price"})

        db_name = f"a_{country_code}_listed_items.db"

        try:
            conn = get_conn(db_name)
        except FileNotFoundError:
            return jsonify({"status": "error", "message": f"DB not found: {db_name}"}), 500

        cur = conn.cursor()

        now_utc = datetime.utcnow().isoformat()
        cur.execute("""
            UPDATE listed_items
            SET
                override_price = %s,
                updated_at = %s
            WHERE asin = %s AND user_id = %s AND region_marketplace_id = %s
        """, (
            override_price,
            now_utc,
            asin,
            user_id,
            region_marketplace_id
        ))

        conn.commit()
        conn.close()

        price_result = None
        try:
            if override_price is not None:
                # --- ON：固定価格をそのままSP-APIへ即時反映 ---
                # 手動で決めた価格なので、競合の再取得は不要。TTL巡回を待たず、
                # このASINだけその場でSeller Centralへ固定価格を送信する
                price_result = update_listing_price(
                    user_id=user_id,
                    asin=asin,
                    country_code=country_code
                )
            else:
                # --- OFF：自動計算に戻す ---
                # 固定中はTTLを全除外していたため競合価格キャッシュが古いままの可能性がある。
                # 「最新取得」ボタンと同じ経路（update_home_pricing + update_region_pricing）で
                # Amazonへ問い合わせ直してから再計算・送信しないと、OFFにした瞬間
                # 固定前の古い価格でまた出品してしまう。
                update_home_pricing(
                    user_id=user_id,
                    asin=asin,
                    country_code=country_code
                )
                price_result = update_region_pricing(
                    user_id=user_id,
                    asin=asin,
                    country_code=country_code
                )
        except Exception:
            import traceback
            print("[update_price_override] recalculation ERROR")
            traceback.print_exc()

        return jsonify({
            "status": "success",
            "override_price": override_price,
            "price_result": price_result,
        })

    except Exception as e:
        import traceback
        print("[update_price_override ERROR]")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)})

# --- ▼ SECTION 17 在庫0（一時的な出品停止）手動切替 保存処理 ▼ ---
@listing_bp.route("/update_stock_zero_override", methods=["POST"])
def update_stock_zero_override():
    """
    ALL Listing：在庫0（一時的な出品停止）の手動切替
    - ON：override_stock_zero を立てて、すぐに出品を取り下げる。
          ONの間はTTLの対象からも外れ、ユーザーがOFFにするまで自動では復帰しない。
    - OFF：override_stock_zero を解除して、最新情報を取得してから出品を再開する
           （出品数ONの商品は自動では再出品しない。出品数を保存した時に再出品される）
    """
    try:
        data = request.get_json() or {}

        asin = (data.get("asin") or "").strip()
        country_code = (data.get("country_code") or "").strip()
        user_id = session.get("user_id")

        if not asin or not country_code or not user_id:
            return jsonify({"status": "error", "message": "missing parameter"})

        region_marketplace_id = _resolve_region_marketplace_id(user_id, country_code)
        if not region_marketplace_id:
            return jsonify({"status": "error", "message": "marketplace not found"})

        stock_zero = bool(data.get("stock_zero"))

        db_name = f"a_{country_code}_listed_items.db"

        try:
            conn = get_conn(db_name)
        except FileNotFoundError:
            return jsonify({"status": "error", "message": f"DB not found: {db_name}"}), 500

        cur = conn.cursor()

        cur.execute("""
            SELECT sku, region_marketplace_id, override_quantity
            FROM listed_items
            WHERE asin = %s AND user_id = %s AND region_marketplace_id = %s
            LIMIT 1
        """, (asin, user_id, region_marketplace_id))
        row = cur.fetchone()

        if not row:
            conn.close()
            return jsonify({"status": "error", "message": "listing not found"})

        now_utc = datetime.utcnow().isoformat()
        cur.execute("""
            UPDATE listed_items
            SET
                override_stock_zero = %s,
                updated_at = %s
            WHERE asin = %s AND user_id = %s AND region_marketplace_id = %s
        """, (
            1 if stock_zero else None,
            now_utc,
            asin,
            user_id,
            region_marketplace_id
        ))

        conn.commit()
        conn.close()

        result = None
        submitted = False
        try:
            if stock_zero:
                # --- ON：出品を取り下げる ---
                result = delete_listings_item(
                    user_id=user_id,
                    country_code=country_code,
                    marketplace_id=row["region_marketplace_id"],
                    seller_sku=row["sku"],
                )
                # 取り下げ成功（Amazon側に既に無い NOT_FOUND も成功扱い）なら REMOVED を記録。
                # 価格更新は出品が生きている時は価格だけ送るため、ここを記録しておかないと
                # OFF時の再出品判定が「まだ出品中」のままになる。
                errors = result.get("errors") if isinstance(result, dict) else None
                if not errors or all(e.get("code") == "NOT_FOUND" for e in errors):
                    conn = get_conn(db_name)
                    try:
                        cur = conn.cursor()
                        cur.execute("""
                            UPDATE listed_items
                            SET listing_status = 'REMOVED'
                            WHERE asin = %s AND user_id = %s AND region_marketplace_id = %s
                        """, (asin, user_id, region_marketplace_id))
                        conn.commit()
                    finally:
                        conn.close()
                    submitted = True
            else:
                # --- OFF：最新情報を取得してから出品を再開する ---
                update_home_pricing(
                    user_id=user_id,
                    asin=asin,
                    country_code=country_code
                )
                result = update_region_pricing(
                    user_id=user_id,
                    asin=asin,
                    country_code=country_code
                )
                submitted = bool(isinstance(result, dict) and result.get("submitted"))
        except Exception:
            import traceback
            print("[update_stock_zero_override] action ERROR")
            traceback.print_exc()

        return jsonify({
            "status": "success",
            "override_stock_zero": stock_zero,
            "submitted": submitted,
            "quantity_manual": row["override_quantity"] is not None,
        })

    except Exception as e:
        import traceback
        print("[update_stock_zero_override ERROR]")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)})

# --- ▼ SECTION 18 出品数（override_quantity）手動設定 保存処理 ▼ ---
@listing_bp.route("/update_quantity_override", methods=["POST"])
def update_quantity_override():
    """
    ALL Listing：出品数の手動設定
    - ON（数値を保存）：override_quantity に保存し、その数で Amazon に出品し直す（上書き・足し算ではない）。
          以降は価格だけ自動更新され、売れた分は Amazon 側で減る。仕入済・取り下げ後の自動再出品もしない。
    - OFF（None）：override_quantity を解除し、通常の1個出品に戻す（最新情報を取得してから1個で出品）
    """
    try:
        data = request.get_json() or {}

        asin = (data.get("asin") or "").strip()
        country_code = (data.get("country_code") or "").strip()
        user_id = session.get("user_id")

        if not asin or not country_code or not user_id:
            return jsonify({"status": "error", "message": "missing parameter"})

        region_marketplace_id = _resolve_region_marketplace_id(user_id, country_code)
        if not region_marketplace_id:
            return jsonify({"status": "error", "message": "marketplace not found"})

        # --- 正規化 ---
        override_quantity = data.get("override_quantity")
        if override_quantity in ("", None):
            override_quantity = None
        else:
            if not str(override_quantity).isdigit() or int(override_quantity) < 1:
                return jsonify({"status": "error", "message": "出品数は1以上の整数で入力してください"})
            override_quantity = int(override_quantity)

        db_name = f"a_{country_code}_listed_items.db"
        conn = get_conn(db_name)
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE listed_items
                SET
                    override_quantity = %s,
                    updated_at = %s
                WHERE asin = %s AND user_id = %s AND region_marketplace_id = %s
                RETURNING override_stock_zero
            """, (
                override_quantity,
                datetime.utcnow().isoformat(),
                asin,
                user_id,
                region_marketplace_id
            ))
            row = cur.fetchone()
            conn.commit()
        finally:
            conn.close()

        if not row:
            return jsonify({"status": "error", "message": "listing not found"})

        # --- 在庫0（停止中）の間は保存だけ。在庫0をOFFにした時点の扱いに任せる ---
        if row["override_stock_zero"]:
            return jsonify({
                "status": "success",
                "override_quantity": override_quantity,
                "stock_zero": True,
                "submitted": False,
            })

        # --- 最新情報を取得してから、指定数（OFFなら1個）で出品し直す ---
        submitted = False
        try:
            update_home_pricing(
                user_id=user_id,
                asin=asin,
                country_code=country_code
            )
            price_result = update_region_pricing(
                user_id=user_id,
                asin=asin,
                country_code=country_code,
                force_quantity=override_quantity if override_quantity is not None else 1,
            )
            submitted = bool(isinstance(price_result, dict) and price_result.get("submitted"))
        except Exception:
            import traceback
            print("[update_quantity_override] relist ERROR")
            traceback.print_exc()

        return jsonify({
            "status": "success",
            "override_quantity": override_quantity,
            "stock_zero": False,
            "submitted": submitted,
        })

    except Exception as e:
        import traceback
        print("[update_quantity_override ERROR]")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)})

__all__ = ["update_brand_title_in_listed_items"]


