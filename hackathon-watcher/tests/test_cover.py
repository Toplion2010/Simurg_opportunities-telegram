from __future__ import annotations

import io
from datetime import date

import pytest
from PIL import Image

from pipeline import cover
from pipeline.branding import HEIGHT, WIDTH
from sources.base import Hackathon


def _h(**overrides) -> Hackathon:
    defaults = dict(
        source="devpost", source_id="1", title="Nebius AI Builder Hackathon",
        url="https://x.test", starts_at=None, ends_at=None, is_online=True,
        prize_text="$50,000", location="Online", organizer="nebius",
        image_url="https://img.test/a.png",
    )
    defaults.update(overrides)
    return Hackathon(**defaults)


def _size(jpeg: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(jpeg)) as img:
        return img.size


@pytest.mark.parametrize("w, h", [(1600, 900), (1200, 628), (1000, 1000), (1080, 1350)])
def test_big_enough_art_is_accepted(w, h):
    assert cover.art_rejection(w, h) is None


@pytest.mark.parametrize("w, h, why", [
    (300, 300, "too small"),          # Devpost's listing thumbnail
    (500, 260, "too small"),
    (2000, 400, "logo"),              # 5:1 wordmark
])
def test_small_or_logo_shaped_art_is_rejected(w, h, why):
    reason = cover.art_rejection(w, h)
    assert reason and why in reason


def test_wide_art_that_would_be_stretched_is_rejected():
    # 700x300 fills the card only by enlarging its 573 px-wide crop 2.1x.
    assert "enlarged" in cover.art_rejection(700, 300)


def test_cover_a_used_for_good_art(monkeypatch):
    monkeypatch.setattr(cover, "_fetch_image", lambda url: Image.new("RGB", (1600, 900), "red"))
    jpeg, kind = cover.build_cover(_h(), date(2026, 12, 19))
    assert kind == "A"
    assert _size(jpeg) == (WIDTH, HEIGHT)


def test_portrait_art_is_shown_whole_not_cropped(monkeypatch):
    poster = Image.new("RGB", (1080, 1350), (250, 250, 250))
    composed = cover.compose_event_art(poster)
    assert composed.size == (WIDTH, HEIGHT)
    # The poster sits centred at full card height; the sides are backdrop.
    assert composed.getpixel((WIDTH // 2, HEIGHT // 2))[0] > 240
    assert composed.getpixel((10, HEIGHT // 2))[0] < 200


@pytest.mark.parametrize("fetched", [None, Image.new("RGB", (300, 300), "red")])
def test_cover_c_when_no_usable_art(monkeypatch, fetched):
    monkeypatch.setattr(cover, "_fetch_image", lambda url: fetched)
    jpeg, kind = cover.build_cover(_h(), date(2026, 12, 19))
    assert kind == "C"
    assert _size(jpeg) == (WIDTH, HEIGHT)


def test_cover_c_without_image_url_makes_no_request(monkeypatch):
    monkeypatch.setattr(cover, "_fetch_image", lambda url: pytest.fail("fetched"))
    _, kind = cover.build_cover(_h(image_url=None))
    assert kind == "C"


def test_kicker_names_kind_and_mode():
    assert cover.format_kicker(_h()) == "HACKATHON · ONLINE"
    assert cover.format_kicker(_h(is_online=False)) == "HACKATHON · IN-PERSON"
    assert cover.format_kicker(_h(is_online=None, kind="Competition")) == "COMPETITION"


def test_organizer_name_drops_the_sub_unit():
    assert cover._organizer_name("University of Delaware · Horn Entrepreneurship") == (
        "University of Delaware"
    )


@pytest.mark.parametrize("prize, bare", [
    ("$50,000", True),
    ("₹40,00,000 (~$48,000)", True),
    ("$20,000 + Internship at Acme", False),
    ("Internship at Acme", False),
])
def test_prize_pool_label_only_for_a_single_amount(prize, bare):
    assert cover._is_bare_amount(prize) is bare
