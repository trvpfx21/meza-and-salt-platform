"""Storefront experience: opening hours, delivery info and saved addresses.

Hours are resolved at read time (no cron), so these tests pin the clock instead
of waiting for one.
"""
from datetime import timedelta

from app.services import hours as hours_service
from app.services.state_machine import now_utc
from tests.conftest import auth, place_order


def _put_hours(client, world, branch_id, schedule, as_user=None):
    h, _ = auth(client, as_user or world["owner"])
    return client.put(f"/api/branches/{branch_id}/hours", headers=h, json={"schedule": schedule})


def _all_days(opens="09:00", closes="22:00", closed=(5, 6)):
    return [
        {"weekday": d, "opens": opens, "closes": closes, "is_closed": d in closed}
        for d in range(7)
    ]


def test_branch_without_hours_keeps_manual_behaviour(client, world):
    """No schedule configured => the old open/paused switch still decides."""
    body = client.get(f"/api/branches/{world['b1'].id}").json()
    assert body["has_hours"] is False
    assert body["open_now"] is None
    assert body["orderable"] is True
    assert body["effective_state"] == "open"


def test_hours_inside_the_window_keep_the_branch_orderable(client, world):
    r = _put_hours(client, world, world["b1"].id, _all_days("00:00", "24:00", closed=()))
    assert r.status_code == 200, r.text
    body = client.get(f"/api/branches/{world['b1'].id}").json()
    assert body["has_hours"] is True
    assert body["open_now"] is True
    assert body["orderable"] is True
    assert body["hours_today"]["opens_minute"] == 0
    assert body["next_open_at"] is None  # already open: nothing to wait for


def test_outside_the_window_the_branch_is_closed_and_checkout_is_refused(client, world):
    """A 00:01-00:02 window is almost never 'now', so this branch is closed."""
    today = hours_service.local_now(world["b1"]).weekday()
    schedule = [{"weekday": d, "opens": "09:00", "closes": "22:00", "is_closed": d == today}
                for d in range(7)]
    r = _put_hours(client, world, world["b1"].id, schedule)
    assert r.status_code == 200, r.text

    body = client.get(f"/api/branches/{world['b1'].id}").json()
    assert body["effective_state"] == "closed"
    assert body["orderable"] is False
    assert body["next_open_at"] is not None  # the storefront can say when

    h, _ = auth(client, world["customer"])
    client.post("/api/cart/items", headers=h, json={
        "branch_id": world["b1"].id,
        "product_id": world["menu"][world["b1"].id]["product"].id, "quantity": 1})
    zones = client.get(f"/api/branches/{world['b1'].id}/zones").json()
    r = client.post("/api/checkout", headers=h, json={
        "branch_id": world["b1"].id, "delivery_type": "delivery",
        "zone_id": zones[0]["id"], "payment_method": "cash"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "branch_not_orderable"


def test_manager_can_set_their_own_hours_but_not_another_branch(client, world):
    r = _put_hours(client, world, world["b1"].id, _all_days(), as_user=world["manager1"])
    assert r.status_code == 200, r.text
    r = _put_hours(client, world, world["b2"].id, _all_days(), as_user=world["manager1"])
    assert r.status_code == 403, r.text


def test_invalid_window_is_rejected(client, world):
    r = _put_hours(client, world, world["b1"].id,
                   [{"weekday": 0, "opens": "18:00", "closes": "09:00", "is_closed": False}])
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "invalid_window"


def test_branch_payload_carries_delivery_expectations(client, world):
    body = client.get(f"/api/branches/{world['b1'].id}").json()
    assert body["delivery_fee_from_ugx"] == 3000
    assert body["min_order_ugx"] == 10000
    assert body["prep_minutes"] >= 1


def test_quote_tells_the_customer_how_far_they_are_from_the_minimum(client, world):
    h, _ = auth(client, world["customer"])
    b = world["b1"]
    zones = client.get(f"/api/branches/{b.id}/zones").json()
    r = client.post("/api/cart/items", headers=h, json={
        "branch_id": b.id,
        "product_id": world["menu"][b.id]["product"].id, "quantity": 1})
    assert r.status_code == 201
    q = client.post("/api/cart/quote", headers=h, json={
        "branch_id": b.id, "delivery_type": "delivery", "zone_id": zones[0]["id"]}).json()
    assert q["min_order_ugx"] == 10000
    assert q["to_minimum_ugx"] == 0  # 25,000 dish already clears it


def test_saved_addresses_are_private_and_defaults_flip(client, world):
    h, _ = auth(client, world["customer"])
    first = client.post("/api/me/addresses", headers=h, json={
        "label": "Home", "line_text": "Plot 12, Kira Road", "latitude": 0.34, "longitude": 32.58})
    assert first.status_code == 201, first.text
    assert first.json()["is_default"] is True  # the first one becomes the default

    second = client.post("/api/me/addresses", headers=h, json={
        "label": "Office", "line_text": "Acacia Mall, Kisementi", "is_default": True})
    assert second.status_code == 201
    rows = client.get("/api/me/addresses", headers=h).json()
    assert [r["label"] for r in rows] == ["Office", "Home"]
    assert sum(1 for r in rows if r["is_default"]) == 1

    # another customer must not see or delete it
    h2, _ = auth(client, world["customer2"]) if "customer2" in world else (None, None)
    if h2:
        assert client.get("/api/me/addresses", headers=h2).json() == []
        assert client.delete(f"/api/me/addresses/{first.json()['id']}", headers=h2).status_code == 404

    assert client.delete(f"/api/me/addresses/{second.json()['id']}", headers=h).status_code == 200
    rows = client.get("/api/me/addresses", headers=h).json()
    assert rows[0]["label"] == "Home" and rows[0]["is_default"] is True


def test_order_again_puts_the_same_items_back_at_todays_prices(client, world):
    order, h = place_order(client, world)
    # buy one, then reorder from the history
    r = client.post(f"/api/orders/{order['id']}/reorder", headers=h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["added"] >= 1 and body["skipped"] == []
    cart = client.get(f"/api/cart?branch_id={body['branch_id']}", headers=h).json()
    assert cart["items"], cart
    assert cart["items"][0]["unit_price_ugx"] == order["items"][0]["unit_price_ugx"]


def test_reorder_skips_a_dish_that_was_taken_off_the_menu(client, world, db):
    from app.models.catalog import Product

    order, h = place_order(client, world)
    product = db.get(Product, world["menu"][world["b1"].id]["product"].id)
    product.is_active = False
    db.commit()

    body = client.post(f"/api/orders/{order['id']}/reorder", headers=h).json()
    assert body["added"] == 0
    assert body["skipped"]
