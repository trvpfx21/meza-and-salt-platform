"""Per-branch availability with AUTOMATIC TIMED REACTIVATION (brief requirement)."""
from datetime import timedelta

from app.services.state_machine import now_utc
from tests.conftest import auth


def _set_avail(client, world, product_id, state, until=None, branch=None, headers=None,
               reason=None):
    b = branch or world["b1"]
    h = headers or auth(client, world["staff1"])[0]
    payload = {"state": state}
    if reason:
        payload["reason"] = reason
    if until:
        payload["available_until"] = until.isoformat()
    return client.post(f"/api/branches/{b.id}/products/{product_id}/availability",
                       headers=h, json=payload)


def test_staff_marks_unavailable_and_menu_reflects(client, world):
    pid = world["menu"][world["b1"].id]["product"].id
    r = _set_avail(client, world, pid, "unavailable", reason="sold out")
    assert r.status_code == 201, r.text
    assert r.json()["available_now"] is False

    menu = client.get(f"/api/branches/{world['b1'].id}/menu").json()
    prod = menu["categories"][0]["products"][0]
    assert prod["available"] is False

    # other branches unaffected (isolation of availability per branch)
    menu2 = client.get(f"/api/branches/{world['b2'].id}/menu").json()
    assert menu2["categories"][0]["products"][0]["available"] is True


def test_timed_unavailability_reactivates_at_exact_deadline(client, world):
    pid = world["menu"][world["b1"].id]["product"].id
    # 1) deadline in the future -> unavailable NOW
    future = now_utc() + timedelta(hours=2)
    r = _set_avail(client, world, pid, "unavailable", until=future)
    assert r.json()["available_now"] is False
    menu = client.get(f"/api/branches/{world['b1'].id}/menu").json()
    assert menu["categories"][0]["products"][0]["available"] is False

    # 2) deadline in the past -> AUTO-REACTIVATED without any staff action
    past = now_utc() - timedelta(seconds=1)
    r = _set_avail(client, world, pid, "unavailable", until=past)
    assert r.json()["available_now"] is True
    menu = client.get(f"/api/branches/{world['b1'].id}/menu").json()
    assert menu["categories"][0]["products"][0]["available"] is True

    # 3) no deadline -> stays off until staff re-enable
    r = _set_avail(client, world, pid, "unavailable")
    assert r.json()["available_now"] is False
    r = _set_avail(client, world, pid, "available")
    assert r.json()["available_now"] is True


def test_unavailable_product_cannot_be_added_to_cart(client, world):
    pid = world["menu"][world["b1"].id]["product"].id
    _set_avail(client, world, pid, "unavailable")
    h, _ = auth(client, world["customer"])
    r = client.post("/api/cart/items", headers=h, json={
        "branch_id": world["b1"].id, "product_id": pid, "quantity": 1})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "product_unavailable"


def test_customer_of_other_branch_cannot_set_availability(client, world):
    pid = world["menu"][world["b1"].id]["product"].id
    h, _ = auth(client, world["customer"])
    r = client.post(f"/api/branches/{world['b1'].id}/products/{pid}/availability",
                    headers=h, json={"state": "unavailable"})
    assert r.status_code == 403
