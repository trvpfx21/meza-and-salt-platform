# 06 — Implementation Roadmap

**Date:** 2 November 2026 · Sequencing follows the brief's Phase 9 rules: research → docs → architecture → database → backend → applications → realtime → dispatch → payments → tests → E2E → deployment docs. Owner decisions: own branches, own riders (+ partner seam), **web first, Android after**, extras in scope: promotions, loyalty, reviews, full inventory, media pipeline, external courier adapter.

## 0. Done at M0 (research & design — this document set)

| Deliverable | Where |
|---|---|
| Reference investigation reports (KFC, Glovo, Yummix) + evidence classes | `01-reference-research.md` |
| Existing code-mining report + previous bug analysis | `02-code-mining-and-bug-analysis.md` |
| Feature & workflow comparison matrix | `03-feature-matrix.md` |
| Architecture (ADRs, modules, state machines) | `04-system-architecture.md` |
| Database design | `05-database-design.md` |
| Payments research (MTN/Airtel/aggregators) | `07-payments-research.md` |
| Branch location verification | `08-branch-locations.md` |
| This roadmap | `06-implementation-roadmap.md` |

**Exit criterion to start M1:** owner approves this document set (no code before then, per brief).

## 1. Milestones

### M1 — Backend foundation
Scaffold FastAPI project, config, SQLAlchemy, Alembic baseline (all tables), error envelope, OpenAPI, docker-compose (postgres/redis/api), pytest harness with real-Postgres integration tests.
**Tests:** migrations run clean on empty DB; health endpoints; auth unit tests start.
**Exit:** `docker compose up` + `pytest` green.

### M2 — Identity, branches, catalog, availability
Auth module (register/login/OTP stub/refresh/suspension), roles + permission checks with branch scoping, branches CRUD + operating-state machine (open/pause/resume/scheduled/emergency), categories/products/option groups, per-branch availability with `available_until` auto-reactivation, menu images upload (media pipeline), seed of 3 branches + menu.
**Tests:** full RBAC matrix, cross-branch 403 (IDOR), pause-doesn't-cancel-active-orders, **availability reactivates at exact timestamp**, scheduled reopen fires.
**Exit:** branch manager of one branch provably cannot touch another branch.

### M3 — Cart, checkout, orders, realtime core, POS & KDS channel
Cart + server-side quote (zone fees, tamper-proof), idempotent checkout → order creation, full order state machine + `events` + optimistic versioning, cancellation windows, WS rooms with seq replay, POS order source, KDS queue (accept/prep/pack/ready), support tickets.
**Tests:** transition matrix (every actor × state), duplicate checkout, price tamper, **WS reconnect replay**, POS order enters same pipeline, kitchen updates broadcast.
**Exit:** scripted customer→kitchen journey passes on web API.

### M4 — Riders, dispatch, GPS, tracking
Rider accounts/approval/presence, GPS ingest (real only), offer state machine (fan-out, expiry, exclusion rounds, escalation, manual dispatch), one-active-delivery constraints, rider console API, customer tracking feed, OTP pickup/delivery verification, earnings.
**Tests:** two-rider claim race, rejection → redispatch → escalation, process-restart survives pending dispatch, GPS staleness, tracking replay after interruption, **never duplicate active assignment**.
**Exit:** delivery journey works end-to-end against API with simulated *clients* (real device GPS comes with M8).

### M5 — Payments
MTN MoMo module (sandbox), payment state machine, webhook + server-side verification, duplicate-callback protection, cash modes, refunds as separate machine, reconciliation sweep.
**Tests:** callback replay/duplicate, amount mismatch rejected, pending→success poll path, **client "success" claim ignored**, refund after cancel.
**Exit:** sandbox E2E: order paid only via verified provider status. (Airtel/aggregator integration starts only after commercial decision — see 07.)

### M6 — Remaining backend features
Notifications outbox (WS/in-app; SMS adapter interface ready), promotions/coupons, loyalty ledger, reviews, inventory movements, reports + CSV export, audit log views.
**Tests:** coupon concurrency/abuse, loyalty arithmetic, notification delivery after reconnect, branch-scoped report isolation.

### M7 — Web applications (ADR-003)
Customer website (browse → branch selection → cart → checkout → tracking → history → ratings), branch dashboard, owner dashboard, KDS screen, POS interface (Android-handheld-browser ready).
**Tests:** Playwright E2E per journey; visual/interaction checks against the reference-experience bar in `03-feature-matrix.md`.

### M8 — Android applications
Rider React Native app first (background GPS, offers, navigation handoff, OTP completion), then customer React Native app (or PWA decision point — owner confirmed apps in scope). CI builds from day one (old Gradle failure not repeated).
**Tests:** device/emulator journeys; GPS from real device; offline queue + reconnect.

### M9 — Hardening & release
Full E2E suite (customer→branch→kitchen→rider→tracking→delivery→payment reconciliation), security review (RBAC/IDOR/WS auth/rate limits), load test with recorded numbers, backup/restore drill, installation guide, deployment configuration, backup & recovery guide, **production readiness report** (honest — no readiness claim until tests pass).

## 2. Mapping to the brief's Phases 1–9
Phase 1 → M0/`01` · Phase 2 → M0/`02` · Phase 3 → M0/`03–06` · Phase 4 → M1–M6 · Phase 5 → M7–M8 · Phase 6 → spread across M2–M8 (each spec feature has a named test) · Phase 7 → M5 · Phase 8 → continuous, consolidated in M9 · Phase 9 → this sequence.

## 3. Risk register

| Risk | Status / mitigation |
|---|---|
| MTN production credentials & go-live lead time (~10 days per MTN FAQ) | Sandbox from M5; production application started **early** by owner; never claimed ready before real E2E |
| Airtel Uganda API paths/sandbox unverified (see 07) | Decision point: direct vs aggregator (Flutterwave/Pesapal verified options); adapter interface makes swap cheap |
| KTL Mall coordinates & exact mall name unverified (see 08) | Seed as approximate + field pin-drop task before launch |
| SMS/OTP provider not chosen | OTP interface ready; password fallback works; owner picks provider (cost/coverage) |
| Scope: 7 frontends | Strict milestone order; Android last (ADR-003); no UI is "done" without its E2E |
| OSRM demo router rate limits | Provider interface (OSM self-host or Google later) |
| Single-company future partner branches | Schema-ready (`branches` flag), zero code built now (ADR-001) |

## 4. Definition of done (every feature)
Implemented in Python module + Alembic migration if schema changed + OpenAPI entry + unit/integration tests incl. branch-isolation case + docs updated. **No feature is reported complete without its test actually running green** — test results are never invented (brief's execution rule).
