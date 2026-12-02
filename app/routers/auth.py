import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.auth import User
from app.security import (
    Role,
    create_access_token,
    create_refresh_token,
    decode_token,
    get_current_user,
    hash_password,
    verify_password,
)
from app.services.state_machine import now_utc

router = APIRouter(prefix="/api/auth", tags=["auth"])

# --- OTP (stub adapter; provider TBD per docs/01 & roadmap M6) ---------------
_OTP_TTL_MIN = 5
_pending_otps: dict[str, tuple[str, datetime]] = {}  # msisdn -> (code, expiry); single-process dev


def _valid_email(v: str) -> str:
    v = v.strip().lower()
    if "@" not in v or "." not in v.split("@")[-1] or len(v) < 5:
        raise ValueError("invalid email address")
    return v


class RegisterIn(BaseModel):
    email: str
    full_name: str = Field(min_length=2, max_length=255)
    phone: str | None = Field(default=None, max_length=32)
    password: str = Field(min_length=8, max_length=128)

    _email = field_validator("email")(_valid_email)


class LoginIn(BaseModel):
    email: str
    password: str

    _email = field_validator("email")(_valid_email)


class RefreshIn(BaseModel):
    refresh_token: str


class OtpRequestIn(BaseModel):
    phone: str = Field(min_length=9, max_length=16)


class OtpVerifyIn(BaseModel):
    phone: str
    code: str = Field(min_length=4, max_length=8)


def _tokens(user: User) -> dict:
    return {
        "access_token": create_access_token(user),
        "refresh_token": create_refresh_token(user),
        "token_type": "bearer",
        "user": _public(user),
    }


def _public(u: User) -> dict:
    return {
        "id": u.id, "email": u.email, "phone": u.phone, "full_name": u.full_name,
        "role": u.role, "branch_id": u.branch_id, "is_active": u.is_active,
    }


@router.post("/register", status_code=201)
def register(payload: RegisterIn, db: Session = Depends(get_db)):
    exists = db.scalar(select(User).where(User.email == payload.email))
    if exists:
        raise ApiError(409, "email_taken", "An account with this email already exists.")
    user = User(
        email=payload.email, full_name=payload.full_name, phone=payload.phone,
        password_hash=hash_password(payload.password), role=Role.CUSTOMER, is_active=True,
    )
    db.add(user)
    db.flush()
    from app.models.misc import LoyaltyAccount

    db.add(LoyaltyAccount(user_id=user.id, points=0))
    db.commit()
    return _tokens(user)


@router.post("/login")
def login(payload: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == payload.email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise ApiError(401, "bad_credentials", "Incorrect email or password.")
    if not user.is_active:
        raise ApiError(403, "suspended", user.suspended_reason or "Account suspended.")
    user.last_login_at = now_utc()
    db.commit()
    return _tokens(user)


@router.post("/refresh")
def refresh(payload: RefreshIn, db: Session = Depends(get_db)):
    data = decode_token(payload.refresh_token, "refresh")
    user = db.get(User, int(data["sub"]))
    if user is None or not user.is_active:
        raise ApiError(401, "account_unavailable", "Account is unavailable.")
    return _tokens(user)


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    return _public(user)


@router.post("/sms/request-otp")
def request_otp(payload: OtpRequestIn):
    """SMS adapter interface (stub): replace with provider later; code never logged."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    _pending_otps[payload.phone] = (code, now_utc() + timedelta(minutes=_OTP_TTL_MIN))
    return {"ok": True, "note": "OTP dispatched via stub adapter", "dev_code": code if _dev() else None}


@router.post("/sms/verify-otp")
def verify_otp(payload: OtpVerifyIn, db: Session = Depends(get_db)):
    entry = _pending_otps.get(payload.phone)
    if entry is None:
        raise ApiError(401, "otp_expired", "Request a new code.")
    code, expiry = entry
    if expiry < now_utc() or not secrets.compare_digest(code, payload.code):
        raise ApiError(401, "otp_invalid", "Invalid or expired code.")
    del _pending_otps[payload.phone]
    user = db.scalar(select(User).where(User.phone == payload.phone))
    if user is None:
        raise ApiError(404, "no_account", "No account for this phone number.")
    if not user.is_active:
        raise ApiError(403, "suspended", user.suspended_reason or "Account suspended.")
    return _tokens(user)


def _dev() -> bool:
    from app.config import get_settings

    return get_settings().app_env != "production"
