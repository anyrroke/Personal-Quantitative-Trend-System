#!/usr/bin/env bash
# Restart the local PersonalQuantPlatform (graceful stop, then start; data kept).
set -euo pipefail
"$(dirname "$0")/pqp-stop.sh" "$@"
exec "$(dirname "$0")/pqp-start.sh"
