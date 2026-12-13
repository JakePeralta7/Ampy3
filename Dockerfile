# --- Frontend builder ---
# Digest-pinned so an upstream tag move cannot silently change the toolchain.
FROM node:26-alpine@sha256:0b8e30cad39525bc7475b098af04fae90f37a981945a51bc129288087ec9129f AS web-builder

# Keep in step with packageManager in web/package.json.
RUN npm i -g pnpm@12.21.0

WORKDIR /app/web

# Install dependencies first (cached until lockfile changes)
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
ENV PNPM_CONFIG_STRICT_DEP_BUILDS=false
RUN CI=true pnpm install --frozen-lockfile

# Copy source files (excluding node_modules via .dockerignore)
COPY web/src ./src
COPY web/ui-components ./ui-components
COPY web/icons ./icons
COPY web/public ./public
COPY web/index.html web/tsconfig.json web/vite.config.ts web/biome.json ./

RUN pnpm run build

# Remove dev dependencies to reduce layer size
RUN rm -rf node_modules


# --- Python dependency builder ---
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS builder

# Install cryptography from binary wheels to avoid requiring Rust toolchain
# (wheels available for manylinux; only falls back to source on unsupported archs)
WORKDIR /app

# Install from the lockfile (uv.lock exported to requirements.lock). Hashes are
# verified here, so the image cannot silently pick up a different wheel.
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes --prefer-binary \
    --only-binary=cryptography --prefix=/install -r requirements.lock


# --- Base production image (shared by web + worker) ---
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS base

RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg curl postgresql-client && \
    rm -rf /var/lib/apt/lists/*

# Run as a non-root user inside the container
RUN groupadd --system app && useradd --system --gid app --home-dir /app appuser

WORKDIR /app

# Copy installed dependencies from builder (without the package source)
COPY --from=builder /install /usr/local
# Copy source code and alembic directly from host (avoids builder cache issues)
COPY src/ ./src
COPY alembic/ ./alembic
COPY docker/ ./docker
COPY migrate.py ./migrate.py
COPY pyproject.toml ./

# Make entrypoint scripts executable
RUN chmod +x /app/docker/entrypoint.py /app/docker/worker-entrypoint.sh

# Install the package itself without touching the locked dependencies
RUN pip install --no-cache-dir --no-deps -e .

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app/src
ENV APP_ENV=production

USER appuser

# --- Web image (API + SPA) ---
FROM base AS web

COPY --from=web-builder /app/web/dist /app/web/dist
EXPOSE 8000
ENTRYPOINT ["python", "/app/docker/entrypoint.py"]

# --- Worker image (no frontend) ---
FROM base AS worker
ENTRYPOINT ["/app/docker/worker-entrypoint.sh"]
CMD ["celery", "-A", "app.worker.app", "worker"]
