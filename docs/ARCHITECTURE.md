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

## Security rules

- Treat uploads as untrusted: server-side MIME sniffing + extension
  allowlist, size limits, randomised storage filenames (UUID), never the
  original filename as a path, path-traversal protection, no execution of
  uploaded files, no server paths in error responses.
- Rate limiting per IP + per user; CSRF protection on cookie-based flows;
  workers run with CPU/memory/time limits and no network access.
- Secrets only via environment; structured logs never contain file
  contents, tokens, or passwords.
- No end-to-end encryption is claimed — files are processed server-side.
