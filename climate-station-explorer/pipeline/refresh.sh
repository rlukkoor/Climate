#!/usr/bin/env bash
# Monthly refresh: rebuild the last 2 years of GHCN Daily, reuse everything older, upload,
# then delete local files the next refresh won't need.
#
#   ./refresh.sh
#   REUSE_URL=https://pub-xxxx.r2.dev/ ./refresh.sh   # if the local out/<previous build> was deleted
set -euo pipefail
cd "$(dirname "$0")"
export BUCKET=${BUCKET:-ghcn}
YEARS=${YEARS:-2}
if [ ! -f out/latest.json ] && [ -n "${REUSE_URL:-}" ]; then
  mkdir -p out && curl -fsS "${REUSE_URL%/}/latest.json" -o out/latest.json
fi
PREV=$(python3 -c "import json; print(json.load(open('out/latest.json'))['version'])")
NEW=v$(date +%Y%m%d%H%M)   # date and time, so a refresh never reuses the live build's name

python3 build.py --version "$NEW" --refresh "$YEARS" ${REUSE_URL:+--reuse-url "$REUSE_URL"}
./upload.sh            # stops here (and keeps every file) if anything failed

# Keep only what the next refresh reuses: daily/ and monthly/ of the newest build.
[ "$PREV" != "$NEW" ] && rm -rf "out/$PREV" "out/$PREV.reused.txt"
rm -rf raw out/tmp out/build.duckdb "out/$NEW/by_station" out/.reused-*.txt out/*.reused.txt
echo "Local copy trimmed to $(du -sh out | cut -f1)."
