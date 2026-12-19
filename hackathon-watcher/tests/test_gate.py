from __future__ import annotations

import pytest

from pipeline.gate import check
from sources.base import Hackathon


def _h(prize_text=None, prize_breakdown=None, organizer=None) -> Hackathon:
    return Hackathon(
        source="devpost", source_id="1", title="Some Hack", url="https://x.test",
        starts_at=None, ends_at=None, is_online=True, prize_text=prize_text,
        location="Online", organizer=organizer, prize_breakdown=prize_breakdown or [],
    )


@pytest.mark.parametrize("prize_text, breakdown", [
    ("$50,000", []),
    ("₹40,00,000", []),
    (None, ["1st Prize: $500 of USDT"]),
    ("$0", ["Grand Prize: Paid internship at Acme"]),
    (None, ["Winner: Flights and hotel to the finals in Berlin"]),
    (None, ["Top team: $1,000 in AWS credits"]),
    (None, ["Best hack: MacBook Pro"]),
])
def test_passes_with_cash_or_real_value(prize_text, breakdown):
    passed, reason = check(_h(prize_text, breakdown))
    assert passed, reason


@pytest.mark.parametrize("prize_text, breakdown", [
    (None, []),                                         # nothing stated
    ("$0", []),                                         # Devpost's "no cash" marker
    (None, ["Certificate of participation"]),           # certificate only
    (None, ["Swag, stickers and networking"]),
    (None, ["Winners: $200 in cloud credits"]),         # credits under $500
    (None, ["Cloud credits for every team"]),           # credits, value unstated
])
def test_fails_without_prize_or_value(prize_text, breakdown):
    passed, reason = check(_h(prize_text, breakdown))
    assert not passed
    assert reason


def test_famous_organizer_alone_is_not_enough():
    passed, reason = check(_h(organizer="Google"))
    assert not passed
    assert reason == "no prize information"


def test_reason_names_the_prize_that_passed():
    _, reason = check(_h("$50,000"))
    assert reason == "cash prize: $50,000"
