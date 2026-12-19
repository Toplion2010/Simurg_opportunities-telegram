from __future__ import annotations

from datetime import date

from sources.reskilll import ReskilllSource


def test_reskilll_parses_fixture(fixture_response, monkeypatch):
    response = fixture_response("reskilll.html")
    monkeypatch.setattr("sources.reskilll.get", lambda *a, **k: response)

    hackathons = ReskilllSource().fetch()

    assert len(hackathons) == 2
    online, offline = hackathons

    assert online.title == "Test Online Hackathon"
    assert online.url == "https://testonline.reskilll.com/"
    assert online.is_online is True
    assert online.starts_at == date(2026, 9, 20)
    assert online.ends_at == date(2026, 9, 21)
    assert "AI" in online.themes
    assert online.image_url == "https://content.reskilll.com/uploads/events/test-online.png"
    assert online.organizer == "Reskilll"

    assert offline.title == "Test Onsite Hackathon"
    assert offline.is_online is False
    assert offline.location == "Delhi NCR"
    assert offline.starts_at == date(2026, 10, 5)
    assert offline.image_url is None
    assert offline.organizer is None


def test_reskilll_returns_empty_when_cards_missing(monkeypatch):
    from conftest import FakeResponse

    monkeypatch.setattr("sources.reskilll.get", lambda *a, **k: FakeResponse("<html><body>nope</body></html>"))
    assert ReskilllSource().fetch() == []


def test_next_image_proxy_src_resolves_to_the_original_file():
    from sources.reskilll import _image_url

    src = "/_next/image?url=%2Fimages%2Fhackathons%2Fcards%2Fiqoo-builders-cup-2026.webp&w=3840&q=75"
    assert _image_url(src) == "https://reskilll.com/images/hackathons/cards/iqoo-builders-cup-2026.webp"
    assert _image_url("/uploads/a.png") == "https://reskilll.com/uploads/a.png"
    assert _image_url("https://content.reskilll.com/x.png") == "https://content.reskilll.com/x.png"
    assert _image_url(None) is None
