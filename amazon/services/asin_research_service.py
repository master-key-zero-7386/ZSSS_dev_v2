# ==========================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ----------------------------------------------------------
# ファイル名: amazon/services/asin_research_service.py
# 目的: 分析タブ「ASIN リサーチ」
#   過去に売れた ASIN（バイヤー履歴）や CSV の ASIN を「バッチ」に入れ、JP と調べる国のカタログ・値段を取って、
#   今出品したらいくらで出て利益が出るか・出品できない理由は何かを見る。分析だけの道具。
#   - 出品（listed_items）・Pre・pricing_cache・catalog_cache には一切書かない。出品も Pre 登録もしない
#   - 値段の計算は出品と同じ部品（送料・手数料・カテゴリ別手数料率・最低価格・出品価格の決め方）を使う
#   - 取得はボタンを押したときだけ。裏のスレッドで20件ずつ。TTL と同じ順番待ち（wait_for_*_batch_slot）に並び、
#     さらに間を空けて TTL の取り分を残す。停止ボタンで束の切れ目で止まる。取れた分は残る
#   - API はこの環境のアカウントだけを使う（国はこの環境の marketplaces にある国だけ）
#   - バイヤー履歴から読むのは ASIN・注文番号（マーケットの判定）・日付・商品名だけ。買い手の個人情報は持たない
#     マーケットは注文番号の先頭で決める（1=US、2/5=AU（NZ 発送も AU）、7=CA）。発送先の国は見ない
# ==========================================================

import csv
import io
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from amazon.db import get_conn

JST = timezone(timedelta(hours=9))
BATCH_SIZE = 20
MAX_ATTEMPTS = 3                 # まとめ取り全体の失敗（429 等）は同じ束を3回まで取り直す
PRICING_EXTRA_WAIT_SEC = 20.0    # 価格のまとめ取りのあと、TTL に順番を譲るために空ける時間
CATALOG_EXTRA_WAIT_SEC = 2.0     # カタログのまとめ取りのあと空ける時間
ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")

MARKET_BY_PREFIX = {"1": "US", "2": "AU", "5": "AU", "7": "CA"}

NG_LABELS = {
    "BLACKLIST_BRAND": "ブランドNG",
    "BLACKLIST_ASIN": "ASIN NG",
    "NG_WORD": "NGワード",
    "SIZE_LIMIT": "サイズ上限",
    "SHIP_RATIO": "送料比率",
    "NO_CATALOG": "寸法なし",
    "NO_SHIP_RATE": "送料表外",
    "NO_JP_OFFER": "JP出品なし",
    "JP_FILTERED": "仕入条件に合うJP出品なし",
    "JP_NOT_FOUND": "JPに無い",
    "REGION_NOT_FOUND": "出品先に無い",
    "MAX_PRICE": "上限価格超え",
    "COMPETITOR_RATIO": "他社より高すぎ",
    "NOT_FETCHED": "未取得",
}

# 取得の進み具合（プロセス内だけ。再起動で消えるが、取れた分は DB に残る）
_progress = {}
_progress_lock = threading.Lock()


def _now_iso():
    return datetime.utcnow().isoformat()


def _now_jst_str():
    return datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")


def market_from_order_id(order_id):
    s = (order_id or "").strip()
    return MARKET_BY_PREFIX.get(s[:1]) if s else None


def get_progress(batch_id: int) -> dict:
    with _progress_lock:
        return dict(_progress.get(batch_id) or {})


def _set_progress(batch_id, **kw):
    with _progress_lock:
        _progress.setdefault(batch_id, {}).update(kw)


def request_stop(batch_id: int) -> bool:
    with _progress_lock:
        p = _progress.get(batch_id)
        if not p or not p.get("running"):
            return False
        p["stop_requested"] = True
        return True


def _stop_requested(batch_id) -> bool:
    with _progress_lock:
        return bool((_progress.get(batch_id) or {}).get("stop_requested"))


# --- ▼ SECTION 01: 国・バッチ ▼ ---
def get_research_countries(user_id: int) -> list:
    """この環境のアカウントに設定がある出品先の国（HOME 以外）"""
    conn = get_conn("a_marketplaces.db")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT UPPER(country_code) AS country_code, marketplace_id FROM marketplaces "
            "WHERE user_id = %s AND COALESCE(home_flag, 0) <> 1 ORDER BY country_code",
            (user_id,),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_batches(user_id: int) -> list:
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT b.id, b.name, b.country_code, b.created_at, b.fetched_at,
                   COUNT(i.id) AS item_count,
                   COUNT(i.fetched_at) AS fetched_count
            FROM asin_research_batches b
            LEFT JOIN asin_research_items i ON i.batch_id = b.id
            WHERE b.user_id = %s
            GROUP BY b.id ORDER BY b.id DESC
            """,
            (user_id,),
        )
        out = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()
    for b in out:
        b["running"] = bool(get_progress(b["id"]).get("running"))
    return out


def get_batch(user_id: int, batch_id: int):
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM asin_research_batches WHERE id = %s AND user_id = %s", (batch_id, user_id))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def create_batch(user_id: int, name: str, country_code: str) -> dict:
    name = (name or "").strip()
    country_code = (country_code or "").strip().upper()
    if not name:
        raise ValueError("名前を入れてください")
    mp = next((c for c in get_research_countries(user_id) if c["country_code"] == country_code), None)
    if not mp:
        raise ValueError(f"{country_code} はこの環境のアカウントに設定がありません")
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO asin_research_batches (user_id, name, country_code, marketplace_id, created_at) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (user_id, name, country_code, mp["marketplace_id"], _now_iso()),
        )
        new_id = cur.fetchone()["id"]
        conn.commit()
    finally:
        conn.close()
    return {"id": new_id}


def delete_batch(user_id: int, batch_id: int):
    if get_progress(batch_id).get("running"):
        raise ValueError("取得中は消せません。停止してからにしてください")
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM asin_research_batches WHERE id = %s AND user_id = %s", (batch_id, user_id))
        if not cur.fetchone():
            raise ValueError("バッチが見つかりません")
        cur.execute("DELETE FROM asin_research_items WHERE batch_id = %s AND user_id = %s", (batch_id, user_id))
        cur.execute("DELETE FROM asin_research_batches WHERE id = %s AND user_id = %s", (batch_id, user_id))
        conn.commit()
    finally:
        conn.close()


# --- ▼ SECTION 02: 読み込み（バイヤー履歴・CSV）と書き出し ▼ ---
def _upsert_sources(user_id: int, batch_id: int, rows: list) -> dict:
    """rows: [{asin, sold_markets, sold_count, first_sold, last_sold, source_name}]
    同じ ASIN が既にあれば、読み込んだ情報（売れた回数など）だけ置き換える。取得済みの値は残す"""
    added = updated = 0
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT asin FROM asin_research_items WHERE batch_id = %s", (batch_id,))
        existing = {r["asin"] for r in cur.fetchall()}
        for r in rows:
            cur.execute(
                """
                INSERT INTO asin_research_items (batch_id, user_id, asin, sold_markets, sold_count, first_sold,
                                                 last_sold, source_name)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (batch_id, asin) DO UPDATE SET
                    sold_markets = excluded.sold_markets, sold_count = excluded.sold_count,
                    first_sold = excluded.first_sold, last_sold = excluded.last_sold,
                    source_name = COALESCE(excluded.source_name, asin_research_items.source_name)
                """,
                (batch_id, user_id, r["asin"], r.get("sold_markets"), r.get("sold_count"),
                 r.get("first_sold"), r.get("last_sold"), r.get("source_name")),
            )
            if r["asin"] in existing:
                updated += 1
            else:
                added += 1
        conn.commit()
    finally:
        conn.close()
    return {"added": added, "updated": updated}


def import_from_buyer_history(user_id: int, batch_id: int, *, markets=None, since=None) -> dict:
    """バイヤー履歴を ASIN ごとにまとめて入れる。markets: ["AU", ...]（空なら全部）/ since: 'YYYY-MM-DD'"""
    if not get_batch(user_id, batch_id):
        raise ValueError("バッチが見つかりません")
    markets = {m.upper() for m in (markets or []) if m}
    conn = get_conn("a_orbit_buyer_history.db")
    try:
        cur = conn.cursor()
        sql = ("SELECT asin, order_id, purchase_date, product_name, quantity_purchased FROM orbit_buyer_history "
               "WHERE user_id = %s AND asin IS NOT NULL AND asin <> ''")
        params = [user_id]
        if since:
            sql += " AND purchase_date >= %s"
            params.append(since)
        cur.execute(sql, params)
        rows = cur.fetchall()
    finally:
        conn.close()

    agg = {}
    skipped_market = 0
    for r in rows:
        mk = market_from_order_id(r["order_id"])
        if markets and mk not in markets:
            skipped_market += 1
            continue
        asin = (r["asin"] or "").strip().upper()
        if not ASIN_RE.match(asin):
            continue
        d = (r["purchase_date"] or "")[:10]
        a = agg.setdefault(asin, {"asin": asin, "markets": set(), "sold_count": 0, "first_sold": None,
                                  "last_sold": None, "source_name": None})
        if mk:
            a["markets"].add(mk)
        a["sold_count"] += 1
        if d:
            a["first_sold"] = min(a["first_sold"] or d, d)
            if not a["last_sold"] or d >= a["last_sold"]:
                a["last_sold"] = d
                a["source_name"] = r["product_name"] or a["source_name"]
        elif not a["source_name"]:
            a["source_name"] = r["product_name"]
    out = []
    for a in agg.values():
        a["sold_markets"] = ",".join(sorted(a.pop("markets")))
        out.append(a)
    res = _upsert_sources(user_id, batch_id, out)
    res.update(orders=len(rows) - skipped_market, asins=len(out))
    return res


_CSV_KEYS = {
    "asin": ("asin",),
    "sold_markets": ("market", "markets", "sold_markets", "マーケット", "売れたマーケット"),
    "sold_count": ("count", "sold_count", "販売数", "売れた回数", "回数"),
    "first_sold": ("first_sold", "初回", "最初に売れた日", "初回販売日"),
    "last_sold": ("last_sold", "最終", "最後に売れた日", "最終販売日"),
    "source_name": ("name", "product_name", "title", "商品名"),
}


def _decode_csv(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp932"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def import_from_csv(user_id: int, batch_id: int, data: bytes) -> dict:
    """ASIN だけの CSV でも、書き出した CSV（マーケット・回数・日付つき）でも読める。
    見出しに ASIN が無ければ、1列目を ASIN として読む"""
    if not get_batch(user_id, batch_id):
        raise ValueError("バッチが見つかりません")
    rows = list(csv.reader(io.StringIO(_decode_csv(data))))
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if not rows:
        raise ValueError("CSV が空です")

    head = [(c or "").strip().lower() for c in rows[0]]
    col = {}
    for key, names in _CSV_KEYS.items():
        for i, h in enumerate(head):
            if h in [n.lower() for n in names]:
                col[key] = i
                break
    if "asin" in col:
        body = rows[1:]
    else:
        col = {"asin": 0}
        body = rows

    def cell(r, key):
        i = col.get(key)
        return (r[i].strip() if i is not None and i < len(r) and r[i] is not None else "") or None

    agg = {}
    bad = 0
    for r in body:
        asin = (cell(r, "asin") or "").upper()
        if not ASIN_RE.match(asin):
            bad += 1
            continue
        try:
            cnt = int(float(cell(r, "sold_count"))) if cell(r, "sold_count") else None
        except ValueError:
            cnt = None
        markets = cell(r, "sold_markets")
        if markets:
            markets = ",".join(sorted({m.strip().upper() for m in re.split(r"[,/ ]+", markets) if m.strip()}))
        item = agg.get(asin)
        if item is None:
            agg[asin] = {"asin": asin, "sold_markets": markets, "sold_count": cnt,
                         "first_sold": (cell(r, "first_sold") or "")[:10] or None,
                         "last_sold": (cell(r, "last_sold") or "")[:10] or None,
                         "source_name": cell(r, "source_name")}
        else:
            # 同じ ASIN が何行もある CSV は、行数を回数として足す（回数の列があればその合計）
            item["sold_count"] = (item["sold_count"] or 1) + (cnt or 1)
    res = _upsert_sources(user_id, batch_id, list(agg.values()))
    res.update(asins=len(agg), bad_rows=bad)
    return res


EXPORT_COLUMNS = [
    ("asin", "ASIN"), ("sold_markets", "market"), ("sold_count", "count"), ("first_sold", "first_sold"),
    ("last_sold", "last_sold"), ("source_name", "name"),
    ("brand", "ブランド"), ("product_type", "商品タイプ"), ("region_group", "大分類"), ("region_rank", "順位"),
    ("home_price", "仕入値(円)"), ("region_lowest", "最安"), ("region_buybox", "カート価格"),
    ("region_offer_count", "出品者数"), ("min_price", "最低出品価格"), ("list_price", "出品価格"),
    ("profit_rate", "利益率%"), ("profit_jpy", "利益(円)"), ("lowest_profit_rate", "最安で売った利益率%"),
    ("ng_labels", "NG理由"), ("listing_status", "今の出品"), ("fetched_at", "取得日時(UTC)"),
]


def export_csv(user_id: int, batch_id: int) -> str:
    data = get_items(user_id, batch_id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([h for _, h in EXPORT_COLUMNS])
    for it in data["items"]:
        w.writerow(["" if it.get(k) is None else it.get(k) for k, _ in EXPORT_COLUMNS])
    return "﻿" + buf.getvalue()


# --- ▼ SECTION 03: 結果の一覧 ▼ ---
def _listing_status_map(user_id: int, marketplace_id: str, asins) -> dict:
    if not asins:
        return {}
    conn = get_conn("listed_items")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT asin, status, listing_status FROM listed_items "
            "WHERE user_id = %s AND region_marketplace_id = %s AND asin = ANY(%s)",
            (user_id, marketplace_id, list(asins)),
        )
        out = {}
        for r in cur.fetchall():
            ls = (r["listing_status"] or "").upper()
            out[r["asin"]] = "LIVE" if ls == "LIVE" else ("Pre" if r["status"] == "pre" else "登録あり")
        return out
    finally:
        conn.close()


def get_items(user_id: int, batch_id: int) -> dict:
    batch = get_batch(user_id, batch_id)
    if not batch:
        raise ValueError("バッチが見つかりません")
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM asin_research_items WHERE batch_id = %s AND user_id = %s ORDER BY id",
                    (batch_id, user_id))
        items = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()
    status = _listing_status_map(user_id, batch["marketplace_id"], [i["asin"] for i in items])
    for it in items:
        it.pop("user_id", None)
        it["listing_status"] = status.get(it["asin"])
        codes = [c for c in (it.get("ng_reasons") or "").split(",") if c]
        if not it.get("fetched_at"):
            codes = ["NOT_FETCHED"]
        it["ng_codes"] = codes
        it["ng_labels"] = " / ".join(NG_LABELS.get(c, c) for c in codes)
    return {"batch": batch, "items": items, "progress": get_progress(batch_id), "ng_labels": NG_LABELS}


# --- ▼ SECTION 04: 値段の計算（出品と同じ部品。DB には research の表だけ書く） ▼ ---
def _load_context(user_id: int, country_code: str, marketplace_id: str) -> dict:
    """1バッチの計算に使う設定をまとめて読む（ASIN ごとに読み直さない）"""
    from amazon.core.price_calculator import get_shipping_config, get_shipping_rate, get_pricing_master_rule
    from amazon.core.fx_rate import get_exchange_rate
    from amazon.core.category_fee import get_category_fee_settings
    from amazon.shipping_calc import get_ems_limits, get_ship_ratio_limit
    from amazon.services.blacklist_service import get_word_blacklist
    from amazon.routes.routes_pricing_v2 import get_brand_blacklist, get_asin_blacklist, _get_offer_filter_rules

    def q1(db, sql, params):
        conn = get_conn(db)
        try:
            cur = conn.cursor()
            cur.execute(sql, params)
            return cur.fetchone()
        finally:
            conn.close()

    home = q1("a_marketplaces.db",
              "SELECT marketplace_id, currency FROM marketplaces WHERE user_id = %s AND home_flag = 1 LIMIT 1",
              (user_id,))
    if not home:
        raise RuntimeError("HOME のマーケットプレイスが設定されていません")
    mm = q1("a_marketplaces_master.db",
            "SELECT tax_mode, currency FROM marketplaces_master WHERE marketplace_id = %s LIMIT 1", (marketplace_id,))
    if not mm:
        raise RuntimeError("出品先の tax_mode / 通貨が見つかりません")
    acc = q1("a_account_master.db",
             "SELECT account_seller_id FROM account_master WHERE user_id = %s AND UPPER(country_code) = UPPER(%s) LIMIT 1",
             (user_id, country_code))

    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT seller_id, shipping_amount FROM shipping_override_master WHERE marketplace_id = %s",
                    (marketplace_id,))
        ov_set, ov_seller_only = set(), set()
        for r in cur.fetchall():
            if r["shipping_amount"] is None:
                ov_seller_only.add(r["seller_id"])
            else:
                ov_set.add((r["seller_id"], float(r["shipping_amount"])))
    finally:
        conn.close()

    cfg = get_shipping_config(user_id) or {}
    rules = get_pricing_master_rule(user_id=user_id, country_code=country_code) or {}
    rules["my_seller_id"] = acc["account_seller_id"] if acc else None
    try:
        applied = {r["product_type"]: r for r in get_category_fee_settings(user_id, country_code)["rows"] if r["applied"]}
    except Exception as e:
        print(f"[asin_research] category fee settings skipped: {e}")
        applied = {}
    try:
        ng_words = get_word_blacklist(user_id, marketplace_id)
    except Exception:
        ng_words = []
    try:
        size_limits = get_ems_limits(user_id, country_code)
    except Exception:
        size_limits = {}
    try:
        ship_ratio_limit = get_ship_ratio_limit(user_id, country_code)
    except Exception:
        ship_ratio_limit = None

    return {
        "user_id": user_id, "country_code": country_code, "marketplace_id": marketplace_id,
        "home_marketplace_id": home["marketplace_id"],
        "tax_mode": mm["tax_mode"],
        "exchange_rate": get_exchange_rate(home["currency"], mm["currency"]),
        "shipping_config": {
            "volumetric_divisor": cfg.get("volumetric_divisor") or 5000,
            "padding_cm": cfg.get("padding_cm") or 0,
            "pack_ratio": cfg.get("pack_ratio") if cfg.get("pack_ratio") is not None else 1.0,
        },
        "rate_rows": get_shipping_rate(user_id, marketplace_id),
        "rules": rules,
        "category_fee": applied,
        "offer_filter_rules": _get_offer_filter_rules(user_id, "ALL"),
        "shipping_override_set": ov_set,
        "shipping_override_seller_only": ov_seller_only,
        "brand_ng": {b.lower() for b in get_brand_blacklist(user_id, marketplace_id, country_code) if b},
        "asin_ng": set(get_asin_blacklist(user_id, marketplace_id, country_code)),
        "ng_words": ng_words,
        "size_limits": size_limits,
        "ship_ratio_limit": ship_ratio_limit,
    }


def _profit(price, calc_result, rules, exchange_rate):
    """出品の計算（update_listing_price -10）と同じ利益の出し方。(利益率%, 利益円)"""
    try:
        if not price or not calc_result or calc_result.get("total_cost") is None:
            return None, None
        total_cost_local = float(calc_result["total_cost"]) / float(exchange_rate)
        r = float(rules.get("amazon_fee_rate") or 0) / 100
        g = float(rules.get("gst_rate") or 0) / 100
        rem = float(rules.get("oversea_remittance_fee_rate") or 0) / 100
        amount = float(price) * (1 - r - g - rem) - total_cost_local
        return round(amount / float(price) * 100, 1), round(amount * float(exchange_rate))
    except Exception:
        return None, None


def calculate_item(ctx: dict, it: dict) -> dict:
    """1 ASIN の計算（純計算。ctx は _load_context）。返すのは research_items の計算結果の列"""
    from amazon.core.price_calculator import calculate_listing_price, calculate_shipping_result
    from amazon.core.pricing_strategy import decide_listing_price
    from amazon.shipping_calc import find_size_limit_hits, calc_ship_ratio
    from amazon.services.blacklist_service import find_ng_word

    out = {k: None for k in ("fee_rate", "min_profit_rate", "shipping_fee", "billable_weight", "min_price",
                             "max_price", "list_price", "profit_rate", "profit_jpy", "lowest_profit_rate")}
    ng = []
    asin = it["asin"]

    # --- カテゴリ別手数料率（その国の表で「適用」の商品タイプだけ。出品の計算と同じ） ---
    rules = dict(ctx["rules"])
    rule = ctx["category_fee"].get(it.get("product_type")) if it.get("product_type") else None
    if rule:
        if rule.get("fee_rate") is not None:
            rules["amazon_fee_rate"] = rule["fee_rate"]
        if rule.get("min_profit_rate") is not None:
            rules["min_profit_rate"] = rule["min_profit_rate"]
    out["fee_rate"] = rules.get("amazon_fee_rate")
    out["min_profit_rate"] = rules.get("min_profit_rate")

    # --- 取れなかった・存在しない ---
    if it.get("jp_catalog_status") == "MISSING" and it.get("home_status") == "NOT_FOUND":
        ng.append("JP_NOT_FOUND")
    if it.get("region_catalog_status") == "MISSING" or it.get("region_status") == "NOT_FOUND":
        ng.append("REGION_NOT_FOUND")

    # --- ブラックリスト・NGワード ---
    brand = (it.get("brand") or "").strip().lower()
    if brand and brand in ctx["brand_ng"]:
        ng.append("BLACKLIST_BRAND")
    if asin in ctx["asin_ng"]:
        ng.append("BLACKLIST_ASIN")
    try:
        if it.get("jp_title") and find_ng_word(it["jp_title"], ctx["ng_words"]):
            ng.append("NG_WORD")
    except Exception:
        pass

    dims_ok = all(it.get(k) for k in ("length_cm", "width_cm", "height_cm", "weight_kg"))
    if not dims_ok:
        ng.append("NO_CATALOG")
    else:
        try:
            if find_size_limit_hits(it["length_cm"], it["width_cm"], it["height_cm"], ctx["size_limits"]):
                ng.append("SIZE_LIMIT")
        except Exception:
            pass

    home_price = it.get("home_price")
    if home_price is None and it.get("home_status") in ("NO_OFFERS", "NOT_FOUND"):
        ng.append("NO_JP_OFFER")
    elif home_price is None and it.get("home_status") == "OK":
        ng.append("JP_FILTERED")    # JP に出品はあるが、仕入条件（評価・発送日数など）に合う出品が無い

    calc_result = None
    if dims_ok:
        sr = calculate_shipping_result(
            {"length_cm": it["length_cm"], "width_cm": it["width_cm"], "height_cm": it["height_cm"],
             "actual_weight_kg": it["weight_kg"]},
            ctx["shipping_config"], ctx["user_id"], ctx["marketplace_id"], ctx["rate_rows"],
        )
        out["billable_weight"] = sr["billable_weight"]
        out["shipping_fee"] = sr["shipping_fee"]
        if not sr["shipping_fee"]:
            ng.append("NO_SHIP_RATE")
        elif home_price is not None:
            calc_result = calculate_listing_price(
                country_code=ctx["country_code"], exchange_rate=ctx["exchange_rate"], home_price=float(home_price),
                shipping_fee=sr["shipping_fee"], amazon_fee_rate=rules.get("amazon_fee_rate"),
                min_profit_rate=rules.get("min_profit_rate"), max_profit_rate=rules.get("max_profit_rate"),
                gst_rate=rules.get("gst_rate"), tax_mode=ctx["tax_mode"], customs_duty_rate=rules.get("customs_duty_rate"),
                oversea_remittance_fee_rate=rules.get("oversea_remittance_fee_rate"),
                fuel_surcharge_rate=rules.get("fuel_surcharge_rate"),
                shipping_outsource_cost=rules.get("shipping_outsource_cost"), extra_cost=rules.get("extra_cost"),
            )
            out["min_price"] = calc_result.get("P_min")
            out["max_price"] = calc_result.get("P_max")

    if out["min_price"] is not None:
        compare = it.get("region_compare") if it.get("region_compare") is not None else it.get("region_lowest")
        list_price = decide_listing_price(
            P_min=out["min_price"], P_max=out["max_price"], competitor_price=compare,
            competitor_api_enabled=(compare is not None), discount_rate=rules.get("discount_rate") or 0,
        )
        out["list_price"] = list_price
        out["profit_rate"], out["profit_jpy"] = _profit(list_price, calc_result, rules, ctx["exchange_rate"])
        if it.get("region_lowest"):
            out["lowest_profit_rate"], _ = _profit(it["region_lowest"], calc_result, rules, ctx["exchange_rate"])

        # --- 送料比率・上限価格・他社との差（出品の計算と同じ判定） ---
        try:
            bd = calc_result.get("breakdown") or {}
            if ctx["ship_ratio_limit"] is not None and list_price and bd.get("intl_shipping") is not None:
                ship_total = float(bd["intl_shipping"]) + float(bd.get("packing") or 0) + float(bd.get("outsource") or 0)
                ratio = calc_ship_ratio(ship_total, list_price, ctx["exchange_rate"], rules.get("gst_rate"))
                if ratio is not None and ratio > ctx["ship_ratio_limit"]:
                    ng.append("SHIP_RATIO")
        except Exception:
            pass
        max_limit = rules.get("max_listing_price_limit")
        if max_limit and list_price and float(list_price) > float(max_limit):
            ng.append("MAX_PRICE")
        ratio_limit = rules.get("max_competitor_price_ratio")
        if ratio_limit and list_price and it.get("region_lowest"):
            if float(list_price) > float(it["region_lowest"]) * (1 + float(ratio_limit) / 100):
                ng.append("COMPETITOR_RATIO")

    out["ng_reasons"] = ",".join(dict.fromkeys(ng))
    out["calculated_at"] = _now_iso()
    return out


def _save_calc(item_id: int, calc: dict, cur):
    cols = list(calc)
    cur.execute(
        f"UPDATE asin_research_items SET {', '.join(f'{c} = %s' for c in cols)} WHERE id = %s",
        [calc[c] for c in cols] + [item_id],
    )


def recalculate_batch(user_id: int, batch_id: int) -> dict:
    """取ってある値で計算だけやり直す（API は呼ばない。設定を変えたあと用）"""
    batch = get_batch(user_id, batch_id)
    if not batch:
        raise ValueError("バッチが見つかりません")
    ctx = _load_context(user_id, batch["country_code"], batch["marketplace_id"])
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM asin_research_items WHERE batch_id = %s AND fetched_at IS NOT NULL", (batch_id,))
        items = [dict(r) for r in cur.fetchall()]
        for it in items:
            _save_calc(it["id"], calculate_item(ctx, it), cur)
        conn.commit()
    finally:
        conn.close()
    return {"count": len(items)}


# --- ▼ SECTION 05: 取得結果の読み取り（Amazon の返事 → research の列） ▼ ---
def _errors(raw):
    return raw.get("errors") if isinstance(raw, dict) else None


def _catalog_fields(raw, marketplace_id):
    from amazon.adapters.catalog_normalized_adapter import NormalizedCatalogAdapter
    n = NormalizedCatalogAdapter(parent_adapter=None)
    out = {"title": n._normalize_title(raw), "brand": n._normalize_brand(raw)}
    s = next((x for x in (raw.get("summaries") or []) if x.get("marketplaceId") == marketplace_id),
             (raw.get("summaries") or [{}])[0] if raw.get("summaries") else {})
    out["title"] = out["title"] or s.get("itemName")
    out["brand"] = out["brand"] or s.get("brand")
    types = raw.get("productTypes") or []
    out["product_type"] = next((t.get("productType") for t in types if t.get("marketplaceId") == marketplace_id),
                               next((t.get("productType") for t in types if t.get("productType")), None))
    ranks = next((x for x in (raw.get("salesRanks") or []) if x.get("marketplaceId") == marketplace_id),
                 (raw.get("salesRanks") or [{}])[0] if raw.get("salesRanks") else {})
    # 大分類の順位が無い商品は、小分類の順位を使う
    grp = (ranks.get("displayGroupRanks") or ranks.get("classificationRanks") or [{}])[0] if ranks else {}
    out["group"] = grp.get("title")
    out["rank"] = grp.get("rank")
    out.update(n._normalize_dimensions_weight(raw))
    return out


def _home_pricing_fields(raw, filter_rules):
    """出品の HOME 原価（update_home_pricing）と同じ選び方で仕入値を出す"""
    from amazon.adapters.pricing_normalized_adapter import NormalizedPricingAdapter
    from amazon.adapters.pricing_rules_adapter import PricingRulesAdapter
    errs = _errors(raw)
    if errs:
        if any(e.get("code") in ("NOT_FOUND", "InvalidInput") for e in errs):
            return {"home_status": "NOT_FOUND", "home_price": None, "home_offer_count": 0}
        return {"home_status": "ERROR", "home_price": None, "home_offer_count": None,
                "error": f"JP値段: {errs[0].get('code')} {errs[0].get('message') or ''}".strip()}
    offers = ((raw or {}).get("payload") or {}).get("Offers") or []
    if not offers:
        return {"home_status": "NO_OFFERS", "home_price": None, "home_offer_count": 0}
    normalized = NormalizedPricingAdapter(parent_adapter=None).normalize_home_offers(raw)
    sel = (PricingRulesAdapter(filter_rules).select_home_cost_offer(normalized) or {}).get("selected")
    price = None
    if sel:
        price = float(sel.get("price_amount") or 0) + float(sel.get("shipping_amount") or 0)
        if filter_rules.get("consider_points") == 1:
            price -= float(sel.get("points_amount") or 0)
    return {"home_status": "OK", "home_price": price, "home_offer_count": len(offers)}


def _region_pricing_fields(raw, ctx):
    """出品の REGION 競合価格（update_listing_price -08.5）と同じ選び方 ＋ 一番安い他社・カート価格"""
    from amazon.adapters.pricing_normalized_adapter import NormalizedPricingAdapter
    from amazon.adapters.pricing_rules_adapter import PricingRulesAdapter
    errs = _errors(raw)
    if errs:
        if any(e.get("code") in ("NOT_FOUND", "InvalidInput") for e in errs):
            return {"region_status": "NOT_FOUND", "region_offer_count": 0}
        return {"region_status": "ERROR", "error": f"出品先の値段: {errs[0].get('code')} {errs[0].get('message') or ''}".strip()}
    payload = (raw or {}).get("payload") or {}
    offers = payload.get("Offers") or []
    my_id = ctx["rules"].get("my_seller_id")
    out = {"region_status": "OK" if offers else "NO_OFFERS", "region_offer_count": len(offers),
           "region_lowest": None, "region_compare": None, "region_buybox": None}
    for o in offers:
        if my_id and o.get("SellerId") == my_id:
            continue
        total = float((o.get("ListingPrice") or {}).get("Amount") or 0) + float((o.get("Shipping") or {}).get("Amount") or 0)
        if total <= 0:
            continue
        if out["region_lowest"] is None or total < out["region_lowest"]:
            out["region_lowest"] = round(total, 2)
        if o.get("IsBuyBoxWinner"):
            out["region_buybox"] = round(total, 2)
    if out["region_buybox"] is None:
        for bb in (payload.get("Summary") or {}).get("BuyBoxPrices") or []:
            lp = (bb.get("LandedPrice") or {}).get("Amount")
            if lp and (bb.get("condition") or bb.get("Condition") or "New").lower() == "new":
                out["region_buybox"] = float(lp)
                break
    if offers:
        normalized = NormalizedPricingAdapter(parent_adapter=None).normalize_region_offers(raw)
        rules = dict(ctx["rules"])
        sel = PricingRulesAdapter(rules, marketplace_id=ctx["marketplace_id"],
                                  shipping_override_set=ctx["shipping_override_set"],
                                  shipping_override_seller_only=ctx["shipping_override_seller_only"]
                                  ).select_region_price_offer(normalized)
        # 評価の条件で全員外れたときは、一番安い他社に沿う（出品の計算と同じ保険）
        out["region_compare"] = (sel or {}).get("compare_price") if sel and sel.get("selected") else out["region_lowest"]
    return out


# --- ▼ SECTION 06: 取得（裏のスレッド） ▼ ---
def _wait_pricing_slot(sleep):
    from amazon.background.common.background_common import wait_for_pricing_batch_slot, wait_if_background_paused
    wait_if_background_paused()
    wait_for_pricing_batch_slot()


def _wait_catalog_slot(sleep):
    from amazon.background.common.background_common import wait_for_catalog_batch_slot, wait_if_background_paused
    wait_if_background_paused()
    wait_for_catalog_batch_slot()


def _fetch_with_retry(kind, call, chunk, sleep, wait_slot, extra_wait):
    """まとめ取り全体の失敗（BATCH_FAILED）は同じ束を MAX_ATTEMPTS 回まで取り直す。それでもだめなら例外"""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        wait_slot(sleep)
        res = call(chunk)
        if extra_wait:
            sleep(extra_wait)
        failed = [a for a in chunk if any(e.get("code") == "BATCH_FAILED" for e in (_errors(res.get(a)) or []))]
        if not failed:
            return res
        if attempt == MAX_ATTEMPTS:
            msg = (_errors(res.get(failed[0])) or [{}])[0].get("message") or "まとめ取りに失敗しました"
            raise RuntimeError(f"{kind}: {msg}（同じ束を{MAX_ATTEMPTS}回試して失敗したので止めました）")
    return {}


def run_fetch(user_id: int, batch_id: int, *, only_unfetched=True, sleep=time.sleep, fetchers=None):
    """バッチの ASIN を20件ずつ取って保存・計算する（呼び出し元のスレッドで最後まで動く）。
    fetchers はテスト用の差し替え口: {"jp_catalog","region_catalog","jp_pricing","region_pricing": fn(chunk)->{asin: raw}}"""
    batch = get_batch(user_id, batch_id)
    country_code, marketplace_id = batch["country_code"], batch["marketplace_id"]
    try:
        ctx = _load_context(user_id, country_code, marketplace_id)
        conn = get_conn("a_pricing_settings.db")
        try:
            cur = conn.cursor()
            sql = "SELECT * FROM asin_research_items WHERE batch_id = %s"
            if only_unfetched:
                sql += " AND fetched_at IS NULL"
            cur.execute(sql + " ORDER BY COALESCE(sold_count, 0) DESC, id", (batch_id,))
            items = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()
        _set_progress(batch_id, total=len(items), done=0)

        if fetchers is None:
            from amazon.adapters.amazon_adapter import AmazonAdapter
            from amazon.adapters.catalog_batch import fetch_catalog_items_batch
            from amazon.adapters.pricing_batch import fetch_item_offers_batch
            home_mp = ctx["home_marketplace_id"]
            # HOME も出品先も、TTL と同じくこの国のアカウントで呼ぶ（prefetch_*_batch と同じ組み立て）
            base_home = AmazonAdapter(user_id=user_id, country_code=country_code, marketplace_id=home_mp)
            base_region = AmazonAdapter(user_id=user_id, country_code=country_code, marketplace_id=marketplace_id)
            fetchers = {
                "jp_catalog": lambda c: fetch_catalog_items_batch(base_home, c, home_mp),
                "region_catalog": lambda c: fetch_catalog_items_batch(base_region, c, marketplace_id),
                "jp_pricing": lambda c: fetch_item_offers_batch(base_home, c, home_mp),
                "region_pricing": lambda c: fetch_item_offers_batch(base_region, c, marketplace_id),
            }

        for i in range(0, len(items), BATCH_SIZE):
            if _stop_requested(batch_id):
                _set_progress(batch_id, running=False, stopped=True, finished_at=_now_jst_str())
                return
            chunk_items = items[i:i + BATCH_SIZE]
            chunk = [it["asin"] for it in chunk_items]
            print(f"<<< ASIN RESEARCH >>> {_now_jst_str()} user={user_id} batch={batch_id} {country_code} "
                  f"({i + len(chunk)}/{len(items)})", flush=True)

            jp_cat = _fetch_with_retry("JPカタログ", fetchers["jp_catalog"], chunk, sleep, _wait_catalog_slot, CATALOG_EXTRA_WAIT_SEC)
            rg_cat = _fetch_with_retry("出品先カタログ", fetchers["region_catalog"], chunk, sleep, _wait_catalog_slot, CATALOG_EXTRA_WAIT_SEC)
            jp_pr = _fetch_with_retry("JP値段", fetchers["jp_pricing"], chunk, sleep, _wait_pricing_slot, PRICING_EXTRA_WAIT_SEC)
            rg_pr = _fetch_with_retry("出品先の値段", fetchers["region_pricing"], chunk, sleep, _wait_pricing_slot, PRICING_EXTRA_WAIT_SEC)

            conn = get_conn("a_pricing_settings.db")
            try:
                cur = conn.cursor()
                for it in chunk_items:
                    a = it["asin"]
                    upd, errs = {}, []
                    # --- カタログ（まとめ取りで抜けた ASIN は「見つからない」扱い。research なので止める処理は無い） ---
                    jr, rr = jp_cat.get(a), rg_cat.get(a)
                    jf = rf = None
                    if jr is None:
                        upd["jp_catalog_status"] = "MISSING"
                    elif _errors(jr):
                        upd["jp_catalog_status"] = "ERROR"
                        errs.append("JPカタログ取得エラー")
                    else:
                        upd["jp_catalog_status"] = "OK"
                        jf = _catalog_fields(jr, ctx["home_marketplace_id"])
                    if rr is None:
                        upd["region_catalog_status"] = "MISSING"
                    elif _errors(rr):
                        upd["region_catalog_status"] = "ERROR"
                        errs.append("出品先カタログ取得エラー")
                    else:
                        upd["region_catalog_status"] = "OK"
                        rf = _catalog_fields(rr, marketplace_id)
                    upd["jp_title"] = (jf or {}).get("title")
                    upd["region_title"] = (rf or {}).get("title")
                    brand = (rf or {}).get("brand") or (jf or {}).get("brand")
                    upd["brand"] = brand.strip().upper() if brand else None
                    upd["product_type"] = (rf or {}).get("product_type") or (jf or {}).get("product_type")
                    upd["region_group"] = (rf or {}).get("group")
                    upd["region_rank"] = (rf or {}).get("rank")
                    # 寸法・重量は出品と同じく JP カタログ（無ければ出品先）
                    dims = jf if (jf and jf.get("actual_weight_kg")) else (rf or jf or {})
                    upd["length_cm"] = dims.get("length_cm")
                    upd["width_cm"] = dims.get("width_cm")
                    upd["height_cm"] = dims.get("height_cm")
                    upd["weight_kg"] = dims.get("actual_weight_kg")
                    # --- 値段 ---
                    hp = _home_pricing_fields(jp_pr.get(a), ctx["offer_filter_rules"])
                    rp = _region_pricing_fields(rg_pr.get(a), ctx)
                    for d in (hp, rp):
                        if d.get("error"):
                            errs.append(d.pop("error"))
                    upd.update(hp)
                    upd.update(rp)
                    for k in ("region_lowest", "region_compare", "region_buybox"):
                        upd.setdefault(k, None)
                    upd["error_message"] = " / ".join(errs) or None
                    upd["fetched_at"] = _now_iso()
                    merged = dict(it)
                    merged.update(upd)
                    upd.update(calculate_item(ctx, merged))
                    cols = list(upd)
                    cur.execute(
                        f"UPDATE asin_research_items SET {', '.join(f'{c} = %s' for c in cols)} WHERE id = %s",
                        [upd[c] for c in cols] + [it["id"]],
                    )
                conn.commit()
            finally:
                conn.close()
            _set_progress(batch_id, done=i + len(chunk))

        conn = get_conn("a_pricing_settings.db")
        try:
            cur = conn.cursor()
            cur.execute("UPDATE asin_research_batches SET fetched_at = %s WHERE id = %s", (_now_iso(), batch_id))
            conn.commit()
        finally:
            conn.close()
        _set_progress(batch_id, running=False, finished_at=_now_jst_str())
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"### ASIN RESEARCH ERROR ### user={user_id} batch={batch_id}: {e}", flush=True)
        _set_progress(batch_id, running=False, finished_at=_now_jst_str(), error=str(e))


def start_fetch(app, user_id: int, batch_id: int, *, only_unfetched=True) -> bool:
    """裏のスレッドで取得を始める。もう動いていれば False。どの環境でも同時に動かすのは1バッチだけ"""
    if not get_batch(user_id, batch_id):
        raise ValueError("バッチが見つかりません")
    with _progress_lock:
        if any(p.get("running") for p in _progress.values()):
            return False
        _progress[batch_id] = {"running": True, "total": None, "done": 0, "started_at": _now_jst_str(),
                               "finished_at": None, "error": None, "stopped": False, "stop_requested": False}

    def _worker():
        with app.app_context():
            run_fetch(user_id, batch_id, only_unfetched=only_unfetched)

    threading.Thread(target=_worker, name=f"asin-research-{batch_id}", daemon=True).start()
    return True


def estimate_minutes(n_items: int) -> int:
    """だいたいの所要時間（分）。価格は束ごとに2回 ×（TTL の間隔の順番待ち＋譲る時間）"""
    from amazon.background.common.background_common import get_ttl_batch_interval_sec_pricing
    try:
        interval = float(get_ttl_batch_interval_sec_pricing())
    except Exception:
        interval = 12.0
    chunks = (n_items + BATCH_SIZE - 1) // BATCH_SIZE
    sec = chunks * (2 * (interval + PRICING_EXTRA_WAIT_SEC) + 2 * (1 + CATALOG_EXTRA_WAIT_SEC))
    return max(1, round(sec / 60))
