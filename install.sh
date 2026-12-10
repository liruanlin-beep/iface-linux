#!/usr/bin/env bash
set -eu
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
prefix="${HOME}/.local"
python_command="${IFACE_PYTHON:-python3}"
while (($#)); do
    case "$1" in
        --prefix) prefix="${2:?--prefix needs a directory}"; shift 2 ;;
        --python) python_command="${2:?--python needs an executable}"; shift 2 ;;
        -h|--help) echo 'Usage: bash install.sh [--prefix DIR] [--python PYTHON3]'; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done
exec "$python_command" "$root/terminal_release.py" install --prefix "$prefix"
