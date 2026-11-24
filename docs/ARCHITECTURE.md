# FileFlow — Architecture

## System overview (text diagram)

```
                    ┌──────────────────────────────┐
                    │  Browser (Next.js 14, TS)    │
                    │  app/ · components/ · lib/   │
                    └──────────────┬───────────────┘
                                   │ HTTPS / REST (JSON)
                    ┌──────────────▼───────────────┐
                    │  FastAPI backend             │
                    │  app/main.py                 │
                    │  api/ (auth, uploads, jobs,  │
                    │        downloads, billing)   │
                    │  services/ · repositories/   │
                    │  conversions/registry.py     │
                    └──────┬───────────────┬───────┘
                           │               │ enqueue (Redis)
              ┌────────────▼──────┐  ┌─────▼────────────┐
              │ PostgreSQL 16     │  │ Celery workers   │
              │ users, jobs,      │  │ conversions/     │
              │ files, usage,     │  │ (isolated,       │
              │ subscriptions,    │  │  CPU/mem/time    │
              │ audit events      │  │  limited)        │
              └───────────────────┘  └──────────────────┘
```

All services run as Docker Compose services (`frontend`, `backend`,
`worker`, `db`, `redis`) with healthchecks; the frontend and backend are
independently deployable.

## Module layout

```
backend/
  app/
    main.py            FastAPI app, middleware, health endpoints
    core/
      config.py        pydantic-settings (env-based, no secrets in code)
      logging.py       structured JSON logging
      rate_limit.py    (Stage 4) Redis fixed-window rate limiting
      security.py      (Stage 5) JWT, password hashing, signed links
    api/               routers: auth, uploads, jobs, downloads, billing
    models/            SQLAlchemy models (one file per entity)
    schemas/           Pydantic request/response models
    services/          auth, uploads, validation, jobs, usage,
                       subscriptions, downloads, cleanup
    conversions/
      registry.py      ConversionRegistry contract (Stage 1 — done)
      pdf.py           (Stage 2+) pypdf / PyMuPDF converters
      images.py        (Stage 2+) Pillow converters
      office.py        (later) LibreOffice-backed converters
      text.py          (Stage 2+) TXT / CSV / Excel converters
    workers/
      celery_app.py    Celery app, task definitions, cleanup tasks
    repositories/      DB access layer (keeps services testable)
    middleware/        rate limiting, request-id, error handling
    utils/             storage paths, signed URLs, file helpers
  migrations/          Alembic revisions
  tests/               unit + integration tests
frontend/
  app/                 App Router pages (/, tools/, dashboard/, pricing/,
                       auth/, settings/)
  components/          layout/, upload/, conversion/, dashboard/,
                       pricing/, ui/ (shadcn/ui)
  hooks/ services/ lib/ types/
```

## Conversion engine

- One contract: `ConversionRegistry.register(name, input_exts, output_exts,
  handler)` — see `backend/app/conversions/registry.py`.
- A converter is a synchronous callable `(input_path, output_path, options)`.
  It runs **only** inside a Celery worker, never in an HTTP handler.
- Only registered conversions are advertised to users. The frontend tool
  catalogue (`frontend/lib/tools.ts`) mirrors the registry and must never
  list an unregistered conversion.
- Adding a format pair = one new handler + one `register()` call + tests.
  No rewrite of upload, job, or download code.

## Database entities

| Entity | Key fields |
|---|---|
| `users` | id (UUID), email (unique), password_hash, email_verified_at, created_at, updated_at, deleted_at (soft delete) |
| `sessions` | id (UUID), user_id FK, refresh_token_hash, expires_at, created_at, revoked_at |
| `plans` | id, slug (`free`/`pro`), name, monthly_conversion_limit, max_file_size_mb, priority_queue, history_days |
| `subscriptions` | id (UUID), user_id FK, plan_id FK, status, current_period_start/end, stripe_customer_id, stripe_subscription_id (nullable) |
| `conversion_jobs` | id (UUID), user_id FK (nullable for guests), tool name, input_format, output_format, status (queued/processing/completed/failed/cancelled), progress, error_message, created_at, completed_at |
| `uploaded_files` | id (UUID), job_id FK, stored_filename (random), original_filename, mime_type, size_bytes, expires_at |
| `converted_files` | id (UUID), job_id FK, stored_filename (random), mime_type, size_bytes, expires_at |
| `usage_records` | id (UUID), user_id FK, period_start/end, conversions_used, created_at — quota decremented atomically in the same transaction that creates the job |
| `payment_records` | id (UUID), user_id FK, provider (`stripe`), provider_event_id, amount, currency, status, created_at |
| `audit_events` | id (UUID), user_id FK (nullable), action, entity_type, entity_id, metadata (JSON), created_at |

Indexes: `users.email`, `conversion_jobs.user_id + created_at`,
`uploaded_files.expires_at`, `converted_files.expires_at`,
`usage_records.user_id + period_start` (unique per period).

## Recorded decisions

### (a) Phase 1 converters — reliable library-backed only
PDF merge/split/rotate/compress/extract via pypdf + PyMuPDF; PDF→TXT;
TXT→PDF; image convert/resize/compress via Pillow; CSV↔Excel via
openpyxl/pandas. LibreOffice-dependent conversions (Word/PowerPoint→PDF)
and `pdf2docx` (PDF→Word) are **deferred** to a later stage with explicit
limitations — they are never faked with a misleading approximation. A
conversion the libraries cannot do reliably is not offered.

### (b) Auth — JWT access + refresh, argon2 hashing
- **Password hashing: argon2** (argon2-cffi), chosen over bcrypt because it
  is memory-hard (resistant to GPU cracking) and has no 72-byte password
  limit. Both are industry-standard; argon2 is the OWASP-recommended
  default for new systems.
- Short-lived JWT access tokens (30 min) + rotating refresh tokens stored
  hashed in `sessions`; logout revokes the session row.
- Email verification via a signed, expiring token. No live mail provider
  is configured in Stage 1 — verification links are generated, not sent,
  until a provider is configured and verified.

### (c) Quotas — server-side, atomic
Free: 10 successful conversions/month. File size: 25 MB Free / 100 MB Pro.
The quota check and decrement happen in **one DB transaction** that creates
the conversion job (row-level lock on the `usage_records` row), so
concurrent requests cannot bypass the limit. Billing periods are calendar
months anchored to the subscription's `current_period_start`; a new
`usage_records` row is created per period. Frontend plan data is never
trusted.

### (d) Payments — modular, Stripe placeholder only
A `billing` service with a provider interface; the only provider is a
Stripe adapter that is **disabled unless** `STRIPE_SECRET_KEY`,
`STRIPE_PRO_PRICE_ID` and `STRIPE_WEBHOOK_SECRET` are all configured.
No live payment processing, no real charges, until credentials and webhook
verification are tested end-to-end. Downgrade takes effect at period end;
upgrade is immediate with proration handled by Stripe.

### (e) Retention — 24 h guest / 7 days authed, expiring signed links
- Guest uploads + outputs: deleted after **24 hours**.
- Logged-in outputs: deleted after **7 days**.
- Downloads use signed URLs (HMAC, 60-minute TTL by default); expired or
  tampered links are rejected. A scheduled Celery beat task sweeps expired
  rows/files. The policy is shown to users on the homepage footer and in
  account settings.

### (f) Rate limiting — Redis-backed, fail closed (Stage 4 Phase 1)
- **Store:** the same Redis that backs Celery (`settings.redis_url`),
  keys prefixed `ff:rl:` so they never collide with broker keys.
  Never in-memory counters — a second backend instance must see the
  same counts.
- **Algorithm:** fixed-window counter, one atomic Lua script (`INCR`
  + `EXPIRE` when the count is 1). The known boundary-burst caveat
  (up to 2x the limit across a window edge) is acceptable: these are
  abuse ceilings, not billing.
- **Enforcement:** FastAPI dependencies on each protected route, so a
  rejected request never touches the DB or storage. `X-RateLimit-Limit
  / -Remaining / -Reset` on every limited response (copied onto the
  final response by a pure-ASGI middleware, so they survive error
  responses too); 429 carries `Retry-After` and one generic body
  everywhere — no scope, identifier, or account ever leaks.
- **Fail closed:** any Redis `ConnectionError`/`TimeoutError` is a
  503 with `Retry-After: 30`. Never a silent pass-through, never an
  in-memory fallback. Health endpoints are unlimited, so liveness
  probes still answer during a Redis outage.
- **IP identification:** direct peer IP only. `X-Forwarded-For` is
  honoured only when the peer is in `trusted_proxies` (CIDRs, default
  empty) — no reverse proxy is configured yet, so forwarded headers
  are never trusted (Anti's decision, 2026-11-23).
- **Email-dimension keys** (login, forgot-password) use the SHA-256 of
  the normalised email; the plaintext address is never in Redis.
- **Limits (env-overridable, see `app/core/config.py`):** login 10/15 min
  per IP + 5/15 min per email; register 5/hour per IP; refresh 60/hour
  per IP (per-user is impossible pre-handler: the user is only known
  after rotating the refresh token); forgot-password 5/hour per email +
  10/hour per IP; reset-password and verify-email 10/hour per IP;
  uploads 30/hour per user, 10/hour per IP for guests, plus a 60/hour
  per-IP ceiling; downloads 120/hour per user, 60/hour per IP;
  change-password 10/hour per user. Logout, `/me`, dashboard reads,
  job status, the conversion catalogue, and both health endpoints are
  deliberately unlimited.
- **Tests:** `fakeredis` (test-only) provides the counting Redis;
  real-Redis integration is skipped without a server and runs in
  Phase 2's Docker environment.

### (g) Docker Compose — migration gate, shared env, non-root (Stage 4 Phase 2)

- **Services (7):** `db` (Postgres 16), `redis`
  (Redis 7, append-only), `migrate` (Alembic gate), `backend`
  (FastAPI/uvicorn), `worker` (Celery), `beat` (Celery beat),
  `frontend` (Next.js standalone). Backend, worker and beat share one
  Compose env anchor (`x-backend-env`), so their configuration cannot
  drift apart; all three mount the `fileflow_storage` volume.
- **Migration gate:** `migrate` runs `alembic upgrade head` and
  backend/worker/beat depend on it with
  `service_completed_successfully` — a migration failure blocks the
  stack and stays visible (restart: "no"), never silently ignored.
  The backend's `init_db()` `create_all` is a no-op safety net on a
  migrated database; migrations own the schema. Fresh-volume vs
  pre-existing-volume behaviour (create_all without an
  `alembic_version` row makes `upgrade head` fail; recovery is
  `alembic stamp head` or a fresh volume) is documented in
  `docker-compose.yml` and the README.
- **Frontend image:** multi-stage `node:20-alpine` build with
  `output: 'standalone'`; the runner serves `server.js` as a non-root
  user with no source or dev dependencies. `NEXT_PUBLIC_API_URL` is a
  build arg holding the *browser's* backend address
  (default `http://localhost:8000`), baked into the client bundle.
- **Backend image:** `python:3.12-slim`, LibreOffice Writer/Impress
  plus metric-compatible fonts (Carlito/Caladea), runs as a
  non-root `app` user; `/data/storage` is created and chowned at
  build time so the volume stays writable. Tests ship in the image
  on purpose (in-container `pytest` for Phase 2 verification).
  `.dockerignore` files keep `.venv`, `__pycache__`, `node_modules`,
  `.next`, `.env`, databases and storage out of both images.
  (Stage 5: the tesseract binary and `pytesseract` were removed —
  no OCR is implemented anywhere.)
- **Celery beat:** the hourly `fileflow.cleanup_expired` sweep is
  scheduled in `celery_app.conf.beat_schedule` (code, not a database),
  so a fresh beat container picks it up with no setup. Eager mode is
  forced off in Compose (`CELERY_TASK_ALWAYS_EAGER=false` in the
  service environment, which overrides any `.env` value), so the live
  queue is the only conversion path.
- **Rate limiting in Compose:** on, same Redis, direct peer IP only.
  `TRUSTED_PROXIES` is deliberately unset — no reverse proxy is
  configured, so forwarded headers are never trusted.
- **Verification:** `backend/tests/test_integration_live_stack.py`
  is gated (`FF_TEST_LIVE_STACK=1` + reachable Redis + reachable
  backend + `FF_TEST_PG_DSN` for the DB-backed checks) and SKIPS
  without infrastructure. It covers health, the Alembic version at
  head, a full register → verify → login → upload → real-worker
  conversion → download journey, and a real-Redis rate-limit check.

### (h) Advanced document converters — validation, LibreOffice, caps, reaper (Stage 4 Phase 3)

- **Five converters added:** PDF→JPG/PNG (as a ZIP of page images),
  PDF→Excel (pdfplumber tables), PDF→Word (pdf2docx), Word→PDF and
  PowerPoint→PDF (headless LibreOffice). Total: 17 converters.
- **OOXML validation:** ZIP contents are inspected — `[Content_Types].xml`
  plus the type marker (`word/document.xml`, `ppt/presentation.xml`,
  `xl/workbook.xml`) — rather than trusting extensions or MIME headers.
  Macro-enabled documents (`vbaProject.bin`) and embedded executables
  are rejected at upload; the old "any ZIP is `.xlsx`" sniff is gone.
- **LibreOffice helper** (`app/conversions/office.py`): one isolated
  temp dir per conversion (input copied in, separate user profile,
  `HOME` redirected, whole dir removed afterwards); 180 s timeout
  (below the 240 s Celery soft limit) with a process-group kill on
  timeout; success judged by exit code AND the output opening as a
  readable PDF with ≥1 page — never by stderr. The backend image
  installs LibreOffice Writer/Impress plus metric-compatible fonts
  (Carlito/Caladea) for Calibri/Cambria documents.
- **Output-size cap:** after a handler succeeds, `run_conversion`
  checks the output against `MAX_OUTPUT_SIZE_MB` (100 MB, configurable).
  Over the cap the output is deleted, the job fails with a clear
  message, and no quota is consumed. This applies to **all**
  converters, including the pre-existing ones — a huge pdf-split can
  now fail where it used to complete.
- **Stale-job reaper:** the hourly beat sweep also fails jobs stuck in
  `processing` for more than 30 minutes (no single conversion may run
  longer than the 180 s LibreOffice timeout / 240 s Celery soft limit,
  so 30 min means the worker died mid-conversion) and removes any
  partial output directory. Since Stage 5 (migration 0003) the cutoff
  keys on `started_at` — set when the worker claims the job — so a job
  that waited 30+ minutes in the queue is never reaped mid-conversion;
  jobs that never started are never reaped at all.
- **Worker concurrency:** 2 in Compose (approved decision) — LibreOffice
  conversions are memory-hungry. The Docker image grows ~400–600 MB
  with the LibreOffice packages.
- **Fidelity stance:** no OCR anywhere. Scanned PDFs convert with
  images embedded (PDF→Word) or fail clearly (PDF→Excel, no detectable
  tables). Layout is approximated for PDF→Word; LibreOffice renders
  ordinary Office documents faithfully but complex elements may differ.

### (i) Stage 5 — full audit, bug fixing, release (2026-11-24)

A repository-wide audit found three stack-breaking defects plus a
long tail of real bugs; all were fixed, regression-tested, and
verified (backend suite 268 passed / 5 skipped with the Postgres
migration tests enabled; live Redis + worker + Postgres journey
passed in this VM — see below).

- **Queue routing (P0):** uploads enqueue to `default` / `priority`,
  but no worker ever consumed those queues — `celery_app.py` declared
  no `task_queues` and the Compose worker ran with no `-Q`, so a
  default worker consumed only the `celery` queue and every real
  conversion sat `queued` forever (masked in tests by eager mode).
  Fixed: `task_queues=(Queue("default"), Queue("priority"))` +
  `task_default_queue="default"` in `celery_app.py`, `-Q
  default,priority` on the worker command, and the worker healthcheck
  is now `celery inspect ping` (real responsiveness via the broker).
  The job API exposes `priority` (`standard` / `priority`) so the
  routing is observable. Beat and migrate have `healthcheck: disable`
  (no meaningful probe exists for them); the beat schedule file lives
  on the shared volume (`/data/storage/celerybeat-schedule`).
- **CORS crash on boot (P0):** Compose passed `CORS_ORIGINS` as a
  bare string, but pydantic-settings requires JSON for `list[str]`,
  so `Settings()` raised at import and the backend never started.
  Fixed: the field accepts a bare string, a comma-separated string,
  or a JSON list (via a `mode="before"` validator); `"*"` is rejected
  while credentials are enabled. The validator alone was NOT enough —
  pydantic-settings 2.16.3 `json.loads()` the raw env value before any
  validator runs, so the field also needs `NoDecode`.
- **Redis / Kombu (P0):** Kombu 5.7's Redis transport requires
  redis-py ≥ 6.4.0, but `requirements.txt` capped `redis<6` and kombu
  was unpinned/transitive. Fixed: `redis>=6.4,<7`,
  `celery[redis]>=5.4,<6` (extra explicit so pip enforces the floor),
  `kombu>=5.5,<6`. Redis 6.4.0 verified with the full suite.
- **Redis auth + loopback ports:** Redis now requires a password
  (`REDIS_PASSWORD`, dev default `fileflow-dev-redis-only`,
  overridable, must be URL-safe) embedded in `REDIS_URL` /
  `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND`; db/redis host ports
  are bound to `127.0.0.1` only (kept, so host verification still
  works; LAN access does not). The worker no longer depends on the
  backend being healthy (it needs only db/redis/migrate).
- **Environment drift:** `x-backend-env` grew from 9 to 68 entries —
  every `.env.example` setting the backend reads (`RATE_LIMIT_*`,
  `MAIL_SMTP_*`, `LIBREOFFICE_*`, `PDF_TO_*`, `MAX_OUTPUT_SIZE_MB`,
  JWT expiries, `FRONTEND_URL`, `STRIPE_*`, …) is passed explicitly
  as `${VAR:-default}`; previously most were silently ignored.
- **Production fail-fast (`config.py`):** when
  `ENVIRONMENT=production`, startup refuses a default/short JWT
  secret, a placeholder DB password, `JWT_ALGORITHM != "HS256"`,
  `RATE_LIMIT_ENABLED=false`, and `CELERY_TASK_ALWAYS_EAGER=true`.
  Guards are production-only; dev placeholders still work.
- **Migration 0003 (`0003_stage5_fixes`):** adds
  `uploaded_files.sort_order` (merge input order — previously
  `created_at` ties could reorder a merge) and
  `conversion_jobs.started_at` (reaper key — see (h)). Plain
  `add_column` on both dialects; verified on PostgreSQL 16.15 and
  SQLite (empty → head → base → head, data + FKs intact). The two PG
  migration tests each get their own fresh database (fixture) so both
  run in one suite invocation.
- **Conversion-engine hardening:** atomic job claim (single
  conditional `UPDATE … WHERE status='queued'`, `acks_late=True` so a
  crashed worker redelivers safely); broker failure after commit
  marks the job failed with a 503 instead of leaving it `queued`
  forever; quota consumption + `ConvertedFile` insert + completion
  share ONE commit (a failed completion can no longer leave quota
  consumed); partial outputs are deleted on handler failure;
  orphaned upload files are removed when storing fails; uploads are
  read in bounded chunks with a Content-Length pre-check (413) instead
  of whole files in RAM; full-bytes UTF-8 validation for `.txt`/`.csv`
  at upload (empty CSV rejected); `csv-to-excel` preserves values
  verbatim (`dtype=str, keep_default_na=False`); image-resize capped
  at 10,000 px / 100 MP; JPG renders with `alpha=False`; global
  500-page PDF cap; OOXML decompression-bomb caps (≤1,000 entries,
  ≤512 MB total / ≤256 MB per entry uncompressed); Pillow
  `MAX_IMAGE_PIXELS` (100 MP hard limit); password-protected PDFs
  fail with a clear message in every handler; ZIP members use the
  original filename stem; `.jpeg` accepted as a `jpg` output alias;
  `txt-to-pdf` embeds a Unicode TTF (DejaVu/Liberation/Carlito) for
  non-Latin-1 text — Arabic/Hebrew (needs RTL shaping) and CJK (no
  glyph in the available fonts) are refused with a clear script-named
  error; LibreOffice runs with a minimal environment (only `PATH`,
  `HOME`, `TMPDIR`, `LANG` — no DB/JWT/SMTP secrets inherited).
  Quota-exhausted messages interpolate the real plan limit (was a
  hardcoded "10 free").
- **Auth / security hardening:** `POST /api/auth/resend-verification`
  (always generic 200, rate-limited) ends the unverified-account
  dead-end; register is mail-failure resilient (201 with
  `verification_email_sent: false` + resend guidance); unverified
  login returns the same generic 401 as a wrong password (was a 403
  that proved the account existed and the password was correct);
  unknown-user logins run a dummy argon2 verify (no timing oracle);
  passwords capped at 128 chars; refresh-token reuse revokes ALL of
  the user's sessions; token consume/rotate are single conditional
  `UPDATE`s (no double-use race); sibling verify/reset tokens are
  invalidated on issue and on consume; password change revokes all
  OTHER sessions (current one kept); `POST /api/auth/logout-all`;
  account deletion requires the current password + rate limiting and
  deletes the user's files immediately; `seed_plans` never overwrites
  existing plan rows; an active Pro subscription rolls its period
  forward instead of silently downgrading (real billing renewal is
  still pending Stripe); backend security headers on every response
  (HSTS, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`,
  `default-src 'none'` CSP) and matching headers in `next.config.mjs`;
  rate limits added to `/me`, logout, dashboard reads, account reads
  and delete; any `redis.RedisError` fails closed to 503 (was only
  `ConnectionError`/`TimeoutError`); dev mailer logs only a token
  identifier, never the URL; the hourly sweep now also purges used /
  expired auth tokens, revoked / expired sessions, and usage records
  older than 90 days.
- **Frontend (all 17 tools, no redesign):** `/tools`, `/pricing` and
  `/about` pages built (they never existed — the 404s); popular-tools
  cards link to `/?tool=<slug>` with preselection; change-password
  uses PATCH (was POST → 405); `popularTools` slugs fixed
  (`pdf-merge`, `pdf-compress`); mobile hamburger nav; retention copy
  corrected (guest 24 h / signed-in 7 days); account deletion clears
  auth context; client-side validation (extension, size, required
  options); job polling via `authFetch` with a 10-minute cap and
  retries; select defaults initialised; `°` only for degrees; footer
  nav; branded `not-found.tsx` + favicon; `framer-motion` removed
  (unused). The access token still lives in `localStorage` (documented
  XSS trade-off); the JWT secret is still shared across JWT/download/
  email-token HMAC uses (documented follow-up — see Security rules).
- **Verified live in this VM (no Docker):** a real Redis 7 server +
  real PostgreSQL 16.15 + uvicorn + a real Celery worker
  (`-Q default,priority`, concurrency 2) ran the gated live-stack
  tests — health, migration version at head, full register → login →
  upload → worker conversion → download journey, real-Redis rate
  limiting — **4/4 passed**, plus a manual journey (LibreOffice
  word-to-pdf, 2-file pdf-merge in order, guest upload, Pro priority
  job) — **14/14 checks passed**. Docker Compose itself has still
  never been run — the Windows Docker Desktop verification remains
  the step that proves the Compose stack end to end.

## Security rules

- Treat uploads as untrusted: server-side MIME sniffing + extension
  allowlist, size limits, randomised storage filenames (UUID), never the
  original filename as a path, path-traversal protection, no execution of
  uploaded files, no server paths in error responses.
- Rate limiting per IP + per user (Stage 4 Phase 1 — see decision (f)
  above); CSRF protection on cookie-based flows;
  workers run with CPU/memory/time limits and no network access.
- Secrets only via environment; structured logs never contain file
  contents, tokens, or passwords.
- No end-to-end encryption is claimed — files are processed server-side.
- **Documented follow-ups (Stage 5, not yet done):** one secret
  (`JWT_SECRET_KEY`) still signs access JWTs and HMACs both download
  tokens and email/reset tokens — a future change should split them
  into purpose-specific secrets with rotation. The access token still
  lives in `localStorage` (documented XSS trade-off in
  `frontend/lib/auth.ts`); moving it to an HttpOnly cookie via a BFF
  is a planned change. Guest quotas remain best-effort (an unsigned
  cookie); no malware scanning exists anywhere in the product.
