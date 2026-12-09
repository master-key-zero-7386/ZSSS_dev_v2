## =====================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ------------------------------------------------------
# ファイル名: amazon/background/first/first_loop.py
# 目的: first専用loop API起点
# =======================================================

import os
import time
import datetime
from datetime import timezone, timedelta
from amazon.db import get_conn
from amazon.core.stopped_users import get_stopped_user_ids

from amazon.routes.routes_catalog_v2 import update_home_catalog, prefetch_catalog_batch
from amazon.routes.routes_pricing_v2 import (update_home_pricing, update_region_pricing,
                                             prefetch_pricing_batch, PRICING_BATCH_MAX)
from amazon.background.common.background_common import (
    get_first_scan_settings, get_first_asin_sleep_sec,
    wait_for_pricing_batch_slot, wait_for_catalog_batch_slot,
)
from amazon.routes.routes_pricing_v2 import update_listing_price


# --- ▼ SECTION 01: first loop 基本設定 ▼
def run_first_loop(app, db_dir):
    with app.app_context():
        JST = timezone(timedelta(hours=9))
        loop_count = 0  # LOOPカウント処理（生存確認用）

        while True:
            # === ★loop動作確認用（API関係なし） ===
            loop_count += 1
            print(f"[{datetime.datetime.now(JST).strftime('%H:%M:%S')}] [FIRST][CYCLE_START] cycle={loop_count}", flush=True)
            # =======================================

            # --- ▼ 追加: サイクル全体を保護。ここで捕まえないとDB接続エラー等1回で
            #     スレッドが完全に停止し、Flask本体は生きたままfirstだけ二度と動かなくなる ▼ ---
            try:
                # ★修正: 管理画面「FIRST Cycle Settings」の設定値をサイクルごとに反映する
                #        （固定値だと大量バックログ時に間隔を空けて負荷を下げる手段が無かった）
                scan_settings = get_first_scan_settings()
                MAX_FIRST_PER_CYCLE = scan_settings["scan_limit"]      # 件数制御
                FIRST_LOOP_SLEEP_SEC = scan_settings["interval_sec"]   # cycle間のSleep時間

                targets = []

                for listed_db in ["listed_items"]:

                    conn = get_conn(listed_db)

                    try:
                        cur = conn.cursor()

                        cur.execute("""
                            SELECT table_name
                            FROM information_schema.tables
                            WHERE table_name = 'listed_items'
                        """)

                        if not cur.fetchone(): continue

                        cur.execute("""
                            SELECT user_id, asin, home_marketplace_id, region_marketplace_id
                            FROM listed_items
                            WHERE first_try_count > 0
                            AND ttl_stop_status IS NULL
                            AND user_id <> ALL(%s::int[])   -- 無効にしたアカウントは外す（LIMIT より前）
                            GROUP BY user_id, asin, home_marketplace_id, region_marketplace_id, created_at
                            ORDER BY created_at ASC
                            LIMIT %s
                        """, (get_stopped_user_ids(), MAX_FIRST_PER_CYCLE,))
                        rows = cur.fetchall()

                        columns = [desc[0] for desc in cur.description]

                        for r in rows:
                            row_dict = r

                            targets.append({
                                "db": listed_db,
                                "user_id": row_dict["user_id"],
                                "asin": row_dict["asin"],
                                "home_marketplace_id": row_dict["home_marketplace_id"],
                                "region_marketplace_id": row_dict["region_marketplace_id"],
                            })
                    finally:
                        conn.close()

                if not targets:
                    time.sleep(FIRST_LOOP_SLEEP_SEC)
                    continue

                # --- ASIN間Sleep秒数はサイクル中変わらないため、ASINごとにDB再取得せず1回だけ取得 ---
                # ★変更: HOMEのカタログ・価格は20件まとめ取り（間隔は wait_for_*_batch_slot が守る）に
                #        なったので、価格用の1件ごとの sleep（ttl_sleep_sec_pricing）は使わない。
                #        まとめ取りで抜けた ASIN の1件取得・出品価格の計算の間隔として、ASIN間 追加Sleep だけ置く。
                asin_sleep_sec = get_first_asin_sleep_sec()

                _run_first_cycle(app, targets, asin_sleep_sec)

                # ★追加: 取得件数が上限(MAX_FIRST_PER_CYCLE)に達していた場合は
                #        バックログが残っている可能性が高いため、フル待機せず
                #        すぐ次のサイクルへ進む。上限未満なら在庫を捌き切ったと
                #        みなし、通常通りFIRST_LOOP_SLEEP_SEC待機する。
                if len(targets) < MAX_FIRST_PER_CYCLE:
                    time.sleep(FIRST_LOOP_SLEEP_SEC)

            except Exception:
                import traceback
                print("### FIRST LOOP ERROR ###", flush=True)
                traceback.print_exc()
                app.logger.error("### FIRST LOOP ERROR ###", exc_info=True)

                # ★追加：エラー内容をファイルにも記録（CMDのログが流れて消えても後から確認できるように）
                try:
                    os.makedirs(os.path.join(db_dir, "logs"), exist_ok=True)
                    log_path = os.path.join(db_dir, "logs", "first_error.log")
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write(f"\n[{datetime.datetime.now(JST).strftime('%Y-%m-%d %H:%M:%S')}] ERROR\n")
                        f.write(traceback.format_exc())
                        f.write("\n")
                except Exception:
                    pass

                # --- サイクル全体が失敗した場合も、ループ自体は継続させる ---
                time.sleep(5)


# --- ▼ SECTION 02: 1サイクル分のASIN処理（HOME価格は20件まとめ取り、例外は1件ごとに隔離） ▼ ---
def _country_code_of(cur_mkt, marketplace_id):
    cur_mkt.execute("""
        SELECT country_code
        FROM marketplaces
        WHERE marketplace_id = %s
        LIMIT 1
    """, (marketplace_id,))
    row = cur_mkt.fetchone()
    return row["country_code"] if row else None


def _run_first_cycle(app, targets, ASIN_SLEEP_SEC):
    # --- ① HOME/REGION の国コードを先にまとめて引く（まとめ取りを国ごとに束ねるため） ---
    conn_mkt = get_conn("a_marketplaces.db")
    try:
        cur_mkt = conn_mkt.cursor()
        for t in targets:
            t["cc_home"] = _country_code_of(cur_mkt, t["home_marketplace_id"])
            t["cc_region"] = _country_code_of(cur_mkt, t["region_marketplace_id"])
    finally:
        conn_mkt.close()

    # --- ② 同じ user_id・HOME国ごとに最大20件ずつ束ねる ---
    groups = {}
    for t in targets:
        groups.setdefault((t["user_id"], t["cc_home"]), []).append(t)

    for (user_id, cc_home), group in groups.items():
        for i in range(0, len(group), PRICING_BATCH_MAX):
            chunk = group[i:i + PRICING_BATCH_MAX]

            raws = {}
            cat_raws = {}
            if cc_home:
                asins = list(dict.fromkeys(t["asin"].strip().upper() for t in chunk))

                # --- HOME カタログ（searchCatalogItems・20件）。返事に無かった ASIN は None → 1件ずつ取り直す ---
                wait_for_catalog_batch_slot()
                print(f"<<< FIRST HOME CATALOG BATCH >>> "
                      f"{(datetime.datetime.utcnow() + timedelta(hours=9)).strftime('%Y-%m-%d %H:%M:%S')} "
                      f"user={user_id} country={cc_home} count={len(asins)}", flush=True)
                try:
                    cat_raws = prefetch_catalog_batch(
                        user_id=user_id, country_code=cc_home, scope="home", asins=asins,
                    )
                except Exception:
                    # まとめ取り自体が落ちた束は1件も処理せず、first_try_count も減らさずに次の周へ回す
                    import traceback
                    print(f"### FIRST CATALOG BATCH ERROR ### user={user_id} country={cc_home} asins={asins}", flush=True)
                    traceback.print_exc()
                    app.logger.error(
                        "### FIRST CATALOG BATCH ERROR ### user=%s country=%s",
                        user_id, cc_home, exc_info=True,
                    )
                    continue

                # --- HOME 価格（getItemOffersBatch・20件）。Amazon 上限（10秒に1回）を TTL・regioncheck と共通で守る ---
                wait_for_pricing_batch_slot()
                print(f"<<< FIRST HOME PRICING BATCH >>> "
                      f"{(datetime.datetime.utcnow() + timedelta(hours=9)).strftime('%Y-%m-%d %H:%M:%S')} "
                      f"user={user_id} country={cc_home} count={len(asins)}", flush=True)
                try:
                    raws = prefetch_pricing_batch(
                        user_id=user_id, country_code=cc_home, scope="home", asins=asins,
                    )
                except Exception:
                    # まとめ取り自体が落ちた束は1件も処理せず、first_try_count も減らさずに次の周へ回す
                    import traceback
                    print(f"### FIRST PRICING BATCH ERROR ### user={user_id} country={cc_home} asins={asins}", flush=True)
                    traceback.print_exc()
                    app.logger.error(
                        "### FIRST PRICING BATCH ERROR ### user=%s country=%s",
                        user_id, cc_home, exc_info=True,
                    )
                    continue

            for t in chunk:
                key = t["asin"].strip().upper()
                _run_first_item(app, t, raws.get(key), cat_raws.get(key), ASIN_SLEEP_SEC)


def _run_first_item(app, t, prefetched_raw, prefetched_catalog_raw, ASIN_SLEEP_SEC):
    try:
        cc_home = t["cc_home"]
        cc_region = t["cc_region"]

        # --- ▼ SECTION  firstで取得・updateする項目 ▼ ---


        # ★変更: HOMEカタログもまとめ取り済みの結果を渡す（None＝返事に無かった ASIN は従来どおり1件取得）
        update_home_catalog(user_id=t["user_id"], asin=t["asin"], country_code=cc_home,
                            prefetched_raw=prefetched_catalog_raw)



        # ★変更: HOME価格はまとめ取り済みの結果を渡す（API は呼ばない。国コードが引けない行だけ従来どおり1件取得）
        update_home_pricing(user_id=t["user_id"], asin=t["asin"], country_code=cc_home,
                            prefetched_raw=prefetched_raw)



        # 責務〇〇に移動の為解除中 # === ▼ firstでregion_pricingを１回は取得するためのコード ▼ ===
        # update_region_pricing(user_id=t["user_id"], asin=t["asin"], country_code=cc_region)


        update_listing_price(user_id=t["user_id"], asin=t["asin"], country_code=cc_region)
        # --- ▲ SECTION  firstで取得・updateする項目 ▲ ---

        # --- ★ SUCCESS判定：このリスティング自身のHOMEカタログ・価格が
        #     実際に書き込まれていれば即0（pricing_cacheはASIN単位の共有キャッシュで
        #     他ユーザー/他出品の取得結果が入っているだけの場合があり、
        #     このリスティング自身の取得成否の判定には使えないため使用しない） ---
        conn_success = get_conn(t["db"])
        try:
            cur_success = conn_success.cursor()
            cur_success.execute("""
                SELECT home_title, home_price
                FROM listed_items
                WHERE user_id = %s AND asin = %s
            """, (t["user_id"], t["asin"]))
            row_success = cur_success.fetchone()

            if row_success and (row_success["home_title"] or "").strip() and row_success["home_price"] is not None:
                cur_success.execute("""
                    UPDATE listed_items
                    SET first_try_count = 0
                    WHERE user_id = %s AND asin = %s
                """, (t["user_id"], t["asin"]))
                conn_success.commit()

                time.sleep(ASIN_SLEEP_SEC)
                return
        finally:
            conn_success.close()

        time.sleep(ASIN_SLEEP_SEC)

    # except Exception:
    except Exception as e:
        app.logger.error(
            "### FIRST ERROR ### asin=%s user_id=%s",
            t["asin"], t["user_id"], exc_info=True
        )
    #--------------------------

    conn3 = get_conn(t["db"])
    try:
        cur3 = conn3.cursor()
        cur3.execute("""
            UPDATE listed_items
            SET first_try_count =
                CASE
                    WHEN first_try_count > 0 THEN first_try_count - 1
                    ELSE 0
                END
            WHERE user_id = %s AND asin = %s
        """, (t["user_id"], t["asin"]))
        conn3.commit()
    finally:
        conn3.close()
