#!/usr/bin/env bash
# Upload a build to Cloudflare R2 with rclone.
#
# One time setup (R2 dashboard > Manage API tokens > Object Read & Write):
#   rclone config create r2 s3 provider=Cloudflare \
#     access_key_id=YOUR_KEY secret_access_key=YOUR_SECRET \
#     endpoint=https://YOUR_ACCOUNT_ID.r2.cloudflarestorage.com acl=private no_check_bucket=true
#
# Usage:  BUCKET=ghcn ./upload.sh            (uploads out/<version>/ then flips latest.json)
set -euo pipefail
BUCKET=${BUCKET:-ghcn}
REMOTE=${REMOTE:-r2}
OUT=${OUT:-out}
VERSION=$(python3 -c "import json; print(json.load(open('$OUT/latest.json'))['version'])")
REUSED="$OUT/$VERSION.reused.txt"
EXCLUDE=()

# Safety checks against what's live, before anything is written or deleted.
# Set FORCE=1 to override (for example to deliberately publish a smaller build).
LIVE=$(rclone cat "$REMOTE:$BUCKET/latest.json" 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin)['version'])" 2>/dev/null || true)
if [ -n "$LIVE" ] && [ "${FORCE:-0}" != "1" ]; then
  if [ "$LIVE" = "$VERSION" ]; then
    echo "Stopping: $VERSION is the version visitors are using right now. Live files are cached for a year,"
    echo "so a changed build must go into a new version folder. Rebuild with a new --version."
    exit 1
  fi
  SHRINK=$(rclone cat "$REMOTE:$BUCKET/$LIVE/manifest.json" 2>/dev/null | python3 -c "
import json, sys
live = json.load(sys.stdin); new = json.load(open('$OUT/$VERSION/manifest.json'))
if len(new['years']) < len(live['years']) or new['daily_rows'] < 0.97 * live['daily_rows']:
    print(f\"{len(new['years'])} years and {new['daily_rows']:,} station-days, but the live {live['version']} has \"
          f\"{len(live['years'])} years and {live['daily_rows']:,}\")
" 2>/dev/null || true)
  if [ -n "$SHRINK" ]; then
    echo "Stopping: the new build is smaller than what's live: $SHRINK."
    echo "Nothing was uploaded or deleted. Check the build log; FORCE=1 overrides."
    exit 1
  fi
fi

# After `build.py --refresh`, older years are identical to the previous build. Copy those inside
# R2 (fast, nothing leaves your Mac) and leave them out of the upload below.
if [ -f "$REUSED" ]; then
  BASE=$(head -n 1 "$REUSED")
  tail -n +2 "$REUSED" | sed '/^$/d' > "$OUT/.reused-files.txt"
  if [ -s "$OUT/.reused-files.txt" ] && [ "$BASE" != "$VERSION" ]; then
    echo "Copying $(wc -l < "$OUT/.reused-files.txt" | tr -d ' ') unchanged files from $BASE to $VERSION inside R2"
    rclone copy "$REMOTE:$BUCKET/$BASE" "$REMOTE:$BUCKET/$VERSION" \
      --files-from "$OUT/.reused-files.txt" --transfers 32 --checkers 32 --s3-no-check-bucket
    sed 's|^|/|' "$OUT/.reused-files.txt" > "$OUT/.reused-exclude.txt"
    EXCLUDE=(--exclude-from "$OUT/.reused-exclude.txt")
  fi
fi

echo "Uploading $OUT/$VERSION to $REMOTE:$BUCKET/$VERSION"
# Version folders never change once written, so browsers and Cloudflare can cache them forever.
rclone copy "$OUT/$VERSION" "$REMOTE:$BUCKET/$VERSION" \
  --exclude "_shard_tmp/**" ${EXCLUDE[@]+"${EXCLUDE[@]}"} \
  --transfers 32 --checkers 32 --s3-no-check-bucket --s3-chunk-size 64M \
  --header-upload "Cache-Control: public, max-age=31536000, immutable" \
  --progress

# Make sure everything the manifest lists is really there before switching visitors over.
MISSING=$(python3 - "$OUT/$VERSION/manifest.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
files = ["stations.parquet", "normals.parquet", "manifest.json"]
files += [f"daily/year={y['year']}/data.parquet" for y in m["years"]]
files += [f"by_station/shard={s['shard']}/data.parquet" for s in m["shards"]]
files += [f"monthly/year={y}/data.parquet" for y in m["monthly"]]
if m.get("records"):
    files.append("records.parquet")
print("\n".join(files))
PY
)
REMOTE_FILES=$(rclone lsf -R --files-only "$REMOTE:$BUCKET/$VERSION")
LOST=$(comm -23 <(echo "$MISSING" | sort) <(echo "$REMOTE_FILES" | sort) || true)
if [ -n "$LOST" ]; then
  echo "Not switching: these files are missing in $REMOTE:$BUCKET/$VERSION:"; echo "$LOST" | head -20
  exit 1
fi

# Remove anything in this version folder the manifest doesn't list (e.g. leftovers from an earlier
# upload under the same name), so the bucket holds exactly this build.
EXTRA=$(comm -13 <(echo "$MISSING" | sort) <(echo "$REMOTE_FILES" | sort) || true)
if [ -n "$EXTRA" ]; then
  echo "Removing $(echo "$EXTRA" | wc -l | tr -d ' ') stale files from $VERSION"
  echo "$EXTRA" > "$OUT/.reused-stale.txt"
  rclone delete "$REMOTE:$BUCKET/$VERSION" --files-from "$OUT/.reused-stale.txt"
fi

# The pointer goes last, so visitors switch to the new version only once it is fully there.
rclone copyto "$OUT/latest.json" "$REMOTE:$BUCKET/latest.json" \
  --s3-no-check-bucket --header-upload "Cache-Control: public, max-age=300"

echo "Live: $VERSION"
OLD=$(rclone lsf --dirs-only "$REMOTE:$BUCKET" | sed 's|/$||' | grep '^v[0-9]' | grep -v "^$VERSION$" || true)
if [ -n "$OLD" ]; then
  echo "Older versions still in the bucket (safe to remove once the site works):"
  for v in $OLD; do echo "  rclone purge $REMOTE:$BUCKET/$v"; done
fi
