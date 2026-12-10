# USGS Alaska glacier mass balance and snow modeling

Point-scale SNOWPACK modeling and evaluation against USGS Benchmark Glacier observations. The initial sites are Lemon Creek and Gulkana. Wolverine is a candidate for future work.

| Site | Analysis |
| --- | --- |
| [Lemon Creek Glacier](sites/lemon_creek/) | Juneau Icefield. Existing notebooks cover mass balance, Camp 17 meteorology, SNOWPACK validation, native 3 km and TopoPyScale resolution comparisons, and fall snow retention. Site-specific model runners live in `sites/lemon_creek/scripts/`. |
| [Gulkana Glacier](sites/gulkana/01_canwell_and_gulkana_hrrr_coverage.ipynb) | Eastern Alaska Range. Satellite maps and a coverage check using an archived Canwell HRRR-AK GRIB. USGS stakes A, B, and D fall in cells with valid 2 m air temperature in that file. |

Each glacier lives under `sites/<site>/`. Shared grid geometry, SMET reading, and SNOWPACK support code live under `scripts/`. Site `data/` and `figures/` directories are local and Git-ignored.

## Data sources and local paths

| Source | Local location and use |
| --- | --- |
| [USGS compiled glacier mass balance and site coordinates](https://www.sciencebase.gov/catalog/item/6441de03d34ee8d4ade7d2a5) and [raw benchmark point measurements](https://doi.org/10.5066/F76Q1WHK) | `/hdd/snow_hydrology/jif_data/lemon_creek/usgs/`. Includes the Gulkana point archive. |
| [USGS geodetic data and glacier outlines](https://doi.org/10.5066/P9R8BP3K), [ArcticDEM](https://www.pgc.umn.edu/data/arcticdem/), and satellite imagery | Lemon Creek boundary KML, Camp 17 observations, Sentinel-2 scenes, and Esri basemap cache are under `/hdd/snow_hydrology/jif_data/lemon_creek/`. Terrain is under `/hdd/snow_hydrology/DEMs/`. |
| [NOAA HRRR-AK](https://registry.opendata.aws/noaa-hrrr-pds/) | `/hdd/snow_hydrology/hrrrak/`, using the `icefield_domain` subset at Lemon Creek and the `canwell_domain` subset for Gulkana coverage. |
| TopoPyScale and SNOWPACK runs | `/hdd/snow_hydrology/models/run_topopyscale/icefield_domain/` and `/hdd/snow_hydrology/models/run_snowpack/sites/lemon_creek/`. |

## Running the analysis

Run notebooks from the repository root or their own directory. Use a Jupyter kernel with NumPy, pandas, Matplotlib, Pillow, PyProj, Cartopy, Rasterio, Shapely, xarray, NetCDF support, and pygrib. The HRRR-AK station and Gulkana coverage notebooks also use `wgrib2`.

Lemon Creek notebooks retain the shared archive paths in their setup cells. The runners read and write the external model archive and use SNOWPACK on `PATH`. Set `LEMON_CREEK_MODELS_ROOT` or `LEMON_CREEK_DATA_ROOT` to relocate the runners' model or observational inputs. The Camp 17 downloader is `sites/lemon_creek/scripts/download_usgs.py`. Some runs use the [build-specific numerical guard](scripts/numerics/README.md) and GDB.

For Gulkana, set `CANWELL_GRIB` to use a different subset file and `CANWELL_METADATA` to relocate the Canwell archive's metadata text file. The satellite notebook caches Esri imagery under `sites/gulkana/data/basemaps/`.
