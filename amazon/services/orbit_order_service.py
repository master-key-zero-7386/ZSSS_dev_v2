# ==========================================
# ファイル名: amazon/services/orbit_order_service.py
# 目的: ORBIT（注文管理）注文明細のCSV取込・一覧算定・出力
# ==========================================

import bisect
import csv
import io
import json
import math
import re
import time
import unicodedata
from datetime import datetime
from decimal import Decimal

import phonenumbers
import requests
from psycopg2.extras import execute_values

from amazon.db import get_conn
from amazon.db_migrate import ORBIT_ORDERS_COLUMNS
from amazon.core.price_calculator import calculate_shipping_result, get_shipping_rate, get_pricing_master_rule, get_carrier_names
from amazon.services.orbit_ship_check_service import apply_ship_checks, estimated_carrier
from amazon.shipping_calc import calc_min_shipping_fee
from amazon.core.fx_rate import get_exchange_rate
from amazon.services.google_sheets_service import (
    fetch_dispatch_sheet_preview,
    fetch_sheet_range,
    get_raw_sheet_settings,
    update_sheet_values,
    batch_update_sheet_values,
    _extract_spreadsheet_id,
)
from amazon.background.common.background_common import background_pause
from amazon.services.orbit_settlement_service import get_item_settlement_summary, get_settled_order_ids
from amazon.adapters.catalog_normalized_adapter import NormalizedCatalogAdapter
from utils.remote_area_parser import normalize_postal

# SKUに埋め込まれたASIN（10桁英数字）を抽出する。過去に複数の他社ツールを使ってきた経緯で
# SKUの命名規則がツールごとに違うため、既知の接頭辞パターンを順に照合し、外れた場合のみ
# 汎用フォールバック（"_"区切りの10桁断片 → 文字列中の "B0" 始まり10桁）に落とす。
#   他社1 : OMEGA-B07QFW3R7Y                → "OMEGA-" の後
#   他社2a: NEW_S_AU_B000PD3LZS_20230717    → "NEW_S_<2文字国コード>_" の後
#   他社2b: new_S_B00955MRX4_20221005       → "NEW_S_" の後（小文字表記あり。upper()で吸収）
#   他社3 : N-B00LWY22E0                    → "N-" の後
#   ZSSS  : Z_AU_B0051YM7BA_20260708_NEW001 → "Z_<2文字国コード>_" の後
_ASIN_TOKEN = r"([A-Z0-9]{10})"
_ASIN_SKU_PREFIX_PATTERNS = [
    re.compile(r"^OMEGA-" + _ASIN_TOKEN),
    re.compile(r"^NEW_S_[A-Z]{2}_" + _ASIN_TOKEN),
    re.compile(r"^NEW_S_" + _ASIN_TOKEN),
    re.compile(r"^N-" + _ASIN_TOKEN),
    re.compile(r"^Z_[A-Z]{2}_" + _ASIN_TOKEN),
]
# 既知パターンに当てはまらないSKU用の保険。実運用上ASINはほぼ "B0" + 英数字8桁。
_ASIN_GENERIC_PATTERN = re.compile(r"B0[0-9A-Z]{8}")
# "_" 区切りでちょうど10桁の断片（旧ロジック。ハイフン結合のSKUは拾えないが後方互換で残す）。
ASIN_IN_SKU_PATTERN = re.compile(r"^[A-Z0-9]{10}$")


def _extract_asin_from_sku(sku):
    if not sku:
        return None

    s = sku.upper()

    for pattern in _ASIN_SKU_PREFIX_PATTERNS:
        m = pattern.match(s)
        if m:
            return m.group(1)

    for part in s.split("_"):
        if ASIN_IN_SKU_PATTERN.match(part):
            return part

    m = _ASIN_GENERIC_PATTERN.search(s)
    if m:
        return m.group(0)

    return None


# listed_items（SKU→ASINの対応を持つ）を1クエリでまとめて引く。listed_itemsに登録が無い
# 商品（他アカウント由来・出品削除済み等）はSKUからの抽出にフォールバックする。
def _load_listed_items_asin_map(user_id: int) -> dict:
    conn = get_conn("listed_items")
    cur = conn.cursor()
    cur.execute(
        "SELECT sku, asin FROM listed_items "
        "WHERE user_id = %s AND sku IS NOT NULL AND asin IS NOT NULL",
        (user_id,),
    )
    rows = cur.fetchall()
    conn.close()
    return {r["sku"]: r["asin"] for r in rows}


def _resolve_asin(sku, listed_items_map: dict):
    if not sku:
        return None
    return listed_items_map.get(sku) or _extract_asin_from_sku(sku)


# --- ▼ SECTION 01-0b: 取込時の JAN 履歴補完（同ASINの過去注文から最新JANを引く） ▼ ---
# JANは物理商品（ASIN）の属性なので、同一ASINを過去に注文していれば当時入力したJANを
# 流用できる。orbit_orders / orbit_procurement_history のどちらもASIN列を持たないため、
# SKU→ASINを都度解決して突き合わせる。打ち間違いに気づいて直すことがある前提で「最新
# （updated_at最大）の非空JAN」を採用し、補完した行には jan_from_history=TRUE の印を付ける
# （発注管理タブで淡色表示。手入力・手修正で False に戻す）。
def _load_jan_history_map(user_id: int, cur, listed_items_map: dict) -> dict:
    """{asin: 最新のjan_code}。現行注文＋アーカイブ済み仕入れ履歴の両方が対象。"""
    best = {}  # asin -> (updated_at文字列, jan_code)
    for table in ("orbit_orders", "orbit_procurement_history"):
        cur.execute(
            f"""
            SELECT sku, jan_code, updated_at
            FROM {table}
            WHERE user_id = %s AND jan_code IS NOT NULL AND jan_code <> ''
            """,
            (user_id,),
        )
        for r in cur.fetchall():
            asin = _resolve_asin(r["sku"], listed_items_map)
            if not asin:
                continue
            key = r["updated_at"] or ""   # updated_at はISO文字列なので辞書順=時系列順
            cur_best = best.get(asin)
            if cur_best is None or key >= cur_best[0]:
                best[asin] = (key, r["jan_code"])
    return {a: v[1] for a, v in best.items()}


def _backfill_jan_from_history(user_id: int, cur, order_item_ids: list) -> int:
    """今回取り込んだ行のうち jan_code が空のものに、同ASINの過去注文の最新JANを補完する。
    既にJANがある行（手入力済み・前回補完済みを含む）は一切触らない。"""
    ids = [oid for oid in (order_item_ids or []) if oid]
    if not ids:
        return 0

    cur.execute(
        """
        SELECT order_item_id, sku
        FROM orbit_orders
        WHERE user_id = %s
          AND order_item_id = ANY(%s)
          AND (jan_code IS NULL OR jan_code = '')
        """,
        (user_id, ids),
    )
    targets = cur.fetchall()
    if not targets:
        return 0

    listed_items_map = _load_listed_items_asin_map(user_id)
    jan_map = _load_jan_history_map(user_id, cur, listed_items_map)
    if not jan_map:
        return 0

    now = datetime.utcnow().isoformat()
    filled = 0
    for t in targets:
        asin = _resolve_asin(t["sku"], listed_items_map)
        if not asin:
            continue
        jan = jan_map.get(asin)
        if not jan:
            continue
        cur.execute(
            """
            UPDATE orbit_orders
            SET jan_code = %s, jan_from_history = TRUE, updated_at = %s
            WHERE user_id = %s AND order_item_id = %s
            """,
            (jan, now, user_id, t["order_item_id"]),
        )
        filled += cur.rowcount
    return filled


# --- ▼ SECTION 01-1: 発送代行会社への貼り付け前チェック（発注管理画面）用の補正・判定 ▼ ---
# 代行会社シートへの貼り付け時に手作業で直していた項目を自動判定・自動補正する。
# 電話番号の国番号除去・州の正式表記化は貼り付け用CSV出力にもそのまま反映する（代行会社側の制約のため）。
# それ以外（商品名・宛名・住所）は自動修正できないため、画面上でハイライトして人の目でのチェックを促す。
PHONE_COUNTRY_CODE_PATTERN = re.compile(r"^\+\d{1,3}[\s-]*")

# 国番号は1〜3桁で、区切り文字なしで数字が連続すると（例: "+13064909989", "+64224795120"）
# 正規表現だけでは桁数を判定できず、市外局番の頭まで消してしまう（CA/NZで実際に発生）。
# 国番号は「どれかが別の頭と重ならない」よう割り当てられているため、phonenumbers(libphonenumber)
# の全世界国番号表で先頭1〜3桁を照合すれば配送国に頼らず一意に切り分けられる。
# 表に無い番号は推測で削らず元のまま返す → flag_phone_country_code で目視チェックに回る。
def _clean_phone_number(value, ship_country=None):
    if not value:
        return value
    value = value.strip()
    if not value.startswith("+"):
        return value
    digits = value[1:]
    for n in (1, 2, 3):
        head = digits[:n]
        if head.isdigit() and int(head) in phonenumbers.COUNTRY_CODE_TO_REGION_CODE:
            return digits[n:].lstrip(" -").strip()
    return value


# US注文で稀に "602-671-6610 ext. 52861" のように内線番号が付いてくるため、
# 代行会社シートでは電話番号本体と内線番号を別セルに分けて渡す。
PHONE_EXTENSION_PATTERN = re.compile(r"\s*ext\.?\s*(\d+)\s*$", re.IGNORECASE)


def _split_phone_extension(value):
    if not value:
        return value, None
    m = PHONE_EXTENSION_PATTERN.search(value)
    if not m:
        return value, None
    return value[:m.start()].strip(), m.group(1)


# 代行会社シートの寸法・重量欄（AV〜AY）向けの丸めルール。
# 寸法: 10cm未満は10cmに、10cm以上は5cm単位で切り上げる。
# 重量: 丸めた寸法から出す容積重量と実重量の大きい方を、整数kgに切り上げる（最低1kg）。
AGENT_VOLUMETRIC_DIVISOR = 5000


def _agent_round_dim_cm(cm):
    if not cm:
        return None
    if cm < 10:
        return 10.0
    return math.ceil(cm / 5) * 5.0


def _agent_estimated_shipping_weight_kg(length_cm, width_cm, height_cm, actual_weight_kg):
    if not (length_cm and width_cm and height_cm):
        return None
    volumetric_weight_kg = (length_cm * width_cm * height_cm) / AGENT_VOLUMETRIC_DIVISOR
    heaviest = max(actual_weight_kg or 0, volumetric_weight_kg)
    return math.ceil(heaviest) if heaviest > 0 else None


# USPS州略称 → 正式名称（代行会社シートは略称ではなく正式表記が必要）
US_STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri",
    "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "DC": "District of Columbia", "PR": "Puerto Rico", "VI": "Virgin Islands", "GU": "Guam",
    "AS": "American Samoa", "MP": "Northern Mariana Islands",
}


def _expand_us_state(state, country):
    if not state or (country or "").strip().upper() != "US":
        return state
    return US_STATE_NAMES.get(state.strip().upper(), state)


# --- ▼ SECTION 01-3: 買い手照合キー（買い手購入履歴アーカイブ・返品セキュリティメモの突き合わせ用） ▼ ---
# 氏名は同姓同名・改名がありうるため使わない。住所（郵便番号＋住所1）だけで照合する
# （全角/半角の表記ゆれはNFKC正規化・空白除去・大文字化で吸収する）。
def _normalize_buyer_key(ship_postal_code, ship_address_1):
    def _norm(value):
        if not value:
            return ""
        value = unicodedata.normalize("NFKC", str(value))
        value = re.sub(r"\s+", "", value)
        return value.strip().upper()

    postal = _norm(ship_postal_code)
    address = _norm(ship_address_1)
    if not postal and not address:
        return None
    return f"{postal}|{address}"


def _effective(value, override):
    return override if override not in (None, "") else value


# Amazonがマーケットプレイス税（仕向国のGST）を購入時に前徴収・納付する際の登録番号。
# 国外発送の通関書類に記載しないと仕向国で二重課税されるため、代行会社への備考3へ自動で載せる。
# キー = (発送先 ship_country, 販売マーケットの marketplace_country)。Amazon（みなし供給者）の
# 登録番号なのでセラーを問わず共通。番号が変わったらこの表だけ直す（旧スプレッドシートの
# ARRAYFORMULA 相当。US/AUマーケット × 豪州/NZ仕向けの4通り）。
_MARKETPLACE_TAX_REGISTRATION = {
    ("AU", "US"): "ARN:3000 1599 7688",
    ("NZ", "US"): "GST：129-994-118",
    ("AU", "AU"): "ABN:30 616 935 623",
    ("NZ", "AU"): "GST：124-807-859",
}


def _derive_marketplace_tax_registration(row):
    # キャンセルは通関書類自体を出さないので空。
    if (row.get("shipping_type") or "").strip() == "キャンセル":
        return ""
    # 荷物は販売マーケットに関わらず日本→仕向国へ輸入されるため、仕向国が豪州/NZなら
    # （AUマーケット→豪州のような同一国でも）その国のマーケットプレイス税番号が要る。
    # 番号はどのAmazon法人経由の販売か（marketplace_country）で変わる。表に無い組合せは空。
    dest = (row.get("ship_country") or "").strip().upper()
    market = (row.get("marketplace_country") or "").strip().upper()
    if not dest or not market:
        return ""
    return _MARKETPLACE_TAX_REGISTRATION.get((dest, market), "")


# 手修正が必要な項目（商品名・宛名・住所1〜3）は、Amazon注文レポートの再取込で
# 元の値に上書きされないよう別カラム(*_override)に保存し、あれば優先して使う。
OVERRIDE_FIELD_MAP = {
    "product_name": "product_name_override",
    "recipient_name": "recipient_name_override",
    "ship_address_1": "ship_address_1_override",
    "ship_address_2": "ship_address_2_override",
    "ship_address_3": "ship_address_3_override",
}


# --- ▼ SECTION 01-1b: 遠隔地（DHL/FedEx キャリア別）郵便番号判定 ▼ ---
# 発注管理の貼り付け前チェック用。遠隔地に該当すると代行会社側で追加料金が発生するため、
# 発送代行へ出す前に気付けるようにする。判定データは「遠隔地郵便番号管理」タブで取り込んだ
# carrier_remote_area_codes（DHL/FedEx × 国ごとの postal_from〜postal_to レンジ）を使う。
# 行数分クエリを投げないよう、list_orders_with_calc の頭で国別レンジを1回だけ読む。
_REMOTE_AREA_CARRIERS = ("DHL", "FEDEX")

# carrier_remote_area_codes は US/FedExだけで39,000件超・全体で7万件近くあり、DB取得＋正規化に
# それだけで1秒前後かかる。一方このマスタは「遠隔地郵便番号管理」タブでの手動取込でしか変わらず、
# list_orders_with_calc（注文一覧・書き出しのたびに毎回呼ばれる）から見れば実質固定データなので、
# プロセス内に短時間キャッシュする（更新直後でも最大 _REMOTE_AREA_CACHE_TTL 秒待てば反映される）。
_REMOTE_AREA_CACHE_TTL = 300  # 秒
_remote_area_cache = {"data": None, "loaded_at": 0.0}


def _load_remote_area_ranges() -> dict:
    """{(carrier, country_code): {"by_length": {桁数: (los, his, running_max_hi)}, "irregular": [(a,b),...]}}
    を丸ごと1クエリで組み立てる。postal_from/postal_to はここで一度だけ正規化しておく（例:
    US/FedExだけで39,000件超あり、行ごとに正規化し直すと normalize_postal の正規表現コストが
    注文数×レンジ数で効いてきて、注文一覧の表示だけで数秒かかる原因になっていた）。

    さらに、同じ桁数のペアは postal_from 昇順でソートし、bisect + 累積max(postal_to)で
    「codeを含むレンジがあるか」をほぼO(log n)で判定できるようにする（US/FedExの3.9万件超を
    毎行ぶん線形走査すると注文数×レンジ数で顕著に遅かったため）。実データには完全重複行が
    過半数含まれる（setで除去）ほか、一部レンジが入れ子・隣接して重なっている行もあるため、
    「候補1件だけを見る」単純な二分探索ではなく、累積最大値で安全に絞り込んだ上で該当レンジ
    そのものが必要な時だけ後方へ数件確認する（is_in_rangeと同じ判定結果を保ったまま高速化する
    ためで、判定結果自体は変えない）。"""
    now = time.monotonic()
    if _remote_area_cache["data"] is not None and now - _remote_area_cache["loaded_at"] < _REMOTE_AREA_CACHE_TTL:
        return _remote_area_cache["data"]

    conn = get_conn("a_carrier_remote_area.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT carrier, country_code, postal_from, postal_to FROM carrier_remote_area_codes"
    )
    rows = cur.fetchall()
    conn.close()

    raw_pairs: dict = {}
    for r in rows:
        key = ((r["carrier"] or "").strip().upper(), (r["country_code"] or "").strip().upper())
        pair = (normalize_postal(r["postal_from"]), normalize_postal(r["postal_to"]))
        raw_pairs.setdefault(key, set()).add(pair)  # setで完全重複行を除去（実データの過半数を占める）

    ranges: dict = {}
    for key, pairs in raw_pairs.items():
        by_length: dict = {}
        irregular = []
        for a, b in pairs:
            if len(a) != len(b):
                irregular.append((a, b))
                continue
            lo, hi = (a, b) if a <= b else (b, a)
            by_length.setdefault(len(lo), []).append((lo, hi))

        indexed_by_length = {}
        for length, lst in by_length.items():
            lst.sort()
            los = [p[0] for p in lst]
            his = [p[1] for p in lst]
            running_max_hi = []
            m = None
            for h in his:
                m = h if m is None or h > m else m
                running_max_hi.append(m)
            indexed_by_length[length] = (los, his, running_max_hi)

        ranges[key] = {"by_length": indexed_by_length, "irregular": irregular}

    _remote_area_cache["data"] = ranges
    _remote_area_cache["loaded_at"] = now
    return ranges


# US の "90210-1234"（ZIP+4）のように Amazon 注文レポートに混じるハイフン付き拡張は、
# マスタが5桁で登録されているためレンジ判定前に基本部分だけへ落とす。
def _postal_for_remote_check(postal_code, country: str) -> str:
    code = (postal_code or "").strip()
    if country == "US" and "-" in code:
        code = code.split("-", 1)[0].strip()
    return code


# _load_remote_area_ranges が作った索引を使い、codeを含むレンジを1件返す（無ければNone）。
# 桁数が揃うペアはbisectで絞り込み、揃わないペア（is_in_rangeの完全一致フォールバック対象）は
# 少数想定でそのまま線形走査する。
def _find_remote_range_match(code: str, indexed: dict):
    length_data = (indexed.get("by_length") or {}).get(len(code))
    if length_data:
        los, his, running_max_hi = length_data
        idx = bisect.bisect_right(los, code) - 1
        if idx >= 0 and running_max_hi[idx] >= code:
            i = idx
            while i >= 0:
                if his[i] >= code:
                    return (los[i], his[i])
                if i == 0 or running_max_hi[i - 1] < code:
                    break
                i -= 1

    for a, b in indexed.get("irregular") or []:
        if code == a or code == b:
            return (a, b)

    return None


def _apply_remote_area_check(row, remote_area_ranges: dict):
    # 該当時のみ画面で郵便番号セルを着色（案A）。remote_area_note はセルのホバー表示に使う。
    row["flag_remote_area_dhl"] = False
    row["flag_remote_area_fedex"] = False
    row["remote_area_note"] = ""

    country = (row.get("ship_country") or "").strip().upper()
    postal = _postal_for_remote_check(row.get("ship_postal_code"), country)
    if not postal or not country:
        return

    # その国のレンジが1件も取り込まれていなければ「判定不可」。着色はせず、ホバーでだけ知らせる。
    if not any(c == country for _carrier, c in remote_area_ranges):
        row["remote_area_note"] = f"遠隔地マスタ未登録（{country}）"
        return

    # レンジ側は _load_remote_area_ranges で正規化済みなので、注文側の郵便番号もここで1回だけ
    # 正規化しておく（行×レンジ数ぶん呼ばれるとUS/FedExの39,000件超で顕著に遅くなるため）。
    normalized_postal = normalize_postal(postal)

    notes = []
    for carrier in _REMOTE_AREA_CARRIERS:
        indexed = remote_area_ranges.get((carrier, country))
        matched = _find_remote_range_match(normalized_postal, indexed) if indexed else None
        label = "DHL" if carrier == "DHL" else "FedEx"
        row["flag_remote_area_dhl" if carrier == "DHL" else "flag_remote_area_fedex"] = matched is not None
        if matched:
            notes.append(f"{label}遠隔地（{matched[0]}〜{matched[1]}）")

    row["remote_area_note"] = " / ".join(notes) if notes else f"遠隔地対象外（{country}）"


def _apply_dispatch_checks(row, remote_area_ranges=None):
    # 商品名・宛名・住所1〜3：自動修正は一切行わない。人が入力したoverrideがあればそれを表示・出力する。
    for base_field, override_field in OVERRIDE_FIELD_MAP.items():
        row[f"{base_field}_effective"] = _effective(row.get(base_field), row.get(override_field))

    # 電話番号・州：自動修正してよいのはこの2項目のみ。自動修正結果もoverrideがあればそちらを優先する
    # （自動判定で直し切れなかった場合や、誤りに手で気付いた場合に上書きできるように）。
    phone_auto = _clean_phone_number(row.get("buyer_phone_number"), row.get("ship_country"))
    phone_auto, extension_auto = _split_phone_extension(phone_auto)
    row["buyer_phone_number_effective"] = _effective(phone_auto, row.get("buyer_phone_number_override"))
    row["buyer_phone_extension_effective"] = _effective(extension_auto, row.get("buyer_phone_extension_override"))

    state_auto = _expand_us_state(row.get("ship_state"), row.get("ship_country"))
    row["ship_state_effective"] = _effective(state_auto, row.get("ship_state_override"))

    # 備考3＝他国出荷時のマーケットプレイス税番号。(発送先, 販売マーケット)から自動導出し、
    # 手入力の remarks_3 があればそちらを優先する（初めての仕向国などその場で手入力するケース用）。
    row["tax_registration_note"] = _derive_marketplace_tax_registration(row)
    row["remarks_3_effective"] = _effective(row["tax_registration_note"], row.get("remarks_3"))

    product_name = row.get("product_name_effective") or ""
    recipient_name = (row.get("recipient_name_effective") or "").strip()
    address_1 = row.get("ship_address_1_effective") or ""
    address_2 = row.get("ship_address_2_effective") or ""
    address_3 = row.get("ship_address_3_effective") or ""
    phone_effective = row.get("buyer_phone_number_effective") or ""
    state_effective = (row.get("ship_state_effective") or "").strip()

    # ハイライトは「まだ条件を満たしていないか」で判定する。修正（自動 or 手動）が済んで
    # 条件を満たせば、次の表示更新時に自動でハイライトが消える。
    row["flag_phone_country_code"] = bool(PHONE_COUNTRY_CODE_PATTERN.match(phone_effective))
    row["flag_phone_number_missing"] = not phone_effective.strip()
    row["flag_product_name"] = bool(product_name) and (len(product_name) > 70 or "|" in product_name)
    row["flag_recipient_name"] = bool(recipient_name) and (" " not in recipient_name and "　" not in recipient_name)
    row["flag_address1_length"] = len(address_1) > 40
    row["flag_address2_length"] = len(address_2) > 40
    row["flag_address3_length"] = len(address_3) > 40
    row["flag_state_expanded"] = (
        (row.get("ship_country") or "").strip().upper() == "US"
        and len(state_effective) == 2
        and state_effective.isalpha()
    )
    row["flag_postal_code_missing"] = not row.get("ship_postal_code")

    # 遠隔地（DHL/FedEx）：ship_country × ship_postal_code をキャリア別レンジに突き合わせる。
    _apply_remote_area_check(row, remote_area_ranges or {})

# --- ▼ SECTION 01: Amazon注文レポート列 → DB列 対応表 ▼ ---
COLUMN_MAP = {
    "order-id": "order_id",
    "order-item-id": "order_item_id",
    "purchase-date": "purchase_date",
    "payments-date": "payments_date",
    "reporting-date": "reporting_date",
    "promise-date": "promise_date",
    "days-past-promise": "days_past_promise",
    "buyer-email": "buyer_email",
    "buyer-name": "buyer_name",
    "buyer-phone-number": "buyer_phone_number",
    "sku": "sku",
    "product-name": "product_name",
    "quantity-purchased": "quantity_purchased",
    "quantity-shipped": "quantity_shipped",
    "quantity-to-ship": "quantity_to_ship",
    "ship-service-level": "ship_service_level",
    "recipient-name": "recipient_name",
    "ship-address-1": "ship_address_1",
    "ship-address-2": "ship_address_2",
    "ship-address-3": "ship_address_3",
    "ship-city": "ship_city",
    "ship-state": "ship_state",
    "ship-postal-code": "ship_postal_code",
    "ship-country": "ship_country",
    "is-business-order": "is_business_order",
    "purchase-order-number": "purchase_order_number",
    "price-designation": "price_designation",
    "is-transparency": "is_transparency",
    "verge-of-cancellation": "verge_of_cancellation",
    "verge-of-lateShipment": "verge_of_late_shipment",
    "signature-confirmation-recommended": "signature_confirmation_recommended",
    "buyer-identification-number": "buyer_identification_number",
    "buyer-identification-type": "buyer_identification_type",
    # 出荷前でも取れる販売価格系（拡張版の注文レポートにのみ入っている場合がある。無ければ空欄のまま）
    "currency": "order_currency",
    "item-price": "item_price",
    "shipping-price": "shipping_price",
}

IMPORT_COLUMNS = list(dict.fromkeys(COLUMN_MAP.values()))
INTEGER_FIELDS = {"quantity_purchased", "quantity_shipped", "quantity_to_ship"}
FLOAT_FIELDS = {"item_price", "shipping_price"}

# Amazonの注文レポートは通貨コードにISO 4217と異なる独自表記を使うことがある
# （例: カナダドルが"CDN"。fx_ratesテーブルはISOコード("CAD"等)で管理しているため変換する）。
CURRENCY_ALIASES = {"CDN": "CAD"}

# 発送代行会社「依頼書」シートの実列順に合わせる（貼り付けでズレないように）
# 左：依頼書シートと同じ並び（手入力）／中：ZSSS算定・その他ORBIT列（依頼書シートには無い）／右：セラーセントラルCSV由来（元の並びのまま）
# 末尾：依頼書シートAT〜AY列（配送先電話番号・内線・想定発送重量・寸法。ship-countryのさらに右）
EXPORT_COLUMNS = (
    ["agent_serial_no", "request_date", "jan_code", "shipping_type",
     "quantity_purchased", "tracking_number", "invoice_price_jpy", "remarks"]
    + ["asin", "length_cm", "width_cm", "height_cm",
       "billable_weight_kg", "predicted_shipping_fee", "notified_at"]
    + IMPORT_COLUMNS
    + ["buyer_phone_number_effective", "buyer_phone_extension_effective",
       "agent_shipping_weight_kg", "agent_length_cm", "agent_width_cm", "agent_height_cm"]
)

# 桁数の多い/先頭0がありうる数字文字列の列（Excelが数値と誤認識すると指数表記化・先頭0欠落するため
# export_notify_csv側で="123"形式にして文字列として固定する対象）
NUMERIC_TEXT_EXPORT_COLUMNS = {
    "jan_code", "tracking_number", "order_item_id",
    "buyer_phone_number", "buyer_phone_number_effective", "buyer_phone_extension_effective",
    "buyer_identification_number",
}

# --- ZSSS_RAW シート専用の列セット ---
# A〜BE（=EXPORT_COLUMNS の57列）はCSV書き出し（発送代行へ出力）と共通で、内容は固定。
# BF以降は「まだ ZSSS_RAW に出していない項目を全部」並べたもの。利用者が実データを見ながら、
# 代行会社向けに必要な列の取捨選択・並べ替えを決めるための当面のレビュー用。列は
#   ① orbit_orders のうち EXPORT_COLUMNS に無いDB列（スキーマ順、id/user_id 除く）
#   ② list_orders_with_calc が計算で足す派生キー（入金予定額・実利益・各フラグ等。初出順）
#   ③ _RAW_SHEET_APPEND_COLUMNS（後から足したDB列。②より後ろ＝最右端に固定）
# の順で、実際の行データから動的に組み立てる（列の取りこぼしを防ぐため）。
#
# ★ シート側で VLOOKUP して正規シートへ転記しているため、既存列の位置は絶対に動かさない。
#    新しい列は必ず _RAW_SHEET_APPEND_COLUMNS に足して最右端へ回すこと（スキーマ途中に
#    列を増やすと ② 以降が丸ごと1列ずれ、貼り直されない行（出荷通知済み等）とヘッダーが
#    食い違う）。
_RAW_SHEET_APPEND_COLUMNS = [
    "procurement_credit_card",   # 仕入れ利用クレカ（2026-09 追加）
    "jan_from_history",          # JAN自動補完フラグ（2026-09 追加）。スキーマ上は jan_code の直後だが
                                 # 既存列の位置を動かさないため最右端へ回す（②以降のズレ＝VLOOKUP破綻を防ぐ）
    "fee_estimate_gst_adjusted", # AU手数料見積り×1.21の補正済み印（2026-12-06 追加）。スキーマ上は途中にあるが、
                                 # 一度そのまま出して列をずらしてしまったので、最右端へ回して元の並びに戻した（2026-12-09）
]

# 画面表示専用の派生キー。ZSSS_RAW に列として出さない（②に紛れ込むと後ろの列が1列ずつずれて
# VLOOKUP が壊れるため）。
_RAW_SHEET_SKIP_KEYS = {
    "predicted_shipping_fee_unit", "predicted_shipping_qty", "bundle_estimate",
    "bundle_parent_no", "bundle_remarks_auto", "bundle_parent_missing", "bundle_remarks_mismatch",
    "bundle_shipping_share", "shipping_cost_is_bundle",
    # 送料検証（想定スナップショットのDB列と、判定結果の派生キー）
    "est_shipping_fee", "est_shipping_base", "est_billable_weight_kg", "est_carrier", "est_snapshot_at",
    "est_carrier_live", "ship_check", "ship_warn_fee", "ship_warn_carrier", "ship_warn_weight",
    # 成分台帳（備考1へ書き足した成分の控えと、一覧表示用の派生キー。成分そのものは備考1で出る）
    "ingredient_remarks_auto", "ingredient_listed", "ingredient_note", "ingredient_text",
    "ingredient_remarks_mismatch",
    # 文書管理の定型文（対象ASINに登録された文書id。成列のリンク用）
    "doc_template_ids",
    # 決済レポートの返金（利益分析の表示用）
    "refund_total", "refund_used_jpy",
    # インボイス価格の手修正（値そのものは invoice_price_jpy に反映済みで出る）
    "invoice_price_override_jpy", "invoice_price_is_manual", "invoice_price_auto_jpy",
}

_RAW_SHEET_EXTRA_COLUMNS = [
    c for c in ORBIT_ORDERS_COLUMNS
    if c not in set(EXPORT_COLUMNS)
    and c not in ("id", "user_id")
    and c not in set(_RAW_SHEET_APPEND_COLUMNS)
    and c not in _RAW_SHEET_SKIP_KEYS
]


def _raw_sheet_columns_for(orders) -> list:
    """EXPORT_COLUMNS → 未出力DB列 → 計算派生キー → 後付けDB列(最右端) の順に列を組む。"""
    cols = list(EXPORT_COLUMNS)
    seen = set(cols) | {"id", "user_id"} | _RAW_SHEET_SKIP_KEYS
    for c in _RAW_SHEET_EXTRA_COLUMNS:
        if c not in seen:
            cols.append(c)
            seen.add(c)
    # 後付けDB列は最右端へ回すので、行データ走査では拾わないよう先に seen に入れておく
    seen |= set(_RAW_SHEET_APPEND_COLUMNS)
    for r in orders:
        for k in r.keys():
            if k not in seen:
                cols.append(k)
                seen.add(k)
    cols.extend(_RAW_SHEET_APPEND_COLUMNS)
    return cols


# ZSSS_RAW のヘッダーは英語キーだけだと何の値か分かりにくいので、日本語ラベルを前置して
# 「日本語ラベル ／ 英語キー」の形で1セルに出す（見出し行は1行のまま。VLOOKUP は列番号指定
# なのでラベル文字を変えても数式に影響しない）。未定義のキーは英語キーだけを出す。
_RAW_SHEET_HEADER_LABELS = {
    "agent_serial_no": "N番",
    "request_date": "依頼日",
    "jan_code": "JAN",
    "shipping_type": "発送種別",
    "quantity_purchased": "数量",
    "tracking_number": "追跡番号(発送)",
    "invoice_price_jpy": "インボイス価格(円)",
    "remarks": "備考(1+2+3連結)",
    "asin": "ASIN",
    "length_cm": "長さ(cm)",
    "width_cm": "幅(cm)",
    "height_cm": "高さ(cm)",
    "billable_weight_kg": "請求重量(kg)",
    "predicted_shipping_fee": "予測送料(円)",
    "notified_at": "代行通知日時",
    "order_id": "注文番号",
    "order_item_id": "注文明細ID",
    "purchase_date": "注文日",
    "payments_date": "支払処理日",
    "reporting_date": "レポート日",
    "promise_date": "出荷期日",
    "days_past_promise": "期日超過日数",
    "buyer_email": "購入者メール",
    "buyer_name": "購入者名",
    "buyer_phone_number": "購入者電話番号",
    "sku": "SKU",
    "product_name": "商品名",
    "quantity_shipped": "数量(出荷済)",
    "quantity_to_ship": "数量(未出荷)",
    "ship_service_level": "配送サービスレベル",
    "recipient_name": "宛名",
    "ship_address_1": "住所1",
    "ship_address_2": "住所2",
    "ship_address_3": "住所3",
    "ship_city": "市区町村",
    "ship_state": "州",
    "ship_postal_code": "郵便番号",
    "ship_country": "国",
    "is_business_order": "法人注文か",
    "purchase_order_number": "発注番号(購入者)",
    "price_designation": "価格区分",
    "is_transparency": "Transparency対象か",
    "verge_of_cancellation": "キャンセル間近",
    "verge_of_late_shipment": "出荷遅延間近",
    "signature_confirmation_recommended": "署名確認推奨",
    "buyer_identification_number": "購入者識別番号",
    "buyer_identification_type": "購入者識別種別",
    "order_currency": "注文通貨",
    "item_price": "商品価格(現地)",
    "shipping_price": "送料(購入者負担)",
    "buyer_phone_number_effective": "電話番号(補正後)",
    "buyer_phone_extension_effective": "内線(補正後)",
    "agent_shipping_weight_kg": "代行用 想定重量(kg)",
    "agent_length_cm": "代行用 長さ(cm)",
    "agent_width_cm": "代行用 幅(cm)",
    "agent_height_cm": "代行用 高さ(cm)",
    "purchase_price": "仕入価格(円)",
    "fee_estimate_amount": "手数料見積り額",
    "fee_estimate_currency": "手数料見積り通貨",
    "fee_estimate_fetched_at": "手数料見積り取得日時",
    "product_name_override": "商品名(手修正)",
    "recipient_name_override": "宛名(手修正)",
    "ship_address_1_override": "住所1(手修正)",
    "ship_address_2_override": "住所2(手修正)",
    "ship_address_3_override": "住所3(手修正)",
    "buyer_phone_number_override": "電話番号(手修正)",
    "buyer_phone_extension_override": "内線(手修正)",
    "ship_state_override": "州(手修正)",
    "manual_length_cm": "長さ(手入力cm)",
    "manual_width_cm": "幅(手入力cm)",
    "manual_height_cm": "高さ(手入力cm)",
    "manual_weight_kg": "重量(手入力kg)",
    "remarks_2": "備考2(仕入追跡)",
    "remarks_3": "備考3(GST/税番号)",
    "supplier": "仕入先",
    "supplier_order_number": "仕入注文番号",
    "supplier_shop_name": "ショップ名",
    "procurement_date": "仕入日",
    "arrival_date": "到着予定日",
    "shipped_completed": "出荷完了フラグ",
    "invoice_saved": "領収書保存済",
    "points": "獲得ポイント",
    "purchased": "仕入確認フラグ",
    "trouble_flag": "トラブルフラグ",
    "trouble_memo": "トラブル概要",
    "agent_tracking_number": "代行 トラッキング番号",
    "agent_thankyou_letter": "代行 出荷に関する通知",
    "agent_option_content": "代行 オプション内容",
    "agent_option_fee": "代行 オプション料計",
    "agent_non_deliverable_weight": "代行 配送不可重量",
    "agent_shipping_weight": "代行 発送重量",
    "agent_weight_recorded_date": "代行 発送重量記入日",
    "agent_confirmed_weight": "代行 確定重量",
    "agent_deadline": "代行 期限",
    "agent_status": "代行 状況",
    "agent_shipping_fee": "代行 送料",
    "agent_shipping_fee_total": "代行 送料合計",
    "agent_delivery_area": "代行 配送エリア",
    "agent_synced_at": "代行 最終取込日時",
    "created_at": "作成日時",
    "updated_at": "更新日時",
    "ship_notified": "出荷通知済",
    "actual_weight_kg": "実重量(kg)",
    "override_weight_class": "重量区分(上書き)",
    "dims_source": "寸法の取得元",
    "marketplace_id": "マーケットプレイスID",
    "marketplace_country": "販売マーケット国",
    "product_name_effective": "商品名(表示用)",
    "recipient_name_effective": "宛名(表示用)",
    "ship_address_1_effective": "住所1(表示用)",
    "ship_address_2_effective": "住所2(表示用)",
    "ship_address_3_effective": "住所3(表示用)",
    "ship_state_effective": "州(表示用)",
    "tax_registration_note": "税番号(自動導出)",
    "remarks_3_effective": "備考3(表示用)",
    "flag_phone_country_code": "警告:電話に国番号",
    "flag_phone_number_missing": "警告:電話番号なし",
    "flag_product_name": "警告:商品名(70字/｜)",
    "flag_recipient_name": "警告:宛名フルネーム",
    "flag_address1_length": "警告:住所1が40字超",
    "flag_address2_length": "警告:住所2が40字超",
    "flag_address3_length": "警告:住所3が40字超",
    "flag_state_expanded": "警告:州の正式表記化",
    "flag_postal_code_missing": "警告:郵便番号なし",
    "flag_remote_area_dhl": "遠隔地(DHL)該当",
    "flag_remote_area_fedex": "遠隔地(FedEx)該当",
    "remote_area_note": "遠隔地 判定メモ",
    "net_proceeds": "入金額(決済実績)",
    "sale_price": "販売額(決済実績)",
    "fees_total": "手数料合計(決済実績)",
    "settlement_currency": "決済通貨",
    "deposit_date": "入金日",
    "settlement_is_split": "決済が分割",
    "shipping_cost_used": "送料(円・採用値)",
    "shipping_cost_is_estimate": "送料が概算",
    "net_proceeds_used": "入金額(現地・採用値)",
    "net_proceeds_used_currency": "入金額 通貨",
    "net_proceeds_used_jpy": "入金額(円)",
    "net_proceeds_is_estimate": "入金額が概算",
    "profit_jpy": "利益(円)",
    "profit_is_estimate": "利益が概算",
    "profit_rate_pct": "利益率(%)",
    "sale_price_used": "販売額(現地・採用値)",
    "sale_price_used_currency": "販売額 通貨",
    "sale_price_used_jpy": "販売額(円)",
    "repeat_buyer_count": "リピート購入回数",
    "security_notes": "セキュリティメモ(JSON)",
    "asin_sold_count": "同ASIN販売回数",
    "procurement_credit_card": "利用クレカ",
}


def _raw_header_label(col: str) -> str:
    jp = _RAW_SHEET_HEADER_LABELS.get(col)
    return f"{jp} ／ {col}" if jp else col


# --- ▼ SECTION 02: CSV/TSV解析（Amazon注文レポート形式） ▼ ---
def _normalize_header_cell(value: str) -> str:
    # スプレッドシートを手動整形したCSVでは、折り返し表示の列見出し
    # （例:"ship-\nservice-level"）がセル内改行を含んだままエクスポートされることがある。
    # 改行・空白を除去して"ship-service-level"のような通常の列名と一致させる。
    return re.sub(r"\s+", "", value) if value else value


def parse_order_report(text: str) -> list:
    if text.startswith("﻿"):
        text = text[1:]

    sample = text[:2048]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters="\t,").delimiter
    except csv.Error:
        delimiter = "\t"  # Amazon標準レポートはタブ区切り

    # csv.Sniffer は doublequote を検出できず False を返すことがある（Python既知の制限）。
    # Amazon注文レポートもスプレッドシート書き出しも、クォート内の " は "" で表す形式なので
    # doublequote=True を明示する（これが無いと "1/4"" のような値の末尾に " が余分に残る）。
    reader = csv.reader(
        io.StringIO(text), delimiter=delimiter, quotechar='"', doublequote=True
    )

    # 標準のAmazon注文レポートは1行目がヘッダーだが、スプレッドシートを手動整形した
    # CSV（買い手履歴の旧データ取込用など）はタイトル行・空行が先頭に入っていることがある。
    # そのため「order-item-id列を含む行」を実ヘッダーとして検出する（先頭固定にしない）。
    header = None
    for raw_row in reader:
        normalized = [_normalize_header_cell(c) for c in raw_row]
        if "order-item-id" in normalized:
            header = normalized
            break

    if header is None:
        return []

    rows = []
    for raw_row in reader:
        raw = dict(zip(header, raw_row))
        row = {}
        for src_col, dst_col in COLUMN_MAP.items():
            value = raw.get(src_col)
            if value is not None:
                value = value.strip()
            if value == "":
                value = None

            if dst_col in INTEGER_FIELDS and value is not None:
                try:
                    value = int(value)
                except ValueError:
                    value = None

            if dst_col in FLOAT_FIELDS and value is not None:
                try:
                    value = float(value)
                except ValueError:
                    value = None

            if dst_col == "order_currency" and value is not None:
                value = CURRENCY_ALIASES.get(value.upper(), value.upper())

            row[dst_col] = value

        # "N-No"はAmazon注文レポートには存在しない列で、買い手履歴の旧データを
        # スプレッドシートから取り込む際にのみ付与される（発送代行の管理連番=N番）。
        # 値は"N4000"のように接頭辞付きなので_parse_agent_serial_noで数字部分だけ取り出す
        # （代行会社シート読み戻し処理と同じ変換ルール）。IMPORT_COLUMNSには含めない
        # （通常の受注インポート・エクスポート列構成に影響させないため）。
        row["agent_serial_no"] = _parse_agent_serial_no(raw.get("N-No"))

        # 「2020,-,-,-,...」のような年区切り用の装飾行を除外する
        # （order-item-idは常に数字のみのため、数字以外はデータ行とみなさない）。
        order_item_id = row.get("order_item_id")
        if order_item_id and order_item_id.isdigit():
            rows.append(row)

    return rows


# --- ▼ SECTION 03: 取込（UPSERT・手入力列は上書きしない） ▼ ---
# Amazon注文レポートは、購入からある程度日数が経つと買い手の電話番号などのPII列が
# 空欄で返ってくることがある。空欄での再取込で既存の正常値を消してしまわないよう、
# 新しい値がある列だけ更新し、空欄で来た列は既存値を残す（COALESCE）。
# 行ごと削除してからの再取込は新規INSERTになりこの保護の対象外になるため、
# 意図的な「削除して取り込み直す」リセット操作は従来どおり新しいレポートの内容で確定する。
def upsert_orders(user_id: int, rows: list) -> int:
    if not rows:
        return 0

    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()

    insert_cols = ["user_id"] + IMPORT_COLUMNS + ["created_at", "updated_at"]
    update_cols = [c for c in IMPORT_COLUMNS if c != "order_item_id"]

    col_list = ", ".join(insert_cols)
    update_clause = ", ".join([f"{c}=COALESCE(EXCLUDED.{c}, orbit_orders.{c})" for c in update_cols])

    sql = f"""
        INSERT INTO orbit_orders ({col_list})
        VALUES %s
        ON CONFLICT (user_id, order_item_id) DO UPDATE SET
            {update_clause},
            updated_at = EXCLUDED.updated_at
    """

    imported_ids = []
    values_list = []
    for row in rows:
        values_list.append(tuple([user_id] + [row.get(c) for c in IMPORT_COLUMNS] + [now, now]))
        oid = row.get("order_item_id")
        if oid:
            imported_ids.append(oid)

    execute_values(cur, sql, values_list)

    # (a) 取込時: JANが空の行に同ASINの過去注文の最新JANを補完する（jan_from_history=TRUEで印）。
    _backfill_jan_from_history(user_id, cur, imported_ids)

    # (b) 取込時: 成分台帳にあるASINの注文は、備考1の末尾へ成分を自動で書き足す。
    from amazon.services.orbit_ingredient_service import sync_ingredient_remarks
    sync_ingredient_remarks(user_id, order_item_ids=imported_ids, cur=cur)

    conn.commit()
    conn.close()

    return len(rows)


# --- ▼ SECTION 03-3: 買い手購入履歴アーカイブへの取込（スプレッドシート「FBMバイヤー履歴」の
#     一括インポート専用。orbit_ordersと違い、既存行の上書きはしない＝過去にインポート済みなら
#     スキップするだけの単純なINSERT。列構成はAmazon注文レポートと同一のためparse_order_report()を
#     そのまま再利用できる） ▼ ---
def import_buyer_history_csv(user_id: int, rows: list) -> int:
    if not rows:
        return 0

    conn = get_conn("a_orbit_buyer_history.db")
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()

    listed_items_map = _load_listed_items_asin_map(user_id)

    insert_cols = ["user_id"] + IMPORT_COLUMNS + ["agent_serial_no", "asin", "buyer_key", "source", "created_at"]
    col_list = ", ".join(insert_cols)

    sql = f"""
        INSERT INTO orbit_buyer_history ({col_list})
        VALUES %s
        ON CONFLICT (user_id, order_item_id) DO NOTHING
        RETURNING order_item_id
    """

    values_list = []
    for row in rows:
        buyer_key = _normalize_buyer_key(row.get("ship_postal_code"), row.get("ship_address_1"))
        asin = _resolve_asin(row.get("sku"), listed_items_map)
        values_list.append(tuple(
            [user_id] + [row.get(c) for c in IMPORT_COLUMNS] + [row.get("agent_serial_no"), asin, buyer_key, "sheet_import", now]
        ))

    inserted_rows = execute_values(cur, sql, values_list, fetch=True)
    imported = len(inserted_rows)

    conn.commit()
    conn.close()

    return imported


# --- ▼ SECTION 04: 送料算定条件の取得 ▼ ---
def _get_shipping_config(user_id: int) -> dict:
    conn = get_conn("a_pricing_settings.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT padding_cm, pack_ratio, volumetric_divisor "
        "FROM shipping_config WHERE user_id=%s AND country_code='ALL'",
        (user_id,),
    )
    row = cur.fetchone()
    conn.close()

    if not row:
        return {"padding_cm": 0, "pack_ratio": 0, "volumetric_divisor": 5000}
    return dict(row)


# --- ▼ SECTION 04-2: order-id先頭桁 → マーケット判別 ▼ ---
# ship-countryは「発送先」であって「販売マーケット（通貨圏）」ではない
# （例: USマーケットの注文がAU向けに発送されることもある）ため、送料表・為替のキーには使えない。
# 代わりにorder-idの先頭桁でマーケットを判別する。対応表はmarketplaces_master.order_id_prefixes
# （カンマ区切り。例: AU="2,5"）で管理し、新しいマーケット追加時もコード変更なしで対応できるようにする。
def _load_order_id_prefix_map() -> dict:
    conn = get_conn("a_marketplaces_master.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT marketplace_id, order_id_prefixes FROM marketplaces_master "
        "WHERE order_id_prefixes IS NOT NULL AND order_id_prefixes <> ''"
    )
    rows = cur.fetchall()
    conn.close()

    prefix_map = {}
    for row in rows:
        for prefix in row["order_id_prefixes"].split(","):
            prefix = prefix.strip()
            if prefix:
                prefix_map[prefix] = row["marketplace_id"]

    return prefix_map


def _resolve_row_marketplace_id(order_id: str, prefix_map: dict):
    if not order_id:
        return None
    return prefix_map.get(order_id[0])


def _load_marketplace_country_map() -> dict:
    conn = get_conn("a_marketplaces_master.db")
    cur = conn.cursor()
    cur.execute("SELECT marketplace_id, country_code FROM marketplaces_master WHERE marketplace_id IS NOT NULL")
    rows = cur.fetchall()
    conn.close()
    return {r["marketplace_id"]: r["country_code"] for r in rows}


# --- ▼ SECTION 04-2b: 実利益算定（決済レポートの入金額 − 仕入価格 − 送料） ▼ ---
# 送料は「代行会社確定値(agent_shipping_fee_total)」を最優先で使う。発送完了前でまだ確定値が無い間は、
# ZSSSの予測送料(predicted_shipping_fee)で代用する（list_orders_with_calc側で既にFuel Surcharge・
# Shipping Fee・Packaging Costを加味した全部込みの値になっているので、ここでは再加算しない）。
def _parse_agent_fee_text(value):
    if not value:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", str(value))
    if cleaned in ("", "-", "."):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _apply_settlement_profit(row, *, settlement_summary, fx_cache):
    # 決済レポートは商品ごと（order_item_id）の明細なので、複数商品の注文でも按分せずそのまま使う。
    # 注文の入金（Order）がまだ精算に入っていない商品（返金だけ先に来た等）は決済実績なしとして扱い、
    # 手数料見積りの概算で出す（返金だけを入金額にすると利益が大きくマイナスに見えてしまうため）。
    settlement = settlement_summary.get(row.get("order_item_id"))
    if settlement and not settlement.get("has_order"):
        settlement = None

    row["net_proceeds"] = settlement.get("net_proceeds") if settlement else None
    row["sale_price"] = settlement.get("sale_price") if settlement else None
    row["fees_total"] = settlement.get("fees_total") if settlement else None
    row["refund_total"] = settlement.get("refund_total") if settlement else None
    row["settlement_currency"] = settlement.get("currency") if settlement else None
    row["deposit_date"] = settlement.get("deposit_date") if settlement else None
    # ZSSS_RAW の列位置を変えないためにキーだけ残す（商品ごとの明細になったので按分は起きない）
    row["settlement_is_split"] = False
    row["refund_used_jpy"] = None

    # 出荷完了前は代行会社シートの送料セルが空欄または0のままのことが多く、それを確定額として
    # 採用すると送料0円で利益が過大に出てしまう。「発送重量記入日」（=出荷済みの目印）が入っていて、
    # かつ確定送料が正の値のときだけ確定額として採用する。
    is_shipped = bool(row.get("agent_weight_recorded_date"))
    agent_fee = _parse_agent_fee_text(row.get("agent_shipping_fee_total")) if is_shipped else None
    row["shipping_cost_is_bundle"] = False
    if agent_fee is not None and agent_fee > 0:
        row["shipping_cost_used"] = agent_fee
        row["shipping_cost_is_estimate"] = False
    elif row.get("bundle_shipping_share") is not None:
        # 数量2以上・同梱グループは、1箱で送った場合の同梱推定送料（按分後）で見積もる
        row["shipping_cost_used"] = row["bundle_shipping_share"]
        row["shipping_cost_is_estimate"] = True
        row["shipping_cost_is_bundle"] = True
    else:
        predicted = row.get("predicted_shipping_fee")
        if predicted is not None:
            row["shipping_cost_used"] = predicted
            row["shipping_cost_is_estimate"] = True
        else:
            row["shipping_cost_used"] = None
            row["shipping_cost_is_estimate"] = None

    # 入金額は「決済レポート実績」を最優先、無ければ「販売価格−手数料見積り」の概算で代用する
    # （手数料見積りは仕入れ判断のためのSP-API getMyFeesEstimate。出荷完了前でも取得できる）。
    if row["net_proceeds"] is not None:
        net_used = row["net_proceeds"]
        net_used_currency = row.get("settlement_currency")
        net_is_estimate = False
    elif row.get("fee_estimate_amount") is not None and row.get("item_price") is not None:
        net_used = (row.get("item_price") or 0) + (row.get("shipping_price") or 0) - row["fee_estimate_amount"]
        net_used_currency = row.get("order_currency") or row.get("fee_estimate_currency")
        net_is_estimate = True
    else:
        net_used = None
        net_used_currency = None
        net_is_estimate = None

    row["net_proceeds_used"] = net_used
    row["net_proceeds_used_currency"] = net_used_currency
    row["net_proceeds_used_jpy"] = None
    row["net_proceeds_is_estimate"] = net_is_estimate
    row["profit_jpy"] = None
    row["profit_is_estimate"] = None
    row["profit_rate_pct"] = None

    # 販売額（手数料差引前の総額）。代行会社への「インボイス価格（円）」は仕入原価ではなく
    # 販売額を基準に算出する必要があるため（仕入原価そのままだとアンダーバリュー扱いになる）、
    # 円換算した販売額の97%を目安のインボイス価格とする（為替変動を見込んで少し安めに設定）。
    if row["sale_price"] is not None:
        gross_used = row["sale_price"]
        gross_used_currency = row.get("settlement_currency")
    elif row.get("item_price") is not None:
        gross_used = (row.get("item_price") or 0) + (row.get("shipping_price") or 0)
        gross_used_currency = row.get("order_currency")
    else:
        gross_used = None
        gross_used_currency = None

    row["sale_price_used"] = gross_used
    row["sale_price_used_currency"] = gross_used_currency
    row["sale_price_used_jpy"] = None
    row["invoice_price_jpy"] = None
    row["invoice_price_is_manual"] = False

    if gross_used is not None:
        if gross_used_currency == "JPY":
            gross_used_jpy = gross_used
        else:
            if gross_used_currency not in fx_cache:
                fx_cache[gross_used_currency] = get_exchange_rate("JPY", gross_used_currency) if gross_used_currency else None
            rate = fx_cache[gross_used_currency]
            gross_used_jpy = gross_used * rate if rate else None
        if gross_used_jpy is not None:
            row["sale_price_used_jpy"] = gross_used_jpy
            row["invoice_price_jpy"] = round(gross_used_jpy * 0.97)
    row["invoice_price_auto_jpy"] = row["invoice_price_jpy"]  # 入力欄の薄字（自動算定値）表示用

    # 手修正があればそちらを優先（一部返金予定など、実取引額が注文額と違う場合）。
    # 依頼書・ZSSS_RAW とも invoice_price_jpy を出すので、ここで差し替えれば両方に効く。
    if row.get("invoice_price_override_jpy") is not None:
        row["invoice_price_jpy"] = round(row["invoice_price_override_jpy"])
        row["invoice_price_is_manual"] = True

    if net_used is None:
        return

    if net_used_currency == "JPY":
        net_used_jpy = net_used
    else:
        # get_exchange_rate(base, target) は「target通貨1単位あたりのbase通貨額」を返す
        # （routes_pricing_v2.py:903 と同じ呼び方: get_exchange_rate("JPY", 現地通貨) → 現地通貨1単位あたりの円）。
        if net_used_currency not in fx_cache:
            fx_cache[net_used_currency] = get_exchange_rate("JPY", net_used_currency) if net_used_currency else None
        rate = fx_cache[net_used_currency]
        net_used_jpy = net_used * rate if rate else None

    if net_used_jpy is None:
        return

    # 入金額(円)は仕入価格・送料が未確定でも表示できるが、利益(円)は両方揃わないと出せない
    row["net_proceeds_used_jpy"] = net_used_jpy
    if row.get("refund_total") and net_used:
        row["refund_used_jpy"] = row["refund_total"] * (net_used_jpy / net_used)
    if row["shipping_cost_used"] is None or row.get("purchase_price") is None:
        return

    row["profit_jpy"] = net_used_jpy - row["purchase_price"] - row["shipping_cost_used"]
    row["profit_is_estimate"] = bool(net_is_estimate or row["shipping_cost_is_estimate"])
    if net_used_jpy:
        row["profit_rate_pct"] = row["profit_jpy"] / net_used_jpy * 100


# --- ▼ SECTION 04-3: 寸法・重量フォールバック② catalog_cache（ASIN・出品削除後も残る生キャッシュ） ▼ ---
def _fetch_catalog_cache_dims(asin: str):
    if not asin:
        return None

    conn = get_conn("a_catalog_cache.db")
    cur = conn.cursor()
    cur.execute("""
        SELECT home_raw_json FROM catalog_cache
        WHERE asin = %s AND home_raw_json IS NOT NULL
        ORDER BY home_updated_at DESC NULLS LAST
        LIMIT 1
    """, (asin,))
    row = cur.fetchone()
    conn.close()

    if not row or not row.get("home_raw_json"):
        return None

    try:
        raw = json.loads(row["home_raw_json"])
    except (ValueError, TypeError):
        return None

    normalized = NormalizedCatalogAdapter(None)._normalize_dimensions_weight(raw)
    if not (normalized.get("length_cm") and normalized.get("width_cm") and normalized.get("height_cm")):
        return None

    return normalized


# --- ▼ SECTION 04-3b: catalog_cache 寸法・重量の ASIN 一括先読み ▼ ---
# list_orders_with_calc() が行ごとに _fetch_catalog_cache_dims() を呼ぶと、注文件数ぶん
# DB接続＋クエリ＋JSONパースが走り、注文が数百件あると応答が遅延してフロントの
# fetch がタイムアウト → 「注文一覧の取得に失敗しました」トーストの原因になっていた。
# _load_buyer_history_counts 等と同じく、必要なASINぶんを1クエリでまとめて引く。
def _load_catalog_cache_dims_map(asins) -> dict:
    asins = [a for a in set(asins) if a]
    if not asins:
        return {}

    conn = get_conn("a_catalog_cache.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT DISTINCT ON (asin) asin, home_raw_json
        FROM catalog_cache
        WHERE asin = ANY(%s) AND home_raw_json IS NOT NULL
        ORDER BY asin, home_updated_at DESC NULLS LAST
        """,
        (asins,),
    )
    rows = cur.fetchall()
    conn.close()

    adapter = NormalizedCatalogAdapter(None)
    out = {}
    for r in rows:
        try:
            raw = json.loads(r["home_raw_json"])
        except (ValueError, TypeError):
            continue
        normalized = adapter._normalize_dimensions_weight(raw)
        if normalized.get("length_cm") and normalized.get("width_cm") and normalized.get("height_cm"):
            out[r["asin"]] = normalized
    return out


# --- ▼ SECTION 04-4: 寸法・重量フォールバック③ その場でHOME APIを叩いて取得（listed_items登録元を問わない） ▼ ---
def fetch_and_cache_catalog_for_asin(user_id: int, asin: str) -> dict:
    if not asin:
        raise ValueError("ASINが必要です")

    conn = get_conn("a_marketplaces.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT marketplace_id, country_code FROM marketplaces WHERE user_id = %s AND home_flag = 1 LIMIT 1",
        (user_id,),
    )
    home_row = cur.fetchone()
    conn.close()

    if not home_row:
        raise RuntimeError("HOMEマーケットプレイスが設定されていません")

    # 遅延importで循環参照を避ける（routes_catalog_v2.py等が本モジュールを直接importしないため実際は問題ないが、
    # SP-API系アダプタは重いので必要な時だけ読み込む）
    from amazon.adapters.amazon_adapter import AmazonAdapter
    from amazon.adapters.catalog_adapter_home import CatalogAdapterHome

    base = AmazonAdapter(
        user_id=user_id,
        country_code=home_row["country_code"],
        marketplace_id=home_row["marketplace_id"],
    )
    adapter = CatalogAdapterHome(parent_adapter=base)
    result = adapter.get_full_catalog_item(asin)
    raw = result.get("raw") if isinstance(result, dict) else None

    errors = raw.get("errors") if isinstance(raw, dict) else None
    if errors:
        raise RuntimeError(f"HOME側でASINが見つかりませんでした: {errors}")

    normalized = NormalizedCatalogAdapter(None)._normalize_dimensions_weight(raw)
    if not (normalized.get("length_cm") and normalized.get("width_cm") and normalized.get("height_cm")):
        raise RuntimeError("HOME側に寸法情報がありませんでした")

    # 既存adapter群は「更新専用」でINSERTしないため、ここで自前でcatalog_cacheへ保存する
    now = datetime.utcnow().isoformat()
    home_marketplace_id = home_row["marketplace_id"]
    raw_json = json.dumps(raw, ensure_ascii=False)

    conn = get_conn("a_catalog_cache.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM catalog_cache WHERE asin = %s AND home_marketplace_id = %s",
        (asin, home_marketplace_id),
    )
    existing = cur.fetchone()

    if existing:
        cur.execute("""
            UPDATE catalog_cache
            SET home_raw_json = %s, home_updated_at = %s, updated_at = %s
            WHERE asin = %s AND home_marketplace_id = %s
        """, (raw_json, now, now, asin, home_marketplace_id))
    else:
        cur.execute("""
            INSERT INTO catalog_cache (asin, home_marketplace_id, home_raw_json, home_updated_at, updated_at)
            VALUES (%s, %s, %s, %s, %s)
        """, (asin, home_marketplace_id, raw_json, now, now))

    conn.commit()
    conn.close()

    return normalized


# --- ▼ SECTION 04-5: 出荷前の概算利益用（SP-API手数料見積り。getMyFeesEstimateをREGION側で叩く） ▼ ---
# 注文が入った時点で最初に取り込む基本形式の注文レポートにはitem-price(販売価格)が無いため、
# 無ければ先にSP-APIのOrders API(getOrderItems)で該当注文明細の販売価格を取得してキャッシュしてから、
# Amazonの想定手数料(参照手数料等)を取得する。item_price + shipping_price − 手数料見積り を概算入金額とする。
# AU（通貨AUD。NZの購入者もAU経由なのでAUD）の補正倍率。決済実績131件中125件がちょうどこの倍率
# （税込み価格で手数料×1.1、手数料のGST×1.1）。NZの購入者（GST15%）は実際は×1.265なので約4%少なめに出る。
AU_FEE_ESTIMATE_MULTIPLIER = 1.21


def adjust_au_fee_estimates(user_id: int = None) -> int:
    # 未補正のAUの見積りを×1.21にする（手数料CSV取込で古いATLASの未補正値が入った時用。db_migrateにも同じ処理）
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE orbit_orders
        SET fee_estimate_amount = ROUND((fee_estimate_amount * %s)::numeric, 2),
            fee_estimate_gst_adjusted = 1
        WHERE fee_estimate_currency = 'AUD' AND fee_estimate_amount IS NOT NULL
          AND COALESCE(fee_estimate_gst_adjusted, 0) = 0
          AND (%s IS NULL OR user_id = %s)
        """,
        (AU_FEE_ESTIMATE_MULTIPLIER, user_id, user_id),
    )
    count = cur.rowcount
    conn.commit()
    conn.close()
    return count


def fetch_and_cache_fee_estimate(user_id: int, order_item_id: str) -> dict:
    if not order_item_id:
        raise ValueError("order_item_idが必要です")

    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT o.order_id, o.sku, o.item_price, o.shipping_price, o.order_currency, l.asin
        FROM orbit_orders o
        LEFT JOIN listed_items l ON l.user_id = o.user_id AND l.sku = o.sku
        WHERE o.user_id = %s AND o.order_item_id = %s
        """,
        (user_id, order_item_id),
    )
    order_row = cur.fetchone()
    conn.close()

    if not order_row:
        raise RuntimeError("注文が見つかりませんでした")

    # listed_itemsに登録が無い商品は、一覧表示と同じくSKUから直接ASINを抽出するフォールバックを使う
    if not order_row.get("asin"):
        order_row["asin"] = _extract_asin_from_sku(order_row.get("sku"))
    if not order_row.get("asin"):
        raise RuntimeError("ASINが特定できないため手数料見積りを取得できません")

    prefix_map = _load_order_id_prefix_map()
    marketplace_id = _resolve_row_marketplace_id(order_row.get("order_id"), prefix_map)
    if not marketplace_id:
        raise RuntimeError("マーケットプレイスを特定できませんでした")

    country_map = _load_marketplace_country_map()
    country_code = country_map.get(marketplace_id)
    if not country_code:
        raise RuntimeError("マーケットプレイスの国コードが見つかりませんでした")

    from amazon.adapters.amazon_adapter import AmazonAdapter

    base = AmazonAdapter(
        user_id=user_id,
        country_code=country_code,
        marketplace_id=marketplace_id,
    )

    item_price = order_row.get("item_price")
    shipping_price = order_row.get("shipping_price")
    currency = order_row.get("order_currency")

    if item_price is None:
        order_items_raw = base.real_signed_request(
            method="GET",
            endpoint=f"/orders/v0/orders/{order_row['order_id']}/orderItems",
            host=base.host,
        )
        errors = order_items_raw.get("errors") if isinstance(order_items_raw, dict) else None
        if errors:
            raise RuntimeError(f"注文の販売価格取得に失敗しました: {errors}")

        items = ((order_items_raw.get("payload") or {}).get("OrderItems")) or []
        matched = next((it for it in items if it.get("OrderItemId") == order_item_id), None)
        item_price_obj = (matched or {}).get("ItemPrice")
        if not matched or not item_price_obj:
            raise RuntimeError("Amazon側にまだ販売価格が確定していません（注文直後は反映まで時間がかかる場合があります）")

        item_price = float(item_price_obj["Amount"])
        shipping_price = float((matched.get("ShippingPrice") or {}).get("Amount") or 0)
        currency = item_price_obj.get("CurrencyCode") or currency

        now = datetime.utcnow().isoformat()
        conn = get_conn("a_orbit_orders.db")
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE orbit_orders
            SET item_price = %s, shipping_price = %s, order_currency = %s, updated_at = %s
            WHERE user_id = %s AND order_item_id = %s
            """,
            (item_price, shipping_price, currency, now, user_id, order_item_id),
        )
        conn.commit()
        conn.close()

    currency = currency or "USD"

    raw = base.real_signed_request(
        method="POST",
        endpoint=f"/products/fees/v0/items/{order_row['asin']}/feesEstimate",
        host=base.host,
        json={
            "FeesEstimateRequest": {
                "MarketplaceId": marketplace_id,
                "IsAmazonFulfilled": False,  # 代行会社経由の自社発送のためFBAではない
                "PriceToEstimateFees": {
                    "ListingPrice": {"CurrencyCode": currency, "Amount": item_price},
                    "Shipping": {"CurrencyCode": currency, "Amount": shipping_price or 0},
                },
                "Identifier": order_item_id,
            }
        },
    )

    errors = raw.get("errors") if isinstance(raw, dict) else None
    if errors:
        raise RuntimeError(f"手数料見積りの取得に失敗しました: {errors}")

    result = (raw.get("payload") or {}).get("FeesEstimateResult") or {}
    status = result.get("Status")
    if status and status != "Success":
        error = result.get("Error") or {}
        raise RuntimeError(f"手数料見積りの取得に失敗しました: {error.get('Message') or status}")

    total_fees = ((result.get("FeesEstimate") or {}).get("TotalFeesEstimate")) or {}
    fee_amount = total_fees.get("Amount")
    fee_currency = total_fees.get("CurrencyCode") or currency

    if fee_amount is None:
        raise RuntimeError("手数料見積りの結果を取得できませんでした")

    # AUは見積りが決済実績より約2割少ない（税抜き価格・手数料のGST無しで返るため）ので×1.21で合わせる
    adjusted = None
    if fee_currency == "AUD":
        fee_amount = round(float(fee_amount) * AU_FEE_ESTIMATE_MULTIPLIER, 2)
        adjusted = 1

    now = datetime.utcnow().isoformat()
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE orbit_orders
        SET fee_estimate_amount = %s, fee_estimate_currency = %s, fee_estimate_fetched_at = %s,
            fee_estimate_gst_adjusted = %s
        WHERE user_id = %s AND order_item_id = %s
        """,
        (fee_amount, fee_currency, now, adjusted, user_id, order_item_id),
    )
    conn.commit()
    conn.close()

    return {"fee_estimate_amount": fee_amount, "fee_estimate_currency": fee_currency}


# --- ▼ SECTION 04-4: 同梱推定（数量2以上・同じorder-idに複数商品の注文を1箱で送った場合の目安） ▼ ---
# キャリア選択の参考表示と、確定送料が出るまでの利益計算の送料（各行へ按分した bundle_shipping_share）に使う。
# 予測送料(predicted_shipping_fee)そのものは1個分×数量のまま（送料検証の想定値・シート出力は従来どおり）。
# 箱のサイズは「商品をすき間なく並べた直方体＋余白(padding_cm)を箱1つ分だけ」で推定し、
# 請求重量・運賃表の引き方は1個分の予測送料と同じ（shipping_calc → calc_min_shipping_fee）。
_BUNDLE_GRID_MAX_QTY = 50  # 並べ方の総当たり上限（これを超える数量は1列に重ねるだけにする）


def _row_quantity(row) -> int:
    try:
        qty = int(row.get("quantity_purchased") or 1)
    except (TypeError, ValueError):
        qty = 1
    return max(qty, 1)


def _estimate_bundle_box(items, padding_cm: float):
    """items: [(寸法3辺, 個数)]。余白込みの箱寸法（長い順）を返す。
    同じ商品だけなら縦横高さの並べ方を総当たりして一番小さい箱、違う商品が混ざるときは
    それぞれ一番薄い向きで積み重ねた形（高さ＝薄い辺の合計、縦横＝各商品の最大）にする。"""
    if len(items) == 1 and items[0][1] <= _BUNDLE_GRID_MAX_QTY:
        (s, m, l), n = sorted(items[0][0]), items[0][1]
        best = None
        for a in range(1, n + 1):
            for b in range(1, n // a + 2):
                c = math.ceil(n / (a * b))
                box = (a * s + padding_cm, b * m + padding_cm, c * l + padding_cm)
                key = (box[0] * box[1] * box[2], max(box))
                if best is None or key < best[0]:
                    best = (key, box)
        return tuple(sorted(best[1], reverse=True))

    stack = sum(sorted(dims)[0] * qty for dims, qty in items)
    mid = max(sorted(dims)[1] for dims, _ in items)
    long_ = max(sorted(dims)[2] for dims, _ in items)
    return tuple(sorted((stack + padding_cm, mid + padding_cm, long_ + padding_cm), reverse=True))


def _bundle_groups(rows) -> list:
    """同じorder-idの行と、同梱先N番でつながった行（同じ親N番の行＋親N番そのものの行）を
    1グループにまとめる（つながりが連鎖しても1つにまとまるよう union-find で結合）。"""
    parent = list(range(len(rows)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first_by_key = {}
    for i, row in enumerate(rows):
        keys = []
        if row.get("order_id"):
            keys.append(("order", row["order_id"]))
        if row.get("bundle_parent_no"):
            keys.append(("serial", int(row["bundle_parent_no"])))
        if row.get("agent_serial_no"):
            keys.append(("serial", int(row["agent_serial_no"])))
        for key in keys:
            if key in first_by_key:
                parent[find(i)] = find(first_by_key[key])
            else:
                first_by_key[key] = i

    groups = {}
    for i, row in enumerate(rows):
        groups.setdefault(find(i), []).append(row)
    return list(groups.values())


def _apply_bundle_estimates(user_id, rows, *, shipping_config, prefix_map, rate_cache,
                            marketplace_country_map, pricing_rule_cache):
    padding_cm = float(shipping_config.get("padding_cm") or 0)

    for group in _bundle_groups(rows):
        total_qty = sum(row["predicted_shipping_qty"] for row in group)
        if total_qty < 2:
            continue

        # 運賃表は親（N番最小）の行の販売マーケットで引く（同梱は同じ発送先が前提）
        group = sorted(group, key=lambda r: (r.get("agent_serial_no") is None, r.get("agent_serial_no") or 0))
        order_id = group[0].get("order_id")
        serials = [r["agent_serial_no"] for r in group if r.get("agent_serial_no")]
        estimate = {
            "qty": total_qty, "item_count": len(group),
            "order_count": len({r.get("order_id") for r in group}),
            "serials": serials,
        }
        if not all(row.get("length_cm") and row.get("width_cm") and row.get("height_cm") for row in group):
            estimate["missing_dims"] = True
        else:
            items = [
                ((float(row["length_cm"]), float(row["width_cm"]), float(row["height_cm"])), row["predicted_shipping_qty"])
                for row in group
            ]
            box = _estimate_bundle_box(items, padding_cm)
            actual_total = sum(float(row.get("actual_weight_kg") or 0) * row["predicted_shipping_qty"] for row in group)
            estimate.update({
                "length_cm": round(box[0], 1), "width_cm": round(box[1], 1), "height_cm": round(box[2], 1),
                "actual_weight_kg": round(actual_total, 3),
                "unit_actual_weight_kg": group[0].get("actual_weight_kg") if len(group) == 1 else None,
                "weight_override": any(row.get("override_weight_class") for row in group),
                "volumetric_weight_kg": None, "billable_weight_kg": None, "shipping_fee": None,
            })

            marketplace_id = _resolve_row_marketplace_id(order_id, prefix_map)
            if marketplace_id:
                if marketplace_id not in rate_cache:
                    rate_cache[marketplace_id] = get_shipping_rate(user_id, marketplace_id)
                # 余白は箱寸法に含め済みなので、shipping_calc で二重に足さないよう padding_cm=0 で渡す
                calc = calculate_shipping_result(
                    {"length_cm": box[0], "width_cm": box[1], "height_cm": box[2], "actual_weight_kg": actual_total},
                    {**shipping_config, "padding_cm": 0},
                    user_id, marketplace_id, rate_cache[marketplace_id],
                )
                estimate["volumetric_weight_kg"] = calc["calc_result"]["volumetric_weight_kg"]
                estimate["billable_weight_kg"] = calc["billable_weight"]

                # 燃油サーチャージは送料に掛け、発送外注費・梱包費は箱1つ分だけ足す
                fee = calc["shipping_fee"]
                country_code = marketplace_country_map.get(marketplace_id)
                if fee is not None and country_code:
                    if marketplace_id not in pricing_rule_cache:
                        pricing_rule_cache[marketplace_id] = get_pricing_master_rule(user_id=user_id, country_code=country_code)
                    rule = pricing_rule_cache[marketplace_id]
                    fee = (fee * (1 + float(rule.get("fuel_surcharge_rate") or 0) / 100)
                           + float(rule.get("shipping_outsource_cost") or 0)
                           + float(rule.get("extra_cost") or 0))
                estimate["shipping_fee"] = fee

        for row in group:
            row["bundle_estimate"] = estimate

        # 利益計算用：同梱送料を各行へ按分（1個ずつ送った場合の予測送料の比、取れなければ個数比）。
        # 1箱で送るのが実態なので、1個分×数量のままだと利益が大きく赤字に見えてしまうため。
        bundle_fee = estimate.get("shipping_fee")
        if bundle_fee is not None:
            unit_fees = [row.get("predicted_shipping_fee") for row in group]
            if all(f is not None for f in unit_fees) and sum(unit_fees) > 0:
                weights = [f / sum(unit_fees) for f in unit_fees]
            else:
                weights = [row["predicted_shipping_qty"] / total_qty for row in group]
            for row, w in zip(group, weights):
                row["bundle_shipping_share"] = bundle_fee * w


# --- ▼ SECTION 04-5: 同梱先N番の指定と備考1への自動表記 ▼ ---
# 発注管理の主行「同梱先」に親N番を入れると、同じ親N番の行＋親N番の行が1グループになる。
# グループ全行の備考1の末尾に「N5239・5240同梱」を自動で書き足し、メンバーが変われば全行書き換える。
# 書き足した文字列は bundle_remarks_auto に控え、次回はそれを探して置換・削除する
# （手で書いた文には触らない。自動部分を手で書き換えていて見つからない行は触らず、画面で赤字警告）。
def _bundle_remarks_text(serials) -> str:
    serials = sorted(set(int(s) for s in serials))
    if len(serials) < 2:
        return ""
    return "N" + "・".join(str(s) for s in serials) + "同梱"


def _replace_bundle_remarks(remarks, old_auto, new_auto):
    """(新しい備考1, 置換できたか) を返す。old_auto が見つからなければ触らない。"""
    remarks = remarks or ""
    if old_auto:
        if old_auto not in remarks:
            return remarks, False
        if new_auto:
            return remarks.replace(old_auto, new_auto, 1), True
        idx = remarks.index(old_auto)
        before, after = remarks[:idx].rstrip(" "), remarks[idx + len(old_auto):].lstrip(" ")
        return (before + (" " if before and after else "") + after), True
    if not new_auto:
        return remarks, True
    return (remarks.rstrip(" ") + " " + new_auto) if remarks.strip() else new_auto, True


# 同梱できるのは発送先が同じ注文だけ。国・郵便番号・住所1（手修正があれば修正後）を
# リピーター判定と同じ正規化（全角半角・空白・大小文字を無視）で比べる。
_BUNDLE_ADDRESS_COLS = "ship_country, ship_postal_code, ship_address_1, ship_address_1_override"


def _bundle_address_key(row):
    country = unicodedata.normalize("NFKC", str(row.get("ship_country") or "")).strip().upper()
    address_1 = _effective(row.get("ship_address_1"), row.get("ship_address_1_override"))
    return country, _normalize_buyer_key(row.get("ship_postal_code"), address_1)


def set_bundle_parent(user_id: int, order_item_id: str, parent_no) -> dict:
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT agent_serial_no, bundle_parent_no, {_BUNDLE_ADDRESS_COLS} "
            "FROM orbit_orders WHERE user_id = %s AND order_item_id = %s",
            (user_id, order_item_id),
        )
        target = cur.fetchone()
        if not target:
            return {"status": "error", "message": "注文が見つかりません"}

        if parent_no is not None:
            if target["agent_serial_no"] is None:
                return {"status": "error", "message": "この行はN番が未採番のため同梱先を指定できません"}
            cur.execute(
                f"SELECT {_BUNDLE_ADDRESS_COLS} FROM orbit_orders WHERE user_id = %s AND agent_serial_no = %s LIMIT 1",
                (user_id, parent_no),
            )
            parent_row = cur.fetchone()
            if not parent_row:
                return {"status": "error", "message": f"N{parent_no} は発注管理にありません"}
            # 自分自身を入れた（親の行に親N番を入れた）場合は「親」として扱い、値は空で保存する
            if int(parent_no) == int(target["agent_serial_no"]):
                parent_no = None
            elif _bundle_address_key(target) != _bundle_address_key(parent_row):
                return {"status": "error", "message": f"N{parent_no} と住所が違うので同梱できません"}

        old_parent = target["bundle_parent_no"]
        cur.execute(
            "UPDATE orbit_orders SET bundle_parent_no = %s, updated_at = %s WHERE user_id = %s AND order_item_id = %s",
            (parent_no, datetime.utcnow().isoformat(), user_id, order_item_id),
        )

        # 変更前後のグループ（と、外れた行自身）の備考1を書き直す
        affected_parents = {p for p in (old_parent, parent_no) if p is not None}
        mismatched = _rewrite_bundle_remarks(cur, user_id, affected_parents, extra_order_item_ids=[order_item_id])
        conn.commit()
        return {"status": "success", "remarks_mismatch": mismatched}
    finally:
        conn.close()


def _rewrite_bundle_remarks(cur, user_id, parents, extra_order_item_ids=()) -> list:
    if not parents and not extra_order_item_ids:
        return []
    parents = list(parents)
    cur.execute(
        """
        SELECT order_item_id, agent_serial_no, bundle_parent_no, remarks, bundle_remarks_auto
        FROM orbit_orders
        WHERE user_id = %s
          AND (bundle_parent_no = ANY(%s) OR agent_serial_no = ANY(%s) OR order_item_id = ANY(%s))
        """,
        (user_id, parents, parents, list(extra_order_item_ids)),
    )
    rows = [dict(r) for r in cur.fetchall()]

    members = {p: [] for p in parents}
    for r in rows:
        if r["bundle_parent_no"] in members:
            members[r["bundle_parent_no"]].append(r)
    for p in parents:
        # 親の行は「誰かがこのN番を同梱先にしている」ときだけメンバー（親自身が別の親を指していない場合）
        if members[p]:
            members[p] += [r for r in rows if r["agent_serial_no"] == p and r["bundle_parent_no"] is None]

    new_text_by_id = {}
    for p, group in members.items():
        text = _bundle_remarks_text([r["agent_serial_no"] for r in group if r["agent_serial_no"]])
        for r in group:
            new_text_by_id[r["order_item_id"]] = text

    mismatched = []
    now = datetime.utcnow().isoformat()
    for r in rows:
        new_auto = new_text_by_id.get(r["order_item_id"], "")
        old_auto = r["bundle_remarks_auto"] or ""
        if new_auto == old_auto and (not old_auto or old_auto in (r["remarks"] or "")):
            continue
        remarks, ok = _replace_bundle_remarks(r["remarks"], old_auto, new_auto)
        if not ok:
            mismatched.append(r["agent_serial_no"])
            # 備考1は触らないが、控えは新しい表記にしておく（画面で「表記が見つからない」警告を出すため）
            cur.execute(
                "UPDATE orbit_orders SET bundle_remarks_auto = %s, updated_at = %s WHERE user_id = %s AND order_item_id = %s",
                (new_auto or None, now, user_id, r["order_item_id"]),
            )
            continue
        cur.execute(
            "UPDATE orbit_orders SET remarks = %s, bundle_remarks_auto = %s, updated_at = %s "
            "WHERE user_id = %s AND order_item_id = %s",
            (remarks or None, new_auto or None, now, user_id, r["order_item_id"]),
        )
    return mismatched


def _apply_bundle_checks(user_id, rows):
    serials = {r.get("agent_serial_no") for r in rows if r.get("agent_serial_no")}
    wanted = {r["bundle_parent_no"] for r in rows if r.get("bundle_parent_no")} - serials
    if wanted:
        # 1注文だけの再計算（recompute_order_group）では親の行が rows に無いことがあるのでDBで確認
        conn = get_conn("a_orbit_orders.db")
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT agent_serial_no FROM orbit_orders WHERE user_id = %s AND agent_serial_no = ANY(%s)",
            (user_id, list(wanted)),
        )
        serials |= {r["agent_serial_no"] for r in cur.fetchall()}
        conn.close()
    for row in rows:
        row["bundle_parent_missing"] = bool(row.get("bundle_parent_no")) and row["bundle_parent_no"] not in serials
        auto = row.get("bundle_remarks_auto")
        row["bundle_remarks_mismatch"] = bool(auto) and auto not in (row.get("remarks") or "")


# --- ▼ SECTION 05: 注文一覧取得（ASIN・サイズ・重量・予測送料つき） ▼ ---
def _fetch_raw_order_rows(user_id: int, order_id: str = None, table: str = "orbit_orders") -> list:
    """orbit_orders + listed_itemsの生行を取得する。order_id指定時はその注文（複数商品なら
    複数行）だけに絞る（recompute_order_group用。決済按分は同一order_id内の商品価格比で
    計算するため、1商品だけでなく同じ注文の全行を渡す必要がある）。
    table="orbit_procurement_history" でアーカイブ済み（列構成は同一）を読む（送料検証用）。"""
    assert table in ("orbit_orders", "orbit_procurement_history")
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    base_sql = f"""
        SELECT o.*,
               l.asin, l.length_cm, l.width_cm, l.height_cm,
               l.actual_weight_kg, l.override_weight_class, l.override_price
        FROM {table} o
        LEFT JOIN listed_items l
          ON l.user_id = o.user_id AND l.sku = o.sku
        WHERE o.user_id = %s
    """
    params = [user_id]
    if order_id:
        base_sql += " AND o.order_id = %s"
        params.append(order_id)
    base_sql += " ORDER BY o.purchase_date ASC NULLS LAST, o.id ASC"

    cur.execute(base_sql, params)
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


# rows全体（list_orders_with_calcの全件、またはrecompute_order_groupの1注文分）に対して、
# 寸法フォールバック・送料計算・決済実利益・リピーター判定などの派生値をその場で埋め込む。
# 決済按分（同一order_id内の商品価格比）は渡されたrows内で完結するグループ計算のため、
# rowsが「1注文の全行」を含んでさえいれば、全件計算・1注文だけの計算のどちらでも同じ結果になる。
def _apply_calc_to_rows(user_id: int, rows: list, snapshot_table: str = "orbit_orders") -> list:
    shipping_config = _get_shipping_config(user_id)
    prefix_map = _load_order_id_prefix_map()
    rate_cache = {}
    marketplace_country_map = _load_marketplace_country_map()
    pricing_rule_cache = {}
    remote_area_ranges = _load_remote_area_ranges()

    # 寸法フォールバック②(catalog_cache)用に、listed_itemsで寸法が取れない行のASINを
    # 先に集めて1クエリで先読みする（従来は行ごとにDB接続していた＝タイムアウトの主因）。
    _cache_asins = set()
    for row in rows:
        _asin = row.get("asin") or _extract_asin_from_sku(row.get("sku"))
        _has_li_dims = bool(row.get("length_cm") and row.get("width_cm") and row.get("height_cm"))
        if _asin and not _has_li_dims:
            _cache_asins.add(_asin)
    catalog_cache_dims_map = _load_catalog_cache_dims_map(_cache_asins)

    for row in rows:
        row["billable_weight_kg"] = None
        row["predicted_shipping_fee"] = None
        row["predicted_shipping_fee_unit"] = None
        row["predicted_shipping_qty"] = _row_quantity(row)
        row["bundle_estimate"] = None
        row["bundle_shipping_share"] = None
        row["dims_source"] = "listed_items" if (row.get("length_cm") and row.get("width_cm") and row.get("height_cm")) else None

        # 販売マーケット（＝セラーセントラルのドメイン判定に使う。ship-countryは発送先であって
        # 販売マーケットではないため使えない）。order-id先頭桁 → marketplace_id → country_code。
        _row_marketplace_id = _resolve_row_marketplace_id(row.get("order_id"), prefix_map)
        row["marketplace_id"] = _row_marketplace_id
        row["marketplace_country"] = marketplace_country_map.get(_row_marketplace_id)

        _apply_dispatch_checks(row, remote_area_ranges)

        # listed_itemsとの突き合わせが取れない場合は、SKUから直接ASINを抽出（表示用フォールバック）
        if not row.get("asin"):
            row["asin"] = _extract_asin_from_sku(row.get("sku"))

        # --- 寸法・重量の3段フォールバック ---
        # ① listed_items（SKU突き合わせ、既存） → ② catalog_cache（ASIN、出品削除後も残る） → ③ 手入力
        if not row["dims_source"]:
            cached = catalog_cache_dims_map.get(row.get("asin"))
            if cached:
                row["length_cm"] = cached["length_cm"]
                row["width_cm"] = cached["width_cm"]
                row["height_cm"] = cached["height_cm"]
                row["actual_weight_kg"] = cached.get("actual_weight_kg") or row.get("actual_weight_kg")
                row["dims_source"] = "catalog_cache"

        if not row["dims_source"] and row.get("manual_length_cm") and row.get("manual_width_cm") and row.get("manual_height_cm"):
            row["length_cm"] = row["manual_length_cm"]
            row["width_cm"] = row["manual_width_cm"]
            row["height_cm"] = row["manual_height_cm"]
            row["actual_weight_kg"] = row.get("manual_weight_kg") or row.get("actual_weight_kg")
            row["dims_source"] = "manual"

        # --- 発送代行会社シートの寸法・重量欄（AV〜AY）向け丸め値 ---
        # ZSSS自身の請求重量・予測送料（billable_weight_kg・predicted_shipping_fee）とは別に、
        # 代行会社の梱包基準（10cm未満切り上げ・5cm単位切り上げ・整数kg切り上げ）で算出する。
        row["agent_length_cm"] = _agent_round_dim_cm(row.get("length_cm"))
        row["agent_width_cm"] = _agent_round_dim_cm(row.get("width_cm"))
        row["agent_height_cm"] = _agent_round_dim_cm(row.get("height_cm"))
        row["agent_shipping_weight_kg"] = _agent_estimated_shipping_weight_kg(
            row["agent_length_cm"], row["agent_width_cm"], row["agent_height_cm"], row.get("actual_weight_kg"),
        )

        marketplace_id = _resolve_row_marketplace_id(row.get("order_id"), prefix_map)
        if not marketplace_id:
            continue

        if not (row.get("length_cm") and row.get("width_cm") and row.get("height_cm")):
            continue

        if marketplace_id not in rate_cache:
            rate_cache[marketplace_id] = get_shipping_rate(user_id, marketplace_id)

        normalized = {
            "length_cm": row["length_cm"],
            "width_cm": row["width_cm"],
            "height_cm": row["height_cm"],
            "actual_weight_kg": row.get("actual_weight_kg"),
        }

        calc = calculate_shipping_result(
            normalized,
            shipping_config,
            user_id,
            marketplace_id,
            rate_cache[marketplace_id],
            override_weight_g=row.get("override_weight_class"),
        )

        row["billable_weight_kg"] = calc["billable_weight"]
        base_shipping_fee = calc["shipping_fee"]

        # 予測送料は「仕入れ段階の目安」として使われるため、運賃表の生値のままではなく
        # 燃油サーチャージ・発送外注費・梱包費（pricing_master_rulesの国別設定）を乗せた
        # 全部込みの見積りにする（仕入れ管理の送料(円)概算と同じ内訳・同じ値にする）。
        country_code = marketplace_country_map.get(marketplace_id)
        if base_shipping_fee is not None and country_code:
            if marketplace_id not in pricing_rule_cache:
                pricing_rule_cache[marketplace_id] = get_pricing_master_rule(user_id=user_id, country_code=country_code)
            rule = pricing_rule_cache[marketplace_id]
            fuel_rate = float(rule.get("fuel_surcharge_rate") or 0) / 100
            outsource = float(rule.get("shipping_outsource_cost") or 0)
            packing = float(rule.get("extra_cost") or 0)
            row["predicted_shipping_fee_unit"] = base_shipping_fee * (1 + fuel_rate) + outsource + packing
        else:
            row["predicted_shipping_fee_unit"] = base_shipping_fee

        # 数量2以上は「1個ずつ別々に送った」想定で1個分×数量にする（送料込みで販売額に含まれる前提の
        # 安全側の見積り）。利益計算の送料は下の _apply_bundle_estimates の同梱推定（按分後）を優先する。
        unit_fee = row["predicted_shipping_fee_unit"]
        row["predicted_shipping_fee"] = unit_fee * row["predicted_shipping_qty"] if unit_fee is not None else None

    _apply_bundle_estimates(
        user_id, rows,
        shipping_config=shipping_config, prefix_map=prefix_map, rate_cache=rate_cache,
        marketplace_country_map=marketplace_country_map, pricing_rule_cache=pricing_rule_cache,
    )

    # --- 送料検証：当初の想定（送料・請求重量・キャリア）を初回だけ固定保存し、代行実績と突き合わせる ---
    carrier_names_cache = {}
    _snapshot_est_shipping(user_id, rows, snapshot_table, rate_cache, carrier_names_cache)
    _apply_bundle_checks(user_id, rows)

    # --- 実利益（決済レポートの入金額 − 仕入価格 − 送料）。dims/marketplace_idが解決できなかった行にも
    #     予測送料無しで代行会社確定送料だけは反映したいため、上のループとは別パスで全行に適用する。 ---
    settlement_summary = get_item_settlement_summary(user_id)
    fx_cache = {}
    for row in rows:
        _apply_settlement_profit(row, settlement_summary=settlement_summary, fx_cache=fx_cache)

    # --- リピーター判定・返品セキュリティメモの反映（買い手＝住所キーで突き合わせ） ---
    buyer_history_counts = _load_buyer_history_counts(user_id)
    buyer_security_notes = _load_buyer_security_notes(user_id)
    # ASINカウント：その商品が「この注文以外で」何回売れたか（同一ASINの明細数）。
    # 買い手履歴（アーカイブ済み）だけでなく、発注管理に残っている他の注文も数える
    # （アーカイブ前の注文を数えず、2回目の注文に「初売れ」が出ていたため）。
    # 初売れ（0回）はキャンセル時に返品対応でAmazon仕入れが基本になるため、仕入先選定の目安にする。
    asin_sales = _load_asin_sales(user_id)
    for row in rows:
        buyer_key = _normalize_buyer_key(row.get("ship_postal_code"), row.get("ship_address_1"))
        row["repeat_buyer_count"] = buyer_history_counts.get(buyer_key, 0) if buyer_key else 0
        row["security_notes"] = buyer_security_notes.get(buyer_key, []) if buyer_key else []
        sales = asin_sales.get(row.get("asin"), {}) if row.get("asin") else {}
        row["asin_sold_count"] = sum(1 for oid in sales.values() if oid != row.get("order_id"))

    # --- 管理品（キャンセル・返送で保管中の在庫）：同ASINの未処理在庫数と、この注文が
    #     「管理品から出荷」で使った管理No.（発注管理の「管」列・仕入れ情報のボタン表示用） ---
    # 循環importを避けるため関数内import（orbit_kanrihin_service はこのモジュールをimportしている）
    from amazon.services.orbit_kanrihin_service import load_kanrihin_stock
    kanrihin = load_kanrihin_stock(user_id)
    for row in rows:
        asin = row.get("asin") or _extract_asin_from_sku(row.get("sku"))
        is_source = row.get("agent_serial_no") in kanrihin["source_serials"]  # 管理品になった元の注文自身
        row["kanrihin_available_nos"] = kanrihin["available"].get(asin, []) if asin and not is_source else []
        row["kanrihin_available_count"] = len(row["kanrihin_available_nos"])
        row["kanrihin_used_management_no"] = kanrihin["used"].get(row.get("order_item_id"))

    # --- 成分台帳：台帳にあるASINの「成」印・説明（発送不可など）の警告・備考1の成分が見つからない警告 ---
    from amazon.services.orbit_ingredient_service import apply_ingredient_checks
    apply_ingredient_checks(user_id, rows)

    # --- 文書管理：対象ASINに登録された定型文（成列から開く）。引けなくても一覧表示は止めない ---
    try:
        from tools.doc_library_routes import load_asin_template_map
        doc_map = load_asin_template_map(user_id)
    except Exception as e:
        print(f"[orbit] 定型文の対象ASIN読込に失敗（定型文リンクなしで表示）: {e}")
        doc_map = {}
    for row in rows:
        row["doc_template_ids"] = doc_map.get((row.get("asin") or "").strip().upper(), [])

    apply_ship_checks(user_id, rows, rate_cache=rate_cache, names_cache=carrier_names_cache)

    return rows


# --- ▼ SECTION 05-0: 送料検証用「当初の想定」のスナップショット ▼ ---
# 予測送料は毎回「今の送料表・補正・重量区分」で計算し直すため、ズレを見て設定を直すと過去の想定まで
# 変わって比較の基準が消える。予測送料が初めて出せた時点の値を est_* 列へ一度だけ書き、以後は触らない。
# 既存の注文・アーカイブ済みは、この機能を入れた後に初めて表示した時点の設定で埋まる。
def _snapshot_est_shipping(user_id, rows, table, rate_cache, carrier_names_cache):
    assert table in ("orbit_orders", "orbit_procurement_history")
    pending = []
    for row in rows:
        mp = row.get("marketplace_id")
        if mp and mp in rate_cache:
            if mp not in carrier_names_cache:
                carrier_names_cache[mp] = get_carrier_names(user_id, mp)
            row["est_carrier_live"] = estimated_carrier(row.get("billable_weight_kg"), rate_cache[mp], carrier_names_cache[mp])
        if row.get("est_snapshot_at") or row.get("predicted_shipping_fee") is None:
            continue
        unit = row.get("predicted_shipping_fee_unit")
        base = None
        if row.get("billable_weight_kg") and mp in rate_cache:
            base = calc_min_shipping_fee(row["billable_weight_kg"], user_id, mp, SHIPPING_RATE_ROWS=rate_cache[mp])
        row["est_shipping_fee"] = row["predicted_shipping_fee"]
        row["est_shipping_base"] = base if base is not None else unit
        row["est_billable_weight_kg"] = row.get("billable_weight_kg")
        row["est_carrier"] = row.get("est_carrier_live")
        row["est_snapshot_at"] = datetime.utcnow().isoformat()
        pending.append(row)

    if not pending:
        return
    conn = get_conn("a_orbit_orders.db")
    try:
        cur = conn.cursor()
        for row in pending:
            cur.execute(
                f"""
                UPDATE {table}
                SET est_shipping_fee = %s, est_shipping_base = %s, est_billable_weight_kg = %s,
                    est_carrier = %s, est_snapshot_at = %s
                WHERE user_id = %s AND order_item_id = %s AND est_snapshot_at IS NULL
                """,
                (row["est_shipping_fee"], row["est_shipping_base"], row["est_billable_weight_kg"],
                 row["est_carrier"], row["est_snapshot_at"], user_id, row["order_item_id"]),
            )
        conn.commit()
    finally:
        conn.close()


def list_orders_with_calc(user_id: int) -> list:
    return _apply_calc_to_rows(user_id, _fetch_raw_order_rows(user_id))


def list_procurement_history_with_calc(user_id: int) -> list:
    """アーカイブ済み（orbit_procurement_history）にも同じ計算を通す（送料検証タブ用・読み取り中心）。"""
    rows = _fetch_raw_order_rows(user_id, table="orbit_procurement_history")
    if not rows:
        return []
    return _apply_calc_to_rows(user_id, rows, snapshot_table="orbit_procurement_history")


# --- ▼ SECTION 05-2: 1注文だけの再計算（寸法取得・手数料取得・領収書取込・セキュリティメモ追加後、
#     画面側が全件リロードせずその行だけ更新するためのエンドポイント用） ▼ ---
def recompute_order_group(user_id: int, order_id: str) -> list:
    if not order_id:
        return []
    rows = _fetch_raw_order_rows(user_id, order_id=order_id)
    if not rows:
        return []
    rows = _expand_bundle_rows(user_id, rows)
    return _apply_calc_to_rows(user_id, rows)


def _expand_bundle_rows(user_id: int, rows: list) -> list:
    """同梱推定はorder-idをまたぐため、同梱先N番でつながった注文の行（とその注文の全行＝決済按分用）も足す。"""
    by_id = {r["order_item_id"]: r for r in rows}
    for _ in range(5):  # つながりの連鎖は数段で収まる想定（無限ループ防止の上限）
        parents = {int(r["bundle_parent_no"]) for r in by_id.values() if r.get("bundle_parent_no")}
        own = {int(r["agent_serial_no"]) for r in by_id.values() if r.get("agent_serial_no")}
        if not parents and not own:
            break
        # 同じ親を指す行・自分を親に指している行・自分が指している親の行
        conn = get_conn("a_orbit_orders.db")
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT order_id FROM orbit_orders WHERE user_id = %s "
            "AND (bundle_parent_no = ANY(%s) OR agent_serial_no = ANY(%s))",
            (user_id, list(parents | own), list(parents)),
        )
        order_ids = {r["order_id"] for r in cur.fetchall() if r["order_id"]}
        conn.close()
        known = {r.get("order_id") for r in by_id.values()}
        new_ids = order_ids - known
        if not new_ids:
            break
        for oid in new_ids:
            for r in _fetch_raw_order_rows(user_id, order_id=oid):
                by_id.setdefault(r["order_item_id"], r)
    return list(by_id.values())


# --- ▼ SECTION 05-3: リピーター件数・返品セキュリティメモの一括取得（買い手キー単位） ▼ ---
# list_orders_with_calc()の中で行ごとにクエリを投げないよう、決済レポートの集計（settlement_summary）一括取得
# （SECTION 04-2b付近）と同じ考え方で、ユーザー全体を1クエリずつまとめて取得する。
def _load_buyer_history_counts(user_id: int) -> dict:
    conn = get_conn("a_orbit_buyer_history.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT buyer_key, COUNT(*) AS cnt
        FROM orbit_buyer_history
        WHERE user_id = %s AND buyer_key IS NOT NULL
        GROUP BY buyer_key
        """,
        (user_id,),
    )
    rows = cur.fetchall()
    conn.close()
    return {r["buyer_key"]: r["cnt"] for r in rows}


def _load_asin_sales(user_id: int) -> dict:
    """ASINごとの販売明細 {asin: {order_item_id: order_id}} を返す。買い手履歴と発注管理（orbit_orders）を
    order_item_id で重複排除して合算する（買い手履歴UPLOADで、まだ発注管理にある注文が両方に入ることがあるため）。
    orbit_orders は ASIN 列を持たないので、発送実績照会と同じく SKU→ASIN を解決して突き合わせる。"""
    sales = {}

    conn = get_conn("a_orbit_buyer_history.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT asin, order_item_id, order_id
        FROM orbit_buyer_history
        WHERE user_id = %s AND asin IS NOT NULL
        """,
        (user_id,),
    )
    for r in cur.fetchall():
        sales.setdefault(r["asin"], {})[r["order_item_id"]] = r["order_id"]
    conn.close()

    listed_items_map = _load_listed_items_asin_map(user_id)
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT sku, order_item_id, order_id FROM orbit_orders WHERE user_id = %s",
        (user_id,),
    )
    for r in cur.fetchall():
        asin = _resolve_asin(r["sku"], listed_items_map)
        if asin:
            sales.setdefault(asin, {})[r["order_item_id"]] = r["order_id"]
    conn.close()

    return sales


def _load_buyer_security_notes(user_id: int) -> dict:
    conn = get_conn("a_orbit_buyer_security_notes.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, buyer_key, note, created_at
        FROM orbit_buyer_security_notes
        WHERE user_id = %s
        ORDER BY created_at ASC
        """,
        (user_id,),
    )
    rows = cur.fetchall()
    conn.close()

    # 発注管理タブの「バイヤーメモ」セクションで本文＋日時を表示するため dict のリストで返す
    # （従来は本文文字列のみ。⚠要注意バッジ側も .note を参照するよう更新済み）。
    notes_by_key = {}
    for r in rows:
        notes_by_key.setdefault(r["buyer_key"], []).append(
            {"id": r["id"], "note": r["note"], "created_at": r["created_at"]}
        )
    return notes_by_key


# --- ▼ SECTION 05-1a2: ASIN単位の発送実績照会（発注管理・ASIN横の販売回数バッジから開く） ▼ ---
# 次回発送時のキャリア選択の参考にするための、同一ASINの過去実績一覧（キャリア別 確定重量・確定送料）。
# 出荷通知前は代行会社シートに送料が入らないため、出荷通知済み（shipped_completed=1）の注文のみ対象。
# DHL/FedexはDDP/DAPで shipping_type の値が分かれる（例: "DHL_DDP_関税発送人"）が、キャリア比較の
# 目的では区別不要なので "_" 区切りの先頭語（DHL/FedEx/EMS）に丸める。
# 料金改定が年に何度かあり古い実績は参考にならないため、新しい順に直近10件までに絞る。
# 次回仕入の参考に仕入先・仕入価格も出す。仕入は出荷より先に決まるので、仕入済(purchased=1)なら
# 出荷前の注文も含める（送料・重量は空欄）。出荷前の行は最新なので先頭に並べる。
ASIN_SHIPPING_HISTORY_LIMIT = 10


def _normalize_slash_date(value):
    """代行会社シートの日付（"2026/8/20" / "2026/08/21" 混在）を並べ替え・表示用に YYYY/MM/DD（0埋め）へそろえる。"""
    m = re.match(r"^\s*(\d{4})[/-](\d{1,2})[/-](\d{1,2})", value or "")
    if not m:
        return (value or "").strip() or None
    return f"{m.group(1)}/{int(m.group(2)):02d}/{int(m.group(3)):02d}"


def get_asin_shipping_history(user_id: int, asin: str) -> list:
    if not asin:
        return []

    listed_items_map = _load_listed_items_asin_map(user_id)
    rows = []
    for table, db_name in (
        ("orbit_orders", "a_orbit_orders.db"),
        ("orbit_procurement_history", "a_orbit_procurement_history.db"),
    ):
        conn = get_conn(db_name)
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT order_item_id, sku, agent_serial_no, shipping_type, agent_weight_recorded_date, shipped_completed,
                   agent_confirmed_weight, agent_shipping_fee_total,
                   supplier, supplier_shop_name, purchase_price
            FROM {table}
            WHERE user_id = %s AND (shipped_completed = 1 OR purchased = 1)
            """,
            (user_id,),
        )
        for r in cur.fetchall():
            if _resolve_asin(r["sku"], listed_items_map) != asin:
                continue
            carrier = (r["shipping_type"] or "").split("_")[0] or None
            rows.append({
                # N番クリックで発注管理/仕入管理の該当行へジャンプするため。アーカイブ済みは画面に行が無いので飛べない
                "order_item_id": r["order_item_id"],
                "archived": table == "orbit_procurement_history",
                "agent_serial_no": r["agent_serial_no"],
                "carrier": carrier,
                # 発送日＝代行会社が実際に出荷した日（一覧の「代行出荷日」）。notified_atは代行への通知CSV出力日時で別物
                "shipped_date": _normalize_slash_date(r["agent_weight_recorded_date"]),
                "agent_confirmed_weight": r["agent_confirmed_weight"],
                "agent_shipping_fee_total": r["agent_shipping_fee_total"],
                "shipped": r["shipped_completed"] == 1,
                "supplier": r["supplier"],
                "supplier_shop_name": r["supplier_shop_name"],
                "purchase_price": r["purchase_price"],
            })
        conn.close()

    # 出荷前を先頭に、その中と出荷済みはそれぞれ新しい順（出荷前はN番の大きい順）
    rows.sort(key=lambda r: (not r["shipped"], r["shipped_date"] or "", r["agent_serial_no"] or 0), reverse=True)
    return rows[:ASIN_SHIPPING_HISTORY_LIMIT]


# --- ▼ SECTION 05-1b: 買い手履歴タブの一覧表示（過去に買ったことがあるかどうかのチェック専用） ▼ ---
def list_buyer_history(user_id: int) -> list:
    conn = get_conn("a_orbit_buyer_history.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT order_item_id, order_id, agent_serial_no, purchase_date,
               buyer_name, recipient_name, ship_address_1, ship_city, ship_state,
               ship_postal_code, ship_country, sku, product_name, quantity_purchased,
               source, archived_at, created_at
        FROM orbit_buyer_history
        WHERE user_id = %s
        ORDER BY agent_serial_no ASC NULLS LAST, id DESC
        """,
        (user_id,),
    )
    rows = cur.fetchall()
    conn.close()
    return rows


# --- ▼ SECTION 05-1c: 買い手購入履歴のCSVバックアップ出力 ▼ ---
# 既存の買い手履歴UPLOAD（parse_order_report）でそのまま取り込み直せる形式で書き出す。
# ヘッダーはAmazon注文レポート形式（COLUMN_MAPのキー）にし、レポートに無いN番だけ末尾に
# "N-No"（値は "N123" 形式）で付ける。派生列（asin/buyer_key）は取込時に再計算されるため出さない。
# 取込は ON CONFLICT DO NOTHING のため「消えた行の復旧」用。既存行の上書き修復はされない。
_REPORT_HEADER_BY_DB_COL = {db_col: src_col for src_col, db_col in COLUMN_MAP.items()}


def export_buyer_history_csv(user_id: int) -> str:
    conn = get_conn("a_orbit_buyer_history.db")
    cur = conn.cursor()
    cur.execute(
        f"SELECT {', '.join(IMPORT_COLUMNS)}, agent_serial_no "
        "FROM orbit_buyer_history WHERE user_id = %s "
        "ORDER BY agent_serial_no ASC NULLS LAST, id ASC",
        (user_id,),
    )
    rows = cur.fetchall()
    conn.close()

    output = io.StringIO()
    output.write('﻿')  # UTF-8 BOM（Excelの文字化け対策。parse_order_report側で除去される）
    writer = csv.writer(output)
    writer.writerow([_REPORT_HEADER_BY_DB_COL[c] for c in IMPORT_COLUMNS] + ["N-No"])
    for r in rows:
        line = [r.get(c) for c in IMPORT_COLUMNS]
        serial = r.get("agent_serial_no")
        line.append(f"N{serial}" if serial not in (None, "") else "")
        writer.writerow(line)
    return output.getvalue()


def list_security_notes(user_id: int) -> list:
    conn = get_conn("a_orbit_buyer_security_notes.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, buyer_key, recipient_name, ship_address_1, ship_postal_code,
               order_id, order_item_id, note, created_at
        FROM orbit_buyer_security_notes
        WHERE user_id = %s
        ORDER BY created_at DESC
        """,
        (user_id,),
    )
    rows = cur.fetchall()
    conn.close()
    return rows


# --- ▼ SECTION 05-2: 販売額・手数料見積り結果の機体間受け渡し（ATLAS(AU)⇔ZSSS(CA/US)は別々のDBのため） ▼ ---
# AU注文の販売価格・手数料見積りはAUアカウントの認証情報を持つATLAS側でしか取得できない。
# 基本の注文データ自体は通常の注文レポートCSV取込で双方に入れられるので、ここではATLAS側だけで
# 取得できた項目（item_price・shipping_price・order_currency・fee_estimate_*）だけを受け渡す。
FEE_DATA_COLUMNS = [
    "order_item_id", "item_price", "shipping_price", "order_currency",
    "fee_estimate_amount", "fee_estimate_currency", "fee_estimate_fetched_at",
    "fee_estimate_gst_adjusted",  # 無い古いCSVは未補正として取り込み、取込後にAU分を×1.21する
]


def export_fee_data_csv(user_id: int) -> str:
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(f"""
        SELECT {", ".join(FEE_DATA_COLUMNS)}
        FROM orbit_orders
        WHERE user_id = %s AND (item_price IS NOT NULL OR fee_estimate_amount IS NOT NULL)
        ORDER BY id
    """, (user_id,))
    rows = cur.fetchall()
    conn.close()

    output = io.StringIO()
    output.write('﻿')  # UTF-8 BOM（無いとExcelがShift-JIS扱いして日本語が文字化けする）
    writer = csv.writer(output)
    writer.writerow(FEE_DATA_COLUMNS)
    for r in rows:
        writer.writerow([r.get(c) for c in FEE_DATA_COLUMNS])
    return output.getvalue()


def parse_fee_data_csv(text: str) -> list:
    if text.startswith("﻿"):
        text = text[1:]
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for raw in reader:
        if not raw.get("order_item_id"):
            continue
        row = {"order_item_id": raw["order_item_id"].strip()}
        for c in ("item_price", "shipping_price", "fee_estimate_amount"):
            value = raw.get(c)
            row[c] = float(value) if value not in (None, "") else None
        for c in ("order_currency", "fee_estimate_currency", "fee_estimate_fetched_at"):
            value = raw.get(c)
            row[c] = value.strip() if value else None
        adjusted = (raw.get("fee_estimate_gst_adjusted") or "").strip()
        row["fee_estimate_gst_adjusted"] = 1 if adjusted in ("1", "1.0") else None
        rows.append(row)
    return rows


# 反映件数だけだと「入れたのに反映されない」時に原因が追えないため、
# CSV件数・一致件数・一致しなかったID・取込後も手数料が空のまま残っている注文を返す。
def import_fee_data(user_id: int, rows: list) -> dict:
    result = {"csv_count": len(rows), "imported": 0, "unmatched_ids": [], "still_missing": []}

    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()
    updated = 0
    for row in rows:
        cur.execute(
            """
            UPDATE orbit_orders
            SET item_price = %s, shipping_price = %s, order_currency = %s,
                fee_estimate_amount = %s, fee_estimate_currency = %s, fee_estimate_fetched_at = %s,
                fee_estimate_gst_adjusted = %s, updated_at = %s
            WHERE user_id = %s AND order_item_id = %s
            """,
            (
                row.get("item_price"), row.get("shipping_price"), row.get("order_currency"),
                row.get("fee_estimate_amount"), row.get("fee_estimate_currency"), row.get("fee_estimate_fetched_at"),
                row.get("fee_estimate_gst_adjusted"), now, user_id, row["order_item_id"],
            ),
        )
        if cur.rowcount:
            updated += cur.rowcount
        else:
            result["unmatched_ids"].append(row["order_item_id"])

    conn.commit()
    # 補正前のATLASから来たAUの見積り（印なし）はここで×1.21にそろえる
    adjust_au_fee_estimates(user_id)

    cur.execute(
        """
        SELECT order_id, order_item_id, agent_serial_no
        FROM orbit_orders
        WHERE user_id = %s AND fee_estimate_amount IS NULL
        ORDER BY agent_serial_no NULLS LAST, id
        """,
        (user_id,),
    )
    missing_rows = cur.fetchall()
    conn.close()

    prefix_map = _load_order_id_prefix_map()
    country_map = _load_marketplace_country_map()
    for r in missing_rows:
        marketplace_id = _resolve_row_marketplace_id(r.get("order_id"), prefix_map)
        result["still_missing"].append({
            "order_id": r.get("order_id"),
            "order_item_id": r.get("order_item_id"),
            "agent_serial_no": r.get("agent_serial_no"),
            "country": country_map.get(marketplace_id) if marketplace_id else None,
        })

    result["imported"] = updated
    return result


# --- ▼ SECTION 06: JAN・仕入価格の手入力更新 ▼ ---
MANUAL_FIELDS = [
    "jan_code", "purchase_price", "invoice_price_override_jpy",
    "request_date", "shipping_type", "tracking_number", "remarks", "remarks_2", "remarks_3",
    "supplier", "supplier_order_number", "supplier_shop_name", "procurement_date", "arrival_date",
    "procurement_credit_card",
    "shipped_completed",
    "invoice_saved", "points", "purchased",
    "seller_memo", "seller_memo_flag",
    "trouble_flag", "trouble_memo",
    "manual_length_cm", "manual_width_cm", "manual_height_cm", "manual_weight_kg",
    "product_name_override", "recipient_name_override",
    "ship_address_1_override", "ship_address_2_override", "ship_address_3_override",
    "buyer_phone_number_override", "buyer_phone_extension_override", "ship_state_override",
]

NUMERIC_MANUAL_FIELDS = {
    "purchase_price", "points", "invoice_price_override_jpy",
    "manual_length_cm", "manual_width_cm", "manual_height_cm", "manual_weight_kg",
}

# 備考は 1/2/3 に分割入力。ZSSS_RAW へは空でないものだけ半角スペースで連結して1列(remarks)にする。
REMARKS_FIELDS = ["remarks", "remarks_2", "remarks_3"]


def _combine_remarks(row) -> str:
    # 備考3は手入力が無ければ (発送先, 販売マーケット) から自動導出した税登録番号を使う
    # （_apply_dispatch_checks が remarks_3_effective をセット済み。未通過の行は素の remarks_3）。
    def _val(f):
        if f == "remarks_3":
            return row.get("remarks_3_effective", row.get("remarks_3"))
        return row.get(f)

    parts = [str(_val(f)).strip() for f in REMARKS_FIELDS if _val(f) not in (None, "")]
    return " ".join(p for p in parts if p)


def update_manual_fields(user_id: int, order_item_id: str, fields: dict):
    allowed = {k: v for k, v in fields.items() if k in MANUAL_FIELDS}
    if not allowed:
        return

    # 依頼日(発注管理)は「仕入れした時点で代行会社へ依頼する」運用のため、仕入日(仕入れ管理)を
    # 入力した時点でそのまま反映する（JANと同じく仕入れ管理側が発生源で、発注管理側は読取専用）。
    if "procurement_date" in allowed:
        allowed["request_date"] = allowed["procurement_date"]

    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()

    set_parts = [f"{k} = %s" for k in allowed]
    values = list(allowed.values())

    # JANを手入力・手修正したら「履歴由来」の印を外す（次回取込ではこの値が最新の履歴になる）。
    if "jan_code" in allowed:
        set_parts.append("jan_from_history = FALSE")

    set_clause = ", ".join(set_parts)
    values += [now, user_id, order_item_id]

    cur.execute(
        f"""
        UPDATE orbit_orders
        SET {set_clause}, updated_at = %s
        WHERE user_id = %s AND order_item_id = %s
        """,
        values,
    )

    conn.commit()
    conn.close()


# --- ▼ SECTION 06-0a: 発注管理タブのフラグ現在値の読取（0→1遷移の判定用） ▼ ---
def order_flag_is_set(user_id: int, order_item_id: str, column: str) -> bool:
    # column は MANUAL_FIELDS でホワイトリストしてから f-string に埋める（SQLi防止）
    if column not in MANUAL_FIELDS:
        return False
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        f"SELECT {column} AS v FROM orbit_orders "
        f"WHERE user_id = %s AND order_item_id = %s LIMIT 1",
        (user_id, order_item_id),
    )
    row = cur.fetchone()
    conn.close()
    return bool(row and row["v"])


# --- ▼ SECTION 06-0b: 「仕入済」チェック時の再出品 ▼ ---
# 発注管理タブで purchased を 0→1 にした時だけ routes 側から呼ばれる。
# 「最新取得」ボタンと同じ経路（update_home_pricing → update_region_pricing →
# put_listings_item）で、売れて在庫0のまま寝ている出品を復活させる。
# JP が出品者0件／価格取得不可なら update_home_pricing 側が home_price を NULL 化＋
# INACTIVE にするため、その場合は再出品されない（売り越しに対する二重の安全弁）。
def relist_after_purchase(user_id: int, order_item_id: str) -> dict:
    # --- 対象注文行から sku を引く ---
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT sku FROM orbit_orders WHERE user_id = %s AND order_item_id = %s LIMIT 1",
        (user_id, order_item_id),
    )
    row = cur.fetchone()
    conn.close()
    if not row or not row["sku"]:
        return {"status": "skip", "reason": "no_sku"}

    sku = row["sku"]

    # --- sku → (asin, 販売先 country_code) を listed_items から特定 ---
    #     region_marketplace_id 経由で marketplaces の country_code を引く。
    conn = get_conn("listed_items")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT li.asin AS asin, m.country_code AS country_code, li.override_quantity AS override_quantity
        FROM listed_items li
        JOIN marketplaces m
          ON m.user_id = li.user_id
         AND m.marketplace_id = li.region_marketplace_id
        WHERE li.user_id = %s AND li.sku = %s AND li.asin IS NOT NULL
        LIMIT 1
        """,
        (user_id, sku),
    )
    target = cur.fetchone()
    conn.close()
    if not target:
        return {"status": "skip", "reason": "not_in_listed_items", "sku": sku}

    asin = target["asin"]
    country_code = target["country_code"]

    # --- 出品数ON（手動で在庫数を管理）の商品は、仕入済でも何もしない ---
    #     在庫数は本人が ALL-Listing で入れ直す運用。ここで数量を送ると残数を上書きしてしまう。
    if target["override_quantity"] is not None:
        return {"status": "skip", "reason": "quantity_manual", "asin": asin, "country_code": country_code}

    # 循環importを避けるため関数内import（背景ループと同じ扱い）
    from amazon.routes.routes_pricing_v2 import update_home_pricing, update_region_pricing

    update_home_pricing(user_id=user_id, asin=asin, country_code=country_code)
    price_result = update_region_pricing(
        user_id=user_id, asin=asin, country_code=country_code
    )

    return {
        "status": "ok",
        "asin": asin,
        "country_code": country_code,
        "price_result": price_result,
    }


# --- ▼ SECTION 06-1: 注文の削除（行ごと／全件リセット） ▼ ---
def delete_order(user_id: int, order_item_id: str) -> int:
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        "DELETE FROM orbit_orders WHERE user_id = %s AND order_item_id = %s",
        (user_id, order_item_id),
    )
    deleted = cur.rowcount
    conn.commit()
    conn.close()
    return deleted


def delete_all_orders(user_id: int) -> int:
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute("DELETE FROM orbit_orders WHERE user_id = %s", (user_id,))
    deleted = cur.rowcount
    conn.commit()
    conn.close()
    return deleted


# --- ▼ SECTION 06-2: クレジットカードマスタ（仕入れ利用カードの選択肢＋締め日/支払日） ▼ ---
# 発注管理「仕入れ情報 → 利用クレカ」のプルダウン候補。支払月ごとの集計は adapters/orbit_card_payments.py で、
# 締め日・支払日は「月末」「翌月27日」等のフリーテキストのまま保持し、集計時に読み取る。
def list_credit_cards(user_id: int) -> list:
    conn = get_conn("a_orbit_credit_cards.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT id, card_name, closing_day, payment_day, sort_order "
        "FROM orbit_credit_cards WHERE user_id = %s "
        "ORDER BY sort_order ASC, id ASC",
        (user_id,),
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def add_credit_card(user_id: int, card_name: str, closing_day: str, payment_day: str) -> int:
    now = datetime.utcnow().isoformat()
    conn = get_conn("a_orbit_credit_cards.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT COALESCE(MAX(sort_order), 0) + 1 AS next_order "
        "FROM orbit_credit_cards WHERE user_id = %s",
        (user_id,),
    )
    next_order = cur.fetchone()["next_order"]
    cur.execute(
        "INSERT INTO orbit_credit_cards "
        "(user_id, card_name, closing_day, payment_day, sort_order, created_at, updated_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (user_id, card_name, closing_day or None, payment_day or None, next_order, now, now),
    )
    new_id = cur.fetchone()["id"]
    conn.commit()
    conn.close()
    return new_id


def update_credit_card(user_id: int, card_id: int, card_name: str, closing_day: str, payment_day: str) -> int:
    now = datetime.utcnow().isoformat()
    conn = get_conn("a_orbit_credit_cards.db")
    cur = conn.cursor()
    cur.execute(
        "UPDATE orbit_credit_cards "
        "SET card_name = %s, closing_day = %s, payment_day = %s, updated_at = %s "
        "WHERE user_id = %s AND id = %s",
        (card_name, closing_day or None, payment_day or None, now, user_id, card_id),
    )
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


def delete_credit_card(user_id: int, card_id: int) -> int:
    conn = get_conn("a_orbit_credit_cards.db")
    cur = conn.cursor()
    cur.execute(
        "DELETE FROM orbit_credit_cards WHERE user_id = %s AND id = %s",
        (user_id, card_id),
    )
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


# --- ▼ SECTION 06-1a2: 休日設定（日本の祝日 ＋ 発送代行会社の長期休業） ▼ ---
# 到着予定日・出荷期日が休業日（土日祝＋長期休業）に当たるかをフロントで色付け判定するためのデータ源。
# jp_holidays は内閣府CSVをバックグラウンド（holiday_loop）が日次で最新化する国データ（全ユーザー共通）。
# orbit_agent_closures は夏季休暇・年末年始などを画面から手動登録するユーザー別データ。
_DATE_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _norm_iso_date(s: str) -> str:
    """'YYYY/M/D' / 'YYYY-M-D' → 'YYYY-MM-DD'。不正なら空文字。"""
    s = (s or "").strip().replace("/", "-")
    parts = s.split("-")
    if len(parts) != 3:
        return ""
    try:
        y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
        return datetime(y, m, d).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def list_jp_holidays(from_date: str | None = None) -> list:
    """jp_holidays を [{date, name}] で返す。from_date（YYYY-MM-DD）以降に絞れる。"""
    conn = get_conn("a_jp_holidays.db")
    cur = conn.cursor()
    if from_date and _DATE_ISO_RE.match(from_date):
        cur.execute(
            "SELECT holiday_date, name FROM jp_holidays "
            "WHERE holiday_date >= %s ORDER BY holiday_date ASC",
            (from_date,),
        )
    else:
        cur.execute(
            "SELECT holiday_date, name FROM jp_holidays ORDER BY holiday_date ASC"
        )
    rows = [{"date": r["holiday_date"], "name": r["name"]} for r in cur.fetchall()]
    conn.close()
    return rows


def list_agent_closures(user_id: int) -> list:
    conn = get_conn("a_orbit_agent_closures.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT id, start_date, end_date, label FROM orbit_agent_closures "
        "WHERE user_id = %s ORDER BY start_date ASC, id ASC",
        (user_id,),
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def add_agent_closure(user_id: int, start_date: str, end_date: str, label: str) -> int:
    start_iso = _norm_iso_date(start_date)
    end_iso = _norm_iso_date(end_date) or start_iso
    if not start_iso:
        raise ValueError("開始日が不正です（YYYY-MM-DD）")
    if not end_iso:
        raise ValueError("終了日が不正です（YYYY-MM-DD）")
    if end_iso < start_iso:
        start_iso, end_iso = end_iso, start_iso  # 逆順で入れられても許容

    now = datetime.utcnow().isoformat()
    conn = get_conn("a_orbit_agent_closures.db")
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO orbit_agent_closures "
        "(user_id, start_date, end_date, label, created_at) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (user_id, start_iso, end_iso, (label or "").strip() or None, now),
    )
    new_id = cur.fetchone()["id"]
    conn.commit()
    conn.close()
    return new_id


def delete_agent_closure(user_id: int, closure_id: int) -> int:
    conn = get_conn("a_orbit_agent_closures.db")
    cur = conn.cursor()
    cur.execute(
        "DELETE FROM orbit_agent_closures WHERE user_id = %s AND id = %s",
        (user_id, closure_id),
    )
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


# --- ▼ SECTION 06-1b: アーカイブ候補の検出・実行（決済確定＋出荷完了の注文をFBMバイヤー履歴へ移動） ▼ ---
# 「決済確定」は決済レポート（orbit_settlement_items）に注文の入金（Order）があるかどうかで判定する。時間ベースの自動実行はせず、
# 半自動（候補を確認してからボタンで実行）にする：セラーセントラルの決済レポートをいつ・どの期間分
# 取り込むかで、事実上のアーカイブ対象期間をユーザー側でコントロールできるようにするため。
def list_archive_candidates(user_id: int) -> list:
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT order_item_id, order_id, sku, product_name, recipient_name, purchase_date
        FROM orbit_orders
        WHERE user_id = %s AND shipped_completed = 1
        """,
        (user_id,),
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()

    settled_order_ids = get_settled_order_ids(user_id)
    return [r for r in rows if r.get("order_id") in settled_order_ids]


# アーカイブは注文明細の「移動」であって削除ではない。ただしorbit_buyer_historyが持つのは
# Amazon注文レポートの生データ（IMPORT_COLUMNS）＋N番（agent_serial_no）だけ＝過去の購入価格・
# 送料・利益等ZSSS側の計算結果は引き継がない（「この住所は過去に買ったことがあるか」だけを
# チェックするための台帳のため）。仕入額・トラッキング番号・代行会社とのやり取り等の全データは
# 別途orbit_procurement_historyへ全列そのまま退避する（領収書発行・経理・返品対応時の参照用）。
_BUYER_HISTORY_ARCHIVE_COLUMNS = IMPORT_COLUMNS + ["agent_serial_no"]
_PROCUREMENT_HISTORY_COLUMNS = [c for c in ORBIT_ORDERS_COLUMNS if c != "id"]


def archive_orders(user_id: int, order_item_ids: list) -> int:
    if not order_item_ids:
        return 0

    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cols_sql = ", ".join(["order_item_id"] + [c for c in _PROCUREMENT_HISTORY_COLUMNS if c != "order_item_id"])
    cur.execute(
        f"SELECT {cols_sql} FROM orbit_orders "
        "WHERE user_id = %s AND order_item_id = ANY(%s) AND shipped_completed = 1",
        (user_id, order_item_ids),
    )
    rows = [dict(r) for r in cur.fetchall()]
    if not rows:
        conn.close()
        return 0

    # list_archive_candidates と同じ「決済確定」条件を実行時にも再チェックする。候補確認〜実行の
    # 間に状態が変わった行（出荷完了を取り消した等）を、確認時点の古いリストのまま流し込まないため。
    settled_order_ids = get_settled_order_ids(user_id)
    rows = [r for r in rows if r.get("order_id") in settled_order_ids]
    if not rows:
        conn.close()
        return 0

    now = datetime.utcnow().isoformat()
    listed_items_map = _load_listed_items_asin_map(user_id)

    buyer_history_insert_cols = ["user_id"] + _BUYER_HISTORY_ARCHIVE_COLUMNS + ["asin", "buyer_key", "source", "archived_at", "created_at"]
    buyer_history_col_list = ", ".join(buyer_history_insert_cols)
    buyer_history_placeholders = ", ".join(["%s"] * len(buyer_history_insert_cols))
    buyer_history_sql = f"""
        INSERT INTO orbit_buyer_history ({buyer_history_col_list})
        VALUES ({buyer_history_placeholders})
        ON CONFLICT (user_id, order_item_id) DO NOTHING
    """

    procurement_insert_cols = _PROCUREMENT_HISTORY_COLUMNS + ["archived_at"]
    procurement_col_list = ", ".join(procurement_insert_cols)
    procurement_placeholders = ", ".join(["%s"] * len(procurement_insert_cols))
    procurement_sql = f"""
        INSERT INTO orbit_procurement_history ({procurement_col_list})
        VALUES ({procurement_placeholders})
        ON CONFLICT (user_id, order_item_id) DO NOTHING
    """

    for row in rows:
        buyer_key = _normalize_buyer_key(row.get("ship_postal_code"), row.get("ship_address_1"))
        asin = _resolve_asin(row.get("sku"), listed_items_map)
        buyer_history_values = [user_id] + [row.get(c) for c in _BUYER_HISTORY_ARCHIVE_COLUMNS] + [asin, buyer_key, "archived", now, now]
        cur.execute(buyer_history_sql, buyer_history_values)

        procurement_values = [row.get(c) for c in _PROCUREMENT_HISTORY_COLUMNS] + [now]
        cur.execute(procurement_sql, procurement_values)

    archived_ids = [r["order_item_id"] for r in rows]
    cur.execute(
        "DELETE FROM orbit_orders WHERE user_id = %s AND order_item_id = ANY(%s)",
        (user_id, archived_ids),
    )
    archived = cur.rowcount

    conn.commit()
    conn.close()

    return archived


# --- ▼ SECTION 06-1c: 返品・セキュリティメモの追加（買い手＝住所単位） ▼ ---
# 注文明細（order_item_id）がorbit_orders・orbit_buyer_historyのどちらにあっても追記できる
# （アーカイブ後、何ヶ月経ってから返品が来ても記録できるようにするため）。
def add_security_note(user_id: int, order_item_id: str, note: str) -> bool:
    note = (note or "").strip()
    if not order_item_id or not note:
        return False

    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT order_id, recipient_name, ship_address_1, ship_postal_code "
        "FROM orbit_orders WHERE user_id = %s AND order_item_id = %s",
        (user_id, order_item_id),
    )
    source_row = cur.fetchone()
    conn.close()

    if not source_row:
        conn = get_conn("a_orbit_buyer_history.db")
        cur = conn.cursor()
        cur.execute(
            "SELECT order_id, recipient_name, ship_address_1, ship_postal_code "
            "FROM orbit_buyer_history WHERE user_id = %s AND order_item_id = %s",
            (user_id, order_item_id),
        )
        source_row = cur.fetchone()
        conn.close()

    if not source_row:
        return False

    buyer_key = _normalize_buyer_key(source_row.get("ship_postal_code"), source_row.get("ship_address_1"))
    if not buyer_key:
        return False

    now = datetime.utcnow().isoformat()
    conn = get_conn("a_orbit_buyer_security_notes.db")
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO orbit_buyer_security_notes
            (user_id, buyer_key, recipient_name, ship_address_1, ship_postal_code,
             order_id, order_item_id, note, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            user_id, buyer_key, source_row.get("recipient_name"), source_row.get("ship_address_1"),
            source_row.get("ship_postal_code"), source_row.get("order_id"), order_item_id,
            note, now,
        ),
    )
    conn.commit()
    conn.close()
    return True


# --- ▼ SECTION 06-1d: 返品・セキュリティメモの編集（誤字修正用。本文のみ書き換え） ▼ ---
def update_security_note(user_id: int, note_id: int, note: str) -> bool:
    note = (note or "").strip()
    if not note_id or not note:
        return False

    conn = get_conn("a_orbit_buyer_security_notes.db")
    cur = conn.cursor()
    cur.execute(
        "UPDATE orbit_buyer_security_notes SET note = %s WHERE id = %s AND user_id = %s",
        (note, note_id, user_id),
    )
    updated = cur.rowcount > 0
    conn.commit()
    conn.close()
    return updated


# --- ▼ SECTION 06-1d-2: 返品・セキュリティメモの削除（入力ミスの取り消し用。1件ずつ） ▼ ---
def delete_security_note(user_id: int, note_id: int) -> bool:
    if not note_id:
        return False

    conn = get_conn("a_orbit_buyer_security_notes.db")
    cur = conn.cursor()
    cur.execute(
        "DELETE FROM orbit_buyer_security_notes WHERE id = %s AND user_id = %s",
        (note_id, user_id),
    )
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


# --- ▼ SECTION 06-1e: 返品・セキュリティメモの取込（旧スプレッドシート「返品・セキュリティ」タブ） ▼ ---
# 旧シートの Buyer Name / Address 列は数式の残骸（数字だけ）で住所が入っていないため、order-id から
# 発注管理(orbit_orders)・バイヤー履歴(orbit_buyer_history)の注文を探して買い手（住所）を特定する。
# どちらにも無い order-id は buyer_key が作れないので取り込まず、件数と order-id を返す
# （バイヤー履歴を取り込んだ後にもう一度実行すれば拾える）。
# 同じ order-id・同じ本文のメモが既にあれば入れない＝何度実行しても二重にならない。
# 列は見出し行の文字ではなく位置で読む（返品理由・メモ・区分などの列に見出しが無いため）。
_SECURITY_SHEET_COLS = {
    "order_id": 8,         # I列
    "item_name": 14,       # O列 品名
    "request_date": 15,    # P列 返品依頼日（例: 20-Jan-2025）
    "ship_date": 16,       # Q列 出荷日（例: 2023/06/27）
    "reason": 18,          # S列 情報①（返品理由）
    "memo": 19,            # T列 自分のメモ
    "category": 20,        # U列 悪質 / クレーマー 等
    "return_status": 21,   # V列 返送状況
    "refund": 23,          # X列 返金処理
}
_ORDER_ID_PATTERN = re.compile(r"^\d{3}-\d{7}-\d{7}$")
_SHEET_YEAR_PATTERN = re.compile(r"^(\d{4})年$")


def _parse_security_sheet_date(value: str):
    for fmt in ("%d-%b-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _security_sheet_note(cells: dict) -> str:
    parts = []
    if cells["reason"]:
        parts.append(f"理由: {cells['reason']}")
    if cells["memo"]:
        parts.append(f"メモ: {cells['memo']}")
    if cells["return_status"]:
        parts.append(f"返送: {cells['return_status']}")
    if cells["refund"]:
        parts.append(f"返金: {cells['refund']}")
    if cells["item_name"]:
        parts.append(f"品名: {cells['item_name']}")
    body = " / ".join(parts) if parts else "返品"
    category = f"【{cells['category']}】" if cells["category"] else ""
    return f"[旧シート] {category}{body}"


def import_security_notes_sheet(user_id: int, spreadsheet_url: str, sheet_name: str) -> dict:
    spreadsheet_id = _extract_spreadsheet_id(spreadsheet_url or "")
    if not spreadsheet_id or not (sheet_name or "").strip():
        raise ValueError("スプレッドシートのURLとタブ名を入力してください")
    quoted = "'" + sheet_name.strip().replace("'", "''") + "'"
    rows = fetch_sheet_range(user_id, spreadsheet_id, f"{quoted}!A1:Z")

    entries = []
    year = None
    for row in rows:
        def cell(idx):
            return str(row[idx]).strip() if idx < len(row) else ""

        # A列の「2020年」などの年区切り。日付の無い古い行の登録日時に使う
        m = _SHEET_YEAR_PATTERN.match(cell(0))
        if m:
            year = int(m.group(1))

        order_id = cell(_SECURITY_SHEET_COLS["order_id"])
        if not _ORDER_ID_PATTERN.match(order_id):
            continue
        cells = {k: cell(i) for k, i in _SECURITY_SHEET_COLS.items()}
        dated = (_parse_security_sheet_date(cells["request_date"])
                 or _parse_security_sheet_date(cells["ship_date"])
                 or (datetime(year, 1, 1) if year else None))
        entries.append({
            "order_id": order_id,
            "note": _security_sheet_note(cells),
            "created_at": (dated or datetime.utcnow()).isoformat(),
        })

    if not entries:
        raise ValueError("I列に order-id がある行が見つかりません。タブ名を確認してください")

    # order-id → 買い手（同じ注文に複数明細があれば order_item_id の小さい方）。発注管理を優先
    order_ids = list({e["order_id"] for e in entries})
    buyers = {}
    for table, db_name in (("orbit_orders", "a_orbit_orders.db"), ("orbit_buyer_history", "a_orbit_buyer_history.db")):
        conn = get_conn(db_name)
        try:
            cur = conn.cursor()
            cur.execute(
                f"SELECT order_id, order_item_id, recipient_name, ship_address_1, ship_postal_code "
                f"FROM {table} WHERE user_id = %s AND order_id = ANY(%s) ORDER BY order_item_id",
                (user_id, order_ids),
            )
            for r in cur.fetchall():
                if r["order_id"] in buyers:
                    continue
                buyer_key = _normalize_buyer_key(r["ship_postal_code"], r["ship_address_1"])
                if buyer_key:
                    buyers[r["order_id"]] = dict(r, buyer_key=buyer_key)
        finally:
            conn.close()

    conn = get_conn("a_orbit_buyer_security_notes.db")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT order_id, note FROM orbit_buyer_security_notes WHERE user_id = %s AND order_id = ANY(%s)",
            (user_id, order_ids),
        )
        existing = {(r["order_id"], r["note"]) for r in cur.fetchall()}

        imported = 0
        duplicated = 0
        unmatched = []
        for e in entries:
            buyer = buyers.get(e["order_id"])
            if not buyer:
                if e["order_id"] not in unmatched:
                    unmatched.append(e["order_id"])
                continue
            if (e["order_id"], e["note"]) in existing:
                duplicated += 1
                continue
            cur.execute(
                """
                INSERT INTO orbit_buyer_security_notes
                    (user_id, buyer_key, recipient_name, ship_address_1, ship_postal_code,
                     order_id, order_item_id, note, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    user_id, buyer["buyer_key"], buyer["recipient_name"], buyer["ship_address_1"],
                    buyer["ship_postal_code"], e["order_id"], buyer["order_item_id"], e["note"], e["created_at"],
                ),
            )
            existing.add((e["order_id"], e["note"]))
            imported += 1
        conn.commit()
    finally:
        conn.close()

    return {
        "rows": len(entries),
        "imported": imported,
        "duplicated": duplicated,
        "unmatched": unmatched,
    }


# --- ▼ SECTION 06-2: 代行会社連番（Nから始まる連番）の設定 ▼ ---
# 指定した1行の N番(agent_serial_no) だけを設定する。他の行には一切触らない。
# （かつては「編集行から末尾まで画面順で連番を振り直す」挙動だったが、既に正しく採番済みの
#   行まで巻き込んで全書き換えする事故が起きたため廃止。番号の間違いは1行ずつ直す運用とし、
#   その結果 N番が重複したら画面で赤字警告＋他操作をブロックして気づけるようにしている。
#   未採番(NULL)の行の一括採番は assign_missing_agent_serial_no を使う＝既存は不変。）
def set_agent_serial_no(user_id: int, order_item_id: str, value: int) -> int:
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()
    cur.execute(
        "UPDATE orbit_orders SET agent_serial_no = %s, updated_at = %s "
        "WHERE user_id = %s AND order_item_id = %s",
        (int(value), now, user_id, order_item_id),
    )
    updated = cur.rowcount
    conn.commit()
    conn.close()
    return updated


# N番の重複有無（同じ user_id 内で同一 agent_serial_no が2件以上）。
# 重複がある間は N番で行を突き合わせる処理（シート書出/取込・CSV出力・アーカイブ等）が
# 壊れるため、routes 側でこれを見て実行をブロックする。
def has_duplicate_agent_serial_no(user_id: int) -> bool:
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT 1
        FROM orbit_orders
        WHERE user_id = %s AND agent_serial_no IS NOT NULL
        GROUP BY agent_serial_no
        HAVING COUNT(*) > 1
        LIMIT 1
        """,
        (user_id,),
    )
    row = cur.fetchone()
    conn.close()
    return row is not None


# N番が空の行だけを対象に、取込順（id昇順＝CSVの行そのままの並び）で、
# 既存の最大N番の続きから連番を振る。採番済みの行は一切触らない。
# （受注一覧タブの「未採番を採番」ボタン用。開始番号を任意指定したい場合や
#   欠番の詰め直しは従来どおり set_agent_serial_no を使う。）
def assign_missing_agent_serial_no(user_id: int) -> int:
    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()

    cur.execute(
        "SELECT COALESCE(MAX(agent_serial_no), 0) AS max_serial FROM orbit_orders WHERE user_id = %s",
        (user_id,),
    )
    serial = int(cur.fetchone()["max_serial"])

    cur.execute(
        """
        SELECT order_item_id
        FROM orbit_orders
        WHERE user_id = %s AND agent_serial_no IS NULL
        ORDER BY id ASC
        """,
        (user_id,),
    )
    pending_ids = [r["order_item_id"] for r in cur.fetchall()]

    now = datetime.utcnow().isoformat()
    updated = 0
    for oid in pending_ids:
        serial += 1
        cur.execute(
            "UPDATE orbit_orders SET agent_serial_no = %s, updated_at = %s WHERE user_id = %s AND order_item_id = %s",
            (serial, now, user_id, oid),
        )
        updated += 1

    conn.commit()
    conn.close()
    return updated


# --- ▼ SECTION 07: 発送代行への通知用CSV出力 ▼ ---
def export_notify_csv(user_id: int, order_item_ids=None) -> str:
    rows = list_orders_with_calc(user_id)

    if order_item_ids:
        wanted = set(order_item_ids)
        rows = [r for r in rows if r["order_item_id"] in wanted]

    output = io.StringIO()
    output.write('﻿')  # UTF-8 BOM（無いとExcelがShift-JIS扱いして日本語が文字化けする）
    writer = csv.writer(output)
    writer.writerow(EXPORT_COLUMNS)

    # 電話番号(国番号除去)・州(正式表記)は自動補正、商品名・宛名・住所1〜3は手修正(*_override)された
    # 値があればそちらを優先。いずれも代行会社シート側の制約のため、貼り付け用CSVにも反映する。
    export_value_overrides = {
        "predicted_shipping_fee": "predicted_shipping_fee_unit",  # CSVは従来どおり1個分
        "buyer_phone_number": "buyer_phone_number_effective",
        "ship_state": "ship_state_effective",
        "product_name": "product_name_effective",
        "recipient_name": "recipient_name_effective",
        "ship_address_1": "ship_address_1_effective",
        "ship_address_2": "ship_address_2_effective",
        "ship_address_3": "ship_address_3_effective",
    }

    # JANコード・電話番号・order-item-idなど桁数の多い/先頭0ありの数字文字列は、Excelが数値と誤認識すると
    # 指数表記(1.23E+12)になったり先頭0が消えたりする。="123"形式にして文字列として固定する。
    for r in rows:
        row_values = []
        for c in EXPORT_COLUMNS:
            value = r.get(export_value_overrides.get(c, c))
            text = "" if value is None else str(value)
            if c in NUMERIC_TEXT_EXPORT_COLUMNS and text.isdigit():
                text = f'="{text}"'
            row_values.append(text)
        writer.writerow(row_values)

    ids = [r["order_item_id"] for r in rows]
    if ids:
        conn = get_conn("a_orbit_orders.db")
        cur = conn.cursor()
        now = datetime.utcnow().isoformat()
        cur.execute(
            "UPDATE orbit_orders SET notified_at = %s WHERE user_id = %s AND order_item_id = ANY(%s)",
            (now, user_id, ids),
        )
        conn.commit()
        conn.close()

    return output.getvalue()


# --- ▼ SECTION 07-2: 管理シート（書き出し先タブ）への書き出し ▼ ---
# 手動CSVコピペの置き換え。ORBITが持っている項目を EXPORT_COLUMNS の並びで、利用者が設定した
# スプレッドシート／タブへ書く（URL・タブ名とも必須。タブは事前に作成しておく前提）。
# 書き出し先タブ → 利用者の本番タブへはシート内の数式で転記する運用。
#
# 【N番 upsert 方式】以前は「毎回全消し＋全貼り直し」だったが、出荷通知が終わるまでは
# 仕入れ内容・代行会社への連絡内容が頻繁に変わるため、その都度反映しつつ、通知済みの行は
# 確定として固定したい。そこで：
#   1. ZSSS_RAW のA列(N番)を読み、N番→行番号 の対応表を作る
#   2. 書き出し対象 = shipped_completed=0（出荷通知まだ）かつ N番あり の注文
#      - 同じN番の行があれば その行の A〜(最終列) だけ全項目上書き
#      - なければ 既存データの最終行の下に追加
#   3. shipped_completed=1（出荷通知済み）はどの書き込み範囲にも入れない → 既存行は凍結
#      （通知解除で 0 に戻れば次回また上書き対象になる）
#   4. N番なし（採番ミス）はスキップ。ORBITから消えた／アーカイブ済みのN番の行は放置。
# ※ export_notify_csv と違い notified_at は更新しない（CSV出力＝送信済みの目印を壊さないため）。
_RAW_VALUE_OVERRIDES = {
    "predicted_shipping_fee": "predicted_shipping_fee_unit",  # シートは従来どおり1個分（画面の×数量は出さない）
    "buyer_phone_number": "buyer_phone_number_effective",
    "ship_state": "ship_state_effective",
    "product_name": "product_name_effective",
    "recipient_name": "recipient_name_effective",
    "ship_address_1": "ship_address_1_effective",
    "ship_address_2": "ship_address_2_effective",
    "ship_address_3": "ship_address_3_effective",
}


# ZSSS_RAW に出す数値は「本物の数値」で書き込む（文字列にすると代行会社シート側で
# 書式(0"kg" 等)が効かず、SUM等の計算もできなくなるため）。丸め方は利用者指定：
#   ・円の列        → 整数（切り上げ）        例) 17074
#   ・サイズ/現地通貨等 → 小数第2位（切り上げ）  例) 10.05, 11.5（"11.50"表示はシートの書式で）
# 「切り上げ」は正の値を上へ。負の利益(profit_jpy 等)は +∞方向＝ゼロ方向へ丸まるが許容。
# ※ JAN・追跡番号・電話番号など（NUMERIC_TEXT_EXPORT_COLUMNS）は数値化しない（指数表記・
#   先頭0落ち防止）。これらは元々DB上TEXTなのでここには来ないが、保険としてガードする。
_RAW_JPY_INT_KEYS = frozenset({
    "invoice_price_jpy", "predicted_shipping_fee",
    "net_proceeds_used_jpy", "sale_price_used_jpy",
    "profit_jpy", "shipping_cost_used", "purchase_price",
})
_RAW_CEIL_EPS = 1e-6  # 10.05 が浮動小数誤差で 10.06 に繰り上がるのを防ぐ吸収幅


def _raw_number(value, col):
    """float/Decimal を丸めて数値(int/float)で返す。NaN は空文字。"""
    try:
        x = float(value)
    except (TypeError, ValueError):
        return str(value)
    if x != x:  # NaN
        return ""
    if col in _RAW_JPY_INT_KEYS:
        return math.ceil(x - _RAW_CEIL_EPS)
    return math.ceil(x * 100 - _RAW_CEIL_EPS) / 100


def _raw_cell(r, col):
    """1セルぶんの値。数値は数値型、フラグは真偽型、それ以外は文字列で返す。"""
    # remarks は 備考1/2/3 の連結値を出す（発注管理タブでは分割入力、ZSSS_RAW では1列）。
    if col == "remarks":
        return _combine_remarks(r)
    # N番はDB上は数字のみ保持だが、代行会社シート/マスターシートの慣習は "N5187" の接頭辞付き
    # （数値誤認防止のテキストキー）。ZSSS_RAW へ吐き出すときに "N" を付ける。未採番は空のまま。
    if col == "agent_serial_no":
        value = r.get("agent_serial_no")
        return "" if value in (None, "") else f"N{value}"
    value = r.get(_RAW_VALUE_OVERRIDES.get(col, col))
    if value is None or value == [] or value == {}:
        return ""
    if col in NUMERIC_TEXT_EXPORT_COLUMNS:
        return str(value)  # 桁数の多い数字の羅列は文字列のまま
    if isinstance(value, bool):          # bool は int のサブクラスなので先に判定
        return value
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float, Decimal)):
        # 代行会社向け丸め値(agent_shipping_weight_kg / agent_*_cm)等は int で来るので int も数値扱い
        return _raw_number(value, col)
    return str(value)


def _raw_sheet_row(r, columns) -> list:
    """注文1件を columns の並びで1行ぶんの文字列リストにする（Noneは空文字）。"""
    return [_raw_cell(r, c) for c in columns]


def _a1_col(n: int) -> str:
    """1始まりの列番号をA1記法の列名に（1→A, 26→Z, 27→AA, 57→BE）。"""
    name = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        name = chr(65 + rem) + name
    return name


def push_orders_to_raw_sheet(user_id: int) -> dict:
    # TTLループがバックグラウンドでAmazon SP-APIに通信し続けていると、自宅回線の帯域を
    # 取り合ってこの関数のGoogle APIへの新規接続がread timeoutすることがあったため、
    # 実行中はTTL側に一時停止を要求する（background_common.wait_if_background_paused）。
    with background_pause():
        return _push_orders_to_raw_sheet(user_id)


def _push_orders_to_raw_sheet(user_id: int) -> dict:
    _t0 = time.perf_counter()
    settings = get_raw_sheet_settings(user_id)
    if not settings["spreadsheet_url"]:
        raise RuntimeError("書き出し先スプレッドシートのURLが未設定です（発注管理タブの設定欄で保存してください）")
    if not (settings["sheet_name"] or "").strip():
        raise RuntimeError("書き込み先のタブ名が未設定です（発注管理タブの設定欄で保存してください）")

    spreadsheet_id = _extract_spreadsheet_id(settings["spreadsheet_url"])
    sheet_name = settings["sheet_name"].strip()

    # A1記法ではシート名をシングルクォートで囲む（スペースや記号入りでも解釈できるように。
    # 名前に含まれる ' は '' にエスケープする）。安全な名前を囲んでも無害。
    quoted = "'" + sheet_name.replace("'", "''") + "'"

    orders = list_orders_with_calc(user_id)
    print(f"[raw_sheet_push] list_orders_with_calc: {time.perf_counter() - _t0:.2f}s")
    columns = _raw_sheet_columns_for(orders)
    last_col = _a1_col(len(columns))

    # --- 既存シートの A列(N番) を軽量取得して N番→行番号(1始まり) の対応表を作る ---
    # 末尾の空行はAPI側で落ちるので len(existing) が「最後にデータのある行」。
    try:
        existing = fetch_sheet_range(user_id, spreadsheet_id, f"{quoted}!A:A")
    except requests.HTTPError as e:
        status = getattr(e.response, "status_code", None)
        if status == 404:
            raise RuntimeError("スプレッドシートが見つかりません。書き出し先URLを確認してください。")
        raise RuntimeError(
            f"書き出し先タブ「{sheet_name}」を読めませんでした。"
            f"タブ名が正しいか、そのタブが存在するか確認してください。"
        )
    # A列が「N5187」「5187」のように"シリアルそのもの"の行だけを対象にする。
    # ヘッダー上に足した説明行（例「最終更新 2026/9/3」）や列位置メモ（"56" "57" 等）を
    # 誤ってシリアル扱いしないよう、Nプレフィックス任意＋3桁以上の数字のみ許可する
    # （実際のN番は4桁の 5xxx 台。1〜2桁のメモ数字は弾く）。
    row_by_serial = {}
    for i, cells in enumerate(existing):
        raw = str((cells[0] if cells else "") or "").strip()
        if not re.fullmatch(r"[Nn]?\s*\d{3,}", raw):
            continue
        serial = _parse_agent_serial_no(raw)
        if serial is not None and serial not in row_by_serial:
            row_by_serial[serial] = i + 1

    updates = []   # batch_update_sheet_values 用: [{"range": ..., "values": [row]}]
    appends = []   # 末尾追加ぶんの行データ
    header = [_raw_header_label(c) for c in columns]   # 「日本語ラベル ／ 英語キー」
    if not existing:
        header_row, next_row = 1, 2
    else:
        next_row = len(existing) + 1
        # 見出し行はデータ行の1つ上（ヘッダーの上に説明行を足していても崩れない）。
        # データがまだ無ければ、既存の最終行（＝見出しらしき行）を見出し行とみなす。
        header_row = (min(row_by_serial.values()) - 1) if row_by_serial else len(existing)
    if header_row >= 1:
        # 毎回 columns で見出しを貼り直す（列を増やしたぶんヘッダーも合わせる）。
        updates.append({"range": f"{quoted}!A{header_row}:{last_col}{header_row}", "values": [header]})

    agency_col_count = len(EXPORT_COLUMNS)
    mirror_lines_by_serial = {}   # ミラー用（先頭57列=EXPORT_COLUMNSぶんだけ切り出し）。行位置はミラー側で別途特定する

    n_update = n_append = skip_notified = skip_no_serial = 0
    for r in orders:
        if int(r.get("shipped_completed") or 0) == 1:
            skip_notified += 1
            continue
        serial = _parse_agent_serial_no(r.get("agent_serial_no"))
        if serial is None:
            skip_no_serial += 1
            continue
        line = _raw_sheet_row(r, columns)
        mirror_lines_by_serial[serial] = line[:agency_col_count]
        rownum = row_by_serial.get(serial)
        if rownum:
            updates.append({"range": f"{quoted}!A{rownum}:{last_col}{rownum}", "values": [line]})
            n_update += 1
        else:
            appends.append(line)
            n_append += 1

    if updates:
        batch_update_sheet_values(user_id, spreadsheet_id, updates)
    if appends:
        end_row = next_row + len(appends) - 1
        update_sheet_values(user_id, spreadsheet_id, f"{quoted}!A{next_row}:{last_col}{end_row}", appends)

    result = {
        "updated": n_update,
        "appended": n_append,
        "skipped_notified": skip_notified,
        "skipped_no_serial": skip_no_serial,
        "columns": len(columns),
        "sheet_name": sheet_name,
    }

    # --- 代行会社シートへの直接ミラー（IMPORTRANGE置き換え） ---
    # 以前は毎回 ZSSS_RAW の A〜BE(=EXPORT_COLUMNSの57列)を全行（凍結済み・過去分含め）読み直し、
    # ミラー先を全クリア→まるごと書き戻していた。N番が増えるほど読み書きするデータ量が際限なく
    # 増え続ける設計で、蓄積が進んだ結果 Sheets API の読み取りだけで詰まりタイムアウトするように
    # なった（HTTPSConnectionPool ... Read timed out）。
    # → ZSSS_RAW本体と同じ「N番でupsert、凍結行(通知済み)は触らない」方式に変更。今回実際に
    # pushした行（上のループで集めた mirror_lines_by_serial）だけをミラー側でも更新・追加する。
    # 凍結済み・過去の行は前回までのpushで既にミラーへ反映済みのはずなのでそのまま放置してよい。
    mirror_url = (settings.get("mirror_spreadsheet_url") or "").strip()
    mirror_name = (settings.get("mirror_sheet_name") or "").strip()
    if mirror_url and mirror_name:
        mquoted = "'" + mirror_name.replace("'", "''") + "'"
        agency_last_col = _a1_col(agency_col_count)  # 57 → "BE"
        try:
            mirror_id = _extract_spreadsheet_id(mirror_url)

            # ミラー側も自分のA列(N番)だけ軽量取得して行位置を特定する（ZSSS_RAW側と同じロジック。
            # ZSSS_RAWの行番号とはズレていてもよい＝ミラー自身のA列を正として独立に対応表を作る）。
            m_existing = fetch_sheet_range(user_id, mirror_id, f"{mquoted}!A:A")
            m_row_by_serial = {}
            for i, cells in enumerate(m_existing):
                raw = str((cells[0] if cells else "") or "").strip()
                if not re.fullmatch(r"[Nn]?\s*\d{3,}", raw):
                    continue
                m_serial = _parse_agent_serial_no(raw)
                if m_serial is not None and m_serial not in m_row_by_serial:
                    m_row_by_serial[m_serial] = i + 1

            if not m_existing:
                m_header_row, m_next_row = 1, 2
            else:
                m_next_row = len(m_existing) + 1
                m_header_row = (min(m_row_by_serial.values()) - 1) if m_row_by_serial else len(m_existing)

            m_updates = []
            m_appends = []
            if m_header_row >= 1:
                m_updates.append({
                    "range": f"{mquoted}!A{m_header_row}:{agency_last_col}{m_header_row}",
                    "values": [header[:agency_col_count]],
                })
            for serial, agency_line in mirror_lines_by_serial.items():
                m_rownum = m_row_by_serial.get(serial)
                if m_rownum:
                    m_updates.append({"range": f"{mquoted}!A{m_rownum}:{agency_last_col}{m_rownum}", "values": [agency_line]})
                else:
                    m_appends.append(agency_line)

            if m_updates:
                batch_update_sheet_values(user_id, mirror_id, m_updates)
            if m_appends:
                m_end_row = m_next_row + len(m_appends) - 1
                update_sheet_values(user_id, mirror_id, f"{mquoted}!A{m_next_row}:{agency_last_col}{m_end_row}", m_appends)

            result["mirrored_rows"] = len(mirror_lines_by_serial)
            result["mirror_sheet_name"] = mirror_name
        except Exception as e:
            result["mirror_error"] = str(e)

    print(f"[raw_sheet_push] total: {time.perf_counter() - _t0:.2f}s")
    return result


# --- ▼ SECTION 08: 代行会社シートからの読み戻し（N番号でorbit_ordersと突き合わせる） ▼ ---
# 依頼書シートの列位置（0始まり）。A=SLCN管理No(0), B=依頼日(1), ... U=配送エリア(20)。
DISPATCH_COLUMN_INDEX = {
    "agent_tracking_number": 6,         # G列
    "agent_thankyou_letter": 9,         # J列
    "agent_option_content": 10,         # K列
    "agent_option_fee": 11,             # L列
    "agent_non_deliverable_weight": 12, # M列
    "agent_shipping_weight": 13,        # N列
    "agent_weight_recorded_date": 14,   # O列（日付が入れば出荷済み）
    "agent_confirmed_weight": 15,       # P列
    "agent_deadline": 16,               # Q列
    "agent_status": 17,                 # R列
    "agent_shipping_fee": 18,           # S列
    "agent_shipping_fee_total": 19,     # T列
    "agent_delivery_area": 20,          # U列
}


def _parse_agent_serial_no(value):
    if not value:
        return None
    digits = re.sub(r"[^0-9]", "", str(value))
    return int(digits) if digits else None


def sync_dispatch_sheet_status(user_id: int) -> dict:
    preview = fetch_dispatch_sheet_preview(user_id)
    sheet_rows = preview.get("rows", [])

    sheet_by_serial = {}
    for row in sheet_rows:
        serial = _parse_agent_serial_no(row[0] if row else None)
        if serial is not None:
            sheet_by_serial[serial] = row

    if not sheet_by_serial:
        return {"matched": 0, "updated": 0}

    conn = get_conn("a_orbit_orders.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT order_item_id, agent_serial_no FROM orbit_orders WHERE user_id = %s AND agent_serial_no IS NOT NULL",
        (user_id,),
    )
    orbit_rows = cur.fetchall()

    now = datetime.utcnow().isoformat()
    matched = 0

    for orbit_row in orbit_rows:
        sheet_row = sheet_by_serial.get(orbit_row["agent_serial_no"])
        if not sheet_row:
            continue

        matched += 1

        set_parts = []
        values = []
        for field, idx in DISPATCH_COLUMN_INDEX.items():
            set_parts.append(f"{field} = %s")
            values.append(sheet_row[idx] if len(sheet_row) > idx and sheet_row[idx] else None)

        set_parts.append("agent_synced_at = %s")
        set_parts.append("updated_at = %s")
        values.extend([now, now, user_id, orbit_row["order_item_id"]])

        cur.execute(
            f"UPDATE orbit_orders SET {', '.join(set_parts)} WHERE user_id = %s AND order_item_id = %s",
            values,
        )

    conn.commit()
    conn.close()

    return {"matched": matched, "updated": matched}
