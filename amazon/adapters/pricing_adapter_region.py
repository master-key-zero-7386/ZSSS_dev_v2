# ======================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ------------------------------------------------------
# ファイル名: amazon/adapters/pricing_adapter_region.py
# API  REGION（販売国 価格情報取得）
# ======================================================

from __future__ import annotations
import json
import os
from datetime import datetime, timedelta
from amazon.adapters.pricing_adapter_home import get_retail_seller_ids
from amazon.db import get_conn

class PricingAdapterRegion:
    # --- ▼ SECTION 01: AmazonAdapterから認証関連情報の受け取り ▼ ---
    def __init__(self, parent_adapter): 

        # ------------------------------
        # ① 型チェック（AmazonAdapterであること）
        # ------------------------------
        from amazon.adapters.amazon_adapter import AmazonAdapter
        if not isinstance(parent_adapter, AmazonAdapter):
            raise TypeError("parent_adapter must be an instance of AmazonAdapter")

        # ------------------------------
        # ② 必須属性チェック（AmazonAdapter由来のみ）
        # ------------------------------
        required_attrs = [
            "user_id",
            "country_code",
            "marketplace_id",
            "credentials",
            "refresh_token",
            "host",
            "locale"
        ]

        for attr in required_attrs:
            if getattr(parent_adapter, attr, None) is None:
                raise ValueError(f"Missing required attribute in parent_adapter: {attr}")

        # ------------------------------
        # ③ 代入
        # ------------------------------
        self.parent = parent_adapter
        self.user_id = parent_adapter.user_id
        self.country_code = parent_adapter.country_code
        self.marketplace_id = parent_adapter.marketplace_id
        self.credentials = parent_adapter.credentials
        self.refresh_token = parent_adapter.refresh_token
        self.host = parent_adapter.host
        self.locale = parent_adapter.locale

    # --- ▼ SECTION 02: Pricing API 生取得（AmazonAdapter 経由） ▼ ---
    def fetch_pricing(self, asin: str) -> dict:

        if not asin or not isinstance(asin, str):
            raise ValueError("ASIN is required and must be a non-empty string")

        asin = asin.strip().upper()

        if not self.marketplace_id:
            raise ValueError("marketplace_id is missing")

        path = f"/products/pricing/v0/items/{asin}/offers"
        params = {
            "MarketplaceId": self.marketplace_id,
            "ItemCondition": "New",
        }

        raw = self.parent.real_signed_request(
            method="GET",
            endpoint=path,
            host=self.host,
            params=params,
        )

        if not isinstance(raw, dict):
            raise TypeError("Invalid response from Pricing API")

        return raw

    # --- ▼ SECTION 03: 外部公開メソッド（UI / Pre / ALL 用） ▼ ---
    def get_full_pricing_item(self, asin: str, raw: dict = None) -> dict:
        # --- ① API 生取得 ---
        # raw: TTL のまとめ取り（pricing_batch.fetch_item_offers_batch）で取得済みの結果。
        #      渡されたら API は呼ばず、以降（保存・返り値）は1件ずつ取ったときと同じ
        if raw is None:
            raw = self.fetch_pricing(asin)

        # --- ▼ エラー時は保存しない ▼ ---
        if isinstance(raw, dict) and raw.get("errors"):
            return {
                "asin": asin,
                "raw": raw,
                "source": "api_error",
            }

        # === ▼ UI表示用 offersカウント（REGION） ▼ ===
        RETAIL_SELLER_IDS = get_retail_seller_ids()
        offers = raw.get("payload", {}).get("Offers", [])

        amazon_count = 0
        fba_count = 0
        fbm_count = 0

        for o in offers:
            seller_id = o.get("SellerId")

            is_fba = o.get("IsFulfilledByAmazon", False)

            if seller_id and seller_id in RETAIL_SELLER_IDS:
                amazon_count += 1
            elif is_fba:
                fba_count += 1
            else:
                fbm_count += 1

        # --- ② pricing_cache 保存（REGION UPDATE） ---
        self._save_pricing_cache(
            asin=asin,
            region_offers_json=json.dumps(raw, ensure_ascii=False),
        )

        return {
            "asin": asin,
            "raw": raw,
            "source": "api",
        }

    # --- ▼ SECTION 04: pricing_cache 読み込み ▼ ---
    def _get_cached_pricing(self, asin: str, ):

        base_dir = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        db_file = os.path.join(base_dir, "db", "a_pricing_cache.db")

        conn = get_conn("a_pricing_cache.db")

        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT
                    region_offers_json,
                    region_updated_at
                FROM pricing_cache
                WHERE asin = %s
                    AND region_marketplace_id = %s
                LIMIT 1
                """,
                (asin, self.marketplace_id))

            row = cur.fetchone()

            if not row or not row["region_updated_at"]:
                return None

            if not row["region_updated_at"]: 
                return None

            updated_at = datetime.fromisoformat(row["region_updated_at"])

            expire_at = updated_at + timedelta(days=1)

            columns = [desc[0] for desc in cur.description]  
            return dict(zip(columns, row))

        finally:
            conn.close()

    # --- ▼ SECTION 05: pricing_cache region部分の更新 ▼ ---
    def _save_pricing_cache(self, asin: str, region_offers_json: str):
        base_dir = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        db_file = os.path.join(base_dir, "db", "a_pricing_cache.db")

        # --- home_marketplace_id 取得（新規行INSERT時に必要） ---
        # ★修正: pricing_cacheの一意キーが (asin, home_marketplace_id) のみだと
        #        同一ASINを複数REGIONへ出品した場合に1行しか持てず、REGION側の
        #        データが上書きされて消える不具合があったため、
        #        region_marketplace_id を複合キーに追加し、行が無ければ
        #        新規INSERTするようにした（従来はUPDATEのみで無言スキップしていた）
        listed_db = f"a_{self.country_code.lower()}_listed_items.db"
        conn_l = get_conn(listed_db)
        try:
            cur_l = conn_l.cursor()
            cur_l.execute("""
                SELECT home_marketplace_id
                FROM listed_items
                WHERE user_id = %s
                AND asin = %s
                AND region_marketplace_id = %s
                LIMIT 1
            """, (self.user_id, asin, self.marketplace_id))
            row_l = cur_l.fetchone()
        finally:
            conn_l.close()

        home_marketplace_id = row_l["home_marketplace_id"] if row_l else None

        conn = get_conn("a_pricing_cache.db")

        now_utc = datetime.utcnow().isoformat()

        try:
            cur = conn.cursor()
            # --- 既存データ取得 ---
            cur.execute("""
                SELECT region_offers_json
                FROM pricing_cache
                WHERE asin = %s
                AND region_marketplace_id = %s
            """, (asin, self.marketplace_id))

            row = cur.fetchone()

            # --- 変更がある場合のみUPDATE ---
            old = json.dumps(json.loads(row["region_offers_json"]), sort_keys=True, ensure_ascii=False) if (row and row["region_offers_json"]) else None
            new = json.dumps(json.loads(region_offers_json), sort_keys=True, ensure_ascii=False) if region_offers_json else None

            if row:
                if old != new:
                    cur.execute(
                        """
                        UPDATE pricing_cache
                        SET
                            region_offers_json = %s,
                            region_updated_at  = %s,
                            updated_at         = %s,
                            r_pricing_ttl_at   = %s
                        WHERE
                            asin = %s
                            AND region_marketplace_id = %s
                        """,(
                            region_offers_json, now_utc, now_utc, now_utc, asin, self.marketplace_id))
                else:
                    cur.execute(
                        """
                        UPDATE pricing_cache
                        SET
                            r_pricing_ttl_at = %s
                        WHERE
                            asin = %s
                            AND region_marketplace_id = %s
                        """,(
                            now_utc, asin, self.marketplace_id))
            else:
                # --- REGION行が存在しない場合は新規作成 ---
                # 同ASIN×HOMEで既にHOME側のみ保存された行があれば、その
                # home_offers_json/home_updated_at を引き継ぐ（次回HOME巡回まで
                # HOME情報が空欄になる隙間を作らないため）
                cur.execute("""
                    SELECT home_offers_json, home_updated_at
                    FROM pricing_cache
                    WHERE asin = %s
                    AND home_marketplace_id = %s
                    AND home_offers_json IS NOT NULL
                    LIMIT 1
                """, (asin, home_marketplace_id))
                row_home = cur.fetchone()

                existing_home_offers_json = row_home["home_offers_json"] if row_home else None
                existing_home_updated_at = row_home["home_updated_at"] if row_home else None

                cur.execute(
                    """
                    INSERT INTO pricing_cache (
                        asin,
                        home_marketplace_id,
                        region_marketplace_id,
                        home_offers_json,
                        home_updated_at,
                        region_offers_json,
                        region_updated_at,
                        updated_at,
                        r_pricing_ttl_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (
                        asin, home_marketplace_id, self.marketplace_id,
                        existing_home_offers_json, existing_home_updated_at,
                        region_offers_json, now_utc, now_utc, now_utc))

            # --- listed_items TTL同期 ---
            cur.execute("""
                UPDATE listed_items
                SET r_pricing_ttl_at = %s
                WHERE user_id = %s
                AND asin = %s
                AND region_marketplace_id = %s
            """, (
                now_utc,
                self.user_id,
                asin,
                self.marketplace_id
            ))

            conn.commit()

        finally:
            conn.close()


