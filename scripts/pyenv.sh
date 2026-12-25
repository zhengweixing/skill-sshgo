# Sourced by sshgo_*.sh. Sets $PY to a python3 (3.8+) that has paramiko.
# Uses the system python if paramiko is importable; otherwise creates
# <repo>/.venv and installs paramiko there (works with PEP 668 "externally managed" pythons).
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PY=""
for cand in "${PYTHON:-}" python3 python; do
    [ -n "$cand" ] || continue
    if command -v "$cand" >/dev/null 2>&1 && \
       "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
        PY="$cand"
        break
    fi
done

if [ -z "$PY" ]; then
    echo "Python 3.8+ not found. Install it first, e.g." >&2
    echo "  Debian/Ubuntu: sudo apt install python3 python3-venv" >&2
    echo "  RHEL/CentOS:   sudo yum install python3" >&2
    echo "  macOS:         brew install python" >&2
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
