# ==========================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ----------------------------------------------------------
# ファイル名: amazon/background/common/background_common.py
# 目的:#   background（FIRST / TTL）region判定処理用ファイル
# ==========================================================

import threading
import time
from contextlib import contextmanager

from amazon.db import get_conn


# --- ▼ SECTION 00: バックグラウンド巡回（TTL等）の一時停止 ▼ ---
# ORBITの「管理シートへ書出」等、手動操作でGoogle等の外部APIに新規接続する瞬間、TTLループが
# Amazon SP-APIへ数秒おきに通信し続けていると、自宅回線の帯域を取り合って新規接続側が
# read timeoutするケースがあった（TTLは既存の持続接続、手動操作は新規ハンドシェイクのため
# 割を食いやすい）。手動操作の間だけTTL側に「次の1件を叩く前に少し待って」と伝える仕組み。
# refcountにしているのは、ネストして呼ばれても（同時に複数箇所が一時停止を要求しても）
# 最後の1つが解除されるまでは止め続けるため。
# Event.wait()は「set()されるまでブロックし、set済みなら即return」という向きなので、
# 「進行してよい（＝一時停止していない）」を意味させる。初期状態はset＝進行可。
_background_proceed_event = threading.Event()
_background_proceed_event.set()
_background_pause_lock = threading.Lock()
_background_pause_refcount = 0


def request_background_pause():
    global _background_pause_refcount
    with _background_pause_lock:
        _background_pause_refcount += 1
        _background_proceed_event.clear()


def release_background_pause():
    global _background_pause_refcount
    with _background_pause_lock:
        _background_pause_refcount = max(0, _background_pause_refcount - 1)
        if _background_pause_refcount == 0:
            _background_proceed_event.set()


# バックグラウンドループ側が次のAPI呼び出し前に呼ぶ。一時停止要求が無ければ即return。
# max_wait_sec は呼び出し元が解除し忘れた場合でもTTLが永久に止まらないための保険。
def wait_if_background_paused(max_wait_sec: float = 60):
    _background_proceed_event.wait(timeout=max_wait_sec)


@contextmanager
def background_pause():
    """with background_pause(): の間、TTL等のバックグラウンドAPI呼び出しを一時停止させる。
    例外時も必ず解除されるようfinallyで release する。"""
    request_background_pause()
    try:
        yield
    finally:
        release_background_pause()


# --- ▼ SECTION 01: APIノック ASIN間 間隔制御（TTL / FIRST 共通） ▼ ---
# ★変更: catalog/pricingで実際のAmazon側レート制限が違う（catalogの方が緩い）ため、
#        kindで使うsleep秒数を切り替えられるようにした。両方叩く箇所（first_regioncheck等）は
#        より厳しいpricing側の値を使うことで安全側に倒す。
def api_request_sleep(kind: str = "pricing"):
    if kind == "catalog":
        sec = get_ttl_sleep_sec_catalog()
    else:
        sec = get_ttl_sleep_sec_pricing()
    time.sleep(sec)

# --- ▼ SECTION 02: TTL Sleep（旧・共通値。後方互換のため残置） ▼ ---
def get_ttl_sleep_sec():
    conn = get_conn("a_bg_scan_settings.db")
    cur = conn.cursor()

    cur.execute("SELECT ttl_sleep_sec FROM bg_scan_settings WHERE id=1")
    row = cur.fetchone()

    conn.close()

    if row and row["ttl_sleep_sec"] is not None:
        return float(row["ttl_sleep_sec"])

    return 0.2  # fallback

# --- ▼ SECTION 02-1: API種別ごとのTTL Sleep（新規） ▼ ---
def get_ttl_sleep_sec_catalog():
    conn = get_conn("a_bg_scan_settings.db")
    cur = conn.cursor()

    cur.execute("SELECT ttl_sleep_sec_catalog, ttl_sleep_sec FROM bg_scan_settings WHERE id=1")
    row = cur.fetchone()

    conn.close()

    if row and row["ttl_sleep_sec_catalog"] is not None:
        return float(row["ttl_sleep_sec_catalog"])
    if row and row["ttl_sleep_sec"] is not None:
        return float(row["ttl_sleep_sec"])

    return 0.2  # fallback

def get_ttl_sleep_sec_pricing():
    conn = get_conn("a_bg_scan_settings.db")
    cur = conn.cursor()

    cur.execute("SELECT ttl_sleep_sec_pricing, ttl_sleep_sec FROM bg_scan_settings WHERE id=1")
    row = cur.fetchone()

    conn.close()

    if row and row["ttl_sleep_sec_pricing"] is not None:
        return float(row["ttl_sleep_sec_pricing"])
    if row and row["ttl_sleep_sec"] is not None:
        return float(row["ttl_sleep_sec"])

    return 0.2  # fallback

# --- ▼ SECTION 02-1b: TTL 価格まとめ取り（getItemOffersBatch）の最低間隔 ▼ ---
# Amazon の上限は 0.1回/秒（10秒に1回）。前回のまとめ取りの開始からこの秒数が経つまで次を呼ばない
# （20件分の計算・出品価格の送信に掛かった時間も含めて数えるので、待ちは差分だけ）。
TTL_BATCH_INTERVAL_SEC_DEFAULT = 10.0

def get_ttl_batch_interval_sec_pricing():
    try:
        conn = get_conn("a_bg_scan_settings.db")
        try:
            cur = conn.cursor()
            cur.execute("SELECT ttl_batch_interval_sec_pricing FROM bg_scan_settings WHERE id=1")
            row = cur.fetchone()
        finally:
            conn.close()
    except Exception:
        return TTL_BATCH_INTERVAL_SEC_DEFAULT

    if row and row["ttl_batch_interval_sec_pricing"] is not None and float(row["ttl_batch_interval_sec_pricing"]) > 0:
        return float(row["ttl_batch_interval_sec_pricing"])
    return TTL_BATCH_INTERVAL_SEC_DEFAULT

# --- ▼ SECTION 02-1c: 価格まとめ取りの順番待ち（TTL・first_loop・regioncheck 共通） ▼ ---
# Amazon の getItemOffersBatch の上限（10秒に1回）はアカウント全体で1つ。3つのループは別スレッドで
# 動くので、各自で間隔を数えると合計で上限を超えて 429 になる。開始時刻をここ1か所で持ち、
# ロックを持ったまま待つことで、後から来たループは前のループの後ろに並ぶ。
_pricing_batch_lock = threading.Lock()
_last_pricing_batch_started = None

def wait_for_pricing_batch_slot():
    """前回の価格まとめ取りの開始から get_ttl_batch_interval_sec_pricing() 秒経つまで待ち、
    今回の開始時刻を記録して戻る。まとめ取りを呼ぶ直前に必ず呼ぶ。"""
    global _last_pricing_batch_started
    interval = get_ttl_batch_interval_sec_pricing()
    with _pricing_batch_lock:
        if _last_pricing_batch_started is not None:
            wait = interval - (time.monotonic() - _last_pricing_batch_started)
            if wait > 0:
                time.sleep(wait)
        _last_pricing_batch_started = time.monotonic()

# --- ▼ SECTION 02-1d: カタログまとめ取りの順番待ち（TTL・first_loop・regioncheck 共通） ▼ ---
# searchCatalogItems の上限は 2回/秒（アカウント全体で1つ）。余裕を見て1秒に1回までにする。
CATALOG_BATCH_INTERVAL_SEC = 1.0
_catalog_batch_lock = threading.Lock()
_last_catalog_batch_started = None

def wait_for_catalog_batch_slot():
    """前回のカタログまとめ取りの開始から CATALOG_BATCH_INTERVAL_SEC 秒経つまで待ち、
    今回の開始時刻を記録して戻る。まとめ取りを呼ぶ直前に必ず呼ぶ。"""
    global _last_catalog_batch_started
    with _catalog_batch_lock:
        if _last_catalog_batch_started is not None:
            wait = CATALOG_BATCH_INTERVAL_SEC - (time.monotonic() - _last_catalog_batch_started)
            if wait > 0:
                time.sleep(wait)
        _last_catalog_batch_started = time.monotonic()

# --- ▼ SECTION 02-2: TTLサイクル間sleep（旧ttl_loop.pyハードコード） ▼ ---
def get_ttl_cycle_sleep_sec():
    conn = get_conn("a_bg_scan_settings.db")
    cur = conn.cursor()

    cur.execute("SELECT ttl_cycle_sleep_sec FROM bg_scan_settings WHERE id=1")
    row = cur.fetchone()

    conn.close()

    if row and row["ttl_cycle_sleep_sec"] is not None:
        return float(row["ttl_cycle_sleep_sec"])

    return 3.0  # fallback（旧ハードコード値と同じ）

# --- ▼ SECTION 02-3: FIRST ASIN間sleep（旧first_loop.pyハードコード） ▼ ---
def get_first_asin_sleep_sec():
    conn = get_conn("a_bg_scan_settings.db")
    cur = conn.cursor()

    cur.execute("SELECT first_asin_sleep_sec FROM bg_scan_settings WHERE id=1")
    row = cur.fetchone()

    conn.close()

    if row and row["first_asin_sleep_sec"] is not None:
        return float(row["first_asin_sleep_sec"])

    return 1.0  # fallback（旧ハードコード値と同じ）

# --- ▼ SECTION 02-4: 429ブロック秒数（旧guard_429.pyハードコード） ▼ ---
def get_api_block_sec():
    conn = get_conn("a_bg_scan_settings.db")
    cur = conn.cursor()

    cur.execute("SELECT api_block_sec FROM bg_scan_settings WHERE id=1")
    row = cur.fetchone()

    conn.close()

    if row and row["api_block_sec"] is not None:
        return float(row["api_block_sec"])

    return 8.0  # fallback（旧ハードコード値と同じ）

# --- ▼ SECTION 03: FIRST 巡回設定（first_loop専用） ▼ ---
def get_first_scan_settings():
    conn = get_conn("a_bg_scan_settings.db")
    cur = conn.cursor()

    cur.execute("SELECT interval_min, scan_limit FROM bg_scan_settings WHERE id=1")
    row = cur.fetchone()

    conn.close()

    interval_min = float(row["interval_min"]) if row and row["interval_min"] is not None else (1.0 / 60)
    scan_limit = int(row["scan_limit"]) if row and row["scan_limit"] is not None else 20

    return {
        "interval_sec": interval_min * 60,
        "scan_limit": scan_limit,
    }

# --- ▼ SECTION 03-1: REGIONCHECK 巡回設定（新規・first_loopから分離） ▼ ---
# ★変更: 従来first_loopと同じinterval_min/scan_limitを共有しており、片方だけ
#        調整できなかった。regioncheck専用の値が未設定ならinterval_min/scan_limit
#        （＝旧来の共有動作）にフォールバックするので、既存挙動は変わらない。
def get_regioncheck_scan_settings():
    conn = get_conn("a_bg_scan_settings.db")
    cur = conn.cursor()

    cur.execute("""
        SELECT interval_min, scan_limit,
            regioncheck_interval_min, regioncheck_scan_limit
        FROM bg_scan_settings WHERE id=1
    """)
    row = cur.fetchone()

    conn.close()

    if row and row["regioncheck_interval_min"] is not None:
        interval_min = float(row["regioncheck_interval_min"])
    elif row and row["interval_min"] is not None:
        interval_min = float(row["interval_min"])
    else:
        interval_min = 1.0 / 60

    if row and row["regioncheck_scan_limit"] is not None:
        scan_limit = int(row["regioncheck_scan_limit"])
    elif row and row["scan_limit"] is not None:
        scan_limit = int(row["scan_limit"])
    else:
        scan_limit = 20

    return {
        "interval_sec": interval_min * 60,
        "scan_limit": scan_limit,
    }
