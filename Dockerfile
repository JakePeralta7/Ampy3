# --- Frontend builder ---
# Digest-pinned so an upstream tag move cannot silently change the toolchain.
FROM node:26-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS web-builder

# Keep in step with packageManager in web/package.json.
RUN npm i -g pnpm@12.21.0

WORKDIR /app/web

# Install dependencies first (cached until lockfile changes)
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
ENV PNPM_CONFIG_STRICT_DEP_BUILDS=false
RUN CI=true pnpm install --frozen-lockfile

# Copy source files (excluding node_modules via .dockerignore)
COPY web/src ./src
COPY web/icons ./icons
COPY web/public ./public
COPY web/index.html web/tsconfig.json web/vite.config.ts web/biome.json ./

RUN pnpm run build

# Remove dev dependencies to reduce layer size
RUN rm -rf node_modules


# --- Python dependency builder ---
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS builder

# Install cryptography from binary wheels to avoid requiring Rust toolchain
# (wheels available for manylinux; only falls back to source on unsupported archs)
WORKDIR /app

# Install from the lockfile (uv.lock exported to requirements.lock). Hashes are
# verified here, so the image cannot silently pick up a different wheel.
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes --prefer-binary \
    --only-binary=cryptography --prefix=/install -r requirements.lock


# --- Base production image (shared by the single app image) ---
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS base

# PostgreSQL 19 client tools (pg_dump/pg_restore) for the backup producer,
# matching the server major pinned in compose.yaml. Debian's own
# postgresql-client may lag the server major and pg_dump refuses to dump a
# newer server. The series name must match this base image's Debian release;
# apt verifies the key via Signed-By (gpgv), so gnupg is not required.
RUN export DEBIAN_FRONTEND=noninteractive \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt trixie-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg postgresql-client-19 \
    && rm -rf /var/lib/apt/lists/*

# Run as a non-root user inside the container
RUN groupadd --system app && useradd --system --gid app --home-dir /app appuser

WORKDIR /app

# Copy installed dependencies from builder (without the package source)
COPY --from=builder /install /usr/local
# Copy source code and alembic directly from host (avoids builder cache issues)
COPY app/ ./app
COPY alembic/ ./alembic
COPY alembic.ini ./alembic.ini
COPY docker/ ./docker
COPY migrate.py ./migrate.py
COPY pyproject.toml ./

# Make entrypoint scripts executable
RUN chmod +x /app/docker/entrypoint.py /app/docker/worker-entrypoint.sh

# Install the package itself without touching the locked dependencies
RUN pip install --no-cache-dir --no-deps -e .

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
ENV APP_ENV=production

USER appuser

# --- Single app image (API + SPA; the worker runs it with a Compose
# entrypoint/command override) ---
FROM base AS web

COPY --from=web-builder /app/web/dist /app/web/dist
EXPOSE 80
ENTRYPOINT ["python", "/app/docker/entrypoint.py"]
