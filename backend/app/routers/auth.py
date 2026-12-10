from __future__ import annotations

import jwt

import re
import secrets
import threading
import time
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import AuditLog, Tenant, User
from ..security import Ctx, create_token, current_ctx, ensure_company_open, hash_password, require_roles, verify_password, client_ip

router = APIRouter(prefix="/api/auth", tags=["auth"])

ROLES = ["admin", "presales", "architect", "finance", "delivery", "viewer"]
DEFAULT_SETTINGS = {"target_margin": 28, "min_margin": 18, "travel_pct": 6, "hide_employee_names": True, "default_confidential": True}


class RegisterIn(BaseModel):
    company_name: str = Field(min_length=2, max_length=200)
    industry: str = ""
    website: str = ""
    headquarters: str = ""
    name: str = Field(min_length=2, max_length=200)
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    kind: str = "vendor"  # vendor: a company that bids; buyer: an organisation that issues RFPs


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class InviteIn(BaseModel):
    name: str
    email: EmailStr
    role: str = "presales"
    password: str = ""  # empty: the person signs in with Google only
    unit_ids: list[str] = Field(default_factory=list, max_length=50)  # COE / BU groups to put the person in


class GoogleIn(BaseModel):
    credential: str = Field(min_length=20)
    company_name: str = ""
    industry: str = ""
    headquarters: str = ""
    kind: str = "vendor"


def _mask(email: str) -> str:
    """An email as security events show it when it matched no account: enough to spot a pattern, not to read it in full."""
    name, _, dom = (email or "").lower().partition("@")
    return f"{name[:2]}***@{dom}" if dom else "***"


def _signin_event(db: Session, action: str, u: User | None, email: str, ip: str, **detail) -> None:
    """Security events for the platform console. Kept short: who, what, from which network, when. Never passwords."""
    db.add(AuditLog(tenant_id=u.tenant_id if u else "", user=u.email if u else _mask(email), action=action,
                    target=ip[:60], detail={k: v for k, v in detail.items() if v}))
    db.commit()


def _signed_in(db: Session, u: User, method: str, ip: str = "") -> dict:
    t = db.get(Tenant, u.tenant_id)
    ensure_company_open(t)
    _signin_event(db, "auth.sign_in", u, u.email, ip, method=method)
    return {"token": create_token(u), "user": user_out(u, t)}


def user_out(u: User, t: Tenant) -> dict:
    from ..services import ai_settings, workspace_features as features
    return {"id": u.id, "name": u.name, "email": u.email, "role": u.role, "owner": bool(u.is_owner), "sso": bool(u.google_sub or u.ms_oid),
            "platform_admin": ai_settings.is_platform_admin(u.email),
            "tenant": {"id": t.id, "name": t.name, "slug": t.slug, "onboarding": t.onboarding or {}, "kind": t.kind or "vendor",
                       "disabled_features": features.disabled(t.settings)}}


def _slug(db: Session, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "company"
    slug, i = base, 1
    while db.scalar(select(func.count()).select_from(Tenant).where(Tenant.slug == slug)):
        i += 1
        slug = f"{base}-{i}"
    return slug


def _unusable_password() -> str:
    """For accounts that only sign in with Google: a hash no typed password can ever match."""
    return hash_password(secrets.token_urlsafe(48))


def create_tenant(db: Session, data: RegisterIn) -> tuple[Tenant, User]:
    if db.scalar(select(User).where(func.lower(User.email) == data.email.lower())):
        raise HTTPException(409, "An account with this email already exists. Sign in instead.")
    t = Tenant(name=data.company_name.strip(), slug=_slug(db, data.company_name), industry=data.industry, website=data.website,
               headquarters=data.headquarters, settings=dict(DEFAULT_SETTINGS), onboarding={},
               kind="vendor")  # every workspace is a bidding company (the buyer side was retired)
    db.add(t)
    db.flush()
    u = User(tenant_id=t.id, email=data.email.lower(), name=data.name.strip(), role="admin", password_hash=hash_password(data.password),
             is_owner=True)  # whoever creates the workspace is its super admin
    db.add(u)
    db.commit()
    return t, u


@router.post("/register")
def register(data: RegisterIn, request: Request, db: Session = Depends(get_db)):
    t, u = create_tenant(db, data)
    _signin_event(db, "auth.register", u, u.email, client_ip(request), method="password")
    return {"token": create_token(u), "user": user_out(u, t)}


# --------------------------------------------------------------------------- sign-in attempt limit
_fail_lock = threading.Lock()
_failures: dict[str, deque] = {}


def _recent_failures(key: str) -> deque:
    window = settings.login_window_minutes * 60
    q = _failures.setdefault(key, deque())
    while q and time.monotonic() - q[0] > window:
        q.popleft()
    return q


def _check_login_allowed(keys: list[str]) -> None:
    with _fail_lock:
        # per email: the configured limit; per network address a looser one, so one office behind a shared address
        # isn't locked out by a single colleague's typos
        if any(len(_recent_failures(k)) >= settings.login_max_failures * (5 if k.startswith("ip:") else 1) for k in keys):
            raise HTTPException(429, f"Too many failed sign-ins. Wait {settings.login_window_minutes} minutes and try again, "
                                     "or sign in with Google.")


def _note_login_failure(keys: list[str]) -> None:
    with _fail_lock:
        for k in keys:
            _recent_failures(k).append(time.monotonic())
        if len(_failures) > 10000:  # keep memory bounded
            for k in [k for k, q in _failures.items() if not q][:5000]:
                _failures.pop(k, None)


@router.post("/login")
def login(data: LoginIn, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    keys = [f"email:{data.email.lower()}", f"ip:{ip}"]
    u = db.scalar(select(User).where(func.lower(User.email) == data.email.lower()))
    try:
        _check_login_allowed(keys)
    except HTTPException:
        _signin_event(db, "auth.locked_out", u, data.email, ip)
        raise
    if not u or not verify_password(data.password, u.password_hash):
        _note_login_failure(keys)
        _signin_event(db, "auth.sign_in_failed", u, data.email, ip, reason="unknown email" if not u else "wrong password")
        raise HTTPException(401, "Email or password is incorrect.")
    if not u.is_active:
        _signin_event(db, "auth.sign_in_failed", u, u.email, ip, reason="account disabled")
        raise HTTPException(403, "This account is disabled. Ask your company admin to re-enable it.")
    return _signed_in(db, u, "password", ip)


@router.get("/config")
def auth_config():
    """What the sign-in page offers. The client ID is public by design (it is embedded in every Google button)."""
    from ..services import llm
    notice = llm.notice()  # the signed-in company's own AI key decides; signed out, the server default does
    from ..services import notify
    return {"google_client_id": settings.google_client_id or None, "google_domains": settings.google_allowed_domains, "notice": notice,
            "ms_client_id": settings.ms_client_id or None, "ms_tenant_id": settings.ms_tenant_id if settings.ms_client_id else None,
            "email_notifications": notify.enabled()}


# --------------------------------------------------------------------------- AI engine (server-wide)
@router.get("/ai-config")
def get_ai_config(ctx: Ctx = Depends(current_ctx)):
    from ..services import ai_settings
    return ai_settings.view(ai_settings.is_platform_admin(ctx.user.email))


def _platform_admin(ctx: Ctx) -> None:
    from ..services import ai_settings
    if not ai_settings.is_platform_admin(ctx.user.email):
        raise HTTPException(403, "Only the server's platform admins (PLATFORM_ADMINS) can change the AI engine: it is shared by every company here.")


@router.put("/ai-config")
def save_ai_config(body: dict, ctx: Ctx = Depends(current_ctx)):
    from ..services import ai_settings
    _platform_admin(ctx)
    try:
        ai_settings.save(body, ctx.user.email)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ctx.audit("ai.config.update", str(body.get("provider", "")))
    ctx.db.commit()
    return ai_settings.view(True)


@router.delete("/ai-config")
def reset_ai_config(ctx: Ctx = Depends(current_ctx)):
    from ..services import ai_settings
    _platform_admin(ctx)
    ai_settings.reset()
    ctx.audit("ai.config.reset", "")
    ctx.db.commit()
    return ai_settings.view(True)


@router.post("/ai-config/test")
def test_ai_config(ctx: Ctx = Depends(current_ctx)):
    from ..services import ai_settings
    _platform_admin(ctx)
    return ai_settings.test()


def verify_google(credential: str) -> dict:
    if not settings.google_client_id:
        raise HTTPException(400, "Google sign-in isn't set up on this server. Add GOOGLE_CLIENT_ID to backend/.env.")
    try:
        from google.auth.transport import requests as grequests
        from google.oauth2 import id_token
        info = id_token.verify_oauth2_token(credential, grequests.Request(), settings.google_client_id, clock_skew_in_seconds=10)
    except ValueError:
        raise HTTPException(401, "Google sign-in couldn't be verified. Try again.")
    except Exception:
        raise HTTPException(503, "Couldn't reach Google to verify the sign-in. Check the internet connection and try again.")
    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(401, "Google sign-in couldn't be verified. Try again.")
    if not info.get("email") or not info.get("email_verified"):
        raise HTTPException(401, "This Google account has no verified email address.")
    email = info["email"].lower()
    if settings.google_allowed_domains and email.split("@")[-1] not in settings.google_allowed_domains:
        raise HTTPException(403, f"Sign in with your {' or '.join('@' + d for d in settings.google_allowed_domains)} Google account.")
    return {"sub": info["sub"], "email": email, "name": info.get("name") or email.split("@")[0]}


_ms_jwks = None


class MicrosoftIn(GoogleIn):
    nonce: str = Field(min_length=16, max_length=200)  # the one-time value the browser put in the sign-in request


def verify_microsoft(credential: str, nonce: str) -> dict:
    """Check a Microsoft Entra ID token from the browser: Microsoft's signature, our app as audience, and the allowed tenant."""
    global _ms_jwks
    if not settings.ms_client_id:
        raise HTTPException(400, "Microsoft sign-in isn't set up on this server. Add MS_CLIENT_ID to backend/.env.")
    try:
        if _ms_jwks is None:
            _ms_jwks = jwt.PyJWKClient("https://login.microsoftonline.com/common/discovery/v2.0/keys", cache_keys=True, lifespan=86400)
        key = _ms_jwks.get_signing_key_from_jwt(credential).key
        info = jwt.decode(credential, key, algorithms=["RS256"], audience=settings.ms_client_id, leeway=10,
                          options={"verify_iss": False})  # issuer depends on the person's tenant: checked below
    except jwt.PyJWTError:
        raise HTTPException(401, "Microsoft sign-in couldn't be verified. Try again.")
    except Exception:
        raise HTTPException(503, "Couldn't reach Microsoft to verify the sign-in. Check the internet connection and try again.")
    tid = info.get("tid", "")
    if info.get("nonce") != nonce:  # this token was issued for this browser's sign-in, not replayed from elsewhere
        raise HTTPException(401, "Microsoft sign-in couldn't be verified. Try again.")
    if info.get("iss") != f"https://login.microsoftonline.com/{tid}/v2.0":
        raise HTTPException(401, "Microsoft sign-in couldn't be verified. Try again.")
    if tid == "9188040d-6c67-4c5b-b112-36a304b66dad":  # personal Microsoft accounts (outlook.com, hotmail.com)
        raise HTTPException(403, "Sign in with your work Microsoft account.")
    if settings.ms_tenant_id not in ("organizations", "common") and tid != settings.ms_tenant_id:
        raise HTTPException(403, "This Microsoft account isn't from your organisation's directory.")
    email = (info.get("email") or info.get("preferred_username") or "").lower()
    if "@" not in email:
        raise HTTPException(401, "This Microsoft account has no email address.")
    if settings.ms_allowed_domains and email.split("@")[-1] not in settings.ms_allowed_domains:
        raise HTTPException(403, f"Sign in with your {' or '.join('@' + d for d in settings.ms_allowed_domains)} Microsoft account.")
    return {"sub": info.get("oid") or info.get("sub"), "email": email, "name": info.get("name") or email.split("@")[0]}


@router.post("/microsoft")
def microsoft_sign_in(data: MicrosoftIn, db: Session = Depends(get_db)):
    """Sign in with a Microsoft ID token. Same rules as Google: match on Microsoft id, then email; new people pick a company."""
    m = verify_microsoft(data.credential, data.nonce)
    u = db.scalar(select(User).where(User.ms_oid == m["sub"])) or db.scalar(select(User).where(func.lower(User.email) == m["email"]))
    if u:
        if not u.is_active:
            raise HTTPException(403, "This account is disabled. Ask your company admin to re-enable it.")
        if not u.ms_oid:
            u.ms_oid = m["sub"]
            db.commit()
        return _signed_in(db, u, "microsoft")
    if not data.company_name.strip():
        return {"needs_company": True, "email": m["email"], "name": m["name"]}
    reg = RegisterIn(company_name=data.company_name, industry=data.industry, headquarters=data.headquarters, kind=data.kind, name=m["name"], email=m["email"],
                     password="x" * 8)
    t, u = create_tenant(db, reg)
    u.password_hash, u.ms_oid = _unusable_password(), m["sub"]
    db.commit()
    return {"token": create_token(u), "user": user_out(u, t)}


@router.post("/google")
def google_sign_in(data: GoogleIn, db: Session = Depends(get_db)):
    """Sign in with a Google ID token. Existing accounts match on Google id, then on verified email.
    A new person gets {needs_company: true} back, and is asked for a company name to create a workspace."""
    g = verify_google(data.credential)
    u = db.scalar(select(User).where(User.google_sub == g["sub"])) or db.scalar(select(User).where(func.lower(User.email) == g["email"]))
    if u:
        if not u.is_active:
            raise HTTPException(403, "This account is disabled. Ask your company admin to re-enable it.")
        if not u.google_sub:
            u.google_sub = g["sub"]
            db.commit()
        return _signed_in(db, u, "google")
    if not data.company_name.strip():
        return {"needs_company": True, "email": g["email"], "name": g["name"]}
    reg = RegisterIn(company_name=data.company_name, industry=data.industry, headquarters=data.headquarters, kind=data.kind, name=g["name"], email=g["email"],
                     password="x" * 8)
    t, u = create_tenant(db, reg)
    u.password_hash, u.google_sub = _unusable_password(), g["sub"]
    db.commit()
    return {"token": create_token(u), "user": user_out(u, t)}


@router.get("/me")
def me(ctx: Ctx = Depends(current_ctx)):
    return user_out(ctx.user, ctx.tenant)


@router.get("/me/prefs")
def my_prefs(ctx: Ctx = Depends(current_ctx)):
    from ..services import notify
    p = ctx.user.prefs or {}
    return {"email_enabled": notify.enabled(), "email": ctx.user.email,
            "emails": [{"key": k, "label": label, "on": p.get(f"email_{k}", True)} for k, label in notify.KINDS.items()]}


@router.put("/me/prefs")
def save_my_prefs(body: dict, ctx: Ctx = Depends(current_ctx)):
    from ..services import notify
    p = dict(ctx.user.prefs or {})
    for k in notify.KINDS:
        if k in (body.get("emails") or {}):
            p[f"email_{k}"] = bool(body["emails"][k])
    ctx.user.prefs = p
    ctx.db.commit()
    return my_prefs(ctx)


@router.get("/users")
def list_users(ctx: Ctx = Depends(current_ctx)):
    from .org import units_by_user
    rows = ctx.db.scalars(select(User).where(User.tenant_id == ctx.tenant_id).order_by(User.created_at)).all()
    groups = units_by_user(ctx.db, ctx.tenant_id)
    return [{"id": u.id, "name": u.name, "email": u.email, "role": u.role, "active": u.is_active, "owner": bool(u.is_owner),
             "units": groups.get(u.id, [])} for u in rows]


@router.post("/users")
def invite(data: InviteIn, ctx: Ctx = Depends(require_roles())):
    if data.role not in ROLES:
        raise HTTPException(400, f"Role must be one of: {', '.join(ROLES)}.")
    if ctx.db.scalar(select(User).where(func.lower(User.email) == data.email.lower())):
        raise HTTPException(409, "A user with this email already exists.")
    if data.password and len(data.password) < 8:
        raise HTTPException(400, "Passwords need at least 8 characters. Leave it empty if they'll sign in with Google.")
    u = User(tenant_id=ctx.tenant_id, email=data.email.lower(), name=data.name, role=data.role,
             password_hash=hash_password(data.password) if data.password else _unusable_password())
    ctx.db.add(u)
    ctx.db.flush()
    if data.unit_ids:
        from .org import set_user_units
        set_user_units(ctx, u.id, data.unit_ids)
    ctx.audit("user.invite", data.email, role=data.role)
    ctx.db.commit()
    return {"id": u.id}


@router.delete("/users/{uid}")
def remove_user(uid: str, ctx: Ctx = Depends(require_roles())):
    """Remove a person from the company for good. Deals, comments and notes they made stay (their name stays on them as text)."""
    from sqlalchemy import delete as sqldelete
    from ..models import McpToken, OAuthCode, OrgMember, OrgUnit
    u = ctx.db.get(User, uid)
    if not u or u.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "User not found.")
    if u.id == ctx.user.id:
        raise HTTPException(400, "You can't remove yourself.")
    if u.is_owner:
        raise HTTPException(403, "The super admin can't be removed. The super admin can hand the role to someone else first.")
    if u.role == "admin" and u.is_active and not ctx.db.scalar(select(func.count()).select_from(User).where(
            User.tenant_id == ctx.tenant_id, User.role == "admin", User.is_active.is_(True), User.id != u.id)):
        raise HTTPException(400, "Every company needs at least one active admin.")
    ctx.db.execute(sqldelete(McpToken).where(McpToken.user_id == u.id))
    ctx.db.execute(sqldelete(OAuthCode).where(OAuthCode.user_id == u.id))
    ctx.db.execute(sqldelete(OrgMember).where(OrgMember.user_id == u.id))
    for g in ctx.db.scalars(select(OrgUnit).where(OrgUnit.tenant_id == ctx.tenant_id, OrgUnit.lead_user_id == u.id)):
        g.lead_user_id = ""
    ctx.audit("user.remove", u.email)
    ctx.db.delete(u)
    ctx.db.commit()
    return {"ok": True}


@router.post("/users/{uid}/make-owner")
def make_owner(uid: str, ctx: Ctx = Depends(require_roles())):
    """The super admin hands the super admin role to another active person in the company (who becomes an admin)."""
    if not ctx.user.is_owner:
        raise HTTPException(403, "Only the super admin can hand over the super admin role.")
    u = ctx.db.get(User, uid)
    if not u or u.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "User not found.")
    if u.id == ctx.user.id:
        return {"ok": True}
    if not u.is_active:
        raise HTTPException(400, "Reactivate this person first.")
    transfer_owner(ctx.db, ctx.tenant_id, u)
    ctx.audit("user.owner_transfer", u.email, before=ctx.user.email, after=u.email)
    ctx.db.commit()
    return {"ok": True}


def transfer_owner(db: Session, tid: str, to: User) -> None:
    for x in db.scalars(select(User).where(User.tenant_id == tid, User.is_owner.is_(True))):
        x.is_owner = False  # the previous super admin stays an admin
    to.is_owner, to.role = True, "admin"


def ensure_owners(db: Session) -> int:
    """Workspaces made before super admins existed: the earliest admin (an active one if there is one) becomes super admin."""
    owned = set(db.scalars(select(User.tenant_id).where(User.is_owner.is_(True))))
    n = 0
    for (tid,) in db.execute(select(Tenant.id)):
        if tid in owned:
            continue
        u = db.scalars(select(User).where(User.tenant_id == tid, User.role == "admin")
                       .order_by(User.is_active.desc(), User.created_at)).first()
        if u:
            u.is_owner, n = True, n + 1
    db.commit()
    return n


@router.patch("/users/{uid}")
def update_user(uid: str, body: dict, ctx: Ctx = Depends(require_roles())):
    u = ctx.db.get(User, uid)
    if not u or u.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "User not found.")
    if u.is_owner and (("role" in body and body["role"] != "admin") or ("active" in body and not body["active"])):
        raise HTTPException(403, "The super admin can't be demoted or disabled. The super admin can hand the role to someone else first."
                            if u.id == ctx.user.id else "Nobody can demote or disable the super admin.")
    losing_admin = u.role == "admin" and u.is_active and (
        ("role" in body and body["role"] != "admin") or ("active" in body and not body["active"]))
    if losing_admin:
        others = ctx.db.scalar(select(func.count()).select_from(User).where(
            User.tenant_id == ctx.tenant_id, User.role == "admin", User.is_active.is_(True), User.id != u.id))
        if not others:
            raise HTTPException(400, "Every company needs at least one active admin. Make someone else an admin first.")
    if "role" in body:
        if body["role"] not in ROLES:
            raise HTTPException(400, "Unknown role.")
        if body["role"] != u.role:
            ctx.audit("user.role_change", u.email, before=u.role, after=body["role"])
        u.role = body["role"]
    if "active" in body:
        if u.id == ctx.user.id:
            raise HTTPException(400, "You can't disable your own account.")
        if bool(body["active"]) != u.is_active:
            ctx.audit("user.enable" if body["active"] else "user.disable", u.email)
        u.is_active = bool(body["active"])
    ctx.db.commit()
    return {"ok": True}
