# 01 — Reference Application Investigation Reports

**Date:** 2 November 2026 · **Phase:** 1 (Reverse engineering & research)
**Evidence classes:** **[D]** directly documented (official page/listing states it) · **[E]** supported by inspected source code · **[I]** inferred from behaviour, not confirmed · **[U]** unverifiable with available material.

## 0. Method and honest limitations

| Technique | Applied? | Notes |
|---|---|---|
| Web/official documentation research | Yes | KFC store listings & vendor site, Glovo Partner/Outlet API docs, Delivery Hero on-demand rider docs, MTN/Airtel docs |
| Source-code repository inspection | Yes | Yummix cloned to `references/Yummix/` and read directly (models, services, controllers) |
| Existing Meza & Salt source inspection | Yes | Separate report: `02-code-mining-and-bug-analysis.md` |
| APK inspection / JADX / manifest analysis | **No** | **No reference APKs were supplied.** No KFC or Glovo APK exists in this workspace or the old repo (only screenshots and built web assets). Findings about those apps come from store listings, official docs and press — not decompilation. |
| Network traffic capture | **No** | No runnable, authenticated KFC/Glovo test environments were available; none was attempted. |
| Auth bypass / access-control probing | **No** | Out of scope and prohibited by the brief. |

Nothing below is presented as observed internal implementation unless marked **[E]** with a file path.

---

## 1. KFC — "KFC Delivery – Africa" (Uganda) investigation

### 1.1 Who actually builds it (most important finding) **[D]**
- Publisher on both stores: **OmniOrder Africa Ltd** (Mauritius), which ships KFC apps for Uganda, Kenya, Rwanda, Ghana, Lesotho, Botswana, Mauritius, Namibia.
  - Sources: [Play Store – KFC Uganda](https://play.google.com/store/apps/details?id=com.kfc.uganda&hl=en_US), [App Store – KFC Uganda](https://apps.apple.com/ug/app/kfc-uganda/id6478450315).
- OmniOrder is a white-label QSR platform vendor; its site lists React Native, Flutter, Node.js, TypeScript, AWS, "Aggregator Middleware", "Logistics Sync" — **[D for claims, I that all apply to Uganda]**: [omniorder.io](https://www.omniorder.io/). Independent press confirms KFC did not build the app itself: [tech-ish.com](https://tech-ish.com/2026/10/12/kfcs-kentucky-town-comes-to-kenya-on-20th-october/).
- **Native vs cross-platform: [U]** — the vendor lists both RN and Flutter; no APK was available to verify. Do not assert a framework.
- **No public API/partner docs exist** for this platform **[D — verified absence]**.

### 1.2 Customer journey (from app release notes — the best public spec) **[D]**
1. **Auth:** passwordless OTP — "choose WhatsApp or SMS for your code"; "stay signed in — a weak signal no longer signs you out". **[E]** passwordless design.
2. **Order mode:** home selector Delivery / Pickup / Drive-Thru / In store; "your choice only changes when you confirm it".
3. **Branch resolution:** *derived from address* — "we remember where you're delivering to and pick the right store automatically"; welcome-back screen offers saved address and picks a restaurant that can deliver to it. Not a free branch picker.
4. **Menu:** sections ordered "the way the kitchen intended"; menu cached per restaurant with background price refresh; typo-forgiving search; Deals page.
5. **Customisation:** every customisation visible per cart line; cart keeps the chosen size; server-priced modifiers.
6. **Cart follows the address:** changing delivery address **re-prices, re-validates availability, re-checks delivery zone** and tells the customer what changed. (This is the behaviour our cart must implement.)
7. **Delivery fee:** exact zone/address-based fee in cart, updates instantly on address change; promo-reduced fees shown struck through.
8. **Checkout:** address-confirmation gate before payment; colour-coded warning when the device pin is far from the address; estate/floor delivery instructions.
9. **Payments:** card or Mobile Money, saved cards, explicit **"payment still processing" state with retry and cart protection**; **no cash** in Uganda **[E — user reviews demand cash and none exists]**.
10. **Tracking:** stages Accepted → Picked up → On the way → Delivered with times, concurrent orders, live badge, lock-screen Live Activity, **catch-up after reconnect**.
11. **Rider identity:** rider name shown once heading to store/after pickup **[D]**; phone/plate/map **[U]**.
12. **Ratings & history:** star rating + comment + tags (food, packaging, delivery time); history with order type/location/number. Support contact from the tracking screen.
13. **Loyalty: nothing documented for Uganda** **[D — absence]**.

### 1.3 Failure modes seen in real store reviews **[D]**
Payment deducted without an order being created; items "didn't exist" after payment; fee charged for an out-of-zone address; refund limbo (2–3 days, rider demanding extra cash).
→ Engineering requirements: **idempotent payment→order reconciliation, zone validation before charging, explicit refund state machine.**

### 1.4 Operations side **[U]/[I]**
No public branch-level operational docs for Uganda. Inferred: dispatch layer with rider states exists; client controls menu section order and per-store availability. (US/Europe KFC operational tooling found in research belongs to **different codebases** — not usable as evidence for the Uganda app.)

---

## 2. Glovo — delivery ecosystem investigation

### 2.1 Order flow and status ownership **[D]**
Source: [Glovo Partner API integration guide](https://qcommerce-integrations.glovoapp.com/this-is-api-detail-page/) and [HubRise lifecycle docs](https://www.hubrise.com/apps/glovo/receive-orders).
- Order is pushed to the merchant via **webhook**; merchant replies `ACCEPTED` when prep starts, may send item modifications, then `READY_FOR_PICKUP`.
- **Ownership:** merchant drives ACCEPTED / modifications / READY_FOR_PICKUP; Glovo platform drives accept-timing, dispatch, out-for-delivery, pickup confirmation, cancellations.
- **Prep-time gates dispatch:** transmission to the store is timed so the courier arrives when food is ready; prep time can only change **before** acceptance (`confirmed_time`).
- Downstream lifecycle exposed to POS bridges: `Accepted → Ready_for_pickup → Out_for_delivery → Picked_up_by_customer`.

### 2.2 Merchant operational controls **[D]**
- Android order-taking app **"GoDroid"** on Sunmi devices; separate "Glovo Partners: Orders" app. Source: [sell.glovoapp.com Uganda](https://sell.glovoapp.com/ug/en/resource/tutorials-and-tips/category/godroid).
- Menu availability at API level: product `active` flag, quantity with **sales buffer**, warning that a menu upload resets all products available. Source: [Glovo API specs](https://qcommerce.developer.glovoapp.com/api-specifications).
- Store-level order gating: `order_acceptance` = `normal | busy | paused` — **exactly the pause/resume model our spec requires**. Sources: [HubRise](https://www.hubrise.com/apps/glovo/receive-orders), [Outlet management API](https://qcommerce.developer.glovoapp.com/en/documentation/outlet-management-api-how-to-integrate).
- Manager/vendor portal is the merchant back office; Partner Terms document late-prep penalties and partner-caused cancellation penalties ([terms](https://glovoapp.com/docs/en/legal/terms-partners/)).

### 2.3 Rider & dispatch **[D] for shape, [U] for internals**
- Rider-hub pages block extraction (403): online/offline, offer windows, auto-assignment, redispatch timing are **not publicly documented — marked unverifiable**.
- The **On Demand Rider API** (Delivery Hero's shared courier API, live for Glovo in Uganda/Kenya/Nigeria) documents the dispatch shape **[D]**: orders per **outlet with lat/lng**, fee-estimate and time-estimate endpoints, **rider position per order**, proof of pickup / delivery / return, callbacks for **order status and courier location**. Source: [on-demand-rider-docs.deliveryhero.io](https://on-demand-rider-docs.deliveryhero.io/).
- The ODR API is also the **4th delivery model**: merchant's own website/app requests a Glovo courier (on-demand logistics) — directly relevant to our "external delivery partner" adapter.

### 2.4 Delivery models **[D]**
Three service types in order payloads: Glovo-courier delivery, merchant self-delivery, customer collection ([HubRise](https://www.hubrise.com/apps/glovo/receive-orders)); Partner Terms split Marketplace Services vs Mandatary Intermediation Services ([terms](https://glovoapp.com/docs/en/legal/terms-partners/)); ODR API covers own-channel logistics ([docs](https://on-demand-rider-docs.deliveryhero.io/)).
- **Delivery fees: not publicly documented** — any per-km formula would be invention **[U]**.

### 2.5 Public APIs available for study **[D]**
Partner API v2 (OAuth2 client-credentials, sandbox at `sandbox.partner.deliveryhero.io`), legacy order webhooks, Outlet API, ODR rider API. Sources: [API specifications](https://qcommerce.developer.glovoapp.com/api-specifications), [outlet docs](https://qcommerce.developer.glovoapp.com/en/documentation/outlet-management-api-how-to-integrate).

---

## 3. Yummix — open-source code investigation (source inspected locally)

Repo: `references/Yummix/` (clone of [github.com/Soumitra-Sahoo/Yummix](https://github.com/Soumitra-Sahoo/Yummix), MIT). Stack: React 18 ×4 apps, Node/Express on Vercel serverless, MongoDB/Mongoose, Upstash Redis, Stripe, Vercel Cron.

### 3.1 Structure **[E]**
`frontend` (customer) · `admin` (restaurant) · `rider` · `super-admin` · `backend` (config/controllers/middleware/models/routes/services/utils/scripts). One shared backend for five apps — the exact topology we want (with different languages).

### 3.2 Patterns verified in source **[E]**
| Pattern | File | What it actually does |
|---|---|---|
| 11-state order enum with refund fields **decoupled** from order status | `backend/models/orderModel.js` | `status`, `refunded/refundFailed/refundRetryCount/lastRefundError/refundNeedsManualReview`, `cancelledBy` actor all live on the order |
| Status ownership enforced per actor | `backend/controllers/orderController.js:315` | `RESTAURANT_TRANSITIONS` map: `"Order Placed"→[Confirmed,Rejected]`, `"Confirmed"→[Preparing,Rejected]`, `"Preparing Food"→[Ready]`; handler re-reads order **scoped to `restaurantId`** and rejects illegal transitions |
| Cancellation window | same file | `CANCELLABLE_STATUSES = [Order Placed, Confirmed, Preparing Food]` — customer cancel disabled after |
| Nearest-rider dispatch with retry | `backend/services/riderAssignmentService.js` | Haversine sort over online/approved riders, **excludes riders who previously rejected/timed out**, 60 s offer timeout, `MAX_ASSIGNMENT_RETRIES = 5` → auto-cancel + refund; cron sweeps (`processExpiredAssignments`, `processQueuedOrders`) instead of in-process timers |
| Admin creation off the HTTP surface | `backend/scripts/createAdmin.js` | super-admins only via CLI |

### 3.3 Weaknesses visible in the same source **[E]**
1. **No transaction** around the multi-step assignment write (assignment row → rider busy → order status) — race window under concurrency.
2. `findNearestRider` loads **all riders into memory** every attempt — no geo index, no bounding box.
3. Errors in dispatch are `console.error`/`console.log` only — silent failure, no durable error state.
4. Order `riderId` is written **before** the rider accepts; acceptance never touches order status (works only because a timeout sweep repairs it).
5. Transition check is **read-modify-write without a version guard** — two concurrent writers can lose an update.
6. Customer-side and rider-side truth rely on **polling** (offers 8 s, GPS 30 s); Socket.IO and FCM are listed as future work.
7. **Stripe + MongoDB + rupee pricing + multi-restaurant marketplace** — wrong payments, wrong database, wrong business model for MEZA & SALT.

### 3.4 Verdict
**Use as a design-pattern source, not as an architecture.** Port to Python: status-ownership tables, decoupled refund state machine, offer-timeout + retry dispatch, CLI-only bootstrap admin, cache-fail-open-to-DB. Replace: MongoDB→PostgreSQL, Stripe→MTN/Airtel modules, polling→WebSockets with replay, serverless cron→Celery beat, add transactions + optimistic versioning everywhere.

---

## 4. Source index
KFC: [Play Store](https://play.google.com/store/apps/details?id=com.kfc.uganda&hl=en_US) · [App Store](https://apps.apple.com/ug/app/kfc-uganda/id6478450315) · [omniorder.io](https://www.omniorder.io/) · [tech-ish.com](https://tech-ish.com/2026/10/12/kfcs-kentucky-town-comes-to-kenya-on-20th-october/)
Glovo: [Partner API guide](https://qcommerce-integrations.glovoapp.com/this-is-api-detail-page/) · [API specs](https://qcommerce.developer.glovoapp.com/api-specifications) · [Outlet API](https://qcommerce.developer.glovoapp.com/en/documentation/outlet-management-api-how-to-integrate) · [On Demand Rider API](https://on-demand-rider-docs.deliveryhero.io/) · [HubRise](https://www.hubrise.com/apps/glovo/receive-orders) · [Partner terms](https://glovoapp.com/docs/en/legal/terms-partners/) · [sell.glovoapp.com UG](https://sell.glovoapp.com/ug/en/resource/tutorials-and-tips/category/godroid)
Yummix: [repository](https://github.com/Soumitra-Sahoo/Yummix) + local clone `references/Yummix/` (files cited above)
Payments (separate study): `docs/07-payments-research.md` (MTN MoMo Open API, Airtel, aggregators)
