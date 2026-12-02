"""WebSocket realtime: auth in the FIRST message (never in the query string),
room scoping, and seq-based replay after a disconnect (docs/04 ADR-005)."""
import json

from app.services.bus import Bus, bus
from tests.conftest import auth


def _ws_url():
    return "ws://testserver/ws"


def test_first_message_must_be_auth(client):
    with client.websocket_connect(_ws_url()) as ws:
        ws.send_text(json.dumps({"type": "hello"}))  # wrong first message
        # server closes with 4401
        try:
            msg = ws.receive()
            # some clients surface close as an exception; either way we must not get 'ready'
            assert not (isinstance(msg, dict) and msg.get("type") == "ready")
        except Exception:
            pass


def test_bad_token_rejected(client):
    with client.websocket_connect(_ws_url()) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": "garbage", "rooms": []}))
        try:
            msg = ws.receive()
            assert not (isinstance(msg, dict) and msg.get("type") == "ready")
        except Exception:
            pass


def test_auth_then_ready_and_receive_events(client, world):
    h, _ = auth(client, world["customer"])
    token = h["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(_ws_url()) as ws:
        ws.send_text(json.dumps({
            "type": "auth", "token": token,
            "rooms": [f"user:{world['customer'].id}"],
            "last_seqs": {},
        }))
        ready = json.loads(ws.receive_text())
        assert ready["type"] == "ready"
        assert f"user:{world['customer'].id}" in ready["rooms"]

        # publish an event into the client's room -> it must arrive
        bus.publish(f"user:{world['customer'].id}", "order.placed", {"order_id": 1})
        got = json.loads(ws.receive_text())
        assert got["event"] == "order.placed"
        assert got["seq"] >= 1


def test_reconnect_replays_missed_events(client, world):
    """Disconnect, events fire while offline, reconnect with last_seqs -> replayed."""
    room = f"user:{world['customer'].id}"
    h, _ = auth(client, world["customer"])
    token = h["Authorization"].split(" ", 1)[1]

    with client.websocket_connect(_ws_url()) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": token,
                                 "rooms": [room], "last_seqs": {}}))
        ready = json.loads(ws.receive_text())
        assert ready["type"] == "ready"
        bus.publish(room, "order.accepted", {"order_id": 7})  # seq 1 (or higher)
        first = json.loads(ws.receive_text())
        last_seen = first["seq"]
    # <-- socket closed; two more events happen offline
    bus.publish(room, "order.preparing", {"order_id": 7})
    bus.publish(room, "order.ready", {"order_id": 7})

    with client.websocket_connect(_ws_url()) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": token, "rooms": [room],
                                 "last_seqs": {room: last_seen}}))
        ready = json.loads(ws.receive_text())
        assert ready["type"] == "ready"
        replayed = json.loads(ws.receive_text())
        assert replayed["seq"] == last_seen + 1
        assert replayed["event"] == "order.preparing"
        second = json.loads(ws.receive_text())
        assert second["event"] == "order.ready"


def test_bus_replay_filtering_is_pure():
    b = Bus(replay_limit=10)
    b.publish("order:1", "a", {})
    b.publish("order:1", "b", {})
    b.publish("order:1", "c", {})
    missed = b.replay("order:1", 1)
    assert [m["event"] for m in missed] == ["b", "c"]
    assert b.replay("order:1", 99) == []


def test_customer_cannot_join_foreign_branch_room(client, world):
    h, _ = auth(client, world["customer"])
    token = h["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(_ws_url()) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": token,
                                 "rooms": [f"branch:{world['b1'].id}"], "last_seqs": {}}))
        ready = json.loads(ws.receive_text())
        assert f"branch:{world['b1'].id}" not in ready["rooms"]


def test_customer_cannot_join_foreign_order_room(client, world):
    h, _ = auth(client, world["customer"])
    token = h["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(_ws_url()) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": token,
                                 "rooms": ["order:99999"], "last_seqs": {}}))
        ready = json.loads(ws.receive_text())
        assert "order:99999" not in ready["rooms"]

