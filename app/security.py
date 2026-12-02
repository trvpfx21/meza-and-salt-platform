import base64
import hashlib
import hmac
import os
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.errors import ApiError

PBKDF2_ITERATIONS = 200_000
ALGORITHM = "HS256"


class Role:
    OWNER = "owner"
    BRANCH_MANAGER = "branch_manager"
    BRANCH_STAFF = "branch_staff"  # KDS / POS operators
    CUSTOMER = "customer"
    RIDER = "rider"


STAFF_ROLES = {Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF}


# --- password hashing (stdlib PBKDF2; no external service) -------------------
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2${PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt_b64, dk_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(iters))
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


# --- tokens -------------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(UTC)


def create_token(sub: str, token_type: str, ttl_seconds: int, role: str, branch_id: int | None) -> str:
    payload = {
        "sub": sub,
        "type": token_type,
        "role": role,
        "branch_id": branch_id,
        "jti": uuid.uuid4().hex,
        "iat": int(_now().timestamp()),
        "exp": int((_now() + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return jwt.encode(payload, get_settings().jwt_secret, algorithm=ALGORITHM)


def create_access_token(user) -> str:
    return create_token(
        str(user.id), "access", get_settings().jwt_access_ttl_min * 60, user.role, user.branch_id
    )


def create_refresh_token(user) -> str:
    return create_token(
        str(user.id), "refresh", get_settings().jwt_refresh_ttl_days * 86400, user.role, user.branch_id
    )


def decode_token(token: str, expected_type: str) -> dict:
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "token_expired", "Session expired. Sign in again.")
    except jwt.InvalidTokenError:
        raise ApiError(401, "token_invalid", "Invalid credentials.")
    if payload.get("type") != expected_type:
        raise ApiError(401, "token_invalid", "Invalid credentials.")
    return payload


def get_current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    from app.models.auth import User

    if not authorization or not authorization.lower().startswith("bearer "):
        raise ApiError(401, "auth_required", "Missing bearer token.")
    payload = decode_token(authorization.split(" ", 1)[1], "access")
    user = db.get(User, int(payload["sub"]))
    if user is None or not user.is_active:
        raise ApiError(401, "account_unavailable", "Account is unavailable.")
    return user


def require_roles(*roles: str):
    def checker(user=Depends(get_current_user)):
        if user.role not in roles:
            raise ApiError(403, "forbidden", "Insufficient permission.")
        return user

    return checker


def assert_branch_scope(user, branch_id: int | None) -> None:
    """Branch isolation: staff may only act on their own branch; owner sees all.

    branch_id=None means 'owner-wide scope' and is allowed for owners only.
    """
    if user.role == Role.OWNER:
        return
    if branch_id is None or user.branch_id is None or int(branch_id) != int(user.branch_id):
        raise ApiError(403, "branch_scope", "Cross-branch access denied.")
