#!/usr/bin/env bash
# Reverse mode: client dials out to the relay, no port mapping needed.
# Auth is by client_id + token only (no SSH password).
# Put the token in sshgo.conf next to this script, or set SSHGO_RELAY_TOKEN.
cd "$(dirname "$0")" || exit 1
source scripts/pyenv.sh || exit 1

if [ -f sshgo.conf ]; then
    echo "Starting sshd_lite reverse mode using sshgo.conf ..."
    exec "$PY" scripts/sshd_lite.py --config sshgo.conf "$@"
else
    # Fallback: change these values for your deployment.
    export SSHGO_RELAY_TOKEN="${SSHGO_RELAY_TOKEN:-CHANGE_ME}"
    echo "Starting sshd_lite reverse mode to 1.2.3.4:7000 as customer-linux-01 ..."
    exec "$PY" scripts/sshd_lite.py --connect 1.2.3.4:7000 --client-id customer-linux-01 "$@"
fi
