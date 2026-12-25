#!/usr/bin/env bash
# Direct mode: listen locally, use with port mapping / tunnel.
# Settings come from the [server] section of sshgo.conf (bind, port, user, password, ...).
# Set the password in [server] password, or leave it empty and use ~/.ssh/authorized_keys.
cd "$(dirname "$0")" || exit 1

echo "Starting sshd_lite (direct mode) ..."
exec python3 scripts/sshd_lite.py --direct --config sshgo.conf "$@"
