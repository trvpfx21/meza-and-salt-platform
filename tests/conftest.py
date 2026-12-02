"""Test harness: SQLite (this machine has no Docker/Postgres), real FastAPI app,
real HTTP calls through TestClient. No mocks of our own code except provider transports."""
import os

# the sweeper is a production concern; tests drive tick() explicitly
os.environ.setdefault("DISPATCH_WORKER", "0")
import tempfile

os.environ["DATABASE_URL"] = "sqlite:///./" + os.path.join(
    tempfile.gettempdir(), "meza_tests.db"
).replace("\\", "/")
os.environ["APP_ENV"] = "test"
os.environ["JWT_SECRET"] = "test-secret-please-be-at-least-32-bytes!!"

import pytest
from fastapi.testclient import TestClient

from app.db import Base, engine
from app.main import app
from app.models import (  # noqa: F401  (register tables on Base)
    Branch,
    BranchProductAvailability,
    Category,
    DeliveryZone,
    Option,
    OptionGroup,
    Product,
    User,
)
from app.security import hash_password


@pytest.fixture(autouse=True)
def _schema():
    """Fresh schema per test: `world` seeds identical unique keys (emails, codes),
    so a shared database would collide across tests."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


@pytest.fixture(autouse=True)
def _clean_bus():
    """The realtime bus is module-global; clear rooms/seq/replay between tests."""
    from app.services.bus import bus

    bus._rooms.clear()
    bus._seq.clear()
    bus._log.clear()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def db():
    from app.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


# --- factory helpers ----------------------------------------------------------
def make_user(db, email, role, branch_id=None, password="Password1!", name="Test User"):
    u = User(email=email, full_name=name, password_hash=hash_password(password),
             role=role, branch_id=branch_id, is_active=True)
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def login(client, email, password="Password1!"):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    body = r.json()
    return {"Authorization": f"Bearer {body['access_token']}"}, body["user"]


@pytest.fixture()
def world(db):
    """A complete tenant: 3 branches (docs/08 coords), owner, per-branch staff,
    riders, customers, menu with options, and a delivery zone."""
    from app.models.catalog import Category, Option, OptionGroup, Product
    from app.models.dispatch import RiderProfile

    owner = make_user(db, "owner@meza.test", "owner", None, name="Owner")
    b1 = Branch(code="kisementi", name="Kisementi", address="Cooper Rd opp Acacia Mall",
                latitude=0.3376, longitude=32.5875)
    b2 = Branch(code="ktl-kyanja", name="KTL Mall Kyanja", address="Kyanja",
                latitude=0.3920, longitude=32.6015)
    b3 = Branch(code="palm-village", name="Palm Village Mall", address="Kansanga opp KIU",
                latitude=0.2942, longitude=32.6051)
    db.add_all([b1, b2, b3])
    db.commit()
    for b in (b1, b2, b3):
        db.add(DeliveryZone(branch_id=b.id, name="Default", fee_ugx=3000, min_order_ugx=10000))
    db.commit()

    manager1 = make_user(db, "manager1@meza.test", "branch_manager", b1.id, name="Mg of B1")
    staff1 = make_user(db, "staff1@meza.test", "branch_staff", b1.id, name="Staff of B1")
    staff2 = make_user(db, "staff2@meza.test", "branch_staff", b2.id, name="Staff of B2")
    customer = make_user(db, "cust@meza.test", "customer", None, name="Customer")

    # Riders are registered to a branch: dispatch only offers them that branch's work.
    rider1 = make_user(db, "rider1@meza.test", "rider", None, name="Rider One")
    rider2 = make_user(db, "rider2@meza.test", "rider", None, name="Rider Two")
    rider3 = make_user(db, "rider3@meza.test", "rider", None, name="Rider Three")
    for r in (rider1, rider2):
        db.add(RiderProfile(user_id=r.id, approval_status="approved", is_on_duty=True,
                            current_branch_id=b1.id))
    db.add(RiderProfile(user_id=rider3.id, approval_status="approved", is_on_duty=True,
                        current_branch_id=b2.id))
    db.commit()

    menu = {}
    for b in (b1, b2, b3):
        cat = Category(branch_id=b.id, name="Mains")
        db.add(cat)
        db.commit()
        p = Product(branch_id=b.id, category_id=cat.id, name="Roasted Chicken",
                    description="Signature", price_ugx=25000)
        db.add(p)
        db.commit()
        grp = OptionGroup(product_id=p.id, name="Sides", required=False, max_select=3)
        db.add(grp)
        db.commit()
        o1 = Option(group_id=grp.id, name="Chips", price_delta_ugx=3000)
        o2 = Option(group_id=grp.id, name="Groundnuts", price_delta_ugx=2000)
        db.add_all([o1, o2])
        db.commit()
        menu[b.id] = {"product": p, "group": grp, "options": [o1, o2]}

    db.commit()
    return {
        "owner": owner, "b1": b1, "b2": b2, "b3": b3,
        "manager1": manager1, "staff1": staff1, "staff2": staff2,
        "customer": customer, "rider1": rider1, "rider2": rider2, "rider3": rider3,
        "menu": menu,
    }


def auth(client, user, password="Password1!"):
    return login(client, user.email, password)


def place_order(client, world, branch=None, zone_id=None, option_ids=None, qty=1,
                method="mtn_momo"):
    """End-to-end: add to cart -> checkout -> returns order dict."""
    b = world[branch] if isinstance(branch, str) else (branch or world["b1"])
    h, _ = auth(client, world["customer"])
    opts = option_ids if option_ids is not None else [world["menu"][b.id]["options"][0].id]
    r = client.post("/api/cart/items", headers=h, json={
        "branch_id": b.id, "product_id": world["menu"][b.id]["product"].id,
        "quantity": qty, "option_ids": opts,
    })
    assert r.status_code == 201, r.text
    zones = client.get(f"/api/branches/{b.id}/zones").json()
    zid = zone_id if zone_id is not None else zones[0]["id"]
    r = client.post("/api/checkout", headers=h, json={
        "branch_id": b.id, "delivery_type": "delivery", "zone_id": zid,
        "payment_method": method, "delivery_address": "12 Test St",
        "delivery_lat": 0.34, "delivery_lon": 32.59,
    })
    assert r.status_code == 201, r.text
    return r.json(), h
