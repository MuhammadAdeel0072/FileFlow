# FileFlow — Implementation Plan (Stages 1–7)

Source of truth: the FileFlow brief (2026-11-23). Each stage ends with
verification; a stage is not "done" while critical failures remain. Nothing
is pushed, PR'd, merged or deployed without Anti's explicit authorisation.

## Stage 1 — Foundation ✅ (this stage, 2026-11-23)

- Repo skeleton: README, .gitignore, .env.example, docker-compose.yml
  (frontend, backend, worker, db postgres:16, redis:7, named volumes,
  healthchecks, env-based config).
- Backend: FastAPI app with `/health` + `/api/health`, pydantic-settings
  config, structured JSON logging, conversion-registry contract, health
  tests.
- Frontend: Next.js 14 + TS + Tailwind shell — layout/header/footer,
  homepage hero + popular-tools cards, UploadCard **shell only** (disabled,
  labelled "coming in Stage 2", no fake progress/results), tool catalogue
  with `implemented: false`.
- Docs: ARCHITECTURE.md, PLAN.md (this file).
- Verification: `py_compile` all backend files, pytest health tests,
  YAML validation of docker-compose.yml, `tsc --noEmit` / `npm run build`
  for the frontend. Docker is **not installed in this VM** — compose is
  YAML-validated only, not run.

## Stage 2 — Core conversion (upload → queue → convert → download)

- Upload endpoint + server-side validation (MIME, extension, size).
- Randomised storage filenames, retention timestamps.
- First real converters via the registry: PDF merge/split/rotate/compress/
  extract (pypdf + PyMuPDF), PDF→TXT, TXT→PDF, image convert/resize/
  compress (Pillow), CSV↔Excel (openpyxl/pandas).
- Celery worker + Redis wiring; job-status polling; signed expiring
  download links; cleanup sweep.
- Tool pages wired to real conversions; honest indeterminate progress
  (never fake percentages).
- Tests: validation, conversion correctness, unsupported formats, size
  limits, job state transitions, full upload→download integration test.

## Stage 3 — Auth + dashboard

- Registration, login, logout, email verification (signed token), password
  reset, argon2 hashing, JWT access + refresh with revocable sessions.
- Protected dashboard: overview, conversion history, account settings,
  password management, account deletion, usage analytics.

## Stage 4 — Plans, quotas, billing

- Free (10/month, 25 MB) vs Pro (unlimited fair-use, 100 MB, priority
  queue, extended history, batch where supported).
- Atomic server-side quota enforcement; monthly reset by billing period.
- Plan comparison, upgrade/downgrade flows; Stripe adapter behind the
  provider interface — placeholder only, no live processing.

## Stage 5 — Security hardening + accessibility

- Rate limiting, CSRF, worker resource limits, malicious-file handling,
  error-handling review, audit events.
- WCAG 2.2 AA pass: keyboard navigation, focus states, screen-reader
  labels, contrast, reduced-motion.
- Responsive QA at desktop / laptop / tablet / mobile widths.

## Stage 6 — Testing + QA

- Backend suite (auth, validation, conversions, quotas incl. concurrent
  enforcement, download auth, expiry, cleanup) and frontend suite
  (navigation, upload feedback, conversion states, auth flows, responsive,
  accessibility) green; integration tests for the full journey.
- Real-file verification of every advertised tool; anything unverified is
  removed from the catalogue, not shipped as a button.

## Stage 7 — Deployment readiness

- Production compose / deployment config, env documentation, migration
  runbook, backup/restore notes, monitoring + alerting on health endpoints,
  final verification report, known limitations list.
- No deploy happens in this stage without Anti's explicit go-ahead.

## Risks & dependencies

| Risk | Mitigation |
|---|---|
| No Docker in staging VM | Compose YAML-validated only; run on a Docker host before claiming it works |
| ~580 MB free RAM in VM | Frontend build may be slow/OOM — run `tsc` as minimum; build on a bigger host if needed |
| LibreOffice not installed | Word/PowerPoint→PDF deferred; never faked |
| pdf2docx layout fidelity | Deferred; PDF→Word ships only when verified against real documents |
| OCR quality (tesseract) | Image→text labelled with accuracy limits; scanned-PDF OCR is a later stage |
| Concurrent quota bypass | Atomic DB decrement (see ARCHITECTURE.md decision c) |
| Malicious uploads | Validation + worker isolation + resource limits (Stage 5) |
