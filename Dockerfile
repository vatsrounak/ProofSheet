# Single-service image: FastAPI serves the built frontend at / plus POST /api/verify and GET /api/health.
# Z3 alone is enough. LibreOffice (soffice) is not installed; Calc agreement is only shown when Calc ran.

# ---- Stage 1: build the Vite frontend into frontend/dist
FROM node:20-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- Stage 2: Python 3.12 runtime
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app:/app/backend \
    PORT=8000
WORKDIR /app

# Install the runtime dependencies from pyproject.toml, skipping the test-only packages.
COPY pyproject.toml ./
RUN python -c "import re,tomllib; d=tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']; print('\n'.join(x for x in d if re.split(r'[<>=!~\[ ]',x)[0].lower() not in ('pytest','hypothesis')))" > /tmp/requirements.txt \
 && pip install --no-cache-dir -r /tmp/requirements.txt

COPY backend/ ./backend/
COPY fixtures/ ./fixtures/
COPY --from=frontend /build/frontend/dist ./frontend/dist

EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn backend.web.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
