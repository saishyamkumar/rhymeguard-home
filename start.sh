#!/usr/bin/env bash
# Convenience launcher for RhymeGuard Home (forwards any CLI flags to run.py).
set -euo pipefail
cd "$(dirname "$0")"
exec python3 run.py "$@"
