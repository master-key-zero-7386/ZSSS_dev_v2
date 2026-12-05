# ======================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ------------------------------------------------------
# ファイル名: amazon/adapters/foep_batch.py
# 目的: getFeaturedOfferExpectedPriceBatch（カートを取れる価格＝FOEP を自分の SKU 最大40件まとめて取得）
#   POST /batches/products/pricing/2022-05-01/offer/featuredOfferExpectedPrice
#   上限 0.033回/秒（30秒に1回）・1回40件（2026-12 公式ドキュメントで確認）
#   分析用（amazon/services/foep_service.py）。値段の計算には使わない。
#
#   1件ごとの返事の body:
#     offerIdentifier / featuredOfferExpectedPriceResults[ { featuredOfferExpectedPrice{listingPrice{amount,currencyCode}},
#       resultStatus, currentFeaturedOffer{price{listingPrice}}, competingFeaturedOffer{price{listingPrice}} } ] / errors
#   resultStatus: VALID_FOEP / NO_COMPETING_OFFER / OFFER_NOT_ELIGIBLE / OFFER_NOT_FOUND / ASIN_NOT_ELIGIBLE（今後増える可能性あり）
#   ※ 実際の返事で項目名の大文字小文字が違っても拾えるよう、読み取りは両方を見る。返事そのものも raw_json に残す
# ======================================================

import json

FOEP_BATCH_PATH = "/batches/products/pricing/2022-05-01/offer/featuredOfferExpectedPrice"
FOEP_ITEM_URI = "/products/pricing/2022-05-01/offer/featuredOfferExpectedPrice"
FOEP_BATCH_MAX = 40


def _get(d, *names):
    """d から names のどれかの項目を返す（amount / Amount のような表記ゆれ対策）"""
    if not isinstance(d, dict):
        return None
    for n in names:
        if n in d and d[n] is not None:
            return d[n]
    return None


def _amount(money):
    v = _get(money, "amount", "Amount")
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _offer_price(offer):
    """currentFeaturedOffer / competingFeaturedOffer の出品価格"""
    price = _get(offer, "price", "Price")
    return _amount(_get(price, "listingPrice", "ListingPrice"))


def _error_result(message, raw=None):
    return {"status": "ERROR", "foep": None, "currency": None,
            "current_featured_price": None, "competing_featured_price": None,
            "error": message, "raw": raw}


def parse_foep_body(body) -> dict:
    """1件分の body を読み取って {status, foep, currency, current_featured_price, competing_featured_price, error, raw}"""
    raw = json.dumps(body, ensure_ascii=False) if body is not None else None
    if not isinstance(body, dict):
        return _error_result("empty body", raw)

    errors = _get(body, "errors", "Errors")
    results = _get(body, "featuredOfferExpectedPriceResults", "FeaturedOfferExpectedPriceResults") or []
    if not results:
        if errors:
            first = errors[0] if isinstance(errors, list) and errors else {}
            return _error_result(f"{_get(first, 'code', 'Code')}: {_get(first, 'message', 'Message')}", raw)
        return _error_result("no result", raw)

    r = results[0] if isinstance(results[0], dict) else {}
    expected = _get(r, "featuredOfferExpectedPrice", "FeaturedOfferExpectedPrice")
    listing = _get(expected, "listingPrice", "ListingPrice")
    return {
        "status": (_get(r, "resultStatus", "ResultStatus") or "UNKNOWN"),
        "foep": _amount(listing),
        "currency": _get(listing, "currencyCode", "CurrencyCode"),
        "current_featured_price": _offer_price(_get(r, "currentFeaturedOffer", "CurrentFeaturedOffer")),
        "competing_featured_price": _offer_price(_get(r, "competingFeaturedOffer", "CompetingFeaturedOffer")),
        "error": None,
        "raw": raw,
    }


def fetch_foep_batch(parent_adapter, skus, marketplace_id: str) -> dict:
    """skus（最大40件）の FOEP をまとめて取得し {SKU: parse_foep_body の結果} を返す。
    まとめ取り全体が失敗したときは例外ではなく、全 SKU を status="BATCH_FAILED" にして返す
    （呼び出し側で「全体の失敗が続いたら止める」判断に使う）。"""
    skus = list(dict.fromkeys(s for s in skus if s))
    if not skus:
        return {}
    if len(skus) > FOEP_BATCH_MAX:
        raise ValueError(f"getFeaturedOfferExpectedPriceBatch は1回 {FOEP_BATCH_MAX} 件までです（{len(skus)} 件）")

    body = {
        "requests": [
            {"uri": FOEP_ITEM_URI, "method": "GET", "marketplaceId": marketplace_id, "sku": sku}
            for sku in skus
        ]
    }
    resp = parent_adapter.real_signed_request(
        method="POST",
        endpoint=FOEP_BATCH_PATH,
        host=parent_adapter.host,
        json=body,
    )

    if not isinstance(resp, dict) or not isinstance(resp.get("responses"), list):
        if isinstance(resp, dict) and resp.get("errors"):
            first = resp["errors"][0] if resp["errors"] else {}
            message = f"{first.get('code')}: {first.get('message')}"
        else:
            message = "invalid FOEP batch response"
        out = {}
        for sku in skus:
            r = _error_result(message, json.dumps(resp, ensure_ascii=False)[:2000] if resp is not None else None)
            r["status"] = "BATCH_FAILED"
            out[sku] = r
        return out

    out = {}
    for i, item in enumerate(resp["responses"]):
        if not isinstance(item, dict):
            continue
        sku = _get(item.get("request") or {}, "sku", "Sku", "SellerSKU")
        if not sku:
            ident = _get(item.get("body") or {}, "offerIdentifier", "OfferIdentifier")
            sku = _get(ident, "sku", "Sku", "sellerSku", "SellerSKU")
        if not sku and i < len(skus):
            sku = skus[i]
        if sku not in skus or sku in out:
            continue

        status_code = (item.get("status") or {}).get("statusCode")
        body_part = item.get("body")
        if isinstance(status_code, int) and status_code >= 400:
            errors = _get(body_part, "errors", "Errors") or []
            first = errors[0] if isinstance(errors, list) and errors else {}
            msg = f"HTTP {status_code} {_get(first, 'code', 'Code') or ''}: {_get(first, 'message', 'Message') or (item.get('status') or {}).get('reasonPhrase') or ''}"
            out[sku] = _error_result(msg.strip(), json.dumps(body_part, ensure_ascii=False) if body_part is not None else None)
        else:
            out[sku] = parse_foep_body(body_part)

    for sku in skus:
        if sku not in out:
            out[sku] = _error_result("no response for this SKU in batch")
    return out
