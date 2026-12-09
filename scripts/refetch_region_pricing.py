# ==========================================
# ファイル名: scripts/refetch_region_pricing.py
# 目的: 出品中の REGION の価格（出品先の他のセラーの値段）を、TTL を待たずに全部取り直す（応急処置）
#
# 2026-12-09: AU の REGION Pricing の TTL が2日だったため、他のセラーの値上げに追従できず、
#   さらに 0.5日に変えた後も取り残しが溜まっていた。これで一度に取り直して、出品価格も計算し直す。
#
# ★必ずアプリ（python app.py）を止めてから動かす。
#   価格のまとめ取り（getItemOffersBatch）は Amazon の上限が「アカウント全体で10秒に1回」。
#   アプリの TTL と同時に動かすと上限を超えて 429 になり、TTL 側もブロックされる。
#
# 使い方（その環境のフォルダで、venv の python で）:
#   python scripts\refetch_region_pricing.py AU          … 取り直す（Amazon に価格を送る）
#   python scripts\refetch_region_pricing.py AU --check  … 件数と所要時間の目安を出すだけ（何も変えない）
#
# - 対象は status='listed' の行（LIVE も取り下げ中も。値段次第で再出品・取り下げが決まるため）
# - REGION の価格を取ったのが古い順に回す
# - 20件ずつ getItemOffersBatch で取り、1件ずつ update_region_pricing に渡す（TTL と同じ処理。
#   その中で出品価格の計算と Amazon への送信まで行う）
# - まとめ取りの間隔は Pricing設定の ttl_batch_interval_sec_pricing（本番 12秒）
# - まとめ取りが失敗した束は 30秒おいて3回まで取り直し、だめならその束は飛ばす（その商品は何も変えない）
# - 途中で止めても（Ctrl+C）、もう一度動かせば「まだ古いもの」から続きになる
# ==========================================
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

from amazon.db import get_conn  # noqa: E402

RETRY = 3
RETRY_WAIT_SEC = 30


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    check_only = "--check" in sys.argv
    if not args:
        print("使い方: python scripts\\refetch_region_pricing.py AU [--check]")
        sys.exit(1)
    country_code = args[0].upper()

    conn = get_conn("a_marketplaces.db")
    cur = conn.cursor()
    cur.execute("""
        SELECT user_id, marketplace_id
        FROM marketplaces
        WHERE UPPER(country_code) = %s AND COALESCE(home_flag, 0) <> 1
    """, (country_code,))
    mps = [dict(r) for r in cur.fetchall()]
    conn.close()
    if not mps:
        print(f"{country_code} はこの環境のマーケットにありません")
        sys.exit(1)

    # 循環 import を避けるため app.py と同じ順で読む
    import amazon.routes.routes_pricing_v2 as pricing  # noqa: E402
    from amazon.background.common.background_common import get_ttl_batch_interval_sec_pricing  # noqa: E402
    from amazon.core.stopped_users import get_stopped_user_ids  # noqa: E402

    interval = get_ttl_batch_interval_sec_pricing()
    stopped = set(get_stopped_user_ids())
    batch_max = pricing.PRICING_BATCH_MAX if hasattr(pricing, "PRICING_BATCH_MAX") else 20

    for mp in mps:
        uid, mid = mp["user_id"], mp["marketplace_id"]
        if uid in stopped:
            print(f"[{country_code}] user {uid}: 無効のアカウントなので飛ばします", flush=True)
            continue
        conn = get_conn(f"a_{country_code.lower()}_listed_items.db")
        cur = conn.cursor()
        cur.execute("""
            SELECT asin, MIN(COALESCE(r_pricing_ttl_at, '')) AS last_at
            FROM listed_items
            WHERE user_id = %s AND region_marketplace_id = %s AND status = 'listed'
            AND asin IS NOT NULL AND asin <> ''
            GROUP BY asin
            ORDER BY last_at, asin
        """, (uid, mid))
        asins = [r["asin"].strip().upper() for r in cur.fetchall()]
        conn.close()

        batches = (len(asins) + batch_max - 1) // batch_max
        print(f"[{country_code}] user {uid}: 出品中 {len(asins)} ASIN / まとめ取り {batches} 回 / "
              f"間隔 {interval:.0f}秒 → 目安 約{batches * interval / 60:.0f}分", flush=True)
        if check_only:
            continue

        started = time.time()
        last_call = None
        ok = err = skipped = 0
        for b in range(batches):
            chunk = asins[b * batch_max:(b + 1) * batch_max]
            raws = None
            for attempt in range(1, RETRY + 1):
                if last_call is not None:
                    wait = interval - (time.monotonic() - last_call)
                    if wait > 0:
                        time.sleep(wait)
                last_call = time.monotonic()
                try:
                    raws = pricing.prefetch_pricing_batch(user_id=uid, country_code=country_code,
                                                          scope="region", asins=chunk)
                    break
                except Exception as e:
                    print(f"  まとめ取り失敗（{attempt}/{RETRY}）: {e}", flush=True)
                    if attempt < RETRY:
                        time.sleep(RETRY_WAIT_SEC)
            if raws is None:
                skipped += len(chunk)
                print(f"  この {len(chunk)} 件は飛ばしました（何も変えていません）", flush=True)
                continue

            for asin in chunk:
                try:
                    pricing.update_region_pricing(user_id=uid, asin=asin, country_code=country_code,
                                                  prefetched_raw=raws.get(asin))
                    ok += 1
                except Exception as e:
                    err += 1
                    print(f"  ERROR {asin}: {e}", flush=True)

            done = (b + 1) * batch_max if b + 1 < batches else len(asins)
            if (b + 1) % 5 == 0 or b + 1 == batches:
                mins = (time.time() - started) / 60
                print(f"  {done}/{len(asins)} 件（成功 {ok} / 失敗 {err} / 飛ばし {skipped}）{mins:.1f} 分", flush=True)

    print("終わりました", flush=True)


if __name__ == "__main__":
    main()
