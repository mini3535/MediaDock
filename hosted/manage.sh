#!/bin/sh
set -eu
command -v python3 >/dev/null 2>&1 || { printf '%s\n' '需要 Python 3.10+ 来运行部署向导。Ubuntu/Debian 可运行 apt-get update && apt-get install -y python3。' >&2; exit 1; }
script=$(readlink -f "$0")
exec python3 "$(dirname "$script")/manage.py" "$@"
