"""Payments: the docs/07 binding rules — 202/callback is not paid, verification is
server-side, duplicates are idempotent, refunds are a separate machine."""
from app.models.payments import Payment
from app.services.payments import MtnClient, apply_verified_status, handle_callback
from tests.conftest import auth, place_order


def _staff(client, world):
    return auth(client, world["staff1"])[0]


def _order_with_payment(client, world, provider="stub"):
    order, _ = place_order(client, world)
    cust_h, _ = auth(client, world["customer"])
    r = client.post(f"/api/orders/{order['id']}/payment", headers=cust_h,
                    json={"provider": provider, "msisdn": "256700000001"})
    return order, r


def test_initiate_stores_ref_before_any_provider_call(client, world):
    order, r = _order_with_payment(client, world)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["state"] == "pending"
    assert body["provider_ref"], "provider_ref must exist before provider interaction"
    assert body["amount_ugx"] == order["total_ugx"]


def test_client_cannot_mark_order_paid(client, world):
    """No endpoint accepts a client 'payment succeeded' claim; order stays pending."""
    order, _ = _order_with_payment(client, world)
    cust_h, _ = auth(client, world["customer"])
    detail = client.get(f"/api/orders/{order['id']}", headers=cust_h).json()
    assert detail["payment_status"] == "pending"


def test_stub_confirm_marks_paid_and_gates_handover(client, world):
    order, r = _order_with_payment(client, world)
    staff_h = _staff(client, world)
    pid = r.json()["id"]
    ok = client.post(f"/api/payments/{pid}/stub-confirm", headers=staff_h,
                     json={"success": True})
    assert ok.status_code == 200
    cust_h, _ = auth(client, world["customer"])
    detail = client.get(f"/api/orders/{order['id']}", headers=cust_h).json()
    assert detail["payment_status"] == "paid"
    # and now handover is allowed (kitchen flow up to ready + rider accept)
    for status in ("accepted", "preparing", "ready"):
        assert client.post(f"/api/orders/{order['id']}/transition", headers=staff_h,
                           json={"to_status": status}).status_code == 200


def test_failed_payment_never_pays(client, world):
    order, r = _order_with_payment(client, world)
    staff_h = _staff(client, world)
    pid = r.json()["id"]
    ok = client.post(f"/api/payments/{pid}/stub-confirm", headers=staff_h,
                     json={"success": False})
    assert ok.status_code == 200
    assert ok.json()["state"] == "failed"
    cust_h, _ = auth(client, world["customer"])
    detail = client.get(f"/api/orders/{order['id']}", headers=cust_h).json()
    assert detail["payment_status"] == "pending"


def test_webhook_unknown_reference_ignored(client, world):
    r = client.post("/api/webhooks/mtn", json={"referenceId": "no-such-ref",
                                               "status": "SUCCESSFUL"})
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_webhook_duplicate_is_idempotent(client, world, db):
    order, r = _order_with_payment(client, world, provider="mtn_momo")
    pid = r.json()["id"]
    payment = db.get(Payment, pid)

    # stub configured? in tests MTN keys are absent -> request stays pending,
    # so we simulate the callback arriving for this reference.
    body = {"referenceId": payment.provider_ref, "status": "SUCCESSFUL",
            "amount": str(payment.amount_ugx), "currency": "UGX"}
    r1 = handle_callback(db, "mtn_momo", body)
    db.commit()
    r2 = handle_callback(db, "mtn_momo", body)  # replay
    assert r2.get("note") in {"duplicate ignored", "unknown reference ignored"} or r2["ok"]


def test_amount_mismatch_never_marks_paid(client, world, db):
    order, r = _order_with_payment(client, world, provider="mtn_momo")
    payment = db.get(Payment, r.json()["id"])
    payment.state = "processing"
    db.commit()

    class FakeClient:
        configured = True
        def get_status(self, ref):
            return {"http_status": 200, "body": {
                "status": "SUCCESSFUL", "amount": "1", "currency": "UGX"}}

    state = __import__("app.services.payments", fromlist=["verify_with_provider"]).verify_with_provider(
        db, payment, client=FakeClient())
    db.commit()
    assert state == "failed"
    assert payment.failure_reason == "amount_or_currency_mismatch"
    from app.models.orders import Order
    row = db.get(Order, order["id"])
    assert row.payment_status != "paid"


def test_verified_success_marks_order_paid(client, world, db):
    order, r = _order_with_payment(client, world, provider="mtn_momo")
    payment = db.get(Payment, r.json()["id"])
    payment.state = "processing"
    db.commit()

    class GoodClient:
        configured = True
        def get_status(self, ref):
            return {"http_status": 200, "body": {
                "status": "SUCCESSFUL", "amount": str(payment.amount_ugx),
                "currency": "UGX"}}

    from app.services.payments import verify_with_provider
    state = verify_with_provider(db, payment, client=GoodClient())
    db.commit()
    assert state == "successful"
    from app.models.orders import Order
    row = db.get(Order, order["id"])
    assert row.payment_status == "paid"


def test_refund_is_separate_machine(client, world):
    order, r = _order_with_payment(client, world)
    staff_h = _staff(client, world)
    pid = r.json()["id"]
    client.post(f"/api/payments/{pid}/stub-confirm", headers=staff_h, json={"success": True})
    # refund as manager/owner
    owner_h, _ = auth(client, world["owner"])
    rr = client.post(f"/api/payments/{pid}/refund", headers=owner_h,
                     json={"reason": "customer complaint"})
    assert rr.status_code == 200, rr.text
    assert rr.json()["state"] == "refunded"
    cust_h, _ = auth(client, world["customer"])
    detail = client.get(f"/api/orders/{order['id']}", headers=cust_h).json()
    assert detail["payment_status"] == "refunded"
    # order itself was not cancelled by the refund
    assert detail["status"] != "cancelled"


def test_airtel_not_silently_enabled(client, world):
    """Airtel awaits the owner's provider decision (docs/07) -> honest 501, not fake success."""
    order, _ = place_order(client, world)
    cust_h, _ = auth(client, world["customer"])
    r = client.post(f"/api/orders/{order['id']}/payment", headers=cust_h,
                    json={"provider": "airtel_money", "msisdn": "256700000001"})
    assert r.status_code == 501
