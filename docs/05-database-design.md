# 05 — Database Design (PostgreSQL)

**Date:** 2 November 2026 · Companion to `04-system-architecture.md`. Migrations via **Alembic only** (no runtime schema mutation — old project's `try{ALTER}catch{}` pattern explicitly rejected).
**Conventions:** `BIGINT` surrogate PKs; `public_id` ULID for orders/payments/coupons exposed to clients; money columns `*_ugx BIGINT NOT NULL CHECK (>= 0)`; `TIMESTAMPTZ`; `created_at/updated_at` everywhere; soft flags (`active/archived`) instead of deletes for referenced rows. Enums implemented as `TEXT + CHECK` (simpler migrations than PG enums).

## 1. Identity & access

| Table | Key columns | Constraints / indexes |
|---|---|---|
| `users` | `id`, `phone` (UG format), `email`, `password_hash`, `display_name`, `type` CHECK in (`CUSTOMER`,`STAFF`,`RIDER`,`DEVICE`), `status` CHECK in (`ACTIVE`,`SUSPENDED`), timestamps | UNIQUE(phone) where not null; UNIQUE(email) where not null; INDEX(status) |
| `user_roles` | `user_id`, `role` CHECK in (`CUSTOMER`,`CASHIER`,`KITCHEN`,`BRANCH_MANAGER`,`OWNER`,`RIDER`,`POS_DEVICE`), `branch_id` NULL (= global/owner) | UNIQUE(user_id, role, branch_id); FK cascade; **branch-scoping lives here** (ADR-011) |
| `otp_codes` | `id`, `user_id`, `purpose`, `code_hash`, `expires_at`, `consumed_at` | INDEX(user_id, purpose, consumed_at) |
| `refresh_tokens` | `id`, `user_id`, `token_hash`, `family`, `expires_at`, `revoked_at` | UNIQUE(token_hash); rotation reuse ⇒ revoke family |

## 2. Branches & delivery configuration

| Table | Key columns | Constraints / indexes |
|---|---|---|
| `branches` | `id`, `code` (unique slug), `name`, `address_line`, `latitude`, `longitude`, `coordinate_source` (e.g. `approximate_osm_anchor`), `phone`, `operating_state` CHECK in (`OPEN`,`PAUSED`,`CLOSED_SCHEDULED`,`CLOSED_EMERGENCY`), `operating_reason`, `reopen_at`, `active` | UNIQUE(code); INDEX(operating_state); CHECK coords in range |
| `branch_hours` | `branch_id`, `dow` 0–6, `opens_at` time, `closes_at` time | UNIQUE(branch_id, dow) |
| `delivery_zones` | `id`, `branch_id`, `name`, `fee_ugx`, `min_order_ugx`, `radius_km` (v1) / `geojson` (later), `eta_minutes`, `active`, `priority` | INDEX(branch_id, active) — **fee rules live here, computed server-side only** |
| `branch_status_history` | `branch_id`, `from_state`, `to_state`, `reason`, `actor_id`, `created_at` | INDEX(branch_id, created_at) |

## 3. Catalog & per-branch availability

| Table | Key columns | Constraints / indexes |
|---|---|---|
| `categories` | `id`, `name`, `sort_order`, `active` | UNIQUE(name) |
| `products` | `id`, `public_id`, `name`, `description`, `image_url`, `category_id`, `base_price_ugx`, `active`, `archived` | INDEX(category_id, active) |
| `option_groups` | `id`, `product_id`, `name`, `required`, `min_select`, `max_select`, `sort_order` | INDEX(product_id) |
| `option_choices` | `id`, `group_id`, `name`, `price_delta_ugx`, `active`, `sort_order` | INDEX(group_id) — **normalized (old JSON-blob `options` replaced)** |
| `branch_products` | `branch_id`, `product_id`, `on_menu` (listed at this branch), `available` (sellable now), `unavailable_reason`, `available_until` (auto-reactivation), `price_override_ugx` NULL, `updated_at`, `updated_by` | PK(branch_id, product_id); **partial INDEX(available_until) WHERE available=false AND available_until IS NOT NULL** (beat job scan); per-branch prices supported (ADR/matrix) |
| `inventory_items` | `id`, `branch_id`, `name`, `unit`, `sku`, `reorder_level` | INDEX(branch_id) |
| `stock_movements` | `id`, `item_id`, `delta`, `reason` CHECK in (`PURCHASE`,`USAGE`,`WASTE`,`ADJUST`), `order_id` NULL, `actor_id`, `created_at` | INDEX(item_id, created_at) |

## 4. Customers, carts, checkout

| Table | Key columns | Constraints / indexes |
|---|---|---|
| `customer_profiles` | `user_id` PK, `default_address_id`, `loyalty_points` (denormalized mirror of ledger) | FK |
| `customer_addresses` | `id`, `user_id`, `label`, `line_text`, `latitude`, `longitude`, `geo_accuracy` CHECK in (`EXACT`,`APPROXIMATE`), `is_default` | INDEX(user_id) |
| `carts` | `id`, `user_id`, `branch_id`, `mode` CHECK in (`DELIVERY`,`PICKUP`), `address_id`, `updated_at` | UNIQUE(user_id, branch_id) |
| `cart_items` | `id`, `cart_id`, `product_id`, `quantity`, `selections` JSONB (group→choice ids), `notes` | FK cascade; prices **never** stored here — quote computes from catalog |
| `idempotency_keys` | `key` PK, `user_id`, `request_hash`, `order_id`, `created_at` | UNIQUE(key); reuse with different hash ⇒ 409 (old project's proven rule, ported) |

## 5. Orders (heart of the system)

| Table | Key columns | Constraints / indexes |
|---|---|---|
| `orders` | `id`, `public_id` ULID, `branch_id` NOT NULL, `customer_id` NULL (POS walk-in), `source` CHECK in (`WEB`,`APP`,`POS`,`KDS`), `mode` CHECK in (`DELIVERY`,`PICKUP`), `status` CHECK in (`PLACED`,`ACCEPTED`,`PREPARING`,`READY`,`ASSIGNED`,`PICKED_UP`,`OUT_FOR_DELIVERY`,`DELIVERED`,`COLLECTED`,`CANCELLED`,`REJECTED`), **`version` INT**, money: `subtotal_ugx`,`discount_ugx`,`delivery_fee_ugx`,`total_ugx`,`currency` default `'UGX'`, `payment_state` CHECK in (`UNPAID`,`PENDING`,`PAID`,`COD_PENDING`,`PARTIALLY_REFUNDED`,`REFUNDED`), `payment_method`, address snapshot + `dropoff_lat/lng` + `instructions`, `scheduled_time`, `track_token`, lifecycle timestamps, `cancelled_by`,`cancel_reason` | UNIQUE(public_id), UNIQUE(track_token); INDEX(branch_id, status), INDEX(customer_id, created_at), INDEX(status) — **`branch_id` NOT NULL = branch isolation at the schema level** |
| `order_items` | `id`, `order_id`, `product_id`, `name_snapshot`, `unit_price_ugx`, `quantity`, `line_total_ugx`, `selections` JSONB, `notes` | INDEX(order_id); snapshots preserve history when menus change |
| `events` | **`seq` BIGSERIAL PK (global replay cursor)**, `type` (e.g. `order.status_changed`, `dispatch.offer_created`, `branch.state_changed`, `availability.changed`), `branch_id`, `order_id` NULL, `actor_type`, `actor_id`, `payload` JSONB, `created_at` | INDEX(order_id, seq), INDEX(branch_id, seq), INDEX(type, created_at) — append-only; serves audit-of-orders **and** WS replay (ADR-006) |
| `support_tickets` / `support_messages` | ported from old system (order_id, branch_id, reason, status; message threads) | INDEX(branch_id, status) |

**Transition enforcement:** application-level transition table + `version` optimistic lock (single `UPDATE … WHERE version=?`), verified by exhaustive actor×state tests. No trigger magic — business rules stay readable and tested.

## 6. Payments

| Table | Key columns | Constraints / indexes |
|---|---|---|
| `payments` | `id`, `public_id`, `order_id`, `provider` CHECK in (`MOMO`,`AIRTEL`,`AGGREGATOR`,`CASH`,`CARD_FUTURE`), `state` CHECK in (`INITIATED`,`PENDING`,`SUCCESSFUL`,`FAILED`,`CANCELLED`,`REFUNDED`), `amount_ugx`, `provider_ref` (MTN `X-Reference-Id`), `idempotency_key`, `external_id`, `payer_msisdn`, `verified_at`, `failure_reason` | UNIQUE(idempotency_key); UNIQUE(provider, provider_ref) WHERE NOT NULL; INDEX(order_id) |
| `payment_events` | `id`, `payment_id`, `provider`, `event_uid`, `direction` CHECK in (`CALLBACK`,`POLL`,`REQUEST`), `payload` JSONB, `received_at`, `processed_at` | **UNIQUE(provider, event_uid) = duplicate-callback protection**; INDEX(payment_id, received_at) |
| `refunds` | `id`, `payment_id`, `amount_ugx`, `state`, `provider_ref`, `attempts`, `last_error` | INDEX(payment_id); independent of order status (Yummix lesson) |
| `reconciliation_runs` | `id`, `provider`, `period_start/end`, `matched`, `mismatched`, `report` JSONB, `created_at` | nightly Celery job |

## 7. Riders, dispatch, tracking

| Table | Key columns | Constraints / indexes |
|---|---|---|
| `rider_profiles` | `user_id` PK, `approval` CHECK in (`PENDING`,`APPROVED`,`REJECTED`,`SUSPENDED`), `vehicle`, `document_refs` JSONB, `earnings_account` | FK users |
| `rider_presence` | `user_id` PK, `presence` CHECK in (`OFFLINE`,`ONLINE`), `op_status` CHECK in (`FREE`,`BUSY`), `latitude`,`longitude`,`last_seen` | INDEX(presence, op_status); durable fallback of Redis state |
| `rider_locations` | `rider_id`, `latitude`, `longitude`, `at` (pruned > 7 days; full trail kept only during active deliveries) | INDEX(rider_id, at) — **real GPS only** |
| `deliveries` | `id`, `order_id` UNIQUE (one delivery per order), `state` CHECK in (`SEARCHING`,`OFFERING`,`ASSIGNED`,`PICKED_UP`,`IN_TRANSIT`,`DELIVERED`,`FAILED`,`CANCELLED`), `provider` CHECK in (`INTERNAL`,`PARTNER`), `rider_id` NULL, `rounds`, `needs_attention` BOOL, `otp_code`, lifecycle timestamps | **partial UNIQUE(rider_id) WHERE state IN (`ASSIGNED`,`PICKED_UP`,`IN_TRANSIT`)** ⇒ a rider can hold only one active delivery; INDEX(state) for sweeps |
| `delivery_offers` | `id`, `delivery_id`, `rider_id`, `round`, `state` CHECK in (`PENDING`,`ACCEPTED`,`REJECTED`,`EXPIRED`,`CANCELLED`), `offered_at`, `expires_at`, `responded_at` | INDEX(expires_at) WHERE state=`PENDING`; INDEX(delivery_id, state); acceptance happens in one transaction (row lock on `deliveries`) |
| `dispatch_escalations` | `delivery_id`, `round`, `notified_at`, `acknowledged_by` | audit of NEEDS_ATTENTION handling |

## 8. Notifications, promotions, loyalty, reviews

| Table | Key columns | Constraints / indexes |
|---|---|---|
| `notifications` | `id`, `user_id`, `type`, `title`, `body`, `data` JSONB, `read_at`, `created_at` | INDEX(user_id, created_at) |
| `notification_outbox` | `id`, `notification_id`, `channel` CHECK in (`WS`,`SMS`,`PUSH`,`EMAIL`), `state` CHECK in (`PENDING`,`SENT`,`FAILED`), `attempts`, `next_attempt_at`, `provider_ref` | INDEX(state, next_attempt_at) — **outbox pattern: durable until delivered** |
| `promotions` | `id`, `name`, `kind` CHECK in (`PERCENT`,`FIXED`,`FREE_DELIVERY`), `value`, `scope` CHECK in (`ALL`,`BRANCH`), `branch_id`, `starts_at`, `ends_at`, `active` | INDEX(starts_at, ends_at) |
| `coupon_codes` | `code` PK, `promotion_id`, `branch_id`, `max_redemptions`, `per_customer_limit`, `redeemed_count`, `active` | CHECK(redeemed_count <= max_redemptions) |
| `coupon_redemptions` | `id`, `code`, `order_id`, `customer_id`, `amount_ugx` | UNIQUE(order_id, code); INDEX(customer_id, code) |
| `loyalty_accounts` | `customer_id` PK, `points` | CHECK(points >= 0) |
| `loyalty_transactions` | `id`, `customer_id`, `delta`, `reason` CHECK in (`EARN`,`REDEEM`,`ADJUST`), `order_id` | append-only ledger; balance = sum (trigger-checked in tests) |
| `reviews` | `id`, `order_id` UNIQUE (one review/order), `customer_id`, `branch_id`, `rating` CHECK 1–5, `tags` TEXT[], `comment` | INDEX(branch_id, created_at) — only for `DELIVERED`/`COLLECTED` (app guard + test) |
| `audit_logs` | `id`, `actor_type`, `actor_id`, `action`, `target`, `detail` JSONB, `ip`, `created_at` | INDEX(created_at) — security actions, distinct from `events` |

## 9. Relationship overview (cardinality)

```
users 1─* user_roles *─1 branches          branches 1─* branch_products *─1 products
users 1─1 customer_profiles 1─* addresses  products 1─* option_groups 1─* option_choices
users 1─1 rider_profiles 1─1 rider_presence branches 1─* delivery_zones
orders *─1 branches, *─1 customers, 1─* order_items, 1─0..1 deliveries, 1─* payments, 1─* events
deliveries 1─* delivery_offers *─1 users(riders)     payments 1─* payment_events, 1─* refunds
carts 1─* cart_items                                   orders 1─* support_tickets 1─* support_messages
```

## 10. Migration & seeding strategy

1. Alembic baseline from this design; every change is a reviewed migration with a downgrade path.
2. Seed command (`alembic seed` / `python -m app.cli seed`): three verified branches (coordinates + `coordinate_source` from `08-branch-locations.md`), menu from the old project's seed content, **owner account with generated password printed once** (no published demo passwords), zones/fees, no fake orders.
3. Reference data (zones, roles) versioned in migrations; runtime never alters schema.
4. Test databases are created fresh per run (integration suite), never the dev database (old project's simulation discipline kept).
