"""Year in sport posters: a year of activities on a 50 x 70 cm poster, in four designs.

`night` draws every activity in the home city over its streets, with the year's numbers
underneath. `traces` draws each GPS activity as its own small multiple around the year, in
white with the races in amber; `traces_sport` colours them by sport instead. `every_year`
puts every year's `traces_sport` up to the chosen one on a single poster, as a grid of panels.

A poster is one self-contained SVG: an HTML page in a foreignObject with its layers and fonts
inlined, since an SVG drawn as an image loads nothing from outside itself. The app's export
draws it onto a canvas at print size in the browser, so the Pi never rasterises 45 megapixels.
"""
import base64
import datetime as dt
import html
import json
import math
import re
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass
from enum import StrEnum
from importlib import resources
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import polyline
import requests
from shapely.geometry import Point

from backend.errors import Invalid, NotFound, UpstreamUnavailable
from backend.services.coverage import osm_dir
from backend.services.races import race_activity
from zone2.activities_cache import StravaActivitiesCache
from zone2.city_coverage import atomic_write
from zone2.core import Zone2


class Design(StrEnum):
    NIGHT = 'night'
    TRACES = 'traces'
    TRACES_SPORT = 'traces_sport'
    EVERY_YEAR = 'every_year'


BOARD_W, BOARD_H, MARGIN = 1890, 2646, 88   # 50 x 70 cm at 96 px per inch
CONTENT_W = BOARD_W - 2 * MARGIN
HERO_H = 1320
PRIVACY_TRIM_M = 250
PLACE_RADIUS_KM = 20
EVENING_HOURS = (17, 20)
NATURAL_EARTH_LAND = 'https://naciscdn.org/naturalearth/50m/physical/ne_50m_land.zip'
STREET_CLASSES = {'primary', 'secondary', 'tertiary', 'residential', 'unclassified', 'living_street', 'trunk',
                  'primary_link', 'secondary_link', 'tertiary_link', 'pedestrian', 'cycleway'}
FONTS = ('https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,100..900'
         '&family=Big+Shoulders:opsz,wght@10..72,100..900&display=swap')
# Google Fonts serves woff2 only to a browser it knows.
BROWSER_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/131.0 Safari/537.36')

AMBER, WHITE, INK, MUTED, SOFT, RULE = '#FF9F1A', '#FFFFFF', '#F4F4F2', '#9AA1AB', '#B9BEC6', '#2A2A2A'
DISPLAY = "font-family: 'Big Shoulders', sans-serif"


class Group(StrEnum):
    RUN = 'run'
    STRENGTH = 'strength'
    SWIM = 'swim'
    RIDE = 'ride'
    CLIMB = 'climb'
    RACKET = 'racket'
    TEAM = 'team'
    OTHER = 'other'


@dataclass(frozen=True)
class GroupStyle:
    color: str
    label: str | None   # None: named after the sports done in it
    sports: frozenset[str]


GROUPS: dict[Group, GroupStyle] = {
    Group.RUN: GroupStyle(AMBER, 'Running', frozenset({'Run', 'TrailRun', 'VirtualRun'})),
    Group.STRENGTH: GroupStyle('#8E8E8E', 'Strength and mobility', frozenset({
        'WeightTraining', 'Workout', 'Pilates', 'Yoga', 'Crossfit', 'HighIntensityIntervalTraining',
        'Elliptical', 'StairStepper'})),
    Group.SWIM: GroupStyle('#2EC4F0', 'Swimming', frozenset({'Swim'})),
    Group.RIDE: GroupStyle('#34D399', 'Cycling', frozenset({
        'Ride', 'VirtualRide', 'EBikeRide', 'GravelRide', 'MountainBikeRide', 'EMountainBikeRide'})),
    Group.CLIMB: GroupStyle('#A78BFA', 'Climbing', frozenset({'RockClimbing'})),
    Group.RACKET: GroupStyle('#C8F03C', None, frozenset({
        'Padel', 'Tennis', 'Squash', 'Pickleball', 'Badminton', 'TableTennis', 'Racquetball'})),
    Group.TEAM: GroupStyle('#FF5E7E', None, frozenset({'Soccer', 'Basketball', 'Volleyball', 'Cricket'})),
    Group.OTHER: GroupStyle('#8AA4C8', None, frozenset()),
}
SPORT_NAMES = {'AlpineSki': 'skiing', 'BackcountrySki': 'ski touring', 'NordicSki': 'cross-country skiing',
               'Walk': 'walking', 'Hike': 'hiking', 'TableTennis': 'table tennis', 'StandUpPaddling': 'paddleboarding'}
# Their GPS is a scribble inside a court, pitch or gym, not a route.
NO_ROUTE_GROUPS = {Group.RACKET, Group.TEAM, Group.STRENGTH, Group.CLIMB}
BEST_EFFORTS = (('1K', '1 km', 1000), ('1 mile', '1 mile', 1609.34), ('5K', '5K', 5000), ('10K', '10K', 10000),
                ('10 mile', '10 mile', 16093.4), ('Half-Marathon', 'Half marathon', 21097.5),
                ('Marathon', 'Marathon', 42195))


def group_of(sport_type: str) -> Group:
    return next((g for g, s in GROUPS.items() if sport_type in s.sports), Group.OTHER)


def sport_name(sport_type: str) -> str:
    return SPORT_NAMES.get(sport_type) or re.sub(r'(?<!^)(?=[A-Z])', ' ', sport_type).lower()


def join_words(words: list[str]) -> str:
    text = ' and '.join(words) if len(words) <= 2 else ', '.join(words)
    return text[:1].upper() + text[1:]


def fmt_time(seconds: float) -> str:
    s = int(round(seconds))
    return f'{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}' if s >= 3600 else f'{s // 60}:{s % 60:02d}'


def fmt_day(day: dt.date) -> str:
    return f'{day.day} {day:%b}'


def fmt_km(metres: float) -> str:
    km = metres / 1000
    return f'{km:.1f}' if km >= 10 else f'{km:.2f}'


# ── Data ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Place:
    lat: float
    lon: float
    activities: int
    country: str | None


@dataclass(frozen=True)
class Race:
    name: str
    day: dt.date
    group: Group
    distance_m: float
    time_s: float | None          # None: not raced yet
    target_pace_s: float | None   # per km, from the race calendar


@dataclass
class YearData:
    year: int
    end: dt.date        # the last day counted
    complete: bool
    acts: pd.DataFrame  # one row per activity: d, g, pts, place, race
    places: list[Place]
    home: int | None    # index into places
    races: list[Race]
    prediction: pd.DataFrame  # date, t: Garmin's predicted 10K, seconds


def hav_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def trim(pts: list[tuple[float, float]], metres: float = PRIVACY_TRIM_M) -> list[tuple[float, float]]:
    """Drop the first and last metres, so no trace shows where it starts or ends."""
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + hav_m(a, b))
    if cum[-1] < 4 * metres:
        return pts
    return [p for p, c in zip(pts, cum) if metres <= c <= cum[-1] - metres]


def parse_json(cell: Any) -> Any:
    """A cell Strava gave as JSON: parsed if it is still a string, None if missing."""
    if isinstance(cell, str):
        try:
            return json.loads(cell)
        except ValueError:
            return None
    return cell if isinstance(cell, (dict, list, tuple, np.ndarray)) else None


def column(acts: pd.DataFrame, name: str) -> pd.Series:
    return acts[name] if name in acts else pd.Series(None, index=acts.index, dtype=object)


def track(latlng: Any, map_cell: Any) -> list[tuple[float, float]] | None:
    pts = [(float(p[0]), float(p[1])) for p in (latlng if latlng is not None else [])
           if p is not None and len(p) == 2 and None not in p]
    if len(pts) <= 10:
        summary = (parse_json(map_cell) or {}).get('summary_polyline')
        pts = polyline.decode(summary) if summary else []
    return trim(pts) if len(pts) > 2 else None


def start_point(cell: Any) -> tuple[float, float] | None:
    v = parse_json(cell)
    if v is None or len(v) != 2 or v[0] is None:
        return None
    return float(v[0]), float(v[1])


def zone_countries() -> dict[str, str]:
    """Time zone name -> country code, from the tz database's zone.tab."""
    tables = [Path('/usr/share/zoneinfo/zone.tab')]
    try:
        tables.insert(0, resources.files('tzdata') / 'zoneinfo' / 'zone.tab')
    except ModuleNotFoundError:
        pass
    for table in tables:
        try:
            lines = table.read_text().splitlines()
        except OSError:
            continue
        return {cols[2]: cols[0] for cols in (ln.split('\t') for ln in lines if ln and not ln.startswith('#'))}
    return {}


def cluster_places(starts: pd.Series, zones: pd.Series) -> tuple[list[Place], pd.Series]:
    """Group start points into places: each place is everything within PLACE_RADIUS_KM
    of its densest start, densest places first."""
    has = starts.dropna()
    if has.empty:
        return [], pd.Series(index=starts.index, dtype=float)
    lat = np.radians(np.array([p[0] for p in has]))
    lon = np.radians(np.array([p[1] for p in has]))
    dlat, dlon = lat[:, None] - lat[None, :], lon[:, None] - lon[None, :]
    h = np.sin(dlat / 2) ** 2 + np.cos(lat[:, None]) * np.cos(lat[None, :]) * np.sin(dlon / 2) ** 2
    near = 2 * 6371 * np.arcsin(np.sqrt(h)) <= PLACE_RADIUS_KM
    countries = zone_countries()
    free = np.ones(len(has), bool)
    label = np.full(len(has), -1)
    places: list[Place] = []
    while free.any():
        seed = int(np.argmax((near & free[None, :]).sum(axis=1) * free))
        members = near[seed] & free
        free &= ~members
        label[members] = len(places)
        zone_names = zones.loc[has.index[members]].dropna().map(lambda z: str(z).split(') ')[-1])
        country = zone_names.map(countries).dropna().mode()
        places.append(Place(float(np.degrees(lat[members]).mean()), float(np.degrees(lon[members]).mean()),
                            int(members.sum()), country.iloc[0] if len(country) else None))
    return places, pd.Series(label, index=has.index).reindex(starts.index)


def load_races(con: sqlite3.Connection, year: int, acts: pd.DataFrame) -> tuple[list[Race], set[int]]:
    rows = con.execute("SELECT name, date, sport_type, distance_km, target_pace FROM race_events "
                       "WHERE date LIKE ? ORDER BY date", (f'{year}-%',)).fetchall()
    races, ids = [], set()
    for name, day, sport_type, distance_km, target_pace in rows:
        activity_id = race_activity(acts, day, sport_type or 'Run', distance_km)
        act = acts[acts.id == activity_id].iloc[0] if activity_id is not None else None
        if act is not None:
            ids.add(activity_id)
        # Calendar names often carry the year or a " - location" tail; the poster has room for neither.
        short = re.sub(r'\s*\b(19|20)\d{2}\b', '', name).split(' - ')[0].strip()
        races.append(Race(short, dt.date.fromisoformat(day), group_of(sport_type or 'Run'),
                          float(act.distance) if act is not None else (distance_km or 0) * 1000,
                          float(act.elapsed_time) if act is not None else None,
                          float(target_pace) * 60 if target_pace else None))
    return races, ids


def load_prediction(con: sqlite3.Connection, year: int) -> pd.DataFrame:
    try:
        rows = con.execute("SELECT date, summary FROM garmin_daily_summary WHERE metric = 'race_predictions' "
                           "AND date LIKE ? ORDER BY date", (f'{year}-%',)).fetchall()
    except sqlite3.OperationalError:
        return pd.DataFrame(columns=['date', 't'])
    pred = pd.DataFrame(rows, columns=['date', 'summary'])
    pred['t'] = pred.summary.map(lambda s: (parse_json(s) or {}).get('time_10k_s'))
    pred['date'] = pd.to_datetime(pred.date)
    return pred.dropna(subset=['t'])[['date', 't']]


def load_year(year: int, activities: StravaActivitiesCache, calendar_db: Path, today: dt.date) -> YearData:
    view = activities.get_prepared_view()
    if view.empty:
        raise NotFound(f'No activities in {year}')
    acts = view[view.start_date_local.dt.year == year].copy()
    if acts.empty:
        raise NotFound(f'No activities in {year}')
    acts['d'] = acts.start_date_local.dt.tz_localize(None)
    acts = acts.sort_values('d').reset_index(drop=True)
    acts['g'] = acts.sport_type.map(group_of)
    streams = activities.get_streams_bulk(acts.id.astype('int64'))
    acts['pts'] = [track((streams.get(int(i)) or {}).get('latlng'), m) for i, m in zip(acts.id, column(acts, 'map'))]
    starts = [start_point(s) or (pts[0] if pts else None) for s, pts in zip(column(acts, 'start_latlng'), acts.pts)]
    places, labels = cluster_places(pd.Series(starts, index=acts.index, dtype=object), column(acts, 'timezone'))
    acts['place'] = labels
    with closing(sqlite3.connect(calendar_db)) as con:
        races, race_ids = load_races(con, year, acts)
        prediction = load_prediction(con, year)
    acts['race'] = acts.id.isin(race_ids)
    complete = today >= dt.date(year, 12, 31)
    end = dt.date(year, 12, 31) if complete else min(today, acts.d.max().date())
    home = max(range(len(places)), key=lambda i: places[i].activities) if places else None
    return YearData(year, end, complete, acts, places, home, races, prediction)


def load_years(last: int, activities: StravaActivitiesCache, calendar_db: Path, today: dt.date) -> list[YearData]:
    """Every year with activities up to `last`, oldest first."""
    view = activities.get_prepared_view()
    years = sorted({int(y) for y in view.start_date_local.dt.year.unique()}) if not view.empty else []
    return [load_year(y, activities, calendar_db, today) for y in years if y < last] + \
        [load_year(last, activities, calendar_db, today)]


# ── Downloads, kept in the cache dir ──────────────────────────────────────


def download(url: str, what: str, headers: dict[str, str] | None = None) -> bytes:
    try:
        response = requests.get(url, headers=headers, timeout=60)
        response.raise_for_status()
    except requests.RequestException as e:
        raise UpstreamUnavailable(f"Couldn't download {what} for the poster: {e}") from e
    return response.content


def keep(path: Path, data: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data)


def embedded_fonts(cache: Path) -> str:
    """The poster's @font-face rules, each font inlined as a data URL."""
    path = cache / 'fonts.css'
    if path.exists():
        return path.read_text()
    css = download(FONTS, 'its fonts', {'User-Agent': BROWSER_UA}).decode()
    css = re.sub(r'url\((https://[^)]+)\)', lambda m: 'url(data:font/woff2;base64,'
                 + base64.b64encode(download(m.group(1), 'its fonts')).decode() + ')', css)
    keep(path, css)
    return css


def natural_earth_land(cache: Path) -> gpd.GeoDataFrame:
    path = cache / 'ne_50m_land.zip'
    if not path.exists():
        keep(path, download(NATURAL_EARTH_LAND, 'the world map'))
    return gpd.read_file(f'zip://{path}')


# ── SVG layers ────────────────────────────────────────────────────────────

Projection = Callable[[float, float], tuple[float, float]]


def svg(w: float, h: float, body: str) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" width="{w:.0f}" height="{h:.0f}">{body}</svg>'


def img(layer: str, alt: str, style: str) -> str:
    data = base64.b64encode(layer.encode()).decode()
    return f'<img src="data:image/svg+xml;base64,{data}" alt="{html.escape(alt)}" style="{style}"/>'


def fit(points: np.ndarray, w: float, h: float, pad: float, q: float = 0.0) -> Projection:
    """Fit lat/lon points into a w x h box, keeping their shape; `q` crops that share
    of outliers off each side so one far-off trace doesn't shrink the rest."""
    k = math.cos(math.radians(points[:, 0].mean()))
    xs, ys = points[:, 1] * k, points[:, 0]
    minx, maxx = np.quantile(xs, [q, 1 - q])
    miny, maxy = np.quantile(ys, [q, 1 - q])
    bw, bh = max(maxx - minx, 1e-6), max(maxy - miny, 1e-6)
    s = min((w - 2 * pad) / bw, (h - 2 * pad) / bh)
    ox, oy = (w - bw * s) / 2 - minx * s, (h - bh * s) / 2 + maxy * s
    return lambda la, lo: (lo * k * s + ox, -la * s + oy)


def path_d(pts: Iterable[tuple[float, float]], proj: Projection, min_step: float = 0.7, digits: int = 1) -> str:
    out, last = [], None
    for la, lo in pts:
        x, y = proj(la, lo)
        if last and math.hypot(x - last[0], y - last[1]) < min_step:
            continue
        out.append(f"{'M' if not out else 'L'}{x:.{digits}f},{y:.{digits}f}")
        last = (x, y)
    return ''.join(out)


def city_streets(maps: Path, lat: float, lon: float) -> list[list[tuple[float, float]]]:
    """The street network of the coverage city the home place is in, as lat/lon lines."""
    for boundary in sorted(maps.glob('*_boundary.parquet')):
        if not gpd.read_parquet(boundary).to_crs(4326).contains(Point(lon, lat)).any():
            continue
        edges = gpd.read_parquet(maps / boundary.name.replace('_boundary', '_edges'), columns=['highway', 'geometry'])
        edges = edges[edges.highway.astype(str).isin(STREET_CLASSES)].to_crs(4326)
        return [[(y, x) for x, y in part.coords] for g in edges.geometry for part in getattr(g, 'geoms', [g])]
    return []


def hero_svg(rows: pd.DataFrame, streets: list[list[tuple[float, float]]]) -> str:
    """Every activity in the home place, glowing over the city's streets; races in white."""
    proj = fit(np.array([p for t in rows.pts for p in t]), BOARD_W, HERO_H, 0, q=0.03)
    body = []
    if streets:
        d = ''.join(path_d(line, proj, 1.6, 0) for line in streets)
        body.append(f'<path d="{d}" fill="none" stroke="#1F1F1F" stroke-width="1.1" '
                    f'stroke-linecap="round" stroke-linejoin="round"/>')
    defs = []
    for g, sub in rows.groupby('g'):
        color = GROUPS[Group(g)].color
        defs.append(f'<g id="{g}">' + ''.join(f'<path d="{path_d(p, proj, 1.2)}"/>' for p in sub.pts) + '</g>')
        body.append(f'<g fill="none" stroke-linecap="round" stroke-linejoin="round">'
                    f'<use href="#{g}" stroke="{color}" stroke-width="14" stroke-opacity="0.045"/>'
                    f'<use href="#{g}" stroke="{color}" stroke-width="4.5" stroke-opacity="0.2"/>'
                    f'<use href="#{g}" stroke="{color}" stroke-width="1.4" stroke-opacity="0.9"/></g>')
    races = rows[rows.race]
    if len(races):
        body.append('<g fill="none" stroke="#FFFFFF" stroke-width="2.2" stroke-linecap="round" '
                    'stroke-linejoin="round" stroke-opacity="0.95">'
                    + ''.join(f'<path d="{path_d(p, proj, 1.2)}"/>' for p in races.pts) + '</g>')
    return svg(BOARD_W, HERO_H, f'<defs>{"".join(defs)}</defs>' + ''.join(body))


LOCATOR_W, LOCATOR_H = 323, 666


def locator_svg(places: list[Place], home: int, land: gpd.GeoDataFrame) -> str:
    """The places on a frameless map that fades out at its edges; the home place in amber."""
    lats, lons = [p.lat for p in places], [p.lon for p in places]
    pad_lat = max(1.5, (max(lats) - min(lats)) * 0.13)
    pad_lon = max(2.0, (max(lons) - min(lons)) * 0.3)
    lat0, lat1, lon0, lon1 = min(lats) - pad_lat, max(lats) + pad_lat, min(lons) - pad_lon, max(lons) + pad_lon
    k = math.cos(math.radians((lat0 + lat1) / 2))
    s = min(LOCATOR_W / ((lon1 - lon0) * k), LOCATOR_H / (lat1 - lat0))
    cx, cy = (lon0 + lon1) / 2 * k * s, (lat0 + lat1) / 2 * s
    proj = lambda la, lo: (lo * k * s - cx + LOCATOR_W / 2, -la * s + cy + LOCATOR_H / 2)
    span_lon, span_lat = LOCATOR_W / 2 / (k * s) + 1, LOCATOR_H / 2 / s + 1
    clip = (cx / (k * s) - span_lon, cy / s - span_lat, cx / (k * s) + span_lon, cy / s + span_lat)
    rings = []
    for geom in land.clip_by_rect(*clip).geometry:
        for poly in getattr(geom, 'geoms', [geom]):
            if poly.is_empty or poly.geom_type != 'Polygon':
                continue
            for ring in [poly.exterior, *poly.interiors]:
                rings.append(path_d(((y, x) for x, y in ring.coords), proj, 0.6) + 'Z')
    defs = ('<defs><radialGradient id="fg" cx="50%" cy="50%" r="50%">'
            '<stop offset="55%" stop-color="#fff"/><stop offset="100%" stop-color="#000"/></radialGradient>'
            f'<mask id="fade" maskUnits="userSpaceOnUse" x="0" y="0" width="{LOCATOR_W}" height="{LOCATOR_H}">'
            f'<rect x="0" y="0" width="{LOCATOR_W}" height="{LOCATOR_H}" fill="url(#fg)"/></mask></defs>')
    body = (f'<g mask="url(#fade)"><path d="{"".join(rings)}" fill="#FFFFFF" fill-opacity="0.06" '
            f'stroke="#FFFFFF" stroke-opacity="0.35" stroke-width="1.1"/></g>')
    for i in sorted(range(len(places)), key=lambda i: i == home):
        x, y = proj(places[i].lat, places[i].lon)
        r = 4 + 2.2 * math.sqrt(places[i].activities)
        color = AMBER if i == home else INK
        body += (f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r + 5:.1f}" fill="{color}" fill-opacity="0.16"/>'
                 f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{color}"/>')
    return svg(LOCATOR_W, LOCATOR_H, defs + body)


def quilt_svg(acts: pd.DataFrame, w: float = CONTENT_W, gap: float = 20, per_row: int = 3,
              tile_gap: float = 5) -> tuple[str, float]:
    """A column per month, a tile per activity stacked bottom-up in date order: its route
    when it has one, else a dot sized by its time."""
    colw = (w - 11 * gap) / 12
    tile = (colw - (per_row - 1) * tile_gap) / per_row
    per_month = acts.groupby(acts.d.dt.month).size()
    h = math.ceil(per_month.max() / per_row) * (tile + tile_gap) - tile_gap
    body = []
    for m, month in acts.groupby(acts.d.dt.month):
        for j, a in enumerate(month.itertuples()):
            r, c = divmod(j, per_row)
            x0, y0 = (m - 1) * (colw + gap) + c * (tile + tile_gap), h - (r + 1) * (tile + tile_gap) + tile_gap
            color = GROUPS[Group(a.g)].color
            body.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{tile:.1f}" height="{tile:.1f}" rx="3.5" '
                        f'fill="{color}" fill-opacity="{0.3 if a.race else 0.16}"/>')
            if a.pts and a.distance > 400:
                proj = fit(np.array(a.pts), tile, tile, tile * 0.13)
                d = path_d(a.pts, lambda la, lo: (proj(la, lo)[0] + x0, proj(la, lo)[1] + y0), 0.5)
                body.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{2.2 if a.race else 1.5}" '
                            f'stroke-linecap="round" stroke-linejoin="round"/>')
            else:
                rr = max(3, min(tile / 2 - tile * 0.12, 2 + tile * 0.26 * math.sqrt(a.moving_time / 60 / 90)))
                body.append(f'<circle cx="{x0 + tile / 2:.1f}" cy="{y0 + tile / 2:.1f}" r="{rr:.1f}" fill="{color}"/>')
    return svg(w, h, ''.join(body)), round(h)


def waffle_svg(hours: list[tuple[Group, float]], w: float = 386, cols: int = 20, gap: float = 3) -> tuple[str, float]:
    """A square per hour, coloured by sport."""
    cells = [g for g, h in hours for _ in range(int(round(h)))]
    rows = max(10, math.ceil(len(cells) / cols))
    s = (w - (cols - 1) * gap) / cols
    body = []
    for i in range(cols * rows):
        r, c = divmod(i, cols)
        fill = GROUPS[cells[i]].color if i < len(cells) else '#1A1A1A'
        body.append(f'<rect x="{c * (s + gap):.2f}" y="{r * (s + gap):.2f}" width="{s:.2f}" height="{s:.2f}" '
                    f'rx="3" fill="{fill}"/>')
    h = rows * s + (rows - 1) * gap
    return svg(w, h, ''.join(body)), round(h)


def prediction_svg(pred: pd.DataFrame, year: int, w: float = 386, h: float = 150) -> str:
    """The predicted time over the year, low in the box so the number can sit on top;
    a dashed line marks the round five minutes the year crossed, if it crossed one."""
    t0, t1 = pred.t.min(), pred.t.max()
    span = max(t1 - t0, 60)
    lo, hi = t0 - 1.2 * span, t1 + 0.95 * span
    days = pd.Timestamp(year, 12, 31).day_of_year
    x = lambda d: (d.day_of_year - 1) / (days - 1) * w
    y = lambda t: (t - lo) / (hi - lo) * (h - 10) + 5
    pts = [(x(d), y(t)) for d, t in zip(pred.date, pred.t)]
    line = ' '.join(f'{a:.1f},{b:.1f}' for a, b in pts)
    area = f'{pts[0][0]:.1f},{h} {line} {pts[-1][0]:.1f},{h}'
    ex, ey = pts[-1]
    mark = math.floor(t1 / 300) * 300
    rule = (f'<line x1="0" x2="{w}" y1="{y(mark):.1f}" y2="{y(mark):.1f}" stroke="#4A4A4A" stroke-width="1.5" '
            f'stroke-dasharray="6 6"/>') if t0 <= mark <= t1 else ''
    return svg(w, h, f'<polygon points="{area}" fill="{AMBER}" fill-opacity="0.09"/>{rule}'
                     f'<polyline points="{line}" fill="none" stroke="{AMBER}" stroke-width="3" '
                     f'stroke-linejoin="round" stroke-linecap="round"/>'
                     f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="11" fill="{AMBER}" fill-opacity="0.25"/>'
                     f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="6" fill="{AMBER}"/>')


# ── The traces grid ───────────────────────────────────────────────────────

GRID_H = BOARD_H - 2 * MARGIN
TITLE_W, TITLE_H = 900, 470   # what the year and its subtitle need in the middle


@dataclass(frozen=True)
class GridLayout:
    cols: int
    rows: int
    hole_w: int   # cells the title takes, centred
    hole_h: int
    w: float = CONTENT_W
    h: float = GRID_H

    @property
    def cell_w(self) -> float:
        return self.w / self.cols

    @property
    def cell_h(self) -> float:
        return self.h / self.rows

    @property
    def cells(self) -> int:
        return self.cols * self.rows - self.hole_w * self.hole_h


def grid_layout(n: int, w: float = CONTENT_W, h: float = GRID_H) -> GridLayout:
    """The grid that holds n traces in w x h around a centred hole for the title: one with no empty
    row if it can, then two columns of traces either side, then the fewest empty cells,
    then the squarest cells. When every grid leaves a row empty (a few traces): the fewest empty cells."""
    k = w / CONTENT_W
    options = []
    for cols in range(4, 21):
        for rows in range(5, 31):
            ratio = (h / rows) / (w / cols)
            if not 0.88 <= ratio <= 1.25:
                continue
            for hole_w in range(cols, 2, -2):
                for hole_h in range(rows - 2, 0, -2):
                    layout = GridLayout(cols, rows, hole_w, hole_h, w, h)
                    blanks = layout.cells - n
                    if (hole_w * layout.cell_w < TITLE_W * k or not TITLE_H * k <= hole_h * layout.cell_h <= 900 * k
                            or blanks < 0):
                        continue
                    empty_row = blanks >= cols
                    options.append(((empty_row, blanks if empty_row else 0, (cols - hole_w) // 2 < 2, blanks,
                                     abs(ratio - 1)), layout))
    if not options:
        raise Invalid(f'{n} traces are more than one poster holds')
    return min(options, key=lambda o: o[0])[1]


def grid_svg(gps: pd.DataFrame, layout: GridLayout, color: Callable[[Any], str], race_color: str,
             line: float = 1.0) -> str:
    """Each trace in its own cell, in reading order around the hole; a partial last row is centred."""
    hx, hy = (layout.cols - layout.hole_w) // 2, (layout.rows - layout.hole_h) // 2
    slots = [(r, c) for r in range(layout.rows) for c in range(layout.cols)
             if not (hy <= r < hy + layout.hole_h and hx <= c < hx + layout.hole_w)][:len(gps)]
    last = [s for s in slots if s[0] == slots[-1][0]]
    if len(last) < layout.cols and slots[-1][0] >= hy + layout.hole_h:
        shift = (layout.cols - len(last)) / 2
        slots = [(r, c + shift) if (r, c) in last else (r, c) for r, c in slots]
    size = min(layout.cell_w, layout.cell_h)
    pad = size * 0.13
    halo, body = [], []
    for (r, c), (_, a) in zip(slots, gps.iterrows()):
        x0 = c * layout.cell_w + (layout.cell_w - size) / 2
        y0 = r * layout.cell_h + (layout.cell_h - size) / 2
        proj = fit(np.array(a.pts), size, size, pad)
        d = path_d(a.pts, lambda la, lo: (proj(la, lo)[0] + x0, proj(la, lo)[1] + y0), 0.8)
        stroke, width = (race_color, 3.0 * line) if a.race else (color(a), 2.4 * line)
        halo.append(f'<path d="{d}" stroke="{stroke}" stroke-width="{width * 2.4:.1f}"/>')
        body.append(f'<path d="{d}" stroke="{stroke}" stroke-width="{width:.1f}"/>')
    attrs = 'fill="none" stroke-linecap="round" stroke-linejoin="round"'
    return svg(layout.w, layout.h,
               '<defs><filter id="g" x="-20%" y="-20%" width="140%" height="140%">'
               f'<feGaussianBlur stdDeviation="{3.2 * line:.2f}"/></filter></defs>'
               f'<g {attrs} opacity="0.45" filter="url(#g)">{"".join(halo)}</g><g {attrs}>{"".join(body)}</g>')


# ── Pages ─────────────────────────────────────────────────────────────────


def poster(title: str, board: str, fonts: str) -> str:
    """The board as one SVG; its HTML is XHTML, so every element is closed."""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{BOARD_W}" height="{BOARD_H}" '
            f'viewBox="0 0 {BOARD_W} {BOARD_H}"><title>{html.escape(title)}</title>'
            f'<foreignObject x="0" y="0" width="{BOARD_W}" height="{BOARD_H}">'
            f'<div xmlns="http://www.w3.org/1999/xhtml"><style>{fonts}</style>{board}</div>'
            '</foreignObject></svg>')


def board_open() -> str:
    return (f'<div style="position: relative; width: {BOARD_W}px; height: {BOARD_H}px; overflow: hidden; '
            f"background: #000000; color: {INK}; font-family: 'Archivo', sans-serif\">")


def title_block(year: int, size: float, sub: float = 60) -> str:
    return (f'<h1 style="margin: 0; {DISPLAY}; font-weight: 800; font-size: {size:.0f}px; line-height: 0.78; '
            f'letter-spacing: -0.01em; color: {WHITE}">{year}</h1>'
            f'<p style="margin: 0; font-size: {sub:.0f}px; font-weight: 500; letter-spacing: -0.01em; color: {WHITE}">'
            'A year in sport</p>')


def h2(text: str, margin: str = '0') -> str:
    return f'<h2 style="margin: {margin}; font-size: 28px; font-weight: 600; color: {WHITE}">{html.escape(text)}</h2>'


def stat(value: str, label: str) -> str:
    return (f'<div style="display: flex; flex-direction: column; gap: 6px"><span style="{DISPLAY}; font-weight: 700; '
            f'font-size: 168px; line-height: 0.86; color: {WHITE}">{value}</span>'
            f'<span style="font-size: 26px; color: {MUTED}">{html.escape(label)}</span></div>')


def plural(n: int, word: str) -> str:
    if n == 1:
        return f'{n} {word}'
    return f'{n} {word[:-1]}ies' if word.endswith('y') else f'{n} {word}s'


@dataclass(frozen=True)
class Small:
    value: str
    label: str


def small_things(y: YearData) -> list[Small]:
    acts = y.acts
    days = sorted(set(acts.d.dt.date))
    weekday = acts.d.dt.day_name().value_counts()
    elapsed = (y.end - dt.date(y.year, 1, 1)).days + 1
    weeks = pd.period_range(f'{y.year}-01-01', y.end, freq='W-SUN')
    active_weeks = set(acts.d.dt.to_period('W-SUN'))
    streak = best = 1
    for a, b in zip(days, days[1:]):
        streak = streak + 1 if (b - a).days == 1 else 1
        best = max(best, streak)
    hours = acts.d.dt.hour
    evening = ((hours >= EVENING_HOURS[0]) & (hours < EVENING_HOURS[1])).mean()
    out = [Small(weekday.index[0], f'most active day, {weekday.iloc[0]} sessions'),
           Small(f'{len(days) / (elapsed / 7):.1f}', 'active days a week, on average'),
           Small(f'{sum(w in active_weeks for w in weeks)} of {len(weeks)}', 'weeks with at least one session'),
           Small(f'{best} days', 'longest streak')]
    runs = acts[acts.g == Group.RUN]
    if len(runs):
        week_km = runs.groupby(runs.d.dt.to_period('W-SUN')).distance.sum() / 1000
        out.append(Small(f'{week_km.max():.0f} km', 'biggest running week'))
    out.append(Small(f'{evening * 100:.0f}%', f'of sessions started between {EVENING_HOURS[0] - 12} '
                                              f'and {EVENING_HOURS[1] - 12} pm'))
    return out


def season_bests(acts: pd.DataFrame) -> list[tuple[str, float, float]]:
    """The year's fastest time at each standard distance: (label, seconds, metres)."""
    best: dict[str, float] = {}
    for cell in column(acts[acts.g == Group.RUN], 'best_efforts'):
        efforts = parse_json(cell)
        if not isinstance(efforts, (list, np.ndarray)):
            continue
        for e in efforts:
            name, t = e.get('name'), e.get('elapsed_time')
            if name and t and t < best.get(name, math.inf):
                best[name] = t
    rows = [(label, best[name], metres) for name, label, metres in BEST_EFFORTS if name in best]
    return rows[:4] + rows[-1:] if len(rows) > 5 else rows


def months_row(y: YearData) -> str:
    per_month = y.acts.groupby(y.acts.d.dt.month).size()
    cells = []
    for m in range(1, 13):
        n = int(per_month.get(m, 0))
        if y.complete or m < y.end.month:
            note = str(n)
        elif m == y.end.month:
            note = f'{n} so far'
        else:
            note = 'to come'
        cells.append(f'<div style="display: flex; flex-direction: column"><span style="font-size: 22px; '
                     f'font-weight: 600">{dt.date(y.year, m, 1):%b}</span>'
                     f'<span style="font-size: 20px; color: {MUTED}">{note}</span></div>')
    return (f'<div style="display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: 20px; '
            f'padding-top: 10px; border-top: 1px solid {RULE}">{"".join(cells)}</div>')


def hours_column(y: YearData) -> str:
    hours = y.acts.groupby('g').moving_time.sum().div(3600)
    order = [Group(g) for g in hours.drop(Group.OTHER, errors='ignore').sort_values(ascending=False).index]
    if Group.OTHER in hours.index:
        order.append(Group.OTHER)
    ranked = [(g, float(hours[g])) for g in order if round(hours[g]) > 0]
    waffle, h = waffle_svg(ranked)
    legend = []
    for g, h_g in ranked:
        style = GROUPS[g]
        types = y.acts[y.acts.g == g].groupby('sport_type').moving_time.sum().sort_values(ascending=False).index
        label = style.label or join_words([sport_name(t) for t in types])
        legend.append(f'<div style="display: flex; align-items: center; gap: 10px; font-size: 20px">'
                      f'<span style="width: 14px; height: 14px; border-radius: 3px; background: {style.color}"></span>'
                      f'<span style="flex: 1 1 0">{html.escape(label)}</span>'
                      f'<span style="color: {MUTED}">{round(h_g)} h</span></div>')
    return (f'<div style="display: flex; flex-direction: column; gap: 12px">'
            f'<div style="margin-bottom: 4px">{h2("Hours by sport")}</div>'
            + img(waffle, 'A square per hour of activity, colored by sport', f'width: 386px; height: {h}px') +
            f'<div style="display: flex; flex-direction: column; gap: 8px; margin-top: 6px">{"".join(legend)}</div></div>')


def races_column(y: YearData) -> str:
    rows = []
    for r in y.races:
        swim = r.group == Group.SWIM
        sport = 'swim' if swim else 'run' if r.group == Group.RUN else sport_name(r.group.value)
        if r.time_s is not None:
            per = r.time_s / (r.distance_m / (100 if swim else 1000))
            value, color = fmt_time(r.time_s), GROUPS[r.group].color
            pace = f'{fmt_time(per)}/100 m' if swim else f'{fmt_time(per)}/km'
        else:
            value, color = 'to come', '#5E646C'
            pace = f'goal {fmt_time(r.target_pace_s)}/km' if r.target_pace_s else ''
        rows.append(f'<div style="display: flex; justify-content: space-between; align-items: flex-end; gap: 16px">'
                    f'<div style="display: flex; flex-direction: column; gap: 2px">'
                    f'<span style="font-size: 22px; font-weight: 600">{html.escape(r.name)}</span>'
                    f'<span style="font-size: 20px; color: {MUTED}">{fmt_day(r.day)}, {fmt_km(r.distance_m)} km {sport}</span></div>'
                    f'<div style="display: flex; flex-direction: column; align-items: flex-end; gap: 4px">'
                    f'<span style="{DISPLAY}; font-weight: 700; font-size: 40px; line-height: 1; color: {color}">{value}</span>'
                    f'<span style="font-size: 18px; color: {MUTED}">{pace}</span></div></div>')
    return f'<div style="display: flex; flex-direction: column; gap: 22px">{h2("Races")}{"".join(rows)}</div>'


def fastest_column(y: YearData) -> str | None:
    bests = season_bests(y.acts)
    if not bests and len(y.prediction) < 2:
        return None
    rows = []
    for i, (label, t, metres) in enumerate(bests):
        border = '; border-bottom: 1px solid #1F1F1F' if i < len(bests) - 1 else ''
        rows.append(f'<div style="display: grid; grid-template-columns: 84px minmax(0, 1fr) auto; align-items: baseline; '
                    f'gap: 12px; padding: 5px 0{border}"><span style="font-size: 21px; color: {MUTED}">{label}</span>'
                    f'<span style="{DISPLAY}; font-weight: 700; font-size: 34px; line-height: 1">{fmt_time(t)}</span>'
                    f'<span style="font-size: 19px; color: {MUTED}">{fmt_time(t / metres * 1000)}/km</span></div>')
    out = (h2('Fastest this year', '0 0 4px 0') + f'<div style="display: flex; flex-direction: column">{"".join(rows)}</div>'
           if bests else '')
    if len(y.prediction) > 1:
        latest = float(y.prediction.t.iloc[-1])
        out += (h2('10K prediction', '16px 0 0 0' if bests else '0') +
                '<div style="position: relative; width: 386px; height: 150px">'
                + img(prediction_svg(y.prediction, y.year), 'The predicted 10K time through the year',
                      'position: absolute; left: 0; top: 0; width: 386px; height: 150px') +
                '<div style="position: absolute; left: 0; top: -6px; display: flex; align-items: baseline; gap: 12px">'
                f'<span style="{DISPLAY}; font-weight: 800; font-size: 84px; line-height: 0.9; color: {AMBER}">'
                f'{fmt_time(latest)}</span><span style="font-size: 22px; color: {SOFT}">{fmt_time(latest / 10)}/km</span>'
                '</div></div>')
    return f'<div style="display: flex; flex-direction: column; gap: 10px">{out}</div>'


def small_column(y: YearData) -> str:
    cells = ''.join(f'<div style="display: flex; flex-direction: column; gap: 4px"><span style="{DISPLAY}; '
                    f'font-weight: 700; font-size: 54px; line-height: 0.9">{html.escape(s.value)}</span>'
                    f'<span style="font-size: 20px; line-height: 1.3; color: {SOFT}">{html.escape(s.label)}</span></div>'
                    for s in small_things(y))
    return (f'<div style="display: flex; flex-direction: column; gap: 22px">{h2("Small things", "0 0 2px 0")}'
            f'<div style="display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 40px 20px">{cells}</div></div>')


def night_poster(y: YearData, maps: Path, cache: Path, fonts: str) -> str:
    """The night map: the home city's year over its streets, the numbers pinned to the bottom."""
    acts = y.acts
    gps = acts[acts.pts.notna()]
    parts = [board_open()]
    home_gps = gps[gps.place == y.home] if y.home is not None else gps.iloc[:0]
    if len(home_gps):
        home = y.places[y.home]
        parts.append(img(hero_svg(home_gps, city_streets(maps, home.lat, home.lon)),
                         'Every activity in the home city, glowing over its streets',
                         f'position: absolute; left: 0; top: 0; width: {BOARD_W}px; height: {HERO_H}px') +
                     f'<div style="position: absolute; left: 0; top: {HERO_H - 220}px; width: {BOARD_W}px; height: 220px; '
                     'background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,0.85) 70%, #000000 100%)"></div>')
    parts.append(f'<div style="position: absolute; left: {MARGIN}px; top: 64px; display: flex; flex-direction: column; '
                 f'gap: 18px">{title_block(y.year, 420)}</div>')
    if len(y.places) > 1:
        parts.append('<div style="position: absolute; right: 0; top: 0; width: 640px; height: '
                     f'{HERO_H}px; background: linear-gradient(270deg, #000000 0%, rgba(0,0,0,0.9) 42%, '
                     'rgba(0,0,0,0) 100%)"></div>' +
                     img(locator_svg(y.places, y.home, natural_earth_land(cache)),
                         'A map with a dot for each place, sized by the activities there',
                         f'position: absolute; left: 1544px; top: 59px; width: {LOCATOR_W}px; height: {LOCATOR_H}px'))
    countries = len({p.country for p in y.places if p.country})
    where = plural(len(y.places), 'place') + (f' in {plural(countries, "country")}' if countries else '')
    stats = ''.join([stat(f'{acts.distance.sum() / 1000:.0f}', 'kilometers'),
                     stat(f'{acts.moving_time.sum() / 3600:.0f}', 'hours moving'),
                     stat(str(acts.d.dt.date.nunique()), 'active days'),
                     stat(str(len(acts)), 'activities'),
                     stat(str(len(y.places)), where.split(' ', 1)[1])])
    quilt, quilt_h = quilt_svg(acts)
    columns = [c for c in (hours_column(y), races_column(y) if y.races else None, fastest_column(y), small_column(y))
               if c is not None]
    parts.append(f'<div style="position: absolute; left: {MARGIN}px; bottom: {MARGIN}px; width: {CONTENT_W}px; '
                 'display: flex; flex-direction: column; gap: 44px">'
                 f'<div style="display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 40px">{stats}</div>'
                 f'<div style="display: flex; flex-direction: column; gap: 14px">{h2("Every activity, by month")}'
                 + img(quilt, 'Every activity of the year as a tile, stacked in a column per month',
                       f'width: {CONTENT_W}px; height: {quilt_h}px') +
                 f'{months_row(y)}</div>'
                 f'<div style="display: grid; grid-template-columns: repeat({len(columns)}, minmax(0, 1fr)); gap: 56px; '
                 f'padding-top: 32px; border-top: 1px solid {RULE}">{"".join(columns)}</div></div></div>')
    return poster(f'{y.year}, a year in sport', ''.join(parts), fonts)


def year_traces(y: YearData) -> pd.DataFrame:
    return y.acts[y.acts.pts.notna() & ~y.acts.g.isin(NO_ROUTE_GROUPS)].reset_index(drop=True)


def traces_area(year: int, gps: pd.DataFrame, by_sport: bool, left: float, top: float, w: float, h: float) -> str:
    """The year's traces around its title, in a w x h box at (left, top) of the board."""
    k = w / CONTENT_W
    layout = grid_layout(len(gps), w, h)
    # Lines thin less than the box shrinks, so a small panel's traces still print.
    line = math.sqrt(k)
    if by_sport:
        layer = grid_svg(gps, layout, lambda a: GROUPS[Group(a.g)].color, WHITE, line)
    else:
        layer = grid_svg(gps, layout, lambda a: INK, AMBER, line)
    hole = (left + (layout.cols - layout.hole_w) // 2 * layout.cell_w,
            top + (layout.rows - layout.hole_h) // 2 * layout.cell_h,
            layout.hole_w * layout.cell_w, layout.hole_h * layout.cell_h)
    return (img(layer, f'Every GPS activity of {year} as its own trace, in date order',
                f'position: absolute; left: {left:.0f}px; top: {top:.0f}px; width: {w:.0f}px; height: {h:.0f}px') +
            f'<div style="position: absolute; left: {hole[0]:.0f}px; top: {hole[1]:.0f}px; width: {hole[2]:.0f}px; '
            f'height: {hole[3]:.0f}px; display: flex; flex-direction: column; align-items: center; '
            f'justify-content: center; gap: {22 * k:.0f}px">{title_block(year, 480 * k, 60 * k)}</div>')


def traces_poster(y: YearData, by_sport: bool, fonts: str) -> str:
    """Every GPS route as its own small multiple, in date order around the year."""
    gps = year_traces(y)
    if gps.empty:
        raise NotFound(f'No GPS activities in {y.year}')
    board = board_open() + traces_area(y.year, gps, by_sport, MARGIN, MARGIN, CONTENT_W, GRID_H) + '</div>'
    return poster(f'{y.year}, every trace', board, fonts)


PANEL_GAP = 56


def panel_grid(n: int) -> tuple[int, int]:
    """Columns and rows for n panels whose shape is closest to the board's."""
    def misfit(cols: int) -> float:
        rows = math.ceil(n / cols)
        w = (CONTENT_W - (cols - 1) * PANEL_GAP) / cols
        h = (GRID_H - (rows - 1) * PANEL_GAP) / rows
        return abs(math.log(w / h * BOARD_H / BOARD_W))
    cols = min(range(1, n + 1), key=misfit)
    return cols, math.ceil(n / cols)


def every_year_poster(years: list[YearData], fonts: str) -> str:
    """Each year's traces-by-sport poster as a panel, oldest first in reading order."""
    traced = [(y.year, gps) for y in years if not (gps := year_traces(y)).empty]
    if not traced:
        raise NotFound('No GPS activities yet')
    cols, rows = panel_grid(len(traced))
    w = (CONTENT_W - (cols - 1) * PANEL_GAP) / cols
    h = (GRID_H - (rows - 1) * PANEL_GAP) / rows
    panels = []
    for i, (year, gps) in enumerate(traced):
        r, c = divmod(i, cols)
        c += (cols - min(cols, len(traced) - r * cols)) / 2   # a partial last row is centred
        panels.append(traces_area(year, gps, True, MARGIN + c * (w + PANEL_GAP), MARGIN + r * (h + PANEL_GAP), w, h))
    return poster(f'{traced[0][0]} to {traced[-1][0]}, every trace', board_open() + ''.join(panels) + '</div>', fonts)


def build_poster(design: Design, years: list[YearData], maps: Path, cache: Path) -> str:
    """The poster as one SVG: of every year in `years` (oldest first) for EVERY_YEAR, else of
    the last. `maps` holds the coverage cities (the night map's streets), `cache` the fonts
    and the world map, downloaded on first use."""
    fonts = embedded_fonts(cache)
    if design == Design.EVERY_YEAR:
        return every_year_poster(years, fonts)
    if design == Design.NIGHT:
        return night_poster(years[-1], maps, cache, fonts)
    return traces_poster(years[-1], design == Design.TRACES_SPORT, fonts)


def year_poster(z2: Zone2, year: int, design: Design) -> str:
    args = (year, z2.strava_activities_cache, z2.data.calendar_db, z2.clock.today())
    years = load_years(*args) if design == Design.EVERY_YEAR else [load_year(*args)]
    return build_poster(design, years, osm_dir(), z2.workdir / 'year_poster')
