# ==========================================
# ファイル名: amazon/core/stopped_users.py
# 目的: 無効にしたログインアカウント（user_login_accounts.status が 'active' 以外）の user_id を返す。
#       裏の処理（first_loop / first_regioncheck / TTL / カート集計 / 決済の自動取得）は、
#       ここで返った user_id を対象から外す。
#
# 他のユーザーを巻き込まないための決まり:
#   - 返すのは status が 'active' 以外と「はっきり書かれている」行の id だけ（NULL は有効扱い）
#   - 読み込みに失敗したら空のリストを返す（＝誰も止めない）。失敗で全員の処理が止まることはない
#   - SQL では必ず「user_id <> ALL(止めるIDの配列)」で外す。LIMIT より前で外すので、
#     止めたユーザーの行が件数の枠を占めて他のユーザーの TTL が遅れることもない
# ==========================================
from amazon.db import get_conn


def get_stopped_user_ids() -> list:
    try:
        conn = get_conn("a_user_login_accounts.db")
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT id
                FROM user_login_accounts
                WHERE status IS NOT NULL
                AND status <> 'active'
            """)
            return sorted({int(r["id"]) for r in cur.fetchall() if r["id"] is not None})
        finally:
            conn.close()
    except Exception as e:
        print(f"[stopped_users] read failed, nobody is skipped: {e}", flush=True)
        return []
