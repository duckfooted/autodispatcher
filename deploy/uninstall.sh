#!/usr/bin/env bash
# Uninstall autodispatcher: stop the timer, remove units and /opt/autodispatcher.
# Configuration and data under /etc/autodispatcher and /var/lib/autodispatcher are KEPT
# unless --purge is given. Usage: uninstall.sh [--purge]
set -euo pipefail

SERVICE_USER="autodispatcher"
PURGE=0

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

for arg in "$@"; do
    case "$arg" in
        --purge) PURGE=1 ;;
        *) fail "usage: uninstall.sh [--purge]" ;;
    esac
done

[[ $(id -u) -eq 0 ]] || fail "must run as root"

if command -v systemctl >/dev/null; then
    systemctl disable --now autodispatcher.timer 2>/dev/null || true
    systemctl stop autodispatcher.service 2>/dev/null || true
    rm -f /etc/systemd/system/autodispatcher.service /etc/systemd/system/autodispatcher.timer
    systemctl daemon-reload
else
    echo "systemctl not found; removing unit symlinks only" >&2
    rm -f /etc/systemd/system/autodispatcher.service /etc/systemd/system/autodispatcher.timer
fi
rm -rf /opt/autodispatcher
echo "removed: /opt/autodispatcher and unit symlinks"
echo "kept: /etc/autodispatcher (contains credentials) and /var/lib/autodispatcher (jobs, templates, push history)"

if [[ "$PURGE" -eq 1 ]]; then
    echo "PURGING /etc/autodispatcher and /var/lib/autodispatcher; this destroys credentials and push history."
    rm -rf /etc/autodispatcher /var/lib/autodispatcher
    if getent passwd "$SERVICE_USER" >/dev/null; then
        userdel "$SERVICE_USER" || echo "WARNING: could not remove user $SERVICE_USER" >&2
    fi
    echo "purge complete"
fi
