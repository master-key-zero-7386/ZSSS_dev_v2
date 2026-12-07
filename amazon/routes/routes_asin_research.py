# ==========================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ----------------------------------------------------------
# ファイル名: amazon/routes/routes_asin_research.py
# 目的: 分析タブ「ASIN リサーチ」の画面用 API（中身は amazon/services/asin_research_service.py）
#   出品・Pre には一切触れない。static/js/asin_research.js から呼ぶ
# ==========================================================

import traceback

from flask import Blueprint, Response, current_app, jsonify, request, session

from amazon.services import asin_research_service as svc

asin_research_bp = Blueprint("asin_research_bp", __name__)


def _uid():
    uid = session.get("user_id")
    return int(uid) if uid else None


def _err(msg, code=400):
    return jsonify({"status": "error", "message": msg}), code


def _wrap(fn):
    try:
        return jsonify({"status": "success", "data": fn()})
    except ValueError as e:
        return _err(str(e))
    except Exception:
        traceback.print_exc()
        return _err("エラーが発生しました（サーバーのログを見てください）", 500)


@asin_research_bp.route("/research/batches", methods=["GET"])
def research_batches():
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    return _wrap(lambda: {"batches": svc.list_batches(uid), "countries": svc.get_research_countries(uid)})


@asin_research_bp.route("/research/batches", methods=["POST"])
def research_create_batch():
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    body = request.get_json(silent=True) or {}
    return _wrap(lambda: svc.create_batch(uid, body.get("name"), body.get("country_code")))


@asin_research_bp.route("/research/batches/<int:batch_id>/delete", methods=["POST"])
def research_delete_batch(batch_id):
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    return _wrap(lambda: svc.delete_batch(uid, batch_id))


@asin_research_bp.route("/research/batches/<int:batch_id>/items", methods=["GET"])
def research_items(batch_id):
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)

    def _get():
        d = svc.get_items(uid, batch_id)
        unfetched = sum(1 for i in d["items"] if not i.get("fetched_at"))
        d["estimate_unfetched_min"] = svc.estimate_minutes(unfetched) if unfetched else 0
        d["estimate_all_min"] = svc.estimate_minutes(len(d["items"])) if d["items"] else 0
        return d
    return _wrap(_get)


@asin_research_bp.route("/research/batches/<int:batch_id>/import_history", methods=["POST"])
def research_import_history(batch_id):
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    body = request.get_json(silent=True) or {}
    return _wrap(lambda: svc.import_from_buyer_history(uid, batch_id, markets=body.get("markets") or [],
                                                       since=(body.get("since") or "").strip() or None))


@asin_research_bp.route("/research/batches/<int:batch_id>/import_csv", methods=["POST"])
def research_import_csv(batch_id):
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    f = request.files.get("file")
    if not f:
        return _err("CSV ファイルを選んでください")
    return _wrap(lambda: svc.import_from_csv(uid, batch_id, f.read()))


@asin_research_bp.route("/research/batches/<int:batch_id>/export", methods=["GET"])
def research_export(batch_id):
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    try:
        batch = svc.get_batch(uid, batch_id)
        if not batch:
            return _err("バッチが見つかりません", 404)
        text = svc.export_csv(uid, batch_id)
    except Exception:
        traceback.print_exc()
        return _err("書き出しでエラーが発生しました", 500)
    fname = f"asin_research_{batch['country_code']}_{batch_id}.csv"
    return Response(text.encode("utf-8"), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={fname}"})


@asin_research_bp.route("/research/batches/<int:batch_id>/fetch", methods=["POST"])
def research_fetch(batch_id):
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    body = request.get_json(silent=True) or {}
    try:
        started = svc.start_fetch(current_app._get_current_object(), uid, batch_id,
                                  only_unfetched=not body.get("all"))
    except ValueError as e:
        return _err(str(e))
    if not started:
        return _err("ほかのバッチを取得中です。終わるか停止してからにしてください", 409)
    return jsonify({"status": "success"})


@asin_research_bp.route("/research/batches/<int:batch_id>/stop", methods=["POST"])
def research_stop(batch_id):
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    if not svc.get_batch(uid, batch_id):
        return _err("バッチが見つかりません", 404)
    return jsonify({"status": "success", "data": {"stopping": svc.request_stop(batch_id)}})


@asin_research_bp.route("/research/batches/<int:batch_id>/recalc", methods=["POST"])
def research_recalc(batch_id):
    uid = _uid()
    if not uid:
        return _err("ログインしてください", 401)
    if svc.get_progress(batch_id).get("running"):
        return _err("取得中です。終わってからにしてください")
    return _wrap(lambda: svc.recalculate_batch(uid, batch_id))
