#!/bin/bash
# Copies what the daily archives (Cboe sentiment + implied volatility) need OUT of ~/Downloads,
# because macOS privacy protection (TCC) does not let launchd jobs read the Downloads folder.
# Run it again after changing src/pqp, scripts/options_sentiment.py, scripts/iv_daily_archive.py
# or config/watchlist.seed.yaml.
#
#   <DEST>/src/pqp, *.py, config/          code copy (rsync --delete, no __pycache__)
#   <DEST>/.venv                           its own Python 3.11 env, same package versions as repo
#   <DEST>/run.sh                          what launchd runs
#   <DEST>/data/cboe, <DEST>/data/iv       the archives; the repo's data/cboe and data/iv link here
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${PQP_ARCHIVE_HOME:-$HOME/Library/Application Support/pqp-cboe-archive}"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
mkdir -p "$DEST/src" "$DEST/config" "$DEST/scripts" "$DEST/data/cboe/snapshots" "$DEST/data/iv"
rsync -a --delete --exclude '__pycache__' "$REPO/src/pqp/" "$DEST/src/pqp/"
cp "$REPO/scripts/options_sentiment.py" "$DEST/options_sentiment.py"
# iv_daily_archive.py finds the seed list at ../config/ relative to itself
cp "$REPO/scripts/iv_daily_archive.py" "$DEST/scripts/iv_daily_archive.py"
cp "$REPO/config/watchlist.seed.yaml" "$DEST/config/watchlist.seed.yaml"

# every third-party package of the repo environment, same versions (the IV archive needs
# yfinance / pandas and their dependencies; the project itself is not installed)
uv pip freeze --exclude-editable --python "$REPO/.venv/bin/python" > "$DEST/requirements.txt"
[ -x "$DEST/.venv/bin/python" ] || uv venv --quiet --python 3.11 "$DEST/.venv"
uv pip install --quiet --python "$DEST/.venv/bin/python" -r "$DEST/requirements.txt"

cat > "$DEST/run.sh" <<'RUN'
#!/bin/bash
# Daily Cboe options sentiment + implied volatility archives (launchd: com.pqp.cboe-archive).
# Code is a copy made by
# PersonalQuantPlatform/scripts/cboe_archive_sync.sh - edit the repo, then re-run that script.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$HERE/data/cboe"
mkdir -p "$OUT/snapshots"
cd "$HERE"
{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S %z') ==="
  PYTHONPATH="$HERE/src" "$HERE/.venv/bin/python" "$HERE/options_sentiment.py" --days "${CBOE_ARCHIVE_DAYS:-7}" \
    --save-dir "$OUT" --json "$OUT/snapshots/$(date '+%Y-%m-%d').json"
  echo "exit $?"
} >>"$OUT/archive.log" 2>&1
IV="$HERE/data/iv"
mkdir -p "$IV"
{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S %z') ==="
  PYTHONPATH="$HERE/src" "$HERE/.venv/bin/python" "$HERE/scripts/iv_daily_archive.py" --save-dir "$IV"
  echo "exit $?"
} >>"$IV/archive.log" 2>&1
RUN
chmod +x "$DEST/run.sh"
echo "synced to $DEST at $(date "+%Y-%m-%d %H:%M") (working tree, may include uncommitted changes)"
