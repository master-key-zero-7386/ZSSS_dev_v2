# =====================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# -----------------------------------------------------
# ファイル名: amazon\routes\routes_blacklist.py
# 目的：ASINのブラックリストを追加・削除・取得するAPI
# =====================================================

from flask import Blueprint, request, jsonify, session
import os
import csv
import io
from amazon.db import get_conn
from io import TextIOWrapper
from datetime import datetime
from werkzeug.utils import secure_filename
from datetime import datetime
import threading
from amazon.routes.routes_pricing_v2 import delete_listings_item
from psycopg2.errors import UniqueViolation
from amazon.services.ttl_stop_service import apply_blacklist, clear_blacklist
from amazon.services.blacklist_service import get_word_blacklist, find_ng_word, NG_WORD_SCOPE_ALL

blacklist_bp = Blueprint("blacklist_bp", __name__)

# --- ▼ SECTION 01: country_code 正規チェック ▼ ---
def _validate_country_code(country_code: str) -> str:
    if not country_code:
        return None

    db_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "db",
        "a_marketplaces.db"
    )

    conn = get_conn("a_marketplaces.db")

    cur = conn.cursor()
    cur.execute("SELECT LOWER(country_code) FROM marketplaces")
    valid_country_codes = [r[0] for r in cur.fetchall()]
    conn.close()

    country_code = country_code.lower()
    return country_code if country_code in valid_country_codes else None

# BlackList機能 DB移行修正　保留　
# --- ▼ SECTION 02: ▼ ---
def _get_blacklist_db(country_code: str, target: str) -> str:

    country_code = (country_code or "").lower()

    if target == "brand":
        filename = f"a_{country_code}_blacklist_brand.db"
    elif target == "asin":
        filename = f"a_{country_code}_blacklist_asin.db"
    else:
        raise ValueError("invalid target")

    return filename 

# --- ▼ SECTION 03: CSV取り込み（ASIN / BRAND 同時） ▼ ---
@blacklist_bp.post("/blacklist/import")
def import_blacklist_csv():
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"status": "error", "message": "login required"}), 401

    country_code = request.form.get("country_code")
    if not country_code:
        return jsonify({"status": "error", "message": "country_code required"}), 400
    country_code = country_code.lower()
    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()

    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))

    row_mp = cur_m.fetchone()

    conn_m.close()

    if not row_mp:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    region_marketplace_id = row_mp["marketplace_id"]    

    file = request.files.get("file")
    if not file:
        return jsonify({"status": "error", "message": "CSV file required"}), 400

    # --- ▼ CSVリージョンチェック ▼ ---
    filename = secure_filename(file.filename)

    if not filename[:2].upper() == country_code.upper():
        return jsonify({
            "status": "error",
            "message": f"リージョンとファイル名が一致しません（リージョン={country_code.upper()}, ファイル={filename})"
        }), 400

    # CSV読み込み（Excel想定）
    stream = TextIOWrapper(file.stream, encoding="utf-8-sig")
    reader = csv.DictReader(stream)  

    rows = list(reader)

    if len(rows) <= 0:
        return jsonify({"status": "error", "message": "CSV is empty"}), 400

    asin_rows  = []
    brand_rows = []


    # --- CSV解析（A列で振り分け） ---
    for row in rows:

        if not row:
            continue

        type_col = (row.get("type") or "").replace("\u3000", "").strip().upper()
        value_col = (row.get("ASIN/BrandName") or "").strip()
        note_col  = (row.get("note") or "").strip()

        if not value_col:
            continue

        if type_col == "ASIN":
            asin_rows.append({"asin": value_col, "note": note_col})   # ←変換なし
        elif type_col == "BRAND":
            brand_rows.append({"brand": value_col, "note": note_col}) # ←変換なし

    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    db_dir = os.path.join(base_dir, "db", "blacklist")
    os.makedirs(db_dir, exist_ok=True)

    result = {
        "asin":  {"before": 0, "import": 0, "after": 0},
        "brand": {"before": 0, "import": 0, "after": 0},
    }

    # --- ASIN DB ---
    if asin_rows:

        asin_db = f"a_{country_code}_blacklist_asin.db"

        conn = get_conn(asin_db) 

        cur = conn.cursor()

        cur.execute("""
            SELECT COUNT(*) AS cnt
            FROM blacklist_asin
            WHERE user_id = %s
            AND region_marketplace_id = %s
        """, (user_id, region_marketplace_id))

        result["asin"]["before"] = cur.fetchone()["cnt"] 

        now_utc = datetime.utcnow().isoformat()

        try:
            for r in asin_rows:
                cur.execute("""
                    INSERT INTO blacklist_asin (user_id, region_marketplace_id, asin, note, created_at)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT(user_id,region_marketplace_id, asin)
                    DO UPDATE SET
                        note = excluded.note
                """, (user_id, region_marketplace_id, r["asin"], r["note"], now_utc))
            conn.commit()
        except Exception as e:
            conn.rollback()
            conn.close()
            return jsonify({"status": "error", "message": "ASIN upsert failed", "detail": str(e)}), 500

        cur.execute("""
            SELECT COUNT(*) AS cnt
            FROM blacklist_asin
            WHERE user_id = %s
            AND region_marketplace_id = %s
        """, (user_id, region_marketplace_id))

        result["asin"]["after"] = cur.fetchone()["cnt"]
        result["asin"]["import"] = result["asin"]["after"] - result["asin"]["before"]
        conn.close()

    # --- BRAND DB ---
    if brand_rows:

        brand_db = f"a_{country_code}_blacklist_brand.db"

        conn = get_conn(brand_db) 

        cur = conn.cursor()

        cur.execute("""
            SELECT COUNT(*) AS cnt
            FROM blacklist_brand
            WHERE user_id = %s
            AND region_marketplace_id = %s
        """, (user_id, region_marketplace_id))

        result["brand"]["before"] = cur.fetchone()["cnt"]  

        now_utc = datetime.utcnow().isoformat()

        try:
            for r in brand_rows:
                cur.execute("""
                    INSERT INTO blacklist_brand (user_id,region_marketplace_id, brand, note, created_at)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT(user_id, region_marketplace_id, brand)
                    DO UPDATE SET note = excluded.note
                """, (user_id, region_marketplace_id, r["brand"], r["note"], now_utc))
            conn.commit()
        except Exception as e:
            conn.rollback()
            conn.close()
            return jsonify({"status": "error", "message": "BRAND upsert failed", "detail": str(e)}), 500

        cur.execute("""
            SELECT COUNT(*) AS cnt
            FROM blacklist_brand
            WHERE user_id = %s
            AND region_marketplace_id = %s
        """, (user_id, region_marketplace_id))

        result["brand"]["after"] = cur.fetchone()["cnt"]
        result["brand"]["import"] = result["brand"]["after"] - result["brand"]["before"]
        conn.close()

    threading.Thread(
        target=apply_blacklist_update,
        args=(user_id, country_code),
        daemon=True
    ).start()


    return jsonify({
        "status": "success",
        "country_code": country_code,
        "asin": result["asin"],
        "brand": result["brand"],
    })

# --- ▼ SECTION 04: API：Brand一覧取得（UI用） ▼ ---
@blacklist_bp.get("/blacklist/brand/<country_code>")
def get_blacklist_brand(country_code):

    user_id = session.get("user_id")
    country_code = (country_code or "").lower()

    if not user_id or not country_code:
        return jsonify({"status": "error", "message": "invalid user or country_code"}), 400

    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()

    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))

    row_mp = cur_m.fetchone()
    conn_m.close()

    if not row_mp:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    region_marketplace_id = row_mp["marketplace_id"]

    db_name = _get_blacklist_db(country_code, "brand")

    conn = get_conn(db_name) 

    cur = conn.cursor()  

    try:
        cur.execute("""
            SELECT
                id,
                brand,
                note,
                created_at
            FROM blacklist_brand
            WHERE user_id = %s
            AND region_marketplace_id = %s
            ORDER BY created_at DESC
        """, (user_id, region_marketplace_id))

        rows = [
            {
                "id": r["id"],  
                "brand": r["brand"],
                "note": r["note"],
                "created_at": r["created_at"]
            }
            for r in cur.fetchall()
        ]

    finally:
        conn.close()

    return jsonify({
        "status": "success",
        "country_code": country_code,
        "count": len(rows),
        "rows": rows
    })

# --- ▼ SECTION 05: API：ASIN一覧取得（UI用） ▼ ---
@blacklist_bp.get("/blacklist/asin/<country_code>")
def get_blacklist(country_code):
    user_id = session.get("user_id")
    country_code = (country_code or "").lower()

    if not user_id or not country_code:
        return jsonify({"status": "error", "message": "invalid user or country_code"}), 400

    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()

    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))

    row_mp = cur_m.fetchone()
    conn_m.close()

    if not row_mp:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    region_marketplace_id = row_mp["marketplace_id"]

    db_name = _get_blacklist_db(country_code, "asin")

    conn = get_conn(db_name) 

    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT
                id,
                asin,
                note,
                created_at
            FROM blacklist_asin
            WHERE user_id = %s
            AND region_marketplace_id = %s
            ORDER BY created_at DESC
        """, (user_id, region_marketplace_id))

        rows = [
            {
                "id": r["id"], 
                "asin": r["asin"],
                "note": r["note"],
                "created_at": r["created_at"]
            }
            for r in cur.fetchall()
        ]

    finally:
        conn.close()

    return jsonify({
        "status": "success",
        "country_code": country_code,
        "count": len(rows),
        "rows": rows
    })

# --- ▼ SECTION 06: Blacklist更新API ▼ ---
@blacklist_bp.post("/blacklist/update")
def update_blacklist():
    data = request.get_json()

    user_id = session.get("user_id")
    country_code = (data.get("country_code") or "").lower()
    main = data.get("main")
    note = data.get("note")

    if not user_id or not country_code or not main:
        return jsonify({"status": "error"}), 400

    # brand or asin判定（簡易）
    main = (main or "").strip()
    target = (data.get("target") or "").lower()

    if target == "asin":
        table = "blacklist_asin"
        key = "asin"
        db_name = _get_blacklist_db(country_code, "asin")

    elif target == "brand":
        table = "blacklist_brand"
        key = "brand"
        db_name = _get_blacklist_db(country_code, "brand")

    else:
        return jsonify({"status": "error", "message": "invalid target"}), 400

    conn = get_conn(db_name)

    cur = conn.cursor()

    try:
        cur.execute(f"""
            UPDATE {table}
            SET {key} = %s, note = %s  
            WHERE id = %s AND user_id = %s
        """, (main, note, data.get("id"), user_id))

        conn.commit()
        cur.execute(f"SELECT {key} FROM {table} WHERE id = %s", (data.get("id"),))

    except UniqueViolation as e:
        conn.rollback()

        if table == "blacklist_asin":
            msg = "同じASINが既に存在しています"
        else:
            msg = "同じブランドが既に存在しています"

        return jsonify({
            "status": "error",
            "message": msg
        }), 400

    except Exception as e:
        conn.rollback()
        raise

    finally:
        conn.close()

    threading.Thread(
        target=apply_blacklist_update,
        args=(user_id, country_code),
        daemon=True
    ).start()

    return jsonify({"status": "ok"})

# --- ▼ SECTION 07: Blacklist削除API ▼ ---
@blacklist_bp.post("/blacklist/delete")
def delete_blacklist():
    data = request.get_json()

    user_id = session.get("user_id")
    country_code = (data.get("country_code") or "").lower()
    row_id = data.get("id")

    if not user_id or not country_code or not row_id:
        return jsonify({"status": "error"}), 400

    # brand / asin 判定
    # ※どっちでも id で削除できるからDBだけ分岐
    db_name_asin = _get_blacklist_db(country_code, "asin")
    db_name_brand = _get_blacklist_db(country_code, "brand")

    conn = get_conn(db_name_asin) 
    cur = conn.cursor()
    cur.execute("""
        DELETE FROM blacklist_asin
        WHERE id = %s AND user_id = %s
    """, (row_id, user_id))
    conn.commit()
    conn.close()

    conn = get_conn(db_name_brand) 
    cur = conn.cursor()
    cur.execute("""
        DELETE FROM blacklist_brand
        WHERE id = %s AND user_id = %s
    """, (row_id, user_id))
    conn.commit()
    conn.close()

    threading.Thread(
        target=apply_blacklist_update,
        args=(user_id, country_code),
        daemon=True
    ).start()

    return jsonify({"status": "ok"})

# --- ▼ SECTION 08: BlacklistCSV出力 ▼ ---
@blacklist_bp.get("/blacklist/export/<country_code>")
def export_blacklist(country_code):

    user_id = session.get("user_id")
    country_code = (country_code or "").lower()

    if not user_id or not country_code:
        return "error", 400

    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()

    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))

    row_mp = cur_m.fetchone()
    conn_m.close()

    if not row_mp:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    region_marketplace_id = row_mp["marketplace_id"]

    db_asin = _get_blacklist_db(country_code, "asin")
    db_brand = _get_blacklist_db(country_code, "brand")

    import csv
    from io import StringIO
    from flask import Response

    output = StringIO()
    output.write('\ufeff')  
    writer = csv.writer(output)

    # ヘッダー
    writer.writerow(["type", "ASIN/BrandName", "note"])

    # --- BRAND ---
    conn = get_conn(db_brand) 
    
    cur = conn.cursor()

    cur.execute("""
        SELECT brand, note FROM blacklist_brand
        WHERE user_id = %s
        AND region_marketplace_id = %s
    """, (user_id, region_marketplace_id))

    for r in cur.fetchall():
        writer.writerow(["BRAND", r["brand"], r["note"]])

    conn.close()

    # --- ASIN ---
    conn = get_conn(db_asin) 
    
    cur = conn.cursor()

    cur.execute("""
        SELECT asin, note FROM blacklist_asin
        WHERE user_id = %s
        AND region_marketplace_id = %s
    """, (user_id, region_marketplace_id))

    for r in cur.fetchall():
        writer.writerow(["ASIN", r["asin"], r["note"]])

    conn.close()

    output.seek(0)

    filename = f"{country_code}_blacklist_output.csv"

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": f"attachment;filename={filename}"
        }
    )

# --- ▼ SECTION 08.5: Blacklist CSV 初期テンプレート出力 ▼ ---
@blacklist_bp.get("/blacklist/template/<country_code>")
def export_blacklist_template(country_code):

    country_code = (country_code or "").upper()

    if not country_code:
        return "error", 400

    import csv
    from io import StringIO
    from flask import Response

    output = StringIO()
    output.write('﻿')
    writer = csv.writer(output)

    # ヘッダーのみ（インポート側が要求する固定フォーマット）
    writer.writerow(["type", "ASIN/BrandName", "note"])

    output.seek(0)

    filename = f"{country_code}_blacklist_sheet.csv"

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": f"attachment;filename={filename}"
        }
    )

# --- ▼ SECTION 09: ASIN/Brand単体追加  ▼ ---
@blacklist_bp.post("/blacklist/add")
def add_blacklist():
    from datetime import datetime

    data = request.get_json()

    user_id = session.get("user_id")
    country_code = (data.get("country_code") or "").lower()

    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()

    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))

    row_mp = cur_m.fetchone()
    conn_m.close()

    if not row_mp:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    region_marketplace_id = row_mp["marketplace_id"]

    main = (data.get("main") or "").strip()
    note = data.get("note")
    target = (data.get("target") or "").lower() 

    if not user_id or not country_code or not main or not target:
        return jsonify({"status": "error"}), 400

    # --- ▼ UIタブと完全一致 ▼ ---
    if target == "asin":
        table = "blacklist_asin"
        key = "asin"
        db_name = _get_blacklist_db(country_code, "asin")
    elif target == "brand":
        table = "blacklist_brand"
        key = "brand"
        db_name = _get_blacklist_db(country_code, "brand")
    else:
        return jsonify({"status": "error", "message": "invalid target"}), 400

    conn = get_conn(db_name) 
    cur = conn.cursor()

    try:
        cur.execute(f"""
            INSERT INTO {table} (user_id, region_marketplace_id, {key}, note, created_at)
            VALUES (%s, %s, %s, %s, %s)
        """, (user_id, region_marketplace_id, main, note, datetime.utcnow().isoformat()))

        conn.commit()

    except UniqueViolation:

        conn.rollback()

        return jsonify({
            "status": "error",
            "message": "既に登録されています"
        })

    except Exception as e:
        raise

    finally:
        conn.close()

    threading.Thread(
        target=apply_blacklist_update,
        args=(user_id, country_code),
        daemon=True
    ).start()

    return jsonify({"status": "ok"})


# --- ▼ SECTION 09-B: NGワード（一覧・追加・削除） ▼ ---
# JP側タイトルにワードが含まれていたら INACTIVE(NG_WORD)。
# 範囲は「共通」（region_marketplace_id='ALL'、この環境の全マーケット）か「マーケット別」。
# ※ ZSSS と ATLAS は DB が別なので、共通でも ATLAS 側には効かない（ATLASの画面で別途登録）。
def _get_region_marketplace_id(user_id, country_code):
    conn_m = get_conn("a_marketplaces.db")
    try:
        cur_m = conn_m.cursor()
        cur_m.execute("""
            SELECT marketplace_id
            FROM marketplaces
            WHERE user_id = %s
            AND LOWER(country_code) = %s
            LIMIT 1
        """, (user_id, (country_code or "").lower()))
        row_mp = cur_m.fetchone()
    finally:
        conn_m.close()
    return row_mp["marketplace_id"] if row_mp else None


def _get_user_country_codes(user_id):
    conn_m = get_conn("a_marketplaces.db")
    try:
        cur_m = conn_m.cursor()
        cur_m.execute("""
            SELECT DISTINCT LOWER(country_code) AS country_code
            FROM marketplaces
            WHERE user_id = %s AND country_code IS NOT NULL
        """, (user_id,))
        return [r["country_code"] for r in cur_m.fetchall()]
    finally:
        conn_m.close()


def _apply_blacklist_update_many(user_id, country_codes):
    """共通ワードの追加・削除は全マーケットに即時反映する。1国の失敗で他国を止めない。"""
    for cc in country_codes:
        try:
            apply_blacklist_update(user_id, cc)
        except Exception as e:
            print(f"apply_blacklist_update error: country={cc} error={e}")


@blacklist_bp.get("/blacklist/word/<country_code>")
def get_blacklist_word(country_code):
    user_id = session.get("user_id")
    country_code = (country_code or "").lower()

    if not user_id or not country_code:
        return jsonify({"status": "error", "message": "invalid user or country_code"}), 400

    region_marketplace_id = _get_region_marketplace_id(user_id, country_code)
    if not region_marketplace_id:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    conn = get_conn("a_blacklist_word.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, region_marketplace_id, word, note, created_at
            FROM blacklist_word
            WHERE user_id = %s
            AND region_marketplace_id IN (%s, %s)
            ORDER BY (region_marketplace_id = %s) DESC, created_at DESC
        """, (user_id, NG_WORD_SCOPE_ALL, region_marketplace_id, NG_WORD_SCOPE_ALL))
        rows = [
            {
                "id": r["id"],
                "scope": "all" if r["region_marketplace_id"] == NG_WORD_SCOPE_ALL else "market",
                "word": r["word"],
                "note": r["note"],
                "created_at": r["created_at"],
            }
            for r in cur.fetchall()
        ]
    finally:
        conn.close()

    return jsonify({
        "status": "success",
        "country_code": country_code,
        "count": len(rows),
        "rows": rows
    })


@blacklist_bp.post("/blacklist/word/add")
def add_blacklist_word():
    data = request.get_json() or {}

    user_id = session.get("user_id")
    country_code = (data.get("country_code") or "").lower()
    word = (data.get("word") or "").strip()
    note = data.get("note")
    scope = (data.get("scope") or "").lower()

    if not user_id or not country_code or not word or scope not in ("all", "market"):
        return jsonify({"status": "error", "message": "入力が不足しています"}), 400

    if scope == "all":
        region_marketplace_id = NG_WORD_SCOPE_ALL
    else:
        region_marketplace_id = _get_region_marketplace_id(user_id, country_code)
        if not region_marketplace_id:
            return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    conn = get_conn("a_blacklist_word.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO blacklist_word (user_id, region_marketplace_id, word, note, created_at)
            VALUES (%s, %s, %s, %s, %s)
        """, (user_id, region_marketplace_id, word, note, datetime.utcnow().isoformat()))
        conn.commit()
    except UniqueViolation:
        conn.rollback()
        return jsonify({"status": "error", "message": "既に登録されています"})
    finally:
        conn.close()

    targets = _get_user_country_codes(user_id) if scope == "all" else [country_code]
    threading.Thread(
        target=_apply_blacklist_update_many,
        args=(user_id, targets),
        daemon=True
    ).start()

    return jsonify({"status": "ok"})


def _get_country_code_by_marketplace(user_id, region_marketplace_id):
    conn_m = get_conn("a_marketplaces.db")
    try:
        cur_m = conn_m.cursor()
        cur_m.execute("""
            SELECT LOWER(country_code) AS country_code
            FROM marketplaces
            WHERE user_id = %s AND marketplace_id = %s
            LIMIT 1
        """, (user_id, region_marketplace_id))
        mp = cur_m.fetchone()
    finally:
        conn_m.close()
    return mp["country_code"] if mp else None


def _word_apply_targets(user_id, region_marketplace_id):
    """そのワードの範囲で反映が必要な国（共通なら全マーケット）。"""
    if region_marketplace_id == NG_WORD_SCOPE_ALL:
        return _get_user_country_codes(user_id)
    cc = _get_country_code_by_marketplace(user_id, region_marketplace_id)
    return [cc] if cc else []


@blacklist_bp.post("/blacklist/word/update")
def update_blacklist_word():
    """ワード・範囲・メモを編集。ワードか範囲が変わったら、変更前と変更後の両方の範囲に即時反映。"""
    data = request.get_json() or {}

    user_id = session.get("user_id")
    country_code = (data.get("country_code") or "").lower()
    row_id = data.get("id")
    word = (data.get("word") or "").strip()
    note = data.get("note")
    scope = (data.get("scope") or "").lower()

    if not user_id or not country_code or not row_id or not word or scope not in ("all", "market"):
        return jsonify({"status": "error", "message": "入力が不足しています"}), 400

    if scope == "all":
        new_mp = NG_WORD_SCOPE_ALL
    else:
        new_mp = _get_region_marketplace_id(user_id, country_code)
        if not new_mp:
            return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    conn = get_conn("a_blacklist_word.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT region_marketplace_id, word
            FROM blacklist_word
            WHERE id = %s AND user_id = %s
        """, (row_id, user_id))
        old = cur.fetchone()
        if not old:
            return jsonify({"status": "error", "message": "対象が見つかりません"}), 404

        cur.execute("""
            UPDATE blacklist_word
            SET word = %s, region_marketplace_id = %s, note = %s
            WHERE id = %s AND user_id = %s
        """, (word, new_mp, note, row_id, user_id))
        conn.commit()
    except UniqueViolation:
        conn.rollback()
        return jsonify({"status": "error", "message": "同じ範囲に同じワードが既に登録されています"})
    finally:
        conn.close()

    # メモだけの変更なら商品の再判定はしない
    if old["word"] != word or old["region_marketplace_id"] != new_mp:
        targets = []
        for cc in _word_apply_targets(user_id, old["region_marketplace_id"]) + _word_apply_targets(user_id, new_mp):
            if cc not in targets:
                targets.append(cc)
        threading.Thread(
            target=_apply_blacklist_update_many,
            args=(user_id, targets),
            daemon=True
        ).start()

    return jsonify({"status": "ok"})


@blacklist_bp.post("/blacklist/word/delete")
def delete_blacklist_word():
    data = request.get_json() or {}

    user_id = session.get("user_id")
    country_code = (data.get("country_code") or "").lower()
    row_id = data.get("id")

    if not user_id or not country_code or not row_id:
        return jsonify({"status": "error"}), 400

    conn = get_conn("a_blacklist_word.db")
    try:
        cur = conn.cursor()
        cur.execute("""
            DELETE FROM blacklist_word
            WHERE id = %s AND user_id = %s
            RETURNING region_marketplace_id
        """, (row_id, user_id))
        deleted = cur.fetchone()
        conn.commit()
    finally:
        conn.close()

    if not deleted:
        return jsonify({"status": "error", "message": "対象が見つかりません"}), 404

    if deleted["region_marketplace_id"] == NG_WORD_SCOPE_ALL:
        targets = _get_user_country_codes(user_id)
    else:
        # 消したワードのマーケットの国に反映する（画面で選択中の国とは限らないため）
        conn_m = get_conn("a_marketplaces.db")
        try:
            cur_m = conn_m.cursor()
            cur_m.execute("""
                SELECT LOWER(country_code) AS country_code
                FROM marketplaces
                WHERE user_id = %s AND marketplace_id = %s
                LIMIT 1
            """, (user_id, deleted["region_marketplace_id"]))
            mp = cur_m.fetchone()
        finally:
            conn_m.close()
        targets = [mp["country_code"]] if mp else [country_code]
    threading.Thread(
        target=_apply_blacklist_update_many,
        args=(user_id, targets),
        daemon=True
    ).start()

    return jsonify({"status": "ok"})


# --- ▼ SECTION 10: ブラックリスト即時反映 ▼ ---
def apply_blacklist_update(user_id, country_code):

    conn = get_conn(f"a_{country_code}_listed_items.db")

    cur = conn.cursor()

    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()

    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code.lower()))

    row_mp = cur_m.fetchone()
    conn_m.close()

    if not row_mp:
        conn.close()
        return

    region_marketplace_id = row_mp["marketplace_id"]    

    # --- ブランドブラック取得 ---
    brand_db = _get_blacklist_db(country_code, "brand")
    brand_ng_list = []

    # if os.path.exists(brand_db):
    conn_b = get_conn(brand_db)
    cur_b = conn_b.cursor()
    cur_b.execute(
        """
        SELECT brand
        FROM blacklist_brand
        WHERE user_id = %s
        AND region_marketplace_id = %s
        """,
        (user_id, region_marketplace_id)
    )
    brand_ng_list = [r["brand"].strip().lower() for r in cur_b.fetchall()] 
    conn_b.close()

    # --- ASINブラック取得 ---
    asin_db = _get_blacklist_db(country_code, "asin")
    asin_ng_list = []

    # if os.path.exists(asin_db):
    conn_a = get_conn(asin_db) 
    cur_a = conn_a.cursor()
    cur_a.execute(
        """
        SELECT asin
        FROM blacklist_asin
        WHERE user_id = %s
        AND region_marketplace_id = %s
        """,
        (user_id, region_marketplace_id)
    )
    asin_ng_list = [r["asin"] for r in cur_a.fetchall()]
    conn_a.close()

    # --- NGワード取得（共通 + このマーケット） ---
    ng_word_list = get_word_blacklist(user_id, region_marketplace_id)

    # --- 全件取得 ---
    cur.execute("""
        SELECT *
        FROM listed_items
        WHERE user_id = %s
        AND region_marketplace_id = %s
    """, (
        user_id,
        region_marketplace_id
    ))
    rows = cur.fetchall()

    for row in rows:

        asin = row["asin"]

        try:
            # --- ASINチェック ---
            asin_ng = asin in asin_ng_list

            # --- ブランドチェック ---
            brand_list = []

            if "home_brand" in row.keys() and row["home_brand"]:
                brand_list.append(row["home_brand"].strip().lower())

            if "region_brand" in row.keys() and row["region_brand"]:
                brand_list.append(row["region_brand"].strip().lower())

            brand_ng = any(
                ng == b
                for b in brand_list
                for ng in brand_ng_list
            )

            if asin_ng or brand_ng:

                # --- ▼ 判定のみ。書き込みはサービスに委譲 ▼ ---
                apply_blacklist(
                    user_id=user_id,
                    asin=asin,
                    marketplace_id=row["region_marketplace_id"],
                    sku=row["sku"],
                    reason="BLACKLIST",
                    country_code=country_code
                )

                if row["status"] == "listed":
                    # 取り下げ済み(REMOVED)には送らない。以前は毎回全件に delete を再送していて、
                    # ブラックリストを1件変えるたびに該当件数ぶんSP-APIを叩き429の原因になっていた。
                    # 循環importを避けるため関数内で読む（routes_pricing_v2 が先に読み込まれる）
                    from amazon.routes.routes_pricing_v2 import _ensure_amazon_offer_removed
                    _ensure_amazon_offer_removed(
                        user_id=user_id,
                        asin=asin,
                        country_code=country_code,
                        region_marketplace_id=row["region_marketplace_id"],
                    )

            elif find_ng_word(row.get("home_title"), ng_word_list):

                # --- ▼ NGワード該当：止めて、出品中なら取り下げ ▼ ---
                apply_blacklist(
                    user_id=user_id,
                    asin=asin,
                    marketplace_id=row["region_marketplace_id"],
                    sku=row["sku"],
                    reason="NG_WORD",
                    country_code=country_code
                )

                if row["status"] == "listed":
                    # 循環importを避けるため関数内で読む（routes_pricing_v2 が先に読み込まれる）
                    from amazon.routes.routes_pricing_v2 import _ensure_amazon_offer_removed
                    _ensure_amazon_offer_removed(
                        user_id=user_id,
                        asin=asin,
                        country_code=country_code,
                        region_marketplace_id=row["region_marketplace_id"],
                    )

            else:
                # --- ▼ ブラックリスト / NGワード理由だった場合のみ解除 ▼ ---
                if row["inactive_reason"] in ("BLACKLIST", "NG_WORD"):
                    clear_blacklist(
                        user_id=user_id,
                        asin=asin,
                        marketplace_id=row["region_marketplace_id"],
                        country_code=country_code
                    )

        except Exception as e:
            # --- ▼ 1件の失敗（SP-API通信エラー等）で残り全件の反映が
            #     止まらないよう、行単位で隔離する ▼ ---
            print(f"apply_blacklist_update row error: asin={asin} error={e}")
            continue

    conn.commit()
    conn.close()

# --- ▼ SECTION 11: 低閲覧数ASIN分析：ビジネスレポートCSV取込 ▼ ---
# セラセンから手動DLした「Detail Page Sales and Traffic」レポートを取り込む
# （GET_SALES_AND_TRAFFIC_REPORTのSP-APIアクセスは「ブランド分析」ロールが必要で、
#   ブランド登録していないリセラーアカウントでは使えないため手動運用にしている）
_ASIN_CHILD_HINTS = ["child", "子"]
_ASIN_PARENT_HINTS = ["parent", "親"]
_SESSION_INCLUDE_HINTS = ["session", "セッション"]
_SESSION_EXCLUDE_HINTS = ["percentage", "%", "率", "b2b", "mobile", "モバイル", "browser", "ブラウザ"]
_SESSION_PREFER_HINTS = ["total", "合計"]

def _find_asin_column(fieldnames):
    child_col = None
    generic_col = None

    for h in fieldnames:
        h_low = (h or "").strip().lower()
        if "asin" not in h_low:
            continue

        if any(hint in h_low for hint in _ASIN_CHILD_HINTS):
            child_col = child_col or h
        elif any(hint in h_low for hint in _ASIN_PARENT_HINTS):
            continue  # 親ASINは対象外
        else:
            generic_col = generic_col or h

    return child_col or generic_col

def _find_session_column(fieldnames):
    preferred_col = None
    fallback_col = None

    for h in fieldnames:
        h_low = (h or "").strip().lower()

        if not any(hint in h_low for hint in _SESSION_INCLUDE_HINTS):
            continue
        if any(hint in h_low for hint in _SESSION_EXCLUDE_HINTS):
            continue

        if any(hint in h_low for hint in _SESSION_PREFER_HINTS):
            preferred_col = preferred_col or h
        else:
            fallback_col = fallback_col or h

    return preferred_col or fallback_col

def _parse_report_csv(file_storage):
    raw = file_storage.stream.read().decode("utf-8-sig", errors="ignore")

    try:
        dialect = csv.Sniffer().sniff(raw.splitlines()[0])
        delimiter = dialect.delimiter
    except Exception:
        delimiter = "\t" if raw.splitlines()[0].count("\t") > raw.splitlines()[0].count(",") else ","

    reader = csv.DictReader(io.StringIO(raw), delimiter=delimiter)

    if not reader.fieldnames:
        raise ValueError("CSVのヘッダーが読み取れません")

    asin_col = _find_asin_column(reader.fieldnames)
    session_col = _find_session_column(reader.fieldnames)

    if not asin_col or not session_col:
        raise ValueError(
            f"ASIN列（子ASIN）またはセッション数列が見つかりません（検出したヘッダー: {reader.fieldnames}）"
        )

    sessions_by_asin = {}

    for row in reader:
        asin = (row.get(asin_col) or "").strip().upper()
        if not asin:
            continue

        sessions_raw = (row.get(session_col) or "0").replace(",", "").strip()

        try:
            sessions = int(float(sessions_raw)) if sessions_raw else 0
        except ValueError:
            sessions = 0

        sessions_by_asin[asin] = sessions

    return sessions_by_asin

@blacklist_bp.post("/blacklist/report_candidates/upload")
def upload_report_candidates():
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"status": "error", "message": "login required"}), 401

    country_code = (request.form.get("country_code") or "").lower()
    if not country_code:
        return jsonify({"status": "error", "message": "country_code required"}), 400

    file = request.files.get("file")
    if not file or file.filename == "":
        return jsonify({"status": "error", "message": "CSVファイルを選択してください"}), 400

    try:
        period_days = int(request.form.get("period_days") or 30)
        threshold = int(request.form.get("threshold") or 5)
        min_days_listed = int(request.form.get("min_days_listed") or 30)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "period_days / threshold / min_days_listed must be numbers"}), 400

    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()
    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))
    row_mp = cur_m.fetchone()
    conn_m.close()

    if not row_mp:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    region_marketplace_id = row_mp["marketplace_id"]

    try:
        sessions_by_asin = _parse_report_csv(file)
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400

    # --- 現在出品中のASINだけに絞る（登録から日が浅いものは除外） ---
    conn_li = get_conn(f"a_{country_code}_listed_items.db")
    cur_li = conn_li.cursor()
    cur_li.execute("""
        SELECT asin, created_at
        FROM listed_items
        WHERE user_id = %s
        AND region_marketplace_id = %s
        AND LOWER(status) = 'listed'
    """, (user_id, region_marketplace_id))

    now_dt = datetime.utcnow()
    listed_asins = []

    for r in cur_li.fetchall():
        created_at = r["created_at"]
        try:
            elapsed_days = (now_dt - datetime.fromisoformat(created_at)).days if created_at else None
        except ValueError:
            elapsed_days = None

        # created_atが無い/壊れている場合は対象外にはせず、経過日数チェックはスキップする
        if elapsed_days is not None and elapsed_days < min_days_listed:
            continue

        listed_asins.append(r["asin"])

    conn_li.close()

    overlap_asins = [asin for asin in listed_asins if asin in sessions_by_asin]

    # --- レポートに行が無いASIN＝セッション0件として扱う ---
    # （Amazonのビジネスレポートは期間中セッション0件のASINを行として出力しないため、
    #   「レポートに載っているASINだけ」を対象にすると本来一番見つけたい0件のASINが漏れる）
    candidates = [
        (asin, sessions_by_asin.get(asin, 0))
        for asin in listed_asins
        if sessions_by_asin.get(asin, 0) < threshold
    ]

    now_utc = datetime.utcnow().isoformat()

    conn = get_conn(f"a_{country_code}_report_candidate_asin.db")
    cur = conn.cursor()

    try:
        for asin, sessions in candidates:
            cur.execute("""
                INSERT INTO report_candidate_asin
                    (user_id, region_marketplace_id, asin, sessions, period_days, checked_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id, region_marketplace_id, asin)
                DO UPDATE SET
                    sessions = excluded.sessions,
                    period_days = excluded.period_days,
                    checked_at = excluded.checked_at
            """, (user_id, region_marketplace_id, asin, sessions, period_days, now_utc))
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"status": "error", "message": "取込に失敗しました", "detail": str(e)}), 500

    conn.close()

    return jsonify({
        "status": "success",
        "matched_asin_count": len(sessions_by_asin),
        "listed_asin_count": len(listed_asins),
        "overlap_count": len(overlap_asins),
        "candidate_count": len(candidates),
    })

# --- ▼ SECTION 14: 低閲覧数ASIN分析：候補一覧取得 ▼ ---
@blacklist_bp.get("/blacklist/report_candidates/<country_code>")
def get_report_candidates(country_code):
    user_id = session.get("user_id")
    country_code = (country_code or "").lower()

    if not user_id or not country_code:
        return jsonify({"status": "error", "message": "invalid user or country_code"}), 400

    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()
    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))
    row_mp = cur_m.fetchone()
    conn_m.close()

    if not row_mp:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    region_marketplace_id = row_mp["marketplace_id"]

    conn = get_conn(f"a_{country_code}_report_candidate_asin.db")
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT
                rc.id, rc.asin, rc.sessions, rc.period_days, rc.checked_at,
                li.created_at AS listed_created_at
            FROM report_candidate_asin rc
            LEFT JOIN listed_items li
                ON li.user_id = rc.user_id
                AND li.region_marketplace_id = rc.region_marketplace_id
                AND li.asin = rc.asin
            WHERE rc.user_id = %s
            AND rc.region_marketplace_id = %s
            ORDER BY rc.sessions ASC, rc.checked_at DESC
        """, (user_id, region_marketplace_id))

        rows = [
            {
                "id": r["id"],
                "asin": r["asin"],
                "sessions": r["sessions"],
                "period_days": r["period_days"],
                "checked_at": r["checked_at"],
                "listed_created_at": r["listed_created_at"],
            }
            for r in cur.fetchall()
        ]
    finally:
        conn.close()

    return jsonify({"status": "success", "country_code": country_code, "count": len(rows), "rows": rows})

# --- ▼ SECTION 15: 低閲覧数ASIN分析：選択ASINをブラックリスト登録 ▼ ---
@blacklist_bp.post("/blacklist/report_candidates/register")
def register_report_candidates():
    data = request.get_json() or {}

    user_id = session.get("user_id")
    country_code = (data.get("country_code") or "").lower()
    asins = data.get("asins") or []

    if not user_id or not country_code or not asins:
        return jsonify({"status": "error", "message": "invalid request"}), 400

    conn_m = get_conn("a_marketplaces.db")
    cur_m = conn_m.cursor()
    cur_m.execute("""
        SELECT marketplace_id
        FROM marketplaces
        WHERE user_id = %s
        AND LOWER(country_code) = %s
        LIMIT 1
    """, (user_id, country_code))
    row_mp = cur_m.fetchone()
    conn_m.close()

    if not row_mp:
        return jsonify({"status": "error", "message": "marketplace_id not found"}), 400

    region_marketplace_id = row_mp["marketplace_id"]

    now_utc = datetime.utcnow().isoformat()

    conn = get_conn(_get_blacklist_db(country_code, "asin"))
    cur = conn.cursor()

    try:
        for asin in asins:
            cur.execute("""
                INSERT INTO blacklist_asin (user_id, region_marketplace_id, asin, note, created_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (user_id, region_marketplace_id, asin)
                DO UPDATE SET note = excluded.note
            """, (user_id, region_marketplace_id, asin, "レポート最適化", now_utc))
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"status": "error", "message": "登録に失敗しました", "detail": str(e)}), 500

    conn.close()

    # --- 候補一覧からは削除（登録済みのため） ---
    conn_c = get_conn(f"a_{country_code}_report_candidate_asin.db")
    cur_c = conn_c.cursor()
    cur_c.execute("""
        DELETE FROM report_candidate_asin
        WHERE user_id = %s
        AND region_marketplace_id = %s
        AND asin = ANY(%s)
    """, (user_id, region_marketplace_id, asins))
    conn_c.commit()
    conn_c.close()

    threading.Thread(
        target=apply_blacklist_update,
        args=(user_id, country_code),
        daemon=True
    ).start()

    return jsonify({"status": "ok", "registered": len(asins)})
 
