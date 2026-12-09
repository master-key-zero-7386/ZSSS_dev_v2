# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

ZSSS Tools — a Flask web app for managing a cross-border Amazon reselling operation via the Amazon
Selling Partner API (SP-API). It handles multi-account/multi-marketplace catalog and pricing sync,
listing submission, blacklist management, shipping-rate calculation, and related DHL/PDF tooling.
Markets in use: JP (home) plus AU/US/SG/CA (target regions). UI and code comments are in Japanese.

This is a solo/small-team internal tool, not a published package — there is no test suite and no
linter/formatter config in the repo.

## Running the app

```bash
# one-time setup (creates ..\python_env\venv, i.e. a sibling of the repo folder, and installs requirements.txt)
setup_venv.bat

# run the dev server (activates the venv, then `python app.py`)
start_zsss_v2.bat
# equivalent manually:
python app.py [dev|zsss|atlas]
```

- The optional CLI arg (`dev`/`zsss`/`atlas`) selects which physical machine/environment is running
  and is stored in `app.config["ZSSS_MODE"]`; it's injected into every template as `zsss_mode`.
- The server listens on `0.0.0.0:5001` (see `app.py`), `debug=True`, `use_reloader=False` — the
  reloader is deliberately disabled because background threads are started once at process start.
- `update_requirements.bat` refreshes `requirements.txt` from the active venv via `pip freeze`.

There is no test runner, lint, or build/watch step configured — verify changes by running the app
and exercising the relevant route(s) in a browser, or by reading through the affected DB
queries/adapters directly.

## Architecture

### Entry point and startup sequence (`app.py`)

On `__main__`, in order: run `amazon.db_migrate.main()` to (re)create/patch DB schema, then start four
daemon background threads (`first`, `first_regioncheck`, `ttl`, `fx` — see below), attach a rotating
error log handler (`app_error.log`), then start Flask. All feature areas are registered as Blueprints
in `app.py` (amazon core, oauth, blacklist, dhl/pdf tools, csv import, listing, auth, account,
override_seller, admin/admin_market, api_raw_check, shipping, pricing_v2).

### `amazon/` — core module

- `routes/` — Flask blueprints, one per feature area (`routes.py` = marketplace/account master,
  `routes_listing.py`, `routes_pricing_v2.py`, `routes_catalog_v2.py`, `routes_admin.py` (exports
  both `admin_api_bp` and `admin_market_bp`), `routes_blacklist.py`, `routes_account.py`,
  `routes_oauth.py`, `routes_shipping.py`, `routes_override_seller.py`). Background loops call
  functions in these modules directly (e.g. `update_home_pricing`, `update_region_pricing`,
  `update_listing_price` from `routes_pricing_v2.py`) rather than going over HTTP.
  `routes_status_engine.py` lives in this folder but is not a blueprint — it's a pure helper
  (`evaluate_status`) for deriving a listing's ACTIVE/INACTIVE status from pricing rules.
- `amazon/csv_import.py` (registered as `csv_import_bp`, top-level `amazon/`, not under `routes/`) —
  CSV → ASIN/SKU import into `listed_items` tables. Assumes `db_migrate.py` has already created the
  target tables; does not create schema itself.
- `adapters/` — SP-API request adapters. Consistently split into **HOME** (seller's home
  marketplace, JP) vs **REGION** (the target foreign marketplace) variants, e.g.
  `catalog_adapter_home.py` / `catalog_adapter_region.py`, `pricing_adapter_home.py` /
  `pricing_adapter_region.py`. This home/region duality runs throughout the codebase (DB columns,
  TTL settings, background loop logic) — always check whether a change needs to apply to both sides.
- **Listing quantity (`update_listing_price` in routes_pricing_v2.py).** Normal items (出品数 OFF,
  `override_quantity` NULL) get a full PUT with `strategy_quantity` (1) on every TTL/refresh, so a
  sold-out offer comes back at the next cycle. Do NOT change this to price-only: AU runs on ATLAS
  with a separate DB, so ORBIT's 仕入済 relist can't reach it and AU items would stay at 0 forever.
  Only 出品数 ON items (`override_quantity` set) use the price-only PATCH (`patch_listings_item_price`),
  which leaves Amazon's decremented count alone. They're never relisted automatically (TTL, 仕入済,
  在庫0 OFF) — only when 出品数 is saved or turned OFF (`force_quantity`). ALL-Listing override routes
  must scope UPDATEs by `region_marketplace_id` (`_resolve_region_marketplace_id`), since
  `listed_items` holds every marketplace in one table.
- **仕入価格が変わったら出品価格をすぐ計算し直す** (`update_home_pricing` → `changed_region_marketplace_ids`,
  `ttl_loop._recalc_listing_after_home_change`). HOME Pricing used to only rewrite `home_price`; the listing price was
  recalculated only at the next REGION Pricing TTL (1–2 days later), so items whose JP price rose sold at a loss
  (2026-12-08 AU: 1,340 LIVE items would have been red). The recalculation uses the stored REGION offers (no extra
  pricing API calls). `scripts/recalc_listing_prices.py <CC> [--check]` re-prices every LIVE item once by hand.
- **重量区分 (`override_weight_class`) is per ASIN, not per marketplace.** Billable weight is the same
  wherever an item sells, so `update_shipping_override` writes every `listed_items` row of that ASIN and
  re-prices each country; CSV import copies an existing value to new rows of the same ASIN. (AU on ATLAS
  has its own DB, so it isn't reached from ZSSS.)
- **キャリア別サイズ上限 → INACTIVE(SIZE_LIMIT)** (`shipping_calc.CARRIER_LIMIT_FIELDS`). Pricing設定の
  「キャリア別サイズ上限設定」に EMS/FedEx/DHL それぞれ 最長辺・2番目の辺・最長辺+胴回り の上限を配送先国別に保存
  (`shipping_config` の国別行。EMSの最長辺/胴回りは旧カラム `max_longest_side_cm`/`max_length_plus_girth_cm`)。
  梱包補正(padding_cm)後の寸法で、どれか1つでも超えたら `update_listing_price` が必ず INACTIVE・理由 `SIZE_LIMIT`
  （手動固定価格でも例外なし）→ listed なら Amazon から取り下げ。空欄の上限は判定しない。長尺は FedEx/DHL で
  大きな追加料金（FedExは121cm超で最低18kg課金）や発送不可になるため（2026-11-26 ユーザー決定）。出品管理の
  「サイズ制限NGのみ」絞り込み（`ems_ng_only`）も同じ基準。
- **送料比率の上限 → INACTIVE(SHIP_RATIO)** (`shipping_calc.calc_ship_ratio` / `get_ship_ratio_limit`). Pricing設定の
  「送料比率の上限」（配送先国別、`shipping_config.ship_ratio_limit_enabled/percent`）。送料の合計（国際送料×(1+燃油)＋
  外注費＋その他経費）÷ 税抜の出品価格 が上限超えなら `update_listing_price` が INACTIVE（手動固定価格も例外なし）。
  SIZE_LIMIT と違い値段・為替次第で変わるので、下回れば次の計算で自動で戻る。OFF でも上限値は残す。AU で安くて重い商品が
  送料の上振れで赤字になるため（2026-12-04 ユーザー決定、目安 40%）。「対象件数を確認」は `/pricing/ship_ratio_preview`（読むだけ）。
- **ORBIT 送料検証** (`services/orbit_ship_check_service.py`). `orbit_orders.est_*` freezes the
  predicted shipping fee / billable weight / carrier the first time an order is calculated, so later
  rate-table or weight-class edits don't rewrite the baseline. Never recompute or overwrite `est_*` once
  `est_snapshot_at` is set. Agent sheet S列 (`agent_shipping_fee`) equals the raw rate-table price; T列 is
  all-in. Carrier names for 送料表 Carrier 1–3 live in `shipping_carrier_names` (default DHL/FedEx/EMS).
  New ORBIT row keys must go in `_RAW_SHEET_SKIP_KEYS`, or ZSSS_RAW columns shift and VLOOKUPs break.
- **ORBIT 決済レポート** (`services/orbit_settlement_service.py`, buttons in the 分析 tab's「利益分析」subtab). Sales/fees/net
  proceeds come only from Settlement Report Flat File V2 (`orbit_settlements` + `orbit_settlement_items`), fetched via
  SP-API (`GET_V2_SETTLEMENT_REPORT_DATA_FLAT_FILE_V2`, needs the 財務会計 role) or uploaded by hand (Seller Central
  wide format, API long format, or another environment's export). Each settlement is replaced whole by settlement-id,
  so re-imports never double-count; a settlement whose lines don't sum to its total is rejected. Lines join orders by
  `order_item_id`, so multi-item orders need no proration. API fetch runs per `ZSSS_MODE` (`SETTLEMENT_API_COUNTRIES`:
  zsss=US/CA, atlas=AU, dev=none) — never add AU to ZSSS; AU reaches ZSSS only as ATLAS's 決済データ書き出し file.
  getReportDocument allows ~1 call/min, so documents are downloaded 61s apart in a background thread without
  `user_id` (a 429 would otherwise block the user's other SP-API calls via guard_429). Besides the button,
  `background/settlement/settlement_loop.py` runs the same fetch once a week (Monday 05:00 JST; if the PC was off,
  on the next start), because the API only lists the last ~90 days and the button was easy to forget. Last result per
  user is in `orbit_settlement_auto_fetch`; a failure is recorded and waits for the next week (no hourly retries). The old Transactions-CSV import
  (`orbit_settlement_lines`) is gone; don't bring it back (it double-counted 保留→入金済み rows).
- **ORBIT 手数料見積り（AUは×1.21）** (`orbit_order_service.fetch_and_cache_fee_estimate`). Before a settlement arrives,
  発注管理's 利益率 uses item_price − getMyFeesEstimate. For AU (currency AUD) the API answers on the tax-exclusive price
  without GST on the fee, but Amazon charges commission on the GST-inclusive price plus 10% GST on the fee — the same rule
  `price_calculator` already uses (`r × (1+g)`). So AUD estimates are stored ×1.21 (`AU_FEE_ESTIMATE_MULTIPLIER`, checked
  against 131 settled orders: 122 within 1%; NZ buyers, 15% GST, come out ~4% low) with `fee_estimate_gst_adjusted = 1`
  so they're never multiplied twice. Old unflagged rows are fixed by db_migrate and after 手数料CSV import
  (`adjust_au_fee_estimates`). CA estimates already match settlements exactly — don't adjust them.
- **ORBIT 成分台帳** (`services/orbit_ingredient_service.py`, subtab「成分台帳」). Per-ASIN 成分 text (FDA
  ingredients, battery type like アルカリ電池) that the shipping agent needs in 備考. Ledger ASINs get the text
  auto-appended to 備考1 (`remarks`) on order import and on ledger edit/delete/sheet import, only for orders with
  `shipped_completed` ≠ 1 (same freeze rule as the ZSSS_RAW push). Like the bundle note, the appended text is
  remembered in `ingredient_remarks_auto` and found/replaced later — never touch hand-written remarks.
  説明 (e.g. 発送不可) shows as a red warning next to the 「成」 mark in 発注管理. Can be imported from the old
  「FDA&電池関係」 Google Sheet (header row located by the 「ASIN」 cell).
- **その他ツール「文書管理」** (`tools/doc_library_routes.py` + `static/js/doc_library.js`). Buyer-message
  templates (category + title + body), copied from the screen and pasted into Amazon messages. Stored only in
  each environment's DB (運用PC is the real one; it's also what's opened from outside). Export/import is JSON
  (not CSV — Excel re-saves mangle bodies); import upserts by (category name, title) and never deletes. The copy
  button falls back to `execCommand` because remote access over plain http has no `navigator.clipboard`.
  Each template can list 対象ASIN (`doc_templates.asins`, uppercase, newline-separated); 発注管理's 成 column then
  makes the 成分台帳 説明 (or a blue 「文」 mark) clickable and opens the template in a popup
  (`doc_template_ids` row key, in `_RAW_SHEET_SKIP_KEYS`). Importing an old export without `asins` keeps existing ASINs.
  英語マニュアル(PDF, ASIN/型番/JAN, multiple PDFs per item) is planned but parked until PDF storage is decided.
- **Pricing カテゴリ別手数料率 / カート取得状況** (`core/category_fee.py`, `services/buybox_stats_service.py`).
  Per-country table that swaps `amazon_fee_rate` / `min_profit_rate` for listings whose catalog productType is in the
  table **and the row is 適用 (`applied = 1`)**. There is no country-wide ON/OFF any more (2026-12-07 ユーザー決定;
  `pricing_category_fee_settings.enabled` is a leftover, rows were migrated from it once). Rows not applied and other
  types must price exactly as before, a country with no applied row skips the catalog lookup, and a failure in the lookup
  falls back to the normal rules — never let it stop pricing. The user applies rows themselves (CA on ZSSS, AU on ATLAS).
  Every save writes the changed rows to `pricing_category_fee_history` (add/delete/apply/unapply/change, with the actual
  at that time; view-only 「履歴を見る」), and `applied_at` is reset when a row starts being applied or its rate changes.
  The table has its own Pricing subtab (【基本設定】【カテゴリー別手数料率】【Price Check】). **The screen shows only numbers
  on the Amazon fee-table basis** — 決済の実績 is converted server-side (`to_setting_basis`, AU ÷1.21 because settlements
  show commission on the GST-inclusive price plus GST on the fee; add a divisor in `ACTUAL_TO_SETTING_DIVISOR` when a new
  market is added). Never put ÷1.21/GST explanations on screen; the raw rate is only a tooltip. 決済の実績 uses the last 90
  days (`CATEGORY_FEE_RECENT_DAYS`; older-only types show all-time marked 古い); the 分析 tab's 手数料率 stays all-time/raw.
  判定 per row: 低い (red, actual ≥ table + `gap_threshold`) > 変わったかも (orange, latest order's rate differs from the
  median — compared to the median, not the table, so a deliberately high rate like 8 → 8.5 doesn't alarm) > 高め (gray) > OK.
  `gap_threshold` is per country, display only. 「現在の計算」 shows the saved state (applied → table rate, else 基本設定).
  「決済の実績から追加」 offers only types not already in the table and appends them unapplied and unsaved — it must never
  overwrite existing rows. カート取得状況 counts Buy Box share of LIVE listings from `pricing_cache.region_offers_json`
  (no SP-API calls); `background/buybox/buybox_loop.py` records it once a day (JST) into `buybox_daily_stats`
  (`category_fee_enabled` there now means "any row applied").
  `update_listing_price` saves the rate it actually used into `listed_items.catfee_product_type / catfee_fee_rate /
  catfee_min_profit_rate` only when a category row was applied (NULL = 基本設定). Pre/ALL show an orange 「カテ 12%」 badge
  under 利益率 (hover: type, fee, min profit) and have a 「カテゴリー別手数料率のみ」 filter (`catfee_only`; Pre's
  filter-scoped bulk delete passes it too). The 出品情報 block is two columns via `window.renderListingInfoGrid`
  (`listing_common.js`): left = own side, right = region prices; label widths are fixed per column so the 「：」 line up
  — keep that when adding rows.
- **カートを取れる価格（FOEP）** (`services/foep_service.py`, `adapters/foep_batch.py`, `static/js/foep_stats.js`, in
  カート取得状況). Analysis only — never feeds pricing (2026-12-05 ユーザー決定: まず取得して分析). On a button press only,
  a background thread fetches `getFeaturedOfferExpectedPriceBatch` for every LIVE SKU, 40 per call, 31s apart (Amazon
  allows 1/30s; separate quota from pricing/catalog, so TTL is unaffected). Latest result per SKU goes into `foep_cache`;
  the screen classifies it against the current `listed_items` final/min price: A ≤FOEP, B min≤FOEP<final (値下げで取れる),
  C FOEP<min, D OFFER/ASIN_NOT_ELIGIBLE, E other. A whole-batch failure retries the same chunk 3 times, then stops.
  Progress is in memory only (restart loses it; saved rows stay).
- **ASIN リサーチ** (`services/asin_research_service.py`, `routes/routes_asin_research.py`, `static/js/asin_research.js`,
  分析 tab subtab). Analysis only, completely separate from listings (2026-12-07 ユーザー決定: Pre に入れると本当に出したい物と
  混ざるため): its own tables `asin_research_batches` / `asin_research_items`; never write `listed_items`, Pre,
  `pricing_cache` or `catalog_cache`, never list anything. A batch = name + target country (only countries in this
  environment's `marketplaces`; API calls use only this environment's account, same as TTL). ASINs come from バイヤー履歴
  (grouped per ASIN; market from the order_id prefix 1=US, 2/5=AU incl. NZ, 7=CA — ship country ignored; no buyer
  personal info copied) or CSV (ASIN only, or this tool's own export, so ZSSS's history can be moved to ATLAS). On a
  button press, a background thread fetches JP + target catalog/pricing 20 ASINs at a time through the shared
  `wait_for_*_batch_slot()` plus an extra wait after each call (`PRICING_EXTRA_WAIT_SEC`) so TTL keeps most of the
  pricing quota; one batch at a time per process; 停止 stops between chunks. A batch-wide failure retries 3 times then
  stops (saved rows stay, 「まだ取っていない分を取る」 resumes). The price math mirrors `update_listing_price` (HOME cost
  selection, region competitor selection, category fee, P_min/P_max, `decide_listing_price`, NG reasons incl. SIZE_LIMIT /
  SHIP_RATIO / blacklist / NG word / MAX_PRICE / COMPETITOR_RATIO); when that logic changes, update `calculate_item` too.
  「再計算」 redoes the math from stored values without API calls.
- `core/` — pricing business logic: `price_calculator.py`, `pricing_strategy.py`, `fx_rate.py`.
- `services/` — `blacklist_service.py`, `listing_submit_service.py`, `ttl_stop_service.py`.
- `background/` — long-running daemon loops started from `app.py`:
  - `first/first_loop.py`, `first/first_regioncheck.py` — initial/onboarding scan of newly listed
    items.
  - `ttl/ttl_loop.py`, `ttl/ttl_days.py` — periodic re-sync once an item's cached data expires (TTL
    thresholds and per-cycle limits are configurable via the `bg_scan_settings` DB table, columns
    defined in `db_migrate.py`).
    **Background pricing (TTL HOME/REGION, first_loop HOME, regioncheck REGION) is fetched 20 ASINs at a time**
    with `getItemOffersBatch` (`adapters/pricing_batch.py`, `prefetch_pricing_batch`), then each result goes
    through the unchanged per-ASIN path via `update_*_pricing(prefetched_raw=...)`. Amazon allows 0.1 batch/s
    per account (vs 0.5/s single), so every batch call must first go through
    `background_common.wait_for_pricing_batch_slot()` — one lock-protected start time shared by all three threads,
    spaced by `ttl_batch_interval_sec_pricing` (default 10s; production uses 12s). A whole-batch failure is turned
    into a temporary `BATCH_FAILED` per ASIN — never pass it through as per-ASIN `InvalidInput`/`NOT_FOUND`, which
    would TTL-stop all 20; a batch that raises is skipped whole (first_try_count untouched). Only 最新取得 still
    calls `getItemOffers` one by one; `ttl_sleep_sec_pricing` is now unused.
    **Background catalog (same three places) is fetched 20 ASINs at a time** with `searchCatalogItems`
    (`adapters/catalog_batch.py`, `routes_catalog_v2.prefetch_catalog_batch`, `pageSize=20` — default is 10), spaced
    by `wait_for_catalog_batch_slot()` (shared, 1s; Amazon allows 2/s). Each item is the same shape as a
    `getCatalogItem` response and goes through `update_*_catalog(prefetched_raw=...)`. An ASIN missing from the result
    comes back as `None` and must be re-fetched one by one (`prefetched_raw=None`) — never treat "missing" as
    NOT_FOUND, because NOT_FOUND permanently stops the listing (HOME_NOT_FOUND / REGION_NOT_FOUND).
    `ttl_sleep_sec_catalog` is now only the pause after such a one-by-one re-fetch.
  - `fx/fx_loop.py` — periodic currency exchange rate refresh (uses `FX_API_KEY` from `.env`).
  - `common/background_common.py` — shared helpers (e.g. discovering per-region `listed_items` DBs,
    API request pacing/sleep).
- `guard/` — SP-API error backoff: `guard_429.py` keeps an in-memory per-`(user_id, endpoint)`
  temporary block; `guard_404.py` permanently flags a specific ASIN (`api_stop_asin` column) as dead
  in the relevant `listed_items` table.
- `auth/token_manager.py` — SP-API LWA refresh-token handling (distinct from the top-level `auth/`
  Flask login blueprint).
- `spapi_client.py` — low-level AWS SigV4-style signed request builder for SP-API; picks
  `spapi_host` over `host` and derives the AWS region from the host string (`-na.`/`-eu.`/`-fe.`).
- **LWA client_id / client_secret = one pair per environment** (they belong to the app, not to a country; ZSSS and
  ATLAS are different apps with different pairs). `db.get_lwa_credentials()` reads the single row in
  `lwa_credentials_log`; it falls back to the per-country `marketplaces_master` columns only when that row is empty.
  The only writer is 管理者 >「全マーケットに反映して保存」(`update_credentials_all`, writes the log row and every master
  row). The per-row master save/insert never takes client_id/secret from the screen — don't add them back: on
  2026-12-09 ATLAS had a stale secret left in some rows, and when the old secret's 7-day grace after rotation ran out
  every HOME pricing call failed for 46 minutes. After rotating the secret in Amazon, re-save it the same day.
  `application_id` (OAuth authorize URL only) is still per-row and inconsistent (AU differs; ZSSS and ATLAS hold the
  same values) — verify against the developer console before relying on the OAuth button.
- `db.py` / `db_migrate.py` — see DB section below.

### Other top-level areas

- `auth/routes_auth.py` — session-based login (`session["user_id"]`), guarded by a `login_required`
  decorator; credentials are checked against the `a_user_login_accounts` table. Passwords are stored with werkzeug
  `generate_password_hash`; old unsalted SHA-256 hashes still work and are replaced on the next login. ☰ メニュー
  「パスワード変更」 for everyone; 管理者 > 「ログインアカウント」 (`static/js/login_accounts.js`) adds/edits/disables
  accounts. You can't disable or demote yourself, and at least one active admin must remain. Role/country changes
  apply from that account's next login. **Disabling also stops that user's background work at once**
  (`amazon/core/stopped_users.get_stopped_user_ids`, filtered in SQL *before* LIMIT in TTL ×4, first_loop,
  first_regioncheck, buybox, settlement — a read failure returns [] so nobody else is ever stopped). A disabled account
  gets 「出品商品 Delete 実行」 and 「アカウント完全削除」 (`services/account_removal_service.py`): listings go to Amazon as a
  delete feed and only SKUs whose feed was accepted are removed from the DB; purge writes every row to `backups/`
  (gitignored), then deletes `WHERE user_id = <target>` from every table that has user_id in ONE REPEATABLE READ
  transaction and rolls back if any other user's row count changed. Never loosen these guards.
- `api_check/a_api_scan_allcheck.py` — ad hoc SP-API connectivity/permission check endpoint.
- `tools/` — `dhl_routes.py` (DHL rate/label tooling), `pdf_routes.py`.
- `static/`, `templates/` — plain Jinja2 + vanilla JS, no frontend build step. JS files generally
  pair 1:1 with a template (e.g. `templates/pricing.html` + `static/js/pricing.js`).

### Database

- `amazon/db.py` is the single connection entry point (`get_conn(db_name)`). **The codebase has been
  fully migrated off SQLite and is Postgres-only** (via `PG_HOST` / `PG_PORT` / `PG_USER` /
  `PG_PASSWORD` / `PG_DATABASE` in `.env`); `get_conn()` always connects to the single Postgres
  database and ignores the `db_name` argument's file-path shape — `db_name` (e.g.
  `"a_marketplaces.db"`, `"a_<region>_listed_items.db"`) is now purely a legacy label kept for call-site
  readability, not an actual file path. All queries use `%s` placeholders (psycopg2 style). The old
  SQLite-vs-Postgres dual-mode branching (`ZSSS_DB_MODE`, `_resolve_db_path()`, `_get_sqlite_conn()`)
  and the one-off `sqlite_to_postgres.py` migration script have been removed now that the migration is
  complete.
- DB filenames in `db_name` arguments still follow the legacy `a_<region>_<purpose>.db` naming
  convention (from `reference/zsss_webフォルダ構成.txt`, back when each concern was a separate SQLite
  file) purely as a naming convention for readability — they no longer resolve to real files.
- `db_old/` is a snapshot of the pre-migration SQLite files kept for reference, not used by the app.

### Automated DB backup (per machine, local DB only)

- **The ZSSS production DB backup runs on the production PC, hostname `ZSSS-Panasonic`** (not on this
  dev machine, hostname `MAIN` — `MAIN`'s local Postgres DB is a near-empty dev/test DB with no real
  data; the backup task there was registered once by mistake on 2026-11-15, thinking `MAIN` was the
  operations PC, then disabled the same day once the mistake was caught). The repo (`C:\zsss\zsss_web`)
  is shared identically across machines via `git pull`, but each machine has its **own physically
  separate local Postgres DB**, configured by that machine's own local `.env` — always check which
  machine a backup/DB task is actually targeting, never assume from the repo path alone.
- `scripts/backup_db.ps1` runs `pg_dump` (custom format, `-F c`) against the Postgres DB described in
  that machine's own `.env` and writes a timestamped `zsss_backup_<yyyyMMdd_HHmmss>.dump` file to
  `H:\マイドライブ\ZSSS_backup\` (a Google Drive-synced folder shared across this Google account's
  machines), so backups leave the machine automatically. DB credentials are read from `.env` at run
  time (never hardcoded); the script sets/clears `PGPASSWORD` for the `pg_dump` call only. Every run
  appends to `H:\マイドライブ\ZSSS_backup\backup_log.txt`.
- On success it also deletes backups older than 30 days (`-RetentionDays` param) from that same folder,
  so the folder doesn't grow forever; a failed dump is deleted and no rotation happens that run, so a
  bad run can't quietly erase good history.
- Registered on `ZSSS-Panasonic` as Windows Task Scheduler task **`ZSSS_DB_Backup`**, daily at 04:30,
  running as the logged-in Windows user (`Interactive` logon type) — required because the `H:` Google
  Drive mapping only exists in that user's desktop session, not for `SYSTEM`/background logons. This
  means the backup only runs if that PC is logged in to that user session at 04:30; it will not run
  while fully logged out or on the lock screen's own background session. An older, broken task of the
  same name (pointing at a long-deleted `C:\zsss_web_v2\backup_db.bat`, failing since 2026-06-12) was
  found occupying the name on `ZSSS-Panasonic` and was deleted (admin rights) before registering this
  one; its old definition was exported to `C:\zsss\old_task_ZSSS_DB_BACKUP_20261115.xml` for reference.
- To restore: `pg_restore -h <host> -U <user> -d <database> --clean <dump file>`.
- Because `H:\マイドライブ\ZSSS_backup\` is shared across machines on the same Google Drive account,
  it may also contain small (~6.5MB) dumps from `MAIN`'s near-empty dev DB (e.g. from 2026-11-09〜15,
  before that task was disabled) mixed in with the real ~115MB+ production dumps — harmless (distinct
  timestamped filenames, no overwrite risk), and they roll off automatically after 30 days.
- **ATLAS機（別PC、リポジトリは同じだがローカルのフォルダ名は `atlas_web`）も 2026-11-09 に同じ仕組みで対応済み**:
  同じ `scripts/backup_db.ps1` を `-BackupDir "H:\マイドライブ\ATLAS_backup"` 付きで実行し、タスク名も
  **`ATLAS_DB_Backup`**（`ZSSS_DB_Backup`とは別名）で Windows タスクスケジューラに登録済み（毎日04:30、
  `Interactive`ログオン）。保存先フォルダを `ZSSS_backup` と分けているのは、ダンプファイル名自体が
  `zsss_backup_<timestamp>.dump`のまま（スクリプト側でprefixが固定）で区別がつかないため ——
  フォルダを見れば迷わず区別できるようにした。登録に使った正確なコマンドは、このファイルの
  git履歴（2026-11-09前後のコミット）か、このバックアップを最初に設定したセッションの会話を参照。

### 本番DBを読み取り専用で見る（開発PC → 運用PC2台）

Dev PCs can query the two production DBs (ZSSS operating PC and the ATLAS machine) **read-only**, for checks
like "is pricing still running", "when did errors start", "are IDs consistent across countries".
- Network: Tailscale (both `*_RO_HOST` values are Tailscale 100.x addresses). The dev PC must be logged in.
- `.env` (gitignored) holds 10 extra lines: `ZSSS_RO_HOST/PORT/USER/DATABASE/PASSWORD` and the same with `ATLAS_RO_`.
  These are read-only DB users. When setting up another PC, **append** these 10 lines to that PC's own `.env`
  (don't overwrite it — `PG_*` there is that PC's dev DB). Carry them by USB, never via chat/email.
- Scripts live in `.claude/prod_ro/` (gitignored as a whole; copy the folder by USB). `prod_env.use_prod("ZSSS"|"ATLAS")`
  swaps `PG_*` to the RO credentials and forces `default_transaction_read_only=on`; call it **before** importing
  `amazon.*`. `stub_orbit_writes()` neutralises ORBIT's est_* write-back when replaying services.
  `REPO` is hard-coded to `C:\zsss\zsss_web`. The folder also holds exported sales/order `.json` files — treat as private.
- Run with the venv python (`C:\zsss\python_env\venv\Scripts\python.exe`); system python lacks `dotenv`.
  Quick health check: `.claude\prod_ro\ttl_lag.py ATLAS` (pricing cycle lag).
- Never print secrets (client_secret, refresh_token) from these checks — compare by md5 prefix.
- 2026-12-09: copied to the user's laptop as well.
- Each dev PC must also be allowed in `pg_hba.conf` on **both** production PCs
  (`C:\Program Files\PostgreSQL\17\data\`), e.g. `host  atlas  zsss_reader  <tailscale IP>/32  scram-sha-256`
  (`zsss` on the ZSSS PC), then restart service `postgresql-x64-17` (the apps kept running through it).
  Allowed so far: home PC `main` 100.103.115.36, laptop `Lenovo` 100.122.94.51 (2026-12-09).
  A refusal here shows up as `UnicodeDecodeError` (the server's Japanese message is cp932) — decode `e.object` with cp932 to read it.

## Environment

`.env` (gitignored) configures: `PG_HOST`/`PG_PORT`/`PG_USER`/`PG_PASSWORD`/`PG_DATABASE`,
`FX_API_KEY`. `python-dotenv` loads it in both `amazon/db.py` and `amazon/background/fx/fx_loop.py`.
