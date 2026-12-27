# COFFEEUP backend task tracker

Only backend files were created/modified. All financial live-HTTP fixtures are explicitly synthetic; no bank transfer or external Telegram message was performed.

## 2026-12-02 — SEED-001–009 / Telegram ADMIN-UI continuation

This section supersedes the older acceptance snapshot below. Preserved real-catalog (`1644f2f`) and completed the follow-up admin outbox, category browser, OCR warnings, and reporting extensions cleanly on `main`. No frontend files or Mini App were modified here.

- **IMPLEMENTED / VERIFIED OFFLINE** SEED-009: integer UZS, exactly 10,000 per order (including pickup), free customer delivery/taxi, unchanged menu unit prices, distinct quote/order surcharge, one shared backend calculation for Telegram/web and CASH/CARD_TRANSFER/QR_TRANSFER amounts. Idempotency retries return the original order, even after catalog prices change.
- **VERIFIED** Financial history: old-format order/payment survive actual migration unchanged; old surcharge defaults to zero; existing immutable snapshot triggers also protect the new field. Product revenue allocation excludes the surcharge.
- **IMPLEMENTED / VERIFIED** Real catalog: 6 categories, 16 products, 16 distinct packaged/generated WebP illustrations, 800×800, 81–178 KB. Actual COFFEEUP photos are not claimed. Image provenance is in the manifest. Confirmed products: Moxito 25,000; Ays latte 25,000; Espresso 20,000. Other 13 remain drafts pending owner price confirmation, and activating unpriced drafts is blocked in both schema validation and Telegram admin toggle. Existing M transport key denotes one serving without inventing cup volumes.
- **VERIFIED ON DEVELOPMENT DB** Dry-run → import → repeat: 6 categories/16 products created in dev DB; repeat dry-run shows 0 created and 16 skipped (`3` active, `13` drafts, `16/16` images available, `0` missing). Public API returns confirmed products and their WebP images; hides all 13 drafts. Existing administrator edits are preserved by default. Production import is explicitly gated, automatic seed defaults off, production cleanup is rejected, and no business records were deleted.
- **IMPLEMENTED / VERIFIED OFFLINE** Telegram admin: numeric ID linking, hashed 20-minute single-use tokens, revocation and per-callback active ADMIN/private-chat checks; any linked ADMIN can find an active unlinked web-created ADMIN by name/login in `🔐 Admin ulash` and issue a one-time invitation for that account; actual database dashboard; paginated orders/payments/categories/products/customers/support; lifecycle actions and confirmations; cash/card/QR verification through shared services with structured OCR warnings; actual receipt photo/PDF delivery; native GPS and map; price confirmation, availability and photo replacement; customer search (clears search FSM state after results)/history/contact; support replies/closure; Tashkent-period reports (with AOV, active customers, order status counts, payment-method revenue, discount/bonus/surcharge totals, quantity-ranked top products) and persistent notification preferences. Synced [openapi.json](openapi.json) with extended `Summary` and `Metric` schemas.
- **IMPLEMENTED / VERIFIED OFFLINE** Native colored buttons (`success` including `complete`, `danger`, `primary`) and ordinary-button retry on unsupported style errors. Customer-controlled HTML is escaped; long admin templates split without cutting formatting/entities. Invalid/stale callbacks return an alert. Shared router dispatch registers **4 transport handlers**: admin message/callback and customer message/callback.
- **IMPLEMENTED / VERIFIED OFFLINE** Persistent new-order/status/receipt/support outbox (`20261202_admin_delivery` migration) with PostgreSQL `ON CONFLICT DO NOTHING` `event_key` deduplication reaches all active admins without requiring branch assignment, checks recipient access/preferences again at delivery, retries transient errors, tracks chat-scoped `telegram_message_id`, `telegram_location_message_id`, and `telegram_receipt_message_id` independently, sends native Telegram location on `NEW` orders and receipt photo/PDF on `RECEIPT` uploads, and edits the prior order message. Delivery remains **at least once**: a Telegram success immediately followed by DB failure can still duplicate a message; Telegram has no transaction shared with PostgreSQL.
- **VERIFIED** `ruff check app tests scripts migrations` passed; Mypy passed for 44 app files on the Windows host and with `--platform linux`; `alembic upgrade head` (`20261202_admin_delivery`) and `alembic check` passed with no new operations. Actual Linux execution was unavailable (`wsl --list --quiet`: access denied; Docker unavailable).
- **VERIFIED** Final full pytest: **58 passed in 108.58s**, including `test_contract.py` (exact `openapi.json` equality at `1.1.0`), `test_migrations.py`, `test_real_catalog_admin.py` (outbox `event_key` deduplication, independent native location/receipt delivery and retry, category filter, draft toggle guard, search FSM reset, expanded reports), and all existing regression suites. All DB tests use isolated local test databases; Telegram transport is mocked.
- **ACTIVATION REQUIRED** Local BOT_TOKEN is configured, but **0 active admins are linked**. No real customer/admin Telegram messages were sent for acceptance. The intended `@ibragimov_kh` must open a securely issued link from their own Telegram account; username alone is never sufficient. Local example: `python -m app.cli link-admin-telegram --login dev_admin --bot-username coffeup_bot`. Production Render Shell: `python -m app.hosting cli link-admin-telegram --login admin --bot-username coffeup_bot`. Open the returned link within 20 minutes, then `/admin`. Revocation uses `unlink-admin-telegram --login <login>`.
- **DOCUMENTED** README and RENDER contain pricing, import, production flag, admin activation/revocation and HTTPS dashboard shortcut instructions. The existing web dashboard receives backend totals; frontend presentation was not edited.
- **UNVERIFIED LIVE** Actual admin/customer Telegram delivery with the new code, primary admin ownership, Render deployment and production smoke tests. Pending owner data: prices/variant mapping for the 13 drafts and actual business photos if illustrations are to be replaced. Existing broader OCR/Docker limitations below remain; no fake production success is claimed.

## Current acceptance

- API_READY: 127.0.0.1:8000; /health, /ready and /openapi.json returned HTTP 200.
- PostgreSQL 18.7 on loopback 55432; separate development/test databases. API uses restricted coffeeup_app role.
- OpenAPI 1.0.0: 75 paths, 100 operations. No exposed endpoint intentionally returns placeholder data.
- Development staff/customer passwords: .local/credentials.json, Git ignored, Windows ACL restricted. Do not copy into this tracker.
- Real HTTP acceptance: 8 groups passed; .local/live-acceptance.json (private evidence, no credentials).
- Live Telegram: BLOCKED, BOT_TOKEN missing. Local Tesseract: BLOCKED. Docker build/run: BLOCKED, Docker missing.
- Full original scope is PARTIAL. Individual requirements below are not marked VERIFIED merely because source exists.

## Verification evidence

- `python -m pytest -q -p no:cacheprovider --tb=short` — PASS: 27 tests, 81.84 seconds; real PostgreSQL; Telegram transport mocked
- `python -m ruff check app tests scripts migrations` — PASS
- `python -m mypy app` — PASS: 33 source files
- `python -m alembic check` — PASS: no new upgrade operations; migration head 20261201_integrity
- `fresh PostgreSQL migration upgrade/downgrade/upgrade` — PASS: dedicated randomly named test database (included in pytest)
- `python -m scripts.live_acceptance` — PASS: 8 real HTTP groups; all payments and receipts synthetic
- `additional real HTTP P1 checks` — PASS: favorites, support/reply/close, completed-order review
- `live API and published OpenAPI` — PASS: exact JSON equality, version 1.0.0; 75 paths / 100 operations
- `python -m pip_audit` — PASS: no known vulnerabilities in installed environment after Pillow 13 and OCR adapter update
- `runtime PostgreSQL role` — PASS: coffeeup_app; PostgreSQL 18.7; superuser false; audit UPDATE privilege false
- `python -m app.bot` — BLOCKED as expected: BOT_TOKEN missing; no Telegram connection attempted
- `Docker build/run and local Tesseract` — BLOCKED: executables unavailable

## Explicit unfinished items

- Real Telegram polling, file download/upload to Telegram and notification delivery need BOT_TOKEN; no live Telegram claim is made.
- OCR parser and fallback exist; local Tesseract execution is unavailable. PDF OCR rendering is not implemented.
- Docker/Compose source exists; no Docker build/run, production deploy, HTTPS or VPS verification occurred.
- Reports currently provide paid/unpaid/refunded amounts, daily revenue, product allocated revenue, branches, ranges and CSV. Status counts, AOV, active-customer metrics, payment-method breakdown, discount/bonus totals and quantity-ranked bestsellers are not exposed.
- Product constraints support per-product size, temperature, sugar and allowed addons. Cross-addon exclusion matrices are not implemented.
- Branch hours use a daily interval; holiday schedules and road-distance routing are not implemented.
- Bot checkout selection is in memory; cart/order state is persistent. GPS nearest-branch API exists; bot has branch selection rather than automatic nearest-branch reassignment.
- Paid item composition edits are not accepted. Notes/ETA edits work. Refunds with already-spent rewards require manual reconciliation; no automatic negative bonus debt is created.
- PDF validation is not full content disarm/antivirus. Notification delivery is at-least-once, with 8-attempt cap; no job-management UI/API was requested or supplied.
- Backup/restore commands are documented but no production backup/restore drill occurred.

## BE-ENV-001 — PARTIAL

Implementation/evidence: .env, .venv, .python313, .postgres, scripts/start-db.ps1

- **IMPLEMENTED** `actions` — Inspect workspace, Python, pip, Git, PostgreSQL and Docker.
- **IMPLEMENTED** `actions` — Check available disk space and required ports.
- **IMPLEMENTED** `actions` — Install missing mandatory tools.
- **IMPLEMENTED** `actions` — Create .venv.
- **IMPLEMENTED** `actions` — Install compatible backend dependencies.
- **IMPLEMENTED** `actions` — Create isolated development and test databases.
- **IMPLEMENTED** `actions` — Configure environment variables.
- **IMPLEMENTED** `dependencies` — fastapi
- **IMPLEMENTED** `dependencies` — uvicorn
- **IMPLEMENTED** `dependencies` — aiogram
- **IMPLEMENTED** `dependencies` — sqlalchemy
- **IMPLEMENTED** `dependencies` — asyncpg
- **IMPLEMENTED** `dependencies` — alembic
- **IMPLEMENTED** `dependencies` — pydantic-settings
- **IMPLEMENTED** `dependencies` — python-dotenv
- **IMPLEMENTED** `dependencies` — python-multipart
- **IMPLEMENTED** `dependencies` — pwdlib[argon2]
- **IMPLEMENTED** `dependencies` — httpx
- **IMPLEMENTED** `dependencies` — Pillow
- **IMPLEMENTED** `dependencies` — pytest
- **IMPLEMENTED** `dependencies` — pytest-asyncio
- **IMPLEMENTED** `dependencies` — ruff
- **IMPLEMENTED** `dependencies` — mypy
- **IMPLEMENTED** `optional_dependencies` — pytesseract
- **IMPLEMENTED** `optional_dependencies` — pypdf

## BE-CONTRACT-001 — VERIFIED

Implementation/evidence: app/api.py, app/modules/schemas.py, openapi.json; tests/test_contract.py; live /openapi.json

- **IMPLEMENTED** `target_time` — 2026-12-01T15:00:00+05:00
- **IMPLEMENTED** `instructions` — Create the complete machine-readable OpenAPI contract before full business implementation.
- **IMPLEMENTED** `instructions` — Define Pydantic request and response schemas.
- **IMPLEMENTED** `instructions` — Define all endpoint paths and HTTP methods.
- **IMPLEMENTED** `instructions` — Define authentication, permissions, enums and error responses.
- **IMPLEMENTED** `instructions` — Define pagination, filters, sorting and multipart upload schemas.
- **IMPLEMENTED** `instructions` — Include schema examples where useful.
- **IMPLEMENTED** `instructions` — Export contract to backend/openapi.json.
- **IMPLEMENTED** `instructions` — Do not expose unfinished endpoints as functional.
- **IMPLEMENTED** `instructions` — Report CONTRACT_READY immediately when the contract is valid.
- **IMPLEMENTED** `instructions` — Continue backend implementation without waiting for Gemini.
- **IMPLEMENTED** `instructions` — Keep the contract stable after publication.
- **IMPLEMENTED** `instructions` — Never silently change endpoint paths, enums or field names.
- **IMPLEMENTED** `instructions` — Report necessary breaking changes before implementation.
- **IMPLEMENTED** `instructions` — Regenerate and compare final FastAPI OpenAPI schema against the published contract.

## BE-DB-001 — PARTIAL

Implementation/evidence: app/db/models.py, migrations/; tests/test_migrations.py, test_finance_files_bot.py

- **IMPLEMENTED** `entities` — users
- **IMPLEMENTED** `entities` — sessions
- **IMPLEMENTED** `entities` — employee_branch_assignments
- **IMPLEMENTED** `entities` — branches
- **IMPLEMENTED** `entities` — categories
- **IMPLEMENTED** `entities` — products
- **IMPLEMENTED** `entities` — product_variants
- **IMPLEMENTED** `entities` — product_options
- **IMPLEMENTED** `entities` — addresses
- **IMPLEMENTED** `entities` — carts
- **IMPLEMENTED** `entities` — cart_items
- **IMPLEMENTED** `entities` — orders
- **IMPLEMENTED** `entities` — order_items
- **IMPLEMENTED** `entities` — order_status_history
- **IMPLEMENTED** `entities` — payments
- **IMPLEMENTED** `entities` — payment_receipts
- **IMPLEMENTED** `entities` — payment_settings
- **IMPLEMENTED** `entities` — promo_codes
- **IMPLEMENTED** `entities` — promo_redemptions
- **IMPLEMENTED** `entities` — bonus_transactions
- **IMPLEMENTED** `entities` — referrals
- **IMPLEMENTED** `entities` — favorites
- **IMPLEMENTED** `entities` — reviews
- **IMPLEMENTED** `entities` — support_messages
- **IMPLEMENTED** `entities` — campaigns
- **IMPLEMENTED** `entities` — notifications
- **IMPLEMENTED** `entities` — audit_logs
- **IMPLEMENTED** `entities` — system_settings
- **IMPLEMENTED** `integrity` — Foreign keys and unique constraints
- **IMPLEMENTED** `integrity` — Check constraints and appropriate indexes
- **IMPLEMENTED** `integrity` — Integer monetary values
- **IMPLEMENTED** `integrity` — Immutable order price snapshots
- **IMPLEMENTED** `integrity` — Immutable payment destination snapshots
- **IMPLEMENTED** `integrity` — Transactional checkout
- **IMPLEMENTED** `integrity` — Transactional payment verification
- **IMPLEMENTED** `integrity` — Concurrency-safe bonus and promo operations
- **IMPLEMENTED** `integrity` — Reproducible Alembic migrations
- **IMPLEMENTED** `integrity` — Separate idempotent development seed
- **IMPLEMENTED** `integrity` — No production demo accounts

## BE-AUTH-001 — PARTIAL

Implementation/evidence: app/core/security.py, modules/auth.py, cli.py; tests/test_auth_catalog.py; live acceptance

- **IMPLEMENTED** `requirements` — Secure login and logout
- **IMPLEMENTED** `requirements` — Argon2id password hashing
- **IMPLEMENTED** `requirements` — Session expiration and revocation
- **IMPLEMENTED** `requirements` — Password change invalidates existing sessions
- **IMPLEMENTED** `requirements` — HttpOnly cookies
- **IMPLEMENTED** `requirements` — CSRF protection
- **IMPLEMENTED** `requirements` — Login rate limiting
- **IMPLEMENTED** `requirements` — Administrator initialization command
- **IMPLEMENTED** `requirements` — Server-side role permissions
- **IMPLEMENTED** `requirements` — Branch-level access isolation
- **IMPLEMENTED** `requirements` — Object-level authorization

## BE-CAT-001 — PARTIAL

Implementation/evidence: app/modules/catalog.py; tests/test_auth_catalog.py; live acceptance

- **IMPLEMENTED** `requirements` — Category CRUD
- **IMPLEMENTED** `requirements` — Product CRUD and archiving
- **IMPLEMENTED** `requirements` — Product images
- **IMPLEMENTED** `requirements` — S M L sizes
- **IMPLEMENTED** `requirements` — Size-based prices
- **IMPLEMENTED** `requirements` — Hot and cold options
- **IMPLEMENTED** `requirements` — Sugar levels
- **IMPLEMENTED** `requirements` — Syrups
- **IMPLEMENTED** `requirements` — Toppings
- **IMPLEMENTED** `requirements` — Additional ingredients
- **IMPLEMENTED** `requirements` — Configurable valid product combinations
- **IMPLEMENTED** `requirements` — Product availability
- **IMPLEMENTED** `requirements` — Branch-specific availability

## BE-CART-001 — PARTIAL

Implementation/evidence: app/modules/customers.py, orders.py; tests/test_orders.py, test_finance_files_bot.py, test_bot_transport.py

- **IMPLEMENTED** `requirements` — Persistent cart
- **IMPLEMENTED** `requirements` — Add and remove products
- **IMPLEMENTED** `requirements` — Edit product options
- **IMPLEMENTED** `requirements` — Quantity management
- **IMPLEMENTED** `requirements` — Server-side price calculation
- **IMPLEMENTED** `requirements` — Addon price calculation
- **IMPLEMENTED** `requirements` — Delivery fee calculation
- **IMPLEMENTED** `requirements` — Promo and bonus integration
- **IMPLEMENTED** `requirements` — Final checkout calculation
- **IMPLEMENTED** `requirements` — Price-change confirmation
- **IMPLEMENTED** `requirements` — Idempotent order creation

## BE-GEO-001 — PARTIAL

Implementation/evidence: app/modules/catalog.py, orders.py, schemas.py; tests/test_orders.py, test_bot_transport.py; live acceptance

- **IMPLEMENTED** `requirements` — Telegram GPS location sharing
- **IMPLEMENTED** `requirements` — Latitude and longitude validation
- **IMPLEMENTED** `requirements` — Manual address input
- **IMPLEMENTED** `requirements` — Saved addresses
- **IMPLEMENTED** `requirements` — Landmark
- **IMPLEMENTED** `requirements` — Entrance and apartment
- **IMPLEMENTED** `requirements` — Delivery instructions
- **IMPLEMENTED** `requirements` — Delivery and pickup
- **IMPLEMENTED** `requirements` — Branch selection
- **IMPLEMENTED** `requirements` — Branch opening hours
- **IMPLEMENTED** `requirements` — Delivery pricing
- **IMPLEMENTED** `requirements` — Nearest eligible branch suggestion
- **IMPLEMENTED** `requirements` — Google Maps and Yandex Maps links
- **IMPLEMENTED** `rules` — Pickup does not require GPS.
- **IMPLEMENTED** `rules` — Delivery requires a valid address or GPS.
- **IMPLEMENTED** `rules` — Straight-line distance must not be presented as road distance.
- **IMPLEMENTED** `rules` — Location data is accessible only to authorized staff.

## BE-ORD-001 — PARTIAL

Implementation/evidence: app/modules/orders.py; tests/test_orders.py, test_finance_files_bot.py; live acceptance

- **IMPLEMENTED** `requirements` — Unique order number
- **IMPLEMENTED** `requirements` — Customer and branch assignment
- **IMPLEMENTED** `requirements` — Product and price snapshots
- **IMPLEMENTED** `requirements` — Validated order state transitions
- **IMPLEMENTED** `requirements` — Order status history
- **IMPLEMENTED** `requirements` — Estimated preparation time
- **IMPLEMENTED** `requirements` — Special instructions
- **IMPLEMENTED** `requirements` — Order cancellation with reason
- **IMPLEMENTED** `requirements` — Manual operator order creation
- **IMPLEMENTED** `requirements` — Safe order editing
- **IMPLEMENTED** `requirements` — Concurrency protection
- **IMPLEMENTED** `requirements` — Order repetition using current prices
- **IMPLEMENTED** `transitions.NEW` — ACCEPTED
- **IMPLEMENTED** `transitions.NEW` — CANCELLED
- **IMPLEMENTED** `transitions.ACCEPTED` — PREPARING
- **IMPLEMENTED** `transitions.ACCEPTED` — CANCELLED
- **IMPLEMENTED** `transitions.PREPARING` — READY
- **IMPLEMENTED** `transitions.PREPARING` — CANCELLED
- **IMPLEMENTED** `transitions.READY` — DELIVERING
- **IMPLEMENTED** `transitions.READY` — COMPLETED
- **IMPLEMENTED** `transitions.READY` — CANCELLED
- **IMPLEMENTED** `transitions.DELIVERING` — COMPLETED
- **IMPLEMENTED** `transitions.DELIVERING` — CANCELLED
- **IMPLEMENTED** `rules` — Pickup skips DELIVERING.
- **IMPLEMENTED** `rules` — Delivery requires DELIVERING before completion.
- **IMPLEMENTED** `rules` — Transfer payment must be verified before preparation.
- **IMPLEMENTED** `rules` — Cash may enter preparation before payment.
- **IMPLEMENTED** `rules` — Completion requires confirmed payment.
- **IMPLEMENTED** `rules` — Paid order modification requires financial reconciliation.
- **IMPLEMENTED** `rules` — Cancelled paid orders require refund reconciliation.
- **IMPLEMENTED** `rules` — Order status and payment status are independent.

## BE-PAY-001 — PARTIAL

Implementation/evidence: app/modules/payments.py; tests/test_orders.py, test_finance_files_bot.py; synthetic live HTTP acceptance

- **IMPLEMENTED** `methods.CASH` — Create order with UNPAID status.
- **IMPLEMENTED** `methods.CASH` — Authorized employee confirms actual cash receipt.
- **IMPLEMENTED** `methods.CASH` — Audit the confirmation.
- **IMPLEMENTED** `methods.CARD_TRANSFER` — Admin configures authorized recipient card and name.
- **IMPLEMENTED** `methods.CARD_TRANSFER` — Show customer the exact amount and payment details.
- **IMPLEMENTED** `methods.CARD_TRANSFER` — Customer transfers independently.
- **IMPLEMENTED** `methods.CARD_TRANSFER` — Customer uploads receipt.
- **IMPLEMENTED** `methods.CARD_TRANSFER` — Operator checks actual received funds.
- **IMPLEMENTED** `methods.CARD_TRANSFER` — Operator approves or rejects receipt.
- **IMPLEMENTED** `methods.CARD_TRANSFER` — Support rejection reason and resubmission.
- **IMPLEMENTED** `methods.QR_TRANSFER` — Admin uploads legitimate payment QR image.
- **IMPLEMENTED** `methods.QR_TRANSFER` — Show QR image and exact payment amount.
- **IMPLEMENTED** `methods.QR_TRANSFER` — Allow image saving for payment from the same device.
- **IMPLEMENTED** `methods.QR_TRANSFER` — Customer scans and pays independently.
- **IMPLEMENTED** `methods.QR_TRANSFER` — Customer uploads receipt.
- **IMPLEMENTED** `methods.QR_TRANSFER` — Operator verifies actual received funds.
- **IMPLEMENTED** `integrity` — Atomic payment confirmation
- **IMPLEMENTED** `integrity` — Idempotent approval
- **IMPLEMENTED** `integrity` — Payment amount validation
- **IMPLEMENTED** `integrity` — Duplicate receipt detection
- **IMPLEMENTED** `integrity` — Verifier identity
- **IMPLEMENTED** `integrity` — Payment timestamps
- **IMPLEMENTED** `integrity` — Payment audit history
- **IMPLEMENTED** `integrity` — Manual refund recording
- **IMPLEMENTED** `integrity` — Refund reason
- **IMPLEMENTED** `integrity` — Actual payment destination history
- **IMPLEMENTED** `integrity` — Exclude unpaid funds from collected revenue
- **IMPLEMENTED** `forbidden` — Click API integration
- **IMPLEMENTED** `forbidden` — Payme API integration
- **IMPLEMENTED** `forbidden` — Bank API integration
- **IMPLEMENTED** `forbidden` — Fake transactions
- **IMPLEMENTED** `forbidden` — Automatic payment approval
- **IMPLEMENTED** `forbidden` — Automatic approval based on uploaded receipts
- **IMPLEMENTED** `forbidden` — Collecting customer PIN, CVV or SMS OTP

## BE-RECEIPT-001 — PARTIAL

Implementation/evidence: app/modules/files.py, payments.py; tests/test_finance_files_bot.py, test_bot_transport.py; live acceptance

- **IMPLEMENTED** `requirements` — Telegram receipt upload
- **IMPLEMENTED** `requirements` — Image receipt support
- **IMPLEMENTED** `requirements` — Safe PDF receipt support where feasible
- **IMPLEMENTED** `requirements` — Private file storage
- **IMPLEMENTED** `requirements` — File content validation
- **IMPLEMENTED** `requirements` — Upload size limits
- **IMPLEMENTED** `requirements` — Image dimension limits
- **IMPLEMENTED** `requirements` — Random safe filenames
- **IMPLEMENTED** `requirements` — Authenticated receipt access
- **IMPLEMENTED** `requirements` — SHA-256 duplicate detection
- **IMPLEMENTED** `requirements` — Receipt verification queue
- **IMPLEMENTED** `requirements` — Receipt approval and rejection history

## BE-OCR-001 — PARTIAL

Implementation/evidence: app/modules/ocr.py; tests/test_ocr.py; local Tesseract missing, PDF renderer absent

- **BLOCKED** `requirements` — Install Tesseract from trusted source if feasible.
- **PARTIAL** `requirements` — Extract receipt amount.
- **PARTIAL** `requirements` — Extract date and transaction reference.
- **PARTIAL** `requirements` — Warn about incorrect amount.
- **PARTIAL** `requirements` — Warn about duplicate references.
- **PARTIAL** `requirements` — Store extraction confidence and errors.
- **PARTIAL** `requirements` — Never automatically confirm payment.
- **PARTIAL** `requirements` — Manual verification must work without OCR.

## BE-BOT-001 — PARTIAL

Implementation/evidence: app/bot/; tests/test_bot_transport.py (mock Telegram transport, real PostgreSQL); live token missing

- **PARTIAL** `main_menu` — Kofe buyurtma qilish
- **PARTIAL** `main_menu` — Mening savatim
- **PARTIAL** `main_menu` — Buyurtmalarim
- **PARTIAL** `main_menu` — Sevimlilar
- **PARTIAL** `main_menu` — Bonuslarim
- **PARTIAL** `main_menu` — Aksiyalar
- **PARTIAL** `main_menu` — Filiallar
- **PARTIAL** `main_menu` — Profilim
- **PARTIAL** `main_menu` — Operator bilan aloqa
- **PARTIAL** `requirements` — Start command
- **PARTIAL** `requirements` — Telegram user registration
- **PARTIAL** `requirements` — Name and phone registration
- **PARTIAL** `requirements` — Validate shared contact ownership
- **PARTIAL** `requirements` — Customer profile
- **PARTIAL** `requirements` — Category and product browsing
- **PARTIAL** `requirements` — Product image display
- **PARTIAL** `requirements` — Size and addon selection
- **PARTIAL** `requirements` — Quantity selection
- **PARTIAL** `requirements` — Persistent cart
- **PARTIAL** `requirements` — Checkout
- **PARTIAL** `requirements` — GPS and manual address
- **PARTIAL** `requirements` — Branch selection
- **PARTIAL** `requirements` — Cash, card and QR payment selection
- **PARTIAL** `requirements` — Receipt photo or document submission
- **PARTIAL** `requirements` — Order confirmation
- **PARTIAL** `requirements` — Order tracking
- **PARTIAL** `requirements` — Order history
- **PARTIAL** `requirements` — Repeat order
- **PARTIAL** `requirements` — Favorites
- **PARTIAL** `requirements` — Bonus information
- **PARTIAL** `requirements` — Referral links
- **PARTIAL** `requirements` — Promo codes
- **PARTIAL** `requirements` — Customer support
- **PARTIAL** `requirements` — Ratings and reviews
- **PARTIAL** `requirements` — Back and cancel navigation
- **PARTIAL** `requirements` — Main menu navigation
- **PARTIAL** `requirements` — Safe callback validation
- **PARTIAL** `requirements` — Safe restart behavior
- **PARTIAL** `rules` — Use shared business services.
- **PARTIAL** `rules` — Never duplicate backend pricing or payment logic.
- **PARTIAL** `rules` — Validate Telegram callback ownership.
- **PARTIAL** `rules` — Prevent duplicate order creation.
- **PARTIAL** `rules` — Do not publish buttons for unfinished features.
- **PARTIAL** `rules` — Store bot token only in environment variables.

## BE-STAFF-001 — PARTIAL

Implementation/evidence: app/api.py, modules/admin.py, orders.py; tests/test_auth_catalog.py, test_orders.py; live role acceptance

- **IMPLEMENTED** `requirements` — Administrator resource management
- **IMPLEMENTED** `requirements` — Employee account management
- **IMPLEMENTED** `requirements` — Branch assignment
- **IMPLEMENTED** `requirements` — Operator order queue
- **IMPLEMENTED** `requirements` — Operator customer contact access
- **IMPLEMENTED** `requirements` — Operator payment verification
- **IMPLEMENTED** `requirements` — Operator delivery management
- **IMPLEMENTED** `requirements` — Barista preparation queue
- **IMPLEMENTED** `requirements` — Barista start and ready actions
- **IMPLEMENTED** `requirements` — Order waiting time
- **IMPLEMENTED** `requirements` — Role-specific response schemas
- **IMPLEMENTED** `security` — Barista cannot access payment receipts.
- **IMPLEMENTED** `security` — Barista cannot access financial reports.
- **IMPLEMENTED** `security` — Barista cannot access customer address or phone.
- **IMPLEMENTED** `security` — Operators cannot access unauthorized branches.
- **IMPLEMENTED** `security` — Only administrators can manage payment destinations.

## BE-NTF-001 — PARTIAL

Implementation/evidence: app/bot/worker.py, modules/orders.py; test_notifications_retry_without_order_corruption (mock network, real DB)

- **PARTIAL** `requirements` — Persist notification jobs.
- **PARTIAL** `requirements` — Notify order creation.
- **PARTIAL** `requirements` — Notify receipt submission.
- **PARTIAL** `requirements` — Notify payment approval and rejection.
- **PARTIAL** `requirements` — Notify order acceptance.
- **PARTIAL** `requirements` — Notify preparation.
- **PARTIAL** `requirements` — Notify ready status.
- **PARTIAL** `requirements` — Notify delivery.
- **PARTIAL** `requirements` — Notify completion and cancellation.
- **PARTIAL** `requirements` — Retry transient Telegram failures.
- **PARTIAL** `requirements` — Do not corrupt orders when notifications fail.
- **PARTIAL** `requirements` — Respect Telegram rate limits.

## BE-MKT-001 — PARTIAL

Implementation/evidence: app/modules/admin.py, customers.py, orders.py, payments.py; tests/test_finance_files_bot.py

- **IMPLEMENTED** `requirements` — Fixed and percentage promo codes
- **IMPLEMENTED** `requirements` — Expiration dates
- **IMPLEMENTED** `requirements` — Usage limits
- **IMPLEMENTED** `requirements` — Per-customer limits
- **IMPLEMENTED** `requirements` — Minimum order amounts
- **IMPLEMENTED** `requirements` — Atomic promo redemption
- **IMPLEMENTED** `requirements` — Bonus earning
- **IMPLEMENTED** `requirements` — Bonus spending
- **IMPLEMENTED** `requirements` — Bonus ledger
- **IMPLEMENTED** `requirements` — Referral rewards
- **IMPLEMENTED** `requirements` — Self-referral prevention
- **IMPLEMENTED** `requirements` — Duplicate reward prevention
- **IMPLEMENTED** `requirements` — Refund reward reversal
- **IMPLEMENTED** `requirements` — Favorites
- **IMPLEMENTED** `requirements` — Reviews
- **IMPLEMENTED** `requirements` — Customer support
- **IMPLEMENTED** `requirements` — Promotional campaigns
- **IMPLEMENTED** `requirements` — Customer consent and opt-out
- **IMPLEMENTED** `rules` — Award rewards only after eligible paid completed orders.
- **IMPLEMENTED** `rules` — Never allow negative bonus balance.
- **IMPLEMENTED** `rules` — Do not send real campaigns during development tests.

## BE-RPT-001 — PARTIAL

Implementation/evidence: app/modules/reports.py; tests/test_finance_files_bot.py; live acceptance

- **IMPLEMENTED** `requirements` — Daily, weekly and monthly collected revenue
- **PENDING** `requirements` — Order counts by status
- **PENDING** `requirements` — Average order value
- **PARTIAL** `requirements` — Bestselling products
- **PENDING** `requirements` — Active customers
- **PENDING** `requirements` — Payment method statistics
- **IMPLEMENTED** `requirements` — Pending payments
- **IMPLEMENTED** `requirements` — Refunds
- **IMPLEMENTED** `requirements` — Branch statistics
- **PENDING** `requirements` — Discount and bonus statistics
- **IMPLEMENTED** `requirements` — Date range filters
- **IMPLEMENTED** `requirements` — Branch filters
- **IMPLEMENTED** `requirements` — CSV export
- **IMPLEMENTED** `rules` — Calculate statistics from actual database records.
- **IMPLEMENTED** `rules` — Never hardcode KPI values.
- **IMPLEMENTED** `rules` — Separate confirmed, pending and refunded payments.
- **IMPLEMENTED** `rules` — Use Asia/Tashkent reporting boundaries.
- **IMPLEMENTED** `rules` — Prevent CSV formula injection.

## BE-SEC-001 — PARTIAL

Implementation/evidence: core/, role/object checks, private files, append-only triggers, runtime DB role; tests and dependency audit

- **IMPLEMENTED** `requirements` — Default-deny authorization
- **IMPLEMENTED** `requirements` — Argon2id password hashing
- **IMPLEMENTED** `requirements` — Revocable sessions
- **IMPLEMENTED** `requirements` — Secure production cookies
- **IMPLEMENTED** `requirements` — CSRF protection
- **IMPLEMENTED** `requirements` — Explicit allowed origins
- **IMPLEMENTED** `requirements` — Request validation
- **IMPLEMENTED** `requirements` — SQL injection prevention
- **IMPLEMENTED** `requirements` — IDOR prevention
- **IMPLEMENTED** `requirements` — Privilege escalation prevention
- **IMPLEMENTED** `requirements` — Branch isolation
- **IMPLEMENTED** `requirements` — Rate limiting
- **IMPLEMENTED** `requirements` — Secure file uploads
- **IMPLEMENTED** `requirements` — Private receipt storage
- **IMPLEMENTED** `requirements` — Path traversal prevention
- **IMPLEMENTED** `requirements` — Sensitive log redaction
- **IMPLEMENTED** `requirements` — Secrets stored outside Git
- **IMPLEMENTED** `requirements` — Production debug disabled
- **IMPLEMENTED** `requirements` — HTTPS-ready deployment
- **IMPLEMENTED** `requirements` — Database not publicly exposed
- **IMPLEMENTED** `requirements` — Least privilege database account
- **IMPLEMENTED** `requirements` — Transactional financial integrity
- **IMPLEMENTED** `requirements` — Audit payment destination changes
- **IMPLEMENTED** `requirements` — Audit payment confirmation and refunds
- **IMPLEMENTED** `requirements` — Dependency security checks
- **IMPLEMENTED** `release_blockers` — Authentication bypass
- **IMPLEMENTED** `release_blockers` — Unauthorized data access
- **IMPLEMENTED** `release_blockers` — Public receipt exposure
- **IMPLEMENTED** `release_blockers` — Duplicate payment confirmation
- **IMPLEMENTED** `release_blockers` — Duplicate checkout
- **IMPLEMENTED** `release_blockers` — Incorrect financial calculations
- **IMPLEMENTED** `release_blockers` — Unverified transfer fulfillment
- **IMPLEMENTED** `release_blockers` — Hardcoded production secrets
- **IMPLEMENTED** `release_blockers` — Critical exploitable vulnerabilities

## BE-QA-001 — PARTIAL

Implementation/evidence: tests/; final command evidence below

- **IMPLEMENTED** `mandatory` — Ruff check
- **IMPLEMENTED** `mandatory` — Mypy
- **IMPLEMENTED** `mandatory` — Pytest unit tests
- **IMPLEMENTED** `mandatory` — Real PostgreSQL integration tests
- **IMPLEMENTED** `mandatory` — Fresh Alembic migration
- **IMPLEMENTED** `mandatory` — Migration consistency check
- **IMPLEMENTED** `mandatory` — Authentication tests
- **IMPLEMENTED** `mandatory` — Role authorization tests
- **IMPLEMENTED** `mandatory` — Branch isolation tests
- **IMPLEMENTED** `mandatory` — Order lifecycle tests
- **IMPLEMENTED** `mandatory` — Duplicate checkout tests
- **IMPLEMENTED** `mandatory` — Concurrent payment approval tests
- **IMPLEMENTED** `mandatory` — Receipt file security tests
- **IMPLEMENTED** `mandatory` — Location validation tests
- **IMPLEMENTED** `mandatory` — Price tampering tests
- **IMPLEMENTED** `mandatory` — Bonus and promo integrity tests
- **IMPLEMENTED** `mandatory` — Notification failure tests
- **IMPLEMENTED** `mandatory` — OpenAPI contract consistency
- **IMPLEMENTED** `mandatory` — Dependency security audit
- **IMPLEMENTED** `end_to_end` — Customer registration to delivery with cash
- **IMPLEMENTED** `end_to_end` — Customer registration to pickup with card transfer
- **IMPLEMENTED** `end_to_end` — QR transfer with rejected and resubmitted receipt
- **IMPLEMENTED** `end_to_end` — Admin catalog update visible in Telegram
- **IMPLEMENTED** `end_to_end` — Operator accepts and barista prepares order
- **IMPLEMENTED** `end_to_end` — Unpaid transfer cannot enter preparation
- **IMPLEMENTED** `end_to_end` — Unauthorized employee cannot access private data
- **IMPLEMENTED** `rules` — Never fake PASS results.
- **IMPLEMENTED** `rules` — Do not weaken tests to hide defects.
- **IMPLEMENTED** `rules` — Separate mocked tests from real database tests.
- **IMPLEMENTED** `rules` — Do not use production database for destructive tests.
- **IMPLEMENTED** `rules` — Telegram live smoke test requires real configured token.
- **IMPLEMENTED** `rules` — Report unavailable live verification as BLOCKED.

## BE-DEP-001 — PARTIAL

Implementation/evidence: Dockerfile, compose.yaml, scripts/, README.md; Docker executable missing

- **PARTIAL** `requirements` — Backend Dockerfile
- **IMPLEMENTED** `requirements` — Backend-owned compose configuration
- **IMPLEMENTED** `requirements` — PostgreSQL persistent storage
- **IMPLEMENTED** `requirements` — Private receipt volume
- **IMPLEMENTED** `requirements` — Backend startup command
- **IMPLEMENTED** `requirements` — Telegram bot startup command
- **IMPLEMENTED** `requirements` — Health and readiness endpoints
- **IMPLEMENTED** `requirements` — Migration command
- **IMPLEMENTED** `requirements` — Administrator initialization command
- **IMPLEMENTED** `requirements` — Backup and restore instructions
- **IMPLEMENTED** `requirements` — Graceful shutdown
- **IMPLEMENTED** `requirements` — Production environment example
- **IMPLEMENTED** `rules` — Do not modify frontend deployment files.
- **IMPLEMENTED** `rules` — Use port 8000 for development API.
- **IMPLEMENTED** `rules` — Bind local development services to loopback.
- **IMPLEMENTED** `rules` — Do not invent VPS credentials.
- **IMPLEMENTED** `rules` — Do not claim production deployment without verification.

## FINAL-01 — VERIFIED

- **IMPLEMENTED** Inspect current working tree.
- **IMPLEMENTED** Identify incomplete critical implementation.
- **IMPLEMENTED** Verify existing database availability.
- **IMPLEMENTED** Verify development environment configuration.
- **IMPLEMENTED** Start real backend API immediately on 127.0.0.1:8000.
- **IMPLEMENTED** Verify health and readiness endpoints.
- **IMPLEMENTED** Verify live OpenAPI endpoint.
- **IMPLEMENTED** Report API_READY immediately when startup succeeds.
- **IMPLEMENTED** Keep backend service running for Gemini integration.

## FINAL-02 — VERIFIED

- **IMPLEMENTED** Create isolated development ADMIN account.
- **IMPLEMENTED** Create isolated development OPERATOR account.
- **IMPLEMENTED** Create isolated development BARISTA account.
- **IMPLEMENTED** Assign test branches correctly.
- **IMPLEMENTED** Create clearly labeled development catalog data.
- **IMPLEMENTED** Create synthetic test orders and receipts.
- **IMPLEMENTED** Provide secure local test credential instructions.
- **IMPLEMENTED** Never commit test passwords or secrets.

## FINAL-03 — VERIFIED

- **IMPLEMENTED** Verify authentication and CSRF.
- **IMPLEMENTED** Verify administrator catalog CRUD.
- **IMPLEMENTED** Verify order creation.
- **IMPLEMENTED** Verify GPS and manual delivery address.
- **IMPLEMENTED** Verify cash payment confirmation.
- **IMPLEMENTED** Verify card transfer receipt submission.
- **IMPLEMENTED** Verify QR payment configuration.
- **IMPLEMENTED** Verify receipt rejection and approval.
- **IMPLEMENTED** Verify operator order acceptance.
- **IMPLEMENTED** Verify barista preparation and ready actions.
- **IMPLEMENTED** Verify order completion.
- **IMPLEMENTED** Verify collected revenue calculations.

## FINAL-04 — PARTIAL

- **IMPLEMENTED** Inspect Telegram bot entry point.
- **IMPLEMENTED** Verify all required routers are registered.
- **IMPLEMENTED** Verify registration and contact sharing.
- **IMPLEMENTED** Verify catalog and cart handlers.
- **IMPLEMENTED** Verify checkout handlers.
- **IMPLEMENTED** Verify GPS request_location handler.
- **IMPLEMENTED** Verify manual address handler.
- **IMPLEMENTED** Verify payment method selection.
- **IMPLEMENTED** Verify receipt upload handler.
- **IMPLEMENTED** Verify order tracking.
- **IMPLEMENTED** Verify notification worker.
- **BLOCKED** Start Telegram bot if BOT_TOKEN is configured.
- **IMPLEMENTED** If token is missing, report live Telegram test as BLOCKED and continue.

## FINAL-05 — PARTIAL

- **IMPLEMENTED** Check original TASKS.md requirements.
- **IMPLEMENTED** Fix missing critical handlers or endpoints.
- **IMPLEMENTED** Check promo codes and bonus operations.
- **IMPLEMENTED** Check referrals and favorites.
- **IMPLEMENTED** Check support and reviews.
- **IMPLEMENTED** Check reports and CSV export.
- **IMPLEMENTED** Check OCR availability.
- **IMPLEMENTED** Preserve manual receipt verification if OCR is unavailable.
- **IMPLEMENTED** Record every unfinished feature explicitly.

## FINAL-06 — IMPLEMENTED

- **IMPLEMENTED** Run final Ruff check.
- **IMPLEMENTED** Run final Mypy check.
- **IMPLEMENTED** Run complete Pytest suite.
- **IMPLEMENTED** Verify database migration consistency.
- **IMPLEMENTED** Verify actual API against published OpenAPI contract.
- **IMPLEMENTED** Fix critical contract mismatches.
- **IMPLEMENTED** Verify no critical security regressions.
- **IMPLEMENTED** Remove only verified unnecessary generated files.
- **IMPLEMENTED** Update TASKS.md.
- **IMPLEMENTED** Create final local Git commit.
