"""The coach's reviews after a sync and what its tools show around them: which sessions and races
get a review, a review that waits for the athlete's pending writes or that the chat already gave, the
rep numbers of a session with laps, and last night's HRV against its band. Against a throwaway
calendar database; no model runs, and every activity and message is made up."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic_ai import ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart

import backend.db as calendar_db
from backend.agent import chat, conversations, message_store, reviews
from backend.agent.reviews import ReviewStatus
from backend.agent.tools import _effort, _hr_recovery
from backend.services import coach_log
from backend.services.briefing import _hrv

ACTIVITY = 42
SESSION = {"id": 7, "title": "Intervals", "date": "2027-03-02", "sport_type": "Run", "plan_id": 1,
           "plan_name": "Spring 10K"}
QUEUED_AT = "2027-03-02 18:00:00"


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "calendar.db"
    monkeypatch.setattr(calendar_db, "DB_PATH", path)
    asyncio.run(calendar_db.init_db())
    return path


async def _execute(sql: str, params: tuple) -> None:
    async with calendar_db.connect_db() as db:
        await db.execute(sql, params)
        await db.commit()


def _log_review(created_at: str) -> None:
    asyncio.run(_execute(
        "INSERT INTO coach_log (date, kind, title, activity_id, created_at) VALUES ('2027-03-02', 'review', 'Done', ?, ?)",
        (ACTIVITY, created_at),
    ))


def _review() -> ReviewStatus:
    # z2 is only read once the review runs, which these cases never reach
    return asyncio.run(chat.review(None, ACTIVITY, QUEUED_AT, session=SESSION))  # type: ignore[arg-type]


def test_only_sessions_the_coach_can_judge_get_a_review():
    assert reviews._worth_reviewing({**SESSION, "plan_id": None})
    assert reviews._worth_reviewing({**SESSION, "sport_type": "WeightTraining"})
    assert not reviews._worth_reviewing({**SESSION, "sport_type": "WeightTraining", "plan_id": None})
    assert not reviews._worth_reviewing(None)
    assert reviews._worth_reviewing(None, {"id": 3, "name": "Harbour 10K"})


def test_a_race_without_a_planned_session_is_found_with_the_plan_it_ends(db_path: Path):
    asyncio.run(_execute("INSERT INTO race_events (id, name, date, sport_type, distance_km) "
                         "VALUES (3, 'Harbour 10K', '2027-03-07', 'Run', 10)", ()))
    asyncio.run(_execute("INSERT INTO training_plans (id, name, race_event_id, start_date, end_date) "
                         "VALUES (1, 'Spring 10K', 3, '2027-01-25', '2027-03-07')", ()))
    activities = {ACTIVITY: {"id": ACTIVITY, "sport_type": "Run", "start_date_local": "2027-03-07 10:00:00"},
                  43: {"id": 43, "sport_type": "Run", "start_date_local": "2027-03-07 09:40:00"}}
    z2 = SimpleNamespace(strava_analytics=SimpleNamespace(race_activity_ids=frozenset({ACTIVITY})),
                         strava_activities_cache=SimpleNamespace(get_activity_by_id=activities.get))

    async def race(activity_id: int) -> dict | None:
        async with calendar_db.connect_db() as db:
            return await reviews._race(z2, db, activity_id)  # type: ignore[arg-type]
    found = asyncio.run(race(ACTIVITY))
    assert (found["id"], found["plan_id"], found["plan_name"]) == (3, 1, "Spring 10K")
    # The warm-up that morning isn't the race
    assert asyncio.run(race(43)) is None


def test_a_review_waits_while_the_athlete_has_writes_to_answer(db_path: Path):
    at = datetime.now(timezone.utc)
    waiting = [ModelRequest(parts=[UserPromptPart("I finished it", timestamp=at)], timestamp=at),
               ModelResponse(parts=[ToolCallPart("record_checkpoint", {"checkpoint_id": 2}, tool_call_id="w1")],
                             timestamp=at + timedelta(seconds=2))]

    async def store() -> None:
        async with calendar_db.connect_db() as db:
            await message_store.replace_from(db, message_store.MAIN, None, [conversations.encode(m) for m in waiting])
    asyncio.run(store())

    assert _review() == ReviewStatus.QUEUED


def test_an_activity_the_chat_reviewed_after_it_was_queued_isnt_reviewed_again(db_path: Path):
    _log_review("2027-03-02 18:00:20")
    assert _review() == ReviewStatus.SKIPPED


def test_a_review_asked_for_again_runs_despite_an_older_one(db_path: Path):
    _log_review("2027-03-02 17:00:00")

    async def reviewed() -> bool:
        async with calendar_db.connect_db() as db:
            return await coach_log.reviewed_since(db, ACTIVITY, QUEUED_AT)
    assert not asyncio.run(reviewed())


def test_a_turn_that_stops_for_a_yes_without_a_word_shows_the_review_it_logged():
    at = datetime.now(timezone.utc)
    asked = ModelRequest(parts=[UserPromptPart("I finished it", timestamp=at)], timestamp=at)
    stopped = ModelResponse(parts=[
        ToolCallPart("log_entry", {"title": "3×3 km: passed", "body": "On target"}, tool_call_id="l1"),
        ToolCallPart("record_checkpoint", {"checkpoint_id": 2}, tool_call_id="w1"),
    ], timestamp=at)
    logged = ModelRequest(parts=[ToolReturnPart("log_entry", "Logged (1).", tool_call_id="l1")], timestamp=at)
    assert chat.transcript([asked, stopped, logged], set())[-1] == {"role": "agent", "text": "**3×3 km: passed**\n\nOn target"}
    # Once the yes brings its words, they stand alone
    said = ModelResponse(parts=[TextPart("Checkpoint passed.")], timestamp=at)
    assert [m["text"] for m in chat.transcript([asked, stopped, logged, said], set()) if m["role"] == "agent"] == [
        "Checkpoint passed."]


MEASURED = {"status": "measured", "drop_30_mean": 12.0, "drop_60_mean": 24.0, "reps": [
    {"start_km": 2.05, "end_km": 4.06, "duration_s": 480, "speed_ms": 4.17, "peak_hr": 182, "drop_30": 15,
     "drop_60": 29, "recovery_s": 114, "jogged": True},
]}


def test_with_laps_a_reps_numbers_come_from_its_laps_only():
    assert _hr_recovery(MEASURED, laps=True)["reps"] == [
        {"drop_30": 15, "drop_60": 29, "recovery": "1:54", "jogged": True}]
    alone = _hr_recovery(MEASURED, laps=False)["reps"][0]
    assert (alone["time"], alone["pace"], alone["peak_hr"]) == ("8:00", "4:00 /km", 182)


def test_a_best_effort_says_since_when_it_is_the_fastest():
    beaten = {"distance_m": 10000, "label": "10K", "time_s": 2400.0, "last_faster": {
        "distance_m": 10000, "label": "10K", "time_s": 2350.0, "activity_id": 2, "activity_name": "Old 10K",
        "date": "2021-03-01 09:00:00+00:00"}}
    assert _effort(beaten) == {"distance": "10K", "time": "40:00",
                               "last_faster": {"date": "2021-03-01", "time": "39:10", "activity": "Old 10K"}}
    assert _effort({**beaten, "last_faster": None}) == {"distance": "10K", "time": "40:00", "record": True}


@pytest.mark.parametrize(("last_night", "verdict"), [(41, "below"), (44, "within"), (54, "above")])
def test_last_nights_hrv_is_read_against_its_band_not_the_weekly_status(last_night: int, verdict: str):
    hrv = _hrv({"lastNightAvg": last_night, "weeklyAvg": 44, "status": "BALANCED",
                "baseline": {"balancedLow": 43, "balancedUpper": 53, "lowUpper": 41}})
    assert hrv["band"] == [43, 53] and hrv["last_night_vs_band"] == verdict
    assert "band" not in _hrv({"lastNightAvg": 45})
