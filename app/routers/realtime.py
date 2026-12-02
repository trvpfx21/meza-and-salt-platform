"""WebSocket realtime: auth happens in the FIRST message (never in the query string),
then the server replays anything the client missed using per-room seq (docs/04 ADR).

Rooms: order:{id}  branch:{id}  user:{id}  rider:{id}
"""
import asyncio
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.db import SessionLocal
from app.models.auth import User
from app.models.dispatch import DeliveryAssignment
from app.models.orders import Order
from app.security import decode_token
from app.services.bus import bus

log = logging.getLogger("realtime.ws")
router = APIRouter()

MAX_ROOMS_PER_CONN = 30


def _authorize(token: str) -> tuple[int, str, int | None]:
    payload = decode_token(token, "access")
    return int(payload["sub"]), payload.get("role", "customer"), payload.get("branch_id")


def _allowed_rooms(db, user_id: int, role: str, branch_id: int | None, requested: list[str]) -> list[str]:
    allowed = [f"user:{user_id}"]
    if role == "rider":
        allowed.append(f"rider:{user_id}")
    if role in {"branch_staff", "branch_manager"} and branch_id:
        allowed.append(f"branch:{branch_id}")
    if role == "owner":
        allowed.extend(r for r in requested if r.startswith("branch:"))

    order_rooms = [r for r in requested if r.startswith("order:")]
    if order_rooms:
        for r in order_rooms:
            try:
                order_id = int(r.split(":")[1])
            except (IndexError, ValueError):
                continue
            order = db.get(Order, order_id)
            if not order:
                continue
            if role == "owner":
                allowed.append(r)
            elif role == "customer" and order.customer_id == user_id:
                allowed.append(r)
            elif role in {"branch_staff", "branch_manager"} and order.branch_id == branch_id:
                allowed.append(r)
            elif role == "rider":
                assignment = db.scalar(
                    select(DeliveryAssignment.id).where(
                        DeliveryAssignment.order_id == order_id,
                        DeliveryAssignment.rider_id == user_id,
                    )
                )
                if assignment:
                    allowed.append(r)

    seen, out = set(), []
    for r in allowed:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out[:MAX_ROOMS_PER_CONN]


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    rooms: list[str] = []
    send = None

    try:
        # ---- first message MUST be auth (no tokens in query strings) ----------
        raw = await asyncio.wait_for(ws.receive_text(), timeout=15.0)
        hello = json.loads(raw)
        if hello.get("type") != "auth":
            await ws.close(code=4401, reason="first message must be auth")
            return
        user_id, role, branch_id = _authorize(str(hello.get("token", "")))
        requested = [str(r) for r in (hello.get("rooms") or [])][:MAX_ROOMS_PER_CONN]
        with SessionLocal() as db:
            rooms = _allowed_rooms(db, user_id, role, branch_id, requested)
        last_seqs = dict(hello.get("last_seqs") or {})

        # Publishers may run on worker threads, so fan-out goes through a
        # thread-safe enqueue into this connection's own outbox.
        loop = asyncio.get_running_loop()
        outbox: asyncio.Queue = asyncio.Queue()

        def send(msg) -> None:
            loop.call_soon_threadsafe(outbox.put_nowait, msg)

        for room in rooms:
            bus.join(room, send)

        # `ready` is always the first frame the client sees: it must know which
        # rooms it actually joined before events for those rooms arrive.
        await ws.send_text(json.dumps({
            "type": "ready", "rooms": rooms, "user_id": user_id, "role": role,
        }))

        # Then header replay for reconnect recovery. Snapshotting after join
        # means events published mid-handshake are captured exactly once; the
        # pump drops anything older than what it already wrote.
        for room in rooms:
            for missed in bus.replay(room, int(last_seqs.get(room, 0))):
                outbox.put_nowait(missed)
    except (WebSocketDisconnect, asyncio.TimeoutError, json.JSONDecodeError, Exception) as exc:
        log.debug("ws auth failed: %s", exc)
        try:
            await ws.close(code=4401, reason="auth failed")
        except Exception:
            pass
        return

    last_sent: dict[str, int] = {}

    async def pump() -> None:
        """Write queued broadcasts to the socket, in seq order, forever.

        Replay and live publishes can overlap during the handshake, so skip any
        frame the client has already been sent for that room.
        """
        while True:
            msg = await outbox.get()
            room = msg.get("room")
            seq = int(msg.get("seq") or 0)
            if room and seq:
                if seq <= last_sent.get(room, 0):
                    continue
                last_sent[room] = seq
            await ws.send_text(bus.encode(msg))

    sender = asyncio.create_task(pump())

    # ---- steady state: drain client pings; server pushes via the bus ---------
    try:
        while True:
            text = await ws.receive_text()
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "ping":
                await ws.send_text(json.dumps({"type": "pong"}))
            elif msg.get("type") == "sync":
                # explicit catch-up request after a gap
                for room in rooms:
                    for missed in bus.replay(room, int(msg.get("last_seqs", {}).get(room, 0))):
                        await ws.send_text(bus.encode(missed))
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        try:
            await sender
        except (asyncio.CancelledError, Exception):
            pass
        for room in rooms:
            bus.leave(room, send)
