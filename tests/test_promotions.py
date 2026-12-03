"""Owner-created promo codes: percentage, fixed amount, free delivery."""
from tests.conftest import auth


def make_code(client, world, **overrides):
    h, _ = auth(client, world["owner"])
    body = {"code": "TESTCODE", "name": "Test code", "kind": "percent", "value": 10,
            "branch_id": world["b1"].id, "active_days": 7, "per_user_limit": 1}
    body.update(overrides)
    r = client.post("/api/promotions", headers=h, json=body)
    assert r.status_code == 201, r.text
    return h, r.json(), body["code"]


def quote(client, world, code, delivery="pickup", zone_id=None):
    h, _ = auth(client, world["customer"])
    b = world["b1"]
    client.post("/api/cart/items", headers=h, json={
        "branch_id": b.id, "product_id": world["menu"][b.id]["product"].id, "quantity": 1})
    r = client.post("/api/cart/quote", headers=h, json={
        "branch_id": b.id, "delivery_type": delivery, "zone_id": zone_id,
        "promo_code": code})
    assert r.status_code == 200, r.text
    return r.json()


def test_percent_code_applies(client, world):
    _, _, code = make_code(client, world, value=10)
    q = quote(client, world, code)
    assert q["subtotal_ugx"] == 25000
    assert q["discount_ugx"] == 2500
    assert q["total_ugx"] == 22500
    assert q["promo_code"] == code and q["promo_kind"] == "percent"


def test_fixed_code_applies(client, world):
    _, _, code = make_code(client, world, code="SAVE3000", kind="fixed", value=3000)
    q = quote(client, world, code)
    assert q["discount_ugx"] == 3000
    assert q["total_ugx"] == 22000


def test_free_delivery_code_zeroes_the_fee(client, world):
    _, _, code = make_code(client, world, code="FREEDEL", kind="free_delivery", value=0)
    zones = client.get(f"/api/branches/{world['b1'].id}/zones").json()
    q = quote(client, world, code, delivery="delivery", zone_id=zones[0]["id"])
    assert q["delivery_fee_ugx"] == 0
    assert q["total_ugx"] == 25000
    assert q["promo_kind"] == "free_delivery"


def test_paused_code_is_rejected(client, world):
    h, promo, code = make_code(client, world)
    assert client.patch(f"/api/promotions/{promo['id']}", headers=h,
                        json={"is_active": False}).status_code == 200
    q = quote(client, world, code)
    assert "promo_inactive" in q["problems"]


def test_code_can_only_be_used_once_per_customer(client, world):
    _, _, code = make_code(client, world)
    b = world["b1"]
    h, _ = auth(client, world["customer"])
    client.post("/api/cart/items", headers=h, json={
        "branch_id": b.id, "product_id": world["menu"][b.id]["product"].id, "quantity": 1})
    r = client.post("/api/checkout", headers=h, json={
        "branch_id": b.id, "delivery_type": "pickup", "promo_code": code,
        "payment_method": "cash"})
    assert r.status_code == 201, r.text
    assert r.json()["discount_ugx"] == 2500

    q = quote(client, world, code)
    assert "promo_user_limit" in q["problems"]


def test_duplicate_code_is_rejected(client, world):
    h, _, code = make_code(client, world)
    r = client.post("/api/promotions", headers=h, json={
        "code": code.lower(), "name": "Copy", "kind": "percent", "value": 5,
        "active_days": 7})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "promo_exists"
