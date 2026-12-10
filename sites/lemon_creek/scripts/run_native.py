"""Prepare and run native HRRR-AK SNOWPACK cells intersecting Lemon Creek Glacier."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from configparser import ConfigParser
from functools import partial
from pathlib import Path
import json
import os
import re
import subprocess
import sys
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
import pandas as pd
from pyproj import Proj, Transformer
from shapely.geometry import Polygon, box
from shapely.ops import unary_union
import xarray as xr

MODELS = Path(os.environ.get('LEMON_CREEK_MODELS_ROOT', '/hdd/snow_hydrology/models'))
ROOT = MODELS / 'run_snowpack/sites/lemon_creek'
DATA = Path(os.environ.get('LEMON_CREEK_DATA_ROOT', '/hdd/snow_hydrology/jif_data/lemon_creek'))
SHARED = Path(__file__).resolve().parents[3] / 'scripts'
sys.path.insert(0, str(SHARED))
from hrrr_grid import ALASKA_GRID, edges, index, raw_geometry
from smet import FIELDS, read_smet
from snowpack_guard import with_empty_column_guard

SOURCE = MODELS / 'run_topopyscale/icefield_domain'
PERIOD = 'WY2020-WY2026'
EXPERIMENT = 'heatflux_soiltemp_zero'
EXPECTED = pd.date_range('2019-10-01', '2026-09-30T23:00', freq='h')
WY2019 = pd.date_range('2018-10-01', '2019-09-30T23:00', freq='h')
UNITS = {'temp': 'K', 'rh': '%', '10u': 'm s**-1', '10v': 'm s**-1',
         'swrad': 'W m**-2', 'lwrad': 'W m**-2', 'precip': 'mm per hour',
         'pressure': 'Pa', 'orog': 'm'}


def grid_cells(ds, period=PERIOD):
    x, y = raw_geometry(ds)
    xe, ye = edges(x), edges(y)
    project = Transformer.from_crs(4326, ALASKA_GRID, always_xy=True)

    def ring(element):
        coordinates = element.findtext('{*}LinearRing/{*}coordinates')
        return [project.transform(*map(float, p.split(',')[:2])) for p in coordinates.split()]

    data = DATA
    outline = ElementTree.parse(data / 'USGS_Glacier_Boundaries.kml')
    polygons = [
        Polygon(ring(polygon.find('{*}outerBoundaryIs')),
                [ring(hole) for hole in polygon.findall('{*}innerBoundaryIs')])
        for placemark in outline.findall('.//{*}Placemark')
        if placemark.findtext('{*}name') == 'LemonCreek Glacier 2021'
        for polygon in placemark.findall('.//{*}Polygon')
    ]
    glacier = unary_union(polygons)
    with ZipFile(data / 'usgs/lemon_creek_sciencebase_6441de03/Glacier_Mass_Balance_Sites.zip') as archive:
        with archive.open('Glacier_Mass_Balance_Data_Sites.csv') as stream:
            sites = pd.read_csv(stream)
    sites = sites.loc[sites.Glacier.eq('LemonCreek')].set_index('site_name').loc[list('ABCDEFG')]
    locate = Transformer.from_crs(32608, ALASKA_GRID, always_xy=True)
    site_cells = {}
    for site, point in sites.iterrows():
        sx, sy = locate.transform(point.Easting, point.Northing)
        site_cells.setdefault((index(y, sy), index(x, sx)), []).append(site)

    records = []
    for row in range(len(y)):
        for col in range(len(x)):
            west, east = sorted(xe[col:col+2])
            south, north = sorted(ye[row:row+2])
            area = glacier.intersection(box(west, south, east, north)).area
            if area > 0:
                records.append(dict(station=f'hrrrak_3km_lemon_creek_r{row:02d}c{col:02d}_{period}',
                                    row=row, column=col, sites=' '.join(site_cells.pop((row, col), [])),
                                    glacier_overlap_km2=area / 1e6))
    if len(records) != 6 or site_cells:
        raise ValueError(f'Unexpected glacier or site coverage: {records}, {site_cells}')
    return pd.DataFrame(records).set_index('station')


def prepare(root=ROOT, expected=EXPECTED, period=PERIOD):
    with xr.open_dataset(SOURCE / 'WY2025/surface_native.nc') as ds:
        cells = grid_cells(ds, period)
        x, y = raw_geometry(ds)
    if root != ROOT:
        existing = pd.read_csv(ROOT / 'grid_cells.csv', keep_default_na=False)
        columns = ['row', 'column', 'sites']
        pd.testing.assert_frame_equal(cells[columns].reset_index(drop=True), existing[columns])
    row = xr.DataArray(cells.row.values, dims='cell')
    col = xr.DataArray(cells.column.values, dims='cell')
    paths = [SOURCE / f'WY{year}/surface_native.nc'
             for year in range(expected[0].year + 1, expected[-1].year + 1)]
    annual = []
    for path in paths:
        with xr.open_dataset(path, decode_timedelta=True) as ds:
            for actual, reference in zip(raw_geometry(ds), (x, y)):
                np.testing.assert_allclose(actual, reference, atol=0.1, rtol=0)
            for field, unit in UNITS.items():
                if ds[field].attrs['units'] != unit:
                    raise ValueError((path, field, ds[field].attrs['units']))
            if not np.array_equal(ds.forecast_reference_time + ds.forecast_period, ds.time):
                raise ValueError(f'Forecast identity mismatch in {path}')
            annual.append(ds[list(UNITS) + ['latitude', 'longitude']].isel(y=row, x=col).load())
    forcing = xr.concat(annual, dim='time', data_vars='minimal')
    if not pd.DatetimeIndex(forcing.time.values).equals(expected):
        raise ValueError('Unexpected hourly forcing timestamps')
    if not np.isfinite(forcing.to_array()).all():
        raise ValueError('Native forcing contains missing values')
    to_utm = Transformer.from_crs(4326, 32608, always_xy=True)
    cells['latitude'] = forcing.latitude.values
    cells['longitude'] = (forcing.longitude.values + 180) % 360 - 180
    cells['grid_elevation_m'] = forcing.orog.isel(time=0).values
    cells['source_orography_min_m'] = forcing.orog.min('time').values
    cells['source_orography_max_m'] = forcing.orog.max('time').values
    native = Proj(ALASKA_GRID)
    for i, (station, cell) in enumerate(cells.iterrows()):
        frame = forcing.isel(cell=i).to_dataframe()
        # Convert the native grid bearing to a true-north meteorological bearing.
        convergence = native.get_factors(cell.longitude, cell.latitude).meridian_convergence
        data = pd.DataFrame(dict(TA=frame.temp, RH=frame.rh / 100, VW=np.hypot(frame['10u'], frame['10v']),
                                 DW=(270 - np.degrees(np.arctan2(frame['10v'], frame['10u'])) + convergence) % 360,
                                 ISWR=frame.swrad, ILWR=frame.lwrad, PSUM=frame.precip, PS=frame.pressure))
        if not data.RH.between(0, 1).all() or (data.PSUM < 0).any():
            raise ValueError(f'Invalid humidity or precipitation at {station}')
        east, north = to_utm.transform(cell.longitude, cell.latitude)
        header = dict(station_id=station, station_name=f'Lemon Creek native HRRR-AK r{cell.row:02d}c{cell.column:02d}',
                      latitude=f'{cell.latitude:.8f}', longitude=f'{cell.longitude:.8f}',
                      easting=east, northing=north, epsg=32608, altitude=cell.grid_elevation_m,
                      nodata=-999, tz=0, source='Native HRRR-AK 3 km surface forcing')
        stem = root / 'input' / station
        with stem.with_suffix('.smet').open('w') as stream:
            stream.write('SMET 1.1 ASCII\n[HEADER]\n')
            stream.writelines(f'{key} = {value}\n' for key, value in header.items())
            stream.write('fields = timestamp ' + ' '.join(FIELDS) + '\n[DATA]\n')
            data[FIELDS].to_csv(stream, sep=' ', header=False, date_format='%Y-%m-%dT%H:%M', float_format='%.6f')
        profile = (SHARED / 'templates/empty_profile.sno').read_text()
        for key, value in {**header, 'ProfileDate': expected[0].isoformat(timespec='minutes'),
                           'SlopeAngle': '0.0', 'SlopeAzi': '0.0'}.items():
            profile = re.sub(rf'(?m)^{key}\s*=.*$', f'{key} = {value}', profile)
        stem.with_suffix('.sno').write_text(profile)
        template = MODELS / f'run_snowpack/sites/dg1/config/hrrrak_dg1_{PERIOD}.ini'
        config = template.read_text().replace(f'hrrrak_dg1_{PERIOD}', station)
        config = config.replace(f'../input/hrrrak_{PERIOD}', '../input')
        config = config.replace('PROF_DAYS_BETWEEN = 0.04166667', 'PROF_DAYS_BETWEEN = 1.0')
        (root / 'config' / f'{station}.ini').write_text(config)
    (root / 'input' / 'sources.json').write_text(json.dumps([str(path) for path in paths], indent=2) + '\n')
    cells.to_csv(root / 'grid_cells.csv')
    print(cells.to_string(), flush=True)


def run_one(station, root=ROOT, expected=EXPECTED):
    log = root / 'logs' / f'{station}.log'
    output = root / 'output' / f'{station}_{EXPERIMENT}.smet'
    record_path = log.with_suffix('.json')
    if record_path.exists() and output.exists():
        existing = json.loads(record_path.read_text())
        if completed_output(station, existing['returncode'], log.read_text(errors='replace'), root, expected)[0]:
            existing['complete'], existing['rows'] = True, len(expected)
            record_path.write_text(json.dumps(existing, indent=2) + '\n')
            return existing
    command = ['snowpack', '-c', f'{station}.ini', '-b', expected[0].isoformat(timespec='minutes'),
               '-e', expected[-1].isoformat(timespec='minutes')]
    guard = None
    for attempt in range(2):
        # SNOWPACK retries start from the same empty profile.
        for partial in output.parent.glob(f'{station}_{EXPERIMENT}.*'):
            partial.unlink()
        with log.open('w') as stream:
            result = subprocess.run(command, cwd=root / 'config', stdout=stream, stderr=subprocess.STDOUT)
        message = log.read_text(errors='replace')
        if attempt == 0 and result.returncode == -11:
            log.rename(log.with_suffix('.unguarded.log'))
            command, guard = with_empty_column_guard(command)
            continue
        break
    complete, rows = completed_output(station, result.returncode, message, root, expected)
    counts = re.findall(r'Empty-column LayerToLayer guards: (\d+)', message)
    record = dict(station=station, returncode=result.returncode, command=command, guard=guard,
                  guard_count=int(counts[-1]) if counts else 0, rows=rows, complete=complete)
    record_path.write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps(record), flush=True)
    return record


def completed_output(station, returncode, message, root=ROOT, expected=EXPECTED):
    output = root / 'output' / f'{station}_{EXPERIMENT}'
    if returncode or 'FINISHED running' not in message or not output.with_suffix('.smet').exists():
        return False, 0
    config = ConfigParser(delimiters=('=',))
    config.read(output.with_suffix('.ini'))
    if (config.getboolean('SNOWPACK', 'SNP_SOIL')
            or config.getboolean('SNOWPACK', 'SOIL_FLUX')
            or config.get('GENERATORS', 'TSG::generator1') != 'CST'
            or config.getfloat('GENERATORS', 'TSG::arg1::value') != 273.15):
        raise ValueError(f'Unexpected ground boundary in {station}')
    try:
        _, data = read_smet(output.with_suffix('.smet'), ['timestamp', 'HS_mod', 'SWE'])
    except ValueError:
        return False, 0
    complete = data.index.equals(expected) and np.isfinite(data).all().all()
    return bool(complete), len(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, default=6)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--wy2019', action='store_true', help='Run WY2019 as a separate cold-start segment')
    parser.add_argument('--stations', nargs='+', help='Run only the given station IDs')
    args = parser.parse_args()
    root, expected, period = (ROOT / 'native_WY2019', WY2019, 'WY2019') if args.wy2019 else (ROOT, EXPECTED, PERIOD)
    for directory in ('input', 'config', 'output', 'logs'):
        (root / directory).mkdir(parents=True, exist_ok=True)
    if args.prepare_only or not (root / 'grid_cells.csv').exists():
        prepare(root, expected, period)
    if args.prepare_only:
        sys.exit(0)
    stations = pd.read_csv(root / 'grid_cells.csv').station
    if args.stations:
        if not set(args.stations).issubset(stations):
            parser.error('Unknown station ID')
        stations = args.stations
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(partial(run_one, root=root, expected=expected), stations))
    if not all(record['complete'] for record in results):
        raise SystemExit('Check the simulation logs for incomplete runs.')
