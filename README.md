# FileFlow — All Your Files. One Simple Conversion Platform.

FileFlow is an online document and file conversion SaaS: upload a file, pick an
output format, convert, download. No desktop software to install.

> **Stage 5 status (2026-11-24): full audit + bug fixing + release.**
> All 17 converters, the full upload → Redis queue → Celery worker →
> download lifecycle, auth, quotas and security were audited and
> repaired (see `docs/ARCHITECTURE.md` §(i)). Backend suite **268
> passed / 5 skipped** (Postgres migration tests enabled); the live
> Redis + PostgreSQL + worker journey passed **4/4** gated live-stack
> tests in this VM. **Docker Compose itself has still never been run**
> — the live run happens on a Docker host; see "Running with Docker
> Compose" below. No live payments: Stripe is still a placeholder.

## Stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 14 (App Router), TypeScript, Tailwind CSS, shadcn/ui, Lucide |
| Backend | Python 3.12, FastAPI, Pydantic v2 / pydantic-settings, SQLAlchemy, Alembic |
| Queue | Redis 7 + Celery (conversion workers) |
| Database | PostgreSQL 16 |
| File processing | PyMuPDF, pypdf, python-docx, openpyxl, pandas, python-pptx, Pillow, LibreOffice headless (Word/PowerPoint → PDF) |
| Infra | Docker + Docker Compose, environment-based config, structured logging, health checks |

## Quickstart (Docker Compose)

```bash
cp .env.example .env   # fill in real secrets — never commit .env
docker compose up --build
```

- Frontend: http://localhost:3000
- Backend API: http://localhost:8000 — health at `GET /health` and `GET /api/health`
- PostgreSQL: 127.0.0.1:5432 · Redis: 127.0.0.1:6379 (loopback-only since
  Stage 5; Redis requires the `REDIS_PASSWORD` from `.env` — see
  `.env.example`)

## Running with Docker Compose (Stage 4 Phase 2)

Seven services: `db` (Postgres 16), `redis` (Redis 7), `migrate`
(Alembic gate), `backend` (FastAPI), `worker` (Celery), `beat`
(Celery beat — hourly retention cleanup), `frontend` (Next.js
standalone). Backend, worker and beat share one environment
definition, so their configuration cannot drift apart, and they
share the `fileflow_storage` volume for uploads/outputs.

- **Migration gate:** `migrate` runs `alembic upgrade head` and the
  backend/worker/beat only start after it exits successfully. A
  migration failure blocks the stack — it is never silently ignored.
  Verify with `docker compose exec backend alembic current`
  (expect `0003_stage5_fixes`). On a volume whose tables were created
  by the app's `create_all` bootstrap without an `alembic_version`
  row, `upgrade head` fails; recover with
  `docker compose exec backend alembic stamp head` or a fresh volume
  (`docker compose down -v` — data loss).
- **Frontend ↔ backend:** the browser calls the backend directly at
  `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`), baked into
  the client bundle at build time. That is the *browser's* address,
  not a container-network address.
- **Celery:** eager mode is forced off in Compose, so conversions
  always go through Redis + the worker. The worker consumes the
  `default` and `priority` queues (`-Q default,priority`; Pro jobs go
  to `priority`) and its healthcheck is `celery inspect ping`. The
  hourly cleanup sweep runs via `beat` (`fileflow.cleanup_expired`).
- **Rate limiting:** on, backed by the same Redis; direct peer IP
  only — `TRUSTED_PROXIES` is deliberately unset in Compose.
- **Redis auth:** `REDIS_PASSWORD` (dev default in Compose, override
  in `.env` — it must be URL-safe) is required by the Redis server
  and embedded in `REDIS_URL` / `CELERY_BROKER_URL` /
  `CELERY_RESULT_BACKEND`. Any test or CLI command that talks to Redis
  directly must include it, e.g.
  `FF_TEST_REAL_REDIS_URL=redis://:fileflow-dev-redis-only@redis:6379/0`
  (or the value of `REDIS_PASSWORD` from `.env`).
- **CORS:** `CORS_ORIGINS` accepts a bare origin, a comma-separated
  list, or a JSON list; `"*"` is rejected while credentials are
  enabled.
- **Verification on the Docker host:** run the gated live-stack tests
  inside the backend container (see `backend/tests/
  test_integration_live_stack.py` and the Phase 2 Windows commands):
  health, migration version, a full register → login → upload →
  worker conversion → download journey, and a real-Redis rate-limit
  check. In this VM those tests skip (no Docker/Redis here).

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
| History | 30 days | 365 days |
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
| Resend verification | 5 / hour per email + 10 / hour per IP |
| Delete account | 10 / hour per user |
| Reads (`/me`, logout, dashboard, job status) | 120 / hour per user, 60 / hour per IP |

All limits are env-overridable (`RATE_LIMIT_*`); `RATE_LIMIT_ENABLED`
must never be `false` in production. Any Redis error fails closed
to **503** (not just connection errors).

## Security principles

- Uploaded files are treated as untrusted input: server-side MIME and
  extension validation, size limits, randomised storage filenames, path
  traversal protection, resource limits on conversion workers.
- Passwords are hashed (argon2 — see `docs/ARCHITECTURE.md` for the choice);
  plain-text passwords are never stored.
- Secrets live in environment variables / `.env` (never committed).
- No end-to-end encryption is claimed — files are processed server-side.

## Known limits (Stage 5)

- 17 converters implemented and tested (PDF merge/split/rotate/compress/
  extract, PDF→TXT, PDF→JPG/PNG, PDF→Excel, PDF→Word, Word→PDF,
  PowerPoint→PDF, TXT→PDF, image convert/resize/compress, CSV↔Excel).
  Converted outputs are capped at 100 MB (`MAX_OUTPUT_SIZE_MB`) — a
  conversion whose output exceeds the cap fails with a clear message
  instead of completing. PDFs are capped at 500 pages globally (100 for
  PDF→images, 200 for PDF→Word/Excel); images at 100 megapixels;
  Office files at 1,000 ZIP entries / 512 MB uncompressed.
- Rate limiting is implemented (Stage 4 Phase 1, see above); guest quotas
  are best-effort and cookie-based; the access token lives in
  localStorage, so a successful XSS attack on the frontend origin
  could steal it (short-lived, refresh token stays HttpOnly).
- No virus scanning of uploads. No OCR anywhere: scanned PDFs convert
  with images embedded (PDF→Word) or fail clearly (PDF→Excel, no
  detectable tables); TXT→PDF refuses Arabic/Hebrew (needs RTL shaping)
  and CJK (no glyph in the available fonts) with a clear message.
- The live Redis queue, worker and PostgreSQL were verified in this VM
  (real Redis 7 + real worker + real Postgres 16.15: gated live-stack
  tests 4/4, manual journey 14/14). **Docker Compose itself has still
  never been run** — the image builds and the Compose stack are part of
  the Windows Docker Desktop verification.
- No live payment processing. Stripe integration is a modular placeholder;
  it is not enabled without provider credentials and verified workflows.
  Pro is therefore not purchasable yet; the pricing page says so.

## Repository layout

```
backend/    FastAPI app (app/, tests/, Dockerfile, .dockerignore, requirements.txt)
frontend/   Next.js app (app/, components/, lib/, Dockerfile, .dockerignore)
docs/       ARCHITECTURE.md, PLAN.md
docker-compose.yml   # db, redis, migrate, backend, worker, beat, frontend
.env.example
```
