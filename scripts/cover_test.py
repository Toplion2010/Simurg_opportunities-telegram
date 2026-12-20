"""Approve and publish a few pending posts whose source Telegram post has a
usable photo, to check source covers end to end (SIMURG_NEW_POSTS).

Run by drain.yml when its `cover_test` input is set (manual runs only):
    python -m scripts.cover_test 2          # approve + publish up to 2
    python -m scripts.cover_test dry        # only list what it would pick

It looks at the newest pending t.me-sourced rows, newest first, and skips any
whose photo is missing or too small. Bad picks can be deleted from the channel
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
from src.publisher.source_cover import telegram_photo, usable

logger = get_logger(__name__)

SCAN_LIMIT = 40


def _size(data: bytes) -> str:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        return "%dx%d" % img.size


async def run(arg: str) -> None:
    dry = arg == "dry"
    want = 3 if dry else max(1, int(arg or "1"))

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
            rows = (await session.execute(
                select(Opportunity)
                .options(selectinload(Opportunity.raw_message))
                .where(
                    Opportunity.status == OpportunityStatus.pending,
                    Opportunity.source_url.like("https://t.me/%"),
                )
                .order_by(Opportunity.created_at.desc())
                .limit(SCAN_LIMIT)
            )).scalars().all()
            print(f"Scanning {len(rows)} pending t.me-sourced posts for a usable photo")

            picked = 0
            for opp in rows:
                if picked >= want:
                    break
                opp_id, title = opp.id, opp.title or "Untitled"
                photo = usable(await telegram_photo(opp.source_url, clients), "telegram")
                if not photo:
                    print(f"  skip #{opp_id} {title}: no usable photo")
                    continue
                picked += 1
                print(f"  PICK #{opp_id} {title}: photo {_size(photo)} from {opp.source_url}")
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
