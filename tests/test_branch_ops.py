"""Branch operating states: pause/schedule/emergency, auto-reactivation,
and the golden rule — pausing NEVER cancels accepted orders."""
from datetime import timedelta

from app.models.orders import Order
from app.services.state_machine import now_utc
from tests.conftest import auth, place_order


def _set_state(client, world, branch_id, state, reason="test", expires_at=None, as_user=None):
    h, _ = auth(client, as_user or world["owner"])
    payload = {"state": state, "reason": reason}
    if expires_at:
        payload["expires_at"] = expires_at.isoformat()
    return client.post(f"/api/branches/{branch_id}/state", headers=h, json=payload)


def test_pause_blocks_new_checkout(client, world):
    r = _set_state(client, world, world["b1"].id, "paused", reason="power cut")
    assert r.status_code == 200, r.text
    h, _ = auth(client, world["customer"])
    client.post("/api/cart/items", headers=h, json={
        "branch_id": world["b1"].id,
        "product_id": world["menu"][world["b1"].id]["product"].id, "quantity": 1})
    zones = client.get(f"/api/branches/{world['b1'].id}/zones").json()
    r = client.post("/api/checkout", headers=h, json={
        "branch_id": world["b1"].id, "delivery_type": "delivery", "zone_id": zones[0]["id"],
        "payment_method": "mtn_momo"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "branch_not_orderable"


def test_pause_does_not_cancel_accepted_orders(client, world, db):
    """THE rule from the brief: pause must not cancel accepted orders."""
    order, h_cust = place_order(client, world)
    h_staff, _ = auth(client, world["staff1"])
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h_staff,
                    json={"to_status": "accepted"})
    assert r.status_code == 200, r.text

    r = _set_state(client, world, world["b1"].id, "paused", reason="brief requirement")
    assert r.status_code == 200

    row = db.get(Order, order["id"])
    db.refresh(row)
    assert row.status == "accepted", "PAUSE MUST NOT CANCEL AN ACCEPTED ORDER"

    # ...and the kitchen can still keep working the order while paused
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h_staff,
                    json={"to_status": "preparing"})
    assert r.status_code == 200, r.text


def test_scheduled_reopen_reactivates_automatically(client, world):
    past = now_utc() - timedelta(seconds=5)
    r = _set_state(client, world, world["b1"].id, "scheduled",
                   expires_at=past, as_user=world["owner"])
    assert r.status_code == 200
    body = r.json()
    assert body["operating_state"] == "scheduled"
    assert body["effective_state"] == "open"      # deadline passed => reactivated
    assert body["orderable"] is True


def test_future_schedule_still_closed(client, world):
    future = now_utc() + timedelta(hours=2)
    r = _set_state(client, world, world["b1"].id, "scheduled", expires_at=future)
    assert r.json()["effective_state"] == "scheduled"
    assert r.json()["orderable"] is False


def test_emergency_close_and_resume(client, world):
    assert _set_state(client, world, world["b1"].id, "emergency_closed",
                      reason="flood").json()["effective_state"] == "emergency_closed"
    assert _set_state(client, world, world["b1"].id, "open",
                      reason="cleared").json()["effective_state"] == "open"


def test_manager_cannot_change_other_branch_state(client, world):
    h, _ = auth(client, world["manager1"])  # manager of b1
    r = client.post(f"/api/branches/{world['b2'].id}/state", headers=h,
                    json={"state": "paused", "reason": "hostile"})
    assert r.status_code == 403
