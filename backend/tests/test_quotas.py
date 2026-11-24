"""Backend tests — Stage 3 part C: quotas.

Rules under test: free = 10 conversions per calendar month (checked at
upload, 403 when exhausted; consumed only when a conversion succeeds);
failed conversions never consume quota; concurrent completions can
never push usage past the limit; usage in a prior month does not count
toward the current month; guests get the same free 10/month keyed by
their cookie; pro (limit 0) is unlimited.
"""

import io
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ConversionJob, Subscription, User, _utcnow  # noqa: E402
from app.services import auth as auth_service  # noqa: E402
from app.services.usage import (  # noqa: E402
    check_quota,
    consume_quota_on_completion,
    get_or_create_usage_record,
    usage_for_period,
)
from tests.helpers import make_pdf_bytes  # noqa: E402

PASSWORD = "password-123"
QUOTA_MSG = (
    "You've used all 10 free conversions this month. "
    "Upgrade to Pro for unlimited conversions."
)


def _make_user(client, email):
    """Register + verify + login; return (access_token, user_id)."""
    assert client.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD}
    ).status_code == 201
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        assert user is not None
        raw = auth_service.issue_email_verification_token(db, user)
        db.commit()
        user_id = user.id
    finally:
        db.close()
    assert client.post("/api/auth/verify-email", json={"token": raw}).status_code == 200
    resp = client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"], user_id


def _upload_pdf(client, token=None, **form):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    pdf = make_pdf_bytes(["quota probe"])
    data = {"conversion": "pdf-to-txt", **form}
    return client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data=data,
        headers=headers,
    )


def _overview(client, token):
    resp = client.get(
        "/api/dashboard/overview",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Free monthly limit (upload-time check)
# ---------------------------------------------------------------------------

def test_free_user_10_conversions_then_403(client) -> None:
    token, _ = _make_user(client, "quota-free@example.com")
    for i in range(10):
        resp = _upload_pdf(client, token)
        assert resp.status_code == 202, (i, resp.text)
        assert resp.json()["status"] == "completed"
    usage = _overview(client, token)["usage"]
    assert usage["conversions_used"] == 10
    assert usage["conversions_remaining"] == 0
    resp = _upload_pdf(client, token)
    assert resp.status_code == 403
    assert resp.json()["detail"] == QUOTA_MSG


def test_guest_quota_10_then_403(client) -> None:
    with TestClient(app) as guest:
        first = _upload_pdf(guest)
        assert first.status_code == 202
        assert "ff_guest" in guest.cookies  # cookie issued on 1st upload
        for _ in range(9):
            resp = _upload_pdf(guest)
            assert resp.status_code == 202, resp.text
            assert resp.json()["status"] == "completed"
        resp = _upload_pdf(guest)
        assert resp.status_code == 403
        assert resp.json()["detail"] == QUOTA_MSG


# ---------------------------------------------------------------------------
# Failed conversions never consume quota
# ---------------------------------------------------------------------------

def test_failed_conversion_does_not_consume_quota(client) -> None:
    token, _ = _make_user(client, "quota-fail@example.com")
    # A real file that passes validation but fails in the converter:
    # a valid 1-page PDF, asked to extract page 99 (out of range).
    resp = _upload_pdf(
        client, token, conversion="pdf-extract-pages", options='{"pages": "99"}'
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "failed"
    assert body["error_message"]  # "Page 99 is outside this 1-page PDF."
    assert _overview(client, token)["usage"]["conversions_used"] == 0
    # The next real conversion still succeeds (quota untouched).
    resp = _upload_pdf(client, token)
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    assert _overview(client, token)["usage"]["conversions_used"] == 1


# ---------------------------------------------------------------------------
# Output-size cap (Stage 4 Phase 3, Step 7): an output over the limit
# fails the job and consumes no quota.
# ---------------------------------------------------------------------------


def test_output_size_cap_fails_without_consuming_quota(
    client, monkeypatch
) -> None:
    token, _ = _make_user(client, "quota-cap@example.com")
    # 0 MB: any non-empty output is over the cap.
    monkeypatch.setattr(settings, "max_output_size_mb", 0)
    resp = _upload_pdf(client, token)
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "failed"
    assert "too large" in body["error_message"]
    assert "maximum output size is 0 MB" in body["error_message"]
    assert _overview(client, token)["usage"]["conversions_used"] == 0
    # With the cap restored the same conversion succeeds.
    monkeypatch.setattr(settings, "max_output_size_mb", 100)
    resp = _upload_pdf(client, token)
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    assert _overview(client, token)["usage"]["conversions_used"] == 1


# ---------------------------------------------------------------------------
# Pro unlimited sentinel (limit 0)
# ---------------------------------------------------------------------------

def test_pro_unlimited_quota(client, db_session) -> None:
    token, user_id = _make_user(client, "quota-pro@example.com")
    # Swap the free subscription for a pro one (current calendar month).
    db_session.query(Subscription).filter(
        Subscription.user_id == user_id
    ).delete()
    start, end = auth_service.current_period_bounds()
    db_session.add(
        Subscription(
            user_id=user_id, plan_id="pro", status="active",
            current_period_start=start, current_period_end=end,
        )
    )
    db_session.commit()
    db_session.expire_all()
    user = db_session.get(User, user_id)
    allowed, remaining, limit, slug = check_quota(db_session, user, None)
    assert (allowed, remaining, limit, slug) == (True, None, 0, "pro")
    job = ConversionJob(
        user_id=user_id, conversion_name="pdf-to-txt",
        input_format=".pdf", output_format=".txt", options_json="{}",
        status="uploaded",
    )
    db_session.add(job)
    db_session.commit()
    # Three completions all consume (unconditional increment).
    for _ in range(3):
        assert consume_quota_on_completion(db_session, job) is True
    usage = usage_for_period(db_session, user=user)
    assert usage["conversions_used"] == 3
    assert usage["conversions_remaining"] is None
    overview = _overview(client, token)
    assert overview["plan"]["monthly_conversion_limit"] is None
    assert overview["usage"]["conversions_remaining"] is None


# ---------------------------------------------------------------------------
# Concurrency: racing completions never exceed the limit
# ---------------------------------------------------------------------------

def test_concurrent_completions_capped(client, db_session) -> None:
    _, user_id = _make_user(client, "quota-race@example.com")
    # Seed the current period at 9/10 used.
    record = get_or_create_usage_record(db_session, user_id=user_id)
    record.conversions_used = 9
    db_session.commit()
    job = ConversionJob(
        user_id=user_id, conversion_name="pdf-to-txt",
        input_format=".pdf", output_format=".txt", options_json="{}",
        status="uploaded",
    )
    db_session.add(job)
    db_session.commit()
    job_id = job.id

    def _try_consume(_n):
        session = SessionLocal()
        try:
            j = session.get(ConversionJob, job_id)
            return consume_quota_on_completion(session, j)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(_try_consume, range(10)))
    # Exactly one thread won the last slot; the rest were refused.
    assert sum(1 for r in results if r is True) == 1
    assert sum(1 for r in results if r is False) == 9
    db_session.expire_all()
    record = get_or_create_usage_record(db_session, user_id=user_id)
    assert record.conversions_used == 10  # never 11


# ---------------------------------------------------------------------------
# Monthly rollover
# ---------------------------------------------------------------------------

def test_monthly_rollover_prior_month_does_not_count(client, db_session) -> None:
    token, user_id = _make_user(client, "quota-roll@example.com")
    # Seed a FULL prior month (10/10 used, last month).
    now = _utcnow()
    first_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    prior_day = first_of_month - timedelta(days=1)
    start, end = auth_service.current_period_bounds(prior_day)
    record = get_or_create_usage_record(
        db_session, user_id=user_id, period_start=start, period_end=end
    )
    record.conversions_used = 10
    db_session.commit()
    # Current month is fresh: the upload succeeds.
    resp = _upload_pdf(client, token)
    assert resp.status_code == 202, resp.text
    assert resp.json()["status"] == "completed"
    usage = _overview(client, token)["usage"]
    assert usage["conversions_used"] == 1
    assert usage["conversions_remaining"] == 9


# ---------------------------------------------------------------------------
# P1-6: Pro subscription rolls forward — month 2 keeps Pro limits
# ---------------------------------------------------------------------------

def test_pro_subscription_in_second_month_keeps_pro_limits(client, db_session) -> None:
    token, user_id = _make_user(client, "quota-pro2@example.com")
    # Move the subscription to Pro for LAST month (its period has ended).
    db_session.query(Subscription).filter(
        Subscription.user_id == user_id
    ).delete()
    now = _utcnow()
    first_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    prior_day = first_of_month - timedelta(days=1)
    start, end = auth_service.current_period_bounds(prior_day)
    db_session.add(
        Subscription(
            user_id=user_id, plan_id="pro", status="active",
            current_period_start=start, current_period_end=end,
        )
    )
    db_session.commit()
    # A free user would be cut off at 10; a rolled-forward Pro user is
    # unlimited, so 11 conversions all succeed.
    for i in range(11):
        resp = _upload_pdf(client, token)
        assert resp.status_code == 202, (i, resp.text)
        assert resp.json()["status"] == "completed"
    overview = _overview(client, token)
    assert overview["plan"]["monthly_conversion_limit"] is None
    assert overview["usage"]["conversions_remaining"] is None
