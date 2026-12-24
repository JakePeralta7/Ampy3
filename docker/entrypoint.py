#!/usr/bin/env python
"""Entrypoint script for Ampy3 web service.

Waits for PostgreSQL, checks whether first-run setup is needed and starts
uvicorn. Forwarded headers are resolved by the application's own ASGI
middleware from the UI-owned proxy settings (ADR 0019); uvicorn's separate
--proxy-headers layer is deliberately not enabled.
"""

import os
import sys
import time

try:
    import psycopg
except ImportError:
    psycopg = None


def build_database_url() -> str:
    """Construct DATABASE_URL from environment variables.

    DATABASE_USERNAME and DATABASE_PASSWORD are required.
    DATABASE_HOST, DATABASE_PORT, and DATABASE_NAME fall back to the
    compose defaults (postgres / 5432 / ampy3) when unset.
    """
    username = os.environ.get("DATABASE_USERNAME")
    password = os.environ.get("DATABASE_PASSWORD")

    if not username or not password:
        raise ValueError("DATABASE_USERNAME and DATABASE_PASSWORD env vars are required")

    host = os.environ.get("DATABASE_HOST") or "postgres"
    port = os.environ.get("DATABASE_PORT") or "5432"
    db = os.environ.get("DATABASE_NAME") or "ampy3"

    # Percent-encode credentials so reserved characters do not break the URL.
    # ``quote`` (not ``quote_plus``) is required for URL userinfo: ``+`` is a
    # literal plus, not a space.
    from urllib.parse import quote

    encoded_username = quote(username, safe="")
    encoded_password = quote(password, safe="")

    return f"postgresql://{encoded_username}:{encoded_password}@{host}:{port}/{db}"


def parse_database_url(database_url: str) -> tuple[str, str, str, int, str]:
    """Split a PostgreSQL URL into (user, password, host, port, db).

    ``urllib.parse`` does not percent-decode the userinfo components, so they
    are unquoted explicitly here.
    """
    from urllib.parse import unquote, urlparse

    parsed = urlparse(database_url)
    if parsed.scheme != "postgresql":
        raise ValueError(f"Invalid DATABASE_URL scheme: {database_url}")

    return (
        unquote(parsed.username or ""),
        unquote(parsed.password or ""),
        parsed.hostname or "postgres",
        parsed.port or 5432,
        parsed.path.lstrip("/") or "ampy3",
    )


def wait_for_database(max_retries: int = 30, retry_delay: int = 1) -> bool:
    """Wait for PostgreSQL to be ready.

    Returns True if database is ready, False if max retries exceeded.
    """
    try:
        database_url = build_database_url()
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return False

    # Parse connection string using urllib.parse for robustness
    try:
        user, password, host, port, db = parse_database_url(database_url)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return False

    print(f"Waiting for PostgreSQL at {host}:{port}...", file=sys.stderr)

    for attempt in range(max_retries):
        try:
            if psycopg:
                conn = psycopg.connect(
                    user=user, password=password, host=host, port=port, dbname=db
                )
                conn.close()
            else:
                import subprocess

                subprocess.run(
                    ["pg_isready", "-h", host, "-p", str(port), "-U", user],
                    check=True,
                    capture_output=True,
                )
            print("PostgreSQL is ready", file=sys.stderr)
            return True
        except Exception as e:
            if attempt < max_retries - 1:
                print(
                    f"  Attempt {attempt + 1}/{max_retries}: {e}. Retrying in {retry_delay}s...",
                    file=sys.stderr,
                )
                time.sleep(retry_delay)
            else:
                print(f"  Failed after {max_retries} attempts: {e}", file=sys.stderr)

    return False


def build_uvicorn_cmd() -> list[str]:
    """Build the uvicorn command (proxy headers are the app's job)."""
    cmd = ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]

    # Check if initial setup is required
    setup_needed = check_setup_required()
    if setup_needed:
        print("Setup required: navigate to http://localhost/ to configure", file=sys.stderr)
    else:
        print("Setup completed, starting normally", file=sys.stderr)

    return cmd


def check_setup_required() -> bool:
    """Check if initial setup is needed (secret_key not in config table)."""
    try:
        database_url = build_database_url()

        if not psycopg:
            return True

        # Parse connection string using urllib.parse for robustness
        try:
            user, password, host, port, db = parse_database_url(database_url)
        except ValueError as e:
            print(f"WARNING: {e}", file=sys.stderr)
            return True

        conn = psycopg.connect(user=user, password=password, host=host, port=port, dbname=db)
        cursor = conn.cursor()

        # Query config table for secret_key
        cursor.execute("SELECT value FROM config WHERE key = %s", ("secret_key",))
        result = cursor.fetchone()

        cursor.close()
        conn.close()

        return not result  # Setup needed if secret_key not found

    except Exception as e:
        print(f"WARNING: Could not check setup status: {e}", file=sys.stderr)
        return True  # Assume setup needed on error


if __name__ == "__main__":
    # Wait for database
    if not wait_for_database():
        print("ERROR: Could not connect to database", file=sys.stderr)
        sys.exit(1)

    # Build and exec uvicorn command
    cmd = build_uvicorn_cmd()
    print(f"Executing: {' '.join(cmd)}", file=sys.stderr)

    # Use os.execvp to replace the current process with uvicorn
    os.execvp(cmd[0], cmd)
