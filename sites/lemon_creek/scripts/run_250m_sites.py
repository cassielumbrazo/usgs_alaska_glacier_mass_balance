"""Run the 250 m cells containing Lemon Creek Glacier USGS sites A–G."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import re

import pandas as pd

from run_topopyscale import DAILY, EXPERIMENT, PERIOD, ROOT, prepare, simulate, verify_output
from run_topopyscale_retry import retry

CAMPAIGN = ROOT / f'topopyscale_{PERIOD}'
BASE = CAMPAIGN / '250m'


def run_site(cell):
    station = cell.station
    directory = BASE
    minutes = 60
    record = simulate(BASE, station)
    for retry_minutes in (30, 15):
        if record['complete']:
            break
        log = directory / 'logs' / f'{station}.log'
        if 'Runtime error in compTemperatureProfile' not in log.read_text(errors='replace'):
            break
        record = retry(station, retry_minutes)
        minutes = retry_minutes
        directory = BASE / 'retries' / f'{minutes}min'
    if not record['complete']:
        raise RuntimeError(f'Incomplete simulation for {station}')
    log = directory / 'logs' / f'{station}.log'
    if verify_output(directory, station, log.read_text()) != (True, len(DAILY)):
        raise ValueError(f'Unexpected daily output for {station}')
    output = directory / 'output' / f'{station}_{EXPERIMENT}'
    profile = output.with_suffix('.pro')
    with profile.open('rb') as stream:
        initial = stream.read(2**20)
        stream.seek(max(0, stream.seek(0, 2) - 2**21))
        final = stream.read()
    dates = re.findall(rb'^0500,([0-9.: ]+)', final, re.M)
    if b'0500,01.10.2018 00:00:00' not in initial or dates[-1:] != [b'30.09.2026 12:00:00']:
        raise ValueError(f'Unexpected profile coverage for {station}')
    return dict(
        station=station, resolution_m=250, cell_id=cell.cell_id, row=cell.row, column=cell.column,
        sites=cell.sites, glacier_overlap_km2=cell.glacier_overlap_km2,
        integration_step_minutes=minutes, records=record['rows'], guard_count=record['guard_count'],
        output_smet=str(output.with_suffix('.smet').relative_to(CAMPAIGN)),
        output_pro=str(profile.relative_to(CAMPAIGN)),
        config=str((directory / 'config' / f'{station}.ini').relative_to(CAMPAIGN)),
    )


def main():
    for directory in ('config', 'input', 'output', 'logs'):
        (BASE / directory).mkdir(parents=True, exist_ok=True)
    with (BASE / '.campaign.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = BASE / 'grid_cells.csv'
        cells = pd.read_csv(manifest) if manifest.exists() else prepare(BASE, 250, sites_only=True)
        if sorted(' '.join(cells.sites).split()) != list('ABCDEFG') or cells.cell_id.duplicated().any():
            raise ValueError('Expected a unique 250 m cell assignment for every validation site')
        with ThreadPoolExecutor(max_workers=7) as pool:
            results = list(pool.map(run_site, cells.itertuples()))
        pending = BASE / '.verified_outputs.pending'
        pd.DataFrame(results).to_csv(pending, index=False)
        pending.replace(BASE / 'verified_outputs.csv')
        print(f'Verified all {len(results)} site cells.', flush=True)


if __name__ == '__main__':
    main()
