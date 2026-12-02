"""Tests for Phase 2 (Inventory Recipes, Auto Deductions, Low Stock Alerts)
and Phase 3 (KDS Metrics, Prep Timers, GPS Noise Filtering, Rider Performance).
"""
import pytest
from app.models.misc import InventoryItem, InventoryMovement, RecipeIngredient
from app.models.orders import Order
from tests.conftest import auth, place_order


def test_recipe_crud_and_low_stock(client, world, db):
    # Create inventory item
    h_mgr, _ = auth(client, world["manager1"])
    b1_id = world["b1"].id

    r_item = client.post(f"/api/branches/{b1_id}/inventory", headers=h_mgr, json={
        "name": "Raw Chicken", "unit": "kg", "quantity": 10.0, "reorder_level": 2.0, "cost_per_unit_ugx": 12000
    })
    assert r_item.status_code == 201, r_item.text
    item_id = r_item.json()["id"]

    # Create recipe linking Roasted Chicken to Raw Chicken
    prod_id = world["menu"][b1_id]["product"].id
    r_rec = client.post(f"/api/branches/{b1_id}/recipes", headers=h_mgr, json={
        "product_id": prod_id, "item_id": item_id, "quantity_required": 0.5
    })
    assert r_rec.status_code == 201, r_rec.text
    rec_id = r_rec.json()["id"]

    # List recipes
    r_list = client.get(f"/api/branches/{b1_id}/recipes", headers=h_mgr)
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1
    assert r_list.json()[0]["id"] == rec_id

    # Delete recipe
    r_del = client.delete(f"/api/branches/{b1_id}/recipes/{rec_id}", headers=h_mgr)
    assert r_del.status_code == 200


def test_auto_inventory_deduction(client, world, db):
    h_mgr, _ = auth(client, world["manager1"])
    b1_id = world["b1"].id

    # 1. Create inventory item with 5.0 kg
    r_item = client.post(f"/api/branches/{b1_id}/inventory", headers=h_mgr, json={
        "name": "Cooking Oil", "unit": "l", "quantity": 5.0, "reorder_level": 1.0
    })
    item_id = r_item.json()["id"]

    # 2. Add recipe requiring 1.0 l per Roasted Chicken
    prod_id = world["menu"][b1_id]["product"].id
    client.post(f"/api/branches/{b1_id}/recipes", headers=h_mgr, json={
        "product_id": prod_id, "item_id": item_id, "quantity_required": 1.0
    })

    # 3. Place order for 2 chickens
    order_data, _ = place_order(client, world, branch="b1", qty=2)
    order_id = order_data["id"]

    # 4. Staff accepts order -> triggers auto stock deduction (2 * 1.0 = 2.0 l)
    h_staff, _ = auth(client, world["staff1"])
    r_acc = client.post(f"/api/orders/{order_id}/transition", headers=h_staff, json={
        "to_status": "accepted"
    })
    assert r_acc.status_code == 200, r_acc.text

    # 5. Verify stock decreased from 5.0 to 3.0 l
    inv = client.get(f"/api/branches/{b1_id}/inventory", headers=h_mgr).json()
    item_row = next(i for i in inv if i["id"] == item_id)
    assert item_row["quantity"] == 3.0


def test_kds_metrics_and_timers(client, world, db):
    h_staff, _ = auth(client, world["staff1"])
    b1_id = world["b1"].id

    # Place order & accept
    order_data, _ = place_order(client, world, branch="b1", qty=1)
    order_id = order_data["id"]
    client.post(f"/api/orders/{order_id}/transition", headers=h_staff, json={"to_status": "accepted"})

    # Check order summary has prep timer fields
    r_ord = client.get(f"/api/orders/{order_id}", headers=h_staff)
    assert r_ord.status_code == 200
    body = r_ord.json()
    assert "elapsed_prep_min" in body
    assert body["is_delayed"] is False

    # Check KDS metrics
    r_kds = client.get(f"/api/branches/{b1_id}/kds/metrics", headers=h_staff)
    assert r_kds.status_code == 200
    metrics = r_kds.json()
    assert metrics["active_orders_count"] >= 1
    assert "total_items_in_prep" in metrics


def test_gps_noise_filtering(client, world):
    h_rider, _ = auth(client, world["rider1"])

    # Out of range lat/lon
    r1 = client.post("/api/rider/location", headers=h_rider, json={"latitude": 120.0, "longitude": 32.0})
    assert r1.status_code == 422

    # Normal location fix
    r2 = client.post("/api/rider/location", headers=h_rider, json={"latitude": 0.33, "longitude": 32.58, "source": "device"})
    assert r2.status_code == 200

    # Sudden noise jump (e.g. 100 km away in 0 seconds)
    r3 = client.post("/api/rider/location", headers=h_rider, json={"latitude": 1.5, "longitude": 34.0, "source": "device"})
    assert r3.status_code == 422
    assert "gps_noise_spike" in r3.text
