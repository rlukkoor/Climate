# Tropical Cyclone Atlas

**Live: [tropical-cyclone-atlas.pages.dev](https://tropical-cyclone-atlas.pages.dev/)**

About 15,500 storm tracks from 1842 to 2026 on maps and a 3D globe: every Atlantic hurricane since 1851, typhoons, cyclones in the Indian Ocean and Southern Hemisphere, plus medicanes, South Atlantic storms, major winter storms and Arctic lows.

## What you can do

* **Hurricanes** (Atlantic, East and Central Pacific, Mediterranean, South Atlantic, winter storms) and **Typhoons & Cyclones** (West Pacific, North Indian, South-West Indian Ocean, Australian region, South Pacific) maps, with search and filters for years, category, storm type and landfall.
* **Globe:** the same tracks on a 3D globe. Pick any place to list every storm that passed near it.
* **Storm pages:** the full track with intensity at each fix, landfalls, wind radii where available, which agency each part of the track came from, and a link to ground observations in the Climate Station Explorer.
* **Seasons, Records, Compare and Catalog:** season totals and ACE against normal, basin records, storms side by side, and the full list.

Links go straight to a storm (`#AL122005`) or to the storms near a place (`#near=29.95,-90.07,200`).

## How it works

The whole site is `index.html`. The track data is embedded in it as compressed JSON and unpacked in the browser, so there's no data server and nothing else to load besides map tiles. Tracks are delta encoded per fix to keep the file around 4.4 MB.

`_headers` adds a CORS header so the [Climate Station Explorer](../climate-station-explorer/) can read the tracks for its Storm tab. The icons are the favicon and home screen icons.

## Data

* [HURDAT2](https://www.nhc.noaa.gov/data/#hurdat) from the NOAA National Hurricane Center: Atlantic since 1851, East and Central Pacific since 1949.
* [IBTrACS](https://www.ncei.noaa.gov/products/international-best-track-archive) from NOAA NCEI for every other basin, plus provisional tracks for the current year.
* JTWC best tracks and b-decks, regional agency data, forecasters' surface analyses and the ERA5 reanalysis for recent storms, extratropical systems and Arctic lows. Each storm page lists its sources, and recently added or revised tracks are marked with the date.

Winds follow each source's convention (1 minute sustained for NHC and JTWC, 10 minute for most other agencies); the storm page says which.
