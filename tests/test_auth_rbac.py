"""Auth, roles, suspension, and BRANCH ISOLATION (the old project's core risk)."""
from tests.conftest import auth, make_user


def test_register_login_me(client):
    r = client.post("/api/auth/register", json={
        "email": "new@customer.test", "full_name": "New Customer",
        "password": "Password1!",
    })
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["role"] == "customer"


def test_bad_password_rejected(client, world):
    h, _ = auth(client, world["customer"])
    r = client.post("/api/auth/login",
                    json={"email": world["customer"].email, "password": "wrong-password"})
    assert r.status_code == 401


def test_suspended_account_cannot_login(client, db, world):
    u = make_user(db, "susp@meza.test", "customer")
    h, _ = auth(client, u)  # valid token issued while the account is active
    u.is_active = False
    u.suspended_reason = "fraud investigation"
    db.commit()
    # the already-issued token stops working immediately
    assert client.get("/api/auth/me", headers=h).status_code == 401
    # and a fresh login is refused with the suspension reason
    r = client.post("/api/auth/login", json={"email": u.email, "password": "Password1!"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "suspended"


def test_cross_branch_availability_denied(client, world):
    """staff1 (branch 1) must NOT alter branch 2's menu availability."""
    h, _ = auth(client, world["staff1"])
    pid = world["menu"][world["b2"].id]["product"].id
    r = client.post(f"/api/branches/{world['b2'].id}/products/{pid}/availability",
                    headers=h, json={"state": "unavailable"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "branch_scope"


def test_cross_branch_order_list_isolated(client, world, db):
    """A branch-2 staffer never sees branch-1 orders (and vice versa)."""
    from tests.conftest import place_order

    order, _ = place_order(client, world)  # branch 1
    h2, _ = auth(client, world["staff2"])
    rows = client.get("/api/orders", headers=h2).json()
    assert all(o["id"] != order["id"] for o in rows)
    # direct fetch is also denied
    r = client.get(f"/api/orders/{order['id']}", headers=h2)
    assert r.status_code == 403


def test_cross_branch_transition_denied(client, world):
    from tests.conftest import place_order

    order, _ = place_order(client, world)
    h2, _ = auth(client, world["staff2"])
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h2,
                    json={"to_status": "accepted"})
    assert r.status_code == 403


def test_customer_cannot_hit_admin(client, world):
    h, _ = auth(client, world["customer"])
    r = client.post("/api/admin/users", headers=h, json={
        "email": "x@y.test", "full_name": "X", "password": "Password1!",
        "role": "branch_staff", "branch_id": world["b1"].id,
    })
    assert r.status_code == 403


def test_owner_can_create_branch_scoped_staff(client, world):
    h, _ = auth(client, world["owner"])
    r = client.post("/api/admin/users", headers=h, json={
        "email": "freshstaff@meza.test", "full_name": "Fresh", "password": "Password1!",
        "role": "branch_staff", "branch_id": world["b1"].id,
    })
    assert r.status_code == 201, r.text
    # staff without a branch is refused (isolation requires a scope)
    r2 = client.post("/api/admin/users", headers=h, json={
        "email": "noscope@meza.test", "full_name": "NoScope", "password": "Password1!",
        "role": "branch_staff",
    })
    assert r2.status_code == 422
