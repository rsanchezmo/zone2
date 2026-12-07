import asyncio
from io import BytesIO

import matplotlib.pyplot as plt
import aiosqlite
from fastapi import APIRouter, Depends, Query, HTTPException, Response

from backend.db import get_db
from backend.dependencies import get_z2
from backend.services.export_cache import export_cache as _cache
from backend.services.stats_cache import get_previous_weekly_report_cached, get_weekly_report_cached
from backend.services.year_poster import Design, year_poster
from backend.services.zones import resolve_hr_zones
from zone2.core import Zone2
from zone2.visualizer import StravaVisualizer

router = APIRouter()


def _clamp_dpi(dpi: int) -> int:
    return max(72, min(600, dpi))


def _png_response(buf):
    if buf is None:
        # Visualizers return None when the filter produces no activities
        # (e.g. a location/sport/year combination with zero matches). Surface
        # that as a 422 so the UI can render a useful message rather than a
        # generic 500.
        raise HTTPException(
            status_code=422,
            detail="No activities matched the selected filters — try a broader location, sport, or year.",
        )
    # One body: a StreamingResponse over the buffer would send it line by line,
    # thousands of chunks for a PNG (seconds for a multi-MB export on the Pi).
    return Response(buf.getvalue(), media_type="image/png",
                    headers={"Content-Disposition": "inline; filename=export.png"})


def _safe_export(fn):
    """Wrap a matplotlib export call to catch errors gracefully.

    On exception between plt.figure/subplots and _finalize_figure, the figure
    is never closed by the plot function — `plt.close("all")` inside the
    lock reclaims any leaked figures. Safe because _mpl_lock serializes all
    matplotlib work.
    """
    with StravaVisualizer._mpl_lock:
        try:
            return fn()
        except HTTPException:
            plt.close("all")
            raise
        except Exception as e:
            plt.close("all")
            raise HTTPException(status_code=422, detail=f"Export failed: {e}")


@router.get("/weekly-report")
async def export_weekly_report(
    week_start: str | None = None,
    neon_color: str = "#fc0101",
    dpi: int = 300,
    z2: Zone2 = Depends(get_z2),
    db: aiosqlite.Connection = Depends(get_db),
):
    dpi = _clamp_dpi(dpi)
    resolved = await resolve_hr_zones(z2, db)
    hr_zones = resolved["zones"]
    params = {
        "week_start": week_start,
        "neon_color": neon_color,
        "dpi": dpi,
        "cache_version": z2.strava_activities_cache.cache_version,
        "hr_zones": hr_zones,
    }
    cached = _cache.get("weekly-report", params)
    if cached:
        return _png_response(cached)

    def render():
        # The stats cache's reports: the same analytics call as /api/stats/weekly-report,
        # so an export after the UI loaded that week computes nothing again.
        report = get_weekly_report_cached(z2, week_start, hr_zones=hr_zones)
        prev_report = get_previous_weekly_report_cached(z2, report, hr_zones)

        return _safe_export(lambda: z2.strava_visualizer.plot_weekly_report(
            weekly_report=report, neon_color=neon_color,
            last_week_report=prev_report, return_buffer=True, dpi=dpi,
        ))

    buf = await asyncio.to_thread(render)
    _cache.put("weekly-report", params, buf)
    return _png_response(buf)


@router.get("/year-in-sport")
def export_year_in_sport(
    year: int | None = None,
    main_sport: str = Query(default="Run"),
    variant: str = Query(default="main"),
    neon_color: str = "#fc0101",
    dpi: int = 300,
    z2: Zone2 = Depends(get_z2),
):
    year = year or z2.clock.today().year
    dpi = _clamp_dpi(dpi)
    params = {
        "year": year,
        "main_sport": main_sport,
        "variant": variant,
        "neon_color": neon_color,
        "dpi": dpi,
        "cache_version": z2.strava_activities_cache.cache_version,
    }
    cached = _cache.get("year-in-sport", params)
    if cached:
        return _png_response(cached)

    main = z2.strava_analytics.get_year_in_sport(year, main_sport)
    all_sports = z2.strava_analytics.get_all_year_in_sport(year)
    year_in_sport = {main_sport: main, 'all': all_sports}

    if variant == "totals":
        buf = _safe_export(lambda: z2.strava_visualizer.plot_year_in_sport_totals(
            year=year, year_in_sport=year_in_sport, neon_color=neon_color,
            return_buffer=True, dpi=dpi,
        ))
    else:
        buf = _safe_export(lambda: z2.strava_visualizer.plot_year_in_sport_main(
            year=year, year_in_sport=year_in_sport, main_sport=main_sport,
            neon_color=neon_color, return_buffer=True, dpi=dpi,
        ))
    _cache.put("year-in-sport", params, buf)
    return _png_response(buf)


@router.get("/year-poster")
async def export_year_poster(design: Design, year: int | None = None, z2: Zone2 = Depends(get_z2)):
    """The year's 50 x 70 cm poster as one self-contained SVG: the browser draws it to PNG or PDF."""
    year = year or z2.clock.today().year
    params = {"year": year, "design": design.value, "cache_version": z2.strava_activities_cache.cache_version}
    cached = _cache.get("year-poster", params)
    if cached is None:
        cached = BytesIO((await asyncio.to_thread(year_poster, z2, year, design)).encode())
        _cache.put("year-poster", params, cached)
    return Response(cached.getvalue(), media_type="image/svg+xml")


@router.get("/activity/{activity_id}")
def export_activity(
    activity_id: int,
    neon_color: str = "#fc0101",
    title: str | None = None,
    dpi: int = 300,
    z2: Zone2 = Depends(get_z2),
):
    dpi = _clamp_dpi(dpi)
    params = {
        "activity_id": activity_id,
        "neon_color": neon_color,
        "title": title,
        "dpi": dpi,
        "cache_version": z2.strava_activities_cache.cache_version,
    }
    cached = _cache.get("activity", params)
    if cached:
        return _png_response(cached)

    buf = _safe_export(lambda: z2.strava_visualizer.plot_activity(
        activity_id=activity_id, strava_endpoint=z2.strava_endpoint,
        neon_color=neon_color, title=title, return_buffer=True, dpi=dpi,
    ))
    _cache.put("activity", params, buf)
    return _png_response(buf)


@router.get("/thunderstorm-heatmap")
def export_thunderstorm_heatmap(
    location: str | None = None,
    sport_types: str | None = None,
    year: int | None = None,
    radius_km: float = 20.0,
    neon_color: str = "#fc0101",
    show_title: bool = True,
    dpi: int = 300,
    z2: Zone2 = Depends(get_z2),
):
    dpi = _clamp_dpi(dpi)
    params = {"location": location, "sport_types": sport_types, "year": year,
              "radius_km": radius_km, "neon_color": neon_color, "show_title": show_title, "dpi": dpi,
              "cache_version": z2.strava_activities_cache.cache_version}
    cached = _cache.get("thunderstorm-heatmap", params)
    if cached:
        return _png_response(cached)

    sports = [s.strip() for s in sport_types.split(",")] if sport_types else None
    buf = _safe_export(lambda: z2.strava_visualizer.thunderstorm_heatmap(
        location=location, sport_types=sports, radius_km=radius_km, year=year,
        neon_color=neon_color, show_title=show_title, return_buffer=True, dpi=dpi,
    ))
    _cache.put("thunderstorm-heatmap", params, buf)
    return _png_response(buf)

