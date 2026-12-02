"""Drive one order through the whole lifecycle against a running server.

Useful for a live demo and for smoke-testing the deployed instance:

    .venv/Scripts/python -m scripts.demo_run --base http://127.0.0.1:8010

It creates a CASH delivery order at Kisimenti, runs the kitchen steps, has the
branch rider accept it, posts a (clearly labelled) simulated GPS fix and starts
the delivery. It stops before 'delivered' so you can finish it in the UI.
"""
import argparse
import json

import httpx

PASSWORD = "Password1!"


def login(c: httpx.Client, email: str) -> dict:
    r = c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    r.raise_for_status()
    tok = r.json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8010")
    args = ap.parse_args()

    with httpx.Client(base_url=args.base, timeout=20) as c:
        print("health:", c.get("/health").json())

        branches = c.get("/api/branches").json()
        b1 = branches[0]
        menu = c.get(f"/api/branches/{b1['id']}/menu").json()
        product = next(p for cat in menu["categories"] for p in cat["products"] if p["available"])
        zones = c.get(f"/api/branches/{b1['id']}/zones").json()

        cust = login(c, "cust@meza.test")
        c.post("/api/cart/items", headers=cust, json={
            "branch_id": b1["id"], "product_id": product["id"], "quantity": 1,
            "option_ids": [],
        }).raise_for_status()
        order = c.post("/api/checkout", headers={**cust, "Idempotency-Key": f"demo-{product['id']}-x"},
                       json={
                           "branch_id": b1["id"], "delivery_type": "delivery",
                           "zone_id": zones[0]["id"], "payment_method": "cash",
                           "delivery_address": "Plot 5, Kira Road, Kamwokya",
                           "delivery_lat": 0.3420, "delivery_lon": 32.5940,
                           "customer_note": "Demo run",
                       })
        if order.status_code == 422:
            print("checkout says:", order.json())
        order.raise_for_status()
        o = order.json()
        print(f"order {o['order_number']} ({o['id']}) total {o['total_ugx']}")

        staff = login(c, "staff@kisementi.test")
        for status in ("accepted", "preparing", "ready"):
            r = c.post(f"/api/orders/{o['id']}/transition", headers=staff,
                       json={"to_status": status})
            print(" ->", status, r.status_code)

        rider = login(c, "rider@meza.test")
        offers = c.get("/api/rider/offers", headers=rider).json()
        mine = [x for x in offers if x["order_id"] == o["id"]]
        if not mine:
            print("no offer for the Kisimenti rider — is dispatch branch-scoped correctly?")
            return
        acc = c.post(f"/api/rider/offers/{mine[0]['offer_id']}/accept", headers=rider)
        print("accept:", acc.status_code)

        c.post("/api/rider/location", headers=rider, json={
            "latitude": 0.3395, "longitude": 32.5905, "source": "simulated",
        }).raise_for_status()
        detail = c.get(f"/api/orders/{o['id']}", headers=rider).json()
        r = c.post(f"/api/orders/{o['id']}/transition", headers=rider,
                   json={"to_status": "out_for_delivery", "otp": detail["pickup_otp"]})
        print("out_for_delivery:", r.status_code)

        track = c.get(f"/api/orders/{o['id']}/track", headers=cust).json()
        print("track:", json.dumps(track, indent=2)[:600])
        print(f"\nOpen the customer order: {args.base}/#/order/{o['id']}")
        print("Open the rider console:  " + args.base + "/#/rider")


if __name__ == "__main__":
    main()
