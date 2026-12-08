# Climate Station Explorer

**Live: [climate-station-explorer.pages.dev](https://climate-station-explorer.pages.dev/)**

Every weather station in NOAA's GHCN Daily archive on one map: 100,000+ stations, 1763 to today, about 1.15 billion station-days. Pick a station to see its whole record, or ask questions across all of them. Everything runs in your browser.

## What you can do

* **Stations:** search by name or place (accents don't matter), filter by country, network, years active and length of record, and open any station for its year day by day against normals and records, long term trends, annual precipitation, and every monthly or all time record it set.
* **Snapshot:** map one day or month everywhere: highs, lows, rain, snow, anomalies against 1991 to 2020 normals.
* **Storm:** pick any storm from the Tropical Cyclone Atlas (or paste a track) to see total rain and peak gusts at the stations it passed, then step through it day by day.
* **Events:** choose dates and draw a box to list the hottest, coldest, wettest, snowiest and windiest readings.
* **Records:** stations that broke a monthly or all time record in the last 7 or 30 days.
* **SQL:** run your own DuckDB SQL against the full archive.

Views are linkable: the address keeps the station, year, tab, storm or event lookup, so a link reopens the same view.

## How it works

`app/index.html` is the whole app: Leaflet for the map and [DuckDB WASM](https://duckdb.org/docs/api/wasm/overview) as the query engine. The data is Parquet in a Cloudflare R2 bucket, built by the scripts in [`pipeline/`](pipeline/).

Parquet stores min and max values for every row group, and DuckDB reads those first, then fetches only the byte ranges it needs with HTTP range requests. The pipeline stores the daily data twice, sorted by date and sorted by station, so both "every station on one day" and "one station's whole history" touch just a few row groups. Opening a station typically reads one or two megabytes.

A `latest.json` file points to the current build folder. Each refresh uploads a new folder and switches the pointer last, so visitors never see a half finished update.

## Settings

At the top of the script in `app/index.html`:

| Constant | What it's for |
|---|---|
| `DEFAULT_DATA_URL` | the R2 folder holding `latest.json` (try another build with `?data=https://…` in the page address) |
| `CARTO_KEY` | basemap key; without it the map falls back to OpenStreetMap tiles. Restrict it to your site's domain in the CARTO dashboard, since anything in a web page is public |
| `HURRICANE_URL` | the Tropical Cyclone Atlas, for the Storm tab and the "Storms nearby" link |

## Running it locally

```bash
cd app && python3 -m http.server 8000
```

Then open http://localhost:8000. It reads the live data from R2.

## Data

[NOAA GHCN Daily](https://www.ncei.noaa.gov/products/land-based-station/global-historical-climatology-network-daily). Values that fail NOAA's quality checks are left out. Building and refreshing the Parquet files is covered in [pipeline/README.md](pipeline/README.md).
