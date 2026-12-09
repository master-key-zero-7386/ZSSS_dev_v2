# ==========================================
# ファイル名: amazon/services/account_removal_service.py
# 目的: 無効にしたログインアカウント（退会）の後始末。管理者の操作だけから呼ぶ。
#   - delete_listings: そのユーザーの出品（status='listed'）を Amazon から取り下げ、取り下げを送れた分だけ DB から消す
#   - purge_account:   そのユーザーのデータを全部書き出して保存してから、全部の表から消し、アカウントも消す
#
# ★他のユーザーを絶対に巻き込まない決まり（変えるときは必ず守る）
#   1. 対象は「無効（status が 'active' 以外）」で「操作している管理者本人ではない」アカウントだけ（_require_target）
#   2. 読む・消す SQL は全部「user_id = 対象ID」で絞る。対象IDは int に直したものだけを使う
#   3. 完全削除は1つのトランザクションで行い、消す前と後で「対象以外の行数」を表ごとに数え直す。
#      1件でも違えば全部取り消す（rollback）
#   4. 書き出しファイルの保存に失敗したら、何も消さない
#   5. Amazon への取り下げは、フィードの送信が成功した SKU だけ DB から消す（失敗した分は DB に残す）
# ==========================================
import json
import os
import threading
from datetime import datetime

from amazon.db import get_conn

REPO_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BACKUP_DIR = os.path.join(REPO_DIR, "backups")
FEED_CHUNK = 5000          # 1つの削除フィードに入れる SKU の上限

_lock = threading.Lock()
_listing_jobs = {}         # 対象ID → 出品取り下げの進み具合（メモリのみ。再起動で消える）


class RemovalError(Exception):
    pass


def _to_id(value) -> int:
    try:
        uid = int(value)
    except (TypeError, ValueError):
        raise RemovalError("アカウントIDが正しくありません")
    if uid <= 0:
        raise RemovalError("アカウントIDが正しくありません")
    return uid


def _require_target(target_id, operator_id) -> dict:
    """対象が存在し、無効で、操作している本人ではないことを確かめて、その行を返す"""
    uid = _to_id(target_id)
    if operator_id is not None and uid == int(operator_id):
        raise RemovalError("自分自身は対象にできません")
    conn = get_conn("a_user_login_accounts.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, email, role, status FROM user_login_accounts WHERE id = %s", (uid,))
        row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        raise RemovalError("アカウントが見つかりません")
    if (row["status"] or "active") == "active":
        raise RemovalError("先にアカウントを無効にしてください")
    return dict(row)


def _user_tables(cur) -> list:
    """user_id 列を持つ表（ログインアカウント表は除く）。環境ごとに表が違っても漏れないよう、その場で調べる"""
    cur.execute("""
        SELECT c.table_name
        FROM information_schema.columns c
        JOIN information_schema.tables t
          ON t.table_schema = c.table_schema AND t.table_name = c.table_name
        WHERE c.table_schema = current_schema()
        AND c.column_name = 'user_id'
        AND t.table_type = 'BASE TABLE'
        AND c.table_name <> 'user_login_accounts'
        ORDER BY c.table_name
    """)
    return [r["table_name"] for r in cur.fetchall()]


def _q(name: str) -> str:
    # 表名は information_schema から取ったものだけを使うが、念のため引用符で囲む
    return '"' + name.replace('"', '""') + '"'


# --- ▼ 画面用：件数 ▼ ---
def get_account_counts(target_id) -> dict:
    uid = _to_id(target_id)
    conn = get_conn("x")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT
                COUNT(*) FILTER (WHERE status = 'listed') AS listed,
                COUNT(*) FILTER (WHERE status = 'listed' AND UPPER(COALESCE(listing_status, '')) = 'LIVE') AS live,
                COUNT(*) AS all_items
            FROM listed_items
            WHERE user_id = %s
        """, (uid,))
        r = cur.fetchone()
        return {"listed": r["listed"], "live": r["live"], "all_items": r["all_items"]}
    finally:
        conn.close()


def get_listing_job(target_id) -> dict:
    with _lock:
        return dict(_listing_jobs.get(_to_id(target_id)) or {})


# --- ▼ 出品商品 Delete 実行 ▼ ---
def start_delete_listings(target_id, operator_id) -> dict:
    target = _require_target(target_id, operator_id)
    uid = target["id"]
    with _lock:
        job = _listing_jobs.get(uid)
        if job and job.get("running"):
            raise RemovalError("このアカウントの出品取り下げはもう動いています")
        _listing_jobs[uid] = {"running": True, "started_at": datetime.utcnow().isoformat(),
                              "results": [], "message": "取り下げ中..."}
    threading.Thread(target=_run_delete_listings, args=(uid,), daemon=True).start()
    return {"status": "started"}


def _run_delete_listings(uid: int):
    from amazon.services.listing_submit_service import bulk_delete_listing_item
    results = []
    try:
        conn = get_conn("a_marketplaces.db")
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT marketplace_id, country_code
                FROM marketplaces
                WHERE user_id = %s AND COALESCE(home_flag, 0) <> 1
                ORDER BY country_code
            """, (uid,))
            regions = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

        for reg in regions:
            mid, cc = reg["marketplace_id"], reg["country_code"]
            conn = get_conn("x")
            try:
                cur = conn.cursor()
                cur.execute("""
                    SELECT DISTINCT sku
                    FROM listed_items
                    WHERE user_id = %s AND region_marketplace_id = %s
                    AND status = 'listed' AND sku IS NOT NULL AND sku <> ''
                    ORDER BY sku
                """, (uid, mid))
                skus = [r["sku"] for r in cur.fetchall()]
            finally:
                conn.close()
            if not skus:
                results.append({"country": cc, "sent": 0, "deleted": 0, "error": None})
                continue

            sent = deleted = 0
            error = None
            for i in range(0, len(skus), FEED_CHUNK):
                chunk = skus[i:i + FEED_CHUNK]
                try:
                    resp = bulk_delete_listing_item(user_id=uid, country_code=cc, marketplace_id=mid, sku_list=chunk)
                    feed_id = resp.get("feedId") if isinstance(resp, dict) else None
                except Exception as e:
                    feed_id, resp = None, str(e)
                if not feed_id:
                    error = f"Amazon への取り下げの送信に失敗しました（{len(skus) - sent}件は DB に残しています）: {resp}"
                    break
                sent += len(chunk)
                # 送信できた分だけ DB から消す（必ず対象ユーザー・この国・この SKU に絞る）
                conn = get_conn("x")
                try:
                    cur = conn.cursor()
                    cur.execute("""
                        DELETE FROM listed_items
                        WHERE user_id = %s AND region_marketplace_id = %s
                        AND status = 'listed' AND sku = ANY(%s)
                    """, (uid, mid, chunk))
                    deleted += cur.rowcount
                    conn.commit()
                finally:
                    conn.close()
                print(f"[ACCOUNT_REMOVAL] delete feed user={uid} country={cc} feed={feed_id} count={len(chunk)}", flush=True)
            results.append({"country": cc, "sent": sent, "deleted": deleted, "error": error})
            with _lock:
                _listing_jobs[uid]["results"] = list(results)

        failed = [r for r in results if r["error"]]
        message = ("一部の国で失敗しました。もう一度実行してください" if failed
                   else f"取り下げを送りました（{sum(r['sent'] for r in results)}件）")
    except Exception as e:
        message = f"失敗しました: {e}"
        print(f"[ACCOUNT_REMOVAL] delete listings ERROR user={uid}: {e}", flush=True)
    with _lock:
        _listing_jobs[uid] = {**_listing_jobs.get(uid, {}), "running": False,
                              "finished_at": datetime.utcnow().isoformat(), "results": results, "message": message}


# --- ▼ アカウント完全削除 ▼ ---
def purge_account(target_id, operator_id) -> dict:
    target = _require_target(target_id, operator_id)
    uid = target["id"]
    with _lock:
        job = _listing_jobs.get(uid)
        if job and job.get("running"):
            raise RemovalError("出品の取り下げが動いている間は削除できません")

    conn = get_conn("x")
    try:
        cur = conn.cursor()
        tables = _user_tables(cur)

        # 1) 書き出し（失敗したら何も消さない）
        export = {"exported_at": datetime.utcnow().isoformat(), "user_id": uid, "tables": {}}
        cur.execute("""
            SELECT id, email, user_display_name, role, status, plan, enabled_country_codes, home_country_code,
                   last_login_at, created_at, updated_at
            FROM user_login_accounts WHERE id = %s
        """, (uid,))
        export["account"] = dict(cur.fetchone())
        for t in tables:
            cur.execute(f"SELECT * FROM {_q(t)} WHERE user_id = %s", (uid,))
            export["tables"][t] = [dict(r) for r in cur.fetchall()]
        os.makedirs(BACKUP_DIR, exist_ok=True)
        path = os.path.join(BACKUP_DIR, f"deleted_user_{uid}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(export, f, ensure_ascii=False, default=str)
        conn.rollback()   # ここまでは読んだだけ

        # 削除のトランザクションは REPEATABLE READ。他のユーザーの処理（TTL など）が同時に行を足しても
        # 消す前後の数え直しが同じ時点の見え方になり、「対象以外が変わったか」を正しく比べられる
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")

        # 2) 対象以外の行数（消す前）
        def others():
            snap = {}
            for t in tables:
                cur.execute(f"SELECT COUNT(*) AS n FROM {_q(t)} WHERE user_id IS DISTINCT FROM %s", (uid,))
                snap[t] = cur.fetchone()["n"]
            cur.execute("SELECT COUNT(*) AS n FROM user_login_accounts WHERE id <> %s", (uid,))
            snap["user_login_accounts"] = cur.fetchone()["n"]
            return snap

        before = others()

        # 3) 1つのトランザクションで消す（外部キーで順番が要る表は、後回しにして何周かでやり直す）
        deleted = {}
        pending = list(tables)
        for _ in range(len(tables) + 1):
            if not pending:
                break
            retry = []
            for t in pending:
                cur.execute("SAVEPOINT sp_purge")
                try:
                    cur.execute(f"DELETE FROM {_q(t)} WHERE user_id = %s", (uid,))
                    deleted[t] = cur.rowcount
                    cur.execute("RELEASE SAVEPOINT sp_purge")
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_purge")
                    retry.append(t)
            if len(retry) == len(pending):
                conn.rollback()
                raise RemovalError(f"消せない表がありました（何も消していません）: {', '.join(retry)}")
            pending = retry
        cur.execute("DELETE FROM user_login_accounts WHERE id = %s", (uid,))
        if cur.rowcount != 1:
            conn.rollback()
            raise RemovalError("アカウントを消せませんでした（何も消していません）")

        # 4) 対象以外の行数（消した後）。1つでも違えば全部取り消す
        after = others()
        if after != before:
            diff = {t: (before.get(t), after.get(t)) for t in set(before) | set(after) if before.get(t) != after.get(t)}
            conn.rollback()
            print(f"[ACCOUNT_REMOVAL] ABORT other users' rows changed: {diff}", flush=True)
            raise RemovalError("他のアカウントの行数が変わったため取り消しました（何も消していません）")

        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()

    with _lock:
        _listing_jobs.pop(uid, None)
    total = sum(deleted.values())
    print(f"[ACCOUNT_REMOVAL] purged user={uid} rows={total} backup={path}", flush=True)
    return {"status": "ok", "deleted_rows": total, "deleted_by_table": {k: v for k, v in deleted.items() if v},
            "backup_file": path}
