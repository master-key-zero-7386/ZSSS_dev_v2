# ==========================================
# ファイル名: scripts/recalc_listing_prices.py
# 目的: 出品中（LIVE）の出品価格を、今の仕入価格で一度まとめて計算し直す（応急処置）
#
# 2026-12-08: HOME Pricing で仕入価格が上がっても出品価格を計算し直していなかったため、
#   REGION Pricing の TTL が来るまで古い仕入価格の値段で出品が続き、赤字で売れた。
#   コードは ttl_loop で直したが、すでに安く出ている分はこれで一度に直す。
#
# 使い方（その環境のフォルダで、venv の python で）:
#   python scripts\recalc_listing_prices.py AU          … 計算し直す（Amazon に価格を送る）
#   python scripts\recalc_listing_prices.py AU --check  … 件数を数えるだけ（何も変えない）
#
# - 対象は status='listed' かつ listing_status='LIVE' の行だけ
# - 仕入価格を取り直した後に REGION を計算していない行（取り残されていそうな行）から先に回す
# - 1件ずつ update_listing_price を呼ぶ（TTL と同じ処理。価格取得の API は呼ばない）
# - 1件の失敗で止めない。途中で止めても（Ctrl+C）、もう一度動かせば最初から回り直すだけ
# ==========================================
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

from amazon.db import get_conn  # noqa: E402

SLEEP_SEC = 0.3   # Amazon へ続けて送りすぎないための間隔


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    check_only = "--check" in sys.argv
    if not args:
        print("使い方: python scripts\\recalc_listing_prices.py AU [--check]")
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

    for mp in mps:
        uid, mid = mp["user_id"], mp["marketplace_id"]
        conn = get_conn(f"a_{country_code.lower()}_listed_items.db")
        cur = conn.cursor()
        cur.execute("""
            SELECT asin
            FROM listed_items
            WHERE user_id = %s AND region_marketplace_id = %s
            AND status = 'listed' AND listing_status = 'LIVE'
            ORDER BY (COALESCE(h_pricing_ttl_at, '') > COALESCE(r_pricing_ttl_at, '')) DESC, asin
        """, (uid, mid))
        asins = [r["asin"] for r in cur.fetchall()]
        conn.close()

        print(f"[{country_code}] user {uid}: LIVE {len(asins)} 件", flush=True)
        if check_only:
            continue

        started = time.time()
        ok = err = 0
        for i, asin in enumerate(asins, 1):
            try:
                pricing.update_listing_price(user_id=uid, asin=asin, country_code=country_code)
                ok += 1
            except Exception as e:
                err += 1
                print(f"  ERROR {asin}: {e}", flush=True)
            if i % 100 == 0 or i == len(asins):
                mins = (time.time() - started) / 60
                print(f"  {i}/{len(asins)} 件（成功 {ok} / 失敗 {err}）{mins:.1f} 分", flush=True)
            time.sleep(SLEEP_SEC)

    print("終わりました", flush=True)


if __name__ == "__main__":
    main()
