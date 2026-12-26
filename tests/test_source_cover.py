"""Source covers for Simurg Opportunities posts (SIMURG_NEW_POSTS):
Telegram photo, else a link's preview image, else the phoenix."""
import asyncio
import io
from datetime import datetime, timedelta, timezone

import pytest

from src.core.enums import Audience, Category
from src.db.models.opportunity import Opportunity
from src.publisher import source_cover as sc
from src.publisher.sender import OpportunitySender
from tests.test_publish_branding import FakeBot
from tests.test_routing import SCHOOL, UNIVERSITY, make_settings

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402


def _jpeg(w, h, colour=(200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(out, format="JPEG")
    return out.getvalue()


def _size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as img:
        return img.size


def _opp(**kw) -> Opportunity:
    base = dict(
        id=3, title="Summer School", category=Category.Scholarship, audience=Audience.both,
        apply_link="https://example.org/apply", additional_links=[],
        source_url="https://t.me/some_channel/42", hooks=[],
    )
    base.update(kw)
    return Opportunity(**base)


# --- size check ----------------------------------------------------------------

def test_rejection_rules():
    assert sc.rejection(1280, 720) is None
    assert sc.rejection(800, 1200) is None          # portrait poster is fine
    assert "too small" in sc.rejection(320, 320)
    assert "logo or strip" in sc.rejection(1500, 300)
    assert "logo or strip" in sc.rejection(600, 1400)


def test_usable_keeps_good_photo_and_shrinks_huge_one():
    assert _size(sc.usable(_jpeg(1280, 720), "t")) == (1280, 720)
    assert max(_size(sc.usable(_jpeg(4000, 3000), "t"))) == sc.MAX_SIDE
    assert sc.usable(_jpeg(300, 300), "t") is None
    assert sc.usable(b"not an image", "t") is None
    assert sc.usable(None, "t") is None


# --- t.me links -------------------------------------------------------------------

def test_parse_tme_post():
    assert sc.parse_tme_post("https://t.me/some_channel/42") == ("some_channel", 42)
    assert sc.parse_tme_post("https://t.me/c/1234567/9") == (-1001234567, 9)
    assert sc.parse_tme_post("https://t.me/c/-1001234567/9") == (-1001234567, 9)
    assert sc.parse_tme_post("https://example.org/x/1") is None
    assert sc.parse_tme_post(None) is None


class Msg:
    def __init__(self, photo=False, text="", date=None):
        self.photo = photo
        self.message = text
        self.date = date or datetime(2026, 12, 1, tzinfo=timezone.utc)


class FakeClient:
    """Telethon stand-in: `messages` maps id -> Msg."""

    def __init__(self, messages, photo=b"", needs_dialogs=False):
        self.messages = messages
        self.photo = photo
        self.needs_dialogs = needs_dialogs
        self.dialogs_loaded = False

    async def get_entity(self, channel):
        if self.needs_dialogs and not self.dialogs_loaded:
            raise ValueError("Could not find the input entity")
        return channel

    async def get_dialogs(self, limit=None):
        self.dialogs_loaded = True

    async def get_messages(self, entity, ids):
        if isinstance(ids, list):
            return [self.messages.get(i) for i in ids]
        return self.messages.get(ids)

    async def download_media(self, message, file=bytes):
        return self.photo


def test_telegram_photo_from_the_post():
    client = FakeClient({42: Msg(photo=True)}, photo=b"PHOTO")
    assert asyncio.run(sc.telegram_photo("https://t.me/some_channel/42", [client])) == b"PHOTO"


def test_telegram_photo_loads_dialogs_for_bare_channel_id():
    client = FakeClient({9: Msg(photo=True)}, photo=b"PHOTO", needs_dialogs=True)
    assert asyncio.run(sc.telegram_photo("https://t.me/c/1234567/9", [client])) == b"PHOTO"
    assert client.dialogs_loaded


def test_telegram_photo_from_merged_split_post():
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    client = FakeClient({
        41: Msg(photo=True, text="Summer School 2027 is open", date=t0),
        42: Msg(text="Summer School 2027 is open for students aged 15-18. Apply by May.",
                date=t0 + timedelta(seconds=20)),
    }, photo=b"PHOTO")
    assert asyncio.run(sc.telegram_photo("https://t.me/some_channel/42", [client])) == b"PHOTO"


def test_unrelated_previous_photo_is_not_used():
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    client = FakeClient({
        41: Msg(photo=True, text="A different olympiad", date=t0),
        42: Msg(text="Summer School 2027 is open.", date=t0 + timedelta(seconds=20)),
    }, photo=b"PHOTO")
    assert asyncio.run(sc.telegram_photo("https://t.me/some_channel/42", [client])) is None


def test_telegram_photo_tries_next_client():
    class Broken(FakeClient):
        async def get_entity(self, channel):
            raise RuntimeError("not a member")

    good = FakeClient({42: Msg(photo=True)}, photo=b"PHOTO")
    assert asyncio.run(sc.telegram_photo("https://t.me/some_channel/42", [Broken({}), good])) == b"PHOTO"


def test_no_telegram_photo_for_web_items_or_without_clients():
    assert asyncio.run(sc.telegram_photo("https://example.org/listing/1", [FakeClient({})])) is None
    assert asyncio.run(sc.telegram_photo("https://t.me/some_channel/42", [])) is None


# --- links ----------------------------------------------------------------------

def test_candidate_links_order_and_skips():
    links = sc.candidate_links(
        "https://forms.gle/abc",
        ["https://site.org/a", "https://www.instagram.com/p/x", "https://site.org/a",
         "mailto:x@y.z", "https://other.org/b"],
        "https://t.me/some_channel/42",
    )
    assert links == ["https://site.org/a", "https://other.org/b"]
    assert sc.candidate_links(None, [], "https://catalog.org/item/5") == ["https://catalog.org/item/5"]


def test_meta_image_variants():
    html = """<head>
      <meta content="/img/banner.jpg" property="og:image">
      <meta name='twitter:image' content='https://cdn.x/t.jpg'>
    </head>"""
    assert sc.meta_image(html, "https://site.org/page") == "https://site.org/img/banner.jpg"
    assert sc.meta_image('<meta name="twitter:image" content="https://cdn.x/t.jpg">', "https://a") == (
        "https://cdn.x/t.jpg"
    )
    assert sc.meta_image("<p>nothing</p>", "https://a") is None


# --- all three, in order ------------------------------------------------------------

def _patch(monkeypatch, tg=None, link=None):
    async def fake_tg(source_url, clients):
        return tg

    async def fake_link(links):
        return link

    monkeypatch.setattr(sc, "telegram_photo", fake_tg)
    monkeypatch.setattr(sc, "link_image", fake_link)


def test_telegram_photo_wins(monkeypatch):
    _patch(monkeypatch, tg=_jpeg(1280, 720), link=_jpeg(1200, 630))
    img, origin = asyncio.run(sc.source_cover(_opp(), []))
    assert origin == "telegram" and _size(img) == (1280, 720)


def test_small_telegram_photo_falls_to_link(monkeypatch):
    _patch(monkeypatch, tg=_jpeg(320, 320), link=sc.usable(_jpeg(1200, 630), "l"))
    img, origin = asyncio.run(sc.source_cover(_opp(), []))
    assert origin == "link" and _size(img) == (1200, 630)


def test_phoenix_when_nothing_found(monkeypatch):
    _patch(monkeypatch)
    img, origin = asyncio.run(sc.source_cover(_opp(), []))
    assert origin == "phoenix" and img == sc.PHOENIX_PATH.read_bytes()


def test_phoenix_when_lookup_crashes(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr(sc, "telegram_photo", boom)
    _, origin = asyncio.run(sc.source_cover(_opp(), []))
    assert origin == "phoenix"


# --- sender ----------------------------------------------------------------------

def _no_reactions(monkeypatch):
    async def no_reactions(*a, **k):
        return None

    monkeypatch.setattr("src.publisher.sender.add_reactions", no_reactions)


def test_sender_posts_source_cover_unbranded_and_skips_card(monkeypatch):
    _no_reactions(monkeypatch)
    _patch(monkeypatch, tg=_jpeg(1280, 720))

    async def no_card(opp):
        raise AssertionError("generated card must not be rendered")

    def no_brand(*a, **k):
        raise AssertionError("source covers go out unbranded")

    monkeypatch.setattr("src.publisher.image_gen.generate_card", no_card)
    monkeypatch.setattr("src.publisher.branding.brand_card", no_brand)

    bot = FakeBot()
    sender = OpportunitySender(make_settings())
    result, _ = asyncio.run(sender._send_card(_opp(), bot, [SCHOOL, UNIVERSITY], ""))
    assert result.succeeded == [SCHOOL, UNIVERSITY]
    photos = {photo for _, photo, _ in bot.sent}
    assert len(photos) == 1 and _size(photos.pop()) == (1280, 720)
    assert bot.sent[0][2].endswith("@simurg_opportunities")


def test_flag_off_keeps_generated_card(monkeypatch):
    _no_reactions(monkeypatch)
    calls = []

    async def fake_card(opp):
        calls.append("render")
        return _jpeg(1200, 628)

    async def no_cover(*a, **k):
        raise AssertionError("source cover must not run with the flag off")

    monkeypatch.setattr("src.publisher.image_gen.generate_card", fake_card)
    monkeypatch.setattr(sc, "source_cover", no_cover)

    sender = OpportunitySender(make_settings(SIMURG_NEW_POSTS=False))
    asyncio.run(sender._send_card(_opp(), FakeBot(), [SCHOOL], ""))
    assert calls == ["render"]


def test_page_images_og_first_then_page_pictures():
    html = """<meta property="og:image" content="/og.jpg">
      <img src="/assets/logo.png"><img src="/icons/a.svg"><img width="40" src="/small.jpg">
      <img srcset="/p-480.jpg 480w, /p-1200.jpg 1200w" src="/p.jpg">
      <img data-src="/lazy.jpg" src="data:image/gif;base64,xx">
      <img src="/x1.jpg"><img src="/x2.jpg">"""
    assert sc.page_images(html, "https://site.org/a/b") == [
        "https://site.org/og.jpg", "https://site.org/p-1200.jpg",
        "https://site.org/lazy.jpg", "https://site.org/x1.jpg",
    ]


def test_page_images_without_og_image():
    html = '<img class="site-logo" src="/brand.png"><img alt="Programme poster" src="poster.jpg">'
    assert sc.page_images(html, "https://uni.edu/apply/") == ["https://uni.edu/apply/poster.jpg"]
    assert sc.page_images("<p>text only</p>", "https://a") == []
