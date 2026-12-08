#!/usr/bin/env python3
"""
GHCN Daily -> partitioned Parquet for the Climate Station Explorer.

Runs on your own machine (needs ~60 GB free disk for the full archive, 16 GB RAM
is comfortable). Only dependency: pip install duckdb

    python build.py                       # full build, all years
    python build.py --years 1950-2026     # subset
    python build.py --steps daily         # rerun one step
    python build.py --sample 300          # tiny build from 300 stations, for testing
    python build.py --refresh 2           # monthly refresh: redo the last 2 years, reuse the rest

Output layout (one immutable version folder, plus a pointer file):

    out/
      latest.json                         {"version": "v20261128"}
      v20261128/
        manifest.json                     years, shards, row counts, schema
        stations.parquet                  one row per station, with shard number
        normals.parquet                   1991-2020 monthly normals per station
        records.parquet                   monthly records per station (all but the latest 2 years)
        daily/year=YYYY/data.parquet      sorted by (date, id)   -> "what happened on a day"
        by_station/shard=N/data.parquet   sorted by (id, date)   -> "one station's whole history"
        monthly/year=YYYY/data.parquet    sorted by (month, id)  -> fast maps and anomalies

Why two copies of the daily data: Parquet row groups carry min/max statistics,
so a reader can skip any row group whose range can't match the filter. A file
sorted by date answers date queries with one or two row groups but has to read
everything for a single station, and vice versa. Storage is cheap on R2 and
egress is free, so we store both orders and let the client pick.
"""

import argparse
import datetime as dt
import json
import os
import shutil
import sys
import time
import urllib.request
from pathlib import Path

import duckdb

# ---------------------------------------------------------------- sources
# NOAA has said the S3 prefixes may change, so we try several in order.
YEAR_URLS = [
    "https://noaa-ghcn-pds.s3.amazonaws.com/csv.gz/by_year/{y}.csv.gz",
    "https://noaa-ghcn-pds.s3.amazonaws.com/csv.gz/{y}.csv.gz",
    "https://www.ncei.noaa.gov/pub/data/ghcn/daily/by_year/{y}.csv.gz",
]
META_URLS = {
    "ghcnd-stations.txt": [
        "https://noaa-ghcn-pds.s3.amazonaws.com/ghcnd-stations.txt",
        "https://www.ncei.noaa.gov/pub/data/ghcn/daily/ghcnd-stations.txt",
    ],
    "ghcnd-countries.txt": [
        "https://noaa-ghcn-pds.s3.amazonaws.com/ghcnd-countries.txt",
        "https://www.ncei.noaa.gov/pub/data/ghcn/daily/ghcnd-countries.txt",
    ],
}

# Elements we keep, the column they become, the SQL type, and the qc bit.
# Units are NOAA's raw units: tenths of C, tenths of mm, mm, tenths of m/s.
ELEMENTS = [
    ("TMAX", "tmax", "SMALLINT", 1),
    ("TMIN", "tmin", "SMALLINT", 2),
    ("TAVG", "tavg", "SMALLINT", 4),
    ("PRCP", "prcp", "INTEGER", 8),
    ("SNOW", "snow", "INTEGER", 16),
    ("SNWD", "snwd", "INTEGER", 32),
    ("AWND", "awnd", "SMALLINT", 64),
    ("WSF2", "wsf2", "SMALLINT", 128),
    ("WSF5", "wsf5", "SMALLINT", 256),
]

PARQUET_OPTS = "FORMAT parquet, COMPRESSION zstd, COMPRESSION_LEVEL 9"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- download
def fetch(urls, dest: Path, min_age_hours=None):
    if dest.exists() and dest.stat().st_size > 0:
        if min_age_hours is None:
            return True
        age = (time.time() - dest.stat().st_mtime) / 3600
        if age < min_age_hours:
            return True
    tmp = dest.with_suffix(dest.suffix + ".part")
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "climate-explorer-build"})
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            tmp.replace(dest)
            return True
        except Exception as e:  # try the next mirror
            last = e
    log(f"  could not download {dest.name}: {last}")
    if tmp.exists():
        tmp.unlink()
    return False


def step_download(args, years):
    raw = Path(args.cache)
    raw.mkdir(parents=True, exist_ok=True)
    for name, urls in META_URLS.items():
        fetch(urls, raw / name, min_age_hours=24)
    this_year = dt.date.today().year
    for y in years:
        dest = raw / f"{y}.csv.gz"
        # recent years keep changing upstream, so refresh them if older than a day
        refresh = 24 if y >= this_year - 1 else None
        if fetch([u.format(y=y) for u in YEAR_URLS], dest, min_age_hours=refresh):
            log(f"  {y}.csv.gz  {dest.stat().st_size / 1e6:8.1f} MB")


# ---------------------------------------------------------------- daily
def pivot_sql(src_sql: str) -> str:
    """Long NOAA rows -> one wide row per station-day. Values failing QC are dropped
    and their bit is set in `qc` so nothing disappears silently."""
    cols = []
    for el, col, typ, bit in ELEMENTS:
        cols.append(f"max(v) FILTER (el = '{el}' AND q = '')::{typ} AS {col}")
    qc = " + ".join(
        f"(CASE WHEN bool_or(el = '{el}' AND q <> '') THEN {bit} ELSE 0 END)"
        for el, _, _, bit in ELEMENTS
    )
    return f"""
        SELECT id, strptime(d, '%Y%m%d')::DATE AS date,
               {', '.join(cols)},
               ({qc})::SMALLINT AS qc
        FROM ({src_sql})
        GROUP BY id, d
    """


def raw_csv_sql(path: str, sample_ids=None) -> str:
    els = ", ".join(f"'{e[0]}'" for e in ELEMENTS)
    flt = ""
    if sample_ids is not None:
        flt = "AND id IN (SELECT id FROM sample_ids)"
    # header = false plus the id <> 'ID' filter works whether or not the file has a header row
    return f"""
        SELECT id, d, el, TRY_CAST(v AS INTEGER) AS v, coalesce(trim(q), '') AS q
        FROM read_csv('{path}', header = false, delim = ',', quote = '',
                      columns = {{'id': 'VARCHAR', 'd': 'VARCHAR', 'el': 'VARCHAR', 'v': 'VARCHAR',
                                  'm': 'VARCHAR', 'q': 'VARCHAR', 's': 'VARCHAR', 't': 'VARCHAR'}},
                      null_padding = true, ignore_errors = true)
        WHERE el IN ({els}) AND id <> 'ID' AND v <> '-9999'
          AND TRY_CAST(v AS INTEGER) IS NOT NULL {flt}
    """


def ensure_sample(con, args):
    """With --sample, pick N stations once the station list has been downloaded."""
    if not args.sample:
        return
    if con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'sample_ids'").fetchone()[0]:
        return
    stations_txt = Path(args.cache) / "ghcnd-stations.txt"
    if not stations_txt.exists():
        sys.exit(f"{stations_txt} is missing. Run the download step first (it is part of the default --steps).")
    # deterministic sample, the same N stations every run
    con.execute(f"""
        CREATE TABLE sample_ids AS
        SELECT trim(substr(column0, 1, 11)) AS id
        FROM read_csv('{stations_txt.as_posix()}', header = false, delim = '\\x01', quote = '', columns = {{'column0': 'VARCHAR'}})
        ORDER BY hash(id) LIMIT {args.sample}
    """)


def step_daily(con, args, years, out: Path):
    ensure_sample(con, args)
    raw = Path(args.cache)
    for y in years:
        src = raw / f"{y}.csv.gz"
        if not src.exists():
            continue
        dest = out / "daily" / f"year={y}" / "data.parquet"
        dest.parent.mkdir(parents=True, exist_ok=True)
        t = time.time()
        sql = pivot_sql(raw_csv_sql(src.as_posix(), args.sample))
        con.execute(f"""
            COPY ({sql} ORDER BY date, id)
            TO '{dest.as_posix()}' ({PARQUET_OPTS}, ROW_GROUP_SIZE {args.rg_daily})
        """)
        n = con.execute(f"SELECT count(*) FROM '{dest.as_posix()}'").fetchone()[0]
        if n == 0:
            dest.unlink()
            dest.parent.rmdir()
            continue
        log(f"  daily {y}: {n:>12,} rows  {dest.stat().st_size / 1e6:7.1f} MB  {time.time() - t:5.1f}s")


def daily_glob(out: Path) -> str:
    return (out / "daily" / "*" / "data.parquet").as_posix()


# ---------------------------------------------------------------- stations + shards
def step_stations(con, args, out: Path):
    raw = Path(args.cache)
    log("  per-station stats (one scan over all daily files)")
    con.execute(f"""
        CREATE OR REPLACE TABLE stat AS
        SELECT id, count(*) AS n_days, min(date) AS first_date, max(date) AS last_date,
               {', '.join(f'count({c})::INTEGER AS n_{c}' for _, c, _, _ in ELEMENTS)}
        FROM read_parquet('{daily_glob(out)}')
        GROUP BY id
    """)

    # contiguous id ranges with roughly equal row counts
    con.execute(f"""
        CREATE OR REPLACE TABLE shardmap AS
        SELECT id, (floor((sum(n_days) OVER (ORDER BY id) - n_days) / {args.shard_rows}))::INTEGER AS shard
        FROM stat
    """)

    fw = lambda path: f"""(SELECT column0 AS line FROM read_csv('{path}', header = false,
                          delim = '\\x01', quote = '', columns = {{'column0': 'VARCHAR'}}))"""
    con.execute(f"""
        CREATE OR REPLACE TABLE countries AS
        SELECT substr(line, 1, 2) AS cc, trim(substr(line, 4)) AS country
        FROM {fw((raw / 'ghcnd-countries.txt').as_posix())}
    """)
    con.execute(f"""
        CREATE OR REPLACE TABLE stations AS
        WITH meta AS (
            SELECT trim(substr(line, 1, 11)) AS id,
                   TRY_CAST(trim(substr(line, 13, 8)) AS DOUBLE) AS lat,
                   TRY_CAST(trim(substr(line, 22, 9)) AS DOUBLE) AS lon,
                   TRY_CAST(trim(substr(line, 32, 6)) AS DOUBLE) AS elev,
                   nullif(trim(substr(line, 39, 2)), '') AS state,
                   trim(substr(line, 42, 30)) AS name,
                   nullif(trim(substr(line, 73, 3)), '') AS gsn,
                   nullif(trim(substr(line, 77, 3)), '') AS hcn_crn,
                   nullif(trim(substr(line, 81, 5)), '') AS wmo
            FROM {fw((raw / 'ghcnd-stations.txt').as_posix())}
        )
        SELECT m.id, m.name, m.state, substr(m.id, 1, 2) AS cc, c.country,
               round(m.lat, 4)::DOUBLE AS lat, round(m.lon, 4)::DOUBLE AS lon,
               CASE WHEN m.elev = -999.9 THEN NULL ELSE m.elev END::FLOAT AS elev,
               m.wmo, m.gsn IS NOT NULL AS gsn, m.hcn_crn,
               s.first_date, s.last_date, s.n_days,
               {', '.join(f's.n_{c}' for _, c, _, _ in ELEMENTS)},
               sm.shard
        FROM meta m
        JOIN stat s USING (id)
        JOIN shardmap sm USING (id)
        LEFT JOIN countries c ON c.cc = substr(m.id, 1, 2)
        ORDER BY m.id
    """)
    missing = con.execute("SELECT count(*) FROM stat WHERE id NOT IN (SELECT id FROM stations)").fetchone()[0]
    if missing:
        log(f"  note: {missing} station ids in the data have no metadata and were left out of stations.parquet")
    dest = out / "stations.parquet"
    con.execute(f"COPY stations TO '{dest.as_posix()}' ({PARQUET_OPTS}, ROW_GROUP_SIZE 200000)")
    n = con.execute("SELECT count(*) FROM stations").fetchone()[0]
    log(f"  stations.parquet: {n:,} stations  {dest.stat().st_size / 1e6:.1f} MB")


def step_shards(con, args, out: Path):
    if not con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'shardmap'").fetchone()[0]:
        con.execute(f"CREATE TABLE shardmap AS SELECT id, shard FROM '{(out / 'stations.parquet').as_posix()}'")
    tmp = out / "_shard_tmp"
    final = out / "by_station"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(final, ignore_errors=True)
    log("  pass 1: scatter daily rows into shards (unsorted)")
    con.execute(f"""
        COPY (SELECT d.*, sm.shard FROM read_parquet('{daily_glob(out)}') d JOIN shardmap sm USING (id))
        TO '{tmp.as_posix()}' (FORMAT parquet, COMPRESSION snappy, PARTITION_BY (shard))
    """)
    shards = sorted(int(p.name.split("=")[1]) for p in tmp.glob("shard=*"))
    log(f"  pass 2: sort {len(shards)} shards by (id, date)")
    for k in shards:
        dest = final / f"shard={k}" / "data.parquet"
        dest.parent.mkdir(parents=True, exist_ok=True)
        con.execute(f"""
            COPY (SELECT * FROM read_parquet('{(tmp / f'shard={k}' / '*.parquet').as_posix()}',
                                             hive_partitioning = false)
                  ORDER BY id, date)
            TO '{dest.as_posix()}' ({PARQUET_OPTS}, ROW_GROUP_SIZE {args.rg_station})
        """)
    shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- monthly + normals
def step_monthly(con, args, years, out: Path):
    for y in years:
        src = out / "daily" / f"year={y}" / "data.parquet"
        if not src.exists():
            continue
        dest = out / "monthly" / f"year={y}" / "data.parquet"
        dest.parent.mkdir(parents=True, exist_ok=True)
        con.execute(f"""
            COPY (
              SELECT id, month(date)::TINYINT AS month,
                     round(avg(tmax) / 10, 2)::FLOAT AS tmax,
                     round(avg(tmin) / 10, 2)::FLOAT AS tmin,
                     round(avg(tavg) / 10, 2)::FLOAT AS tavg,
                     round(avg((tmax + tmin) / 2) / 10, 2)::FLOAT AS tmean,
                     round(max(tmax) / 10, 1)::FLOAT AS tmax_hi,
                     round(min(tmin) / 10, 1)::FLOAT AS tmin_lo,
                     round(sum(prcp) / 10, 1)::FLOAT AS prcp,
                     round(max(prcp) / 10, 1)::FLOAT AS prcp_max,
                     sum(snow)::FLOAT AS snow,
                     count(tmax)::TINYINT AS n_tmax, count(tmin)::TINYINT AS n_tmin,
                     count(prcp)::TINYINT AS n_prcp, count(snow)::TINYINT AS n_snow
              FROM '{src.as_posix()}'
              GROUP BY id, month(date)
              ORDER BY month, id
            ) TO '{dest.as_posix()}' ({PARQUET_OPTS}, ROW_GROUP_SIZE 20000)
        """)
    log(f"  monthly files written")


def step_normals(con, args, out: Path):
    src = (out / "monthly" / "*" / "data.parquet").as_posix()
    dest = out / "normals.parquet"
    # WMO style 1991-2020 normals, relaxed to 20+ qualifying years so more stations qualify
    con.execute(f"""
        COPY (
          WITH m AS (SELECT * FROM read_parquet('{src}', hive_partitioning = true)
                     WHERE year BETWEEN 1991 AND 2020)
          SELECT id, month,
                 round(avg(tmax)  FILTER (n_tmax >= 20), 2)::FLOAT AS tmax,
                 round(avg(tmin)  FILTER (n_tmin >= 20), 2)::FLOAT AS tmin,
                 round(avg(tmean) FILTER (n_tmax >= 20 AND n_tmin >= 20), 2)::FLOAT AS tmean,
                 round(avg(prcp)  FILTER (n_prcp >= 25), 1)::FLOAT AS prcp,
                 round(avg(snow)  FILTER (n_snow >= 25), 1)::FLOAT AS snow,
                 count(*) FILTER (n_tmax >= 20 AND n_tmin >= 20)::TINYINT AS years_t,
                 count(*) FILTER (n_prcp >= 25)::TINYINT AS years_p
          FROM m GROUP BY id, month
          HAVING years_t >= 20 OR years_p >= 20
          ORDER BY month, id
        ) TO '{dest.as_posix()}' ({PARQUET_OPTS}, ROW_GROUP_SIZE 20000)
    """)
    n = con.execute(f"SELECT count(DISTINCT id) FROM '{dest.as_posix()}'").fetchone()[0]
    log(f"  normals.parquet: {n:,} stations with 1991-2020 normals")


def step_records(con, args, out: Path):
    """Per station and calendar month: the highest high, lowest low and wettest day on record, with the
    year each was set. Covers every year except the latest two, so the explorer can add those from the
    small monthly files and the latest daily file and tell which records were broken in the last days."""
    src = (out / "monthly" / "*" / "data.parquet").as_posix()
    dest = out / "records.parquet"
    last = con.execute(f"SELECT max(year) FROM read_parquet('{src}', hive_partitioning = true)").fetchone()[0]
    upto = last - 2
    con.execute(f"""
        COPY (
          SELECT id, month,
                 max(tmax_hi)::FLOAT AS tmax_hi, arg_max(year, tmax_hi)::SMALLINT AS tmax_hi_year,
                 min(tmin_lo)::FLOAT AS tmin_lo, arg_min(year, tmin_lo)::SMALLINT AS tmin_lo_year,
                 max(prcp_max)::FLOAT AS prcp_max, arg_max(year, prcp_max)::SMALLINT AS prcp_max_year,
                 min(year)::SMALLINT AS first_year, count(*)::SMALLINT AS years
          FROM read_parquet('{src}', hive_partitioning = true)
          WHERE year <= {upto}
          GROUP BY id, month
          ORDER BY month, id
        ) TO '{dest.as_posix()}' ({PARQUET_OPTS}, ROW_GROUP_SIZE 20000)
    """)
    n = con.execute(f"SELECT count(*) FROM '{dest.as_posix()}'").fetchone()[0]
    log(f"  records.parquet: {n:,} station-months, through {upto}")
    return upto


# ---------------------------------------------------------------- manifest
def step_manifest(con, args, out: Path, version: str):
    def files(sub, key):
        res = []
        for p in sorted((out / sub).glob(f"{key}=*/data.parquet"), key=lambda p: int(p.parent.name.split("=")[1])):
            k = int(p.parent.name.split("=")[1])
            rows = con.execute(f"SELECT sum(num_rows) FROM parquet_file_metadata('{p.as_posix()}')").fetchone()[0]
            res.append({key: k, "rows": int(rows), "bytes": p.stat().st_size})
        return res

    years = files("daily", "year")
    shards = files("by_station", "shard")
    ranges = dict(
        (r[0], (r[1], r[2]))
        for r in con.execute(f"SELECT shard, min(id), max(id) FROM '{(out / 'stations.parquet').as_posix()}' GROUP BY shard").fetchall()
    )
    for s in shards:
        s["lo"], s["hi"] = ranges.get(s["shard"], (None, None))
    monthly = files("monthly", "year")
    total_bytes = sum(p.stat().st_size for p in out.rglob("*.parquet"))
    st = con.execute(f"SELECT count(*), sum(n_days) FROM '{(out / 'stations.parquet').as_posix()}'").fetchone()
    manifest = {
        "version": version,
        "built": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source": "NOAA GHCN Daily (GHCNd), https://registry.opendata.aws/noaa-ghcn",
        "stations": int(st[0]),
        "daily_rows": sum(y["rows"] for y in years),
        "total_bytes": total_bytes,
        "units": {"tmax": "0.1 C", "tmin": "0.1 C", "tavg": "0.1 C", "prcp": "0.1 mm", "snow": "mm",
                  "snwd": "mm", "awnd": "0.1 m/s", "wsf2": "0.1 m/s", "wsf5": "0.1 m/s"},
        "qc_bits": {c: bit for _, c, _, bit in ELEMENTS},
        "years": years,
        "shards": shards,
        "monthly": [m["year"] for m in monthly],
    }
    rec = out / "records.parquet"
    if rec.exists():
        manifest["records"] = {"through": max(m["year"] for m in monthly) - 2}   # same cutoff step_records uses
    (out / "manifest.json").write_text(json.dumps(manifest, separators=(",", ":")))
    (Path(args.out) / "latest.json").write_text(json.dumps({"version": version}))
    log(f"  manifest: {len(years)} years, {len(shards)} shards, {manifest['daily_rows']:,} station-days, "
        f"{total_bytes / 1e9:.2f} GB total")


# ---------------------------------------------------------------- refresh
def plan_refresh(args, years, out: Path):
    """--refresh N: rebuild only the last N years and reuse every older year from the newest
    existing build. Reused files are hard linked (no extra disk) from out/<base>/, or downloaded
    from --reuse-url if that folder was deleted. Years found in neither place are rebuilt.
    Returns the years that still need building."""
    latest = Path(args.out) / "latest.json"
    if not latest.exists() and args.reuse_url:
        Path(args.out).mkdir(parents=True, exist_ok=True)
        fetch([f"{args.reuse_url.rstrip('/')}/latest.json"], latest)
    if not latest.exists():
        sys.exit("--refresh needs a previous build (out/latest.json, or --reuse-url). Run a full build first.")
    base = json.loads(latest.read_text())["version"]
    cutoff = dt.date.today().year - args.refresh + 1
    if base == args.version:
        # never refresh in place: the new build must be a separate folder, so the live one stays intact
        sys.exit(f"--version {args.version} is the current build. A refresh needs a new version name "
                 f"(refresh.sh does this for you).")
    base_dir = Path(args.out) / base
    log(f"  base build {base}; reusing years before {cutoff}")
    # years the previous build had at all (NOAA has nothing for the others, so skip them)
    had = None
    try:
        if (base_dir / "manifest.json").exists():
            had = {y["year"] for y in json.loads((base_dir / "manifest.json").read_text())["years"]}
        elif args.reuse_url:
            req = urllib.request.Request(f"{args.reuse_url.rstrip('/')}/{base}/manifest.json", headers={"User-Agent": "climate-explorer-build"})
            with urllib.request.urlopen(req, timeout=60) as r:   # Cloudflare refuses Python's default user agent
                had = {y["year"] for y in json.loads(r.read())["years"]}
    except Exception as e:
        log(f"  could not read the previous manifest ({e}); checking every year")
    build, reused, fetched = [], [], 0
    for y in years:
        if y >= cutoff:
            build.append(y)
            continue
        if had is not None and y not in had:
            continue
        got = []
        for sub in ("daily", "monthly"):
            rel = f"{sub}/year={y}/data.parquet"
            src, dst = base_dir / rel, out / rel
            if dst.exists():
                got.append(rel)
                continue
            if src.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(src, dst)                 # same file, no extra space
                except OSError:
                    shutil.copy2(src, dst)            # different disk: plain copy
                got.append(rel)
            elif args.reuse_url:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if fetch([f"{args.reuse_url.rstrip('/')}/{base}/{rel}"], dst):
                    got.append(rel); fetched += 1
        if len(got) == 2:
            reused += got
        else:
            for rel in got:                           # never rebuild through a hard link into the old build
                (out / rel).unlink()
            build.append(y)                           # nowhere to reuse it from: rebuild
    # tells upload.sh which files it can copy inside R2 instead of uploading again
    (Path(args.out) / f"{args.version}.reused.txt").write_text(base + "\n" + "\n".join(sorted(reused)) + "\n")
    old = [y for y in build if y < cutoff]
    log(f"  reused {len(reused)} files" + (f" ({fetched} downloaded from {args.reuse_url})" if fetched else ""))
    if old:
        log(f"  no reusable copy of {len(old)} older years, rebuilding them too: {old[:10]}{' ...' if len(old) > 10 else ''}")
    return build


# ---------------------------------------------------------------- main
def parse_years(s):
    if "-" in s:
        a, b = s.split("-")
        return list(range(int(a), int(b) + 1))
    return [int(x) for x in s.split(",")]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="out")
    ap.add_argument("--cache", default="raw", help="where NOAA downloads are kept")
    ap.add_argument("--version", default="v" + dt.date.today().strftime("%Y%m%d"))
    ap.add_argument("--years", default=f"1763-{dt.date.today().year}")
    ap.add_argument("--steps", default="download,daily,stations,shards,monthly,normals,records,manifest")
    ap.add_argument("--shard-rows", type=int, default=4_000_000, help="target station-days per shard")
    ap.add_argument("--rg-daily", type=int, default=100_000, help="row group size for daily/ files")
    ap.add_argument("--rg-station", type=int, default=50_000, help="row group size for by_station/ files")
    ap.add_argument("--sample", type=int, default=None, help="only keep N stations (quick test build)")
    ap.add_argument("--threads", type=int, default=os.cpu_count())
    ap.add_argument("--memory", default="75%")
    ap.add_argument("--refresh", type=int, default=None, metavar="N",
                    help="only rebuild the last N years; reuse older years from the newest build")
    ap.add_argument("--reuse-url", default=None,
                    help="public URL of your bucket (folder holding latest.json), used by --refresh "
                         "when the previous build's files were deleted locally")
    args = ap.parse_args()

    years = parse_years(args.years)
    steps = args.steps.split(",")
    out = Path(args.out) / args.version
    out.mkdir(parents=True, exist_ok=True)
    build_years = plan_refresh(args, years, out) if args.refresh else years

    con = duckdb.connect(str(Path(args.out) / "build.duckdb"))
    con.execute(f"SET threads = {args.threads}")
    con.execute(f"SET memory_limit = '{args.memory}'")
    con.execute(f"SET temp_directory = '{(Path(args.out) / 'tmp').as_posix()}'")
    con.execute("SET preserve_insertion_order = false")
    con.execute("DROP TABLE IF EXISTS sample_ids")   # re-pick each run so --sample N always means N

    t0 = time.time()
    for step in steps:
        log(f"== {step}")
        if step == "download":
            step_download(args, build_years)
        elif step == "daily":
            step_daily(con, args, build_years, out)
        elif step == "stations":
            step_stations(con, args, out)
        elif step == "shards":
            step_shards(con, args, out)
        elif step == "monthly":
            step_monthly(con, args, build_years, out)
        elif step == "normals":
            step_normals(con, args, out)
        elif step == "records":
            step_records(con, args, out)
        elif step == "manifest":
            step_manifest(con, args, out, args.version)
        else:
            sys.exit(f"unknown step {step}")
    log(f"done in {(time.time() - t0) / 60:.1f} min -> {out}")


if __name__ == "__main__":
    main()
