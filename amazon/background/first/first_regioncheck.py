## =====================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ------------------------------------------------------
# ファイル名: amazon/background/first/first_regioncheck.py
# 目的: first_loopによるHOME取得後のREGION未取得チェック専用
# =======================================================

import os
import time
import datetime
from datetime import timezone, timedelta
from amazon.db import get_conn
from amazon.core.stopped_users import get_stopped_user_ids

from amazon.background.common.background_common import (
    api_request_sleep, get_regioncheck_scan_settings,
    wait_for_pricing_batch_slot, wait_for_catalog_batch_slot,
)

from amazon.routes.routes_catalog_v2 import update_region_catalog, prefetch_catalog_batch
from amazon.routes.routes_pricing_v2 import update_region_pricing, prefetch_pricing_batch, PRICING_BATCH_MAX


# --- ▼ SECTION 01: region check loop 基本設定 ▼
def run_first_regioncheck(app, db_dir):

    JST = timezone(timedelta(hours=9))
    loop_count = 0  # LOOPカウント処理（生存確認用）

    while True:

        # === ★loop動作確認用（API関係なし） ===
        loop_count += 1
        print(f"[{datetime.datetime.now(JST).strftime('%H:%M:%S')}] [REGIONCHECK][CYCLE_START] cycle={loop_count}", flush=True)
        # =======================================

        # --- ▼ 追加: サイクル全体を保護。ここで捕まえないとDB接続エラー等1回で
        #     スレッドが完全に停止し、Flask本体は生きたままregioncheckだけ二度と動かなくなる ▼ ---
        try:
            with app.app_context():

                # ★変更: 管理画面「REGIONCHECK Cycle Settings」の設定値をサイクルごとに反映する
                #        （旧: first_loopと同じ設定を共有していたため片方だけ調整できなかった。
                #        未設定ならinterval_min/scan_limitにフォールバックするので既存挙動は変わらない）
                scan_settings = get_regioncheck_scan_settings()
                MAX_REGIONCHECK_PER_CYCLE = scan_settings["scan_limit"]
                REGIONCHECK_LOOP_SLEEP_SEC = scan_settings["interval_sec"]

                targets = []

                for listed_db in ["listed_items"]:

                    conn = get_conn(listed_db)

                    try:

                        cur = conn.cursor()
                        cur.execute("""
                            SELECT user_id, asin, region_marketplace_id
                            FROM listed_items
                            WHERE first_try_count = 0
                            AND status = 'pre'
                            AND ttl_stop_status IS NULL
                            AND user_id <> ALL(%s::int[])   -- 無効にしたアカウントは外す（LIMIT より前）
                            GROUP BY user_id, asin, region_marketplace_id, created_at
                            ORDER BY created_at ASC
                            LIMIT %s
                        """, (get_stopped_user_ids(), MAX_REGIONCHECK_PER_CYCLE,))

                        rows = cur.fetchall()

                        for r in rows:

                            targets.append({
                                "db": listed_db,
                                "user_id": r["user_id"],
                                "asin": r["asin"],
                                "region_marketplace_id": r["region_marketplace_id"],
                            })

                    finally:

                        conn.close()

                _run_regioncheck_cycle(app, targets)

            # ★追加: 取得件数が上限(MAX_REGIONCHECK_PER_CYCLE)に達していた場合は
            #        バックログが残っている可能性が高いため、フル待機せず
            #        すぐ次のサイクルへ進む。上限未満なら在庫を捌き切ったと
            #        みなし、通常通りREGIONCHECK_LOOP_SLEEP_SEC待機する。
            if len(targets) < MAX_REGIONCHECK_PER_CYCLE:
                time.sleep(REGIONCHECK_LOOP_SLEEP_SEC)

        except Exception:
            import traceback
            print("### REGIONCHECK LOOP ERROR ###", flush=True)
            traceback.print_exc()
            app.logger.error("### REGIONCHECK LOOP ERROR ###", exc_info=True)

            # ★追加：エラー内容をファイルにも記録（CMDのログが流れて消えても後から確認できるように）
            try:
                os.makedirs(os.path.join(db_dir, "logs"), exist_ok=True)
                log_path = os.path.join(db_dir, "logs", "regioncheck_error.log")
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(f"\n[{datetime.datetime.now(JST).strftime('%Y-%m-%d %H:%M:%S')}] ERROR\n")
                    f.write(traceback.format_exc())
                    f.write("\n")
            except Exception:
                pass

            # --- サイクル全体が失敗した場合も、ループ自体は継続させる ---
            time.sleep(5)


# --- ▼ SECTION 02: 1サイクル分のASIN処理（REGION価格は20件まとめ取り、例外は1件ごとに隔離） ▼ ---
def _run_regioncheck_cycle(app, targets):
    # --- ① REGION の国コードを先にまとめて引く（引けない行は従来どおり飛ばす） ---
    conn_mkt = get_conn("a_marketplaces.db")
    try:
        cur_mkt = conn_mkt.cursor()
        for t in targets:
            cur_mkt.execute("""
                SELECT country_code
                FROM marketplaces
                WHERE marketplace_id = %s
                LIMIT 1
            """, (t["region_marketplace_id"],))
            row_region = cur_mkt.fetchone()
            t["cc_region"] = row_region["country_code"] if row_region else None
    finally:
        conn_mkt.close()

    # --- ② 同じ user_id・REGION国ごとに最大20件ずつ束ねる ---
    groups = {}
    for t in targets:
        if not t["cc_region"]:
            continue
        groups.setdefault((t["user_id"], t["cc_region"]), []).append(t)

    for (user_id, cc_region), group in groups.items():
        for i in range(0, len(group), PRICING_BATCH_MAX):
            chunk = group[i:i + PRICING_BATCH_MAX]
            asins = list(dict.fromkeys(t["asin"].strip().upper() for t in chunk))

            # --- REGION カタログ（searchCatalogItems・20件）。返事に無かった ASIN は None → 1件ずつ取り直す ---
            wait_for_catalog_batch_slot()
            print(f"<<< REGIONCHECK CATALOG BATCH >>> "
                  f"{(datetime.datetime.utcnow() + timedelta(hours=9)).strftime('%Y-%m-%d %H:%M:%S')} "
                  f"user={user_id} country={cc_region} count={len(asins)}", flush=True)
            try:
                cat_raws = prefetch_catalog_batch(
                    user_id=user_id, country_code=cc_region, scope="region", asins=asins,
                )
            except Exception:
                # まとめ取り自体が落ちた束は1件も処理せず（first_try_count も変えず）次の周へ回す
                import traceback
                print(f"### REGIONCHECK CATALOG BATCH ERROR ### user={user_id} country={cc_region} asins={asins}", flush=True)
                traceback.print_exc()
                app.logger.error(
                    "### REGIONCHECK CATALOG BATCH ERROR ### user=%s country=%s",
                    user_id, cc_region, exc_info=True,
                )
                continue

            # --- REGION 価格（getItemOffersBatch・20件）。Amazon 上限（10秒に1回）を TTL・first_loop と共通で守る ---
            wait_for_pricing_batch_slot()
            print(f"<<< REGIONCHECK PRICING BATCH >>> "
                  f"{(datetime.datetime.utcnow() + timedelta(hours=9)).strftime('%Y-%m-%d %H:%M:%S')} "
                  f"user={user_id} country={cc_region} count={len(asins)}", flush=True)
            try:
                raws = prefetch_pricing_batch(
                    user_id=user_id, country_code=cc_region, scope="region", asins=asins,
                )
            except Exception:
                # まとめ取り自体が落ちた束は1件も処理せず（first_try_count も変えず）次の周へ回す
                import traceback
                print(f"### REGIONCHECK PRICING BATCH ERROR ### user={user_id} country={cc_region} asins={asins}", flush=True)
                traceback.print_exc()
                app.logger.error(
                    "### REGIONCHECK PRICING BATCH ERROR ### user=%s country=%s",
                    user_id, cc_region, exc_info=True,
                )
                continue

            for t in chunk:
                key = t["asin"].strip().upper()
                _run_regioncheck_item(app, t, raws.get(key), cat_raws.get(key))


def _run_regioncheck_item(app, t, prefetched_raw, prefetched_catalog_raw):
        try:

            cc_region = t["cc_region"]

            # ★変更: REGIONカタログもまとめ取り済みの結果を渡す（None＝返事に無かった ASIN は従来どおり1件取得）
            update_region_catalog(
                user_id=t["user_id"],
                asin=t["asin"],
                country_code=cc_region,
                prefetched_raw=prefetched_catalog_raw,
            )

            # ★変更: REGION価格はまとめ取り済みの結果を渡す（API は呼ばない）
            update_region_pricing(
                user_id=t["user_id"],
                asin=t["asin"],
                country_code=cc_region,
                prefetched_raw=prefetched_raw,
            )

            conn_c = get_conn("a_catalog_cache.db")
            cur_c = conn_c.cursor()

            cur_c.execute("""
                SELECT region_raw_json
                FROM catalog_cache
                WHERE asin = %s
                AND region_marketplace_id = %s
            """, (
                t["asin"],
                t["region_marketplace_id"]
            ))

            row_catalog = cur_c.fetchone()

            conn_p = get_conn("a_pricing_cache.db")
            cur_p = conn_p.cursor()

            cur_p.execute("""
                SELECT region_offers_json
                FROM pricing_cache
                WHERE asin = %s
                AND region_marketplace_id = %s
            """, (
                t["asin"],
                t["region_marketplace_id"]
            ))

            row_pricing = cur_p.fetchone()

            has_catalog = bool(
                row_catalog and row_catalog["region_raw_json"]
            )

            has_pricing = bool(
                row_pricing and row_pricing["region_offers_json"]
            )

            new_first_try_count = -1

            if has_catalog != has_pricing:
                new_first_try_count = -2

            elif has_catalog and has_pricing:
                new_first_try_count = -3

            conn_listed = get_conn(t["db"])
            cur_listed = conn_listed.cursor()

            cur_listed.execute("""
                UPDATE listed_items
                SET first_try_count = %s
                WHERE user_id = %s
                AND asin = %s
            """, (
                new_first_try_count,
                t["user_id"],
                t["asin"]
            ))

            conn_listed.commit()
            conn_listed.close()

            conn_p.close()
            conn_c.close()

        except Exception as e:
            app.logger.error(
                "### REGIONCHECK ERROR ### asin=%s user_id=%s",
                t["asin"], t["user_id"], exc_info=True
            )

        # --- ▼ 追加: ASIN間のAPIペース制御が欠落していたため追加。
        #     update_region_catalog/pricingを間隔なしで連射していた。
        #     ★変更: カタログ・価格とも20件まとめ取り（間隔は wait_for_*_batch_slot）になったので、
        #     1件ずつ API を叩くのは「まとめ取りの返事に無かった ASIN のカタログ取り直し」のときだけ。
        #     そのときだけ catalog 側の値で間隔を空ける ▼ ---
        if prefetched_catalog_raw is None:
            api_request_sleep(kind="catalog")
