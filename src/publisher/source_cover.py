"""Cover image for a Simurg Opportunities post, taken from the source itself.

Used instead of the Gemini + Playwright card when SIMURG_NEW_POSTS is on.
Three tries, in order, and the first usable image wins:

  1. The photo of the original Telegram post, downloaded again at publish
     time (the batch run's media file lives on another runner and is gone).
  2. The og:image / twitter:image of a link in the post: apply_link, then
     additional_links, then a non-t.me source_url (web-scraped items).
  3. The plain Simurg phoenix (assets/simurg_cover.jpg).

Found images go out as they are: no band, no text. They are only checked for
size, so a thumbnail or a square logo falls through to the next try.

Pillow is imported lazily, as in sender.py: Vercel imports the publisher
package without it.
"""
from __future__ import annotations

import io
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse

from src.core.logging import get_logger

logger = get_logger(__name__)

MIN_WIDTH = 600
MIN_ASPECT, MAX_ASPECT = 0.5, 3.0  # width / height; outside this reads as a logo or banner strip
MAX_SIDE = 2048  # Telegram recompresses anything bigger anyway
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
HTTP_TIMEOUT = 10.0
PHOENIX_PATH = Path(__file__).parent / "assets" / "simurg_cover.jpg"

# Pages whose preview image is the platform's own logo or a login wall,
# never the opportunity's art.
_SKIP_HOSTS = (
    "t.me", "telegram.me", "forms.gle", "docs.google.com", "linkedin.com",
    "instagram.com", "facebook.com", "wa.me", "whatsapp.com",
)
_TME_POST = re.compile(r"^https?://t\.me/(?:c/(?P<cid>-?\d+)|(?P<user>[A-Za-z0-9_]{4,}))/(?P<mid>\d+)")
_META_TAG = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_META_ATTR = re.compile(r"""(\w[\w:-]*)\s*=\s*("([^"]*)"|'([^']*)')""")
_IMAGE_KEYS = ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src")
_USER_AGENT = "Mozilla/5.0 (compatible; SimurgBot/1.0; +https://t.me/simurg_opportunities)"


# ---- size check ------------------------------------------------------------

def rejection(width: int, height: int) -> str | None:
    """Why an image can't be a cover, or None if it can."""
    if width < MIN_WIDTH:
        return f"too small ({width}x{height})"
    aspect = width / height if height else 0
    if not MIN_ASPECT <= aspect <= MAX_ASPECT:
        return f"logo or strip shaped ({width}x{height})"
    return None


def usable(data: bytes | None, label: str) -> bytes | None:
    """`data` as a JPEG ready to send, or None if it isn't a usable cover."""
    if not data:
        return None
    from PIL import Image

    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        logger.info("cover_unreadable", source=label)
        return None
    reason = rejection(*img.size)
    if reason:
        logger.info("cover_rejected", source=label, reason=reason)
        return None
    if img.mode != "RGB":
        img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


# ---- 1. the source Telegram post's photo -----------------------------------

def parse_tme_post(url: str | None) -> tuple[str | int, int] | None:
    """(channel, message id) from a t.me post link, or None.

    The channel is the @username for public channels, else the numeric id
    from a t.me/c/<id>/<msg> link, marked with -100 the way Telethon wants it.
    """
    m = _TME_POST.match(url or "")
    if not m:
        return None
    msg_id = int(m["mid"])
    if m["user"]:
        return m["user"], msg_id
    cid = m["cid"]
    return (int(cid) if cid.startswith("-") else int(f"-100{cid}")), msg_id


async def _resolve(client, channel):
    """Entity for `channel`. A fresh StringSession can't resolve a bare
    channel id until it has loaded its dialog list, so retry once after."""
    try:
        return await client.get_entity(channel)
    except Exception:
        if isinstance(channel, str):
            raise
        await client.get_dialogs(limit=None)
        return await client.get_entity(channel)


async def _photo_message(client, entity, msg_id: int):
    """The message holding the post's photo: the post itself, or the photo
    sent just before it when the collector merged a split post (photo with a
    short caption, then the full text; see collector/fetcher.py)."""
    from src.collector.fetcher import SPLIT_POST_WINDOW_SECONDS, _looks_like_continuation

    if msg_id <= 1:
        before, post = None, await client.get_messages(entity, ids=msg_id)
    else:
        before, post = await client.get_messages(entity, ids=[msg_id - 1, msg_id])
    if post is None:
        return None
    if post.photo:
        return post
    if (
        before is not None
        and before.photo
        and post.date and before.date
        and timedelta(0) <= post.date - before.date <= timedelta(seconds=SPLIT_POST_WINDOW_SECONDS)
        and _looks_like_continuation(before.message or "", post.message or "")
    ):
        return before
    return None


async def telegram_photo(source_url: str | None, clients: list) -> bytes | None:
    """The source post's own photo, downloaded with the first client that can."""
    target = parse_tme_post(source_url)
    if not target:
        logger.info("cover_tg_skipped", reason="source is not a t.me post", source_url=source_url)
        return None
    if not clients:
        logger.info("cover_tg_skipped", reason="no Telethon client connected")
        return None
    channel, msg_id = target
    for client in clients:
        try:
            entity = await _resolve(client, channel)
            message = await _photo_message(client, entity, msg_id)
            if message is None:
                logger.info("cover_tg_skipped", reason="source post has no photo", source_url=source_url)
                return None
            return await client.download_media(message, file=bytes)
        except Exception as e:
            logger.info("cover_tg_photo_failed", source_url=source_url, error=str(e))
    return None


# ---- 2. an image from the post's links -------------------------------------

def candidate_links(apply_link: str | None, additional_links: list[str] | None,
                    source_url: str | None) -> list[str]:
    links = [apply_link, *(additional_links or []), source_url]
    out: list[str] = []
    for link in links:
        if not link or not link.startswith(("http://", "https://")) or link in out:
            continue
        host = (urlparse(link).hostname or "").lower()
        if any(host == h or host.endswith("." + h) for h in _SKIP_HOSTS):
            continue
        out.append(link)
    return out


def meta_image(html: str, page_url: str) -> str | None:
    """The page's og:image (or twitter:image) as an absolute URL."""
    found: dict[str, str] = {}
    for tag in _META_TAG.findall(html):
        attrs = {m[0].lower(): (m[2] or m[3]) for m in _META_ATTR.findall(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key in _IMAGE_KEYS and attrs.get("content") and key not in found:
            found[key] = attrs["content"].strip()
    for key in _IMAGE_KEYS:
        if found.get(key):
            return urljoin(page_url, found[key])
    return None


async def _get(client, url: str) -> bytes | None:
    async with client.stream("GET", url) as resp:
        if resp.status_code != 200:
            logger.info("cover_fetch_failed", url=url, status=resp.status_code)
            return None
        chunks, size = [], 0
        async for chunk in resp.aiter_bytes():
            size += len(chunk)
            if size > MAX_DOWNLOAD_BYTES:
                logger.info("cover_fetch_failed", url=url, reason="too large")
                return None
            chunks.append(chunk)
        return b"".join(chunks)


async def link_image(links: list[str]) -> bytes | None:
    """The first usable preview image among `links`."""
    if not links:
        logger.info("cover_link_skipped", reason="no usable links")
        return None
    import httpx

    async with httpx.AsyncClient(
        timeout=HTTP_TIMEOUT, follow_redirects=True, headers={"User-Agent": _USER_AGENT}
    ) as client:
        for link in links:
            try:
                page = await _get(client, link)
                image_url = meta_image(page.decode("utf-8", "replace"), link) if page else None
                if not image_url:
                    if page:
                        logger.info("cover_link_skipped", reason="page has no og:image", link=link)
                    continue
                cover = usable(await _get(client, image_url), image_url)
                if cover:
                    return cover
            except Exception as e:
                logger.info("cover_link_failed", link=link, error=str(e))
    return None


# ---- all three -------------------------------------------------------------

def phoenix() -> bytes:
    return PHOENIX_PATH.read_bytes()


async def source_cover(opp, telethon_clients: list) -> tuple[bytes, str]:
    """(JPEG bytes, which try produced it: 'telegram' | 'link' | 'phoenix').
    Never raises: the phoenix is always there."""
    try:
        cover = usable(await telegram_photo(opp.source_url, telethon_clients), "telegram")
        if cover:
            return cover, "telegram"
        links = candidate_links(opp.apply_link, opp.additional_links, opp.source_url)
        cover = await link_image(links)
        if cover:
            return cover, "link"
    except Exception as e:
        logger.warning("cover_lookup_failed", opp_id=getattr(opp, "id", None), error=str(e))
    return phoenix(), "phoenix"
