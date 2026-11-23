# FileFlow — All Your Files. One Simple Conversion Platform.

FileFlow is an online document and file conversion SaaS: upload a file, pick an
output format, convert, download. No desktop software to install.

> **Stage 1 status (2026-11-23): foundation only.** The repo contains the
> project skeleton — FastAPI backend with a health endpoint, a Next.js
> frontend shell, Docker Compose definitions, and docs. **No conversion,
> authentication, database, or background queue is implemented yet.** The
> homepage upload card is a labelled shell; it does not upload or convert
> anything. See `docs/PLAN.md` for the staged roadmap.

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

## Known limits (Stage 1)

- No converters implemented yet — the conversion registry is a contract only.
- No auth, no database tables, no Celery worker wired up.
- LibreOffice-dependent conversions (Word/PowerPoint → PDF) and `pdf2docx`
  (PDF → Word) are **deferred** to a later stage with explicit limitations;
  they will never be faked with a misleading approximation.
- Docker Compose is defined but **not runnable in this VM** (no Docker
  installed); it is YAML-validated only until run on a Docker host.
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
