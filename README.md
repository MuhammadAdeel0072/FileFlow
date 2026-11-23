# FileFlow — All Your Files. One Simple Conversion Platform.

FileFlow is an online document and file conversion SaaS: upload a file, pick an
output format, convert, download. No desktop software to install.

> **Stage 2 status (2026-11-23): first real conversions work.** Uploads,
> server-side validation, Celery background conversion, signed expiring
> downloads and retention cleanup are implemented and tested (39 backend
> tests). Working converters: PDF merge/split/rotate/compress/extract,
> PDF→TXT, TXT→PDF, image convert/resize/compress, CSV↔Excel. Auth,
> quotas, dashboard and subscriptions are NOT implemented yet (Stage 3).
> Docker Compose and the live Redis queue have not been run in this VM
> (no Docker/Redis here) — see `docs/PLAN.md` for the staged roadmap.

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

Quotas are enforced **server-side** with an atomic DB transaction
(row-level decrement); frontend plan information is never trusted.

## Retention policy (decided)

- **Guest files:** uploaded files and converted outputs are deleted after **24 hours**.
- **Logged-in users:** converted outputs are kept for **7 days**.
- Download links are **signed and expiring**; expired links return an error,
  never a file. Temporary files are cleaned up by a scheduled worker.

## Security principles

- Uploaded files are treated as untrusted input: server-side MIME and
  extension validation, size limits, randomised storage filenames, path
  traversal protection, resource limits on conversion workers.
- Passwords are hashed (argon2 — see `docs/ARCHITECTURE.md` for the choice);
  plain-text passwords are never stored.
- Secrets live in environment variables / `.env` (never committed).
- No end-to-end encryption is claimed — files are processed server-side.

## Known limits (Stage 2)

- 12 converters implemented and tested (PDF merge/split/rotate/compress/
  extract, PDF→TXT, TXT→PDF, image convert/resize/compress, CSV↔Excel).
  PDF→Word, Word/PowerPoint→PDF and PDF→Excel are NOT implemented.
- No auth, quotas, dashboard or subscriptions yet (Stage 3).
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
