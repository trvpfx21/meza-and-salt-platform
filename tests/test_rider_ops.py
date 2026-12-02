"""Rider operations for a real fleet (owner rules): riders are registered to one
branch and only receive that branch's work; COD cash a rider collects is tracked
until a staff member confirms the hand-over; tracking exposes honest GPS source.
"""
from app.models.orders import Order
from tests.conftest import auth, place_order
from tests.test_dispatch import _flow_to_ready, _pay_and_confirm


def _rider_accept(client, world, order, rider="rider1"):
    h_r, _ = auth(client, world[rider])
    offers = [o for o in client.get("/api/rider/offers", headers=h_r).json()
              if o["order_id"] == order["id"]]
    assert offers, f"{rider} should see the offer"
    r = client.post(f"/api/rider/offers/{offers[0]['offer_id']}/accept", headers=h_r)
    assert r.status_code == 200, r.text
    return h_r


# --- branch isolation --------------------------------------------------------
def test_offer_only_goes_to_riders_of_that_branch(client, world, db):
    order, _ = _flow_to_ready(client, world)  # order belongs to b1
    row = db.get(Order, order["id"])
    from app.models.dispatch import DeliveryOffer

    offer = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id).first()
    assert offer is not None
    assert set(offer.offered_to) == {world["rider1"].id, world["rider2"].id}
    assert world["rider3"].id not in offer.offered_to, "b2 rider must not be offered b1 work"

    # the other branch's rider sees nothing
    h_other, _ = auth(client, world["rider3"])
    assert client.get("/api/rider/offers", headers=h_other).json() == []


def test_kyanja_order_reaches_kyanja_rider(client, world):
    """An order at b2 is offered to the b2 rider only."""
    order, _ = place_order(client, world, branch="b2")
    h_b2, _ = auth(client, world["staff2"])
    for status in ("accepted", "preparing"):
        assert client.post(f"/api/orders/{order['id']}/transition", headers=h_b2,
                           json={"to_status": status}).status_code == 200
    _pay_and_confirm(client, world, order, h_b2)
    assert client.post(f"/api/orders/{order['id']}/transition", headers=h_b2,
                       json={"to_status": "ready"}).status_code == 200

    h_b1, _ = auth(client, world["rider1"])
    assert [o for o in client.get("/api/rider/offers", headers=h_b1).json()
            if o["order_id"] == order["id"]] == []

    h_b2_rider, _ = auth(client, world["rider3"])
    assert [o for o in client.get("/api/rider/offers", headers=h_b2_rider).json()
            if o["order_id"] == order["id"]]


def test_rider_cannot_move_their_own_branch_after_assignment(client, world):
    h_r, _ = auth(client, world["rider1"])
    r = client.put("/api/rider/branch", headers=h_r, json={"branch_id": world["b2"].id})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "assigned_by_manager"

    # manager may move them
    h_mgr, _ = auth(client, world["manager1"])
    r = client.post(f"/api/branches/{world['b1'].id}/riders/{world['rider3'].id}/branch",
                    headers=h_mgr)
    assert r.status_code == 200, r.text


# --- cash wallet -------------------------------------------------------------
def _cash_order_delivered(client, world):
    """COD delivery order, completed by the rider, so cash is on hand."""
    order, _ = place_order(client, world, method="cash")
    h_staff, _ = auth(client, world["staff1"])
    for status in ("accepted", "preparing", "ready"):
        assert client.post(f"/api/orders/{order['id']}/transition", headers=h_staff,
                           json={"to_status": status}).status_code == 200
    h_r = _rider_accept(client, world, order)
    detail = client.get(f"/api/orders/{order['id']}", headers=h_r).json()
    assert client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                       json={"to_status": "out_for_delivery",
                             "otp": detail["pickup_otp"]}).status_code == 200
    assert client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                       json={"to_status": "delivered",
                             "otp": detail["delivery_otp"]}).status_code == 200
    return order, h_staff, h_r


def test_rider_confirms_dropoff_without_the_customer_code(client, world):
    """A rider at the door confirms the drop-off. Without the customer's code they
    must record why — a silent "delivered" is refused, and the reason is audited."""
    order, _ = place_order(client, world, method="cash")
    h_staff, _ = auth(client, world["staff1"])
    for status in ("accepted", "preparing", "ready"):
        assert client.post(f"/api/orders/{order['id']}/transition", headers=h_staff,
                           json={"to_status": status}).status_code == 200
    h_r = _rider_accept(client, world, order)
    detail = client.get(f"/api/orders/{order['id']}", headers=h_r).json()

    # rider confirms pickup with the store code
    assert client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                       json={"to_status": "out_for_delivery",
                             "otp": detail["pickup_otp"]}).status_code == 200

    # no code and no reason is refused
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                    json={"to_status": "delivered"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "code_or_reason_required"

    # an explicit reason is accepted and recorded on the order
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                    json={"to_status": "delivered",
                          "note": "rider_confirmed_without_code: customer's phone was off"})
    assert r.status_code == 200, r.text
    detail = client.get(f"/api/orders/{order['id']}", headers=h_r).json()
    assert detail["status"] == "delivered"
    assert any("rider_confirmed_without_code" in (e.get("note") or "")
               for e in detail["events"])

    # the COD cash is now on the rider's wallet
    wallet = client.get("/api/rider/cash", headers=h_r).json()
    assert wallet["cash_on_hand_ugx"] >= order["total_ugx"]


def test_cod_cash_is_tracked_until_settled(client, world):
    order, h_staff, h_r = _cash_order_delivered(client, world)

    wallet = client.get("/api/rider/cash", headers=h_r).json()
    assert wallet["cash_on_hand_ugx"] == order["total_ugx"]
    assert wallet["entries"][0]["kind"] == "collected"
    assert wallet["entries"][0]["order_id"] == order["id"]

    # staff see it on the branch roster
    roster = client.get(f"/api/branches/{world['b1'].id}/riders", headers=h_staff).json()
    mine = [r for r in roster if r["user_id"] == world["rider1"].id][0]
    assert mine["cash_on_hand_ugx"] == order["total_ugx"]

    # partial hand-over
    r = client.post(f"/api/branches/{world['b1'].id}/riders/{world['rider1'].id}/cash/settle",
                    headers=h_staff, json={"amount_ugx": 10000, "note": "part handover"})
    assert r.status_code == 200, r.text
    assert r.json()["cash_on_hand_ugx"] == order["total_ugx"] - 10000

    # cannot settle more than the rider holds
    r = client.post(f"/api/branches/{world['b1'].id}/riders/{world['rider1'].id}/cash/settle",
                    headers=h_staff, json={"amount_ugx": 10_000_000})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "over_settlement"

    # full settlement clears the balance
    remaining = order["total_ugx"] - 10000
    r = client.post(f"/api/branches/{world['b1'].id}/riders/{world['rider1'].id}/cash/settle",
                    headers=h_staff, json={"amount_ugx": remaining})
    assert r.status_code == 200
    assert r.json()["cash_on_hand_ugx"] == 0


def test_rider_cannot_settle_their_own_cash(client, world):
    _order, _h_staff, h_r = _cash_order_delivered(client, world)
    r = client.post(f"/api/branches/{world['b1'].id}/riders/{world['rider1'].id}/cash/settle",
                    headers=h_r, json={"amount_ugx": 1000})
    assert r.status_code == 403, "only branch staff may confirm a cash hand-over"


def test_settlement_rejected_for_other_branch_rider(client, world):
    order, _h_staff, _h_r = _cash_order_delivered(client, world)
    h_staff_b2, _ = auth(client, world["staff2"])
    r = client.post(f"/api/branches/{world['b2'].id}/riders/{world['rider1'].id}/cash/settle",
                    headers=h_staff_b2, json={"amount_ugx": 1000})
    assert r.status_code in (403, 404)


# --- tracking ----------------------------------------------------------------
def test_track_payload_exposes_branch_and_dropoff(client, world):
    order, _h = _flow_to_ready(client, world)
    h_cust, _ = auth(client, world["customer"])
    t = client.get(f"/api/orders/{order['id']}/track", headers=h_cust).json()
    assert t["branch"]["id"] == world["b1"].id
    assert t["branch"]["latitude"] == world["b1"].latitude
    assert t["dropoff"]["address"]
    assert t["rider_location"] is None  # no fix yet, so nothing invented


def test_track_labels_simulated_fix(client, world):
    order, _h = _flow_to_ready(client, world)
    h_r = _rider_accept(client, world, order)
    client.post("/api/rider/location", headers=h_r,
                json={"latitude": 0.3368, "longitude": 32.5880, "source": "simulated"})

    h_cust, _ = auth(client, world["customer"])
    t = client.get(f"/api/orders/{order['id']}/track", headers=h_cust).json()
    assert t["rider_location"]["source"] == "simulated"
    assert t["rider_location"]["age_seconds"] is not None
    assert t["rider"]["name"] == "Rider"


def test_customer_cannot_track_another_customers_order(client, world, db):
    order, _h = _flow_to_ready(client, world)
    from tests.conftest import make_user

    other = make_user(db, "other@meza.test", "customer", None, name="Other Person")
    db.commit()
    h_other, _ = auth(client, other)
    r = client.get(f"/api/orders/{order['id']}/track", headers=h_other)
    assert r.status_code in (403, 404)
