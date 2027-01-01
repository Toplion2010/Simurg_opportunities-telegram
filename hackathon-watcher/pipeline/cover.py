"""Post covers without AI generation.

  A  the event's own art, posted as it is: its own size and shape, no crop,
     no Simurg band. Used only if it is at least MIN_ART_WIDTH wide and not
     logo-shaped. Posts used to stretch Devpost's small listing thumbnail to
     1200 px, which is what made covers blurry; art is now never enlarged.
  C  nothing usable: the Simurg phoenix cover, with the format, organizer
     and prize set in type, and the Simurg band. The title never goes on the
     image; it is in the caption.

Never raises: the worst case is cover C, then no cover at all.
"""

from __future__ import annotations

import io
import logging
from datetime import date
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter

import config
from pipeline.branding import HEIGHT, WIDTH, _font, _style_for, brand_image
from pipeline.format_prize import _MONEY_RE, summarize_prize
from sources.base import Hackathon

logger = logging.getLogger(__name__)

# Doc rule (5.1): event art must be at least this wide, and between these
# aspect ratios; outside them it is usually a site logo, not event art. The
# upper bound is 3.0 rather than 2.0 because event banners (Devfolio, MLH)
# are commonly ~2.5:1.
MIN_ART_WIDTH = 600
MIN_ASPECT, MAX_ASPECT = 0.5, 3.0
# Larger art is scaled down to this on its long side: Telegram recompresses
# big photos anyway, and this keeps uploads small.
MAX_ART_SIDE = 2048

COVER_ART_PATH = Path(__file__).resolve().parent.parent / "assets" / "simurg_cover.jpg"
BACKGROUND = (5, 6, 10)
TEXT = (242, 245, 248)
MUTED = (159, 176, 195)
# Height of the branding band brand_image() draws along the bottom.
BAND_CLEARANCE = 110


# --- Cover A ------------------------------------------------------------


def _fetch_image(url: str) -> Image.Image | None:
    try:
        response = requests.get(url, timeout=config.REQUEST_TIMEOUT_SECONDS,
                                headers={"User-Agent": config.USER_AGENT})
        if not response.ok:
            return None
        mime = response.headers.get("Content-Type", "").split(";")[0].strip()
        if mime and not mime.startswith("image/"):
            return None
        with Image.open(io.BytesIO(response.content)) as img:
            img.load()
            return img.convert("RGB")
    except Exception:
        logger.warning("cover: could not fetch event art %s", url, exc_info=True)
        return None


def art_rejection(width: int, height: int) -> str | None:
    """Why an image of this size cannot be cover A, or None if it can."""
    if width < MIN_ART_WIDTH:
        return f"too small ({width}x{height})"
    aspect = width / height
    if not MIN_ASPECT <= aspect <= MAX_ASPECT:
        return f"aspect {aspect:.2f} looks like a logo, not event art"
    return None


def prepare_event_art(img: Image.Image) -> Image.Image:
    """The art unchanged, only scaled down if it is very large."""
    if max(img.size) > MAX_ART_SIDE:
        img = img.copy()
        img.thumbnail((MAX_ART_SIDE, MAX_ART_SIDE), Image.LANCZOS)
    return img


# --- Cover C ------------------------------------------------------------


def format_kicker(h: Hackathon) -> str:
    if h.is_online is True:
        mode = "ONLINE"
    elif h.is_online is False:
        mode = "IN-PERSON"
    else:
        mode = None
    kind = (h.kind or "Hackathon").upper()
    return f"{kind} · {mode}" if mode else kind


def _radial_mask(size: int) -> Image.Image:
    """Opaque centre fading to clear at the edges, so the art's square
    border melts into the background."""
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((size * 0.12, size * 0.12, size * 0.88, size * 0.88), fill=255)
    return mask.filter(ImageFilter.GaussianBlur(size * 0.09))


def _fit_font(draw: ImageDraw.ImageDraw, text: str, max_width: int, sizes: tuple[int, ...],
              bold: bool = True):
    for size in sizes:
        font = _font(size, bold=bold)
        if draw.textlength(text, font=font) <= max_width:
            return font
    return _font(sizes[-1], bold=bold)


def _organizer_name(organizer: str | None) -> str:
    """The main name only: "University of Delaware · Horn Entrepreneurship"
    becomes "University of Delaware"; the full string is in the caption."""
    name = (organizer or "").strip()
    for separator in (" · ", " | ", " — ", " - "):
        name = name.split(separator)[0].strip()
    return name


def _wrap_to_fit(draw: ImageDraw.ImageDraw, text: str, max_width: int,
                 sizes: tuple[int, ...], max_lines: int = 2):
    """(font, lines): the largest size at which `text` wraps into
    `max_lines` lines of `max_width`. At the smallest size, extra words are
    dropped rather than overflowing the card."""
    for size in sizes:
        font = _font(size, bold=True)
        lines: list[str] = []
        for word in text.split():
            if lines and draw.textlength(f"{lines[-1]} {word}", font=font) <= max_width:
                lines[-1] = f"{lines[-1]} {word}"
            else:
                lines.append(word)
        if len(lines) <= max_lines and all(draw.textlength(l, font=font) <= max_width for l in lines):
            return font, lines
    return font, lines[:max_lines]


def _is_bare_amount(prize: str) -> bool:
    """"$50,000" or "₹40,00,000 (~$48,000)" -- a single money figure that
    reads as the prize pool. Not "$20,000 + Internship"."""
    match = _MONEY_RE.match(prize.strip())
    if not match:
        return False
    rest = prize.strip()[match.end():].strip()
    return not rest or (rest.startswith("(~") and rest.endswith(")"))


def render_logo_cover(h: Hackathon, handle: str | None = None) -> Image.Image:
    _, accent, _ = _style_for(handle or config.CHANNEL_HANDLE)
    canvas = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)

    # The phoenix is shown no larger than its native 640 px, so it stays sharp.
    art_size = min(600, HEIGHT - 8)
    try:
        with Image.open(COVER_ART_PATH) as src:
            art = src.convert("RGB").resize((art_size, art_size), Image.LANCZOS)
        canvas.paste(art, (WIDTH - art_size - 30, (HEIGHT - art_size) // 2 - 40),
                     _radial_mask(art_size))
    except Exception:
        logger.warning("cover: phoenix art not loadable at %s", COVER_ART_PATH, exc_info=True)

    draw = ImageDraw.Draw(canvas)
    x, text_width = 64, 560

    # (text, font, colour, space after) rows, measured first so the block can
    # be centred in the area above the branding band.
    rows = [(format_kicker(h), _font(24, bold=True), accent, 34)]
    organizer = _organizer_name(h.organizer)
    if organizer:
        font, lines = _wrap_to_fit(draw, organizer, text_width, (52, 46, 40, 34))
        rows += [(line, font, TEXT, 10) for line in lines]
        rows[-1] = rows[-1][:3] + (32,)
    prize = summarize_prize(h.prize_breakdown or [], h.prize_text)
    if prize:
        prize = prize.removeprefix("Prize pool ")
        label = "prize pool" if _is_bare_amount(prize) else None
        rows.append((prize, _fit_font(draw, prize, text_width, (64, 54, 44, 36, 30)), TEXT, 12))
        if label:
            rows.append((label, _font(24, bold=False), MUTED, 0))

    block = sum(font.size + gap for _, font, _, gap in rows)
    y = max(40, (HEIGHT - BAND_CLEARANCE - block) // 2)
    for text, font, colour, gap in rows:
        draw.text((x, y), text, font=font, fill=colour)
        y += font.size + gap
    return canvas


# --- Choice -------------------------------------------------------------


def _jpeg(img: Image.Image) -> bytes:
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


def event_art(h: Hackathon) -> Image.Image | None:
    """The first of the event's pictures that passes the size/shape check."""
    for url in dict.fromkeys(u for u in [h.image_url, *h.extra_image_urls] if u):
        img = _fetch_image(url)
        if img is None:
            continue
        reason = art_rejection(img.width, img.height)
        if reason:
            logger.info("cover: event art rejected for %r: %s (%s)", h.title, reason, url)
            continue
        return img
    return None


def build_cover(h: Hackathon, checked_on: date | None = None,
                handle: str | None = None) -> tuple[bytes | None, str]:
    """(JPEG, cover type 'A' or 'C'), or (None, 'none') if even the logo
    cover could not be drawn; the caller then posts text only."""
    checked_on = checked_on or date.today()
    art = event_art(h)
    if art is not None:
        try:
            return _jpeg(prepare_event_art(art)), "A"
        except Exception:
            logger.warning("cover: encoding event art failed for %r", h.title, exc_info=True)
    try:
        cover = _jpeg(render_logo_cover(h, handle))
    except Exception:
        logger.warning("cover: logo cover failed for %r", h.title, exc_info=True)
        return None, "none"
    return brand_image(cover, checked_on, handle, own_art=True), "C"
