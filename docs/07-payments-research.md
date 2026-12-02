# 07 — Uganda Payments Research (Phase 7 input)

**Date:** 2 November 2026 · Sources fetched by research pass; **✅ = stated on a page fetched** · **⚠️ = inference/secondary** · **❌ = could not verify**. Design rules for `app/modules/payments` are at the end.

## 1. MTN Mobile Money — Open API (Uganda) ✅

- Portal: https://momodeveloper.mtn.com/ — free signup; products: **Request Payment (collections), Refund, Notify, Payment Status, Account Balance, Transfer (disbursements)**. Sandbox base: `sandbox.momodeveloper.mtn.com`. ✅
- MTN Uganda FAQ confirms: **RequestToPay**, **Transfer**, **Balance**, **GetTransactionStatus**, **ValidateAccountHolder**; sandbox available; go-live ~"10 days" after testing; portal free, transaction fees apply. ✅ Sources: https://www.mtn.co.ug/helppersonal/mtn-open-api/ , https://momodeveloper.mtn.com/
- **Sandbox credential flow** ✅ (tutorial matching the reference implementation): register → subscribe to Collections (get `Ocp-Apim-Subscription-Key`) → generate UUIDv4 and POST to the sandbox provisioning endpoint as `X-Reference-Id` with `{"providerCallbackHost": "<your domain>"}` → create API key → `POST /collection/token/` with Basic `base64(apiUser:apiKey)` + subscription key (token `expires_in: 3600`). Sources: https://mctaba.com/learn/uganda/mtn-momo-api-tutorial-beginners-uganda , https://cosarntechnologies.com/telecom-apis-work-in-uganda/
- **Collections** ✅: `POST /collection/v1_0/requesttopay` with `Authorization: Bearer`, **`X-Reference-Id` (our UUID per txn)**, `X-Target-Environment: sandbox`, subscription key; body: `amount` (string), `currency` `"UGX"`, `externalId`, `payer.partyIdType: "MSISDN"`, `payer.partyId` (`2567…`, no `+`), `payerMessage`, `payeeNote`. **HTTP 202 = accepted, NOT paid.** Status: `GET /collection/v1_0/requesttopay/{X-Reference-Id}` → `PENDING | SUCCESSFUL | FAILED`. ⚠️ secondary sources note the sandbox may accept EUR only — verify live.
- **Callbacks** ✅: MTN **PUTs** JSON to our callback URL (reference id, status, amount/currency, failure reason); URL must be on the registered `providerCallbackHost` and is passed per request in `X-Callback-Url`; wrong host ⇒ `500 INVALID_CALLBACK_URL_HOST`. **Callbacks are NOT signed.**
- **Refunds** ✅ via **Disbursement** product (`POST /disbursement/v1_0/refund`, `GET …/refund/{referenceId}`) — needs the disbursement subscription/API user, not collections. ⚠️ exact refund schema must be confirmed in portal docs (portal is JS-rendered; first-party page not fetchable).
- **Status check is the safety net:** `GET /collection/v1_0/requesttopay/{ref}` resolves ambiguous timeouts.

## 2. Airtel Money Uganda ⚠️/❌

- Public portal exists with **per-country app management including Uganda**: https://developers.airtel.africa/developer (✅ page states "select country — Uganda, Kenya"; catalogue is JS-rendered).
- API shape (OAuth2 client_credentials; collections request-to-pay; staging `openapiuat…` vs production `openapi.airtel.africa`; business failures returned as **HTTP 200 with `success:false`**; status codes `TS`/`TF`/`TIP`) — ⚠️ from secondary sources only: https://github.com/lepresk/momo-api , https://cosarntechnologies.com/telecom-apis-work-in-uganda/
- **❌ Exact Airtel Uganda endpoint paths, self-service sandbox availability and UG pricing NOT verified — do not hardcode paths from this report.** Many teams use an aggregator instead. **Decision required from owner: direct Airtel vs aggregator.**

## 3. Aggregators supporting UG mobile money ✅

| Provider | Evidence | Key facts |
|---|---|---|
| **Flutterwave** | ✅ https://developer.flutterwave.com/docs/uganda | `POST /v3/charges?type=mobile_money_uganda` with `network: MTN|AIRTEL`, UGX, redirect-auth; webhook `charge.completed`; test mode auto-authorizes. UG pricing: MoMo collections **3.0%**, payouts 1,000 UGX→1.2% tiers; refunds 1–7 days |
| **Pesapal** | ✅ https://www.pesapal.com/ug/business/online/api-plugins | UG mobile money + cards in one integration; **sandbox `demo.pesapal.com` with mobile-money test module**; credentials after business account; settlement ≤3 working days; current UG % not verified |
| Paystack UG MoMo | ❌ unverified (docs cover GH/KE MoMo) | confirm with sales before relying |
| DPO / Flexpay / Xpad / Yo! Payments / TandiPay | ❌ no first-party pages read | request rate cards |

## 4. Design rules (binding for our payment module)

1. **Store our `provider_ref` (UUID) before calling the provider**; retries reuse it — a new UUID is a *new* payment to MTN/Airtel. Deterministic UUIDv5(order ref) preferred.
2. **202/callback ≠ paid.** The callback is only a trigger: look up payment by reference, **re-query the provider status endpoint**, verify `amount/currency/externalId`, *then* set `SUCCESSFUL` and emit `order.payment_verified`. Client "payment succeeded" claims are ignored (spec rule).
3. Callbacks are **unsigned** → endpoint validates origin where possible, dedupes on `UNIQUE(provider, event_uid)`, and never fulfils from callback body alone.
4. **Polling sweep** for `PENDING` payments (callbacks can be late/never), with backoff; Airtel's HTTP-200-with-failure quirk handled by parsing body.
5. Immutable `payment_events` log for every request/response/callback; **nightly reconciliation** job diffing provider status vs internal state.
6. Refunds are a separate state machine; order cancellation never waits on them.
7. Cash modes (`COD`, `AT_RESTAURANT`) bypass providers but still flow through `payment_state` so reporting is uniform.
8. **No production-readiness claim** until real credentials + sandbox→production E2E pass (brief's rule).

## 5. Open items before M5 completes
- [ ] Owner: MTN portal account + Collections subscription keys (sandbox now, production later)
- [ ] Owner: Airtel direct vs aggregator decision (Flutterwave/Pesapal both verified as UG-capable)
- [ ] Confirm MTN refund schema + production `X-Target-Environment` value for Uganda in portal docs
- [ ] Confirm sandbox currency behaviour (UGX vs EUR) during first live sandbox test
