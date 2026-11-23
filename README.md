# FileFlow — All Your Files. One Simple Conversion Platform.

FileFlow is an online document and file conversion SaaS: upload a file, pick an
output format, convert, download. No desktop software to install.

> **Stage 3 status (2026-11-23): auth, ownership, quotas and dashboard
> are implemented and tested (87 backend tests).** Registration/login
> with email verification, refresh-token rotation, owner/guest/legacy
> job ownership, monthly quotas (free 10/month, Pro unlimited) enforced
> at upload and consumed only on successful conversion, signed
> owner-bound download links, dashboard + history + account APIs, and
> the Stage 3 frontend (auth pages, dashboard, history, settings) are
> all in place. Docker Compose and the live Redis queue have not been
> run in this VM (no Docker/Redis here) — see `docs/PLAN.md` for the
> staged roadmap. No live payments: Stripe is still a placeholder.

## Stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 14 (App Router), TypeScript, Tailwind CSS, shadcn/ui, Lucide, Framer Motion |
| Backend | Python 3.12, FastAPI, Pydantic v2 / pydantic-settings, SQLAlchemy, Alembic |
| Queue | Redis 7 + Celery (conversion workers) |
| Database | PostgreSQL 16 |
| File processing | PyMuPDF, pypdf, python-docx, openpyxl, pandas, python-pptx, Pillow, pytesseract (LibreOffice headless deferred — see below) |
| Infra | Docker + Docker Compose, environment-based config, structured logging, health checks |

## Quickstart (Docker Compose)

```bash
cp .env.example .env   # fill in real secrets — never commit .env
docker compose up --build
```

- Frontend: http://localhost:3000
- Backend API: http://localhost:8000 — health at `GET /health` and `GET /api/health`
- PostgreSQL: localhost:5432 · Redis: localhost:6379

## Local development (without Docker)

```bash
# Backend
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000

# Frontend
cd frontend
npm install
npm run dev
```

Backend tests: `python -m pytest tests/` (from `backend/`).

## Plans and limits (decided)

| | Free | Pro |
|---|---|---|
| Conversions / month | 10 | Unlimited (fair-use safeguards apply) |
| Max file size | 25 MB | 100 MB |
| Queue | Standard | Priority |
| History | Basic | Extended |
| Batch processing | — | Where supported |

Quotas are enforced **server-side** with a conditional atomic DB
update (`SET conversions_used = conversions_used + 1 ... AND
conversions_used < :limit`); frontend plan information is never
trusted. Quota is checked at upload (403 when the month is used up)
and consumed only when a conversion actually succeeds — failed
conversions never consume quota, and racing completions can never push
usage past the limit. Usage periods are calendar months; Pro's limit
of 0 means unlimited. Guests get the same free 10/month, keyed by
their `ff_guest` cookie (best-effort: clearing cookies resets it).

## Ownership model (Stage 3)

- **User jobs** (`user_id` set): only the owning user may read the job
  status. Downloading requires BOTH a valid signed token AND an
  authenticated session belonging to the owner — an anonymous request
  holding a genuine signed link gets a generic 404, and so does any
  other user (another user's Bearer token, or any guest cookie). A
  copied download URL can never let an anonymous person download a
  user's file. The frontend downloads via an authenticated fetch, not
  a plain `<a>` link, for exactly this reason.
- **Guest jobs** (`guest_id` set): only the matching `ff_guest` cookie
  may read the job or download the file; no cookie, a different
  guest's cookie, or a Bearer token all get 404. Guest links are
  session-bound by design.
- **Legacy jobs** (both ids null, pre-Stage-3 rows): anyone holding a
  valid legacy download token may download them, exactly as in Stage 2.
- Download tokens are owner-bound (`u:<user_id>` / `g:<guest_id>` /
  `legacy` in the signed payload); a valid signature with the wrong
  owner key is refused. Pre-Stage-3 3-part tokens still verify as
  `legacy`.
- Verification/reset links point at the real frontend pages
  `/auth/verify-email` and `/auth/reset-password` (fixed in Stage 3 —
  the earlier `/verify-email` / `/reset-password` paths never existed).

## Email (mailer honesty)

No real email is sent unless SMTP is configured (`MAIL_SMTP_HOST`
etc.). Without SMTP, development only **logs** the verification/reset
link at WARNING, clearly labelled `DEV-ONLY — no email sent`; the API
still answers "Check your email for a verification link" because the
account was created — but no email actually went out. In production
with no SMTP configured, sending raises instead of pretending an
email was sent: set SMTP before any production use.

## Retention policy (decided)

- **Guest files:** uploaded files and converted outputs are deleted after **24 hours**.
- **Logged-in users:** converted outputs are kept for **7 days**.
- Download links are **signed and expiring**; expired links return an error,
  never a file. Temporary files are cleaned up by a scheduled worker.

## Rate limiting (Stage 4 Phase 1)

Redis-backed fixed-window limits (see `docs/ARCHITECTURE.md` §(f) for
the full design). Every limited response carries `X-RateLimit-Limit /
-Remaining / -Reset`; exceeded limits return **429** with `Retry-After`
and one generic message. If Redis is unavailable, protected endpoints
return **503** (fail closed) — health endpoints stay up. Only the direct
peer IP is trusted; `X-Forwarded-For` is ignored until a properly
configured reverse proxy exists.

| Endpoint | Limit |
|---|---|
| Login | 10 / 15 min per IP + 5 / 15 min per email |
| Register | 5 / hour per IP |
| Refresh | 60 / hour per IP |
| Forgot password | 5 / hour per email + 10 / hour per IP |
| Reset password, verify email | 10 / hour per IP |
| Upload | 30 / hour per user, 10 / hour per IP (guest), 60 / hour per-IP ceiling |
| Download | 120 / hour per user, 60 / hour per IP |
| Change password | 10 / hour per user |

All limits are env-overridable (`RATE_LIMIT_*`); `RATE_LIMIT_ENABLED`
must never be `false` in production.

## Security principles

- Uploaded files are treated as untrusted input: server-side MIME and
  extension validation, size limits, randomised storage filenames, path
  traversal protection, resource limits on conversion workers.
- Passwords are hashed (argon2 — see `docs/ARCHITECTURE.md` for the choice);
  plain-text passwords are never stored.
- Secrets live in environment variables / `.env` (never committed).
- No end-to-end encryption is claimed — files are processed server-side.

## Known limits (Stage 3)

- 12 converters implemented and tested (PDF merge/split/rotate/compress/
  extract, PDF→TXT, TXT→PDF, image convert/resize/compress, CSV↔Excel).
  PDF→Word, Word/PowerPoint→PDF and PDF→Excel are NOT implemented.
- Rate limiting is implemented (Stage 4 Phase 1, see above); guest quotas
  are best-effort and cookie-based; the access token lives in
  localStorage, so a successful XSS attack on the frontend origin
  could steal it (short-lived, refresh token stays HttpOnly).
- No virus scanning of uploads.
- Celery runs in eager mode in tests; the live Redis queue and Docker
  Compose have NOT been run in this VM (no Docker/Redis installed) —
  YAML-validated only until run on a Docker host.
- LibreOffice-dependent conversions (Word/PowerPoint → PDF) and `pdf2docx`
  (PDF → Word) are **deferred** to a later stage with explicit limitations;
  they will never be faked with a misleading approximation.
- No live payment processing. Stripe integration is a modular placeholder;
  it is not enabled without provider credentials and verified workflows.

## Repository layout

```
backend/    FastAPI app (app/, tests/, Dockerfile, requirements.txt)
frontend/   Next.js app (app/, components/, lib/)
docs/       ARCHITECTURE.md, PLAN.md
docker-compose.yml
.env.example
```
