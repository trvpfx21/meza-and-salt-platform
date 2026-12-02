from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.utils import iso_utc
from app.errors import ApiError
from app.models.auth import User
from app.models.orders import Order
from app.models.payments import Payment
from app.routers.orders import load_order_scoped
from app.security import Role, get_current_user, require_roles
from app.services import payments as svc

router = APIRouter(prefix="/api", tags=["payments"])


class InitiateIn(BaseModel):
    provider: str = Field(default="mtn_momo", pattern="^(mtn_momo|airtel_money|cash|card|stub)$")
    msisdn: str | None = Field(default=None, max_length=32)  # 2567XXXXXXXX


class StubConfirmIn(BaseModel):
    success: bool = True


class RefundIn(BaseModel):
    reason: str = Field(min_length=3, max_length=255)


@router.post("/orders/{order_id}/payment", status_code=201)
def initiate(order_id: int, payload: InitiateIn, db: Session = Depends(get_db),
             user=Depends(get_current_user)):
    order = load_order_scoped(db, order_id, user)
    if order.status in {"cancelled", "rejected"}:
        raise ApiError(409, "order_closed", "Cannot pay a closed order.")
    callback = f"{get_settings().mtn_callback_host}/api/webhooks/mtn" or None
    payment = svc.initiate_payment(db, order, payload.provider, payload.msisdn,
                                   callback_url=callback or None)
    db.commit()
    db.refresh(payment)
    return _payment_out(db, payment)


@router.get("/payments/{payment_id}")
def get_payment(payment_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    payment = db.get(Payment, payment_id)
    if payment is None:
        raise ApiError(404, "not_found", "Payment not found.")
    order = db.get(Order, payment.order_id)
    load_order_scoped(db, payment.order_id, user)  # scope check via the order
    return _payment_out(db, payment)


@router.post("/payments/{payment_id}/verify")
def verify(payment_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Server-side re-query of the provider. Client claims never exist here (docs/07)."""
    payment = db.get(Payment, payment_id)
    if payment is None:
        raise ApiError(404, "not_found", "Payment not found.")
    load_order_scoped(db, order_id_of(payment), user)
    state = svc.verify_with_provider(db, payment)
    db.commit()
    return {"payment_id": payment.id, "state": state}


@router.post("/webhooks/mtn")
async def mtn_webhook(request: Request, db: Session = Depends(get_db)):
    """Unsigned MTN callback: dedupe + verify against the status endpoint before effect.

    Always answers 200 for known-idempotent cases so the provider stops retrying,
    but never marks an order paid from the body alone."""
    try:
        body = await request.json()
    except Exception:
        raise ApiError(400, "bad_body", "Invalid JSON body.")
    return svc.handle_callback(db, "mtn_momo", body)


@router.post("/payments/{payment_id}/stub-confirm")
def stub_confirm(payment_id: int, payload: StubConfirmIn, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.OWNER, Role.BRANCH_STAFF, Role.BRANCH_MANAGER))):
    """DEV/TEST ONLY stand-in for the provider when no MTN credentials are configured.
    Gated to non-production by the service (and unavailable when keys are set)."""
    if get_settings().mtn_subscription_key:
        raise ApiError(409, "credentials_configured",
                       "MTN credentials are set; use the real provider flow.")
    payment = db.get(Payment, payment_id)
    if payment is None:
        raise ApiError(404, "not_found", "Payment not found.")
    order = db.get(Order, payment.order_id)
    load_order_scoped(db, payment.order_id, user)
    svc.stub_confirm(db, payment, success=payload.success)
    db.commit()
    return _payment_out(db, payment)


@router.post("/payments/{payment_id}/refund")
def refund(payment_id: int, payload: RefundIn, db: Session = Depends(get_db),
           user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    payment = db.get(Payment, payment_id)
    if payment is None:
        raise ApiError(404, "not_found", "Payment not found.")
    load_order_scoped(db, payment.order_id, user)
    svc.refund_payment(db, payment, payload.reason)
    db.commit()
    return _payment_out(db, payment)


def order_id_of(payment: Payment) -> int:
    return payment.order_id


def _payment_out(db: Session, p: Payment) -> dict:
    return {
        "id": p.id, "order_id": p.order_id, "provider": p.provider,
        "provider_ref": p.provider_ref, "state": p.state,
        "amount_ugx": p.amount_ugx, "currency": p.currency,
        "failure_reason": p.failure_reason,
        "paid_at": iso_utc(p.paid_at),
        "note": ("A 202/callback is not payment — state changes only after "
                 "server-side verification against the provider."),
    }
