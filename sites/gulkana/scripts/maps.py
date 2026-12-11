"""Satellite basemaps and forcing-grid geometry for the Gulkana notebooks."""

from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path
import re
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree

from matplotlib import patheffects
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.lines import Line2D
import numpy as np
from PIL import Image
from pyproj import CRS, Transformer
import xarray as xr

from scripts.hrrr_grid import edges, index

SITE = Path(__file__).resolve().parents[1]
CACHE = SITE / 'data' / 'basemaps'
DOMAIN = Path('/hdd/snow_hydrology/hrrrak/canwell_domain')
DETAIL = (565500, 7011700, 584500, 7024200)
GLACIER_VIEW = (574650, 7014400, 583500, 7020650)
REGIONAL = (557000, 7010000, 587000, 7029500)
UTM = CRS.from_epsg(32606)
TO_UTM = Transformer.from_crs(4326, UTM, always_xy=True)
IMAGERY = 'https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer'
SITE_OFFSETS = {'C': (-12, 5), 'V': (7, -9), 'LA': (-15, 4), 'A': (-9, 7),
                'X': (-13, -9), 'Z': (7, 7), 'W': (7, -11),
                'Nunatak': (5, -12), 'Moraine': (7, -12)}
HALO = [patheffects.withStroke(linewidth=2.6, foreground='#14232b')]


def satellite(detail):
    """Read the shared regional cache and request a detail image if needed."""
    CACHE.mkdir(parents=True, exist_ok=True)
    name, suffix = ('gulkana_detail', '.jpg') if detail else ('esri_62d061be09f789d2', '.png')
    picture = CACHE / (name + suffix)
    metadata = picture.with_suffix('.json')
    if not picture.is_file() or not metadata.is_file():
        bounds = DETAIL if detail else (542330, 6991942, 611657, 7051366)
        query = urlencode({
            'bbox': ','.join(map(str, bounds)), 'bboxSR': 32606, 'imageSR': 32606,
            'size': '1900,1250' if detail else '1400,1200',
            'format': 'jpg' if detail else 'png', 'f': 'json',
        })
        try:
            with urlopen(f'{IMAGERY}/export?{query}', timeout=20) as response:
                info = json.load(response)
            with urlopen(info['href'], timeout=30) as response:
                data = response.read()
            Image.open(BytesIO(data)).verify()
        except (URLError, TimeoutError):
            if detail:
                return satellite(False)
            raise
        picture.write_bytes(data)
        metadata.write_text(json.dumps(info))
    extent = json.loads(metadata.read_text())['extent']
    if extent['spatialReference']['wkid'] != 32606:
        raise ValueError(f'Expected UTM zone 6N imagery in {metadata}')
    return np.asarray(Image.open(picture).convert('RGB')), tuple(
        extent[key] / 1000 for key in ('xmin', 'xmax', 'ymin', 'ymax')
    )


def gulkana_outline():
    path = Path(os.environ.get('GULKANA_OUTLINE_KML',
                '/hdd/snow_hydrology/jif_data/lemon_creek/USGS_Glacier_Boundaries.kml'))
    for placemark in ElementTree.parse(path).iterfind('.//{*}Placemark'):
        if placemark.findtext('{*}name') == 'Gulkana Glacier 2021':
            return [
                np.column_stack(TO_UTM.transform(*np.array(
                    [item.split(',')[:2] for item in ring.text.split()], dtype=float
                ).T)) / 1000
                for ring in placemark.findall('.//{*}LinearRing/{*}coordinates')
            ]
    raise ValueError(f'Gulkana Glacier 2021 outline missing from {path}')


def canwell_sites():
    path = Path(os.environ.get('CANWELL_METADATA', DOMAIN / 'canwell_readme.txt'))
    names = ['South Moraine', 'Look Eyrie AWS', 'Lower Canwell GPS', 'Middle Canwell GPS',
             'Upper Canwell GPS / planned accumulation']
    coordinates = re.findall(r'DD: ([0-9.]+),\s*(-[0-9.]+)', path.read_text())
    return [(label, *TO_UTM.transform(float(lon), float(lat)))
            for label, (lat, lon) in zip(names, coordinates, strict=True)]


def transport_and_creek():
    dot_url = ('https://services.arcgis.com/r4A0V7UzH9fcLVvv/ArcGIS/rest/services/'
               'Roads_AKDOT/FeatureServer/0/query?') + urlencode({
        'f': 'json', 'where': 'To_Date IS NULL', 'geometry': '542330,6991942,611657,7051366',
        'geometryType': 'esriGeometryEnvelope', 'inSR': 32606, 'outSR': 32606,
        'outFields': 'Route_Name_Desc_1', 'returnGeometry': 'true', 'maxAllowableOffset': 10,
    })
    osm_url = 'https://api.openstreetmap.org/api/0.6/map.json?bbox=-145.90,63.11,-145.37,63.53'
    layers = []
    CACHE.mkdir(parents=True, exist_ok=True)
    for filename, url, key in [('gulkana_akdot_roads.json', dot_url, 'features'),
                               ('gulkana_osm_roads.json', osm_url, 'elements')]:
        path = CACHE / filename
        if path.is_file():
            layer = json.loads(path.read_text())
        else:
            with urlopen(url, timeout=60) as response:
                layer = json.load(response)
            if not layer.get(key) or layer.get('exceededTransferLimit'):
                raise ValueError(f'Incomplete map layer from {url}')
            path.write_text(json.dumps(layer))
        layers.append(layer[key])
    dot, osm = layers
    paths = {'Richardson Highway (AK-4)': [
        np.asarray(path)[:, :2] / 1000 for feature in dot
        if feature['attributes']['Route_Name_Desc_1'] == 'Richardson Highway'
        for path in feature['geometry']['paths']
    ], 'Local roads / tracks': [], 'Phelan Creek': []}
    nodes = {item['id']: (item['lon'], item['lat']) for item in osm if item['type'] == 'node'}
    for way in osm:
        if way['type'] != 'way':
            continue
        tags = way.get('tags', {})
        if tags.get('highway') in {'service', 'residential', 'unclassified', 'track'}:
            name = 'Local roads / tracks'
        elif tags.get('waterway') in {'stream', 'river'} and tags.get('name') == 'Phelan Creek':
            name = 'Phelan Creek'
        else:
            continue
        coords = np.asarray([nodes[node] for node in way['nodes']])
        paths[name].append(np.column_stack(TO_UTM.transform(*coords.T)) / 1000)
    return paths


def draw_map(ax, basemap, bounds, outline, sites, paths, *, regional=False):
    image, extent = basemap
    ax.imshow(image, extent=extent, origin='upper', zorder=0)
    ax.add_collection(LineCollection(outline, color='#7cf3fa', linewidth=1.7,
                                     label='Gulkana outline · USGS 2021', zorder=4))
    for (label, segments), color, width, style in zip(
        paths.items(), ['#ffaf69', '#ffd5a5', '#7dc9ff'], [1.8, 1.15, 1.05],
        ['solid', 'dotted', 'solid']
    ):
        if segments:
            ax.add_collection(LineCollection(segments, colors=color, linewidths=width,
                                             linestyles=style, label=label, zorder=3))
    local = sites.loc[sites.site_name.ne('Gulkana Airport')]
    for kind, points in local.groupby('Type'):
        marker, color, label = (
            ('o', '#fff2ae', 'USGS glaciological site') if kind == 'Glaciological'
            else ('^', '#fc96bc', 'USGS weather station')
        )
        ax.scatter(points.Easting / 1000, points.Northing / 1000, s=28, marker=marker,
                   color=color, edgecolor='#14232b', linewidth=0.7, label=label, zorder=6)
        if regional:
            continue
        for point in points.itertuples():
            ax.annotate(point.site_name, (point.Easting / 1000, point.Northing / 1000),
                        xytext=SITE_OFFSETS.get(point.site_name, (5, 4)),
                        textcoords='offset points', color=color, fontsize=8, weight='bold',
                        path_effects=HALO, zorder=7)

    xmin, ymin, xmax, ymax = np.asarray(bounds) / 1000
    length = 5 if regional else (1 if xmax - xmin < 10 else 2)
    x0, y0 = xmin + (xmax - xmin) * 0.04, ymin + (ymax - ymin) * 0.06
    ax.plot([x0, x0 + length], [y0, y0], color='white', linewidth=2.5,
            path_effects=HALO, zorder=8)
    ax.text(x0 + length / 2, y0 + (ymax - ymin) * 0.015, f'{length} km',
            color='white', ha='center', fontsize=8, path_effects=HALO, zorder=8)
    ax.set(xlim=(xmin, xmax), ylim=(ymin, ymax), aspect='equal',
           xlabel='UTM zone 6N easting (km)', ylabel='Northing (km)')
    ax.ticklabel_format(useOffset=False, style='plain')
    ax.grid(False)


@dataclass
class ForcingGrid:
    x: np.ndarray
    y: np.ndarray
    crs: CRS
    cell_ids: np.ndarray

    def assignment(self, lon, lat):
        x, y = Transformer.from_crs(4326, self.crs, always_xy=True).transform(lon, lat)
        try:
            row, col = index(self.y, y), index(self.x, x)
        except ValueError:
            return None
        return (row, col) if self.cell_ids[row, col] >= 0 else None

    def draw(self, ax, selected=()):
        x, y = np.meshgrid(edges(self.x), edges(self.y))
        x, y = Transformer.from_crs(self.crs, UTM, always_xy=True).transform(x, y)
        vertices = np.stack([x, y], axis=-1) / 1000
        polygons = np.stack([vertices[:-1, :-1], vertices[:-1, 1:], vertices[1:, 1:],
                             vertices[1:, :-1]], axis=2)
        ax.add_collection(PolyCollection(polygons[self.cell_ids >= 0], facecolors='none',
                                        edgecolors='#e0edfa', linewidths=0.55, alpha=0.55, zorder=1))
        if selected:
            rows, cols = np.asarray(sorted(set(selected))).T
            ax.add_collection(PolyCollection(polygons[rows, cols], facecolors='#ffcc5938',
                                             edgecolors='#ffcc59', linewidths=1.05, zorder=2))


def native_grid(path):
    with xr.open_dataset(path, decode_timedelta=False) as ds:
        covered = ds.temp.notnull().any(dim='time').values
        ids = np.where(covered, np.arange(covered.size).reshape(covered.shape), -1)
        return ForcingGrid(ds.x.values, ds.y.values, CRS.from_cf(ds.crs.attrs), ids)


def downscaled_grid(directory, spacing):
    with xr.open_dataset(directory / 'terrain.nc') as terrain, xr.open_dataset(
        directory / 'forcing.nc'
    ) as forcing:
        ids = terrain.cell_id.values
        if (terrain.attrs['resolution_m'] != spacing
                or forcing.attrs['resolution_m'] != spacing
                or not np.array_equal(np.sort(ids[ids >= 0]), forcing.cell.values)):
            raise ValueError(f'Terrain and forcing grids disagree in {directory}')
        return ForcingGrid(terrain.x.values, terrain.y.values, CRS.from_user_input(terrain.attrs['crs']), ids)


CONTAINING_CELL = Line2D([], [], color='#c78a03', linewidth=1.8, label='Cell containing a mapped site')
ATTRIBUTION = ('Imagery: Esri World Imagery and contributors.  '
               'Roads: Alaska DOT&PF and © OpenStreetMap contributors.  Creek: © OpenStreetMap contributors.')
