# ==========================================
# ファイル名: amazon/shipping_calc.py
# 目的: カタログの事実データ（寸法・実重量）に算定条件を適用し、請求重量を算定
# 　　　算定条件・送料表の保存
# ==========================================

import time
import math
import threading
from typing import Dict, Optional
from amazon.routes.routes import amazon_bp
from flask import request, jsonify
from datetime import datetime

# --- ▼ SECTION 00: キャリア別サイズ上限の定義（EMS / FedEx / DHL） ▼ ---
# shipping_config の配送先国別の行に保存する。値が空（None）の項目は判定しない。
# どれか1社・1項目でも超えたら「サイズ制限NG」＝ pricing で INACTIVE（理由 SIZE_LIMIT）にする。
# EMSの最長辺・長さ+胴回りは既存カラム（max_longest_side_cm / max_length_plus_girth_cm）をそのまま使う。
#   (キャリア名, 判定の種類, DBカラム名)  種類: longest=最長辺 / second=2番目に長い辺 / girth=最長辺+胴回り
CARRIER_LIMIT_FIELDS = [
    ("EMS",   "longest", "max_longest_side_cm"),
    ("EMS",   "second",  "ems_max_second_side_cm"),
    ("EMS",   "girth",   "max_length_plus_girth_cm"),
    ("FedEx", "longest", "fedex_max_longest_side_cm"),
    ("FedEx", "second",  "fedex_max_second_side_cm"),
    ("FedEx", "girth",   "fedex_max_length_plus_girth_cm"),
    ("DHL",   "longest", "dhl_max_longest_side_cm"),
    ("DHL",   "second",  "dhl_max_second_side_cm"),
    ("DHL",   "girth",   "dhl_max_length_plus_girth_cm"),
]
CARRIER_LIMIT_COLUMNS = [col for _, _, col in CARRIER_LIMIT_FIELDS]

# --- ▼ SECTION 00-2: 送料比率の上限（配送先国別） ▼ ---
# 送料比率 = 送料の合計（国際送料×(1+燃油) + 発送外注費 + その他経費）÷ 税抜の出品価格（どちらも円）。
# ON の国で上限を超えたら pricing で INACTIVE（理由 SHIP_RATIO）。安くて重い商品は、送料が予想より
# 少し高く出ただけで最低利益が消えて赤字になるため（2026-12 AU：40%超の注文は 25件中24件赤字）。
# OFF の国・上限が空欄の国は判定しない。
SHIP_RATIO_COLUMNS = ["ship_ratio_limit_enabled", "ship_ratio_limit_percent"]


def calc_ship_ratio(ship_total_home, final_price, exchange_rate, gst_rate_percent):
    """送料比率（%）。計算できなければ None（純計算）。
    ship_total_home: 送料の合計（HOME通貨＝円） / final_price: 出品価格（税込・現地通貨）
    exchange_rate: 1現地通貨あたりのHOME通貨（price_calculator と同じ向き）"""
    try:
        ship = float(ship_total_home)
        price = float(final_price)
        fx = float(exchange_rate)
        g = float(gst_rate_percent or 0) / 100
    except (TypeError, ValueError):
        return None
    if price <= 0 or fx <= 0:
        return None
    sale_ex_tax_home = price / (1 + g) * fx
    return round(ship / sale_ex_tax_home * 100, 1)


def get_ship_ratio_limit(user_id: int, country_code: str):
    """ON で上限が入っていれば上限（%）、それ以外は None（判定しない）"""
    from amazon.db import get_conn
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT ship_ratio_limit_enabled, ship_ratio_limit_percent
            FROM shipping_config
            WHERE user_id = %s AND UPPER(country_code) = UPPER(%s)
        """, (user_id, country_code))
        row = cur.fetchone()
    finally:
        conn.close()
    if not row or not row["ship_ratio_limit_enabled"]:
        return None
    limit = _to_float_or_none(row["ship_ratio_limit_percent"])
    return limit if limit and limit > 0 else None


def _to_float_or_none(v):
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# --- ▼ SECTION 01: Shipping Config API（取得：最小） ▼ ---
@amazon_bp.route("/get_shipping_config", methods=["GET"])
def get_shipping_config():
    try:
        user_id = int(request.args.get("user_id"))
        # サイズ上限は配送先国ごとに規定が異なるため、実際に選択中のcountry_codeを使う
        country_code = (request.args.get("country_code") or "ALL").upper()

        from amazon.db import get_conn
        conn = get_conn("a_pricing_settings.db")
        cur = conn.cursor()

        # --- 梱包補正設定（全国共通：ALL固定） ---
        cur.execute("""
            SELECT padding_cm, pack_ratio, volumetric_divisor
            FROM shipping_config
            WHERE user_id=%s AND country_code='ALL'
        """, (user_id,))

        all_row = cur.fetchone()

        # --- キャリア別サイズ上限（配送先国別。国別に登録が無ければ未設定扱い） ---
        cur.execute(f"""
            SELECT {", ".join(CARRIER_LIMIT_COLUMNS + SHIP_RATIO_COLUMNS)}
            FROM shipping_config
            WHERE user_id=%s AND UPPER(country_code)=%s
        """, (user_id, country_code))

        limit_row = cur.fetchone()

        conn.close()

        data = {
            "padding_cm": all_row["padding_cm"] if all_row else 0,
            "pack_ratio": all_row["pack_ratio"] if all_row else 0,
            "volumetric_divisor": all_row["volumetric_divisor"] if all_row else 5000,
        }
        for col in CARRIER_LIMIT_COLUMNS:
            data[col] = limit_row[col] if limit_row else None
        # 送料比率の上限（配送先国別）
        data["ship_ratio_limit_enabled"] = bool(limit_row and limit_row["ship_ratio_limit_enabled"])
        data["ship_ratio_limit_percent"] = limit_row["ship_ratio_limit_percent"] if limit_row else None

        return jsonify({"status": "success", "data": data}), 200

    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

# --- ▼ SECTION 01-2: サイズ上限取得（出品管理画面の絞り込み・pricingのINACTIVE判定用） ▼ ---
def get_ems_limits(user_id: int, country_code: str) -> Dict:
    """
    padding_cm（梱包補正：country_code='ALL'の共通行）と、
    キャリア別サイズ上限（EMS/FedEx/DHL：配送先国別の行）をまとめて取得する。
    戻り値: {"padding_cm": float, "<カラム名>": float or None, ...}
    """
    from amazon.db import get_conn
    conn = get_conn("a_pricing_settings.db")
    cur = conn.cursor()

    cur.execute("""
        SELECT padding_cm FROM shipping_config
        WHERE user_id = %s AND country_code = 'ALL'
    """, (user_id,))
    all_row = cur.fetchone()

    cur.execute(f"""
        SELECT {", ".join(CARRIER_LIMIT_COLUMNS)}
        FROM shipping_config
        WHERE user_id = %s AND UPPER(country_code) = UPPER(%s)
    """, (user_id, country_code))
    limit_row = cur.fetchone()

    conn.close()

    result = {
        "padding_cm": float(all_row["padding_cm"]) if all_row and all_row["padding_cm"] is not None else 0.0,
    }
    for col in CARRIER_LIMIT_COLUMNS:
        result[col] = _to_float_or_none(limit_row[col]) if limit_row else None
    return result


def has_any_size_limit(limits: Dict) -> bool:
    """1つでもサイズ上限が入力されていれば True"""
    return any(limits.get(col) is not None for col in CARRIER_LIMIT_COLUMNS)


def find_size_limit_hits(length_cm, width_cm, height_cm, limits: Dict) -> list:
    """
    梱包補正後の寸法で、キャリア別サイズ上限を超えている項目を返す（純計算）。
    戻り値例: ["DHL 最長辺 102.0>100", "FedEx 2番目の辺 78.0>76"]（超えていなければ空リスト）
    寸法が1つでも無ければ判定しない（空リスト）。
    """
    if not length_cm or not width_cm or not height_cm:
        return []

    padding = float(limits.get("padding_cm") or 0.0)
    sides = sorted(
        [float(length_cm) + padding, float(width_cm) + padding, float(height_cm) + padding],
        reverse=True,
    )
    longest, second = sides[0], sides[1]
    # 最長辺 + 胴回り = 最長辺 + 2×(残り2辺)
    girth_total = longest + 2 * (sides[1] + sides[2])
    measured = {"longest": longest, "second": second, "girth": girth_total}
    label = {"longest": "最長辺", "second": "2番目の辺", "girth": "長さ+胴回り"}

    hits = []
    for carrier, kind, col in CARRIER_LIMIT_FIELDS:
        limit = limits.get(col)
        if limit is None:
            continue
        if measured[kind] > float(limit):
            hits.append(f"{carrier} {label[kind]} {measured[kind]:.1f}>{float(limit):g}")
    return hits

# --- ▼ SECTION 02: 内部ユーティリティ（純計算） ▼ ---
def _calc_volumetric_weight(length_cm: float, width_cm: float, height_cm: float, volumetric_divisor: float,) -> float:
    """
    容積重量算定（事実データは変更しない）
    """
    if not all([length_cm, width_cm, height_cm, volumetric_divisor]):
        return 0.0

    return (length_cm * width_cm * height_cm) / volumetric_divisor

# --- ▼ SECTION 03: 切り上げ丸め処理 ▼ ---
def _round_up_weight(weight_kg: float, round_unit_kg: float) -> float:
    """
    指定単位で切り上げ
    - 1.0kg以下：100g刻み
    - 1.0kg超  ：round_unit_kg（例: 0.5kg）
    """
    if weight_kg <= 0:
        return weight_kg

    # --- ▼ 1.0kg未満 100g刻み ▼ ---
    if weight_kg <= 1.0:
        unit = 0.1
    else:
        unit = round_unit_kg
    # --- ▲ 1.0kg以上 500g刻み ▲ ---

    if unit <= 0:
        return weight_kg

    return math.ceil(weight_kg / unit) * unit

# --- ▼ SECTION 04: Shipping 重量算定（公開API） ▼ ---
def shipping_calc(normalized: Dict, shipping_config: Dict, override: Optional[Dict] = None,) -> Dict:
    """
    純算定（DB / API / UI 非依存）
    """

    # --- ① 事実データ ---
    length_cm = float(normalized.get("length_cm") or 0.0)  
    width_cm  = float(normalized.get("width_cm") or 0.0)  
    height_cm = float(normalized.get("height_cm") or 0.0)  
    actual_weight_kg = float(normalized.get("actual_weight_kg") or 0.0) 

    # --- ② 算定条件 ---
    volumetric_divisor = float(shipping_config.get("volumetric_divisor", 5000.0))
    round_unit_kg   = 0.5
    min_billable_kg = 0.1

    # ★ 補正値（今回の本命）
    padding_cm = float(shipping_config.get("padding_cm", 0.0))
    pack_ratio_percent = float(shipping_config.get("pack_ratio", 0.0))
    pack_ratio = 1 + (pack_ratio_percent / 100) 

    # --- ③ 実重量補正（重量補正） ---
    corrected_actual_weight_kg = actual_weight_kg * pack_ratio

    # --- ④ 寸法補正（容積重量用） ---
    corrected_length_cm = length_cm + padding_cm
    corrected_width_cm  = width_cm  + padding_cm
    corrected_height_cm = height_cm + padding_cm

    # --- ⑤ 容積重量（寸法補正後） ---
    volumetric_weight_kg = _calc_volumetric_weight(
        corrected_length_cm,
        corrected_width_cm,
        corrected_height_cm,
        volumetric_divisor,
    )

    # --- ⑥ 請求重量（未丸め） ---
    billable_weight_kg = max(
        corrected_actual_weight_kg,
        volumetric_weight_kg,
        min_billable_kg,
    )

    # --- ⑦ 請求重量（丸め後） ---
    billable_weight_kg_rounded = _round_up_weight(
        billable_weight_kg,
        round_unit_kg,
    )

    return {
        # 事実
        "actual_weight_kg": round(actual_weight_kg, 3),
        "actual_weight_kg_corrected": round(corrected_actual_weight_kg, 3),

        # 容積
        "volumetric_weight_kg": round(volumetric_weight_kg, 3),

        # 請求重量
        "billable_weight_kg": round(billable_weight_kg, 3),
        "billable_weight_kg_rounded": round(billable_weight_kg_rounded, 3),
    }

# --- ▼ SECTION 05: Shipping Config API（保存：最小） ▼ ---
@amazon_bp.route("/update_shipping_config", methods=["POST"])
def update_shipping_config():
    try:
        data = request.get_json(force=True) or {}
        user_id = int(data.get("user_id"))
        # country_code  = data.get("country_code") #TopページPricing設定を国別で個別に保存する場合は戻す
        country_code = "ALL"

        # EMSサイズ上限は配送先国ごとに規定が異なるため、実際に選択中のcountry_codeで保存する
        ems_country_code = (data.get("country_code") or "ALL").upper()

        padding_cm = data.get("padding_cm")
        pack_ratio = data.get("pack_ratio")
        volumetric_divisor = data.get("volumetric_divisor")

        # キャリア別サイズ上限（空欄はNone＝判定しない）
        limit_values = [_to_float_or_none(data.get(col)) for col in CARRIER_LIMIT_COLUMNS]

        from amazon.db import get_conn
        conn = get_conn("a_pricing_settings.db")
        cur = conn.cursor()

        now_utc = datetime.utcnow().isoformat()

        # upsert（SQLite）
        cur.execute("""
            INSERT INTO shipping_config (user_id, country_code, padding_cm, pack_ratio, volumetric_divisor, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT(user_id, country_code) DO UPDATE SET
              padding_cm=excluded.padding_cm,
              pack_ratio=excluded.pack_ratio,
              volumetric_divisor=excluded.volumetric_divisor,
              updated_at=%s
        """, (user_id, country_code, padding_cm, pack_ratio, volumetric_divisor, now_utc, now_utc))

        # --- ▼ キャリア別サイズ上限（配送先国別）の upsert ▼ ---
        cols_sql = ", ".join(CARRIER_LIMIT_COLUMNS)
        placeholders = ", ".join(["%s"] * len(CARRIER_LIMIT_COLUMNS))
        update_sql = ",\n              ".join(f"{c}=excluded.{c}" for c in CARRIER_LIMIT_COLUMNS)
        cur.execute(f"""
            INSERT INTO shipping_config (user_id, country_code, {cols_sql}, updated_at)
            VALUES (%s, %s, {placeholders}, %s)
            ON CONFLICT(user_id, country_code) DO UPDATE SET
              {update_sql},
              updated_at=%s
        """, (user_id, ems_country_code, *limit_values, now_utc, now_utc))

        # --- ▼ 送料比率の上限（配送先国別。キーが送られてきた時だけ保存＝古い画面から保存しても消さない） ▼ ---
        if "ship_ratio_limit_enabled" in data:
            ratio_enabled = 1 if data.get("ship_ratio_limit_enabled") else 0
            ratio_percent = _to_float_or_none(data.get("ship_ratio_limit_percent"))
            cur.execute("""
                UPDATE shipping_config
                SET ship_ratio_limit_enabled = %s, ship_ratio_limit_percent = %s, updated_at = %s
                WHERE user_id = %s AND UPPER(country_code) = %s
            """, (ratio_enabled, ratio_percent, now_utc, user_id, ems_country_code))

        conn.commit()
        conn.close()

        # --- ▼ 既存 listed_items の容積重量・請求重量を新しい設定で再計算 ▼ ---
        # 保存済みのDB値は情報取得時点の古い設定のままになっており、
        # ソート（DB値基準）と画面表示（都度再計算）がズレる原因になるため、
        # 設定変更のたびに既存全件を再計算してDBへ反映する。
        # Flask開発サーバーはシングルスレッドで動作しているため、件数が多いと
        # ここで同期実行すると他の全リクエストがブロックされてフリーズして見える。
        # そのためTTL/FIRSTループと同様にバックグラウンドスレッドで実行する。
        threading.Thread(
            target=_recompute_billable_weights,
            args=(user_id, {
                "padding_cm": padding_cm if padding_cm is not None else 0.0,
                "pack_ratio": pack_ratio if pack_ratio is not None else 0.0,
                "volumetric_divisor": volumetric_divisor if volumetric_divisor is not None else 5000.0,
            }),
            daemon=True,
        ).start()

        return jsonify({"status": "success"}), 200

    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

# --- ▼ SECTION 07: listed_items 容積重量・請求重量の一括再計算 ▼ ---
def _recompute_billable_weights(user_id: int, shipping_config: dict) -> int:
    from amazon.db import get_conn

    db_paths = ["listed_items"]

    updated = 0

    for db_path in db_paths:
        conn = get_conn(db_path)
        cur = conn.cursor()

        cur.execute("""
            SELECT asin, region_marketplace_id, length_cm, width_cm, height_cm, actual_weight_kg
            FROM listed_items
            WHERE user_id = %s
            AND length_cm IS NOT NULL
            AND width_cm IS NOT NULL
            AND height_cm IS NOT NULL
        """, (user_id,))

        rows = cur.fetchall()

        for row in rows:
            normalized = {
                "length_cm": row["length_cm"],
                "width_cm": row["width_cm"],
                "height_cm": row["height_cm"],
                "actual_weight_kg": row["actual_weight_kg"],
            }

            calc_result = shipping_calc(normalized, shipping_config)

            cur.execute("""
                UPDATE listed_items
                SET volumetric_weight_kg = %s,
                    billable_weight_kg = %s
                WHERE user_id = %s
                AND asin = %s
                AND region_marketplace_id = %s
            """, (
                calc_result["volumetric_weight_kg"],
                calc_result["billable_weight_kg_rounded"],
                user_id,
                row["asin"],
                row["region_marketplace_id"],
            ))

            updated += 1

        conn.commit()
        conn.close()

    return updated

# --- ▼ SECTION 06: Shipping 送料算定（表示用・最安） ▼ ---
def calc_min_shipping_fee(billable_weight_kg: float, user_id: int, marketplace_id: str, SHIPPING_RATE_ROWS=None) -> float | None:
    """
    請求重量(kg)から送料表を引き、送料を返す（価格計算用）
    - DB保存なし
    - 固定送料（fixed_shipping_price）が設定されていればそれを優先
    - 未設定なら carrier_1/2/3 の最安を返す（従来通り）
    """
    if not billable_weight_kg or billable_weight_kg <= 0:
        return None

    SHIPPING_RATE_ROWS = SHIPPING_RATE_ROWS or []  

    weight_g = int(round(billable_weight_kg * 1000))

    row = None 

    for r in SHIPPING_RATE_ROWS: 

        if (
            r["weight_from_g"] <= weight_g
            and
            r["weight_to_g"] >= weight_g
        ):
            row = r
            break    

    if not row:
        return None

    # --- ▼ 固定送料が設定されていれば、それを最優先で採用 ▼ ---
    fixed = row.get("fixed_shipping_price")
    if fixed is not None:
        try:
            fixed_value = float(fixed)
            if fixed_value > 0:
                return fixed_value
        except (TypeError, ValueError):
            pass  # 万一おかしな値でもここでは無視し、下の従来計算にフォールバック

    # --- ▼ 固定送料が無ければ、従来通りCarrier1〜3の最安値 ▼ ---
    prices = [
        float(row["carrier_1_price"]),
        float(row["carrier_2_price"]),
        float(row["carrier_3_price"])
    ]  

    prices = [p for p in prices if p > 0]  
    return min(prices) if prices else None
