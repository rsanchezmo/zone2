"""The year in sport posters (backend/services/year_poster.py) as PNG and PDF files, without
the app: the posters the Dashboard exports, rendered by headless Chrome.

    poetry run python scripts/year_poster.py [--year 2026] [--ssh user@host]

--ssh reads the data from the app running on that host (its Docker container), so the
posters show what the app shows; without it they read the local data directory.
"""
import argparse
import datetime as dt
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.config import settings  # noqa: E402
from backend.errors import ServiceError  # noqa: E402
from backend.services.year_poster import BOARD_H, BOARD_W, Design, build_poster, load_years  # noqa: E402
from zone2.activities_cache import StravaActivitiesCache  # noqa: E402
from zone2.paths import DataDir  # noqa: E402

CHROME_PATHS = ('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
                '/Applications/Chromium.app/Contents/MacOS/Chromium',
                'google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser')


def find_chrome(given: str | None) -> str | None:
    for candidate in ([given] if given else CHROME_PATHS):
        found = shutil.which(candidate) or (candidate if Path(candidate).exists() else None)
        if found:
            return found
    return None


def render(chrome: str, poster: Path, scale: float) -> None:
    """A PNG at `scale` times the board's pixels, and a PDF of that picture at the
    poster's size. Not Chrome's own PDF: viewers and print shops draw its soft fades
    and masks with seams, while the picture is exactly what Chrome shows."""
    png = poster.with_suffix('.png')
    subprocess.run([chrome, '--headless=new', '--disable-gpu', '--hide-scrollbars',
                    f'--window-size={BOARD_W},{BOARD_H}', f'--force-device-scale-factor={scale}',
                    f'--screenshot={png}', poster.as_uri()], check=True, capture_output=True)
    with Image.open(png) as im:
        im.convert('RGB').save(poster.with_suffix('.pdf'), resolution=im.width / (BOARD_W / 96), quality=95)


def pull(host: str, container: str, dest: Path) -> tuple[Path, Path]:
    """Copy what the posters read out of the app's container on `host`: every year's
    activities and streams (the every-year poster draws them all), a consistent copy of the
    calendar database (the app may be writing to it) and the coverage cities' streets.
    Returns (data dir, coverage maps)."""
    backup = ("import sqlite3; s = sqlite3.connect('/app/.strava/calendar.db'); "
              "d = sqlite3.connect('/tmp/poster_calendar.db'); s.backup(d); d.close()")
    # City names have spaces, so the file list goes to tar one per line.
    files = ('{ find .strava/activities -name "*.parquet"; find .strava/streams -name "*.pkl" ! -name summaries.pkl; '
             'find zone2_workdir/osm_maps -name "*_boundary.parquet" -o -name "*_edges.parquet" '
             '! -name "*_covered_edges.parquet"; }')
    remote = (f'docker exec {container} python -c "{backup}" && '
              f"docker exec {container} sh -c 'cd /app && {files} | tar -cf - -T - -C /tmp poster_calendar.db' && "
              f'docker exec {container} rm /tmp/poster_calendar.db')
    got = subprocess.run(['ssh', '-o', 'BatchMode=yes', host, remote], capture_output=True)
    if got.returncode != 0:
        sys.exit(f'Pulling the data from {host} failed:\n{got.stderr.decode(errors="replace")}')
    subprocess.run(['tar', '-xf', '-', '-C', str(dest)], input=got.stdout, check=True)
    (dest / 'poster_calendar.db').replace(dest / '.strava' / 'calendar.db')
    return dest / '.strava', dest / 'zone2_workdir' / 'osm_maps'


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--year', type=int, default=dt.date.today().year)
    parser.add_argument('--ssh', metavar='HOST', help="read the data from the app's container on HOST")
    parser.add_argument('--container', default='zone2-app-1', help="the app's container on the --ssh host")
    parser.add_argument('--data-dir', type=Path, default=settings.data_dir, help='without --ssh: the data to read')
    parser.add_argument('--workdir', type=Path, default=settings.workdir,
                        help='gets the posters; without --ssh, its osm_maps/ has the coverage streets')
    parser.add_argument('--out', type=Path, help='default: WORKDIR/year_in_sport/YEAR')
    parser.add_argument('--chrome', help='path to Chrome or Chromium; found on its own when left out')
    parser.add_argument('--scale', type=float, default=3,
                        help='pixels per board pixel: 3 makes 5670 x 7938, about 290 dpi at 50 x 70 cm')
    args = parser.parse_args()

    chrome = find_chrome(args.chrome)
    if chrome is None:
        sys.exit('Chrome or Chromium not found: pass --chrome')
    out = args.out or args.workdir / 'year_in_sport' / str(args.year)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as pulled:
        data_dir, maps = args.data_dir, args.workdir / 'osm_maps'
        if args.ssh:
            data_dir, maps = pull(args.ssh, args.container, Path(pulled))
        data = DataDir(data_dir)
        try:
            years = load_years(args.year, StravaActivitiesCache(data.activities, data.streams, data.metadata),
                               data.calendar_db, dt.date.today())
            posters = {design: build_poster(design, years, maps, args.workdir / 'year_poster') for design in Design}
        except ServiceError as e:
            sys.exit(e.message)
    y = years[-1]
    print(f'{len(y.acts)} activities through {y.end:%-d %b %Y}' + ('' if y.complete else ' (year not over)'))
    for design, text in posters.items():
        path = out / f'{design}.svg'
        path.write_text(text)
        render(chrome, path, args.scale)
        print(path.with_suffix('.png'), path.with_suffix('.pdf'), sep='\n')


if __name__ == '__main__':
    main()
