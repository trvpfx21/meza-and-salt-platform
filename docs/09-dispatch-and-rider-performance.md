# 09 — Dispatch, rider assignment and performance (research + implementation)

Status: implemented. Companion to `docs/04` (ADR-002) and `README.md`.

## 1. What commercial systems actually do

Research notes from public design write-ups of DoorDash/Glovo/Deliveroo-class
dispatch and Meituan's published dispatching paper:

| Step | What they do | Why |
|---|---|---|
| **Filter** | Drop riders who are offline, outside the dispatch radius, unapproved, or already carrying the maximum number of orders | Offering work that cannot be taken burns the offer window |
| **Score** | Rank survivors by distance/ETA to the *pickup*, current load, and rider acceptance rate; Meituan-style batch optimisers solve a global assignment every ~30s at city scale | Closest rider is usually fastest, but a rider who never accepts wastes the round |
| **Offer with a timeout** | Push one order to one rider with a 10–45s countdown; reserve the rider for that window (SETNX-style lock) so two orders cannot grab them | The timeout+retry loop *is* the core algorithm |
| **Retry** | On decline or timeout, release the rider and try the next candidate. Decliners can be retried after a cooldown (~3 min) | One decline is not a strike; the order must keep moving |
| **Keep searching** | When nobody is free the job stays in SEARCHING; radius can grow; after N rounds a dispatcher/support alert goes out. The order is **not** cancelled | Cancelling a paid, accepted order is the worst outcome for the customer |
| **Manual fallback** | A dispatcher can force-assign from a list of available riders, recorded in the audit trail | Local knowledge beats the algorithm at the edges |
| **Acceptance rate** | Repeated declines and timeouts damage the rider's rate, which feeds the next scoring round | Behaviour, not just proximity, decides who gets the next job |

Two things the big platforms do **not** do: assign to a rider of another store's
fleet, or silently drop an order when the search is slow.

## 2. What this system does now

Implemented in `app/services/dispatch.py`, wired from `app/routers/orders.py`.

1. **Dispatch starts when the branch accepts the order**, not when the food is
   ready. The rider is reserved while the kitchen cooks, sees a live
   "kitchen preparing — ready in ~X min" countdown, and picks up the moment the
   kitchen marks it ready.
2. **Offers are scoped to the branch.** A rider is registered to one branch
   (`rider_profiles.current_branch_id`); they are never offered another branch's
   order. Cross-branch claims are rejected (`wrong_branch`).
3. **Candidates are ranked**, not broadcast:

   ```
   score = 0.6 × acceptance_rate + 0.4 × proximity_to_kitchen
   ```

   Acceptance rate uses offers *received* over offers *accepted*; a rider never
   offered work starts at 1.0 so nobody is buried before their first offer.
   Re-offering the same order in a later round does **not** increment
   `offers_received` again — otherwise a slow kitchen would quietly destroy a
   good rider's rate.
4. **Offers expire after 20s** and are immediately re-offered. The rider app rings and counts down for that whole window; no answer means the job moves on. Declining moves
   the order to the next ranked rider straight away (`reject_offer` → new round,
   decliner excluded for 3 minutes).
5. **The search never stops.** After `ALERT_AFTER_ROUNDS` (3) the branch gets an
   in-app notification and a `dispatch.escalated` event *every round*, and rounds
   keep opening. Dispatch never cancels an accepted order.
6. **A background sweeper** (`app/main.py`, every 15s) expires stale rounds and
   re-offers, so the loop runs without an external beat process. Disable with
   `DISPATCH_WORKER=0` (tests do this).
7. **A rider coming online immediately drains the branch queue**
   (`redispatch_waiting`) instead of waiting for the next sweep. The same happens
   when a rider completes a delivery.
8. **Manual assignment**: `GET /api/branches/{id}/dispatch/available-riders`
   lists online, free, branch riders ordered by the same score, with distance and
   acceptance rate. `POST /api/orders/{id}/dispatch/manual` force-assigns and
   cancels competing offers.

## 3. Performance and ranking

`rider_profiles` carries `offers_received`, `offers_accepted`, `offers_declined`,
`deliveries_completed`, `on_time_deliveries`, `last_offer_at`.

`GET /api/branches/{id}/riders/leaderboard` returns a live ranking:

```
score = 0.60 × acceptance_rate
      + 0.25 × on_time_rate      (falls back to acceptance before any delivery)
      + 0.15 × min(deliveries / 20, 1)
```

A delivery counts as **on time** when `delivered_at − ready_at ≤ ON_TIME_MINUTES`
(default 30, `app/config.py`). The ranking is recomputed on every read, so it
moves as riders work. The owner console shows rank, accept %, declines, on-time %
and score per rider.

## 4. Tuning knobs

| Setting | Default | Where |
|---|---|---|
| Offer window | 20s | `OFFER_TIMEOUT_SECONDS` |
| Rounds before the branch is alerted | 3 | `ALERT_AFTER_ROUNDS` |
| Decliner cooldown | 3 min | `DECLINE_COOLDOWN_MIN` |
| GPS freshness for distance scoring | 120s | `GPS_STALE_SECONDS` |
| Sweeper cadence | 15s | `DISPATCH_SWEEP_SECONDS` |
| Kitchen prep estimate / on-time budget | 20 / 30 min | `PREP_MINUTES`, `ON_TIME_MINUTES` |

## 5. Honest limitations

- Proximity uses the last GPS fix; **no fix means no distance**, so the rider is
  scored on behaviour alone rather than being guessed at. The dispatcher UI says
  "no GPS" rather than inventing a position.
- No batching: one active delivery per rider, enforced by `active_assignment`.
  Batching (two nearby orders per trip) is a deliberate later optimisation; it
  needs route-cost modelling and a customer-facing detour limit.
- The sweeper is in-process. With multiple API processes each instance would
  sweep; before scaling out, move expiry to a single Celery beat job or add a
  DB lease so only one sweeper runs.
- Acceptance rate is a simple ratio; real platforms weight by recency and
  distance. The three constants above are the place to evolve that.
