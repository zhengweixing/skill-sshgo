#!/usr/bin/env bash
# Reverse mode: client dials out to the relay, no port mapping needed.
# Auth is by client_id + token only (no SSH password).
# Settings come from the [client] section of sshgo.conf next to this script.
cd "$(dirname "$0")" || exit 1
source scripts/pyenv.sh || exit 1

if [ ! -f sshgo.conf ]; then
    echo "sshgo.conf not found. Run: cp sshgo.conf.example sshgo.conf, then fill in [client]." >&2
    exit 1
fi
echo "Starting sshd_lite reverse mode using sshgo.conf ..."
exec "$PY" scripts/sshd_lite.py --config sshgo.conf "$@"
