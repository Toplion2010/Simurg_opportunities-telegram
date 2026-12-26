"""Approve and publish a few pending posts whose source Telegram post has a
usable photo, to check source covers end to end (SIMURG_NEW_POSTS).

Run by drain.yml when its `cover_test` input is set (manual runs only):
    python -m scripts.cover_test 2          # approve + publish up to 2
    python -m scripts.cover_test dry        # only list what it would pick
    python -m scripts.cover_test "link 1"   # same, for posts whose cover comes
    python -m scripts.cover_test "link dry" #   from a link (source has no photo)

It looks at the newest pending rows and skips any whose photo is missing or
too small (photo mode) or that have a photo or no usable link image (link
mode). Bad picks can be deleted from the channel
by hand afterwards.
"""
import asyncio
import io
import sys

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.core.config import Settings
from src.core.enums import OpportunityStatus
from src.core.logging import get_logger, setup_logging
from src.core.telethon_client import (
    connect_primary_client,
    connect_second_reaction_client,
    disconnect_all,
)
from src.db.base import create_engine
from src.db.models.opportunity import Opportunity
from src.db.session import create_session_factory
from src.publisher.sender import OpportunitySender
from src.publisher.source_cover import candidate_links, link_image, telegram_photo, usable

logger = get_logger(__name__)

SCAN_LIMIT = 40


def _size(data: bytes) -> str:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        return "%dx%d" % img.size


async def run(arg: str) -> None:
    words = arg.split()
    link_mode = bool(words) and words[0] == "link"
    if link_mode:
        words = words[1:]
    count = words[0] if words else "1"
    dry = count == "dry"
    want = 3 if dry else max(1, int(count))

    settings = Settings()
    setup_logging(settings.ENVIRONMENT)
    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    bot = Bot(token=settings.BOT_TOKEN)
    primary = await connect_primary_client(settings)
    second = await connect_second_reaction_client(settings)
    clients = [c for c in (primary, second) if c is not None]

    try:
        if not clients:
            print("No Telethon client connected; can't read source photos.")
            return
        sender = OpportunitySender(settings, telethon_clients=clients)
        async with session_factory() as session:
            query = (
                select(Opportunity)
                .options(selectinload(Opportunity.raw_message))
                .where(Opportunity.status == OpportunityStatus.pending)
                .order_by(Opportunity.created_at.desc())
                .limit(SCAN_LIMIT)
            )
            if not link_mode:
                query = query.where(Opportunity.source_url.like("https://t.me/%"))
            rows = (await session.execute(query)).scalars().all()
            wanted = "a link image and no source photo" if link_mode else "a usable photo"
            print(f"Scanning {len(rows)} pending posts for {wanted}")

            picked = 0
            for opp in rows:
                if picked >= want:
                    break
                opp_id, title = opp.id, opp.title or "Untitled"
                photo = usable(await telegram_photo(opp.source_url, clients), "telegram")
                if link_mode:
                    if photo:
                        print(f"  skip #{opp_id} {title}: has a source photo")
                        continue
                    photo = await link_image(
                        candidate_links(opp.apply_link, opp.additional_links, opp.source_url)
                    )
                if not photo:
                    print(f"  skip #{opp_id} {title}: no usable {'link image' if link_mode else 'photo'}")
                    continue
                picked += 1
                print(f"  PICK #{opp_id} {title}: image {_size(photo)} (source {opp.source_url},"
                      f" apply {opp.apply_link})")
                if dry:
                    continue
                opp.status = OpportunityStatus.approved
                await session.commit()
                await session.refresh(opp, ["raw_message"])
                result = await sender.publish(opp, bot)
                await session.commit()
                print(f"    published to {len(result.succeeded)} channel(s), failed {result.failed}")
            print(f"Done: {picked} picked{' (dry run, nothing changed)' if dry else ''}")
    finally:
        await disconnect_all(clients)
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run(sys.argv[1] if len(sys.argv) > 1 else "1"))
