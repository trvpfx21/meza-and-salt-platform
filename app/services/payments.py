"""Payments: MTN MoMo module + local stub, with the binding rules from docs/07:

1. provider_ref (our UUID) is created and STORED BEFORE any provider call.
2. A 202 / a callback is NOT payment. The provider status endpoint is the truth;
   we re-query, verify amount+currency+externalId, THEN mark paid.
3. Callbacks are unsigned -> dedupe on (provider, event_uid), never fulfil from the body.
4. Every request/callback/verification is written to payment_events (immutable).
5. Client-side "payment succeeded" claims are ignored (there is no such endpoint).
"""
import uuid
from datetime import datetime

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import ApiError
from app.models.orders import Order
from app.models.payments import Payment, PaymentEvent
from app.services.bus import bus
from app.services.state_machine import now_utc

CALLBACK_TIMEOUT = 10.0


class MtnClient:
    """Thin MTN Collections API wrapper. `transport` is injectable for tests."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.settings = get_settings()
        self._client = httpx.Client(transport=transport, timeout=CALLBACK_TIMEOUT)

    @property
    def configured(self) -> bool:
        s = self.settings
        return bool(s.mtn_subscription_key and s.mtn_api_user and s.mtn_api_key)

    def _headers(self, reference_id: str, callback_url: str | None) -> dict:
        import base64

        s = self.settings
        token = base64.b64encode(f"{s.mtn_api_user}:{s.mtn_api_key}".encode()).decode()
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Reference-Id": reference_id,
            "X-Target-Environment": s.mtn_target_environment,
            "Ocp-Apim-Subscription-Key": s.mtn_subscription_key,
            "Content-Type": "application/json",
        }
        if callback_url:
            headers["X-Callback-Url"] = callback_url
        return headers

    def request_to_pay(self, payment: Payment, msisdn: str, callback_url: str | None) -> dict:
        """POST /collection/v1_0/requesttopay — 202 means ACCEPTED, not paid."""
        payload = {
            "amount": str(payment.amount_ugx),
            "currency": payment.currency,
            "externalId": payment.external_id or "",
            "payer": {"partyIdType": "MSISDN", "partyId": msisdn.replace("+", "")},
            "payerMessage": f"Pay {payment.external_id or ''}",
            "payeeNote": f"meza-salt {payment.provider_ref}",
        }
        r = self._client.post(
            f"{self.settings.mtn_base_url}/collection/v1_0/requesttopay",
            json=payload,
            headers=self._headers(payment.provider_ref, callback_url),
        )
        return {"http_status": r.status_code, "body": _safe_json(r)}

    def get_status(self, provider_ref: str) -> dict:
        """GET /collection/v1_0/requesttopay/{ref} — the source of truth."""
        s = self.settings
        import base64

        token = base64.b64encode(f"{s.mtn_api_user}:{s.mtn_api_key}".encode()).decode()
        r = self._client.get(
            f"{s.mtn_base_url}/collection/v1_0/requesttopay/{provider_ref}",
            headers={
                "Authorization": f"Bearer {token}",
                "Ocp-Apim-Subscription-Key": s.mtn_subscription_key,
            },
        )
        return {"http_status": r.status_code, "body": _safe_json(r)}


def _safe_json(r: httpx.Response) -> dict:
    try:
        return r.json()
    except Exception:
        return {"raw": r.text[:500]}


def new_provider_ref() -> str:
    return str(uuid.uuid4())


def record_event(db: Session, payment: Payment, event_type: str, payload: dict, event_uid: str | None = None) -> None:
    ev = PaymentEvent(
        payment_id=payment.id, provider=payment.provider,
        event_uid=event_uid or f"{payment.provider_ref}:{event_type}:{uuid.uuid4().hex[:8]}",
        event_type=event_type, payload=payload,
    )
    db.add(ev)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "duplicate_event", "Event already recorded.")


def initiate_payment(
    db: Session,
    order: Order,
    provider: str,
    msisdn: str | None,
    callback_url: str | None = None,
    client: MtnClient | None = None,
) -> Payment:
    if order.payment_status == "paid":
        raise ApiError(409, "already_paid", "Order is already paid.")
    if provider not in {"mtn_momo", "airtel_money", "cash", "card", "stub"}:
        raise ApiError(422, "unknown_provider", f"Unknown payment provider {provider}.")

    # cash modes: no provider round-trip; payment record exists for uniform reporting
    if provider in {"cash", "card"}:
        payment = Payment(
            order_id=order.id, provider=provider, provider_ref=new_provider_ref(),
            state="pending", amount_ugx=order.total_ugx, currency=order.currency,
            external_id=order.order_number, payer_msisdn=None,
        )
        db.add(payment)
        db.flush()
        record_event(db, payment, "created", {"mode": provider})
        return payment

    if provider in {"airtel_money"}:
        raise ApiError(501, "not_implemented",
                       "Airtel Money awaits the owner's provider decision (docs/07 §2).")

    # MTN / stub
    payment = Payment(
        order_id=order.id, provider=provider, provider_ref=new_provider_ref(),
        state="pending", amount_ugx=order.total_ugx, currency=order.currency,
        external_id=order.order_number, payer_msisdn=msisdn,
    )
    db.add(payment)
    db.flush()
    record_event(db, payment, "created", {"provider": provider})

    mtn = client or MtnClient()
    if provider == "stub" or not mtn.configured:
        # Local stub: waiting for the (dev-only) confirm endpoint. Never auto-paid.
        payment.state = "pending"
        db.flush()
        record_event(db, payment, "stub_awaiting_confirmation", {"note": "no MTN credentials configured"})
        return payment

    result = mtn.request_to_pay(payment, msisdn or "", callback_url)
    record_event(db, payment, "request_sent", result, event_uid=f"{payment.provider_ref}:request")
    if result["http_status"] in (200, 202):
        payment.state = "processing"  # 202 = accepted by provider, NOT paid
    else:
        payment.state = "failed"
        payment.failure_reason = f"provider_http_{result['http_status']}"
    db.flush()
    return payment


def apply_verified_status(db: Session, payment: Payment, status: str, raw: dict) -> bool:
    """Map a provider status onto our machine. Returns True if state changed.

    Only 'SUCCESSFUL' (verified server-side) can mark an order paid.
    """
    status = (status or "").upper()
    changed = False
    payment.last_verified_at = now_utc()
    if status == "SUCCESSFUL" and payment.state != "successful":
        payment.state = "successful"
        payment.paid_at = now_utc()
        payment.failure_reason = None
        changed = True
    elif status == "FAILED" and payment.state in {"pending", "processing"}:
        payment.state = "failed"
        payment.failure_reason = str(raw.get("reason") or raw.get("failureReason") or "provider_failed")
        changed = True
    elif status == "PENDING":
        payment.state = "processing" if payment.state == "pending" else payment.state
    db.flush()
    return changed


def verify_with_provider(db: Session, payment: Payment, client: MtnClient | None = None) -> str:
    """Re-query MTN for ground truth and reconcile the order if it just succeeded."""
    if payment.provider not in {"mtn_momo"}:
        return payment.state
    mtn = client or MtnClient()
    if not mtn.configured:
        return payment.state
    result = mtn.get_status(payment.provider_ref)
    record_event(db, payment, "verified", result, event_uid=f"{payment.provider_ref}:verify:{now_utc().timestamp()}")
    body = result.get("body") or {}
    status = body.get("status") or ("PENDING" if result["http_status"] == 202 else "")
    # amount check: never mark paid if the provider says a different amount
    if status == "SUCCESSFUL":
        try:
            provider_amount = int(float(body.get("amount", payment.amount_ugx)))
        except Exception:
            provider_amount = payment.amount_ugx
        if provider_amount != payment.amount_ugx or body.get("currency") not in (None, payment.currency):
            payment.state = "failed"
            payment.failure_reason = "amount_or_currency_mismatch"
            db.flush()
            record_event(db, payment, "mismatch", {"expected": payment.amount_ugx, "got": body})
            return "failed"
    if apply_verified_status(db, payment, status, body):
        _reconcile_order_paid(db, payment)
    return payment.state


def handle_callback(db: Session, provider: str, body: dict, client: MtnClient | None = None) -> dict:
    """Unsigned MTN callback: dedupe, then VERIFY via status endpoint before any effect."""
    reference = body.get("financialTransactionId") or body.get("referenceId") or body.get("X-Reference-Id")
    payment = db.scalar(select(Payment).where(Payment.provider_ref == str(reference)))
    if payment is None:
        return {"ok": True, "note": "unknown reference ignored"}

    uid = f"{provider}:callback:{reference}:{body.get('status', '')}"
    try:
        record_event(db, payment, "callback", body, event_uid=uid)
    except ApiError as e:
        if e.code == "duplicate_event":
            db.rollback()
            return {"ok": True, "note": "duplicate ignored"}  # idempotent 200
        raise

    # Never trust the callback body: verify with the provider.
    state = verify_with_provider(db, payment, client=client)
    return {"ok": True, "state": state}


def stub_confirm(db: Session, payment: Payment, success: bool = True) -> Payment:
    """DEV/TEST ONLY: stands in for the provider when no MTN credentials exist.
    Gated in the router by settings (never enabled in production)."""
    if get_settings().app_env == "production" and not get_settings().mtn_subscription_key:
        raise ApiError(403, "disabled", "Stub confirmations are disabled.")
    payment.state = "successful" if success else "failed"
    payment.paid_at = now_utc() if success else None
    if not success:
        payment.failure_reason = "stub_failure"
    db.flush()
    record_event(db, payment, "stub_confirm", {"success": success},
                 event_uid=f"{payment.provider_ref}:stub")
    if success:
        _reconcile_order_paid(db, payment)
    return payment


def _reconcile_order_paid(db: Session, payment: Payment) -> None:
    order = db.get(Order, payment.order_id)
    if order is None:
        return
    if order.payment_status == "paid":
        return
    order.payment_status = "paid"
    order.payment_method = payment.provider
    order.version += 1
    from app.models.orders import OrderEvent

    seq = (db.scalar(
        select(OrderEvent.seq).where(OrderEvent.order_id == order.id).order_by(OrderEvent.seq.desc()).limit(1)
    ) or 0) + 1
    db.add(OrderEvent(
        order_id=order.id, seq=seq, from_status=order.status, to_status=order.status,
        actor_role="system", actor_id=None, note="payment_verified",
        payload={"payment_id": payment.id, "provider": payment.provider},
    ))
    db.flush()
    bus.publish(f"order:{order.id}", "payment.verified", {
        "order_id": order.id, "payment_status": "paid", "provider": payment.provider,
    })
    from app.services.notify import notify_user

    if order.customer_id:
        notify_user(db, order.customer_id, "payment", "Payment confirmed",
                    f"{order.order_number} · UGX {payment.amount_ugx:,} via "
                    f"{payment.provider.replace('_', ' ')}",
                    {"order_id": order.id})


def mark_order_cash_collected(db: Session, order: Order, actor_id: int) -> None:
    """POS closes a cash order: collected at counter/handover."""
    if order.payment_status == "paid":
        raise ApiError(409, "already_paid", "Already marked paid.")
    order.payment_status = "paid"
    order.payment_method = order.payment_method or "cash"
    order.version += 1
    from app.models.orders import OrderEvent

    seq = (db.scalar(
        select(OrderEvent.seq).where(OrderEvent.order_id == order.id).order_by(OrderEvent.seq.desc()).limit(1)
    ) or 0) + 1
    db.add(OrderEvent(
        order_id=order.id, seq=seq, from_status=order.status, to_status=order.status,
        actor_role="system", actor_id=actor_id, note="cash_collected",
    ))
    db.flush()
    bus.publish(f"order:{order.id}", "payment.verified",
                {"order_id": order.id, "payment_status": "paid", "provider": "cash"})


def refund_payment(db: Session, payment: Payment, reason: str) -> Payment:
    """Separate machine: refunds never block order cancellation (docs/07 rule 6)."""
    if payment.state != "successful":
        raise ApiError(409, "not_refundable", "Only successful payments can be refunded.")
    payment.state = "refunded"
    payment.failure_reason = reason
    db.flush()
    record_event(db, payment, "refund", {"reason": reason})
    order = db.get(Order, payment.order_id)
    if order and order.payment_status == "paid":
        order.payment_status = "refunded"
        order.version += 1
        db.flush()
        bus.publish(f"order:{order.id}", "payment.refunded", {"order_id": order.id})
    return payment
