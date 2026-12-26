"""Expired and very low-scoring items stay out of the admin queue."""
from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from src.db.models.opportunity import Opportunity
from src.db.repositories.opportunity import _apply_min_score
from src.publisher.deadlines import has_passed_since, parse_deadline

TODAY = date(2026, 12, 25)
AUGUST = date(2026, 8, 20)


def test_yearless_deadline_is_read_from_when_it_was_collected():
    assert has_passed_since("12 September", AUGUST, TODAY) is True


def test_yearless_deadline_early_next_year_is_still_open():
    assert has_passed_since("15 January", date(2026, 12, 20), TODAY) is False


def test_deadline_today_is_still_open():
    assert has_passed_since("25 December 2026", AUGUST, TODAY) is False


def test_unclear_deadlines_never_expire():
    for text in (None, "", "Rolling", "TBA", "05/06/2026", "Spring 2025"):
        assert has_passed_since(text, AUGUST, TODAY) is False


def test_date_someone_last_checked_is_not_a_deadline():
    text = "Dates not announced — last checked August 22, 2026"
    assert parse_deadline(text, TODAY) is None
    assert has_passed_since(text, AUGUST, TODAY) is False


def test_all_dates_must_have_passed():
    for text in (
        "19 Oct 2026, 1 Mar 2027",
        "10 December 2026 (master's) / 1 February 2027 (award)",
        "1 October 2026; final round March 2027",
        "1 October, 28 December",
        "Rolling, priority deadline 1 October 2026",
        "1 October 2026 or 05/06/2026",
    ):
        assert has_passed_since(text, AUGUST, TODAY) is False, text
    for text in ("17 November – 17 December 2026", "October 1, 2026 and October 9, 2026"):
        assert has_passed_since(text, AUGUST, TODAY) is True, text


def _sql(min_score):
    stmt = _apply_min_score(select(Opportunity.id), min_score)
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_min_score_keeps_unrated_items():
    assert "relevance IS NULL OR opportunities.relevance >= 30" in _sql(30)


def test_zero_min_score_shows_everything():
    assert "WHERE" not in _sql(0)
