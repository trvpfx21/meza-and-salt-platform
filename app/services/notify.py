"""In-app notifications.

Two delivery shapes:
* `notify_user`   — a row for one person (rider offer, customer status change)
* `notify_branch` — one row for a branch (user_id NULL), read by every staff
  member of that branch at query time. That keeps a single insert for
  "new order" instead of one per cashier on shift.

Rows are added to the caller's session (so a rolled-back action leaves no
notification behind) while the WebSocket event is published immediately, so an
open dashboard shows the bell without polling. Callers commit.
"""
from sqlalchemy.orm import Session

from app.models.misc import Notification
from app.services.bus import bus


def _publish(room: str, n: Notification) -> None:
    bus.publish(room, "notification", {
        "notification_id": n.id,
        "topic": n.topic,
        "title": n.title,
        "body": n.body,
        "data": n.data or {},
    })


def notify_user(db: Session, user_id: int, topic: str, title: str, body: str,
                data: dict | None = None) -> Notification:
    n = Notification(user_id=user_id, topic=topic, title=title, body=body,
                     data=data or {})
    db.add(n)
    db.flush()
    _publish(f"user:{user_id}", n)
    return n


def notify_branch(db: Session, branch_id: int, topic: str, title: str, body: str,
                  data: dict | None = None) -> Notification:
    n = Notification(user_id=None, branch_id=branch_id, topic=topic, title=title,
                     body=body, data=data or {})
    db.add(n)
    db.flush()
    _publish(f"branch:{branch_id}", n)
    return n
