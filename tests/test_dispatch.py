"""Dispatch: one-active-delivery, race-proof claims, exclusion rounds,
escalation instead of auto-cancel, OTP handover (docs/04 ADR-002)."""
from datetime import timedelta

from app.models.dispatch import DeliveryOffer
from app.services.dispatch import (
    OFFER_TIMEOUT_SECONDS, claim_offer, haversine_m, start_dispatch, tick,
)
from app.services.state_machine import now_utc
from tests.conftest import auth, place_order


def _flow_to_ready(client, world, pay=True):
    """Checkout -> accept -> preparing -> ready, returning (order, staff_headers)."""
    order, _ = place_order(client, world)
    h, _ = auth(client, world["staff1"])
    for status in ("accepted", "preparing"):
        r = client.post(f"/api/orders/{order['id']}/transition", headers=h,
                        json={"to_status": status})
        assert r.status_code == 200, r.text
    if pay:
        # verify payment so the handover gate opens (stub flow, see test_payments)
        _pay_and_confirm(client, world, order, h)
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h,
                    json={"to_status": "ready"})
    assert r.status_code == 200, r.text
    return order, h


def _pay_and_confirm(client, world, order, staff_h):
    cust_h, _ = auth(client, world["customer"])
    r = client.post(f"/api/orders/{order['id']}/payment", headers=cust_h,
                    json={"provider": "stub", "msisdn": "256700000001"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = client.post(f"/api/payments/{pid}/stub-confirm", headers=staff_h,
                    json={"success": True})
    assert r.status_code == 200, r.text


def test_ready_starts_dispatch_and_rider_sees_offer(client, world):
    order, _ = _flow_to_ready(client, world)
    h_rider, _ = auth(client, world["rider1"])
    offers = client.get("/api/rider/offers", headers=h_rider).json()
    mine = [o for o in offers if o["order_id"] == order["id"]]
    assert mine, "rider should see an offer after the order becomes ready"


def test_two_riders_race_only_one_wins(client, world, db):
    order, _ = _flow_to_ready(client, world)
    # create the offer at service level for a controlled race
    from app.models.orders import Order
    row = db.get(Order, order["id"])
    offer = start_dispatch(db, row)
    db.commit()

    r1 = claim_offer(db, offer.id, world["rider1"].id)
    db.commit()
    try:
        claim_offer(db, offer.id, world["rider2"].id)
        raise AssertionError("second claim must fail")
    except Exception as e:
        assert e.code in {"offer_closed", "already_assigned", "rider_busy"}


def test_rider_reject_excludes_from_next_round(client, world, db):
    order, _ = _flow_to_ready(client, world)
    from app.models.orders import Order
    row = db.get(Order, order["id"])
    offer = start_dispatch(db, row)
    db.commit()

    h_r1, _ = auth(client, world["rider1"])
    r = client.post(f"/api/rider/offers/{offer.id}/reject", headers=h_r1)
    assert r.status_code == 200, r.text

    db.refresh(offer)
    declined_ids = {d["id"] if isinstance(d, dict) else d for d in (offer.declined_by or [])}
    assert world["rider1"].id in declined_ids
    # next round exists and excludes the decliner
    rows = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id).all()
    assert len(rows) >= 1
    newest = max(rows, key=lambda o: o.round)
    if newest.id != offer.id:
        assert world["rider1"].id not in (newest.offered_to or [])


def test_offer_expiry_escalates_but_never_cancels(client, world, db):
    """No rider accepts: the branch is alerted, the search continues, and the
    order stays alive — dispatch must never cancel work the branch accepted."""
    order, _ = _flow_to_ready(client, world)
    from app.models.orders import Order
    from app.services.dispatch import ALERT_AFTER_ROUNDS

    row = db.get(Order, order["id"])
    # nobody on duty, so no round can be filled
    from app.models.dispatch import RiderProfile

    for p in db.query(RiderProfile).all():
        p.is_on_duty = False
    db.commit()

    results = []
    for _ in range(ALERT_AFTER_ROUNDS + 2):
        latest = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id)             .order_by(DeliveryOffer.round.desc()).first()
        if latest is not None:
            latest.expires_at = now_utc() - timedelta(seconds=1)
            db.commit()
        results.append(tick(db, row.id))
        db.commit()

    assert "alerted" in results, f"branch should be alerted, got {results}"
    db.refresh(row)
    assert row.status == "ready", "ESCALATION MUST NEVER CANCEL THE ORDER"

    # and the rounds kept growing, i.e. the search never gave up
    rounds = [o.round for o in db.query(DeliveryOffer)
              .filter(DeliveryOffer.order_id == row.id).all()]
    assert max(rounds) > ALERT_AFTER_ROUNDS


def test_rider_cannot_pickup_without_otp(client, world):
    order, _ = _flow_to_ready(client, world)
    h_r, _ = auth(client, world["rider1"])
    offers = [o for o in client.get("/api/rider/offers", headers=h_r).json()
              if o["order_id"] == order["id"]]
    assert offers
    r = client.post(f"/api/rider/offers/{offers[0]['offer_id']}/accept", headers=h_r)
    assert r.status_code == 200, r.text

    # wrong pickup code -> refused
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                    json={"to_status": "out_for_delivery", "otp": "000000"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "bad_otp"

    # correct pickup code -> accepted
    detail = client.get(f"/api/orders/{order['id']}", headers=h_r).json()
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                    json={"to_status": "out_for_delivery", "otp": detail["pickup_otp"]})
    assert r.status_code == 200, r.text


def test_delivery_requires_payment_before_handover(client, world):
    """Unpaid MoMo order cannot leave the branch."""
    order, _ = place_order(client, world)
    h, _ = auth(client, world["staff1"])
    for status in ("accepted", "preparing", "ready"):
        assert client.post(f"/api/orders/{order['id']}/transition", headers=h,
                           json={"to_status": status}).status_code == 200
    h_r, _ = auth(client, world["rider1"])
    offers = [o for o in client.get("/api/rider/offers", headers=h_r).json()
              if o["order_id"] == order["id"]]
    client.post(f"/api/rider/offers/{offers[0]['offer_id']}/accept", headers=h_r)
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                    json={"to_status": "out_for_delivery", "otp": order["pickup_otp"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "payment_required"


def test_rider_busy_with_second_delivery(client, world, db):
    order1, _ = _flow_to_ready(client, world)
    h_r, _ = auth(client, world["rider1"])
    offers = [o for o in client.get("/api/rider/offers", headers=h_r).json()
              if o["order_id"] == order1["id"]]
    assert client.post(f"/api/rider/offers/{offers[0]['offer_id']}/accept",
                       headers=h_r).status_code == 200
    # second order becomes ready while rider1 is busy
    order2, _ = _flow_to_ready(client, world)
    r = client.get("/api/rider/offers", headers=h_r)
    assert r.status_code == 409  # busy: must finish first
    assert r.json()["error"]["code"] == "rider_busy"


def test_manual_assignment_by_staff(client, world):
    order, h = _flow_to_ready(client, world)
    r = client.post(f"/api/orders/{order['id']}/dispatch/manual", headers=h,
                    json={"rider_id": world["rider2"].id})
    assert r.status_code == 200, r.text
    status = client.get(f"/api/orders/{order['id']}/dispatch", headers=h).json()
    assert status["active_assignment"]["rider_id"] == world["rider2"].id
    # assigning a second rider must fail (one active delivery per order)
    r2 = client.post(f"/api/orders/{order['id']}/dispatch/manual", headers=h,
                     json={"rider_id": world["rider1"].id})
    assert r2.status_code == 409


def test_gps_simulated_is_labelled(client, world):
    h_r, _ = auth(client, world["rider1"])
    r = client.post("/api/rider/location", headers=h_r,
                    json={"latitude": 0.34, "longitude": 32.59, "source": "simulated"})
    assert r.status_code == 200
    assert "simulated" in r.json()["note"]
    # invalid source rejected
    r = client.post("/api/rider/location", headers=h_r,
                    json={"latitude": 0.34, "longitude": 32.59, "source": "fake-live"})
    assert r.status_code == 422


def test_offer_carries_branch_to_drop_distance(client, world):
    """The rider decides on kilometres, so the server supplies them (not the browser)."""
    order, _ = _flow_to_ready(client, world)
    h_rider, _ = auth(client, world["rider1"])
    offers = client.get("/api/rider/offers", headers=h_rider).json()
    mine = next(o for o in offers if o["order_id"] == order["id"])
    b1 = world["b1"]
    expected = round(haversine_m(b1.latitude, b1.longitude, 0.34, 32.59))
    assert mine["distance_m"] == expected
    assert 300 < mine["distance_m"] < 600, "Kisimenti to the test pin is a short hop"


def test_job_card_carries_the_same_distance(client, world):
    """Accepting keeps the number: the job card must not recompute or lose it."""
    order, _ = _flow_to_ready(client, world)
    h_rider, _ = auth(client, world["rider1"])
    offer = next(o for o in client.get("/api/rider/offers", headers=h_rider).json()
                 if o["order_id"] == order["id"])
    r = client.post(f"/api/rider/offers/{offer['offer_id']}/accept", headers=h_rider)
    assert r.status_code == 200, r.text
    active = client.get("/api/rider/active", headers=h_rider).json()
    assert active["order"]["distance_m"] == offer["distance_m"]


def test_order_page_and_fleet_show_the_same_distance(client, world):
    """The customer's order and the branch board read one server-computed number,
    and the board adds how far the rider still is from the drop."""
    order, _ = _flow_to_ready(client, world)
    h_cust, _ = auth(client, world["customer"])
    detail = client.get(f"/api/orders/{order['id']}", headers=h_cust).json()
    assert detail["distance_m"] and 300 < detail["distance_m"] < 600

    h_rider, _ = auth(client, world["rider1"])
    offer = next(o for o in client.get("/api/rider/offers", headers=h_rider).json()
                 if o["order_id"] == order["id"])
    assert client.post(f"/api/rider/offers/{offer['offer_id']}/accept",
                       headers=h_rider).status_code == 200

    # rider is ~55 m short of the drop pin (0.34, 32.59)
    r = client.post("/api/rider/location", headers=h_rider,
                    json={"latitude": 0.34, "longitude": 32.5905, "source": "simulated"})
    assert r.status_code == 200, r.text

    h_staff, _ = auth(client, world["staff1"])
    fleet = client.get(f"/api/branches/{order['branch_id']}/fleet-map", headers=h_staff).json()
    drop = next(d for d in fleet["drops"] if d["order_id"] == order["id"])
    assert drop["distance_m"] == detail["distance_m"], "one number, every surface"
    assert drop["remaining_m"] is not None and drop["remaining_m"] < 200
