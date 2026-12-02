# 10 — The rider app (what a rider sees, and how it behaves)

Status: implemented in `app/static/app.js` (`renderRider`, `openNavMode`, `renderEarnings`)
backed by `GET /api/rider/stats` and the existing dispatch endpoints.

## 1. One screen, three things

A rider opens the app and immediately sees:

1. **The online switch** — a pill pinned to the top of the map, not buried in a menu.
   Online starts live location and puts them in the dispatch pool; offline takes them out.
2. **Today at a glance** — deliveries, money earned today, and cash they are holding.
3. **The job** — either the active order (store leg + customer leg) or the offers waiting
   on them, or "You're free" with their last few deliveries.

Nothing on this screen is the customer's: the menu, cart and branch switcher are hidden for
riders, and `route()` bounces a rider away from `#/`, `#/orders`, `#/order`, `#/staff` and
`#/admin` even if they type the URL. The API enforces the same thing independently — a rider
token cannot read the kitchen board.

## 2. Offers

- The offer is not a list row: it **takes over the screen**, rings, and shows a 20-second
  countdown ring with exactly two actions.
- The card shows the order number, the drop-off address and **what the rider will earn**.
- The expiry comes from the server (`delivery_offers.expires_at`, 20s), and counts down.
  When it runs out the offer lapses and the order goes to the next free rider.
- **Accept** claims it and switches straight to navigation to the store.
- **Pass** returns the order to the pool immediately: the next ranked rider is offered it,
  new rounds keep opening every 45s, and the order is never cancelled. Declining is recorded
  against the rider's acceptance rate, which is what the ranking uses next time.
- A new offer arrives by websocket, with a two-tone chime that repeats every 1.7s while the
  offer is open, a vibration (where the browser allows it), and the takeover itself. The ring
  can be muted without losing the countdown. Audio is best-effort — browsers block sound until
  the first tap — but the takeover is the guarantee, not the sound.

## 3. Confirming pickup and drop-off

The rider is the person who actually takes the food and hands it over, so both moments are
explicit one-tap confirmations in the mission card **and** inside navigation mode:

| Moment | Button | What the server does |
|---|---|---|
| Food is ready at the store | **Confirm pickup** (enabled only once the kitchen marks it ready) | Requires the pickup code the rider already holds (`pickup_otp`), moves the order to `out_for_delivery`, timestamps `picked_up_at`, and switches navigation to the customer |
| At the customer | **Confirm drop-off** | Marks the order delivered, records `delivered_at`, counts the delivery for the rider's stats/earnings, and books COD cash into the rider's wallet |

**Drop-off without the customer's code.** The customer's 6-digit code is the primary proof.
If the customer cannot provide it, the rider records a short reason instead and the delivery
still completes — a silent "delivered" is refused (`403 code_or_reason_required`). The reason
is written into the order's event history as
`rider_confirmed_without_code: <reason>`, so the branch can see exactly which deliveries were
confirmed without a code and why. Cash-on-delivery is collected either way.

## 3. Navigation

Pressing **Navigate** opens a full-screen map with the route drawn and the turn instructions
from OSRM.

- **Target follows the order**: while the kitchen is cooking it routes to the store; after
  pickup it routes to the customer. The button on the sheet does the right thing at the right
  time ("I'm at the store — collect" is disabled until the kitchen marks it ready, because the
  server rejects an early pickup).
- **It re-routes as the rider moves.** The route is recalculated when the position changes by
  more than 60 m, so the line, the distance, the ETA and the next manoeuvre all follow the
  rider rather than staying pinned to the original plan. Only the next manoeuvre is shown
  ("Turn left onto Mawanda Road · 620 m"), which is what a rider can act on.
- **The map is fenced to Kampala.** Every map in the app is bounded to roughly
  0.185–0.495 N, 32.35–32.80 E with a minimum zoom, so nobody pans to another continent.
  Extending to another city means widening `KAMPALA_BOUNDS` — a one-line change.
- **Simulate ride** exists because a desktop has no GPS: it walks the marker along the road
  and sends each fix as `source="simulated"`, which the customer's tracker labels as
  simulated. It is a demo aid, never presented as live.

## 4. Live location

- Going online starts `navigator.geolocation.watchPosition` and every fix is posted to
  `/api/rider/location`, so the customer page and the branch dashboard see the same movement.
- Each fix stores its `source`. The customer sees "Demo is assigned but has not sent a GPS fix
  yet" until one arrives, and any simulated fix is labelled.
- Browser GPS needs HTTPS (or `localhost`). Over plain HTTP on a LAN IP the browser refuses,
  and the console says so instead of pretending.

## 5. Earnings

`GET /api/rider/stats` returns the rider's own numbers, derived only from deliveries actually
assigned to them and marked delivered:

| Field | Meaning |
|---|---|
| `deliveries_today / _week / _total` | completed deliveries, Kampala (EAT) calendar day / week |
| `earnings_today / _week / _total_ugx` | pay for those deliveries |
| `cash_on_hand_ugx` | COD money collected and not yet handed to the branch |
| `acceptance_rate`, `offers_received/accepted/declined` | behaviour, same numbers management sees |
| `on_time_rate` | delivered within `ON_TIME_MINUTES` of the order being ready |
| `score`, `rank`, `fleet_size` | the rider's standing in their own branch's fleet |
| `history` | last 30 completed deliveries: order, address, pay, distance, when |
| `pay_rule` | the share and floor currently in force, so the app can state it |

**Pay rule.** A delivery pays `max(RIDER_PAY_MIN_UGX, delivery_fee × RIDER_PAY_SHARE)` —
defaults `2,500` and `75%`, in `app/config.py`. It is a business default chosen for a
Kampala boda fleet, not a contract; change the two settings and the UI follows, since it
reads `pay_rule` from the API.

The earnings tab shows today / this week / all time, the standing, acceptance, on-time, the
cash the rider is holding, and every completed delivery with its timestamp and pay.

## 6. Owner: dropping a pin for a new branch

The branch form no longer asks for typed coordinates. The owner drags a pin (or taps the map);
the pin fills the hidden latitude/longitude fields and reverse-geocodes an address suggestion
they can overwrite. That location is what dispatch measures rider distance from and what
`GET /api/nearest-branch` matches customers against.

## 7. The branch's live fleet

`GET /api/branches/{id}/fleet-map` returns, for the branch dashboard: the branch pin, each
rider's newest fix (with `source`, age and staleness), whether they are on a delivery, and every
drop still in flight. The kitchen board draws it on a map and moves the rider markers on
`rider.location` events, so a dispatcher sees the fleet move without refreshing.

## 8. Limits

- OSRM and Nominatim are the free public demo servers; they are rate-limited and not an SLA.
  Self-host OSRM or move to a paid router before launch.
- No offline map packs, so a rider underground loses the map (the legs and codes still work).
- No turn-by-turn voice guidance; text + arrow only, which suits a mounted phone but is not
  Google Maps.
- The Kampala fence is a product decision, not a technical limit — widen it deliberately.
