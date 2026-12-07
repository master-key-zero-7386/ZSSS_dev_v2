# ==========================================
# ファイル名: amazon\core\category_fee.py
# 目的: カテゴリ別手数料率 ― 商品タイプ（カタログの productType）ごとに、
#       値段の計算に使う「Amazon手数料率」と「最低利益率」を置き換える。
#   - 表は国ごと。値段の計算に使うのは「適用」（applied=1）の行だけ。適用の無い行・表に無い商品タイプは
#     pricing_master_rules のまま（値段は1円も変わらない）。国全体の ON/OFF は 2026-12-07 にやめた
#     （pricing_category_fee_settings.enabled は古い値が残るだけで使わない）
#   - 手数料率は pricing_master_rules.amazon_fee_rate と同じ意味（式の中で ×(1+税率) される）。
#     Amazon の手数料表の%をそのまま入れれば、決済の実績と合う（AU のおもちゃ 12%・CA 15%）
#   - 保存で変わった行は pricing_category_fee_history に残す（採用履歴。見るだけ）
#   - 最初に画面を開いた国には、おもちゃ系の商品タイプを適用なしで入れておく
#   - 決済の実績（参考）は amazon/adapters/orbit_category_fee.py。画面には手数料表と同じ基準に直して出す
#     （to_setting_basis。GST などの国ごとの仕組みは画面に出さない）
# ==========================================

import json
from datetime import datetime

from amazon.db import get_conn

# 決済の実績で手数料14.5〜15%だったおもちゃ系（2026年8〜10月の AU・CA）
DEFAULT_PRODUCT_TYPES = [
    "TOY_FIGURE", "FIGURINE", "TOYS_AND_GAMES", "COLLECTIBLE_CARD", "ART_CRAFT_KIT",
    "NON_RIDING_TOY_VEHICLE", "TOY_VEHICLE_SET", "PRETEND_PLAY_TOY", "TABLETOP_GAME",
]
DEFAULT_FEE_RATES = {"AU": 12.0, "CA": 15.0, "US": 15.0}
DEFAULT_MIN_PROFIT_RATE = 0.0

# 決済の実績（手数料 ÷ 税抜の販売額）を「Amazon の手数料表の率」（＝表に入れる率）に直す割り数。
# AU は手数料が税込の値段にかかり、さらに手数料に GST 10% が付くので 実績 ≒ 手数料表 × 1.1 × 1.1。CA はそのまま。
# ★ 新しい国を増やすときは、その国の決済の仕組みを調べてここに足す（画面の利用者は意識しない）
ACTUAL_TO_SETTING_DIVISOR = {"AU": 1.21}
DEFAULT_GAP_THRESHOLD = 0.5  # 画面の判定（表の率と実績のズレ）の幅の初期値。値段には使わない


def to_setting_basis(country_code: str, actual_rate):
    """決済の実績（%）を手数料表と同じ基準（小数1桁）に直す。"""
    if actual_rate is None:
        return None
    return round(float(actual_rate) / ACTUAL_TO_SETTING_DIVISOR.get((country_code or "").upper(), 1.0), 1)


# --- ▼ SECTION 01: 設定の読み書き ▼ ---
def _seed_defaults(cur, user_id: int, country_code: str):
    now = datetime.utcnow().isoformat()
    cur.execute(
        "INSERT INTO pricing_category_fee_settings (user_id, country_code, enabled, updated_at) "
        "VALUES (%s, %s, 0, %s) ON CONFLICT (user_id, country_code) DO NOTHING",
        (user_id, country_code, now),
    )
    fee = DEFAULT_FEE_RATES.get(country_code)
    if fee is None:
        return
    for pt in DEFAULT_PRODUCT_TYPES:
        cur.execute(
            "INSERT INTO pricing_category_fee_rules "
            "(user_id, country_code, product_type, fee_rate, min_profit_rate, applied, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, 0, %s) ON CONFLICT (user_id, country_code, product_type) DO NOTHING",
            (user_id, country_code, pt, fee, DEFAULT_MIN_PROFIT_RATE, now),
        )


def get_category_fee_settings(user_id: int, country_code: str, *, seed: bool = False) -> dict:
    """{enabled, gap_threshold, rows: [{product_type, fee_rate, min_profit_rate, applied, applied_at}]}。
    enabled は「適用の行が1つでもあるか」（カート取得状況の記録用。国の ON/OFF はもう無い）。
    seed=True なら初回に既定を入れる"""
    country_code = (country_code or "").upper()
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT gap_threshold FROM pricing_category_fee_settings WHERE user_id = %s AND country_code = %s",
            (user_id, country_code),
        )
        row = cur.fetchone()
        if row is None and seed:
            _seed_defaults(cur, user_id, country_code)
            conn.commit()
        cur.execute(
            "SELECT product_type, fee_rate, min_profit_rate, COALESCE(applied, 0) AS applied, applied_at "
            "FROM pricing_category_fee_rules WHERE user_id = %s AND country_code = %s ORDER BY product_type",
            (user_id, country_code),
        )
        rows = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()
    for r in rows:
        r["applied"] = bool(r["applied"])
    gap = row["gap_threshold"] if row and row["gap_threshold"] is not None else DEFAULT_GAP_THRESHOLD
    return {"enabled": any(r["applied"] for r in rows), "gap_threshold": float(gap), "rows": rows}


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _history_actions(old, new):
    """1行の変更 → 履歴の action のリスト（old/new は None か {fee_rate, min_profit_rate, applied}）"""
    if old is None:
        return ["add"]
    if new is None:
        return ["delete"]
    acts = []
    if old["applied"] != new["applied"]:
        acts.append("apply" if new["applied"] else "unapply")
    if old["fee_rate"] != new["fee_rate"] or old["min_profit_rate"] != new["min_profit_rate"]:
        acts.append("change")
    return acts


def save_category_fee_settings(user_id: int, country_code: str, rows: list, *,
                               gap_threshold=None, actuals: dict = None) -> dict:
    """表を丸ごと入れ替える（画面に無い商品タイプは消える）。変わった行は採用履歴に残す。
    rows: [{product_type, fee_rate, min_profit_rate, applied}]。gap_threshold は判定の幅（表示だけ）。
    actuals: {商品タイプ: {"rate", "count"}}（履歴に「その時の実績」として残す。無くてもよい）"""
    country_code = (country_code or "").upper()
    now = datetime.utcnow().isoformat()
    gap = _num(gap_threshold)
    if gap is None or gap < 0:
        gap = DEFAULT_GAP_THRESHOLD
    actuals = actuals or {}
    clean = {}
    for r in rows or []:
        pt = (r.get("product_type") or "").strip().upper()
        if pt:
            clean[pt] = {"fee_rate": _num(r.get("fee_rate")), "min_profit_rate": _num(r.get("min_profit_rate")),
                         "applied": bool(r.get("applied"))}

    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT product_type, fee_rate, min_profit_rate, COALESCE(applied, 0) AS applied, applied_at "
            "FROM pricing_category_fee_rules WHERE user_id = %s AND country_code = %s",
            (user_id, country_code),
        )
        old_rows = {r["product_type"]: {"fee_rate": r["fee_rate"], "min_profit_rate": r["min_profit_rate"],
                                        "applied": bool(r["applied"]), "applied_at": r["applied_at"]}
                    for r in cur.fetchall()}

        cur.execute(
            "INSERT INTO pricing_category_fee_settings (user_id, country_code, enabled, gap_threshold, updated_at) "
            "VALUES (%s, %s, 0, %s, %s) ON CONFLICT (user_id, country_code) "
            "DO UPDATE SET gap_threshold = EXCLUDED.gap_threshold, updated_at = EXCLUDED.updated_at",
            (user_id, country_code, gap, now),
        )
        cur.execute(
            "DELETE FROM pricing_category_fee_rules WHERE user_id = %s AND country_code = %s",
            (user_id, country_code),
        )
        for pt, n in clean.items():
            o = old_rows.get(pt)
            # 適用日：適用を始めたとき・適用中に率を変えたときは今、それ以外は前のまま（適用なしは空）
            if not n["applied"]:
                applied_at = None
            elif o and o["applied"] and o["applied_at"] and \
                    o["fee_rate"] == n["fee_rate"] and o["min_profit_rate"] == n["min_profit_rate"]:
                applied_at = o["applied_at"]
            else:
                applied_at = now
            cur.execute(
                "INSERT INTO pricing_category_fee_rules "
                "(user_id, country_code, product_type, fee_rate, min_profit_rate, applied, applied_at, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (user_id, country_code, pt, n["fee_rate"], n["min_profit_rate"], 1 if n["applied"] else 0,
                 applied_at, now),
            )

        for pt in sorted(set(old_rows) | set(clean)):
            o, n = old_rows.get(pt), clean.get(pt)
            a = actuals.get(pt) or {}
            for act in _history_actions(o, n):
                cur.execute(
                    "INSERT INTO pricing_category_fee_history "
                    "(user_id, country_code, product_type, action, old_fee_rate, new_fee_rate, "
                    " old_min_profit_rate, new_min_profit_rate, old_applied, new_applied, "
                    " actual_rate, actual_count, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (user_id, country_code, pt, act,
                     o["fee_rate"] if o else None, n["fee_rate"] if n else None,
                     o["min_profit_rate"] if o else None, n["min_profit_rate"] if n else None,
                     (1 if o["applied"] else 0) if o else None, (1 if n["applied"] else 0) if n else None,
                     a.get("rate"), a.get("count"), now),
                )
        conn.commit()
    finally:
        conn.close()
    return get_category_fee_settings(user_id, country_code)


def get_category_fee_history(user_id: int, country_code: str, limit: int = 500) -> list:
    """採用履歴（新しい順）。見るだけ"""
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT product_type, action, old_fee_rate, new_fee_rate, old_min_profit_rate, new_min_profit_rate, "
            "old_applied, new_applied, actual_rate, actual_count, created_at "
            "FROM pricing_category_fee_history WHERE user_id = %s AND country_code = %s "
            "ORDER BY created_at DESC, id DESC LIMIT %s",
            (user_id, (country_code or "").upper(), limit),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


# --- ▼ SECTION 02: 商品タイプの取得（この環境の catalog_cache。REGION を優先、無ければ HOME） ▼ ---
def _types_from_json(text, marketplace_id):
    if not text:
        return None, None
    try:
        types = json.loads(text).get("productTypes") or []
    except (TypeError, ValueError, AttributeError):
        return None, None
    exact = next((t.get("productType") for t in types if t.get("marketplaceId") == marketplace_id), None)
    first = next((t.get("productType") for t in types if t.get("productType")), None)
    return exact, first


def load_product_types(asins, marketplace_id: str) -> dict:
    """{asin: 商品タイプ}（その国の分 ＞ 他の国の分）"""
    asins = [a for a in set(asins or []) if a]
    if not asins:
        return {}
    conn = get_conn("a_catalog_cache.db")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT asin, region_raw_json, home_raw_json FROM catalog_cache WHERE asin = ANY(%s)",
            (asins,),
        )
        rows = cur.fetchall()
    finally:
        conn.close()

    exact, fallback = {}, {}
    for r in rows:
        for text in (r["region_raw_json"], r["home_raw_json"]):
            e, f = _types_from_json(text, marketplace_id)
            if e:
                exact.setdefault(r["asin"], e)
            if f:
                fallback.setdefault(r["asin"], f)
    return {a: exact.get(a) or fallback.get(a) for a in asins if exact.get(a) or fallback.get(a)}


# --- ▼ SECTION 03: 値段の計算への適用 ▼ ---
def apply_category_fee(rules: dict, *, user_id: int, country_code: str, asin: str, marketplace_id: str) -> dict:
    """その ASIN の商品タイプが表にあって「適用」なら、手数料率・最低利益率を置き換えた rules のコピーを返す。
    それ以外は rules をそのまま返す（適用の行が無い国は、商品タイプも調べずに今のまま）"""
    if not rules or not asin:
        return rules
    # 出品の値段の計算を止めないよう、ここで失敗したら今の設定のまま計算する
    try:
        applied_rows = [r for r in get_category_fee_settings(user_id, country_code)["rows"] if r["applied"]]
        if not applied_rows:
            return rules
        ptype = load_product_types([asin], marketplace_id).get(asin)
    except Exception as e:
        print(f"[category_fee] apply_category_fee skipped ({country_code} {asin}): {e}")
        return rules
    rule = next((r for r in applied_rows if r["product_type"] == ptype), None) if ptype else None
    if not rule:
        return rules

    out = dict(rules)
    if rule["fee_rate"] is not None:
        out["amazon_fee_rate"] = rule["fee_rate"]
    if rule["min_profit_rate"] is not None:
        out["min_profit_rate"] = rule["min_profit_rate"]
    out["category_fee_product_type"] = ptype
    return out


# --- ▼ SECTION 04: 試算（ON にしたら最低価格が何%変わるか。値段も DB も変えない） ▼ ---
# 最低価格 P_min = 総原価 ÷ 分母 ÷ 為替 なので、同じ商品なら 新P_min ÷ 旧P_min ＝ 旧分母 ÷ 新分母。
# 商品タイプごとに一律の%になる。最低価格で出品中（final_price ≒ min_price）の商品はこの%だけ値段が上がる。
def _denom(fee_rate, min_profit_rate, rules):
    r = float(fee_rate or 0) / 100
    g = float(rules.get("gst_rate") or 0) / 100
    m = float(min_profit_rate or 0) / 100
    rem = float(rules.get("oversea_remittance_fee_rate") or 0) / 100
    return 1 - (r * (1 + g)) - g - m - rem


def simulate_category_fee(user_id: int, country_code: str, marketplace_id: str, rows: list, base_rules: dict) -> dict:
    country_code = (country_code or "").upper()
    rule_map = {}
    for r in rows or []:
        pt = (r.get("product_type") or "").strip().upper()
        if pt:
            rule_map[pt] = r

    conn = get_conn("listed_items")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT asin, final_price, min_price FROM listed_items "
            "WHERE user_id = %s AND region_marketplace_id = %s AND UPPER(COALESCE(listing_status, '')) = 'LIVE'",
            (user_id, marketplace_id),
        )
        items = cur.fetchall()
    finally:
        conn.close()

    types = load_product_types([i["asin"] for i in items], marketplace_id)
    old_denom = _denom(base_rules.get("amazon_fee_rate"), base_rules.get("min_profit_rate"), base_rules)

    result = {}
    for pt, r in rule_map.items():
        fee = _num(r.get("fee_rate"))
        m_min = _num(r.get("min_profit_rate"))
        new_denom = _denom(
            base_rules.get("amazon_fee_rate") if fee is None else fee,
            base_rules.get("min_profit_rate") if m_min is None else m_min,
            base_rules,
        )
        change = round((old_denom / new_denom - 1) * 100, 1) if new_denom > 0 and old_denom > 0 else None
        result[pt] = {"product_type": pt, "live": 0, "at_floor": 0, "change_pct": change}

    for i in items:
        pt = types.get(i["asin"])
        if pt not in result:
            continue
        result[pt]["live"] += 1
        try:
            fp, mp = float(i["final_price"]), float(i["min_price"])
            if mp > 0 and abs(fp - mp) <= 0.011:
                result[pt]["at_floor"] += 1
        except (TypeError, ValueError):
            pass

    rows_out = sorted(result.values(), key=lambda x: (-x["live"], x["product_type"]))
    return {
        "live_total": len(items),
        "rows": rows_out,
        "affected": sum(x["live"] for x in rows_out),
        "affected_at_floor": sum(x["at_floor"] for x in rows_out),
    }
