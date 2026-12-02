"""Dispatch v2 — assignment starts when the branch accepts, the search never
stops, candidates are ranked by behaviour and proximity, and a rider coming
online picks up waiting work straight away.
"""
from datetime import timedelta

from app.models.dispatch import DeliveryOffer, RiderProfile
from app.models.orders import Order
from app.services import dispatch as svc
from app.services.state_machine import now_utc
from tests.conftest import auth, place_order


def _accept(client, world, order, staff="staff1"):
    h, _ = auth(client, world[staff])
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h,
                    json={"to_status": "accepted"})
    assert r.status_code == 200, r.text
    return h


# --- dispatch starts at acceptance, not at ready -----------------------------
def test_accepting_the_order_starts_dispatch_immediately(client, world, db):
    order, _ = place_order(client, world)
    assert order["status"] == "placed"

    _accept(client, world, order)
    offer = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == order["id"]).first()
    assert offer is not None, "an offer must exist the moment the branch accepts"
    assert offer.state == "pending"
    assert set(offer.offered_to) == {world["rider1"].id, world["rider2"].id}

    # the rider can accept while the kitchen is still cooking
    h_r, _ = auth(client, world["rider1"])
    offers = [o for o in client.get("/api/rider/offers", headers=h_r).json()
              if o["order_id"] == order["id"]]
    assert offers, "rider should see the offer during preparation"
    assert client.post(f"/api/rider/offers/{offers[0]['offer_id']}/accept",
                       headers=h_r).status_code == 200

    # but cannot pick up before the kitchen says ready
    detail = client.get(f"/api/orders/{order['id']}", headers=h_r).json()
    r = client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                    json={"to_status": "out_for_delivery", "otp": detail["pickup_otp"]})
    assert r.status_code == 409


def test_accepted_order_exposes_ready_eta(client, world):
    order, _ = place_order(client, world)
    _accept(client, world, order)
    detail = client.get(f"/api/orders/{order['id']}", headers=auth(client, world["customer"])[0]).json()
    assert detail["prep_time_min"] == 20
    assert detail["ready_eta"] is not None
    assert detail["accepted_at"] is not None


# --- the search never stops --------------------------------------------------
def test_expired_offer_is_immediately_reoffered(client, world, db):
    order, _ = place_order(client, world)
    _accept(client, world, order)
    row = db.get(Order, order["id"])
    first = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id).first()

    first.expires_at = now_utc() - timedelta(seconds=1)  # simulate a missed offer
    db.commit()

    assert svc.tick(db, row.id) == "redispatched"
    db.commit()

    offers = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id).all()
    assert len(offers) == 2
    newest = max(offers, key=lambda o: o.round)
    assert newest.state == "pending"
    db.refresh(row)
    assert row.status == "accepted", "the order must not be cancelled by dispatch"


def test_search_keeps_going_after_many_rounds(client, world, db):
    """No rider is available: rounds keep opening and the branch gets alerted,
    but the order is still alive and still searching."""
    order, _ = place_order(client, world)
    _accept(client, world, order)
    row = db.get(Order, order["id"])

    # make every rider unavailable
    for p in db.query(RiderProfile).all():
        p.is_on_duty = False
    db.commit()

    last = None
    for _ in range(svc.ALERT_AFTER_ROUNDS + 2):
        offer = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id) \
            .order_by(DeliveryOffer.round.desc()).first()
        if offer is not None:
            offer.expires_at = now_utc() - timedelta(seconds=1)
            db.commit()
        svc.tick(db, row.id)
        db.commit()
        last = svc.tick(db, row.id)
        db.commit()

    offers = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id).all()
    assert len(offers) >= svc.ALERT_AFTER_ROUNDS, "rounds must keep being created"
    db.refresh(row)
    assert row.status == "accepted"
    # and when a rider comes back online they are offered it immediately
    rider = db.query(RiderProfile).filter(RiderProfile.user_id == world["rider1"].id).first()
    rider.is_on_duty = True
    db.commit()
    # the last round may still be pending; let it lapse as it would in production
    pending = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id,
                                             DeliveryOffer.state == "pending").all()
    for o in pending:
        o.expires_at = now_utc() - timedelta(seconds=1)
    db.commit()
    started = svc.redispatch_waiting(db, row.branch_id)
    db.commit()
    assert started >= 1
    newest = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id) \
        .order_by(DeliveryOffer.round.desc()).first()
    assert world["rider1"].id in (newest.offered_to or [])


def test_declining_hands_the_order_to_the_next_rider(client, world, db):
    order, _ = place_order(client, world)
    _accept(client, world, order)
    row = db.get(Order, order["id"])
    first = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id).first()

    h_r1, _ = auth(client, world["rider1"])
    assert client.post(f"/api/rider/offers/{first.id}/reject", headers=h_r1).status_code == 200
    db.commit()

    newest = db.query(DeliveryOffer).filter(DeliveryOffer.order_id == row.id) \
        .order_by(DeliveryOffer.round.desc()).first()
    assert newest.round > first.round
    assert world["rider1"].id not in (newest.offered_to or []), "decliner skipped (cooldown)"
    assert world["rider2"].id in (newest.offered_to or [])

    p = db.query(RiderProfile).filter(RiderProfile.user_id == world["rider1"].id).first()
    assert p.offers_declined == 1
    assert p.offers_received >= 1


# --- ranking -----------------------------------------------------------------
def test_candidates_are_ranked_by_behaviour_then_distance(client, world, db):
    order, _ = place_order(client, world)
    _accept(client, world, order)
    row = db.get(Order, order["id"])

    # rider2 answers everything, rider1 declined a lot
    p1 = db.query(RiderProfile).filter(RiderProfile.user_id == world["rider1"].id).first()
    p2 = db.query(RiderProfile).filter(RiderProfile.user_id == world["rider2"].id).first()
    p1.offers_received, p1.offers_accepted, p1.offers_declined = 10, 2, 8
    p2.offers_received, p2.offers_accepted, p2.offers_declined = 10, 10, 0
    db.commit()

    ranked = svc.candidate_riders(db, row.branch_id)
    assert [c["user_id"] for c in ranked][0] == world["rider2"].id
    assert ranked[0]["acceptance_rate"] == 1.0
    assert ranked[1]["acceptance_rate"] == 0.2

    # a fresh rider is not buried at 0% before their first offer
    p3 = db.query(RiderProfile).filter(RiderProfile.user_id == world["rider3"].id).first()
    assert svc.acceptance_rate(p3) == 1.0


def test_leaderboard_ranks_and_reports_performance(client, world, db):
    order, _ = place_order(client, world)
    _accept(client, world, order)
    row = db.get(Order, order["id"])

    p1 = db.query(RiderProfile).filter(RiderProfile.user_id == world["rider1"].id).first()
    p1.offers_received, p1.offers_accepted, p1.offers_declined = 8, 6, 2
    p1.deliveries_completed, p1.on_time_deliveries = 4, 3
    db.commit()

    h, _ = auth(client, world["staff1"])
    rows = client.get(f"/api/branches/{row.branch_id}/riders/leaderboard", headers=h).json()
    assert rows, "leaderboard must list the branch fleet"
    assert rows[0]["rank"] == 1
    mine = [r for r in rows if r["user_id"] == world["rider1"].id][0]
    assert mine["acceptance_rate"] == 0.75
    assert mine["on_time_rate"] == 0.75
    assert 0 < mine["score"] <= 1
    # scores are ordered
    scores = [r["score"] for r in rows]
    assert scores == sorted(scores, reverse=True)


def test_delivery_updates_rider_track_record(client, world, db):
    order, _ = place_order(client, world, method="cash")
    h_staff, _ = auth(client, world["staff1"])
    for status in ("accepted", "preparing", "ready"):
        assert client.post(f"/api/orders/{order['id']}/transition", headers=h_staff,
                           json={"to_status": status}).status_code == 200

    h_r, _ = auth(client, world["rider1"])
    offers = [o for o in client.get("/api/rider/offers", headers=h_r).json()
              if o["order_id"] == order["id"]]
    assert client.post(f"/api/rider/offers/{offers[0]['offer_id']}/accept",
                       headers=h_r).status_code == 200
    detail = client.get(f"/api/orders/{order['id']}", headers=h_r).json()
    assert client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                       json={"to_status": "out_for_delivery",
                             "otp": detail["pickup_otp"]}).status_code == 200
    assert client.post(f"/api/orders/{order['id']}/transition", headers=h_r,
                       json={"to_status": "delivered",
                             "otp": detail["delivery_otp"]}).status_code == 200

    db.expire_all()
    p = db.query(RiderProfile).filter(RiderProfile.user_id == world["rider1"].id).first()
    assert p.deliveries_completed == 1
    assert p.on_time_deliveries == 1, "delivered right after ready counts as on time"
    assert p.offers_accepted >= 1


# --- manual dispatch ---------------------------------------------------------
def test_available_riders_endpoint_lists_only_free_online_riders(client, world):
    order, _ = place_order(client, world)
    _accept(client, world, order)
    h, _ = auth(client, world["staff1"])
    pool = client.get(f"/api/branches/{world['b1'].id}/dispatch/available-riders",
                      headers=h).json()
    ids = {r["user_id"] for r in pool}
    assert ids == {world["rider1"].id, world["rider2"].id}
    assert all("score" in r for r in pool)


def test_owner_can_create_a_branch_and_staff(client, world):
    h, _ = auth(client, world["owner"])
    r = client.post("/api/branches", headers=h, json={
        "code": "ntinda", "name": "Meza & Salt Ntinda",
        "address": "Ntinda Complex, Kampala", "latitude": 0.3620, "longitude": 32.6140,
    })
    assert r.status_code == 201, r.text
    branch_id = r.json()["id"]

    r = client.post("/api/admin/users", headers=h, json={
        "email": "cashier.ntinda@meza.test", "full_name": "Ntinda Cashier",
        "password": "Password1!", "role": "branch_staff", "branch_id": branch_id,
    })
    assert r.status_code == 201, r.text
    assert r.json()["branch_id"] == branch_id

    # that cashier is scoped to their own branch only
    class _U:
        email = "cashier.ntinda@meza.test"

    h2, _ = auth(client, _U())
    assert client.get(f"/api/branches/{world['b1'].id}/riders", headers=h2).status_code == 403
