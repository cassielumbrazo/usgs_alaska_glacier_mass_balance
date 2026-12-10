"""Retry documented SNOWPACK convergence failures with finer time integration."""
import argparse
from datetime import datetime, timedelta
from pathlib import Path
import json
import re

from run_topopyscale import ROOT, PERIOD, simulate


def retry(station, minutes):
    campaign = ROOT / f'topopyscale_{PERIOD}'
    resolution = station.split('_')[1]
    base = campaign / resolution
    return retry_at(base, station, minutes)


def retry_at(base, station, minutes, *, solver=simulate, failed_base=None):
    failed_base = base if failed_base is None else failed_base
    status_path = failed_base / 'logs' / f'{station}.json'
    status = json.loads(status_path.read_text())
    if status['complete']:
        raise ValueError(f'Baseline already passed for {station}')
    log = status_path.with_suffix('.log').read_text()
    if 'Runtime error in compTemperatureProfile' not in log:
        raise ValueError(f'Unexpected failure for {station}; review {status_path}')
    alternate = base / 'retries' / f'{minutes}min'
    for directory in ('config', 'logs', 'output'):
        (alternate / directory).mkdir(parents=True, exist_ok=True)
    input_path = alternate / 'input'
    if input_path.is_symlink():
        if input_path.readlink() != Path('../../input'):
            raise ValueError(f'Unexpected input symlink: {input_path}')
        input_path.unlink()
    input_path.mkdir(exist_ok=True)
    smet = (base / 'input' / f'{station}.smet').read_text()
    header, lines = smet.split('[DATA]\n', 1)
    first_time, first_fields = lines.splitlines()[0].split(' ', 1)
    preceding_hour = datetime.fromisoformat(first_time) - timedelta(hours=1)
    # MeteoIO needs a bracketing record to accumulate the first half hour.
    padded = f'{header}[DATA]\n{preceding_hour.isoformat(timespec="minutes")} {first_fields}\n{lines}'
    (input_path / f'{station}.smet').write_text(padded)
    (input_path / f'{station}.sno').write_bytes((base / 'input' / f'{station}.sno').read_bytes())
    config = (base / 'config' / f'{station}.ini').read_text()
    config, count = re.subn(r'(?m)^CALCULATION_STEP_LENGTH\s*=\s*60$', f'CALCULATION_STEP_LENGTH = {minutes}', config)
    if count != 1 or '[Interpolations1D]' in config:
        raise ValueError(f'Unrecognized baseline configuration for {station}')
    config += f'\n[Interpolations1D]\nPSUM::resample = accumulate\nPSUM::accumulate::period = {minutes * 60}\n'
    (alternate / 'config' / f'{station}.ini').write_text(config)
    return solver(alternate, station)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('station', nargs='+')
    parser.add_argument('--minutes', type=int, choices=(15, 30), default=30)
    args = parser.parse_args()
    results = [retry(station, args.minutes) for station in args.station]
    if not all(result['complete'] for result in results):
        raise SystemExit('Some convergence retries did not finish.')
