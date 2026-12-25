# Sourced by sshgo_*.sh. Sets $PY to a python3 that has paramiko.
# Uses the system python3 if paramiko is importable; otherwise creates
# <repo>/.venv and installs paramiko there (works with PEP 668 "externally managed" pythons).
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-python3}"

if ! command -v "$PY" >/dev/null 2>&1; then
    echo "python3 not found. Install Python 3 first." >&2
    exit 1
fi

if ! "$PY" -c "import paramiko" >/dev/null 2>&1; then
    VENV="$ROOT/.venv"
    if [ ! -x "$VENV/bin/python" ]; then
        echo "paramiko not found, creating $VENV and installing paramiko ..."
        "$PY" -m venv "$VENV" || { echo "failed to create venv (try: apt install python3-venv)" >&2; exit 1; }
    fi
    if ! "$VENV/bin/python" -c "import paramiko" >/dev/null 2>&1; then
        "$VENV/bin/python" -m pip install -q paramiko || { echo "pip install paramiko failed" >&2; exit 1; }
    fi
    PY="$VENV/bin/python"
fi
