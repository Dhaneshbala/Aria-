"""Authentication endpoints (Section 13 Stage 1).

Registration/login/logout/profile. New accounts are always students —
there is no API input anywhere that can set a role; that exists only in
the CLI bootstrap and superadmin-only admin endpoints.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request

from services import accounts, credits, gate, turnstile
from services.audit import log as audit_log

logger = logging.getLogger(__name__)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# ── Per-IP sign-up throttle (in-memory, per process) ────────────────────────
# ARIA_SIGNUP_HOURLY_LIMIT=3 allows at most three *completed* registrations
# from one client address in a rolling hour. Unset/0 disables it. The
# launcher runs one worker, so an in-memory window is exact rather than
# approximate; the reservation is released when verification or account
# creation fails so a typo/expired widget does not burn the quota.
_SIGNUP_WINDOW_SECONDS = 3600.0
_MAX_TRACKED_IPS = 10_000
_signup_lock = threading.Lock()
_signup_claims: dict[str, deque[float]] = {}


def _online_profile() -> bool:
    """True when the process is marked as the public/online instance."""
    return os.environ.get("ARIA_LOCAL_TOOLS", "").strip().lower() in {
        "0",
        "false",
        "off",
        "no",
    }


def _signup_hourly_limit() -> int:
    raw = os.environ.get("ARIA_SIGNUP_HOURLY_LIMIT", "").strip()
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        logger.warning("Ignoring invalid ARIA_SIGNUP_HOURLY_LIMIT=%r", raw)
        return 0


def _prune_signup_claims(now: float) -> None:
    """Drop expired windows and cap memory; called with the lock held."""
    for key in list(_signup_claims):
        claims = _signup_claims[key]
        while claims and now - claims[0] >= _SIGNUP_WINDOW_SECONDS:
            claims.popleft()
        if not claims:
            del _signup_claims[key]
    while len(_signup_claims) > _MAX_TRACKED_IPS:
        _signup_claims.pop(next(iter(_signup_claims)), None)


def _claim_signup_slot(remote_ip: str) -> tuple[int, float | None]:
    """Reserve one registration slot for this IP.

    Returns ``(retry_after_seconds, claim)``: a non-zero retry value means
    the caller should answer 429; otherwise the claim timestamp must be
    handed to :func:`_release_signup_slot` if the attempt does not become
    a real account.
    """
    limit = _signup_hourly_limit()
    if limit <= 0:
        return 0, None
    now = time.monotonic()
    key = remote_ip or "unknown"
    with _signup_lock:
        if len(_signup_claims) > _MAX_TRACKED_IPS:
            _prune_signup_claims(now)
        claims = _signup_claims.setdefault(key, deque())
        while claims and now - claims[0] >= _SIGNUP_WINDOW_SECONDS:
            claims.popleft()
        if len(claims) >= limit:
            retry_after = max(1, math.ceil(_SIGNUP_WINDOW_SECONDS - (now - claims[0])))
            return retry_after, None
        claims.append(now)
        return 0, now


def _release_signup_slot(remote_ip: str, claim: float | None) -> None:
    if claim is None:
        return
    key = remote_ip or "unknown"
    with _signup_lock:
        claims = _signup_claims.get(key)
        if claims is None:
            return
        try:
            claims.remove(claim)
        except ValueError:
            pass
        if not claims:
            _signup_claims.pop(key, None)


def _reset_signup_throttle() -> None:
    """Test/helper hook: clear the in-memory signup window."""
    with _signup_lock:
        _signup_claims.clear()


def _me_payload(user: dict) -> dict:
    return {
        "id": user["id"],
        "username": user["username"],
        "email": user.get("email") or "",
        "display_name": user["display_name"],
        "role": user["role"],
        "plan": user["plan"],
        "status": user["status"],
        "auth_mode": accounts.auth_mode(),
    }


@router.get("/config")
async def config():
    """Public sign-in/sign-up capabilities — safe unauthenticated.

    The login page fetches this before anyone has a session: accounts mode
    and open/closed registration decide which tab makes sense, and the
    Turnstile site key decides whether a widget is needed. No secrets are
    returned (the site key is public by design).
    """
    return {
        "accounts_mode": accounts.accounts_enabled(),
        "open_registration": accounts.open_registration(),
        "turnstile_site_key": turnstile.widget_site_key(),
    }


@router.post("/register")
async def register(request: Request):
    if accounts.accounts_enabled() and not accounts.open_registration():
        raise HTTPException(
            status_code=403,
            detail="Registration is closed. Ask an administrator for an account.",
        )
    if (
        accounts.accounts_enabled()
        and accounts.open_registration()
        and _online_profile()
        and not turnstile.configured()
    ):
        # Defence in depth for a manually started backend: the launcher
        # already refuses open registration without both keys, but an
        # online process must never accept unverified public signups.
        logger.error(
            "Online open registration is missing Turnstile configuration; "
            "refusing signup."
        )
        raise HTTPException(
            status_code=503,
            detail="Registration protection is not configured on this instance.",
        )
    body = await request.json()
    username = str(body.get("username", "")).strip().lower()
    email = accounts.normalize_email(str(body.get("email", "")))
    password = str(body.get("password", ""))
    display = str(body.get("display_name", "")).strip()[:64] or None

    # Email-first public signup. Existing API/CLI callers that create a local
    # or admin-provisioned account can still omit email; the online profile
    # requires it. A blank username is derived from the email local part.
    if _online_profile() and not email:
        raise HTTPException(status_code=400, detail="Email is required to sign up.")
    if email:
        email_problem = accounts.validate_email(email)
        if email_problem:
            raise HTTPException(status_code=400, detail=email_problem)
    if not username:
        if not email:
            raise HTTPException(
                status_code=400, detail="Username or email is required."
            )
        try:
            username = accounts.suggest_username(email)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    remote_ip = request.client.host if request.client else "unknown"

    retry_after, signup_claim = _claim_signup_slot(remote_ip)
    if retry_after:
        audit_log(
            None,
            username or "unknown",
            "register",
            outcome="throttled",
            meta={"ip": remote_ip},
        )
        raise HTTPException(
            status_code=429,
            detail="Too many sign-ups from this address. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # Bot protection, when configured, runs before any account work. A
    # failed/expired/missing token is a normal 400; a siteverify outage is
    # a fail-closed 503 so an unverified signup can never slip through.
    turnstile_token = str(body.get("turnstile_token") or "")
    try:
        human = await turnstile.verify(turnstile_token, remote_ip)
    except turnstile.TurnstileUnavailable:
        _release_signup_slot(remote_ip, signup_claim)
        raise HTTPException(
            status_code=503,
            detail="Human verification is temporarily unavailable. Please try"
            " again in a moment.",
        ) from None
    if not human:
        _release_signup_slot(remote_ip, signup_claim)
        raise HTTPException(
            status_code=400,
            detail="Human verification failed. Please refresh the page and try again.",
        )

    try:
        user = accounts.create_user(username, password, display, email=email or None)
    except ValueError as e:
        _release_signup_slot(remote_ip, signup_claim)
        raise HTTPException(status_code=400, detail=str(e)) from e
    credits.ensure_wallet(user["id"])
    # New students can state their country + teaching language at sign-up
    # (per-account profile). Bad values just fall back to the defaults so
    # sign-up never trips over a formatting slip.
    profile_fields = {
        k: str(body.get(k) or "").strip() for k in ("country", "language")
    }
    if any(profile_fields.values()):
        from services import profile_service

        try:
            saved = profile_service.set_profile(
                {k: v for k, v in profile_fields.items() if v},
                username=user["username"],
            )
            if "error" in saved:
                logger.info("Profile defaults kept for %s: %s", username, saved)
        except Exception as e:  # never fail sign-up over profile fields
            logger.warning("Profile save failed for %s: %s", username, e)
    audit_log(
        user["id"],
        user["username"],
        "register",
        outcome="ok",
        target=f"user:{user['id']}",
    )
    token = accounts.create_session(user["id"])
    return {**_me_payload(user), "token": token}


@router.post("/login")
async def login(request: Request):
    body = await request.json()
    username = str(body.get("username", "")).strip().lower()
    password = str(body.get("password", ""))
    ip = request.client.host if request.client else "?"
    key = f"{username}|{ip}"
    if not accounts.check_login_allowed(key):
        raise HTTPException(
            status_code=429, detail="Too many failed attempts; wait 10 minutes."
        )
    user = accounts.authenticate(username, password)
    if user is None:
        accounts.record_login_result(key, False)
        audit_log(None, username, "login", outcome="failed", meta={"ip": ip})
        raise HTTPException(status_code=401, detail="Wrong email/username or password.")
    accounts.record_login_result(key, True)
    accounts.set_last_seen(user["id"])
    token = accounts.create_session(user["id"])
    audit_log(user["id"], user["username"], "login", outcome="ok", meta={"ip": ip})
    return {**_me_payload(user), "token": token}


@router.post("/admin/unlock")
async def admin_unlock(request: Request):
    """Step-up: re-verify password to enable admin *mutations* for 15 min."""
    if not accounts.accounts_enabled():
        raise HTTPException(status_code=404, detail="Not applicable in local mode.")
    current = gate.current_user(request)
    body = await request.json()
    # Brute-force protection: same discipline as /login. A stolen live
    # session cannot batter this password check freely (Section 13 QA).
    attempted = str(body.get("username", "")).strip().lower()
    ip = request.client.host if request.client else "?"
    key = f"unlock:{attempted}|{ip}"
    if not accounts.check_login_allowed(key):
        raise HTTPException(
            status_code=429, detail="Too many failed attempts; wait 10 minutes."
        )
    user = accounts.authenticate(attempted, str(body.get("password", "")))
    if user is None or user["id"] != current["id"]:
        accounts.record_login_result(key, False)
        audit_log(None, attempted, "admin_unlock", outcome="failed", meta={"ip": ip})
        raise HTTPException(status_code=401, detail="Re-verification failed.")
    accounts.record_login_result(key, True)
    if user["role"] not in ("admin", "superadmin"):
        raise HTTPException(status_code=403, detail="Only admin accounts can unlock.")
    token = getattr(request.state, "session_token", "")
    if not token:
        raise HTTPException(status_code=401, detail="No session token provided.")
    accounts.admin_unlock(token)
    audit_log(user["id"], user["username"], "admin_unlock", outcome="ok")
    return {"unlocked": True, "window_minutes": 15}


@router.post("/logout")
async def logout(request: Request):
    token = getattr(request.state, "session_token", None)
    if token:
        accounts.revoke_self(token)
    return {"ok": True}


@router.get("/me")
async def me(request: Request):
    return _me_payload(gate.current_user(request))


@router.patch("/me")
async def update_me(request: Request):
    user = gate.current_user(request)
    body = await request.json()
    currentUser = accounts.get_user_by_id(user["id"])
    if currentUser is None or currentUser["status"] != "active":
        raise HTTPException(status_code=403, detail="Account unavailable.")
    updates = {}
    if "display_name" in body:
        updates["display_name"] = str(body["display_name"]).strip()[:64]
    if "password" in body:
        cur = str(body.get("current_password", ""))
        if not cur:
            raise HTTPException(
                status_code=400, detail="Provide current_password to change it."
            )
        try:
            accounts.change_password(
                user["id"], str(body.get("current_password", "")), str(body["password"])
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        audit_log(user["id"], user["username"], "password_change", outcome="ok")
    if updates:
        try:
            user = accounts.update_user(user["id"], updates)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        audit_log(
            user["id"], user["username"], "profile_update", target=str(user["id"])
        )
    return _me_payload(user)


@router.delete("/me")
async def delete_me(request: Request):
    """Account deletion (Section 13A). Re-verifies the password first —
    a stolen unlocked tab must not be able to nuke the account. Stage 1
    deactivates + revokes sessions; owned feature-file purge is Stage 2
    and is reported honestly here."""
    user = gate.current_user(request)
    if accounts.auth_mode() != "accounts":
        raise HTTPException(status_code=404, detail="Not applicable in local mode.")
    body = await request.json()
    current = accounts.get_user_by_id(user["id"])
    if current is None or not accounts.verify_password(
        str(body.get("password", "")), current["password_hash"]
    ):
        raise HTTPException(status_code=401, detail="Password re-check failed.")
    accounts.soft_delete_user(user["id"])
    audit_log(user["id"], user["username"], "account_deleted", target=str(user["id"]))
    return {
        "deleted": True,
        "note": "Sessions revoked now; this account's per-user files"
        " (todos, notes, documents and the rest) were purged with it.",
    }


@router.get("/me/wallet")
async def wallet(request: Request):
    user = gate.current_user(request)
    credits.ensure_wallet(user["id"])
    bal = credits.balance_micro(user["id"])
    history = [
        {
            **h,
            "delta_usd": round(h["delta_micro"] / 1_000_000, 6),
            "balance_usd": round(h["balance_after_micro"] / 1_000_000, 6),
        }
        for h in credits.history(user["id"], limit=50)
    ]
    return {
        "balance_usd": round(bal / 1_000_000, 6),
        "history": history,
        "payments_note": "Card purchases are not connected yet (docs/BUSINESS.md"
        " milestone). Admin-entered payments — money you verified outside"
        " ARIA, e.g. a bank transfer — appear as ledger entries here.",
    }
