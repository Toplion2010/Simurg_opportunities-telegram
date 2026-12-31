"""Date formats that used to read as "no date", which kept ended opportunities
in the queue. The motivating one: National Founder Cup 2026, deadline
"25.10.26", still offered for approval two months after it closed.
"""

import asyncio
from datetime import date, datetime

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import src.db.models  # noqa: F401
from src.core.enums import Audience, OpportunityStatus
from src.db.models.opportunity import Opportunity
from src.db.repositories.opportunity import OpportunityRepository
from src.publisher.deadlines import (
    closes_in_days,
    event_has_ended,
    has_passed_since,
    parse_deadline,
)

COLLECTED = date(2026, 12, 25)
TODAY = date(2026, 12, 31)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("25.10.26", date(2026, 10, 25)),
        ("до 25.10.26.", date(2026, 10, 25)),
        ("25/10/26", date(2026, 10, 25)),
        ("05.10.26", date(2026, 10, 5)),
        ("05.10.2026", date(2026, 10, 5)),
        ("10 августа 2026", date(2026, 8, 10)),
        ("10 мая 2026 г.", date(2026, 5, 10)),
        ("25 қазан 2026", date(2026, 10, 25)),
    ],
)
def test_reads_and_expires(text, expected):
    assert parse_deadline(text, TODAY) == expected
    assert has_passed_since(text, COLLECTED, TODAY) is True


@pytest.mark.parametrize(
    "text",
    [
        "31.12.26",  # today
        "15.01.27",
        "25.10.26, 1.03.27",  # a later round is still ahead
        "15 января 2027",
        "20 января",
        "05/10/26",  # day-first or month-first? still not guessed
        "18.30-20.00",
        "192.10.26.1",
        "5 марафонов",
    ],
)
def test_open_or_unclear_is_kept(text):
    assert has_passed_since(text, COLLECTED, TODAY) is False


def test_closing_soon_reads_them_too():
    assert closes_in_days("01.01.27", None, COLLECTED, TODAY) == (1, "deadline")


@pytest.mark.parametrize("duration", ["19.12.26", "19–20 декабря 2026", "1 день (20 декабря 2026)"])
def test_event_over(duration):
    assert event_has_ended(duration, None, date(2026, 12, 10), TODAY) is True


@pytest.mark.parametrize(
    "duration",
    ["с 01.10.2026", "3 месяца, 01.10.2026", "10 дней, 28 декабря 2026", "Старт 1 октября 2026"],
)
def test_start_date_is_not_an_end(duration):
    assert event_has_ended(duration, None, date(2026, 9, 10), TODAY) is False


def test_daily_cleanup_rejects_the_ended_one():
    pytest.importorskip("aiosqlite")

    async def go():
        engine = create_async_engine("sqlite+aiosqlite://")
        async with engine.begin() as conn:
            await conn.run_sync(Opportunity.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            for title, deadline in (("National Founder Cup 2026", "25.10.26"), ("Open", "25.01.27")):
                session.add(Opportunity(
                    title=title, deadline=deadline, audience=Audience.both, relevance=71,
                    status=OpportunityStatus.pending, created_at=datetime(2026, 12, 25),
                ))
            await session.commit()
            repo = OpportunityRepository(session)
            await repo.reject_pending(await repo.find_expired_pending(TODAY))
            await session.commit()
            left = [o.title for o in await repo.get_pending()]
        await engine.dispose()
        return left

    assert asyncio.run(go()) == ["Open"]
