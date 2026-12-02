# 03 — Feature & Workflow Comparison Matrix

**Date:** 2 November 2026 · Evidence key: **[D]** documented · **[E]** inspected source · **[I]** inferred · **[U]** unverifiable.
Full sources: `docs/01-reference-research.md`.

## A. KFC (customer ordering benchmark)

| Reference | Observed functionality | How it operates | Evidence | M&S needs it? | Proposed implementation | Dependencies | Testing |
|---|---|---|---|---|---|---|---|
| KFC | Passwordless OTP sign-in (WhatsApp/SMS) | Code sent to phone; session persists across weak signal | [D] store notes | Yes (phone-first is right for UG) | JWT + SMS OTP (SMS adapter behind interface; password login retained as fallback) | SMS provider choice (owner) | Auth integration tests; OTP resend/rate-limit tests |
| KFC | Store selection derived from delivery address | Address → delivery zone → eligible store, saved addresses on welcome-back | [D] store notes | Yes | Branch selection API: GPS/address → nearest *open* branch within delivery zone; cart re-validated on branch change | Branch coordinates (see 08) | Branch-picking tests incl. closed/paused branch |
| KFC | Cart follows address change with re-price + re-validation | On address mutation: reprice, availability re-check, zone re-check, explicit diff to customer | [D] store notes | Yes — explicitly | Checkout quote endpoint is pure server-side; re-quote on address/branch change returns line-level diffs | Server pricing engine | Quote tests: tamper, zone change, item unavailable |
| KFC | Exact zone-based delivery fee in cart | Fee keyed to address/zone, updates instantly | [D] store notes | Yes | `zones`/fee rules per branch, computed server-side (UGX integer) | Delivery zones data | Fee matrix tests |
| KFC | Address-confirmation gate + device-pin distance warning | Colour-coded warning when GPS pin far from typed address | [D] store notes | Yes | Same gate in checkout; store both coordinates | Geocoding provider | Checkout E2E |
| KFC | Card + Mobile Money, **no cash**; "payment processing" retry state | Provider checkout with explicit pending state and cart protection | [D] store notes | Partially — we also need cash (spec) | MTN/Airtel modules + cash-on-delivery/cash-at-restaurant; pending state with retry; never client-trusted | MTN sandbox creds; Airtel decision | Payment callback/idempotency tests (Phase 7) |
| KFC | Tracking stages Accepted → Picked up → On the way → Delivered, reconnect catch-up | Live badge, lock-screen activity, state replay after reconnect | [D] store notes | Yes | WS rooms + event sequence replay (see architecture) | Realtime layer | Network-interruption replay tests |
| KFC | Rider identity revealed after pickup | Name shown once rider heads to store | [D] store notes | Yes | Expose rider name/phone only post-assignment per privacy rule | Riders module | Permission tests |
| KFC | Ratings + tagged comments from history | Star rating, tags (food/packaging/time) | [D] store notes | Yes (selected in scope) | `reviews` table tied to delivered orders only | Orders | Review constraint tests |
| KFC | Itemised discounts, voucher field, Deals page | Promo lines in cart total | [D] store notes | Yes (selected in scope) | Promotions/coupon engine with per-branch scope + usage limits | Promotions module | Coupon abuse/concurrency tests |
| KFC | Loyalty — **absent in Uganda** | — | [D absence] | Optional (selected) | Simple earn/redeem ledger, shipped after core | Loyalty module | Ledger arithmetic tests |
| KFC | Order history with type/location/number | — | [D] store notes | Yes (spec) | Customer order history endpoint + UI | Orders | Pagination/auth tests |

## B. Glovo (delivery & operations benchmark)

| Reference | Observed functionality | How it operates | Evidence | M&S needs it? | Proposed implementation | Dependencies | Testing |
|---|---|---|---|---|---|---|---|
| Glovo | Merchant-owned status transitions | Webhook in; merchant replies ACCEPTED / READY_FOR_PICKUP; platform owns dispatch legs | [D] Partner API guide | Yes — as an internal contract | Order state machine with **one owner per transition** (table in architecture doc) | Orders module | Exhaustive transition-table tests (every actor × state) |
| Glovo | Prep-time gates courier arrival | Order sent timed to prep; prep editable only pre-acceptance | [D] HubRise | Yes (v1: dispatch on READY) | Dispatch trigger on kitchen READY; optional pre-dispatch later (ADR) | Kitchen/KDS | Dispatch timing tests |
| Glovo | Store order gating `normal/busy/paused` | Store-level acceptance mode via API | [D] Outlet API | Yes (spec: pause/resume/emergency/scheduled reopen) | `branch_operating_state` machine; pause blocks **new** orders only, never cancels accepted ones | Branches module | Pause-during-active-orders tests |
| Glovo | Product `active` flags + sales buffer + "upload resets availability" warning | Per-store availability at API level | [D] API specs | Yes (spec: per-branch availability with auto-reactivation) | `branch_products.available_until` + reason + Celery reactivation job; explicit "bulk reset" warning in UI | Availability module | Auto-reactivation at exact time tests |
| Glovo | Dispatch: nearest courier, offer, timeout, redispatch | (internals not public — [U]) shape confirmed by ODR API: per-outlet orders, rider position, proof of delivery, status callbacks | [D] ODR API / [U] riderhub | Yes — core of spec | Internal offer state machine (offer → accept/reject/expire → next rider → escalation), plus **provider interface** for external couriers (ODR-style) | Riders, dispatch modules | Two-rider claim race, rejection → redispatch, escalation tests |
| Glovo | Four delivery models (own couriers, self-delivery, pickup, own-channel logistics) | Order payload carries service type | [D] HubRise/terms/ODR | Yes — first three; 4th = partner adapter | `fulfillment` (delivery/pickup) + `delivery_provider` (internal/partner) enum | Delivery module | Per-mode journey tests |
| Glovo | Delivery fee estimate per order | Fee/time estimate endpoints per order | [D] ODR API | Yes | Fee quote endpoint (zone + distance policy), server-computed | Zones | Fee tests |
| Glovo | Customer real-time tracking via rider position callbacks | Rider position streamed per order | [D] ODR API | Yes (spec: real GPS only — never simulated) | Rider GPS pings → Redis + durable recent-position store → WS fanout to customer room | GPS/tracking | GPS staleness + replay tests |
| Glovo | Merchant prep-time & menu-availability controls (GoDroid app) | Tablet app for accept/prep | [D] sell.glovoapp.com | Yes — as web KDS/POS (spec) | Web KDS with accept/prep/pack/ready, prep-time estimate field | Kitchen module | KDS journey tests |
| Glovo | Manager portal + performance analytics | Back office | [D] partner terms | Yes (owner + branch dashboards) | Reports module with branch-scoped queries | Reports | Branch-isolation report tests |
| Glovo | Contractual penalties for late prep / partner cancellations | Operational SLAs | [D] terms | Not for v1 | — | — | — |
| Glovo | Commission/marketplace economics | — | [D] terms | **No** — single-company model decided (ADR-001) | — | — | — |

## C. Yummix (source-code benchmark)

| Reference | Observed functionality | How it operates | Evidence | M&S needs it? | Proposed implementation | Dependencies | Testing |
|---|---|---|---|---|---|---|---|
| Yummix | Status-ownership table | One actor per status; restaurant dropdown read-only past READY | [E] `orderController.js:315` | Yes | Same idea, stronger: ownership table **+ optimistic `version` column + append-only `order_events`** | Orders | Transition matrix tests + concurrency |
| Yummix | Decoupled refund/cancellation state machine | Cancel never waits on payment; refund failures durable + retried + admin alert | [E] `orderModel.js` | Yes | `payments` state machine independent of `orders`; failed-refund escalation in reports | Payments | Callback/duplicate/refund tests |
| Yummix | Offer-timeout rider dispatch with exclusion list | 60 s offer, exclude previous refusers, 5 tries, cron sweeps | [E] `riderAssignmentService.js` | Yes (semantics) | Same semantics in Postgres + Celery beat; **escalate to human instead of auto-cancel after N tries** (ADR-007) | Dispatch | Timeout→next rider, all-refused escalation |
| Yummix | Cron-driven sweeps instead of in-process timers | Stateless scheduled processing | [E] README + code | Yes | Celery beat (architecture runs as containers, not serverless) | Celery/Redis | Restart-survival test: pending work completes after process bounce |
| Yummix | Cache fail-open to DB | Redis errors never break reads | [E] README | Yes | Redis used for pub/sub + cache; correctness never depends on it | Redis | Redis-down test |
| Yummix | Admin bootstrap off HTTP surface | CLI-only super-admin creation | [E] `scripts/createAdmin.js` | Yes | CLI/seed-command only owner creation | — | Test that no HTTP route creates owners |
| Yummix | Multi-app, one backend | 4 React apps share one API | [E] repo structure | Yes (spec) | Same topology: web apps + RN apps → one FastAPI backend | — | Contract tests shared across clients |
| Yummix | JWT roles scoped per app family | middleware rejects cross-role tokens | [E] middleware | Yes | Role + branch claims; cross-role rejection tests | Auth | RBAC suite |
| Yummix | Polling GPS (30 s) / offers (8 s) | client polls endpoints | [E] README | No — spec demands reliable real-time | WebSockets + replay (KFC-grade reconnect) | Realtime | Reconnect tests |
| Yummix | Stripe + marketplace + MongoDB | — | [E] | No (wrong payments/db/model) | MTN/Airtel + PostgreSQL, own branches only | — | — |

## D. Net synthesis — what each reference contributes to M&S v1

| From | Take |
|---|---|
| **KFC** | Customer-experience contract: address-derived branch selection, cart-follows-address re-validation, exact fees, pending-payment honesty, reconnect-safe tracking, ratings |
| **Glovo** | Operational contract: owned status transitions, `normal/busy/paused` store gating, availability toggles, timed dispatch, estimate endpoints, rider-position tracking, four fulfillment models (minus marketplace) |
| **Yummix** | Implementation patterns (source-verified): ownership enforcement, refund decoupling, offer-timeout dispatch with exclusion, cron sweeps, fail-open caching, CLI admin — with its races and polling deliberately not inherited |
