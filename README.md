# MEZA & SALT — New System (Python backend)

Greenfield rebuild of MEZA & SALT: a **single-company, multi-branch restaurant and delivery platform** (Kisementi · KTL Mall Kyanja · Palm Village Mall Kansanga) with its own rider fleet, POS, kitchen display and customer apps — all served by **one Python backend**.

> The previous project (`C:\Users\trvpfx\Desktop\meza-and-salt-main`, TypeScript/Express/SQLite) is treated as **research material only**. Its architecture is not the foundation of this system; lessons from it are recorded in `docs/02-code-mining-and-bug-analysis.md`.

## Decisions locked (2 Nov 2026)
1. **Own branches only** — no marketplace merchants (ADR-001).
2. **Own riders first**, dispatch behind a provider interface so external couriers can plug in later (ADR-002).
3. **Web applications first**, then Android — rider app first, customer app second (ADR-003).
4. Extras in v1: promotions/coupons, loyalty, reviews, full inventory, dish-media pipeline, external-courier adapter.

## Stack
Python · FastAPI · PostgreSQL · SQLAlchemy · Alembic · Pydantic · Redis · Celery (+beat) · WebSockets · Pytest — modular monolith. The web client is dependency-free HTML/CSS/JS served by the same FastAPI app (`app/static/`), so the whole system runs with one Python process; the Android app (M8) is still to come.

## Documentation (read in order)
| Doc | Contents |
|---|---|
| `docs/01-reference-research.md` | KFC / Glovo / Yummix investigation reports with evidence classes and sources |
| `docs/02-code-mining-and-bug-analysis.md` | Old project component mining table + why it failed |
| `docs/03-feature-matrix.md` | Feature/workflow comparison matrix and what we take from each reference |
| `docs/04-system-architecture.md` | ADRs, module map, order state machine, dispatch, realtime, payments, security |
| `docs/05-database-design.md` | PostgreSQL schema, constraints, indexes, migration strategy |
| `docs/06-implementation-roadmap.md` | Milestones M0–M9, risk register, definition of done |
| `docs/07-payments-research.md` | MTN MoMo / Airtel / aggregator findings + binding design rules |
| `docs/08-branch-locations.md` | Verified/approximate branch coordinates for seed data |
| `docs/09-dispatch-and-rider-performance.md` | Dispatch research (DoorDash/Glovo/Meituan class), the implemented algorithm, ranking and tuning knobs |
| `docs/10-rider-app.md` | The rider app: dashboard, offers, live navigation, earnings, pay rule, Kampala map fence, branch pin picker |
| `references/Yummix/` | Cloned MIT reference repository (source inspection only — not shipped) |

## Status

| Area | State |
|---|---|
| M0 research & design (docs 01–08) | **Complete** |
| M1–M4 backend (auth/RBAC, branches, catalog, cart/checkout, orders/POS, dispatch, payments, realtime, loyalty, reports) | **Implemented** — 53 tests, all passing |
| Web client (customer ordering, kitchen board, rider console, owner overview) | **Implemented** — served at `/` |
| Rider map console (Glovo-style: map-first, status pill, offer card, ETA, route) | **Implemented** — Leaflet + OpenStreetMap + OSRM |
| Customer live tracking map | **Implemented** — `/api/orders/{id}/track` |
| Rider branch registration (riders only get their own branch's orders) | **Implemented** — dispatch filters on `rider_profiles.current_branch_id` |
| Auto-dispatch at branch acceptance, continuous re-offer, manual assignment pool | **Implemented** — see `docs/09` |
| Rider acceptance rate, on-time rate, live leaderboard | **Implemented** — `/api/branches/{id}/riders/leaderboard` |
| Owner console: create branches, cashiers, managers and riders | **Implemented** — `/api/branches`, `/api/admin/users` + UI |
| Nearest-branch suggestion from the customer's location | **Implemented** — `/api/nearest-branch` |
| Light/dark theme, brand palette from mezaandsalt.com (#FF4500) | **Implemented** |
| Rider cash wallet (COD cash tracked until staff confirm hand-over) | **Implemented** — `rider_cash_entries` ledger |
| Light/dark theme, brand palette from mezaandsalt.com (#FF4500) | **Implemented** |
| Alembic baseline + demo seed | **Implemented** (`alembic/`, `scripts/seed.py`) |
| Hardening for production (Postgres + Redis/Celery, real provider keys) | **Not done** — see below |
| Android apps (M8) | **Not started** |

What is *not* claimed: this is not production-ready. Tests run against SQLite because this machine has no Docker/PostgreSQL; the schema is written portably (`JSON().with_variant(JSONB, "postgresql")`) and `docker-compose.yml` + Alembic ship for the Postgres path, but the Postgres run itself has not been exercised. Redis/Celery are replaced by an in-process bus (`app/services/bus.py`) with the same publish/subscribe seam; multi-process deployments must swap in the Redis adapter. Payments run in stub mode until MTN credentials exist (Airtel Money returns an honest 501 pending the provider decision in `docs/07`).

## How an order flows

```
customer orders  →  branch dashboard (live, with sound)  →  branch ACCEPTS
   ↓                                                        ↓
kitchen cooks (ETA countdown shown everywhere)      dispatch opens a round
                                                          ↓
                     ranked riders are offered (20s) → accept / decline
                                                          ↓
        decline or timeout → next rider, then new rounds every 20s, forever
        nobody free → branch alerted, search continues, dispatcher may assign
                                                          ↓
                       order ready → rider picks up (code) → delivered
```

Riders are ranked by `0.6 × acceptance rate + 0.4 × distance to the kitchen`.
A rider registered to Kyanja is never offered a Kansanga order, and dispatch
never cancels an accepted order. Full rationale and tuning knobs:
`docs/09-dispatch-and-rider-performance.md`.

## Delivery, tracking and cash

**Branch-scoped riders.** Each rider is registered to one branch (`rider_profiles.current_branch_id`).
Dispatch only offers them that branch's orders — a Kyanja rider never sees a Kansanga order. If no
rider for that branch is approved, on duty and free, the round escalates to a human instead of
borrowing a rider from another branch. A manager moves a rider with
`POST /api/branches/{id}/riders/{rider_id}/branch`; a rider claims their branch once via
`PUT /api/rider/branch` and cannot move themselves afterwards.

**Rider app.** Map-first like Glovo: a pinned online/offline switch, today's deliveries, earnings
and cash on the same screen, offers with their expiry and what the rider will earn, and a full-screen
**navigation mode** that routes to the store before pickup and to the customer after it, recalculating
as the rider moves (turn instruction, distance and ETA all update). Riders are kept out of the customer
menu and the business consoles in both the UI and the API. Details: `docs/10-rider-app.md`.

**Offer takeover.** A new offer does not sit in a list — it takes over the rider's screen,
rings, and shows a 20-second countdown with exactly two buttons, Accept and Decline. If it is
not answered the offer lapses and the order is re-offered to the next free rider; declining is
recorded against the acceptance rate and the order keeps circulating until someone takes it.

**Owner carousel.** The home page carries an auto-advancing product carousel the owner controls
from the Owner console (`/api/hero-slides`): headline, one line, badge, the product it links to,
which branch, and position. Slides are lightweight CSS transforms, pause on hover, and respect
`prefers-reduced-motion`; discount badges shimmer.

**Confirmations.** The rider confirms **pickup** (one tap at the store, gated on the kitchen
marking the order ready) and **drop-off** at the door. Drop-off normally takes the customer's
6-digit code; if the customer cannot give it the rider records a reason instead, which is
stored on the order's event history as `rider_confirmed_without_code` — a silent delivery is
refused.

**Earnings.** A delivery pays `max(2,500 UGX, 75% of the delivery fee)`, configurable as
`RIDER_PAY_SHARE` / `RIDER_PAY_MIN_UGX`. `GET /api/rider/stats` returns today / week / all-time
deliveries and pay, cash on hand, acceptance, on-time rate, branch rank and the last 30 deliveries;
the **Earnings** tab renders it.

**Kampala only.** Every map is fenced to the metro area (≈0.185–0.495 N, 32.35–32.80 E) with a
minimum zoom, and the owner drops a pin on a map to place a new branch instead of typing coordinates.

The customer order page shows the kitchen, the drop-off and the rider on the same map with the
driving route.

| Layer | Service | Cost | Notes |
|---|---|---|---|
| Tiles | OpenStreetMap (`tile.openstreetmap.org`) | free | attribution required; heavy production traffic should move to a paid tile host (MapTiler, Mapbox, Thunderforest) |
| Routing / distance / ETA | OSRM public demo (`router.project-osrm.org`) | free | demo server, rate-limited; production should self-host OSRM or use a paid routing API. The UI degrades to a dashed straight line when routing is unreachable |
| Reverse geocoding (address prefill) | Nominatim (`nominatim.openstreetmap.org`) | free | usage policy requires a real User-Agent and low volume; the typed address always remains authoritative |

No API keys are needed for the stack above. Swapping in a keyed provider only touches `MAP_TILES`
and `OSRM` in `app/static/app.js`.

**Honest GPS.** Rider fixes are stored with `source` (`device` or `simulated`) and surfaced with their
age. Going online starts a device GPS watch that posts every fix, so the customer and the branch see
the same movement. The customer map labels a simulated position as *simulated* and never presents it
as live; the navigation demo walks a labelled simulated rider along the road for testing without a
phone.

**Cash wallet.** Cash-on-delivery money is company money the moment the rider takes it. Every
collection and hand-over is an immutable `rider_cash_entries` row, so
`cash_on_hand = collected − settled` is always derivable:

```bash
GET  /api/rider/cash                                   # rider: balance + history
GET  /api/branches/{id}/riders                         # staff: who is holding how much
POST /api/branches/{id}/riders/{rider_id}/cash/settle   # staff confirm cash received
```

Riders cannot write a settlement themselves, and a settlement above the outstanding balance is
rejected (`409 over_settlement`) — that is the control that stops cash quietly walking away.

## Run it locally

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # Windows; use .venv/bin/pip elsewhere
.venv/Scripts/python -m scripts.seed              # 3 branches, demo menu, demo accounts
.venv/Scripts/python -m uvicorn app.main:app --reload --port 8000
```

Open `http://127.0.0.1:8000/` for the web client and `/docs` for the API schema.

Demo accounts (password `Password1!`): `owner@meza.test`, `manager@kisementi.test`, `staff@kisementi.test`, `rider@meza.test`, `cust@meza.test`.

Tests: `.venv/Scripts/python -m pytest -q`

## Honest gaps before launch
1. **KTL Mall Kyanja coordinates** are an OSM approximation — owner must pin-drop on site (docs/08).
2. **MTN MoMo sandbox credentials** are required to replace stub payments; callbacks are treated as untrusted until re-verified against the status endpoint.
3. **Airtel Money** is intentionally unimplemented (501) until the provider/aggregator decision is made.
4. **SMS OTP** uses a stub adapter; no provider is wired (the code is returned in dev only).
5. **Postgres + Redis/Celery path** is configured but not yet run on this machine.
6. **Map providers** are the free OSM demo servers: fine for testing, not for production volume.
   Budget for a tile host and self-hosted OSRM before opening to customers.
7. **Android apps** and the external-courier adapter (feature-flagged) are outstanding.
