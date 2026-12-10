"""Run the Lemon Creek Glacier baseline from archived TopoPyScale forcing."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from configparser import ConfigParser
from pathlib import Path
from tempfile import TemporaryDirectory
import fcntl
import json
import re
import subprocess
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
import pandas as pd
from pyproj import Transformer
from shapely.geometry import Polygon, box
from shapely.ops import unary_union
import xarray as xr

from run_native import DATA, EXPERIMENT, FIELDS, ROOT, SHARED, SOURCE, edges, index
from run_native import read_smet, with_empty_column_guard

PERIOD = 'WY2019-WY2026'
START, END = '2018-10-01T00:00', '2026-09-30T23:00'
DAILY = pd.DatetimeIndex([pd.Timestamp(START)]).append(
    pd.date_range(pd.Timestamp(START) + pd.Timedelta(hours=12), END, freq='D')
)
UNITS = {'t': 'K', 'rh': '%', 'p': 'Pa', 'u': 'm s-1', 'v': 'm s-1',
         'SW': 'W m-2', 'LW': 'W m-2', 'tp': 'mm h-1'}


def glacier_and_sites():
    data = DATA
    to_utm = Transformer.from_crs(4326, 32608, always_xy=True)

    def ring(element):
        coordinates = element.findtext('{*}LinearRing/{*}coordinates')
        return [to_utm.transform(*map(float, point.split(',')[:2])) for point in coordinates.split()]

    outline = ElementTree.parse(data / 'USGS_Glacier_Boundaries.kml')
    glacier = unary_union([
        Polygon(ring(polygon.find('{*}outerBoundaryIs')),
                [ring(hole) for hole in polygon.findall('{*}innerBoundaryIs')])
        for mark in outline.findall('.//{*}Placemark')
        if mark.findtext('{*}name') == 'LemonCreek Glacier 2021'
        for polygon in mark.findall('.//{*}Polygon')
    ])
    if glacier.is_empty or not glacier.is_valid:
        raise ValueError('Invalid USGS glacier outline')
    site_zip = data / 'usgs/lemon_creek_sciencebase_6441de03/Glacier_Mass_Balance_Sites.zip'
    with ZipFile(site_zip) as archive, archive.open('Glacier_Mass_Balance_Data_Sites.csv') as stream:
        sites = pd.read_csv(stream)
    sites = sites.loc[sites.Glacier.eq('LemonCreek')].set_index('site_name').loc[list('ABCDEFG')]
    if not sites.UTM_EPSG.eq(32608).all():
        raise ValueError('Unexpected site coordinate system')
    return glacier, sites


def intersecting_cells(terrain, resolution, glacier, sites):
    x, y = terrain.x.values, terrain.y.values
    xe, ye = edges(x), edges(y)
    west, south, east, north = glacier.bounds
    cols = np.flatnonzero((x + resolution / 2 > west) & (x - resolution / 2 < east))
    rows = np.flatnonzero((y + resolution / 2 > south) & (y - resolution / 2 < north))
    groups = {}
    for name, point in sites.iterrows():
        groups.setdefault((index(y, point.Northing), index(x, point.Easting)), []).append(name)
    records = []
    ids = terrain.cell_id.values
    to_geographic = Transformer.from_crs(32608, 4326, always_xy=True)
    for row in rows:
        for col in cols:
            area = glacier.intersection(box(xe[col], ye[row + 1], xe[col + 1], ye[row])).area
            if area <= 0:
                continue
            cell_id = int(ids[row, col])
            if cell_id < 0:
                raise ValueError(f'{resolution} m row {row} column {col} has no forcing')
            longitude, latitude = to_geographic.transform(x[col], y[row])
            records.append(dict(
                station=f'topopyscale_{resolution}m_lemon_creek_cell{cell_id}_{PERIOD}',
                resolution_m=resolution, row=row, column=col, cell_id=cell_id,
                sites=' '.join(groups.pop((row, col), [])), glacier_overlap_km2=area / 1e6,
                easting=x[col], northing=y[row], latitude=latitude, longitude=longitude,
                grid_elevation_m=float(terrain.elevation.values[row, col]),
            ))
    if groups:
        raise ValueError(f'{resolution} m sites outside the intersecting cells: {groups}')
    cells = pd.DataFrame(records).sort_values('cell_id')
    np.testing.assert_allclose(cells.glacier_overlap_km2.sum(), glacier.area / 1e6, rtol=1e-9)
    return cells


def write_header(path, header):
    with path.open('w') as stream:
        stream.write('SMET 1.1 ASCII\n[HEADER]\n')
        stream.writelines(f'{key} = {value}\n' for key, value in header.items())
        stream.write('fields = timestamp ' + ' '.join(FIELDS) + '\n[DATA]\n')


def prepare(base, resolution, *, sites_only=False):
    glacier, sites = glacier_and_sites()
    with xr.open_dataset(SOURCE / f'WY2025/{resolution}m/terrain.nc') as terrain:
        cells = intersecting_cells(terrain, resolution, glacier, sites)
        x, y = terrain.x.values, terrain.y.values
    if sites_only:
        cells = cells.loc[cells.sites.ne('')].copy()
    print(cells[['cell_id', 'row', 'column', 'sites', 'glacier_overlap_km2']].to_string(index=False), flush=True)
    ids = cells.cell_id.to_numpy()
    native_station = 'hrrrak_3km_lemon_creek_r09c13_WY2020-WY2026'
    native_config = (ROOT / 'config' / f'{native_station}.ini').read_text()
    native_profile = (SHARED / 'templates/empty_profile.sno').read_text()
    annual_metadata = []
    fallback_count = np.zeros(len(cells), dtype=int)
    with TemporaryDirectory(dir=base, prefix='.prepare-') as temporary:
        staging = Path(temporary)
        for cell in cells.itertuples():
            header = dict(station_id=cell.station, station_name=f'Lemon Creek TopoPyScale {resolution} m cell {cell.cell_id}',
                          latitude=f'{cell.latitude:.8f}', longitude=f'{cell.longitude:.8f}',
                          easting=cell.easting, northing=cell.northing, epsg=32608,
                          altitude=cell.grid_elevation_m, nodata=-999, tz=0,
                          source=f'TopoPyScale {resolution} m; archived forcing without additional correction')
            write_header(staging / f'{cell.station}.smet', header)
            profile = native_profile
            for key, value in {**header, 'ProfileDate': START, 'SlopeAngle': '0.0', 'SlopeAzi': '0.0'}.items():
                profile = re.sub(rf'(?m)^{key}\s*=.*$', f'{key} = {value}', profile)
            (staging / f'{cell.station}.sno').write_text(profile)
            config = native_config.replace(native_station, cell.station)
            config = config.replace('TS_DAYS_BETWEEN = 0.04166667', 'TS_DAYS_BETWEEN = 1.0')
            (staging / f'{cell.station}.ini').write_text(config)

        for year in range(2019, 2027):
            source = SOURCE / f'WY{year}/{resolution}m'
            with xr.open_dataset(source / 'terrain.nc') as terrain:
                np.testing.assert_array_equal(terrain.x, x)
                np.testing.assert_array_equal(terrain.y, y)
                np.testing.assert_array_equal(terrain.cell_id.values[cells.row, cells.column], ids)
                np.testing.assert_allclose(terrain.elevation.values[cells.row, cells.column],
                                           cells.grid_elevation_m, rtol=0, atol=0.001)
            expected = pd.date_range(f'{year-1}-10-01', f'{year}-09-30T23:00', freq='h')
            path = source / 'forcing.nc'
            with xr.open_dataset(path) as data:
                if not data.indexes['time'].equals(expected) or data.attrs['resolution_m'] != resolution:
                    raise ValueError(f'Unexpected time or resolution in {path}')
                for field, unit in UNITS.items():
                    if data[field].attrs['units'] != unit:
                        raise ValueError((path, field, data[field].attrs['units']))
                selected = data[[*UNITS, 'profile_fallback']].sel(cell=ids).load()
                fallback = selected.profile_fallback.to_numpy()
                if not np.isin(fallback, [0, 1]).all():
                    raise ValueError(f'Invalid fallback flags in {path}')
                counts = fallback.sum(axis=0).astype(int)
                fallback_count += counts
                annual_metadata.append(dict(water_year=year, source=str(path), hours=len(expected),
                                            fallback_hours_by_cell=dict(zip(map(str, ids), map(int, counts)))))
            for cell in cells.itertuples():
                met = selected.sel(cell=cell.cell_id)
                u, v = met.u.values, met.v.values
                frame = pd.DataFrame(dict(TA=met.t.values, RH=met.rh.values / 100,
                                          VW=np.hypot(u, v), DW=np.rad2deg(np.arctan2(-u, -v)) % 360,
                                          ISWR=met.SW.values, ILWR=met.LW.values,
                                          PSUM=met.tp.values, PS=met.p.values), index=expected)[FIELDS]
                if (not np.isfinite(frame.to_numpy()).all() or not frame.RH.between(0, 1).all()
                        or (frame[['ISWR', 'ILWR', 'PSUM', 'PS']] < 0).any().any()):
                    raise ValueError(f'Invalid forcing for {cell.station} in WY{year}')
                frame.to_csv(staging / f'{cell.station}.smet', mode='a', sep=' ', header=False,
                             date_format='%Y-%m-%dT%H:%M', float_format='%.6f')
            print(f'{resolution} m WY{year}: staged {len(expected)} hours for {len(cells)} cells', flush=True)
        cells['profile_fallback_hours'] = fallback_count
        cells['forcing_hours'] = sum(record['hours'] for record in annual_metadata)
        for item in staging.iterdir():
            directory = 'config' if item.suffix == '.ini' else 'input'
            item.replace(base / directory / item.name)
    (base / 'input/sources.json').write_text(json.dumps(annual_metadata, indent=2) + '\n')
    pending = base / '.grid_cells.pending'
    cells.to_csv(pending, index=False)
    pending.replace(base / 'grid_cells.csv')
    return cells


def verify_output(base, station, message):
    output = base / 'output' / f'{station}_{EXPERIMENT}'
    if 'FINISHED running' not in message or not output.with_suffix('.smet').is_file():
        return False, 0
    config = ConfigParser(delimiters=('=',))
    config.read(output.with_suffix('.ini'))
    assert not config.getboolean('SNOWPACK', 'SNP_SOIL')
    assert not config.getboolean('SNOWPACK', 'SOIL_FLUX')
    assert config.get('GENERATORS', 'TSG::generator1') == 'CST'
    assert config.getfloat('GENERATORS', 'TSG::arg1::value') == 273.15
    assert config.getfloat('OUTPUT', 'TS_DAYS_BETWEEN') == 1
    assert config.getfloat('OUTPUT', 'PROF_DAYS_BETWEEN') == 1
    _, frame = read_smet(output.with_suffix('.smet'), ['timestamp', 'HS_mod', 'SWE'])
    return bool(frame.index.equals(DAILY) and np.isfinite(frame.to_numpy()).all()), len(frame)


def simulate(base, station):
    log = base / 'logs' / f'{station}.log'
    record_path = log.with_suffix('.json')
    if record_path.exists():
        previous = json.loads(record_path.read_text())
        if previous['complete'] and verify_output(base, station, log.read_text())[0]:
            return previous
    command = ['snowpack', '-c', f'{station}.ini', '-b', START, '-e', END]
    guard = None
    for attempt in range(2):
        for partial in (base / 'output').glob(f'{station}_{EXPERIMENT}.*'):
            partial.unlink()
        with log.open('w') as stream:
            result = subprocess.run(command, cwd=base / 'config', stdout=stream, stderr=subprocess.STDOUT)
        message = log.read_text(errors='replace')
        if attempt == 0 and result.returncode == -11:
            log.rename(log.with_suffix('.unguarded.log'))
            command, guard = with_empty_column_guard(command)
            continue
        break
    complete, rows = verify_output(base, station, message)
    counts = re.findall(r'Empty-column LayerToLayer guards: (\d+)', message)
    record = dict(station=station, command=command, returncode=result.returncode, guard=guard,
                  guard_count=int(counts[-1]) if counts else 0, rows=rows,
                  complete=complete and result.returncode == 0)
    pending = record_path.with_suffix('.pending')
    pending.write_text(json.dumps(record, indent=2) + '\n')
    pending.replace(record_path)
    print(json.dumps(record), flush=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, default=12)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    campaign = ROOT / f'topopyscale_{PERIOD}'
    campaign.mkdir(exist_ok=True)
    with (campaign / '.campaign.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        jobs = []
        for resolution in (1000, 500):
            base = campaign / f'{resolution}m'
            for directory in ('config', 'input', 'output', 'logs'):
                (base / directory).mkdir(parents=True, exist_ok=True)
            manifest = base / 'grid_cells.csv'
            cells = pd.read_csv(manifest) if manifest.exists() else prepare(base, resolution)
            jobs.extend((base, station) for station in cells.station)
        if args.prepare_only:
            return
        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(simulate, *job) for job in jobs]
            for future in as_completed(futures):
                results.append(future.result())
        pd.DataFrame(results).sort_values('station').to_csv(campaign / 'run_summary.csv', index=False)
        if not all(record['complete'] for record in results):
            raise SystemExit('Some cell simulations are incomplete. See per-cell logs.')


if __name__ == '__main__':
    main()
