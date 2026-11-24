# FileFlow backend — FastAPI
#
# Runs as a non-root user (`app`). The storage volume (/data/storage)
# is created and chowned at build time so the non-root user can write
# uploads/outputs into the named volume Compose mounts there.
# Tests ship in the image on purpose: the Phase 2 verification runs
# `docker compose exec backend python -m pytest tests/ -q`.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# System deps: LibreOffice for Word / PowerPoint -> PDF conversions
# (Stage 4 Phase 3, Step 5) with metric-compatible fonts so
# Calibri/Cambria documents render with the right metrics
# (fonts-crosextra-carlito/caladea). No OCR is implemented, so no
# tesseract binary is installed (Stage 5: pytesseract was removed as
# an unused dependency).
# NOTE: no curl — the healthcheck probes with Python urllib, not curl.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-writer-nogui libreoffice-impress-nogui \
        fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r app && useradd -r -g app -d /app app \
    && mkdir -p /data/storage && chown -R app:app /app /data/storage

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app . .

USER app

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=5s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
