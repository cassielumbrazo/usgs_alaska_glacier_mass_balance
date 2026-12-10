"""Read SNOWPACK meteorological forcing and its header metadata."""
from pathlib import Path

import numpy as np
import pandas as pd

FIELDS = ['TA', 'RH', 'VW', 'DW', 'ISWR', 'ILWR', 'PSUM', 'PS']


def read_smet(path, columns=None):
    """Read stored values and retain their header unit metadata."""
    header = {}
    with Path(path).open() as f:
        for line in f:
            if line.strip() == '[DATA]':
                break
            if '=' in line:
                k, v = line.split('=', 1)
                header[k.strip()] = v.strip()
        else:
            raise ValueError(f'No SMET data section: {path}')
        frame = pd.read_csv(f, sep=r'\s+', names=header['fields'].split(), usecols=columns)
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame.pop('timestamp')))
    frame.index -= pd.Timedelta(hours=float(header['tz']))
    if not frame.index.is_unique or not frame.index.is_monotonic_increasing:
        raise ValueError(f'Invalid timestamps: {path}')
    return header, frame.replace(float(header['nodata']), np.nan)
