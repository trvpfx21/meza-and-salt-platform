"""Search scope: what each role may find, and what must never leak."""
from tests.conftest import auth, place_order


def _search(client, headers, q, branch_id=None):
    url = f"/api/search?q={q}"
    if branch_id is not None:
        url += f"&branch_id={branch_id}"
    return client.get(url, headers=headers)


def _keys(body):
    return [g["key"] for g in body["groups"]]


def test_staff_find_their_own_branch_order_by_number(client, world):
    order, _ = place_order(client, world)
    h, _ = auth(client, world["staff1"])
    r = _search(client, h, order["order_number"])
    assert r.status_code == 200, r.text
    body = r.json()
    orders = next(g for g in body["groups"] if g["key"] == "orders")
    assert orders["items"][0]["title"] == order["order_number"]
    assert orders["items"][0]["route"] == f"#/order/{order['id']}"


def test_staff_cannot_read_another_branch_order(client, world):
    """A Kyanja cashier searching a Kisimenti order number gets nothing."""
    order, _ = place_order(client, world)  # placed at b1
    h, _ = auth(client, world["staff2"])   # b2
    body = _search(client, h, order["order_number"]).json()
    assert "orders" not in _keys(body)


def test_staff_cannot_ask_for_another_branch(client, world):
    h, _ = auth(client, world["staff1"])
    r = _search(client, h, "chicken", branch_id=world["b2"].id)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "branch_scope"


def test_staff_do_not_see_branches_team_or_transactions(client, world):
    h, _ = auth(client, world["staff1"])
    body = _search(client, h, "kisementi").json()
    keys = _keys(body)
    assert "branches" not in keys
    assert "employees" not in keys
    assert "payments" not in keys


def test_staff_search_covers_menu_inventory_and_customers(client, world, db):
    from app.models.misc import InventoryItem

    db.add(InventoryItem(branch_id=world["b1"].id, name="Charcoal sack", unit="kg", quantity=2,
                         reorder_level=5))
    db.commit()
    h, _ = auth(client, world["staff1"])

    menu = _search(client, h, "chicken").json()
    assert next(g for g in menu["groups"] if g["key"] == "products")["items"]

    stock = _search(client, h, "charcoal").json()
    item = next(g for g in stock["groups"] if g["key"] == "inventory")["items"][0]
    assert item["title"] == "Charcoal sack"
    assert item["tag"] == "low"  # below reorder level

    # staff only see customers who actually ordered at their branch
    place_order(client, world)
    people = _search(client, h, "cust").json()
    assert next(g for g in people["groups"] if g["key"] == "customers")["items"]


def test_owner_sees_branches_team_and_transactions(client, world):
    h, _ = auth(client, world["owner"])
    keys = _keys(_search(client, h, "kisementi").json())
    assert "branches" in keys
    keys = _keys(_search(client, h, "owner").json())
    assert "employees" in keys

    order, _ = place_order(client, world)
    keys = _keys(_search(client, h, order["order_number"]).json())
    assert "orders" in keys


def test_owner_can_narrow_search_to_one_branch(client, world):
    order, _ = place_order(client, world)
    h, _ = auth(client, world["owner"])
    body = _search(client, h, order["order_number"], branch_id=world["b2"].id).json()
    assert "orders" not in _keys(body)
    body = _search(client, h, order["order_number"], branch_id=world["b1"].id).json()
    assert "orders" in _keys(body)


def test_customers_and_riders_have_no_search_endpoint(client, world):
    for who in ("customer", "rider1"):
        h, _ = auth(client, world[who])
        assert _search(client, h, "chicken").status_code == 403


def test_short_or_missing_queries_return_no_groups(client, world):
    h, _ = auth(client, world["staff1"])
    body = _search(client, h, "a").json()
    assert body["groups"] == []
    assert client.get("/api/search", headers=h).status_code == 422


def test_percent_is_a_literal_not_a_wildcard(client, world):
    order, _ = place_order(client, world)
    h, _ = auth(client, world["staff1"])
    body = _search(client, h, "%").json()
    assert "orders" not in _keys(body)
