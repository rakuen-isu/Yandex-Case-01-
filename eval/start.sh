#!/bin/sh
set -eu
here=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
exec python3 -X utf8 -u "$here/run_batch.py" "$@"
