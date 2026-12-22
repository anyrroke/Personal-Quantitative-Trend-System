#!/bin/bash
# Daily archive of public Cboe options sentiment data (no key). Run by launchd after the US close
# (scripts/launchd/com.pqp.cboe-archive.plist); safe to run by hand at any time.
#  - data/cboe/cboe_put_call_daily.csv : put/call volume + open interest per section, merged
#  - data/cboe/snapshots/<date>.json   : term structure + readings as of that run
#  - data/cboe/archive.log             : one block per run
# --days 7 re-fetches the last week, so days missed while the Mac was off are filled in.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$REPO/data/cboe"
mkdir -p "$OUT/snapshots"
cd "$REPO"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S %z') ==="
  uv run python scripts/options_sentiment.py --days "${CBOE_ARCHIVE_DAYS:-7}" \
    --save-dir "$OUT" --json "$OUT/snapshots/$(date '+%Y-%m-%d').json"
  echo "exit 0"
} >>"$OUT/archive.log" 2>&1 || { echo "exit $?" >>"$OUT/archive.log"; exit 1; }
