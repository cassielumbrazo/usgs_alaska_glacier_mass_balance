"""Native HRRR-AK grid geometry adapted from the JIF grid comparison."""
import numpy as np
from pyproj import Transformer

ALASKA_GRID = '+proj=stere +lat_0=90 +lat_ts=60 +lon_0=-135 +R=6371229'


def edges(values):
    spacing = np.median(np.diff(values))
    return np.r_[values - spacing / 2, values[-1] + spacing / 2]


def index(values, target):
    i = int(np.abs(values - target).argmin())
    boundary = edges(values)
    if not min(boundary[i:i+2]) <= target <= max(boundary[i:i+2]):
        raise ValueError('Point falls outside the grid')
    return i


def raw_geometry(ds):
    """Return native cell edges in the native model projection."""
    proj = Transformer.from_crs(4326, ALASKA_GRID, always_xy=True)
    x, y = proj.transform(ds.longitude.values, ds.latitude.values)
    return x[0], y[:, 0]
