FROM node:22-bookworm-slim AS console
WORKDIR /src/web
COPY web/ ./
RUN npm ci --no-audit --no-fund && npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY app/__init__.py ./app/
RUN pip install --no-cache-dir . \
    && groupadd --gid 10001 mutsumi \
    && useradd --uid 10001 --gid 10001 --create-home mutsumi \
    && install -d -o mutsumi -g mutsumi -m 0700 /app/data

COPY app/ ./app/
COPY --from=console /src/app/admin/static/ ./app/admin/static/
COPY clients/sync/ ./clients/sync/

USER 10001:10001
EXPOSE 8000 19471
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
