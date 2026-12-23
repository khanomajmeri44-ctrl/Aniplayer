#!/bin/sh
# Original entry point for existing bookmarks.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
exec sh "$root/install.sh" "$@"
