"""In-process realtime bus: rooms + per-room monotonic seq + replay.

ADR: Postgres is authoritative; this bus only fans out what the DB already recorded
(order_events carry the durable seq). Multi-process deployments swap this for a
Redis pub/sub adapter with the same interface — single-process dev/test uses this.
"""
import json
import logging
from collections import defaultdict, deque

log = logging.getLogger("realtime.bus")


class Bus:
    def __init__(self, replay_limit: int = 500):
        self._rooms: dict[str, set] = defaultdict(set)          # room -> {send coroutine}
        self._seq: dict[str, int] = defaultdict(int)            # room -> last seq
        self._log: dict[str, deque] = defaultdict(lambda: deque(maxlen=replay_limit))  # room -> [(seq, payload)]

    def join(self, room: str, send) -> None:
        self._rooms[room].add(send)

    def leave(self, room: str, send) -> None:
        self._rooms[room].discard(send)

    def replay(self, room: str, last_seq: int) -> list[dict]:
        """Events with seq > last_seq (reconnect recovery)."""
        return [p for s, p in self._log[room] if s > last_seq]

    def publish(self, room: str, event: str, data: dict) -> int:
        self._seq[room] += 1
        seq = self._seq[room]
        msg = {"room": room, "event": event, "seq": seq, "data": data}
        self._log[room].append((seq, msg))
        dead = []
        for send in list(self._rooms[room]):
            # `send` is a plain thread-safe callable that enqueues onto the
            # subscriber's own socket loop. It must never be awaited here:
            # publishers run in worker threads (sync endpoints, Celery workers).
            try:
                send(msg)
            except Exception:  # disconnected socket: drop subscriber
                dead.append(send)
        for send in dead:
            self._rooms[room].discard(send)
        return seq

    @staticmethod
    def encode(msg: dict) -> str:
        return json.dumps(msg, default=str)


bus = Bus()
