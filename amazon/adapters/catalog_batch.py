# ======================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ------------------------------------------------------
# ファイル名: amazon/adapters/catalog_batch.py
# 目的: searchCatalogItems（ASIN を最大20件指定）でカタログをまとめて取得する
#   1件ずつの getCatalogItem（GET /catalog/2022-04-01/items/{asin}）の代わり。上限はどちらも 2回/秒 なので、
#   リクエスト数は 1/20 になる。GET /catalog/2022-04-01/items?identifiers=...&identifiersType=ASIN
#   （2026-12 公式ドキュメントで確認：identifiers ≤20、pageSize ≤20・未指定だと10件）
#
#   返事の items[] の1件は、getCatalogItem の返事と同じ形（asin / attributes / images / summaries ...）。
#   戻り値は {ASIN: raw または None}。
#     - raw  : 1件ずつ取ったときと同じ形。update_*_catalog(prefetched_raw=raw) にそのまま渡す
#     - None : まとめ取りの返事に入っていなかった ASIN。まとめ取りでは「見つからない」ASIN が黙って
#              抜けるだけで、本当に無いのか一時的に抜けたのか区別できない。今は NOT_FOUND で永久停止に
#              しているので、None の ASIN は呼び出し側で今まで通り1件ずつ取り直し、そこで NOT_FOUND が
#              出たときだけ停止にする（抜けるのはまれなので回数はほとんど増えない）
#   ※ まとめ取り全体の失敗（429・通信失敗・400 等）は、全 ASIN を一時エラー（BATCH_FAILED）にして返す。
#     NOT_FOUND / InvalidInput と取り違えると20件まとめて停止になるため。
# ======================================================

CATALOG_SEARCH_PATH = "/catalog/2022-04-01/items"
CATALOG_BATCH_MAX = 20

# 1件ずつの取得（catalog_adapter_home / region）と同じ項目
CATALOG_INCLUDED_DATA = ["attributes", "images", "summaries", "salesRanks", "productTypes"]


def _temporary_error(message: str) -> dict:
    return {"errors": [{"code": "BATCH_FAILED", "message": message}]}


def fetch_catalog_items_batch(parent_adapter, asins, marketplace_id: str) -> dict:
    """asins（最大20件）のカタログをまとめて取得し {ASIN: raw or None} を返す。
    parent_adapter: AmazonAdapter（host を使う）"""
    asins = list(dict.fromkeys(a.strip().upper() for a in asins if a and a.strip()))
    if not asins:
        return {}
    if len(asins) > CATALOG_BATCH_MAX:
        raise ValueError(f"searchCatalogItems は1回 {CATALOG_BATCH_MAX} 件までです（{len(asins)} 件）")

    params = {
        "marketplaceIds": [marketplace_id],
        "identifiers": ",".join(asins),
        "identifiersType": "ASIN",
        "includedData": ",".join(CATALOG_INCLUDED_DATA),
        "pageSize": CATALOG_BATCH_MAX,   # 未指定だと10件しか返らない
    }

    resp = parent_adapter.real_signed_request(
        method="GET",
        endpoint=CATALOG_SEARCH_PATH,
        host=parent_adapter.host,
        params=params,
    )

    # --- まとめ取り全体の失敗：全件を一時エラーにする ---
    if not isinstance(resp, dict) or not isinstance(resp.get("items"), list):
        if isinstance(resp, dict) and resp.get("errors"):
            first = resp["errors"][0] if resp["errors"] else {}
            message = f"{first.get('code')}: {first.get('message')}"
        else:
            message = "invalid catalog batch response"
        err = _temporary_error(message)
        return {asin: err for asin in asins}

    # --- 1件ごとに振り分け（item.asin で対応付け。頼んでいない ASIN は無視） ---
    out = {asin: None for asin in asins}
    for item in resp["items"]:
        if not isinstance(item, dict):
            continue
        asin = (item.get("asin") or "").strip().upper()
        if asin in out and out[asin] is None:
            out[asin] = item
    return out
