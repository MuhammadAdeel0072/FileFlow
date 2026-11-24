"""Auth API (Stage 3) — ``/api/auth``.

- POST /register, /login, /refresh, /logout, /verify-email,
  /forgot-password, /reset-password, GET /me.
- The refresh token lives in an HttpOnly cookie named ``ff_refresh``
  (path ``/api/auth``, SameSite=Lax, Secure only in production);
  the access token is a Bearer JWT returned in JSON.
- No storage paths appear in any response; errors carry no stack traces.
  Forgot-password and token failures always use one generic message so
  account existence is never leaked.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from app.core.config import settings
from app.core.guest import GUEST_COOKIE_NAME
from app.core.rate_limit import (
    limit_forgot_password,
    limit_login,
    limit_logout,
    limit_logout_all,
    limit_me,
    limit_refresh,
    limit_register,
    limit_resend_verification,
    limit_reset_password,
    limit_verify_email,
)
from app.core.security import get_current_user
from app.db import get_session
from app.models import User
from app.services import auth as auth_service
from app.services.mailer import get_mailer

router = APIRouter(prefix="/api/auth", tags=["auth"])

_REFRESH_COOKIE = "ff_refresh"
_REFRESH_COOKIE_PATH = "/api/auth"

_INVALID_VERIFICATION_MSG = "This verification link is invalid or has expired."
_INVALID_RESET_MSG = "This reset link is invalid or has expired."
_FORGOT_MSG = "If an account exists for this email, a reset link has been sent."


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class RegisterRequest(BaseModel):
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


class VerifyEmailRequest(BaseModel):
    token: str


class ForgotPasswordRequest(BaseModel):
    email: str


class ResendVerificationRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str = Field(min_length=1)


class UserOut(BaseModel):
    id: str
    email: str
    email_verified: bool
    created_at: datetime


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class RefreshResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class MeResponse(UserOut):
    plan: str


def _user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        email_verified=user.email_verified_at is not None,
        created_at=user.created_at,
    )


def _set_refresh_cookie(response: Response, raw_refresh: str) -> None:
    response.set_cookie(
        _REFRESH_COOKIE,
        raw_refresh,
        max_age=settings.refresh_token_expire_days * 24 * 3600,
        path=_REFRESH_COOKIE_PATH,
        httponly=True,
        secure=settings.environment == "production",
        samesite="lax",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(_REFRESH_COOKIE, path=_REFRESH_COOKIE_PATH)


def _auth_error(err: auth_service.AuthError) -> HTTPException:
    return HTTPException(status_code=err.status_code, detail=err.detail)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/register", status_code=201)
def register(
    body: RegisterRequest,
    db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_register),
) -> dict:
    """Create an account + free subscription, then send the verification
    email (dev: the link is only logged). Duplicate email -> 400.

    P0-2: if sending the verification email fails (e.g. production
    without SMTP, where the mailer raises), the account is NOT left
    stranded: the registration still succeeds (201) with
    ``verification_email_sent: False`` and a message telling the user
    to use resend-verification. The token row is already committed, so
    resend can issue a fresh one. On success the response keeps its
    original shape plus ``verification_email_sent: True``.
    """
    try:
        user = auth_service.register_user(db, body.email, body.password)
    except auth_service.AuthError as err:
        raise _auth_error(err) from None
    raw_token = auth_service.issue_email_verification_token(db, user)
    db.commit()
    try:
        get_mailer().send_verification_email(
            user.email, auth_service.verification_link(raw_token)
        )
    except Exception:
        # Mail failure must not strand the account: the user can
        # recover through POST /api/auth/resend-verification.
        return {
            "id": user.id,
            "email": user.email,
            "email_verified": False,
            "verification_email_sent": False,
            "message": (
                "Your account was created, but the verification email "
                "could not be sent. Please use resend verification to "
                "have it sent again."
            ),
        }
    return {
        "id": user.id,
        "email": user.email,
        "email_verified": False,
        "verification_email_sent": True,
        "message": "Check your email for a verification link",
    }


@router.post("/resend-verification")
def resend_verification(
    body: ResendVerificationRequest,
    db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_resend_verification),
) -> dict:
    """Issue a fresh verification token for an unverified account (P0-2).

    Always 200 with the same generic message — whether the address is
    unknown, already verified, or a fresh token was just mailed — so
    account existence is never leaked. Issuing a fresh token
    invalidates prior live verification tokens for that user. The
    frontend resend button calls this endpoint.
    """
    raw_token = auth_service.request_email_verification_resend(db, body.email)
    if raw_token is not None:
        try:
            user = auth_service.validate_email(body.email)
            get_mailer().send_verification_email(
                user, auth_service.verification_link(raw_token)
            )
        except Exception:
            # The fresh token is already committed; the user can retry
            # resend. Never leak the mail failure (or the account's
            # existence) through the response.
            pass
    return {
        "message": "If an account exists for this email, a verification link has been sent."
    }


@router.post("/login", response_model=LoginResponse)
def login(
    body: LoginRequest,
    response: Response,
    db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_login),
) -> LoginResponse:
    """401 on bad credentials — including unverified accounts, which
    are indistinguishable from wrong credentials (P1-1: the old 403
    leaked that the account exists and the password was correct).
    Sets the ``ff_refresh`` HttpOnly cookie. Also clears any ``ff_guest``
    cookie: the browser is now identified as this user, and a stale
    guest cookie would make the download endpoint treat later requests
    as "identified as someone else" (see api.downloads)."""
    try:
        user, access_token, raw_refresh = auth_service.login_user(
            db, body.email, body.password
        )
    except auth_service.AuthError as err:
        raise _auth_error(err) from None
    _set_refresh_cookie(response, raw_refresh)
    response.delete_cookie(GUEST_COOKIE_NAME, path="/")
    return LoginResponse(access_token=access_token, user=_user_out(user))


@router.post("/refresh", response_model=RefreshResponse)
def refresh(
    request: Request,
    response: Response,
    db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_refresh),
) -> RefreshResponse:
    """Rotate the ``ff_refresh`` cookie; the old cookie is rejected after
    rotation. Missing/invalid cookie -> 401."""
    raw_refresh = request.cookies.get(_REFRESH_COOKIE)
    if not raw_refresh:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token.")
    try:
        _user, access_token, new_raw = auth_service.rotate_refresh_token(
            db, raw_refresh
        )
    except auth_service.AuthError as err:
        raise _auth_error(err) from None
    _set_refresh_cookie(response, new_raw)
    return RefreshResponse(access_token=access_token)


@router.post("/logout")
def logout(
    request: Request, response: Response, db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_logout),
) -> dict:
    """Revoke the session behind the cookie (if any), clear the cookie.
    Always 200."""
    auth_service.logout(db, request.cookies.get(_REFRESH_COOKIE))
    _clear_refresh_cookie(response)
    return {"message": "Logged out."}


@router.post("/logout-all")
def logout_all(
    user: User = Depends(get_current_user),
    db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_logout_all),
) -> dict:
    """Revoke ALL refresh sessions for the current user (P1-2) — every
    device is signed out, including this one. No body. Always 200 for
    an authenticated user. Access tokens already issued live at most
    30 minutes; no new access token can be minted afterwards."""
    auth_service.logout_all(db, user)
    return {"message": "Logged out from all devices."}


@router.post("/verify-email")
def verify_email(
    body: VerifyEmailRequest,
    db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_verify_email),
) -> dict:
    """Single-use verification token; expired/reused/invalid -> 400 with
    one generic message."""
    user = auth_service.verify_email_token(db, body.token)
    if user is None:
        raise HTTPException(status_code=400, detail=_INVALID_VERIFICATION_MSG)
    return {"message": "Email verified successfully."}


@router.post("/forgot-password")
def forgot_password(
    body: ForgotPasswordRequest,
    db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_forgot_password),
) -> dict:
    """Always 200 with the same generic message. A token row + email are
    created only when the account exists and is verified."""
    raw_token = auth_service.request_password_reset(db, body.email)
    if raw_token is not None:
        # Re-read the (normalised) address for the email.
        user = auth_service.validate_email(body.email)
        get_mailer().send_password_reset_email(
            user, auth_service.password_reset_link(raw_token)
        )
    return {"message": _FORGOT_MSG}


@router.post("/reset-password")
def reset_password(
    body: ResetPasswordRequest,
    db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_reset_password),
) -> dict:
    """Single-use reset token; expired/reused/invalid -> 400 generic."""
    user = auth_service.reset_password(db, body.token, body.new_password)
    if user is None:
        raise HTTPException(status_code=400, detail=_INVALID_RESET_MSG)
    return {"message": "Password reset successfully."}


@router.get("/me", response_model=MeResponse)
def me(
    user: User = Depends(get_current_user), db: DBSession = Depends(get_session),
    _limited: None = Depends(limit_me),
) -> MeResponse:
    """Current user + active plan slug. Bearer required (401 without)."""
    out = _user_out(user)
    return MeResponse(**out.model_dump(), plan=auth_service.get_user_plan_slug(db, user))
