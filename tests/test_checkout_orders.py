"""Cart -> quote -> checkout: server-side pricing, tamper-proofing, idempotency,
and the order transition matrix (single-owner-per-transition)."""
from tests.conftest import auth, place_order


# --- pricing ------------------------------------------------------------------
def test_totals_are_server_side(client, world):
    h, _ = auth(client, world["customer"])
    b = world["b1"]
    pid = world["menu"][b.id]["product"].id
    opt = world["menu"][b.id]["options"][0].id  # +3000
    assert client.post("/api/cart/items", headers=h, json={
        "branch_id": b.id, "product_id": pid, "quantity": 2, "option_ids": [opt]}).status_code == 201
    zones = client.get(f"/api/branches/{b.id}/zones").json()

    # quote: 25000+3000 = 28000 each => 56000 + 3000 fee
    r = client.post("/api/cart/quote", headers=h, json={
        "branch_id": b.id, "delivery_type": "delivery", "zone_id": zones[0]["id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["subtotal_ugx"] == 56000
    assert body["delivery_fee_ugx"] == 3000
    assert body["total_ugx"] == 59000


def test_checkout_ignores_client_supplied_amounts(client, world):
    """The client cannot set prices/totals: checkout recomputes from the DB."""
    h, _ = auth(client, world["customer"])
    b = world["b1"]
    zones = client.get(f"/api/branches/{b.id}/zones").json()
    client.post("/api/cart/items", headers=h, json={
        "branch_id": b.id, "product_id": world["menu"][b.id]["product"].id, "quantity": 1})
    r = client.post("/api/checkout", headers=h, json={
        "branch_id": b.id, "delivery_type": "delivery", "zone_id": zones[0]["id"],
        "payment_method": "mtn_momo", "total_ugx": 1, "subtotal_ugx": 1,  # tamper attempt
    })
    assert r.status_code == 201, r.text
    assert r.json()["total_ugx"] == 25000 + 3000  # real price + real fee


def test_checkout_idempotency_same_key_same_order(client, world):
    h, _ = auth(client, world["customer"])
    b = world["b1"]
    zones = client.get(f"/api/branches/{b.id}/zones").json()
    payload = {"branch_id": b.id, "delivery_type": "delivery", "zone_id": zones[0]["id"],
               "payment_method": "mtn_momo"}
    client.post("/api/cart/items", headers=h, json={
        "branch_id": b.id, "product_id": world["menu"][b.id]["product"].id, "quantity": 1})
    r1 = client.post("/api/checkout", headers={**h, "Idempotency-Key": "abc-123"},
                     json=payload)
    assert r1.status_code == 201, r1.text
    # replay with same key: cart is now empty, but the key returns the SAME order
    r2 = client.post("/api/checkout", headers={**h, "Idempotency-Key": "abc-123"}, json=payload)
    assert r2.status_code == 201
    assert r2.json()["id"] == r1.json()["id"]
    assert r2.json()["replayed"] is True


# --- transition matrix --------------------------------------------------------
def test_customer_cannot_accept_own_order(client, world):
    order, h = place_order(client, world)
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h,
                    json={"to_status": "accepted"})
    assert r.status_code == 403


def test_staff_accept_then_kitchen_flow(client, world):
    order, _ = place_order(client, world)
    h, _ = auth(client, world["staff1"])
    for status in ("accepted", "preparing", "ready"):
        r = client.post(f"/api/orders/{order['id']}/transition", headers=h,
                        json={"to_status": status})
        assert r.status_code == 200, f"{status}: {r.text}"


def test_invalid_transition_rejected(client, world):
    order, _ = place_order(client, world)
    h, _ = auth(client, world["staff1"])
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h,
                    json={"to_status": "delivered"})  # placed -> delivered is illegal
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "invalid_transition"


def test_optimistic_version_conflict(client, world):
    order, _ = place_order(client, world)
    h, _ = auth(client, world["staff1"])
    r1 = client.post(f"/api/orders/{order['id']}/transition", headers=h,
                     json={"to_status": "accepted", "expected_version": order["version"]})
    assert r1.status_code == 200
    # stale write (version from before the accept) must fail
    r2 = client.post(f"/api/orders/{order['id']}/transition", headers=h,
                     json={"to_status": "preparing", "expected_version": order["version"]})
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "version_conflict"


def test_terminal_state_immutable(client, world):
    order, _ = place_order(client, world)
    h, _ = auth(client, world["staff1"])
    client.post(f"/api/orders/{order['id']}/transition", headers=h, json={"to_status": "cancelled"})
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h, json={"to_status": "accepted"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "order_terminal"


def test_customer_cancel_window(client, world):
    order, h = place_order(client, world)
    r = client.post(f"/api/orders/{order['id']}/cancel", headers=h,
                    json={"reason": "changed my mind"})
    assert r.status_code == 200
    h_staff, _ = auth(client, world["staff1"])
    detail = client.get(f"/api/orders/{order['id']}", headers=h_staff).json()
    assert detail["status"] == "cancelled"


def test_customer_sees_only_own_orders(client, world, db):
    from tests.conftest import make_user

    other = make_user(db, "other-cust@meza.test", "customer")
    order, _ = place_order(client, world)
    h_other, _ = auth(client, other)
    r = client.get(f"/api/orders/{order['id']}", headers=h_other)
    assert r.status_code == 403


def test_idempotency_key_cross_customer_forbidden(client, world, db):
    from tests.conftest import make_user

    h1, _ = auth(client, world["customer"])
    b = world["b1"]
    zones = client.get(f"/api/branches/{b.id}/zones").json()
    payload = {"branch_id": b.id, "delivery_type": "delivery", "zone_id": zones[0]["id"], "payment_method": "mtn_momo"}

    client.post("/api/cart/items", headers=h1, json={"branch_id": b.id, "product_id": world["menu"][b.id]["product"].id, "quantity": 1})
    r1 = client.post("/api/checkout", headers={**h1, "Idempotency-Key": "shared-key-999"}, json=payload)
    assert r1.status_code == 201

    # Second customer tries to reuse the same key -> must receive 403
    other = make_user(db, "attacker-cust@meza.test", "customer")
    h2, _ = auth(client, other)
    client.post("/api/cart/items", headers=h2, json={"branch_id": b.id, "product_id": world["menu"][b.id]["product"].id, "quantity": 1})
    r2 = client.post("/api/checkout", headers={**h2, "Idempotency-Key": "shared-key-999"}, json=payload)
    assert r2.status_code == 403

