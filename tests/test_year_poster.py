"""The year poster export on the synthetic store's fixed 2024: four runs and a ride, each with a
route, all in one place."""
import xml.etree.ElementTree as ET

import pytest

from backend.services import year_poster
from backend.services.year_poster import Design, grid_layout, panel_grid


@pytest.fixture
def poster_app(offline_app, monkeypatch):
    # The fonts come from Google Fonts, and the tests never reach the network
    monkeypatch.setattr(year_poster, "embedded_fonts", lambda cache: "")
    return offline_app


@pytest.mark.parametrize("design", list(Design))
def test_each_design_is_one_self_contained_svg(poster_app, design):
    response = poster_app.client.get("/api/exports/year-poster", params={"year": 2024, "design": design.value})
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/svg+xml"
    root = ET.fromstring(response.text)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert "A year in sport" in response.text
    sources = [el.get("src") for el in root.iter("{http://www.w3.org/1999/xhtml}img")]
    assert sources and all(src.startswith("data:image/svg+xml;base64,") for src in sources)


def test_the_night_map_shows_the_years_numbers_and_races(poster_app):
    race = {"name": "Synthetic Half 2024 - Nowhere", "date": "2024-06-10", "sport_type": "Run", "distance_km": 21.1}
    assert poster_app.client.post("/api/races/", json=race).status_code == 201
    text = poster_app.client.get("/api/exports/year-poster", params={"year": 2024, "design": "night"}).text
    # 10 + 5 + 21.1 + 40 + 8 km
    assert ">84<" in text and ">5<" in text
    # The calendar's name without its year or place, and the activity's elapsed time
    assert ">Synthetic Half<" in text and ">1:51:00<" in text


def test_a_year_without_activities_has_no_poster(poster_app):
    response = poster_app.client.get("/api/exports/year-poster", params={"year": 2019, "design": "night"})
    assert response.status_code == 404
    assert response.json()["detail"] == "No activities in 2019"


@pytest.mark.parametrize("n", [1, 5, 30, 92, 200, 500])
def test_the_traces_grid_holds_every_trace(n):
    layout = grid_layout(n)
    assert layout.cells >= n
    assert layout.hole_w * layout.cell_w >= year_poster.TITLE_W


def test_a_full_year_of_traces_fills_its_rows_with_two_columns_either_side():
    layout = grid_layout(92)
    assert layout.cells - 92 < layout.cols
    assert (layout.cols - layout.hole_w) // 2 >= 2


@pytest.mark.parametrize("n", [30, 92, 213])
def test_a_panel_of_the_every_year_poster_holds_a_years_traces(n):
    layout = grid_layout(n, 534, 786)
    assert layout.cells >= n
    assert layout.hole_w * layout.cell_w >= year_poster.TITLE_W * 534 / year_poster.CONTENT_W


@pytest.mark.parametrize(("years", "grid"), [(1, (1, 1)), (4, (2, 2)), (9, (3, 3)), (10, (3, 4))])
def test_the_every_year_poster_lays_its_years_out_like_small_posters(years, grid):
    assert panel_grid(years) == grid
