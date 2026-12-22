import hashlib
import hmac
import ipaddress
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.security import (
    expiration,
    hash_password,
    issue_token,
    token_hash,
    verify_password,
)
from backend.app.models import ApiRateLimit, AuthToken, User, UserProfile
from backend.app.services.profiles import (
    CITY_COORDINATES,
    DIETS,
    normalize_city,
    persist_allergens,
    validate_allergen_records,
    validate_allergens,
)

router = APIRouter()
bearer = HTTPBearer(auto_error=False)


class ProfilePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str | None = None
    diet: str
    allergens: list[str]
    city: str
    budget: int

    @field_validator("diet")
    @classmethod
    def check_diet(cls, value):
        if value not in DIETS:
            raise ValueError("unsupported diet")
        return value

    @field_validator("allergens", mode="before")
    @classmethod
    def check_allergens(cls, value):
        return validate_allergens(value) and value or value

    @field_validator("budget", mode="before")
    @classmethod
    def check_budget(cls, value):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
            or value > 92233720368547758
        ):
            raise ValueError("budget must be a positive integer within paise storage range")
        return value

    @field_validator("city")
    @classmethod
    def check_city(cls, value):
        return normalize_city(value)


class EvalPayload(ProfilePayload):
    address: str | None = None


class Registration(ProfilePayload):
    email: str
    password: str = Field(min_length=12, max_length=1024)
    address: str = Field(min_length=1)


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    password: str


def _profile_values(payload):
    lat, lng = CITY_COORDINATES[payload.city]
    return dict(
        address=payload.address,
        city=payload.city,
        diet=payload.diet,
        default_budget_paise=payload.budget * 100,
        latitude=lat,
        longitude=lng,
    )


def _new_token(db, user, hours):
    raw, digest = issue_token()
    db.add(AuthToken(user_id=user.id, token_hash=digest, expires_at=expiration(hours)))
    return raw


def _client_key(request: Request) -> str:
    if settings.trusted_proxy_provider == "vercel":
        # Only trust Vercel-managed headers when explicitly deployed behind Vercel Edge.
        # Prefer x-vercel-forwarded-for because it resists upstream proxy overwrites.
        raw = request.headers.get("x-vercel-forwarded-for")
        if raw is None:
            raw = request.headers.get("x-real-ip")
        if raw is not None:
            candidate = raw.split(",")[-1].strip()
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                pass
    peer = request.client.host if request.client else "unknown"
    try:
        return str(ipaddress.ip_address(peer))
    except ValueError:
        return peer


def _rate_limit(db: Session, request: Request, endpoint: str, limit: int):
    client_key = _client_key(request)
    key_hash = hmac.new(
        settings.rate_limit_hmac_secret.encode(), client_key.encode(), hashlib.sha256
    ).hexdigest()
    now = datetime.now(UTC)
    window = now.replace(
        second=(now.second // settings.rate_limit_window_seconds)
        * settings.rate_limit_window_seconds,
        microsecond=0,
    )
    stmt = insert(ApiRateLimit).values(
        endpoint=endpoint, client_key_hash=key_hash, window_start=window, request_count=1
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[
            ApiRateLimit.endpoint,
            ApiRateLimit.client_key_hash,
            ApiRateLimit.window_start,
        ],
        set_={"request_count": ApiRateLimit.request_count + 1},
    ).returning(ApiRateLimit.request_count)
    count = db.execute(stmt).scalar_one()
    db.commit()
    if count > limit:
        raise HTTPException(429, "Rate limit exceeded")


def current_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})
    token = db.scalar(
        select(AuthToken).where(AuthToken.token_hash == token_hash(credentials.credentials))
    )
    now = datetime.now(UTC)
    if (
        token is None
        or token.revoked_at is not None
        or token.expires_at <= now
        or token.user.account_status != "active"
    ):
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})
    token.last_used_at = now
    return token


@router.post("/api/eval/token")
def eval_token(payload: EvalPayload, request: Request, db: Session = Depends(get_db)):
    _rate_limit(db, request, "eval_token", settings.eval_rate_limit)
    user = User(account_status="active")
    db.add(user)
    try:
        db.flush()
        db.add(UserProfile(user_id=user.id, **_profile_values(payload)))
        persist_allergens(db, user.id, payload.allergens)
        raw = _new_token(db, user, settings.eval_token_lifetime_hours)
        db.commit()
        return {"token": raw}
    except Exception:
        db.rollback()
        raise


@router.post("/api/v1/auth/register", status_code=201)
def register(payload: Registration, request: Request, db: Session = Depends(get_db)):
    _rate_limit(db, request, "auth", settings.auth_rate_limit)
    email = payload.email.strip().casefold()
    user = User(email=email, password_hash=hash_password(payload.password), account_status="active")
    db.add(user)
    try:
        db.flush()
        db.add(UserProfile(user_id=user.id, **_profile_values(payload)))
        persist_allergens(db, user.id, payload.allergens)
        db.commit()
        return {"id": str(user.id), "email": email}
    except Exception as exc:
        db.rollback()
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise HTTPException(409, "Account already exists") from None
        raise


@router.post("/api/v1/auth/login")
def login(payload: Login, request: Request, db: Session = Depends(get_db)):
    _rate_limit(db, request, "auth", settings.auth_rate_limit)
    user = db.scalar(select(User).where(User.email == payload.email.strip().casefold()))
    if (
        user is None
        or user.account_status != "active"
        or not verify_password(payload.password, user.password_hash or "")
    ):
        raise HTTPException(401, "Invalid email or password")
    raw = _new_token(db, user, settings.token_lifetime_hours)
    db.commit()
    return {"token": raw}


@router.post("/api/v1/auth/logout", status_code=204)
def logout(auth: AuthToken = Depends(current_auth), db: Session = Depends(get_db)):
    auth.revoked_at = datetime.now(UTC)
    db.commit()


@router.get("/api/v1/me")
def me(auth: AuthToken = Depends(current_auth), db: Session = Depends(get_db)):
    user = db.get(User, auth.user_id)
    profile = user.profile
    try:
        allergen_inputs = validate_allergen_records(db, user.id)
    except ValueError:
        raise HTTPException(500, "Inconsistent allergen profile") from None
    return {
        "id": str(user.id),
        "email": user.email,
        "address": profile.address,
        "city": profile.city,
        "diet": profile.diet,
        "default_budget_paise": profile.default_budget_paise,
        "allergens": [
            {
                "raw_value": a.raw_value,
                "resolution_status": a.resolution_status,
                "canonical": sorted(m.canonical_allergen for m in a.matches),
            }
            for a in allergen_inputs
        ],
    }


@router.get("/health/live")
def live():
    return {"status": "live"}


@router.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    try:
        db.execute(select(func.now())).scalar_one()
    except Exception:
        raise HTTPException(503, "Database unavailable") from None
    return {"status": "ready"}
