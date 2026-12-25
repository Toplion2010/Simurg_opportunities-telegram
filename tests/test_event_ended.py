"""Posts about an event that is already over are not published."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from src.publisher.deadlines import event_has_ended
from src.publisher.scheduler import partition_by_deadline

COLLECTED = date(2026, 12, 14)
TODAY = date(2026, 12, 21)


@pytest.mark.parametrize("duration", [
    "2 days (19–20 Dec 2026)",
    "19-20 December",
    "Dec 19-20, 2026",
    "December 19 to 20, 2026",
    "29 November – 3 December 2026",
    "November 29 – December 3, 2026",
    "1 day (20 December 2026)",
    "3 weeks (1–20 December 2026)",
    "2026-12-20",
    "2 days (Dec 19\u201120, 2026)",
    "19 Dec 2024, 16:00",
])
def test_finished_events(duration):
    assert event_has_ended(duration, None, COLLECTED, TODAY) is True


@pytest.mark.parametrize("duration", [
    None,
    "",
    "3 months",
    "Summer 2025",
    "20–21 December 2026",
    "19 December 2026 – 3 January 2027",
    "Dec 19 – 5 January",
    "3 months from 1 October 2026",
    "Starts 1 October 2026",
    "12 weeks, 1 October 2026",
    "10 days, 19 December 2026",
    "Ongoing since 1 October 2026",
    "05/06/2026",
    "23 November – December 2026",
    "28 December 2024, 09:00",
])
def test_running_upcoming_or_unclear_events_stay(duration):
    assert event_has_ended(duration, None, COLLECTED, TODAY) is False


def test_open_deadline_wins_over_an_old_event_date():
    assert event_has_ended("19–20 Dec 2026", "15 January 2027", COLLECTED, TODAY) is False
    assert event_has_ended("19–20 Dec 2026", "28 December", COLLECTED, TODAY) is False
    assert event_has_ended("19–20 Dec 2026", "Rolling", COLLECTED, TODAY) is True


def test_finished_event_is_dropped_right_before_publishing():
    row = dict(deadline=None, created_at=datetime(2026, 12, 14))
    over = SimpleNamespace(duration="2 days (19–20 Dec 2026)", **row)
    open_ = SimpleNamespace(duration="2 days (26–27 Dec 2026)", **row)
    assert partition_by_deadline([over, open_], TODAY) == ([open_], [over])
