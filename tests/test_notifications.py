"""Notifications must reach the right people and only those people."""
from tests.conftest import auth, place_order


def _notifs(client, headers):
    r = client.get("/api/notifications", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_new_order_notifies_branch_staff_and_customer(client, world):
    order, customer_h = place_order(client, world)

    staff_h, _ = auth(client, world["staff1"])
    rows = _notifs(client, staff_h)
    assert any(n["title"] == f"New order {order['order_number']}" for n in rows)
    assert any(n["broadcast"] for n in rows)

    own = _notifs(client, customer_h)
    received = next(n for n in own if n["title"] == f"Order {order['order_number']} received")
    assert received["broadcast"] is False
    assert received["data"]["order_id"] == order["id"]


def test_branch_notifications_do_not_leak(client, world):
    order, _ = place_order(client, world)

    other_staff_h, _ = auth(client, world["staff2"])
    assert all(n["title"] != f"New order {order['order_number']}"
               for n in _notifs(client, other_staff_h))

    rider_h, _ = auth(client, world["rider1"])
    assert all(not n["broadcast"] for n in _notifs(client, rider_h))


def test_status_change_notifies_customer(client, world):
    order, customer_h = place_order(client, world)
    staff_h, _ = auth(client, world["staff1"])
    r = client.post(f"/api/orders/{order['id']}/transition", headers=staff_h,
                    json={"to_status": "accepted"})
    assert r.status_code == 200, r.text

    rows = _notifs(client, customer_h)
    accepted = next(n for n in rows if "Accepted" in n["title"])
    assert accepted["data"]["order_id"] == order["id"]
    assert accepted["read"] is False


def test_mark_read_and_read_all_are_per_person(client, world):
    order, customer_h = place_order(client, world)
    rows = _notifs(client, customer_h)
    mine = next(n for n in rows if not n["broadcast"])

    assert client.post(f"/api/notifications/{mine['id']}/read",
                       headers=customer_h).status_code == 200
    assert next(n for n in _notifs(client, customer_h) if n["id"] == mine["id"])["read"] is True

    assert client.post("/api/notifications/read-all", headers=customer_h).status_code == 200
    assert all(n["read"] for n in _notifs(client, customer_h) if not n["broadcast"])

    # the branch's shared row is still unread for the kitchen
    staff_h, _ = auth(client, world["staff1"])
    shared = next(n for n in _notifs(client, staff_h) if n["broadcast"])
    assert shared["read"] is False


def test_notifications_cannot_be_read_across_people(client, world):
    order, customer_h = place_order(client, world)
    customer_row = next(n for n in _notifs(client, customer_h) if not n["broadcast"])

    staff_h, _ = auth(client, world["staff1"])
    assert client.post(f"/api/notifications/{customer_row['id']}/read",
                       headers=staff_h).status_code == 404

    # the shared branch row is readable, but only "locally"
    branch_row = next(n for n in _notifs(client, staff_h) if n["broadcast"])
    r = client.post(f"/api/notifications/{branch_row['id']}/read", headers=staff_h)
    assert r.status_code == 200 and r.json().get("read_locally") is True
    assert next(n for n in _notifs(client, staff_h) if n["id"] == branch_row["id"])["read"] is False


def test_rider_gets_a_durable_offer_notification(client, world):
    order, _ = place_order(client, world)
    staff_h, _ = auth(client, world["staff1"])
    client.post(f"/api/orders/{order['id']}/transition", headers=staff_h,
                json={"to_status": "accepted"})

    rider_h, _ = auth(client, world["rider1"])
    offers = [n for n in _notifs(client, rider_h) if n["title"] == "New delivery offer"]
    assert offers, "an offer that only lives in a WebSocket frame is a missed delivery"
    assert offers[0]["data"]["order_id"] == order["id"]


def test_order_transition_lands_in_the_audit_log(client, world):
    order, _ = place_order(client, world)
    staff_h, _ = auth(client, world["staff1"])
    client.post(f"/api/orders/{order['id']}/transition", headers=staff_h,
                json={"to_status": "accepted"})

    owner_h, _ = auth(client, world["owner"])
    rows = client.get("/api/admin/audit", headers=owner_h).json()
    row = next(a for a in rows if a["action"] == "order.accepted")
    assert row["entity"] == "order" and row["entity_id"] == str(order["id"])
    assert row["actor_name"] == "Staff of B1"
    assert row["branch_id"] == world["b1"].id
    assert row["detail"]["to"] == "accepted"

    scoped = client.get(f"/api/admin/audit?branch_id={world['b2'].id}", headers=owner_h).json()
    assert all(a["branch_id"] == world["b2"].id for a in scoped)
    filtered = client.get("/api/admin/audit?action=order.", headers=owner_h).json()
    assert filtered and all(a["action"].startswith("order.") for a in filtered)


def test_audit_log_is_owner_only(client, world):
    for who in ("staff1", "manager1", "rider1"):
        h, _ = auth(client, world[who])
        assert client.get("/api/admin/audit", headers=h).status_code == 403


def test_offline_shell_is_served_at_the_root_scope(client):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["service-worker-allowed"] == "/"
    assert "ms-shell" in r.text
    assert "/api" in r.text  # the worker is explicit about never caching live data
