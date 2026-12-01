#!/bin/bash
# Worker entrypoint - waits for app:configured signal before starting Celery

set -euo pipefail

echo "=== Ampy3 Worker Entrypoint ==="

# Report the configured state: configured | unconfigured | unavailable.
# psql is installed in the image (postgresql-client). A failed query must be
# reported as "unavailable", never mistaken for a fresh, unconfigured install.
check_db_state() {
    local result
    if ! result=$(PGPASSWORD="${DATABASE_PASSWORD:-}" psql \
        -h "${DATABASE_HOST:-postgres}" \
        -U "${DATABASE_USERNAME:-ampy3}" \
        -d "${DATABASE_NAME:-ampy3}" \
        -t -A -c "SELECT EXISTS(SELECT 1 FROM config WHERE key='secret_key')" 2>/dev/null); then
        echo "unavailable"
        return 0
    fi
    if [ "$result" = "t" ]; then
        echo "configured"
    else
        echo "unconfigured"
    fi
}

# Start Celery. The image CMD carries the full command, so a plain
# `docker run <image>` must not append it to a second copy: that yields
# `celery -A app.worker.app worker celery -A app.worker.app worker`, which
# Celery rejects ("No such option: -A"). A compose entrypoint override clears
# CMD, and callers may pass worker options instead, so anything that is not
# already the celery command is appended to the default one.
start_worker() {
    if [ "${1:-}" = "celery" ]; then
        exec "$@"
    fi
    exec celery -A app.worker.app worker "$@"
}

# A configured instance must never wait for a signal published by an API that
# may have started before the worker subscribed. Retry while the DB is down,
# but log each attempt instead of silently hanging forever.
while :; do
    db_state=$(check_db_state)
    case "$db_state" in
        configured)
            echo "Instance already configured in database. Starting Celery immediately..."
            start_worker "$@"
            ;;
        unconfigured)
            break
            ;;
        *)
            echo "Database unavailable while checking configuration; retrying in 5s..." >&2
            sleep 5
            ;;
    esac
done

echo "Instance not configured. Waiting for 'app:configured' signal on Valkey..."
# Use Python with valkey library (already installed) to subscribe to the channel
python3 << 'EOF'
import sys
import time
import os

import valkey

valkey_host = os.getenv("VALKEY_HOST", "valkey")
valkey_port = int(os.getenv("VALKEY_PORT", "6379"))


def wait_for_signal():
    while True:
        print("Subscribing to app:configured channel...")
        try:
            client = valkey.Redis(
                host=valkey_host,
                port=valkey_port,
                decode_responses=True,
                socket_timeout=None,
                socket_connect_timeout=5,
            )

            # The API persists the flag before publishing. Check it both before
            # and after subscribing so a signal cannot be missed.
            if client.exists("app:configured"):
                print("Instance already configured (Valkey flag). Starting Celery worker...")
                client.close()
                return True

            pubsub = client.pubsub()
            pubsub.subscribe("app:configured")
            print("Subscribed to app:configured channel")

            if client.exists("app:configured"):
                print("Configured flag appeared during subscribe. Starting Celery worker...")
                pubsub.unsubscribe("app:configured")
                pubsub.close()
                client.close()
                return True

            for message in pubsub.listen():
                if message["type"] == "message" and message["data"] == "1":
                    print("Received app:configured signal. Starting Celery worker...")
                    client.set("app:configured", "1")
                    pubsub.unsubscribe("app:configured")
                    pubsub.close()
                    client.close()
                    return True

        except Exception as e:
            print(f"Valkey error: {e}")
            time.sleep(5)
            continue

        print("Valkey subscription ended, retrying in 5s...")
        time.sleep(5)


if __name__ == "__main__":
    wait_for_signal()
    sys.exit(0)
EOF

# If Python script returns, start Celery
echo "Received app:configured signal. Starting Celery worker..."
start_worker "$@"
