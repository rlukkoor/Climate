# Climate

Two linked web apps about weather and climate history, each a single page on Cloudflare Pages with no server code.

| Site | What it is | Live |
|---|---|---|
| [Climate Station Explorer](climate-station-explorer/) | Daily weather records from 100,000+ stations worldwide, 1763 to today, queried right in the browser | [climate-station-explorer.pages.dev](https://climate-station-explorer.pages.dev/) |
| [Tropical Cyclone Atlas](tropical-cyclone-atlas/) | About 15,500 storm tracks from 1842 to 2026: hurricanes, typhoons, cyclones, medicanes, winter storms and Arctic lows | [tropical-cyclone-atlas.pages.dev](https://tropical-cyclone-atlas.pages.dev/) |

## How it fits together

![Architecture](docs/architecture.svg)

The interesting part is the explorer. NOAA's GHCN Daily archive (about 1.15 billion station-days) is converted to Parquet once, stored in Cloudflare R2, and queried by DuckDB running in the browser. DuckDB reads Parquet's row group statistics first, then fetches only the byte ranges a query needs, so opening a station or mapping a single day pulls a few megabytes out of 7.6 GB. There's no API and no database server, just static files.

The atlas takes the opposite approach: its track data is small enough to ship inside `index.html` as compressed JSON, so the whole site is one file.

The two sites link to each other:

* **Storms nearby** on any station opens the atlas's globe, showing every storm that passed within 200 km.
* **Ground observations** on a storm opens the explorer with the stations along its track.
* The explorer's **Storm** tab loads the atlas's tracks directly, so you can pick any storm and see rain and wind at the stations it passed. The atlas's `_headers` file allows that cross-site read.

## Folder layout

```
Climate/
  deploy.sh                    unzip updates and deploy the sites that changed
  docs/architecture.svg
  climate-station-explorer/
    app/index.html             the site
    pipeline/                  builds the Parquet data and uploads it to R2
  tropical-cyclone-atlas/
    index.html                 the site, data included
    _headers, icons
```

## Deploying

The sites deploy straight to Cloudflare with wrangler. This repository is the source and documentation only: Cloudflare doesn't build from it.

```bash
bash deploy.sh ~/Downloads/update.zip    # put new files in place, deploy the sites they changed
bash deploy.sh explorer                  # or: cyclones, all
```

`deploy.sh` uploads only what each site serves: the explorer's `app/` folder, and the atlas folder minus notes. Pipeline scripts and data never go to Cloudflare.

Refreshing the weather data is separate: see [the pipeline README](climate-station-explorer/pipeline/README.md).

## Data and credits

* **Weather:** [NOAA GHCN Daily](https://www.ncei.noaa.gov/products/land-based-station/global-historical-climatology-network-daily), Menne et al., NOAA National Centers for Environmental Information.
* **Storm tracks:** [HURDAT2](https://www.nhc.noaa.gov/data/#hurdat) (NOAA National Hurricane Center), [IBTrACS](https://www.ncei.noaa.gov/products/international-best-track-archive) (Knapp et al., NOAA NCEI), JTWC best tracks. Extratropical and Arctic lows come from forecasters' surface analyses and the [ERA5](https://cds.climate.copernicus.eu/) reanalysis (Copernicus Climate Change Service). Each storm page names its own sources.
* **Maps:** [Leaflet](https://leafletjs.com/), basemaps © [CARTO](https://carto.com/attributions) and © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
* **Query engine:** [DuckDB WASM](https://duckdb.org/docs/api/wasm/overview).
