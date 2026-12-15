# WxTiles Explorer (Modern Rebuild)

This workspace is a modernized rebuild of the public WxTiles Leaflet demo:
https://metoceanapi.github.io/wxtiles-leaflet/

## What this includes

- Leaflet basemap with weather overlay support via `@metoceanapi/wxtiles-leaflet`
- A redesigned, responsive interface with modern typography and controls
- Dataset, variable, and optional time-step controls
- Live cursor longitude/latitude readout

## Run locally

This is a static site, so you can open `index.html` directly, or serve the folder with any static server.

Example using Python:

```bash
python -m http.server 8080
```

Then open `http://localhost:8080` (portal landing page).

- Route forecast explorer: `http://localhost:8080/route/`
- Main explorer: `http://localhost:8080/main/`
- Main explorer extended: `http://localhost:8080/main-extended/`
- Threshold explorer: `http://localhost:8080/threshold/`
- Compare explorer: `http://localhost:8080/compare/`

## Publish online (GitHub Pages)

This repo now includes a Pages deployment workflow at `.github/workflows/deploy-pages.yml`.

1. Create a GitHub repository for this folder (or use your existing one).
2. Push this project to the `main` branch.
3. In GitHub, go to **Settings -> Pages**.
4. Under **Build and deployment**, set **Source** to **GitHub Actions**.
5. The workflow **Deploy Static Site to GitHub Pages** publishes on pushes to `main`,
   manual dispatches and a 10-minute schedule.

After deployment, your URLs will be:

- Portal landing: `https://<your-user-or-org>.github.io/<repo>/`
- Route forecast explorer: `https://<your-user-or-org>.github.io/<repo>/route/`
- Main explorer: `https://<your-user-or-org>.github.io/<repo>/main/`
- Main explorer extended: `https://<your-user-or-org>.github.io/<repo>/main-extended/`
- Threshold explorer: `https://<your-user-or-org>.github.io/<repo>/threshold/`
- Compare explorer: `https://<your-user-or-org>.github.io/<repo>/compare/`

This keeps your local version unchanged while making an online version available.

## Route Forecast Explorer

The Route Forecast Explorer (`/route/`) provides interactive route planning and meteorological/oceanographic voyage forecasting:

- **GUI Route Definition**:
  - Click on the Leaflet map to add and drag waypoints.
  - Interactive route metrics: total distance (in nautical miles and kilometers), transit duration, and arrival times (ETA in UTC and Local).
  - Preloaded sample passages (e.g. Cook Strait, Hauraki Gulf, English Channel).
  - Client-side GPX / GeoJSON route import and export.
- **Speed & Unit Flexibility**:
  - Set vessel/craft speed in `knots`, `km/h`, or `m/s` with instantaneous conversion and ETA recalculation.
  - Configurable departure date and time with quick offset buttons (`Now`, `+6h`, `+12h`, `+24h`).
- **Along-Track Weather & Marine Forecast**:
  - Discretizes the route into checkpoints based on speed and leg distances.
  - Correlates each checkpoint's time of passage with the nearest WxTiles forecast timesteps.
  - Samples Significant Wave Height ($H_s$), 10m Wind Speed, and Wind Direction.
  - Computes relative wind angle (Headwind, Beam Reach, Crosswind, Tailwind) based on vessel heading.
- **Visual Profile & Reporting**:
  - High-DPI canvas along-route profile chart with dual Y-axes (Wave Height & Wind Speed) and relative wind direction arrows.
  - Interactive hover scrubber synchronizing the chart position with a live marker on the Leaflet map.
  - Detailed checkpoint data table and 1-click CSV export.

## Notes

- The weather layer uses `https://tiles.metoceanapi.com/data/`.
- If your environment requires an API key, update `main.js` and pass custom request headers to `WxAPI`.

## Radar-led rain nowcast (pySTEPS)

In the **Main explorer**, select **Weather display -> Rain nowcast: radar + WRF (pySTEPS)**.
The map displays georeferenced rain-rate overlays with a UTC forecast-time selector,
play/stop, opacity control, reload button and product-specific mm/h legend. Switching back restores
the normal WxTiles weather/radar layer. Serve the site over HTTP; the forecast manifest
cannot be fetched reliably from a `file:` URL.

The default published product is **Radar-led blend mean**:

- The initial field is the latest **numerical NZ radar** observation, converted from
  reflectivity to estimated rain rate with the explicitly assumed **Z = 200 R^1.6**.
  This is not a calibrated radar rain-rate analysis; rain type, hail and attenuation
  can bias the estimate. Rates below 0.1 mm/h are dry/transparent; missing pixels
  remain unknown, not dry.
- Motion is estimated with **pySTEPS Lucas-Kanade optical flow** from the last three
  radar scans, not from WRF winds. Each pair's displacement is normalized by its
  actual elapsed time: the feed commonly alternates 7- and 8-minute intervals.
- Through **+60 minutes**, the forecast is **100% radar extrapolation / 0% WRF**.
  Then the WRF fraction increases linearly to **50% at +120 minutes**. There is no
  model-only fill outside advected radar coverage. The map and status show the
  contribution at each lead.
- Later guidance uses actual WRF forecast precipitation, linearly interpolated in
  time to each radar-origin forecast lead, not a second wind-driven extrapolation.
  All six ECMWF/GFS/UKMO-driven 4/8 km WRF members are retained as correlated guidance.

The selector also offers **Radar-only extrapolation**, **WRF-only comparison**,
blended-member spread and each radar/WRF member. Spread is model disagreement,
**not calibrated forecast uncertainty or a probability**. It is zero in the first
hour **by construction**, not because the radar nowcast is certain.
Spread has its own scale: the lowest bin starts at zero and the next starts at
0.01 mm/h, so valid zero and small differences are visible. Transparent spread
pixels indicate missing coverage, not zero disagreement.
There are 13 frames per product: the initial field and +10 through +120 minutes.
Only the initial radar field represents an observation-derived estimate;
future frames are predictions, even when labelled 100% radar.

### Generate the radar-led nowcast

```powershell
.\.venv\Scripts\python.exe -m pip install -r tools\requirements-nowcast.txt
.\.venv\Scripts\python.exe tools\generate_radar_nowcast.py
```

Add `--terrain` to include the experimental terrain products described below.
The deployment workflow includes this option; the default selected product remains
the original radar-led blend.

The **Rain sources, motion and WRF members** disclosure lists scan times, Z-R
assumptions, optical-flow evidence, WRF cycles and bracketing valid times.
Model cycles may differ, but each member is interpolated to the exact same forecast
times. Unsupported radar units, gaps over 15 minutes, untrackable wet radar and
missing model time brackets fail explicitly rather than substituting model winds,
clamping times or silently reverting to model-only predictions. Fully dry scans
may use explicitly identified zero-motion persistence.

Radar must be no more than **20 minutes old** when selected and published. GitHub
Actions schedules generation and deployment every **10 minutes**, and also generates
a forecast on pushes to `main` and manual workflow dispatches. Open viewers check
for newly published output every minute, preserving the selected product and lead.
**Reload forecast** fetches published output; it does not run Python.
Because GitHub may delay or skip cron jobs, each workflow run also dispatches the
next run 10 minutes after it started; the cron schedule is a backup that restarts
this chain if it stops. Source or generation failures prevent a new deployment
but do not stop the chain. The previous published forecast stays in place and the viewer shows
**STALE RADAR / REGENERATE** after 20 minutes; a reload cannot make old data current.
The deployment waits for the uploaded artifact and verifies that the public
manifest and a forecast frame match the generated run. If Pages reports success
but still serves an older forecast, verification fails after retries; the next
refresh remains scheduled. Check GitHub Actions run logs for these failures.
An independent 10-minute monitor reports once per published forecast if its radar
input is over 30 minutes old and both artifact-unavailability and failed-publication
errors have occurred since that forecast was generated. It opens a GitHub issue
and fails its workflow so GitHub can email the workflow creator if failure emails
are enabled. Monitor errors also fail the workflow; GitHub scheduling can be delayed.
Local output still requires running the command above.
The numerical tiles can be PNG even at a `.webp` URL. Their v1 data header is checked;
explicit HTTP 204 `x-not-found`/`y-not-found` responses are reported as unknown
coverage. Other request or encoding errors fail rather than being treated as dry.
The common zoom-5 grid is coarser than native radar resolution.

### Android rain alerts

The experimental [Android rain-alert app](android-rain-alert/README.md) checks
this forecast at the phone's location and can notify when rain is predicted in
the next 40 minutes. Android background checks and the forecast are not
reliable enough for warning-quality use. The generator publishes separate
alert images that distinguish missing coverage from dry pixels; the updated
generator must be deployed before the app can use the public forecast.

An experimental [iPhone Rain Alert project](ios-rain-alert/README.md) is also
available. It has not yet been built or tested on an iPhone. iOS controls
background scheduling, so timely checks and notifications cannot be guaranteed.

### Experimental flow-dependent terrain adjustment

Select **Terrain-adjusted radar (experimental)** in the forecast product selector.
The existing radar-led blend and radar-only extrapolation are unchanged. Terrain
products use radar-derived optical flow for movement and **no WRF precipitation**;
WRF supplies atmospheric forcing only. They are an uncalibrated experiment, not
validated improvements or a warning service.

```powershell
.\.venv\Scripts\python.exe tools\generate_radar_nowcast.py --terrain
.\.venv\Scripts\python.exe -m unittest tools.test_terrain_nowcast tools.test_radar_nowcast tools.test_nz_ensemble
```

The six WRF feeds currently expose winds at **10 m and 100 m AGL**, not upper-air
or cloud-layer wind profiles. All six members use the following verified numerical
fields, interpolated between forecast times to every radar forecast lead:

- Earth-relative eastward/northward winds at both heights: weighted 25% at 10 m
  and 75% at 100 m. These drive uplift, not replacement storm motion.
- **2 m relative humidity and temperature**, **sea-level pressure**, **cloud
  cover**, and **CAPE**. Approximate surface pressure is obtained hypsometrically
  from sea-level pressure, DEM height and 2 m temperature. Surface vapour content
  and a dewpoint-based lifting-condensation-level proxy gate the response;
  cloud cover reduces clear-sky response and CAPE damps it in convection.
- Wind orientation and all field units/standard names are checked. Missing inputs
  remain unknown, rather than becoming calm winds or dry air.

Terrain comes from public [Mapzen Terrain Tiles on AWS](https://registry.opendata.aws/terrain-tiles/)
in Terrarium format (zoom 7), with no API key. Negative elevations are clamped to
zero before 4x4 averaging onto the forecast grid, so ocean bathymetry cannot create
uplift. A Gaussian filter with sigma one forecast cell smooths terrain before
gradients are calculated. Ground distances use Web Mercator's latitude-dependent
scale correction; array rows increase northward. This is roughly 3–4 km working
resolution across NZ, not a valley-scale downscaling product.

Kinematic uplift is `w = u * dh/dx + v * dh/dy` in m/s. A signed `tanh(w / 0.3)`
response, gated by moisture/cloud and CAPE, defines an equilibrium terrain factor.
Moisture uses a reference specific humidity of 0.008 kg/kg and an LCL decay scale
of 1000 m; CAPE damping is `1 / (1 + CAPE / 500)`. A two-point upwind average
(current position and 5 minutes upstream in the low-level wind) approximates
delayed fallout/spillover. These response scales and the height weights are
**experimental choices, not coefficients fitted to NZ rainfall**.

To avoid simply multiplying terrain enhancement already present in radar, each
lead uses the new equilibrium factor divided by the **initial factor transported
with the radar motion**. The log ratio relaxes with a 20-minute response time and
is bounded to a total **0.5x–2x** adjustment relative to radar-only extrapolation.
It is calculated from the original forecast at every lead, not compounded each
step. The initial radar frame is unchanged; dry radar stays dry and coverage
gaps remain unknown.

Four separate products are published:

- **Terrain-adjusted radar:** equal-weight mean of six terrain-forced radar
  members, in mm/h.
- **Terrain-member spread:** correlated forcing sensitivity in mm/h, **not**
  calibrated forecast error; zero at lead zero by construction.
- **Terrain upslope forcing:** mean kinematic uplift in m/s, positive for upslope
  and negative for downslope. It is not observed atmospheric vertical velocity.
- **Terrain enhancement / shadow:** mean percentage adjustment relative to
  radar-only advection. Brown is suppression, teal enhancement and grey near-zero;
  transparent pixels are unknown. This is adjustment potential in dry pixels,
  not newly generated rainfall or a probability.

Surface fields cannot establish cloud depth, cloud-layer humidity, stability,
flow blocking or microphysical fallout accurately. Downslope wind is not proof of
a rain shadow. Optical flow can still contain terrain-related growth/decay biases.
Skill must be evaluated using independent subsequent radar/gauge observations
before considering a change to the default forecast.

DEM downloads are cached in `.cache/nowcast-dem/` (ignored by Git); Actions restores
the same static cache. No new Python dependencies are required. If terrain
downloads, metadata or calculations fail, generation reports a warning and
publishes the unchanged base products with an explicit **Experimental terrain
unavailable** message, not old terrain imagery disguised as fresh data.

**DEM attribution:** Mapzen Terrain Tiles. New Zealand terrain: Copyright 2011
Crown copyright (c) Land Information New Zealand and the New Zealand Government
(All rights reserved), licensed under
[CC BY 3.0 NZ](https://creativecommons.org/licenses/by/3.0/nz/).
Global SRTM/GMTED2010 data courtesy of USGS; ETOPO1 data from NOAA.
Elevation has been clamped, averaged and smoothed as described above; these
modifications are not endorsed by the data providers. See the
[provider attribution and licence details](https://github.com/tilezen/joerd/blob/master/docs/attribution.md).
Full terrain provenance, assumptions, parameters and attribution also appear in
the viewer's sources disclosure.

### Generate the model-only NZ WRF semi-ensemble

The previous model-only product is still available for independent comparison runs:

```powershell
.\.venv\Scripts\python.exe tools\generate_nz_ensemble.py
```

This replaces the main manifest with model-only output; run the radar generator again
to restore the radar-led default. The model-only generator obtains the latest cycle for each feed from
`https://tiles.metoceanapi.com/data/`, then selects the latest **shared valid time
at or before now**. An exact common time can be supplied with
`--valid-time "2026-12-07T20:00:00Z"`; unavailable or unaligned times fail explicitly.
`--interval`, `--horizon` and `--output` have the same defaults as the snapshot tool.
No member is silently dropped if a feed fails, and the previous published manifest
remains intact on failure. HTTPS uses the operating system's certificate trust via
`truststore`; certificate verification is not disabled.

Input tiles for both generators are **numerical, quantized uint16 WxTiles fields**, not screenshots or
rendered rain colours. Their RG channels hold data and the B-channel header holds
the value limits. The one-pixel tile border is removed. All members use the common
zoom-5 Web Mercator pixel grid over the intersection of their domains; this display
grid does not add native model resolution. In the model-only generator each member's
rain is extrapolated independently with pySTEPS before averaging. A statistical pixel requires **all six**
members to be valid at that lead; missing coverage remains transparent rather than
being treated as dry or allowing a changing member count.

The model-only generator uses winds at **100 m**, not the historical
snapshot's 200 m winds. Wind orientation is verified against the feed's
`eastward_wind_at_100m_above_ground_level` and
`northward_wind_at_100m_above_ground_level` metadata. Positive u is eastward and
positive v is northward: advection follows the direction **toward** which the air
moves, not the meteorological direction **from** which wind is reported.
These feed components are already earth-relative; applying native WRF grid-to-earth
rotation again would be wrong. The conversion to projected pixels includes map scale.
Array y coordinates are normalized south-to-north, then flipped once for north-up PNGs.
These WRF winds are **not used in the radar-led generator**.
Model-only output is flagged **HISTORICAL / NOT CURRENT** when its input valid time
is over three hours from now. Generation time never replaces source valid time.

Native WRF grid-relative U/V require separate treatment, as described in the
[WRF wind-rotation documentation](https://wrf-python.readthedocs.io/en/latest/user_api/generated/wrf.uvmet.html).
The local snapshot tool handles grid-relative physical winds on conformal projections
with map-scale factors, and rotates/scales earth-relative winds into projected axes.
Contradictory CF component metadata is rejected. The original 1990 NetCDF conversion
does **not** retain enough metadata to establish which reference its U/V use;
that file's earlier east/north choice remains an assumption, not a confirmed property.

### Generate from a WRF snapshot

Python runs separately from the viewer; no Python application server is needed for display.
Install the numerical dependencies in your virtual environment, then generate the static output.
For example, in Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -r tools\requirements-nowcast.txt
.\.venv\Scripts\python.exe tools\generate_rain_nowcast.py "C:\path\to\wrf.nc" --wind-reference earth
.\.venv\Scripts\python.exe -m http.server 8080
```

Open `http://localhost:8080/main/`. The default output is `main/nowcast/manifest.json`
plus transparent PNGs in an immutable per-run subdirectory. Images are reprojected from
the CF model grid to Web Mercator (including the NZ domain's dateline crossing), not
simply stretched from a Lambert grid onto geographic bounds. The manifest is replaced
only after all frames are written. To publish on GitHub Pages, include the manifest
and its referenced run directory in the deployed repository. The raw NetCDF stays local.
The Pages workflow always generates and publishes the radar-led product instead.

Supported input is the CF-converted WRF layout used by the supplied snapshot:

- `Precipitation_rate_surface(time1, y, x)` in `kg/m2/s`, `kg m-2 s-1` or `mm/h`;
  mass flux is converted to mm/h, not treated as accumulated rain.
- `u-component_of_wind_height_above_ground` and
  `v-component_of_wind_height_above_ground(time1, height_above_ground, y, x)` in `m/s`.
- Regular projected `x` and `y` axes in metres or kilometres and a CF `grid_mapping`.
- An exact requested wind height, default **200 m**, with heights expressed in metres.

Options include `--time-index 0`, `--wind-height 200`, `--interval 10`, `--horizon 120`,
`--size 900` and `--output <directory>`. Horizon must be a positive multiple of interval.
The wind reference is deliberately required: `--wind-reference earth` assumes east/north
components and rotates/scales them into model-grid pixels; `grid` assumes model-grid
x/y components in physical m/s, including projection-scale correction. The supplied
snapshot does not identify that convention; its historical demonstration **assumes
east/north**, as recorded in the manifest and viewer. Its valid time is
**1990-01-01 00:00 UTC**, not current weather. Running this command replaces the main
manifest with a single-member product; the viewer supports all three manifest formats.
Unsupported units, missing heights, invalid grids and missing wind values fail explicitly.

### Scientific limitations

The radar extrapolation does not predict storm initiation, growth or decay.
The model-only/snapshot generators instead advect rain with low-level winds, which
are only a storm-motion proxy. None of these products is calibrated for forecast skill,
warning use or probabilities. Missing rain and pixels advected from outside coverage
remain unknown/transparent; rates below 0.1 mm/h are also transparent.
The custom WxTiles style editor and animation recording apply to WxTiles mode only.

The implemented blend is a transparent intensity-weighted radar/WRF blend, **not**
the stochastic, scale-dependent pySTEPS STEPS blending algorithm or a data-assimilation
system. Radar extrapolation can be wrong even when model-member spread is zero.
The historical WRF snapshot is never blended with today's radar.
Local generators retain old run directories. Scheduled Pages deployments contain the
generated run and the checked-in site files; an open viewer checks for new runs and
also checks immediately if an older frame is no longer available.

Focused numerical and output tests:

```powershell
.\.venv\Scripts\python.exe -m unittest tools.test_rain_nowcast tools.test_nz_ensemble tools.test_radar_nowcast
```

## GPX Route Analysis Workbook Tool

This workspace includes a standalone GPX route analysis and POI enrichment tool that creates a print-ready `.xlsx` workbook for bikepacking, touring, and hiking route logistics.

### Install dependencies

```bash
pip install -r tools/requirements-gpx.txt
```

### Generate workbook

```bash
python tools/gpx_poi_workbook_tool.py path/to/route.gpx -o route_poi_workbook.xlsx --enrich --nominatim-email you@example.com
```

Optional Google Places enrichment:

```bash
python tools/gpx_poi_workbook_tool.py path/to/route.gpx -o route_poi_workbook.xlsx --enrich --google-places-key <YOUR_KEY>
```

### Workbook sheets

- `Route Summary`
- `POI Master Table`
- `Daily Planning View`
- `Research Sources`

### What is calculated

- Cumulative distance along the GPX route geometry.
- Distance between POIs in route order.
- Elevation gain/loss between POI segments from track profile.
- POI snapping to nearest route position.

### Formatting and print features

- Auto-filter on all sheet tables.
- Frozen header rows.
- Auto-sized columns.
- Conditional formatting for Food, Accommodation, Water, Medical, and Emergency categories.
- Landscape layout with repeating header rows for print.

If a field cannot be verified from available sources, the tool leaves it blank and records uncertainty in notes/source sheets.
