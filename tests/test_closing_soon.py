"""The "⏰ Closing Soon" queue: what gets in, no repeats, and its extra posts."""
import asyncio
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from src.bot.callbacks.data import QueuePage
from src.bot.keyboards.main_menu import main_menu_keyboard
from src.bot.routers.queue import closing_line
from src.core.enums import Audience, OpportunityStatus
from src.db.repositories.opportunity import OpportunityRepository, PendingByDate, _same_post_keys
from src.publisher.deadlines import closes_in_days
from src.publisher.scheduler import apply_daily_cap
from src.routines.daily_digest import announce_closing_soon, urgent_to_skip

COLLECTED = date(2026, 12, 14)
TODAY = date(2026, 12, 25)


@pytest.mark.parametrize("deadline,duration,expected", [
    ("25 December 2026", None, (0, "deadline")),
    ("26 December", None, (1, "deadline")),
    ("2026-12-27", None, (2, "deadline")),
    ("28 Dec 2026", None, (3, "deadline")),
    ("1 January", None, (7, "deadline")),
    ("26 December 2026 (early) / January 11, 2027", None, (1, "deadline")),
    ("20 December 2026, 27 December 2026", None, (2, "deadline")),
    ("26 December 2026 – 10 January 2027", None, (1, "deadline")),
    ("17 November – 26 December 2026", None, (1, "deadline")),
    ("26 December 2026", "20 January 2027", (1, "deadline")),
    (None, "1 day (26 December 2026)", (1, "event")),
    (None, "26–27 Dec 2026", (1, "event")),
    (None, "Dec 26-27, 2026", (1, "event")),
    (None, "26 December – 3 January 2027", (1, "event")),
    (None, "December 26 – January 3, 2027", (1, "event")),
    (None, "10:00–17:30 on 26 Dec 2024", (1, "event")),
    ("No deadline", "26 December", (1, "event")),
])
def test_days_left(deadline, duration, expected):
    assert closes_in_days(deadline, duration, COLLECTED, TODAY) == expected


@pytest.mark.parametrize("deadline,duration", [
    (None, None),
    ("TBA", None),
    ("24 December 2026", None),
    ("24 December 2026", "26 December 2026"),
    ("Rolling", "26 December 2026"),
    ("26/12/2026 or 05/06/2026", None),
    (None, "3 months"),
    (None, "24–26 December 2026"),
    (None, "Ongoing, next session 26 December"),
])
def test_over_open_ended_or_unclear_is_never_urgent(deadline, duration):
    assert closes_in_days(deadline, duration, COLLECTED, TODAY) is None


def test_card_line():
    def line(deadline, duration=None):
        opp = SimpleNamespace(
            deadline=deadline, duration=duration, created_at=datetime(2026, 12, 14)
        )
        return closing_line(opp, TODAY)

    assert line("25 December") == "⏰ <b>Closes today</b>"
    assert line("26 December") == "⏰ <b>1 day left</b>"
    assert line("27 December") == "⏰ <b>2 days left</b>"
    assert line(None, "26 December") == "⏰ <b>Event tomorrow</b>"


def test_menu_has_the_button():
    labels = {b.text for row in main_menu_keyboard().keyboard for b in row}
    assert "⏰ Closing Soon" in labels


def _post(name, deadline=None):
    return SimpleNamespace(
        name=name, deadline=deadline, duration=None, created_at=datetime(2026, 12, 14)
    )


@pytest.mark.parametrize("due,done,expected", [
    ((3, 9), (0, 0), (3, 4)),  # 2 extra places, the third takes a normal one
    ((2, 9), (0, 0), (2, 5)),
    ((9, 0), (0, 0), (7, 0)),
    ((0, 9), (0, 0), (0, 5)),  # normal posts never use the extra places
    ((3, 3), (0, 5), (2, 0)),
    ((3, 3), (2, 5), (0, 0)),
    ((1, 3), (4, 0), (1, 2)),
])
def test_daily_cap(due, done, expected):
    def rows(urgent, normal):
        return [_post("n", "1 March 2027")] * normal + [_post("u", "26 December 2026")] * urgent

    kept = apply_daily_cap(rows(*due), rows(*done), 5, 2, 2, TODAY)
    names = [o.name for o in kept]
    assert names == ["u"] * expected[0] + ["n"] * expected[1]


def test_generic_links_do_not_make_posts_the_same():
    a = _same_post_keys("Hackathon A", "https://t.me/channel")
    assert not a & _same_post_keys("Hackathon B", "https://t.me/channel")
    assert not _same_post_keys("A", "https://x.kz/") & _same_post_keys("B", "https://x.kz/")
    assert _same_post_keys("A", "https://x.kz/apply") & _same_post_keys("B", "https://x.kz/apply")
    assert _same_post_keys("Big  Contest!", None) & _same_post_keys("big contest", None)


def test_digest_skips_urgent_unless_strong_enough_to_auto_post():
    by_date = PendingByDate([1, 2], [3], [4], {1: 50, 2: 80})
    assert urgent_to_skip(by_date, 75) == [3, 1]


class FakeBot:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def send_message(self, chat_id, text, reply_markup=None):
        if self.fail:
            raise RuntimeError("blocked")
        self.sent.append((text, reply_markup))


def test_daily_message():
    bot = FakeBot()
    asyncio.run(announce_closing_soon(bot, [1], 0, 2))
    assert bot.sent == []
    asyncio.run(announce_closing_soon(bot, [1], 4, 2))
    (text, kb), = bot.sent
    assert text == "⏰ 4 opportunities close within 2 days"
    assert QueuePage.unpack(kb.inline_keyboard[0][0].callback_data).source == "urgent"
    asyncio.run(announce_closing_soon(FakeBot(fail=True), [1], 4, 2))


def test_each_item_is_in_one_queue():
    pytest.importorskip("aiosqlite")
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import src.db.models.raw_message  # noqa: F401
    import src.db.models.source_channel  # noqa: F401
    import src.db.models.tag  # noqa: F401
    from src.db.base import Base
    from src.db.models.opportunity import Opportunity

    async def scenario():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            def add(title, deadline, score, status=OpportunityStatus.pending, **kw):
                session.add(Opportunity(
                    title=title, deadline=deadline, relevance=score, status=status,
                    audience=Audience.both, created_at=datetime(2026, 12, 14), **kw,
                ))
            add("two days", "27 December 2026", 90)
            add("today weak-ish", "25 December 2026", 41)
            add("today better", "25 December 2026", 60)
            add("Today Better!", "25 December 2026", 45)
            add("already posted", "26 December 2026", 70)
            add("Already posted", None, 70, OpportunityStatus.published,
                published_at=datetime(2026, 12, 20))
            add("event tomorrow", None, 50, duration="26 December 2026")
            add("under 40", "26 December 2026", 35)
            add("later", "1 March 2027", 55)
            add("expired", "20 December 2026", 80)
            add("undated", None, 45)
            await session.commit()

            repo = OpportunityRepository(session)
            by_date = await repo.split_pending_by_date(TODAY, 2, 40)
            urgent = [o.title for o in await repo.get_by_ids(by_date.urgent)]
            normal = [
                o.title
                for o in await repo.get_pending(
                    page_size=50, min_score=30, exclude_ids=by_date.all_ids
                )
            ]
            count = await repo.count_pending(min_score=30, exclude_ids=by_date.all_ids)
            digest = await repo.get_digest_candidates(
                40, 5, exclude_ids=urgent_to_skip(by_date, 75) + by_date.expired
            )
        await engine.dispose()
        return urgent, normal, count, [o.title for o in digest]

    urgent, normal, count, digest = asyncio.run(scenario())
    assert urgent == ["today better", "today weak-ish", "event tomorrow", "two days"]
    assert normal == ["later", "undated", "under 40"]
    assert count == 3
    assert digest == ["two days", "later", "undated"]
