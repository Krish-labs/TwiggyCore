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
from backend.app.models import ApiRateLimit, AuthToken, User
from backend.app.services.accounts import (
    DuplicateAccountError,
    InvalidCredentialsError,
    authenticate_login,
    create_eval_identity,
    register_identity,
    revoke_auth_token,
)
from backend.app.services.auth import authenticate_bearer_token
from backend.app.services.profiles import (
    DIETS,
    normalize_city,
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


def _client_key(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if settings.trusted_proxy_provider == "render":
        # Only a separately configured exact socket peer can establish that this
        # request arrived through Render's public Cloudflare ingress. Render
        # private-network traffic bypasses Cloudflare and may spoof these headers.
        try:
            peer_ip = ipaddress.ip_address(peer)
        except ValueError:
            peer_ip = None
        trusted_peers = {
            str(ipaddress.ip_address(value)) for value in settings.trusted_proxy_peer_ip_list
        }
        ray_values = request.headers.getlist("cf-ray")
        ray_valid = (
            len(ray_values) == 1
            and bool(ray_values[0])
            and ray_values[0] == ray_values[0].strip()
            and "," not in ray_values[0]
        )
        if peer_ip is not None and str(peer_ip) in trusted_peers and ray_valid:
            connecting_ips = request.headers.getlist("cf-connecting-ip")
            if len(connecting_ips) == 1:
                raw = connecting_ips[0]
                # The Cloudflare header is a single address, never a chain. Do
                # not trim or split it: unexpected forms fail closed to peer.
                if raw and raw == raw.strip() and "," not in raw:
                    try:
                        return str(ipaddress.ip_address(raw))
                    except ValueError:
                        pass
        try:
            return str(ipaddress.ip_address(peer))
        except ValueError:
            return peer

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
    token = authenticate_bearer_token(db, credentials.credentials, now=datetime.now(UTC))
    if token is None:
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})
    return token


@router.post("/api/eval/token")
def eval_token(payload: EvalPayload, request: Request, db: Session = Depends(get_db)):
    _rate_limit(db, request, "eval_token", settings.eval_rate_limit)
    _user, raw = create_eval_identity(db, payload)
    return {"token": raw}


@router.post("/api/v1/auth/register", status_code=201)
def register(payload: Registration, request: Request, db: Session = Depends(get_db)):
    _rate_limit(db, request, "auth", settings.auth_rate_limit)
    try:
        user = register_identity(db, payload)
    except DuplicateAccountError:
        raise HTTPException(409, "Account already exists") from None
    return {"id": str(user.id), "email": user.email}


@router.post("/api/v1/auth/login")
def login(payload: Login, request: Request, db: Session = Depends(get_db)):
    _rate_limit(db, request, "auth", settings.auth_rate_limit)
    try:
        _user, raw = authenticate_login(db, payload)
    except InvalidCredentialsError:
        raise HTTPException(401, "Invalid email or password") from None
    return {"token": raw}


@router.post("/api/v1/auth/logout", status_code=204)
def logout(auth: AuthToken = Depends(current_auth), db: Session = Depends(get_db)):
    revoke_auth_token(db, auth)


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
