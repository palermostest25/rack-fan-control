#!/bin/sh
# Installs Fan Control on this machine. Without options it asks; see --help for the rest.
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
command -v python3 >/dev/null 2>&1 || { echo "Python 3.10 or later is needed: apt install python3" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python 3.10 or later is needed; this is $(python3 -V)" >&2; exit 1; }
PYTHONDONTWRITEBYTECODE=1 exec python3 "$here/scripts/installer.py" "$@"
