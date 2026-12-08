#!/bin/bash
# deploy.sh: puts new files from Claude's zips in place and deploys the climate sites to Cloudflare.
#
#   bash ~/Projects/Climate/deploy.sh ~/Downloads/update.zip      unzip into Climate, deploy the sites it changed
#   bash ~/Projects/Climate/deploy.sh ~/Downloads/update.zip --no-deploy   just put the files in place
#   bash ~/Projects/Climate/deploy.sh explorer cyclones           deploy those sites as they are
#   bash ~/Projects/Climate/deploy.sh all                         deploy both sites
#   bash ~/Projects/Climate/deploy.sh                             shows this help
#
# Names (folder name or short name): climate-station-explorer (explorer, climate),
# tropical-cyclone-atlas (cyclones, atlas, hurricanes).
#
# A zip holds paths laid out like the Climate folder, e.g. tropical-cyclone-atlas/index.html or
# climate-station-explorer/pipeline/build.py. Files are added or replaced, never deleted. A site is deployed
# only when the zip changed something it serves: pipeline scripts and READMEs never go to Cloudflare.
cd "$(dirname "$0")" || exit 1
ROOT=$(pwd)

project() {   # folder -> Cloudflare project name (same names here)
  echo "$1"
}
folder() {    # any accepted name -> folder
  case "$1" in
    explorer|climate|station|stations|climate-station-explorer) echo climate-station-explorer ;;
    cyclones|cyclone|atlas|hurricanes|hurricane|tropical-cyclone-atlas) echo tropical-cyclone-atlas ;;
    *) echo "" ;;
  esac
}
ALL="climate-station-explorer tropical-cyclone-atlas"

# what goes up for a site: its app/ folder if it has one, otherwise the site folder minus local-only things
SKIP=" pipeline out raw dist node_modules .wrangler .git .DS_Store __MACOSX README.md "
webdir() {
  if [ -d "$ROOT/$1/app" ]; then echo "$ROOT/$1/app"; else echo "$ROOT/$1"; fi
}
serves() {    # does this path (relative to Climate) end up on the site?
  local f=${1#*/}
  case "$f" in pipeline/*|README.md|*/README.md|.DS_Store|*/.DS_Store) return 1 ;; esac
  return 0
}

if [ $# -eq 0 ]; then
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
fi

want=""; deploy=1
for a in "$@"; do
  case "$a" in
    --no-deploy) deploy=0 ;;
    all) want="$want $ALL" ;;
    *.zip)
      z="${a/#\~/$HOME}"
      [ -f "$z" ] || { echo "No such zip: $z"; exit 1; }
      tmp=$(mktemp -d)
      unzip -q -o "$z" -d "$tmp" || { echo "Could not unzip $z"; rm -rf "$tmp"; exit 1; }
      src="$tmp"
      # also accept a zip whose top folder is Climate/
      if [ -d "$tmp/Climate" ]; then src="$tmp/Climate"; fi
      echo "== Unzipping $(basename "$z")"
      while IFS= read -r f; do
        f=${f#./}
        case "$f" in /*|*..*) echo "   skipped unsafe path: $f"; continue ;; esac
        mkdir -p "$ROOT/$(dirname "$f")"
        if [ -f "$ROOT/$f" ] && cmp -s "$src/$f" "$ROOT/$f"; then echo "   unchanged  $f"; continue; fi
        [ -f "$ROOT/$f" ] && st="updated" || st="new"
        cp "$src/$f" "$ROOT/$f" && echo "   $st$( [ $st = new ] && echo '    ' || echo '')  $f"
        site=${f%%/*}
        if [ -n "$(folder "$site")" ] && serves "$f"; then want="$want $site"; fi
        case "$f" in */refresh.sh|*/upload.sh|deploy.sh) chmod +x "$ROOT/$f" ;; esac
      done < <(cd "$src" && find . -type f ! -name .DS_Store ! -path './__MACOSX/*' | sort)
      rm -rf "$tmp"
      ;;
    *)
      f=$(folder "$a")
      if [ -z "$f" ]; then echo "Unknown site: $a"; exit 1; fi
      want="$want $f" ;;
  esac
done

list=""
for f in $want; do case " $list " in *" $f "*) ;; *) list="$list $f" ;; esac; done
list=${list# }

if [ -z "$list" ]; then echo; echo "No site files changed, nothing to deploy."; exit 0; fi
if [ $deploy = 0 ]; then echo; echo "Not deploying. When ready: bash $ROOT/deploy.sh $list"; exit 0; fi

ok=""; failed=""
for f in $list; do
  p=$(project "$f"); w=$(webdir "$f")
  echo
  echo "== Deploying $f to $p"
  [ -d "$w" ] || { echo "   missing folder $w"; failed="$failed $f"; continue; }
  # stage only what the site serves (skipped folders are never read, so pipeline data costs nothing)
  stage=$(mktemp -d)
  for e in "$w"/* "$w"/.[!.]*; do
    [ -e "$e" ] || continue
    n=$(basename "$e")
    case "$SKIP" in *" $n "*) continue ;; esac
    case "$n" in *.zip|*.part) continue ;; esac
    cp -R "$e" "$stage/"
  done
  find "$stage" -name .DS_Store -delete
  (cd "$stage" && npx wrangler pages deploy . --project-name="$p" --branch=main --commit-dirty=true)
  if [ $? -eq 0 ]; then ok="$ok $f"; else failed="$failed $f"; fi
  rm -rf "$stage"
done

echo
[ -n "$ok" ] && echo "Deployed:$ok"
[ -n "$failed" ] && { echo "FAILED:$failed"; exit 1; }
exit 0
