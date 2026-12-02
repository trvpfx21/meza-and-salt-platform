# 04 — MEZA & SALT New System Architecture

**Date:** 2 November 2026 · **Status:** approved direction (decisions confirmed by owner, 2 Nov 2026)
**Model:** single company, multi-branch restaurant + delivery platform · **Primary backend:** Python · **DB:** PostgreSQL

## 1. Architecture Decision Records (ADRs)

| # | Decision | Rationale |
|---|---|---|
| ADR-001 | **Own branches only** — no marketplace merchants in v1 | Owner decision (2 Nov 2026); matches brief ("not an open marketplace"). Branch schema leaves room for a future partner-owned branch flag; zero marketplace machinery (onboarding, commissions, split payouts) is built. |
| ADR-002 | **Own riders first; dispatch behind a provider interface** | Spec requires own fleet with GPS/dispatch/redispatch. `DispatchProvider` protocol lets an external courier (Glovo-ODR-style) plug in later without schema changes. Owner confirmed "partner-ready". |
| ADR-003 | **Web applications first, Android after** (rider app first, then customer) | Owner decision: fastest path to a testable end-to-end journey; all web apps share one API. Android returns to scope (it was removed from the old project) as React Native per spec. |
| ADR-004 | **Python FastAPI modular monolith** | Spec-mandated stack (FastAPI, SQLAlchemy, Alembic, Pydantic, Redis, Celery, WebSockets, pytest). One deployable, many modules — microservices deferred until measured need. |
| ADR-005 | **PostgreSQL is authoritative; Redis is disposable** | Redis holds pub/sub, caches and latest-GPS only. Any Redis loss degrades speed, never correctness (Yummix's fail-open lesson, source-verified). |
| ADR-006 | **Append-only `events` stream + optimistic `version` on orders** | Every state change is an event with global `seq`; `UPDATE … WHERE version=?` prevents lost updates (fixes Yummix's read-modify-write race). The event stream doubles as the WS replay log (network-recovery requirement). |
| ADR-007 | **Dispatch = durable DB state machine + Celery beat sweeps; escalation instead of auto-cancel** | Fixes the old project's in-process timer fragility (lost on restart) and Yummix's auto-cancel of paid orders: after N failed rounds the delivery goes `NEEDS_ATTENTION` on the branch board — a human decides, never silent failure. |
| ADR-008 | **Payments never client-trusted** | Callback is only a trigger: server re-queries the provider status endpoint, verifies amount/currency/externalId, then marks paid (MTN callbacks are unsigned — see `07-payments-research.md`). |
| ADR-009 | **WebSocket auth in the first message; rooms with seq replay** | Fixes old flaw (token in query string) and satisfies "recover correctly after network interruptions": client reconnects with `last_seq`, server replays missed events, then live. |
| ADR-010 | **All money in integer UGX (`BIGINT`)** | No floats; fees, discounts and totals computed server-side only (old project's price-tampering lesson kept). |
| ADR-011 | **Roles are distinct and branch-scoped** | Fixes "staff roles combined" audit blocker: CASHIER / KITCHEN / BRANCH_MANAGER / OWNER / RIDER / POS_DEVICE with a permission table; staff rows carry `branch_id`; owner bypasses scoping. |

## 2. System topology

```
 React web apps                    React Native apps
 customer site · owner · branch    rider app · customer app
 KDS · POS (Android handheld       (later — ADR-003)
 browsers) — FIRST
              │  HTTPS/JSON (OpenAPI)          │  WSS (rooms + seq replay)
              ▼                                ▼
 ┌───────────────────────────────────────────────────────────┐
 │              FastAPI modular monolith (Python)            │
 │  auth · customers · staff · permissions · branches        │
 │  menu · products · availability · inventory · cart        │
 │  checkout · orders · payments · delivery · riders         │
 │  dispatch · gps · notifications · pos · kitchen · reports │
 │  promotions · loyalty · reviews · support · audit         │
 │  realtime (WS + Redis pub/sub bridge)                     │
 └──────────────┬──────────────────┬─────────────────────────┘
                │                  │
     ┌──────────▼───────┐   ┌──────▼──────────────────────────┐
     │ PostgreSQL (auth)│   │ Redis: pub/sub · cache ·        │
     │ of every business│   │ latest GPS · rate limits        │
     │ fact             │   └──────┬──────────────────────────┘
     └──────────────────┘          │
        Celery worker + Celery beat (sweeps, retries, payments polling,
        availability reactivation, notifications, reconciliation)
```

All clients — website, POS, KDS, rider app — speak to **one API** and read **one order record** (spec requirement).

## 3. Module map (backend packages under `app/modules/`)

| Module | Owns | Key endpoints (illustrative) |
|---|---|---|
| auth | registration, login, OTP, JWT access/refresh, suspension | `POST /auth/register`, `/auth/login`, `/auth/otp/*` |
| customers | profiles, addresses (GPS + saved, accuracy flag) | `GET/POST /me/addresses` |
| staff + permissions | staff accounts, roles, permission checks, branch scoping | `POST /staff`, `GET /staff/me/permissions` |
| branches | branch CRUD, coordinates, hours, **operating state machine** | `POST /branches/{id}/state` (open/pause/resume/scheduled/emergency) |
| menu + products | categories, products, option groups/choices, images | `GET /branches/{id}/menu` |
| availability | per-branch availability + auto-reactivation | `POST /branches/{id}/products/{pid}/availability` |
| inventory | stock items, movements (selected extra) | `POST /inventory/movements` |
| cart | carts, line selections, server-side quotes | `POST /cart/quote` |
| checkout | address/zone validation, idempotency, order creation | `POST /checkout/orders` |
| orders | state machine, events, history, cancellation windows | `POST /orders/{id}/transition` |
| payments | provider modules (MTN, Airtel/aggregator, cash), webhooks, refunds | `POST /payments/webhook/{provider}` |
| riders | rider accounts, approval, presence, earnings | `POST /riders/me/presence`, `/riders/me/location` |
| dispatch | delivery records, offers, rounds, escalation, **provider interface** | internal services + `POST /dispatch/{delivery}/assign` (manual) |
| gps/tracking | durable recent positions, customer tracking feed | `GET /orders/{id}/tracking` |
| notifications | outbox, WS/in-app delivery, SMS/push adapters later | `GET /me/notifications` |
| pos / kitchen | POS order channel, KDS queue actions (same order pipeline) | `POST /pos/orders`, `POST /kds/orders/{id}/transition` |
| reports | branch-scoped analytics, CSV export, reconciliation views | `GET /reports/branches/{id}/sales` |
| promotions / loyalty / reviews / support | selected extras | `POST /coupons/validate`, `/reviews` |
| audit | security-relevant action log (separate from `events`) | `GET /audit (owner)` |
| realtime | WS rooms, auth, replay, Redis bridge | `WSS /ws` |

## 4. Order lifecycle (one owner per transition — Glovo/Yummix lesson)

```
            ┌──────────── customer (window: PLACED, ACCEPTED) ───────────┐
            │                                                             │
 PLACED ──► ACCEPTED ──► PREPARING ──► READY ──► ASSIGNED ──► PICKED_UP ──► OUT_FOR_DELIVERY ──► DELIVERED
   │           │             │            │          │            │
   │           │             │            │          │            └── rider + OTP verified
   │           │             │            │          └── system (rider accepted offer)
   │           │             │            └── dispatch starts here (delivery mode)
   │           │             │                    (pickup mode: READY ──► COLLECTED by staff/OTP)
   │           │             │
   ▼           ▼             ▼
 REJECTED   CANCELLED     CANCELLED         ESCALATION (not a status): delivery.NEEDS_ATTENTION
 (branch)   (customer/    (branch/owner/                 └─► board + notification, order stays READY
             system*)      owner)
```
\* system-cancel is allowed **only** for unpaid/expired holds in v1 — a paid order is never auto-cancelled for "no rider" (ADR-007).

**Enforcement:** a transition table `{from_state → {actor_role → to_state, guard}}` lives in one Python module; every transition runs in a transaction: check actor permission + branch scope + allowed edge → `UPDATE orders SET status, version=version+1 WHERE id=? AND version=?` → append `events` row → publish to Redis → WS rooms fan out. Illegal transitions return `409`; every actor×state combination has a pytest case.

**Cancellation windows:** customer may cancel until PREPARING (configurable to ACCEPTED per policy); branch staff until READY; owner any time before DELIVERED; refunds are a **separate state machine** (Yummix lesson): cancelling never waits on payment.

## 5. Branch operating controls (spec)

States: `OPEN → PAUSED → OPEN`, `→ CLOSED_SCHEDULED(reopen_at) → OPEN`, `→ CLOSED_EMERGENCY → OPEN`.
- **PAUSED blocks only new checkout/POS orders.** Accepted orders keep flowing through kitchen → dispatch → delivery (explicit test required).
- Every change writes an `events` row + audit; scheduled reopen executed by Celery beat (and re-checked on any read as a safety net).
- Product availability: `branch_products(available, available_until, reason)`; beat job reactivates at the exact timestamp unless staff changed it meanwhile; independent per branch.

## 6. Dispatch & redispatch (own riders + partner-ready)

1. Order hits **READY** (delivery mode) → `deliveries` row `SEARCHING`.
2. Beat sweep (≈3 s): candidates = approved, online, free riders sorted by distance to branch (Haversine with bounding-box prefilter; PostGIS optional later). **Fan-out top-K (3) offers**, 30 s expiry, exclusion of prior refusers per round.
3. **First accept wins** (transaction + row lock): sibling offers cancelled; `deliveries.rider_id` set — partial unique indexes guarantee **one active delivery per order and per rider** (spec: never duplicate active assignment).
4. Reject/expire → next round; after `MAX_ROUNDS` → `NEEDS_ATTENTION` (branch board alert + owner notification) with continuing slow retries; **manual dispatch/re-send always available** (old project's override buttons kept as design).
5. Partner path: `DispatchProvider` protocol (`quote/request/cancel/webhook`) — `InternalRiders` first; `GlovoODR` adapter behind config, verified only when real credentials exist (never claimed before then).
6. GPS: rider app posts location (throttled ≥5 s while active); latest in Redis, durable rows pruned; **only real device GPS is shown** — no simulated tracking anywhere.

## 7. Realtime & recovery

- Rooms: `order:{id}` (customer/branch/kitchen), `branch:{id}` (staff, KDS, POS), `rider:{id}`; subscription authorized by role + membership at connect (JWT in first message, ADR-009).
- Every publish carries the event's global `seq`. On reconnect the client sends `last_seq`; server replays from `events` then resumes live — **network interruption recovery is a tested requirement**.
- Redis pub/sub fans out across API workers; `events` in PostgreSQL is the durable truth.

## 8. Payments (detail: `07-payments-research.md`)

Provider modules behind one interface: `initiate → PENDING → (webhook trigger → server-side status re-query → SUCCESSFUL|FAILED) → REFUNDED`. Rules: own UUID stored **before** calling the provider, unique `(provider, event_uid)` on callbacks (duplicate protection), amount/currency/externalId verified, nightly reconciliation sweep, cash modes (`COD`, `AT_RESTAURANT`) settle without a provider. **Order becomes `PAID` only from server-verified provider state** — never from a client claim. Sandbox first; production readiness is never claimed without real credentials + E2E.

## 9. Security model

- JWT access (short) + refresh rotation; no secrets in URLs; bcrypt/argon password hashing; SMS OTP for customers (provider pending).
- Permission codes (`orders.accept`, `branch.pause`, `menu.edit`, `reports.view`, …) × roles; staff scoped by `branch_id`; owner global; POS devices are scoped accounts.
- Branch isolation enforced in the **repository layer** (every query carries the scope) + cross-branch 403 tests from sprint one (old IDOR never returns).
- Rate limits on auth and checkout; idempotency keys on order creation; audit log for privileged actions; CORS allow-list; structured logs without PII/secrets.

## 10. Non-functional & testing strategy

- **Concurrency:** optimistic versions + targeted unique constraints; pytest cases for double-accept, double-checkout, duplicate callback, simultaneous pause+order.
- **Persistence:** every business fact in PostgreSQL; Redis loss test; process-restart test (pending dispatch/payment work survives).
- **Test layers:** unit (state machines, pricing, fees) → integration (real PostgreSQL, real Redis) → contract (OpenAPI) → E2E journeys (Playwright: customer→branch→kitchen→rider→delivery→payment) → security (RBAC matrix, IDOR, WS auth) → load (k6 or locust, recorded honestly).
- **CI:** lint + typecheck + pytest on every change; RN builds in CI (old project's Android build never ran — not repeated).

## 11. Environments & deployment

- `docker-compose` local: postgres, redis, api, worker, beat, web, caddy (TLS in staging).
- Config via environment; secrets never committed (old `.session-secret` pattern rejected); seed commands create owner with a generated password printed once.
- Backups: nightly `pg_dump` + WAL archiving documented in `09-deployment-operations.md` (installation, backup, recovery, production-readiness checklist — written at M9).
