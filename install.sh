#!/bin/sh
# Keep the launcher independent of the caller's directory and shell profile.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if ! command -v python3 >/dev/null 2>&1; then
  printf '%s\n' 'Python 3.10+ is required for the installer. See docs/guide/install.md for the Docker-only method.' >&2
  exit 1
fi
exec python3 -I "$root/deploy/docker/manage.py" "$@"
