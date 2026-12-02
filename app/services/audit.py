"""Accountability log: one row per privileged action, written in the caller's
transaction so it can never describe a change that was rolled back.

Kept in a service module (not a router) because orders, dispatch and admin
all write to it; importing the router from those places would be circular.
"""
from sqlalchemy.orm import Session

from app.models.auth import User
from app.models.misc import AuditLog


def record(db: Session, actor: User | None, action: str, entity: str,
           entity_id: str | int | None, branch_id: int | None = None,
           data: dict | None = None) -> AuditLog:
    row = AuditLog(
        actor_id=actor.id if actor else None,
        actor_role=actor.role if actor else "system",
        action=action,
        entity=entity,
        entity_id=str(entity_id) if entity_id is not None else None,
        branch_id=branch_id,
        before_after=data,
    )
    db.add(row)
    return row
