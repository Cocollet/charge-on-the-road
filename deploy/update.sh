#!/bin/sh
# Install or update the application on a Debian 13 machine. Run as root, safe to run again at any time.
# Needs git, python3 and uv (in /usr/local/bin); the code is a clone in /opt/charge-on-the-road.
#
# Everything runs inside main(), so the shell has read the whole script before
# `git pull` replaces this file.
set -eu

APP=/opt/charge-on-the-road
NAME=charge-on-the-road
export UV_PYTHON_PREFERENCE=only-system

main() {
    umask 022  # the service reads these files as another user, whatever the caller had set
    cd "$APP"
    old=$(git rev-parse --short HEAD)
    git pull --ff-only -q
    new=$(git rev-parse --short HEAD)
    echo "code: $old -> $new"

    /usr/local/bin/uv sync --frozen --no-dev --compile-bytecode --quiet
    # The service cannot write next to the code: compile now, as root
    .venv/bin/python -m compileall -q chargeontheroad

    id cotr >/dev/null 2>&1 || useradd --system --home-dir "/var/lib/$NAME" --shell /usr/sbin/nologin cotr
    [ -e "/etc/$NAME.env" ] || install -m 0600 deploy/example.env "/etc/$NAME.env"

    install -m 0644 "deploy/$NAME.service" "/etc/systemd/system/$NAME.service"
    systemctl daemon-reload
    systemctl enable --quiet "$NAME"
    systemctl restart "$NAME"

    for _ in $(seq 1 30); do
        if .venv/bin/python -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8000/health", timeout=2)' 2>/dev/null; then
            echo "service: up on port 8000 ($new)"
            exit 0
        fi
        sleep 2
    done
    echo "service: no answer on /health after 60 s" >&2
    systemctl --no-pager status "$NAME" >&2 || true
    exit 1
}

main "$@"
