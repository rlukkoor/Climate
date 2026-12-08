# Climate Station Explorer: data pipeline

This turns NOAA's GHCN Daily archive into Parquet files that the explorer queries straight from R2 with DuckDB WASM. No server, no API, just files and HTTP range requests.

## What gets built

```
out/
  latest.json                        {"version": "v20261128"}   (the only file that changes)
  v20261128/
    manifest.json                    years, shards, row counts, sizes
    stations.parquet                 one row per station, incl. which shard holds it
    normals.parquet                  1991 to 2020 monthly normals per station
    records.parquet                  monthly records per station, all but the latest 2 years (Records tab)
    daily/year=YYYY/data.parquet     sorted by (date, id)
    by_station/shard=N/data.parquet  sorted by (id, date)
    monthly/year=YYYY/data.parquet   sorted by (month, id)
```

The daily data is stored twice, in two sort orders. Parquet keeps min and max stats for every row group, so a reader can skip any chunk that can't match. Sorted by date, "every station on 29 Aug 2005" touches one or two row groups. Sorted by station, "this station's whole history" touches a handful of row groups in one shard. R2 has no egress fees, so the second copy costs storage only.

Rows are wide (one per station-day) with tmax, tmin, tavg, prcp, snow, snwd, awnd, wsf2 and wsf5 in NOAA's raw units. Values that failed NOAA's QC are dropped, and the `qc` bitmask records which ones, so nothing disappears silently.

## 1. Build

Needs Python 3.10+ and `pip install duckdb`. Plan on roughly 60 GB of free disk for the downloads plus output.

```bash
python build.py --sample 300 --years 1990-2025   # quick trial run, a few minutes
python build.py                                  # the full archive, 1763 to today
```

Downloads are cached in `raw/` and skipped on rerun (the current and previous year refresh if older than a day). Steps can be rerun on their own: `--steps daily,monthly`. The manifest step prints the real totals at the end.

Useful knobs: `--shard-rows` (station-days per shard, default 4M), `--rg-daily` and `--rg-station` (row group sizes), `--memory` and `--threads`.

## 2. Upload to R2

1. Create a bucket (say `ghcn`) and an R2 API token with Object Read & Write.
2. Configure rclone once (command at the top of `upload.sh`).
3. `BUCKET=ghcn ./upload.sh`

Version folders are uploaded with a one year immutable cache header, then `latest.json` is flipped last with a five minute cache. Visitors never see a half uploaded build.

## 3. Public access and CORS

Connect a custom domain to the bucket (R2 > bucket > Settings > Custom Domains), for example `ghcn-data.yourdomain.com`. Use that rather than the `r2.dev` URL: `r2.dev` is rate limited and skips Cloudflare's cache, and the cache matters here because every cached range request is one less billed R2 read.

Then add a CORS policy. Replace the origins first. Either paste `cors-dashboard.json` into the bucket's CORS editor, or run

```bash
npx wrangler r2 bucket cors set ghcn --file cors-wrangler.json
```

`Content-Range` has to be in the exposed headers or DuckDB can't read byte ranges.

## 4. Point the app at it

In `index.html` set `DEFAULT_DATA_URL` to your domain (the folder holding `latest.json`). You can also test any build with `?data=https://...` in the page URL. Optional: `HURRICANE_URL` for a link back to the Hurricane Track Archive, and `EXTENSION_REPO` if you want to self host DuckDB's Parquet extension instead of loading it from extensions.duckdb.org.

Deploy the site with `bash ~/Projects/Climate/deploy.sh explorer`.

## 5. Keep it fresh

NOAA updates GHCN Daily every day. Once a month, run

```bash
./refresh.sh
```

It rebuilds only the last 2 years (`YEARS=3 ./refresh.sh` for more) and reuses every older year from your newest build, hard linked so they take no extra disk. `upload.sh` copies those reused files inside R2 instead of uploading them again, checks that every file the manifest lists is in the bucket, removes stray files, and only then switches `latest.json`. Afterwards the script deletes everything local except `daily/` and `monthly/` of the newest build, which the next refresh reuses.

If you delete that local copy too, the refresh downloads the older years from your bucket instead (`REUSE_URL` in `refresh.sh`, which defaults to this project's r2.dev URL). That first run is a 7.5 GB download; later ones are quick again.

`upload.sh` lists older versions still in the bucket when it finishes. Keep the previous one for a cycle in case you need to roll back (point `latest.json` at it), then remove it with the `rclone purge` line it prints.

NOAA occasionally revises older data too, so a full rebuild (`python build.py`) once a year or so picks those up.

## Costs

R2 Standard is $0.015 per GB-month after 10 GB free, reads are $0.36 per million after 10 million free each month, and egress is free. Every range request is a read, which is why the app always targets exact files instead of globbing the whole archive.

## Linking with the Hurricane Track Archive

The archive's storm panel has a "Ground observations" link (set `CLIMATE_EXPLORER_URL` in its index.html). It only appears when a track comes within 300 km of land and ends in 1763 or later. The link carries the whole track in the URL:

```
https://your-explorer.pages.dev/#view=storm&name=Katrina%202005&pts=lat,lon,YYYYMMDDHH;...&r=150
```

Going the other way, set `HURRICANE_URL` in the explorer and each station gets a "Storms nearby" button that opens the archive at `#near=lat,lon,200`.

## Records tab

`build.py` now ends with a `records` step that writes `records.parquet`: each station's hottest, coldest and wettest day for every calendar month, with the year, covering everything except the latest two years. The explorer's Records tab adds the newer monthly and daily files on top, so it can tell which records fell in the last 7 or 30 days. The file comes from the monthly summaries, so the step takes seconds. Your next `./refresh.sh` adds it automatically; until then the Records tab says the file is missing and everything else works as before.
