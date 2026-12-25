"""Read-only report: every pending opportunity's relevance score and title,
most-relevant first, plus which ones the daily digest would reject as expired and
how many the queue screens hide. Manual diagnostic only -- SELECTs, never writes.

Usage:
    python -m scripts.list_relevance
"""

import asyncio
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from sqlalchemy import select

from src.core.config import Settings
from src.core.enums import OpportunityStatus
from src.db.base import create_engine
from src.db.models.opportunity import Opportunity
from src.db.repositories.opportunity import OpportunityRepository
from src.publisher.deadlines import event_has_ended, has_passed_since
from src.db.session import create_session_factory


async def run() -> int:
    settings = Settings()
    engine = create_engine(settings)
    session_factory = create_session_factory(engine)

    try:
        async with session_factory() as session:
            stmt = (
                select(Opportunity)
                .where(Opportunity.status == OpportunityStatus.pending)
                .order_by(Opportunity.relevance.desc().nullslast())
            )
            opps = (await session.execute(stmt)).scalars().all()

            for opp in opps:
                title = (opp.title or "")[:70]
                print(f"{opp.id}\t{opp.relevance}\t{title}")

            today = datetime.now(tz=timezone.utc).date()
            expired = set(await OpportunityRepository(session).find_expired_pending(today))
            print("\nExpired (id, collected, deadline, title):")
            for opp in opps:
                if opp.id in expired:
                    title = (opp.title or "")[:60]
                    print(f"EXP\t{opp.id}\t{opp.created_at.date()}\t{opp.deadline}\t{title}")
            print("\nEvent over (id, collected, deadline, duration, title):")
            for opp in opps:
                collected = opp.created_at.date()
                if event_has_ended(
                    opp.duration, opp.deadline, collected, today
                ) and not has_passed_since(opp.deadline, collected, today):
                    print(f"END\t{opp.id}\t{collected}\t{opp.deadline}\t{opp.duration}\t{(opp.title or '')[:60]}")
                elif opp.id not in expired and re.search(r"20\d\d", opp.duration or ""):
                    print(f"KEPT\t{opp.id}\t{collected}\t{opp.deadline}\t{opp.duration}")
            hidden = sum(
                opp.id not in expired
                and opp.relevance is not None
                and opp.relevance < settings.QUEUE_MIN_SCORE
                for opp in opps
            )
            print(f"\n{len(expired)} expired, {hidden} more hidden for scoring low.")
            print(f"\n{len(opps)} pending opportunities total.")
            return 0
    finally:
        await engine.dispose()


def main() -> int:
    return asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())
