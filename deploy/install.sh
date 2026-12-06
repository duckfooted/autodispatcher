#!/usr/bin/env bash
# Install autodispatcher to /opt/autodispatcher with config in /etc/autodispatcher and data in /var/lib/autodispatcher.
# Idempotent: re-running upgrades the code and dependencies without touching
# existing configuration. Usage: install.sh [--no-start] [--noninteractive]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
OPT_DIR="/opt/autodispatcher"
ETC_DIR="/etc/autodispatcher"
VAR_DIR="/var/lib/autodispatcher"
SERVICE_USER="autodispatcher"
NO_START=0
NONINTERACTIVE=0

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

for arg in "$@"; do
    case "$arg" in
        --no-start) NO_START=1 ;;
        --noninteractive) NONINTERACTIVE=1 ;;
        *) fail "usage: install.sh [--no-start] [--noninteractive]" ;;
    esac
done

[[ $(id -u) -eq 0 ]] || fail "must run as root"
command -v rsync >/dev/null || fail "rsync is required"
command -v python3 >/dev/null || fail "python3 is required"
command -v systemctl >/dev/null || fail "systemctl is required"
if ! getent passwd "$SERVICE_USER" >/dev/null; then
    useradd --system --home-dir "$OPT_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
    echo "created system user: $SERVICE_USER"
fi

install -d -m 0755 -o root -g root "$OPT_DIR" "$OPT_DIR/systemd"
install -d -m 0755 -o root -g root "$ETC_DIR"
install -d -m 0755 -o "$SERVICE_USER" -g "$SERVICE_USER" "$VAR_DIR"
install -d -m 0755 -o "$SERVICE_USER" -g "$SERVICE_USER" \
    "$VAR_DIR/dispatches" "$VAR_DIR/templates" "$VAR_DIR/data" "$VAR_DIR/data/generated"

rsync -a --delete \
    --exclude '.git' \
    --exclude '.gitignore' \
    --exclude '.gitattributes' \
    --exclude '.vscode' \
    --exclude '.venv' \
    --exclude 'venv' \
    --exclude '__pycache__' \
    --exclude '*_cache' \
    --exclude '*.egg-info' \
    --exclude 'tests' \
    --exclude 'deploy' \
    --exclude 'report.xml' \
    "$ROOT_DIR/" "$OPT_DIR/app/"

if [[ ! -x "$OPT_DIR/venv/bin/python" ]]; then
    python3 -m venv "$OPT_DIR/venv"
    "$OPT_DIR/venv/bin/pip" install --upgrade pip --quiet
fi
"$OPT_DIR/venv/bin/pip" install -r "$OPT_DIR/app/requirements.lock.txt" --quiet
"$OPT_DIR/venv/bin/pip" install --no-deps "$OPT_DIR/app" --quiet
chown -R root:root "$OPT_DIR/app" "$OPT_DIR/systemd"

if [[ ! -f "$ETC_DIR/config.toml" ]]; then
    install -m 0644 "$SCRIPT_DIR/config.toml.example" "$ETC_DIR/config.toml"
    echo "installed default config: $ETC_DIR/config.toml"
fi
if [[ ! -f "$VAR_DIR/data/data.toml" ]]; then
    install -m 0644 -o "$SERVICE_USER" -g "$SERVICE_USER" "$SCRIPT_DIR/data.toml.example" "$VAR_DIR/data/data.toml"
    echo "installed example data: $VAR_DIR/data/data.toml"
fi

if [[ ! -f "$ETC_DIR/credentials.toml" ]]; then
    install -m 0600 "$SCRIPT_DIR/credentials.toml.example" "$ETC_DIR/credentials.toml"
    echo "WARNING: installed $ETC_DIR/credentials.toml with an empty" >&2
    echo "WARNING: password; you may have to edit this before the API works." >&2
elif [[ "$(stat -c %U:%G "$ETC_DIR/credentials.toml")" != "root:root" ]]; then
    chown root:root "$ETC_DIR/credentials.toml"
    chmod 0600 "$ETC_DIR/credentials.toml"
    echo "migrated credentials ownership to root:root for systemd credential setup"
fi

PASSWORD_PRESENT=0
if [[ "$NONINTERACTIVE" -eq 1 ]]; then
    if "$OPT_DIR/venv/bin/python" "$SCRIPT_DIR/update_credentials.py" \
        set --pwfile "$ETC_DIR/credentials.toml" --file "$ETC_DIR/credentials.json" --noninteractive
    then
        PASSWORD_PRESENT=1
    else
        echo "WARNING: authentification setup failed; use update_credentials.py" >&2
        echo "to set up authentification before the first pass (see README)." >&2
    fi
fi
if [[ "$NONINTERACTIVE" -eq 0 ]]; then
    if "$OPT_DIR/venv/bin/python" "$SCRIPT_DIR/update_credentials.py" \
        set --pwfile "$ETC_DIR/credentials.toml" --file "$ETC_DIR/credentials.json"
    then
        PASSWORD_PRESENT=1
    else
        echo "WARNING: authentification setup failed; use update_credentials.py" >&2
        echo "to set up authentification before the first pass (see README)." >&2
    fi
fi
if [[ -f "$ETC_DIR/credentials.json" ]]; then
    if [[ "$(stat -c %U:%G "$ETC_DIR/credentials.json")" != "root:root" ]]; then
        chown root:root "$ETC_DIR/credentials.json"
        chmod 0600 "$ETC_DIR/credentials.json"
        echo "migrated credentials ownership to root:root for systemd credential loading"
    fi
else
    echo "WARNING: $ETC_DIR/credentials.json was not created; set up credentials before the first pass (see README)." >&2
fi

if [[ -f "$ETC_DIR/credentials.toml" ]] && [[ "$PASSWORD_PRESENT" -eq 1 ]]; then
    echo "Shredding password file after successful setup"
    shred -u $ETC_DIR/credentials.toml
fi

install -m 0644 "$SCRIPT_DIR/systemd/autodispatcher.service" "$OPT_DIR/systemd/autodispatcher.service"
install -m 0644 "$SCRIPT_DIR/systemd/autodispatcher.timer" "$OPT_DIR/systemd/autodispatcher.timer"
ln -sfn "$OPT_DIR/systemd/autodispatcher.service" /etc/systemd/system/autodispatcher.service
ln -sfn "$OPT_DIR/systemd/autodispatcher.timer" /etc/systemd/system/autodispatcher.timer
systemctl daemon-reload

install -d -m 0755 -o root -g root "$OPT_DIR/bin"
install -m 0755 -o root -g root "$SCRIPT_DIR/shared_credentials/cred_shim.py" /usr/local/sbin/dispatch-cred-shim
install -m 0755 -o root -g root "$SCRIPT_DIR/shared_credentials/cred_exchange.py" "$OPT_DIR/bin/cred-exchange"

if [[ "$NO_START" -eq 0 ]]; then
    systemctl enable --now autodispatcher.timer
fi

echo "timer status:"
systemctl list-timers autodispatcher.timer --no-pager || true
if [[ -f /etc/sudoers.d/dispatch-cred-shim ]]; then
    echo "shared credential setup is enabled: "
    echo "users can run /opt/autodispatcher/bin/cred-exchange"
else
    echo "to let others set their own credentials, "
    echo "see deploy/shared_credentials/dispatch-cred-sudoers.example"
    echo "and the 'Shared credential setup' section in the README"
fi
echo "validate a pass without pushing:"
echo "  sudo -u $SERVICE_USER $OPT_DIR/venv/bin/python -m autodispatcher \\"
echo "      --config $ETC_DIR/config.toml --dry-run"
echo "validate without any writes at all:"
echo "  sudo -u $SERVICE_USER $OPT_DIR/venv/bin/python -m autodispatcher \\"
echo "      --config $ETC_DIR/config.toml --dry-run=all"
