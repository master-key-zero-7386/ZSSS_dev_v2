# ==========================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ----------------------------------------------------------
# ファイル名: amazon/services/foep_service.py
# 目的: 分析タブ「カート取得状況」― カートを取れる価格（FOEP）
#   出品中（LIVE）の全 SKU について、Amazon が「この価格以下ならカート（おすすめ出品）になれる見込み」と返す
#   価格を取り、今の出品価格・最低出品価格と比べて A〜E に分ける。分析用で、値段の計算には使わない。
#   - 取得はボタンを押したときだけ（裏のスレッドで 40件ずつ・31秒おき。AU 約8,000件で2時間弱）
#   - この API（getFeaturedOfferExpectedPriceBatch）は価格・カタログ・出品の送信とは別の枠なので TTL 等の邪魔をしない
#   - 結果は foep_cache に SKU ごとの最新1件。分類はその時点の listed_items（出品価格・最低出品価格）と比べて毎回出す
#   - 国はこの環境の出品だけ（AU は ATLAS、CA は ZSSS）
# ==========================================================

import threading
import time
from datetime import datetime, timedelta, timezone

from amazon.db import get_conn
from amazon.adapters.amazon_adapter import AmazonAdapter
from amazon.adapters.foep_batch import fetch_foep_batch, FOEP_BATCH_MAX
from amazon.background.common.background_common import wait_if_background_paused

JST = timezone(timedelta(hours=9))
FOEP_INTERVAL_SEC = 31.0        # Amazon の上限は30秒に1回。少し余裕を見る
FOEP_MAX_ATTEMPTS = 3           # まとめ取り全体の失敗（429 等）は同じ束を最大3回まで取り直す
B_LIST_LIMIT = 500

INELIGIBLE = ("OFFER_NOT_ELIGIBLE", "ASIN_NOT_ELIGIBLE")

# 取得の進み具合（この環境のプロセス内だけ。再起動すると消えるが、取れた分は foep_cache に残る）
_progress = {}
_progress_lock = threading.Lock()


def _now_jst_str():
    return datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")


def get_progress(user_id: int, marketplace_id: str) -> dict:
    with _progress_lock:
        return dict(_progress.get((user_id, marketplace_id)) or {})


def _set_progress(user_id, marketplace_id, **kw):
    with _progress_lock:
        p = _progress.setdefault((user_id, marketplace_id), {})
        p.update(kw)


# --- ▼ SECTION 01: 出品中の SKU ▼ ---
def _live_rows(user_id: int, marketplace_id: str) -> list:
    conn = get_conn("listed_items")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT sku, asin, home_title, final_price, min_price, override_price FROM listed_items "
            "WHERE user_id = %s AND region_marketplace_id = %s AND UPPER(COALESCE(listing_status, '')) = 'LIVE' "
            "AND sku IS NOT NULL AND sku <> '' ORDER BY id",
            (user_id, marketplace_id),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


# --- ▼ SECTION 02: 取得（裏のスレッド） ▼ ---
def _save_results(user_id, marketplace_id, sku_to_asin, results):
    now = datetime.utcnow().isoformat()
    conn = get_conn("a_pricing_settings.db")
    try:
        cur = conn.cursor()
        for sku, r in results.items():
            cur.execute(
                """
                INSERT INTO foep_cache (user_id, marketplace_id, sku, asin, result_status, foep_price, currency,
                                        current_featured_price, competing_featured_price, error_message, raw_json, fetched_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id, marketplace_id, sku) DO UPDATE SET
                    asin = excluded.asin, result_status = excluded.result_status, foep_price = excluded.foep_price,
                    currency = excluded.currency, current_featured_price = excluded.current_featured_price,
                    competing_featured_price = excluded.competing_featured_price,
                    error_message = excluded.error_message, raw_json = excluded.raw_json, fetched_at = excluded.fetched_at
                """,
                (user_id, marketplace_id, sku, sku_to_asin.get(sku), r.get("status"), r.get("foep"), r.get("currency"),
                 r.get("current_featured_price"), r.get("competing_featured_price"), r.get("error"),
                 r.get("raw"), now),
            )
        conn.commit()
    finally:
        conn.close()


def run_foep_fetch(user_id: int, country_code: str, marketplace_id: str, *, sleep=time.sleep, fetch=None, limit=None):
    """出品中の全 SKU の FOEP を 40件ずつ取って foep_cache に保存する（呼び出し元のスレッドで最後まで動く）。
    fetch / sleep はテスト用の差し替え口。limit を入れると先頭からその件数だけ取る（本番で最初に少しだけ試す用）"""
    rows = _live_rows(user_id, marketplace_id)
    if limit:
        rows = rows[:int(limit)]
    sku_to_asin = {r["sku"]: r["asin"] for r in rows}
    skus = list(sku_to_asin)
    _set_progress(user_id, marketplace_id, running=True, total=len(skus), done=0, saved=0,
                  started_at=_now_jst_str(), finished_at=None, error=None, country_code=country_code)

    if fetch is None:
        base = AmazonAdapter(user_id=user_id, country_code=country_code, marketplace_id=marketplace_id)
        fetch = lambda chunk: fetch_foep_batch(base, chunk, marketplace_id)

    last_started = None
    try:
        for i in range(0, len(skus), FOEP_BATCH_MAX):
            chunk = skus[i:i + FOEP_BATCH_MAX]
            for attempt in range(1, FOEP_MAX_ATTEMPTS + 1):
                wait_if_background_paused()
                if last_started is not None:
                    wait = FOEP_INTERVAL_SEC - (time.monotonic() - last_started)
                    if wait > 0:
                        sleep(wait)
                last_started = time.monotonic()

                print(f"<<< FOEP BATCH >>> {_now_jst_str()} user={user_id} country={country_code} "
                      f"count={len(chunk)} ({i + len(chunk)}/{len(skus)}) try={attempt}", flush=True)
                results = fetch(chunk)
                failed = [s for s in chunk if (results.get(s) or {}).get("status") == "BATCH_FAILED"]
                if not failed:
                    break
                if attempt == FOEP_MAX_ATTEMPTS:
                    msg = (results.get(failed[0]) or {}).get("error") or "まとめ取りに失敗しました"
                    raise RuntimeError(f"{msg}（同じ束を{FOEP_MAX_ATTEMPTS}回試して失敗したので止めました）")

            _save_results(user_id, marketplace_id, sku_to_asin, results)
            p = get_progress(user_id, marketplace_id)
            _set_progress(user_id, marketplace_id, done=i + len(chunk), saved=(p.get("saved") or 0) + len(results))
        _set_progress(user_id, marketplace_id, running=False, finished_at=_now_jst_str())
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"### FOEP FETCH ERROR ### user={user_id} country={country_code}: {e}", flush=True)
        _set_progress(user_id, marketplace_id, running=False, finished_at=_now_jst_str(), error=str(e))


def start_foep_fetch(app, user_id: int, country_code: str, marketplace_id: str, limit=None) -> bool:
    """裏のスレッドで取得を始める。もう動いていれば False"""
    with _progress_lock:
        p = _progress.get((user_id, marketplace_id))
        if p and p.get("running"):
            return False
        _progress[(user_id, marketplace_id)] = {"running": True, "total": None, "done": 0, "saved": 0,
                                                "started_at": _now_jst_str(), "finished_at": None, "error": None}

    def _worker():
        with app.app_context():
            run_foep_fetch(user_id, country_code, marketplace_id, limit=limit)

    threading.Thread(target=_worker, name=f"foep-{user_id}-{country_code}", daemon=True).start()
    return True


# --- ▼ SECTION 03: 分類と画面用のまとめ ▼ ---
def classify(status, foep, final_price, min_price) -> str:
    """A: 今の価格でカート圏内 / B: 値下げでカートが取れる（最低出品価格を守って）/ C: 下げても赤字 /
    D: カートの対象外 / E: 競合なし・取得できず など"""
    if status in INELIGIBLE:
        return "D"
    if status != "VALID_FOEP" or foep is None or final_price is None:
        return "E"
    if final_price <= foep + 0.005:
        return "A"
    if min_price is None:
        return "E"
    if min_price <= foep + 0.005:
        return "B"
    return "C"


def get_foep_overview(user_id: int, marketplace_id: str) -> dict:
    rows = _live_rows(user_id, marketplace_id)
    cache = {}
    if rows:
        conn = get_conn("a_pricing_settings.db")
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT sku, result_status, foep_price, currency, current_featured_price, competing_featured_price, "
                "error_message, fetched_at FROM foep_cache WHERE user_id = %s AND marketplace_id = %s",
                (user_id, marketplace_id),
            )
            cache = {r["sku"]: dict(r) for r in cur.fetchall()}
        finally:
            conn.close()

    counts = {k: 0 for k in ("A", "B", "C", "D", "E")}
    status_counts = {}
    not_fetched = 0
    b_list = []
    fetched_times = []
    for r in rows:
        c = cache.get(r["sku"])
        if not c:
            not_fetched += 1
            continue
        fetched_times.append(c["fetched_at"] or "")
        status_counts[c["result_status"] or "UNKNOWN"] = status_counts.get(c["result_status"] or "UNKNOWN", 0) + 1
        final_price = r["final_price"]
        cls = classify(c["result_status"], c["foep_price"], final_price, r["min_price"])
        counts[cls] += 1
        if cls == "B":
            gap = round((final_price - c["foep_price"]) / final_price * 100, 1) if final_price else None
            b_list.append({
                "sku": r["sku"], "asin": r["asin"], "title": r["home_title"],
                "final_price": final_price, "foep": c["foep_price"], "min_price": r["min_price"],
                "current_featured_price": c["current_featured_price"], "gap_pct": gap,
                "manual": r["override_price"] is not None, "currency": c["currency"],
            })
    b_list.sort(key=lambda x: (x["gap_pct"] is None, x["gap_pct"]))

    def _jst(iso):
        if not iso:
            return None
        try:
            return (datetime.fromisoformat(iso) + timedelta(hours=9)).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return iso

    return {
        "live_count": len(rows),
        "fetched_count": len(rows) - not_fetched,
        "not_fetched": not_fetched,
        "counts": counts,
        "status_counts": status_counts,
        "b_list": b_list[:B_LIST_LIMIT],
        "b_total": len(b_list),
        "fetched_from": _jst(min(fetched_times)) if fetched_times else None,
        "fetched_to": _jst(max(fetched_times)) if fetched_times else None,
        "progress": get_progress(user_id, marketplace_id),
    }
