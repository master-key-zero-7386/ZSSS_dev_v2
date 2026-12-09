# ======================================================
# Copyright (c) 2026 ZSSS
# All Rights Reserved.
# ------------------------------------------------------
# ファイル名: amazon/adapters/listings_items.py
# 目的: Amazon 正式listing用
# ======================================================

from amazon.adapters.amazon_adapter import AmazonAdapter
import json
from datetime import datetime, timezone, timedelta
from amazon.utils.brand_gate_store import save_brand_gate_result
import os
from amazon.db import get_conn

JST = timezone(timedelta(hours=9))

# --- SECTION 00: logテキスト出力 ---
LOG_DIR = "logs"  # 保存先フォルダ名(必要に応じて変更してな)

def write_log(message: str):
    """ログをコンソールに表示しつつ、日付ごとのtxtファイルにも追記する"""
    print(message, flush=True)

    os.makedirs(LOG_DIR, exist_ok=True)
    today_str = (datetime.utcnow() + timedelta(hours=9)).strftime('%Y%m%d')
    log_path = os.path.join(LOG_DIR, f"listing_log_{today_str}.txt")

    with open(log_path, "a", encoding="utf-8") as f:
        f.write(message + "\n")

# --- SECTION 01: Listings Items API（From：FIRST / ALL listing） ---
def put_listings_item(user_id, country_code, marketplace_id, seller_sku, asin, price, quantity, handling_time):
    adapter = AmazonAdapter(user_id, country_code=None, marketplace_id=marketplace_id)

    body = {
        "productType": "PRODUCT",
        "requirements": "LISTING_OFFER_ONLY",

        "attributes": {

            "merchant_suggested_asin": [
                {
                    "value": asin,
                    "marketplace_id": marketplace_id  
                }
            ],

            "condition_type": [
                {
                    "value": "new_new",
                    "marketplace_id": marketplace_id 
                }
            ],

            "purchasable_offer": [
                {
                    "marketplace_id": marketplace_id,   
                    "currency": adapter.account["currency"],  
                    # "audience": "ALL",  

                    "our_price": [
                        {
                            "schedule": [
                                {
                                    "value_with_tax": float(price) 
                                }
                            ]
                        }
                    ]
                }
            ],


            "fulfillment_availability": [
                {
                    "fulfillment_channel_code": "DEFAULT",
                    "quantity": int(quantity),
                    "lead_time_to_ship_max_days": int(handling_time)
                }
            ]
        }
    }
    
    # --- 出品APIチェック用 ---
    write_log(
        f"[{(datetime.utcnow() + timedelta(hours=9)).strftime('%H:%M:%S')}] [[LIST {country_code}]] UserID:{user_id} ASIN:{asin} PRICE:{price} QTY:{quantity} HT:{handling_time} SKU:{seller_sku} "
    )
    # --- 出品APIチェック用 ---ここまで 削除しない

    response = adapter.real_signed_request(
        "PUT",
        f"/listings/2021-08-01/items/{adapter.account['account_seller_id']}/{seller_sku}",

        params={
            "marketplaceIds": [marketplace_id],
        },
        json=body
    )

    # --- ▼ BrandGate保存（出品API直後） ▼ ---
    try:
        errors = response.get("errors") if isinstance(response, dict) else None
        status = "NG" if errors else "OK"

        # --- brand取得（listed_itemsから） ---
        conn_li = get_conn(f"a_{country_code.lower()}_listed_items.db")

        cur_li = conn_li.cursor()

        cur_li.execute("""
            SELECT region_brand
            FROM listed_items
            WHERE asin = %s
            AND user_id = %s
            LIMIT 1
        """, (asin, user_id))

        row_li = cur_li.fetchone()
        conn_li.close()

        brand = row_li["region_brand"] if row_li and row_li["region_brand"] else "UNKNOWN"

        # save_brand_gate_result(
        #     user_id=user_id,
        #     marketplace_id=marketplace_id,
        #     brand=brand,
        #     status=status,
        #     reason=str(errors) if errors else None
        # )

    except Exception as e:
        print("BrandGate save error:", e)

    return response

# --- SECTION 01-B: Listings Items API PATCH（価格だけ更新：TTL・手動の価格反映用） ---
# PUT は出品全体（数量込み）を上書きするため、売れて Amazon 側で減った在庫数を
# 毎回送り直して元に戻してしまう。既に出品が生きている SKU の価格更新はこちらを使い、
# 数量（fulfillment_availability）には触れない＝在庫数は Amazon 側の値を正とする。
def patch_listings_item_price(user_id, country_code, marketplace_id, seller_sku, asin, price):
    adapter = AmazonAdapter(user_id, country_code=None, marketplace_id=marketplace_id)

    body = {
        "productType": "PRODUCT",
        "patches": [
            {
                "op": "replace",
                "path": "/attributes/purchasable_offer",
                "value": [
                    {
                        "marketplace_id": marketplace_id,
                        "currency": adapter.account["currency"],
                        "our_price": [
                            {
                                "schedule": [
                                    {
                                        "value_with_tax": float(price)
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        ]
    }

    # --- 価格更新APIチェック用 ---
    write_log(
        f"[{(datetime.utcnow() + timedelta(hours=9)).strftime('%H:%M:%S')}] [[PRICE {country_code}]] UserID:{user_id} ASIN:{asin} PRICE:{price} SKU:{seller_sku} "
    )
    # --- 価格更新APIチェック用 ---ここまで 削除しない

    return adapter.real_signed_request(
        "PATCH",
        f"/listings/2021-08-01/items/{adapter.account['account_seller_id']}/{seller_sku}",
        params={
            "marketplaceIds": [marketplace_id],
        },
        json=body
    )

# --- SECTION 02: Delete Items API（From：ALL listing専用）SKU個別Delete ---
def delete_listings_item(user_id, country_code, marketplace_id, seller_sku):

    adapter = AmazonAdapter(user_id, country_code=country_code, marketplace_id=marketplace_id)

    # --- 削除APIチェック用 ---
    print(
    f"[{(datetime.utcnow() + timedelta(hours=9)).strftime('%H:%M:%S')}] [[DELETE {country_code}]] ID:{user_id} MP:{marketplace_id} SKU:{seller_sku}", flush=True)
    # --- 削除APIチェック用 ---ここまで 削除しない

    response = adapter.real_signed_request(
        "DELETE",
        f"/listings/2021-08-01/items/{adapter.account['account_seller_id']}/{seller_sku}?marketplaceIds={marketplace_id}"
    )

    return response

# --- SECTION 03: Delete Items API（From：Bulk Delete）：Inventory Feed ---
def delete_listings_feed(user_id, country_code, marketplace_id, sku_list):

    adapter = AmazonAdapter(user_id, country_code=country_code, marketplace_id=marketplace_id)

    # --- 削除Feedチェック用 ---
    print(
        f"[{(datetime.utcnow() + timedelta(hours=9)).strftime('%H:%M:%S')}] [[DELETE FEED {country_code}]] ID:{user_id} MP:{marketplace_id} SELLER:{adapter.account['account_seller_id']} COUNT:{len(sku_list)} SKU:{sku_list}", flush=True)
    # --- 削除Feedチェック用 ---ここまで 削除しない

    # --- ▼ Feed Document 作成 ▼ ---
    doc = adapter.real_signed_request(
        "POST",
        "/feeds/2021-06-30/documents",
        json={
            "contentType": "application/json"
        }
    )
    print("FEED_DOC_RESPONSE:", doc, flush=True)   # 一括処理確認ログ削除NG

    doc_data = doc
    feed_document_id = doc_data.get("feedDocumentId")
    upload_url = doc_data.get("url")


    # --- ▼ Feed Body 作成 ▼ ---
    messages = []
    msg_id = 1

    for sku in sku_list:

        # --- ▼ SKU正規化 ▼ ---
        if isinstance(sku, list):
            sku = sku[0]
        if isinstance(sku, str) and sku.startswith("["):
            sku = sku.strip("[]'\"")        

        messages.append({
            "messageId": msg_id,
            "operationType": "DELETE",
            "sku": sku
        })

        msg_id += 1


    feed_body = {
        "header": {
            "sellerId": adapter.account["account_seller_id"],
            "version": "2.0",
            "issueLocale": "en_US"
        },
        "messages": messages
    }

    # ★追加: 書類の作成に失敗していたら、ここで止める（中身の無いフィードを送らない）
    if not feed_document_id or not upload_url:
        raise RuntimeError(f"delete feed document not created: {doc}")

    # --- ▼ Feed Upload ▼ ---
    import requests

    upload_res = requests.put(
        upload_url,
        data=json.dumps(feed_body),
        headers={
            "Content-Type": "application/json"
        },
        timeout=120,
    )
    # ★追加: アップロード失敗を見逃すと、空のフィードが「送信成功」に見えてしまうため止める
    if upload_res.status_code >= 300:
        raise RuntimeError(f"delete feed upload failed: HTTP {upload_res.status_code}")


    # --- ▼ Feed Submit ▼ ---
    feed_submit = adapter.real_signed_request(
        "POST",
        "/feeds/2021-06-30/feeds",
        json={
            "feedType": "JSON_LISTINGS_FEED",
            "marketplaceIds": [marketplace_id],
            "inputFeedDocumentId": feed_document_id
        }
    )

    feed_id = feed_submit.get("feedId") if isinstance(feed_submit, dict) else None

    print("FEED ID:", feed_id, flush=True)  # 一括処理確認ログ削除NG

    # ★変更: ここで time.sleep(5) して feed status を GET していたが、取得結果は
    #        使わず捨てており（return は feed_submit）、一括削除リクエストを
    #        毎回5秒以上ブロックして「削除したのに一覧が固まる」原因になっていた。
    #        Feed処理はAmazon側で非同期に進むため、ここで待つ意味がない。削除。

    return feed_submit

# --- SECTION 04: Listings Items API Bulk（From：Bulk出品 / Pre listing）：Inventory Feed ---
def submit_listings_feed(user_id, country_code, marketplace_id, items):
    """
    items: [{ "seller_sku": str, "asin": str, "price": float, "quantity": int, "handling_time": int }, ...]
    """
    adapter = AmazonAdapter(user_id, country_code=country_code, marketplace_id=marketplace_id)

    # --- 出品Feedチェック用 ---
    print(
        f"[{(datetime.utcnow() + timedelta(hours=9)).strftime('%H:%M:%S')}] [[LIST FEED {country_code}]] ID:{user_id} MP:{marketplace_id} SELLER:{adapter.account['account_seller_id']} COUNT:{len(items)}", flush=True)
    # --- 出品Feedチェック用 ---ここまで 削除しない

    # --- ▼ Feed Document 作成 ▼ ---
    doc = adapter.real_signed_request(
        "POST",
        "/feeds/2021-06-30/documents",
        json={
            "contentType": "application/json"
        }
    )
    print("FEED_DOC_RESPONSE:", doc, flush=True)   # 一括処理確認ログ削除NG

    feed_document_id = doc.get("feedDocumentId")
    upload_url = doc.get("url")

    # --- ▼ Feed Body 作成 ▼ ---
    currency = adapter.account["currency"]
    messages = []
    msg_id = 1

    for item in items:
        messages.append({
            "messageId": msg_id,
            "sku": item["seller_sku"],
            "operationType": "UPDATE",
            "productType": "PRODUCT",
            "requirements": "LISTING_OFFER_ONLY",
            "attributes": {
                "merchant_suggested_asin": [
                    {
                        "value": item["asin"],
                        "marketplace_id": marketplace_id
                    }
                ],
                "condition_type": [
                    {
                        "value": "new_new",
                        "marketplace_id": marketplace_id
                    }
                ],
                "purchasable_offer": [
                    {
                        "marketplace_id": marketplace_id,
                        "currency": currency,
                        "our_price": [
                            {
                                "schedule": [
                                    {
                                        "value_with_tax": float(item["price"])
                                    }
                                ]
                            }
                        ]
                    }
                ],
                "fulfillment_availability": [
                    {
                        "fulfillment_channel_code": "DEFAULT",
                        "quantity": int(item["quantity"]),
                        "lead_time_to_ship_max_days": int(item["handling_time"])
                    }
                ]
            }
        })

        msg_id += 1

    feed_body = {
        "header": {
            "sellerId": adapter.account["account_seller_id"],
            "version": "2.0",
            "issueLocale": "en_US"
        },
        "messages": messages
    }

    # --- ▼ Feed Upload ▼ ---
    import requests

    requests.put(
        upload_url,
        data=json.dumps(feed_body),
        headers={
            "Content-Type": "application/json"
        }
    )

    # --- ▼ Feed Submit ▼ ---
    feed_submit = adapter.real_signed_request(
        "POST",
        "/feeds/2021-06-30/feeds",
        json={
            "feedType": "JSON_LISTINGS_FEED",
            "marketplaceIds": [marketplace_id],
            "inputFeedDocumentId": feed_document_id
        }
    )

    print("FEED ID:", feed_submit.get("feedId"), flush=True)  # 一括処理確認ログ削除NG

    return feed_submit

