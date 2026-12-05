# ==========================================
# ファイル名: amazon/background/settlement/settlement_loop.py
# 目的: 決済レポート（SP-API）を週1回自動で取得する常駐ループ
# ==========================================
#
# 1時間ごとに「直近の月曜 日本時間5:00 以降、まだ自動取得していないか」を見て、まだなら取得する。
# 中身は amazon/services/orbit_settlement_service.py（ボタンでの取得と同じ処理）。
# 対象国は起動モードで決まる（zsss=US/CA、atlas=AU、dev=取得しない）。失敗しても他の処理は止めない。

import time
import traceback

from amazon.services.orbit_settlement_service import run_weekly_auto_fetch_if_due

SETTLEMENT_LOOP_START_DELAY_SEC = 600.0  # 起動直後は TTL・first の立ち上がりを優先して少し待つ
SETTLEMENT_LOOP_SLEEP_SEC = 3600.0       # 1時間ごとに取得の要否を判定


# --- ▼ SECTION 01: エントリポイント ▼ ---
def run_settlement_loop(app):
    time.sleep(SETTLEMENT_LOOP_START_DELAY_SEC)
    while True:
        try:
            ran = run_weekly_auto_fetch_if_due(app.config.get("ZSSS_MODE", "dev"))
            if ran:
                print(f"[SETTLEMENT] weekly auto fetch done: {ran} user(s)")
        except Exception:
            print("[SETTLEMENT] weekly auto fetch ERROR")
            traceback.print_exc()
        time.sleep(SETTLEMENT_LOOP_SLEEP_SEC)
