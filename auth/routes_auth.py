# ==========================================
# ファイル名: auth/routes_auth.py
# 目的: 認証関連ルートのBlueprint
# ==========================================
from flask import Blueprint
from flask import render_template
from flask import request, jsonify, session, redirect, url_for
from functools import wraps

auth_bp = Blueprint("auth_bp", __name__)

# === ▼ パスワードの保存方式 ▼ ===
# 今の方式は werkzeug の generate_password_hash（ソルト付き）。
# 以前はソルトなしの SHA-256（16進64文字）で保存していた。古い方式のパスワードもそのまま使え、
# 次にログインした時に今の方式へ置き換える。
import hashlib
import os
import re
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash

PASSWORD_MIN_LENGTH = 8
_LEGACY_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def is_legacy_hash(stored):
    return bool(stored) and bool(_LEGACY_HASH_RE.match(stored))


def hash_password(password):
    return generate_password_hash(password)


def verify_password(password, stored):
    if not stored or not password:
        return False
    if is_legacy_hash(stored):
        return hashlib.sha256(password.encode()).hexdigest() == stored
    try:
        return check_password_hash(stored, password)
    except Exception:
        return False


def _now():
    return datetime.utcnow().isoformat()

# === ▼ login_required（全ルートで共通利用）▼ ===
def login_required(func):
    @wraps(func)
    def decorated_view(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("auth_bp.login_page"))
        return func(*args, **kwargs)
    return decorated_view
# === ▲ login_required（ここまで）▲ ===

@auth_bp.route("/login", methods=["GET"])
def login_page():
    if "user_id" in session:
        return redirect("/amazon/")
    return render_template("auth/login.html")

# === ▼ ログイン処理（a_user_login_accounts.db 使用） ▼ ===
@auth_bp.route("/login", methods=["POST"])
def login_auth():
    data = request.get_json()
    email = data.get("email", "").strip()
    password = data.get("password", "").strip()

    if not email or not password:
        return jsonify({"status": "error", "message": "メールまたはパスワードが未入力です"}), 400

    from amazon.db import get_conn
    conn = get_conn("a_user_login_accounts.db")
    cur = conn.cursor()

    # is_admin → role に修正済み。メールは大文字・小文字を区別しない
    cur.execute(
        "SELECT id, email, password_hash, role, status, enabled_country_codes, user_display_name "
        "FROM user_login_accounts WHERE LOWER(email) = LOWER(%s) ORDER BY id LIMIT 1",
        (email,)
    )

    row = cur.fetchone()

    if not row or not verify_password(password, row["password_hash"]):
        conn.close()
        return jsonify({"status": "error", "message": "メールまたはパスワードが違います"}), 401

    if (row["status"] or "active") != "active":
        conn.close()
        return jsonify({"status": "error", "message": "このアカウントは無効になっています"}), 403

    # 古い方式（ソルトなし SHA-256）のまま保存されていたら、今の方式に置き換える
    new_hash = hash_password(password) if is_legacy_hash(row["password_hash"]) else None
    try:
        if new_hash:
            cur.execute("UPDATE user_login_accounts SET password_hash = %s WHERE id = %s", (new_hash, row["id"]))
        cur.execute(
            "UPDATE user_login_accounts SET last_login_at = %s, last_ip = %s WHERE id = %s",
            (_now(), request.remote_addr, row["id"])
        )
        conn.commit()
    except Exception as e:
        # 記録に失敗してもログインは止めない
        conn.rollback()
        print(f"[login] record error user={row['id']}: {e}", flush=True)
    finally:
        conn.close()

    # --- ログイン成功 ---
    session["user_id"] = row["id"]
    session["is_admin"] = (row["role"] == "admin")
    session["enabled_country_codes"] = (row["enabled_country_codes"] or "").split(",") 
    session["user_display_name"] = row["user_display_name"]

    return jsonify({"status": "ok"})

@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"status": "logged_out"})   

# === ▼ 自分のパスワード変更（全員） ▼ ===
@auth_bp.route("/change_password", methods=["POST"])
def change_password():
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"status": "error", "message": "ログインしてください"}), 401
    data = request.get_json() or {}
    current = data.get("current_password") or ""
    new = data.get("new_password") or ""
    err = _password_error(new)
    if err:
        return jsonify({"status": "error", "message": err}), 400

    from amazon.db import get_conn
    conn = get_conn("a_user_login_accounts.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT password_hash FROM user_login_accounts WHERE id = %s", (user_id,))
        row = cur.fetchone()
        if not row or not verify_password(current, row["password_hash"]):
            return jsonify({"status": "error", "message": "今のパスワードが違います"}), 400
        cur.execute("UPDATE user_login_accounts SET password_hash = %s, updated_at = %s WHERE id = %s",
                    (hash_password(new), _now(), user_id))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"status": "ok"})


def _password_error(pw):
    if not pw or len(pw) < PASSWORD_MIN_LENGTH:
        return f"新しいパスワードは {PASSWORD_MIN_LENGTH} 文字以上にしてください"
    if pw != pw.strip():
        return "パスワードの最初と最後に空白は使えません"
    return None


# === ▼ ログインアカウント管理（管理者だけ） ▼ ===
# 削除はしない（出品・注文などのデータが全部アカウントIDにひもづいているため）。無効化で止める。
# 締め出し防止: 自分自身は無効化・一般への変更不可、有効な管理者が最低1人は残る。
# 無効化・権限・国の変更は、相手が次にログインした時から効く。
def _admin_only():
    if not session.get("user_id"):
        return jsonify({"status": "error", "message": "ログインしてください"}), 401
    if not session.get("is_admin"):
        return jsonify({"status": "error", "message": "管理者だけが使えます"}), 403
    return None


def _environment_country_codes(cur):
    cur_codes = set()
    cur.execute("SELECT DISTINCT UPPER(country_code) AS cc FROM marketplaces WHERE country_code IS NOT NULL")
    for r in cur.fetchall():
        cur_codes.add(r["cc"])
    return cur_codes


def _clean_countries(value):
    if isinstance(value, str):
        value = value.split(",")
    out = []
    for c in value or []:
        c = (c or "").strip().upper()
        if c and c not in out:
            out.append(c)
    return out


def _active_admin_count(cur, exclude_id=None):
    cur.execute("""
        SELECT COUNT(*) AS n FROM user_login_accounts
        WHERE role = 'admin' AND COALESCE(status, 'active') = 'active' AND id <> %s
    """, (exclude_id or -1,))
    return cur.fetchone()["n"]


@auth_bp.route("/accounts", methods=["GET"])
def list_accounts():
    denied = _admin_only()
    if denied:
        return denied
    from amazon.db import get_conn
    conn = get_conn("a_user_login_accounts.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, email, user_display_name, role, COALESCE(status, 'active') AS status,
                   enabled_country_codes, last_login_at, created_at
            FROM user_login_accounts
            ORDER BY id
        """)
        rows = [dict(r) for r in cur.fetchall()]
        env_codes = _environment_country_codes(cur)
        # 出品の件数（無効化・取り下げ・完全削除の確認に使う）
        cur.execute("""
            SELECT user_id,
                   COUNT(*) FILTER (WHERE status = 'listed') AS listed,
                   COUNT(*) FILTER (WHERE status = 'listed' AND UPPER(COALESCE(listing_status, '')) = 'LIVE') AS live
            FROM listed_items
            GROUP BY user_id
        """)
        counts = {r["user_id"]: r for r in cur.fetchall()}
    finally:
        conn.close()
    from amazon.services.account_removal_service import get_listing_job
    for r in rows:
        r["countries"] = _clean_countries(r.pop("enabled_country_codes") or "")
        c = counts.get(r["id"])
        r["listed_count"] = c["listed"] if c else 0
        r["live_count"] = c["live"] if c else 0
        r["listing_job"] = get_listing_job(r["id"])
    # 選べる国 = この環境のマーケット ＋ 既にどこかのアカウントに入っている国（消えないように）
    codes = set(env_codes)
    for r in rows:
        codes.update(r["countries"])
    return jsonify({
        "status": "ok",
        "accounts": rows,
        "country_codes": sorted(codes),
        "environment_country_codes": sorted(env_codes),
        "me": session.get("user_id"),
    })


def _validate_account_fields(data):
    email = (data.get("email") or "").strip()
    if not email or "@" not in email or " " in email:
        return None, "メールアドレスを正しく入れてください"
    role = data.get("role")
    if role not in ("admin", "user"):
        return None, "権限を選んでください"
    name = (data.get("user_display_name") or "").strip() or None
    countries = _clean_countries(data.get("countries"))
    return {"email": email, "role": role, "user_display_name": name, "countries": countries}, None


def _email_taken(cur, email, exclude_id=None):
    cur.execute("SELECT id FROM user_login_accounts WHERE LOWER(email) = LOWER(%s) AND id <> %s",
                (email, exclude_id or -1))
    return cur.fetchone() is not None


@auth_bp.route("/accounts", methods=["POST"])
def create_account():
    denied = _admin_only()
    if denied:
        return denied
    data = request.get_json() or {}
    fields, err = _validate_account_fields(data)
    if err:
        return jsonify({"status": "error", "message": err}), 400
    password = data.get("password") or ""
    err = _password_error(password)
    if err:
        return jsonify({"status": "error", "message": err.replace("新しいパスワード", "パスワード")}), 400

    from amazon.db import get_conn
    conn = get_conn("a_user_login_accounts.db")
    try:
        cur = conn.cursor()
        if _email_taken(cur, fields["email"]):
            return jsonify({"status": "error", "message": "そのメールアドレスはもう使われています"}), 400
        now = _now()
        cur.execute("""
            INSERT INTO user_login_accounts
                (email, password_hash, user_display_name, role, status, enabled_country_codes, created_at, updated_at)
            VALUES (%s, %s, %s, %s, 'active', %s, %s, %s)
            RETURNING id
        """, (fields["email"], hash_password(password), fields["user_display_name"], fields["role"],
              ",".join(fields["countries"]), now, now))
        new_id = cur.fetchone()["id"]
        conn.commit()
    finally:
        conn.close()
    return jsonify({"status": "ok", "id": new_id})


@auth_bp.route("/accounts/<int:account_id>/update", methods=["POST"])
def update_account(account_id):
    denied = _admin_only()
    if denied:
        return denied
    data = request.get_json() or {}
    fields, err = _validate_account_fields(data)
    if err:
        return jsonify({"status": "error", "message": err}), 400

    from amazon.db import get_conn
    conn = get_conn("a_user_login_accounts.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, role, COALESCE(status, 'active') AS status FROM user_login_accounts WHERE id = %s",
                    (account_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({"status": "error", "message": "アカウントが見つかりません"}), 404
        if fields["role"] != "admin" and row["role"] == "admin":
            if account_id == session.get("user_id"):
                return jsonify({"status": "error", "message": "自分自身を一般には変えられません"}), 400
            if row["status"] == "active" and _active_admin_count(cur, exclude_id=account_id) == 0:
                return jsonify({"status": "error", "message": "有効な管理者が1人もいなくなるので変えられません"}), 400
        if _email_taken(cur, fields["email"], exclude_id=account_id):
            return jsonify({"status": "error", "message": "そのメールアドレスはもう使われています"}), 400
        cur.execute("""
            UPDATE user_login_accounts
            SET email = %s, user_display_name = %s, role = %s, enabled_country_codes = %s, updated_at = %s
            WHERE id = %s
        """, (fields["email"], fields["user_display_name"], fields["role"], ",".join(fields["countries"]),
              _now(), account_id))
        conn.commit()
    finally:
        conn.close()
    # 自分の表示名は今の画面にもすぐ反映（権限・国は次のログインから）
    if account_id == session.get("user_id"):
        session["user_display_name"] = fields["user_display_name"]
    return jsonify({"status": "ok"})


@auth_bp.route("/accounts/<int:account_id>/password", methods=["POST"])
def reset_account_password(account_id):
    denied = _admin_only()
    if denied:
        return denied
    data = request.get_json() or {}
    password = data.get("password") or ""
    err = _password_error(password)
    if err:
        return jsonify({"status": "error", "message": err}), 400
    from amazon.db import get_conn
    conn = get_conn("a_user_login_accounts.db")
    try:
        cur = conn.cursor()
        cur.execute("UPDATE user_login_accounts SET password_hash = %s, updated_at = %s WHERE id = %s",
                    (hash_password(password), _now(), account_id))
        if cur.rowcount == 0:
            conn.rollback()
            return jsonify({"status": "error", "message": "アカウントが見つかりません"}), 404
        conn.commit()
    finally:
        conn.close()
    return jsonify({"status": "ok"})


@auth_bp.route("/accounts/<int:account_id>/status", methods=["POST"])
def set_account_status(account_id):
    denied = _admin_only()
    if denied:
        return denied
    status = (request.get_json() or {}).get("status")
    if status not in ("active", "disabled"):
        return jsonify({"status": "error", "message": "状態の指定が正しくありません"}), 400
    from amazon.db import get_conn
    conn = get_conn("a_user_login_accounts.db")
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, role FROM user_login_accounts WHERE id = %s", (account_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({"status": "error", "message": "アカウントが見つかりません"}), 404
        if status == "active":
            from amazon.services.account_removal_service import get_listing_job
            if get_listing_job(account_id).get("running"):
                return jsonify({"status": "error", "message": "出品の取り下げが終わるまで有効に戻せません"}), 400
        if status == "disabled":
            if account_id == session.get("user_id"):
                return jsonify({"status": "error", "message": "自分自身は無効にできません"}), 400
            if row["role"] == "admin" and _active_admin_count(cur, exclude_id=account_id) == 0:
                return jsonify({"status": "error", "message": "有効な管理者が1人もいなくなるので無効にできません"}), 400
        cur.execute("UPDATE user_login_accounts SET status = %s, updated_at = %s WHERE id = %s",
                    (status, _now(), account_id))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"status": "ok"})


# === ▼ 退会の後始末（無効にしたアカウントだけ。amazon/services/account_removal_service.py） ▼ ===
@auth_bp.route("/accounts/<int:account_id>/delete_listings", methods=["POST"])
def delete_account_listings(account_id):
    denied = _admin_only()
    if denied:
        return denied
    from amazon.services.account_removal_service import start_delete_listings, RemovalError
    try:
        start_delete_listings(account_id, session.get("user_id"))
    except RemovalError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    return jsonify({"status": "ok"})


@auth_bp.route("/accounts/<int:account_id>/purge", methods=["POST"])
def purge_account_route(account_id):
    denied = _admin_only()
    if denied:
        return denied
    data = request.get_json() or {}
    # 画面の2回目の確認で ID を打ってもらい、URL の ID と一致した時だけ消す（押し間違い・別の行の取り違え防止）
    if str(data.get("confirm_id") or "").strip() != str(account_id):
        return jsonify({"status": "error", "message": "確認の ID が一致しません"}), 400
    from amazon.services.account_removal_service import purge_account, RemovalError
    try:
        result = purge_account(account_id, session.get("user_id"))
    except RemovalError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    return jsonify({"status": "ok", "deleted_rows": result["deleted_rows"],
                    "backup_file": os.path.basename(result["backup_file"])})


# --- ユーザー権限を返すAPI（初期ロードで使用） ---
@auth_bp.route("/get_user_role", methods=["GET"])
def get_user_role():
    return jsonify({
        "status": "ok",
        "is_admin": session.get("is_admin", False),
        "enabled_country_codes": session.get("enabled_country_codes", []),
        "user_id": session.get("user_id")
    })

