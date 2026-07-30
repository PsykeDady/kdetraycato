#!/usr/bin/env bash
# Launcher that works from a git checkout, without installing anything.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="$here/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m cato_kde_connector "$@"
