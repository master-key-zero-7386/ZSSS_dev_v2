# ======================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ------------------------------------------------------
# ファイル名: amazon/adapters/pricing_batch.py
# 目的: getItemOffersBatch（最大20件の getItemOffers を1リクエストで取得）
#   TTL の値段の定期更新（HOME / REGION）用。1件ずつの getItemOffers（0.5回/秒）に対し、
#   まとめ取りは 0.1回/秒 × 20件 なので、リクエスト数は 1/20・取れる件数は最大4倍になる。
#   POST /batches/products/pricing/v0/itemOffers（2026-12 公式ドキュメントで確認）
#
#   戻り値は {ASIN: 1件ずつ取ったときと同じ形の raw}。呼び出し側（update_home_pricing /
#   update_region_pricing）は raw を受け取れば、今までと全く同じ処理（保存・判定・値段の計算）をする。
#   ※ まとめ取り全体の失敗（429・通信失敗・400 等）を各 ASIN の NOT_FOUND / InvalidInput と
#     取り違えると 20件まとめて TTL 停止になってしまうため、全体の失敗は一時エラー（BATCH_FAILED）に
#     置き換えて返す。1件ごとの 404/400 だけが恒久NG扱いになる。
# ======================================================

BATCH_PATH = "/batches/products/pricing/v0/itemOffers"
BATCH_MAX = 20

# 1件ごとの HTTP ステータス → 1件ずつ取ったときのエラーコード
#   404/400 は update_*_pricing 側で恒久NG（TTL停止）として扱われる。それ以外は一時エラー（次の周でやり直し）
_STATUS_TO_CODE = {400: "InvalidInput", 404: "NOT_FOUND", 429: "QuotaExceeded"}


def _temporary_error(message: str) -> dict:
    return {"errors": [{"code": "BATCH_FAILED", "message": message}]}


def fetch_item_offers_batch(parent_adapter, asins, marketplace_id: str) -> dict:
    """asins（最大20件）の getItemOffers をまとめて取得し {ASIN: raw} を返す。
    parent_adapter: AmazonAdapter（user_id / country_code / host を使う）"""
    asins = [a.strip().upper() for a in asins if a and a.strip()]
    if not asins:
        return {}
    if len(asins) > BATCH_MAX:
        raise ValueError(f"getItemOffersBatch は1回 {BATCH_MAX} 件までです（{len(asins)} 件）")

    body = {
        "requests": [
            {
                "uri": f"/products/pricing/v0/items/{asin}/offers",
                "method": "GET",
                "MarketplaceId": marketplace_id,
                "ItemCondition": "New",
            }
            for asin in asins
        ]
    }

    resp = parent_adapter.real_signed_request(
        method="POST",
        endpoint=BATCH_PATH,
        host=parent_adapter.host,
        json=body,
    )

    # --- まとめ取り全体の失敗（429・通信失敗・ブロック中・400 等）：全件を一時エラーにする ---
    if not isinstance(resp, dict) or not isinstance(resp.get("responses"), list):
        if isinstance(resp, dict) and resp.get("errors"):
            first = resp["errors"][0] if resp["errors"] else {}
            message = f"{first.get('code')}: {first.get('message')}"
        else:
            message = "invalid batch response"
        err = _temporary_error(message)
        return {asin: err for asin in asins}

    # --- 1件ごとに振り分け（request.Asin で対応付け。無ければ並び順） ---
    out = {}
    responses = resp["responses"]
    for i, item in enumerate(responses):
        if not isinstance(item, dict):
            continue
        asin = ((item.get("request") or {}).get("Asin") or "").strip().upper()
        if not asin:
            payload = (item.get("body") or {}).get("payload") or {}
            asin = (payload.get("ASIN") or "").strip().upper()
        if not asin and i < len(asins):
            asin = asins[i]
        if asin not in asins or asin in out:
            continue

        status_code = (item.get("status") or {}).get("statusCode")
        item_body = item.get("body") if isinstance(item.get("body"), dict) else {}

        if isinstance(status_code, int) and status_code >= 400:
            errors = item_body.get("errors") or []
            if not errors:
                code = _STATUS_TO_CODE.get(status_code) or (
                    "InternalFailure" if status_code >= 500 else f"HTTP_{status_code}"
                )
                errors = [{"code": code, "message": (item.get("status") or {}).get("reasonPhrase") or ""}]
            out[asin] = {"errors": errors}
        else:
            out[asin] = item_body

    # --- 結果が返ってこなかった ASIN は一時エラー（次の周でやり直し） ---
    for asin in asins:
        if asin not in out:
            out[asin] = _temporary_error("no response for this ASIN in batch")
    return out
