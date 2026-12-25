from datetime import date, datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.core.enums import OpportunityStatus
from src.db.models.opportunity import Opportunity
from src.db.models.raw_message import RawMessage
from src.db.models.source_channel import SourceChannel
from src.db.repositories.base import BaseRepository
from src.publisher.deadlines import event_has_ended, has_passed_since


def _apply_source_filter(stmt, source_kind: str | None):
    """source_kind: None/"all" (no filter), "web" (scraped catalogs), or
    "telegram" (everything else -- outerjoin so a Telegram-origin row with no
    source_channel_id at all, which predates this table, still counts as
    Telegram rather than being silently dropped from either queue)."""
    if source_kind == "web":
        return stmt.join(Opportunity.raw_message).join(RawMessage.source_channel).where(
            SourceChannel.kind == "web"
        )
    if source_kind == "telegram":
        return (
            stmt.outerjoin(Opportunity.raw_message)
            .outerjoin(RawMessage.source_channel)
            .where((SourceChannel.kind.is_(None)) | (SourceChannel.kind != "web"))
        )
    return stmt


def _apply_min_score(stmt, min_score: int):
    """Hide low scorers. Unrated rows stay: NULL is a missing rating, not a
    low one."""
    if min_score <= 0:
        return stmt
    return stmt.where(
        (Opportunity.relevance.is_(None)) | (Opportunity.relevance >= min_score)
    )


class OpportunityRepository(BaseRepository[Opportunity]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Opportunity)

    async def get_with_raw_message(self, id: int) -> Opportunity | None:
        """Fetch an opportunity with ``raw_message`` eagerly loaded.

        Needed before publishing: ``live_background.py`` reads
        ``opp.raw_message.text`` (the original source-channel wording) for
        prompt context, and a lazy load there would raise ``MissingGreenlet``
        in async SQLAlchemy.
        """
        stmt = (
            select(Opportunity)
            .options(selectinload(Opportunity.raw_message))
            .where(Opportunity.id == id)
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_pending(
        self,
        page: int = 0,
        page_size: int = 5,
        source_kind: str | None = None,
        min_score: int = 0,
    ) -> list[Opportunity]:
        # Best profile fit first; NULL relevance (unrated, e.g. pre-migration rows)
        # sorts last. Not NULLS LAST: this form is portable across SQLite and
        # Postgres with no dialect branch. Never auto-rejects — sort only.
        # source_kind splits the queue by where the opportunity was found —
        # "web" (Sirel/ExtracurricularHub-style scraped catalogs) vs
        # "telegram" (everything else) — see _apply_source_filter().
        stmt = select(Opportunity).where(Opportunity.status == OpportunityStatus.pending)
        stmt = _apply_source_filter(stmt, source_kind)
        stmt = _apply_min_score(stmt, min_score)
        stmt = stmt.order_by(
            Opportunity.relevance.is_(None).asc(),
            Opportunity.relevance.desc(),
            Opportunity.created_at.asc(),
        ).offset(page * page_size).limit(page_size)
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def count_pending(
        self, source_kind: str | None = None, min_score: int = 0
    ) -> int:
        from sqlalchemy import func
        stmt = select(func.count()).select_from(Opportunity).where(
            Opportunity.status == OpportunityStatus.pending
        )
        stmt = _apply_source_filter(stmt, source_kind)
        stmt = _apply_min_score(stmt, min_score)
        result = await self._session.execute(stmt)
        return result.scalar_one()

    async def find_expired_pending(self, today: date) -> list[int]:
        """Ids of pending rows whose deadline has passed or whose event is over.
        Checked in Python because both are free text; unclear dates never count."""
        stmt = select(
            Opportunity.id, Opportunity.deadline, Opportunity.duration, Opportunity.created_at
        ).where(
            Opportunity.status == OpportunityStatus.pending,
            Opportunity.deadline.is_not(None) | Opportunity.duration.is_not(None),
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            id_
            for id_, deadline, duration, created_at in rows
            if has_passed_since(deadline, created_at.date(), today)
            or event_has_ended(duration, deadline, created_at.date(), today)
        ]

    async def reject_pending(self, ids: list[int]) -> None:
        """Reject these rows, skipping any an admin decided in the meantime."""
        if not ids:
            return
        await self._session.execute(
            update(Opportunity)
            .where(Opportunity.id.in_(ids), Opportunity.status == OpportunityStatus.pending)
            .values(status=OpportunityStatus.rejected)
            .execution_options(synchronize_session=False)
        )

    async def exists_by_hash(self, similarity_hash: str, within_seconds: int) -> bool:
        """Has an equivalent opportunity been seen recently?

        Replaces the old Redis SET-NX dedup key. ``within_seconds`` mirrors the
        previous DEDUP_TTL_SECONDS window so a reposted opportunity is allowed
        through again once it has aged out.
        """
        from datetime import timedelta

        cutoff = datetime.now(tz=timezone.utc).replace(tzinfo=None) - timedelta(
            seconds=within_seconds
        )
        stmt = (
            select(Opportunity.id)
            .where(
                Opportunity.similarity_hash == similarity_hash,
                Opportunity.created_at >= cutoff,
            )
            .limit(1)
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def get_due_for_publish(self, now: datetime | None = None) -> list[Opportunity]:
        now = (now or datetime.now(tz=timezone.utc)).replace(tzinfo=None)
        stmt = (
            select(Opportunity)
            .options(selectinload(Opportunity.raw_message))
            .where(
                Opportunity.status == OpportunityStatus.approved,
                (Opportunity.scheduled_at.is_(None)) | (Opportunity.scheduled_at <= now),
            )
            .order_by(Opportunity.scheduled_at.asc().nullsfirst(), Opportunity.created_at.asc())
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get_story_pending(self) -> list[Opportunity]:
        """Opportunities an admin starred for a Telegram Story that haven't
        gone out yet. Oldest request first, so a backlog clears in request
        order rather than newest-first. A starred post that later got rejected
        (e.g. its deadline expired before publishing) drops out here."""
        stmt = (
            select(Opportunity)
            .where(
                Opportunity.story_requested_at.is_not(None),
                Opportunity.story_posted_at.is_(None),
                Opportunity.status.in_(
                    [OpportunityStatus.approved, OpportunityStatus.published]
                ),
            )
            .order_by(Opportunity.story_requested_at.asc())
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get_reminder_candidates(self, min_score: int) -> list[Opportunity]:
        """Published, high-scoring opportunities that haven't had their
        deadline reminder yet. The deadline window itself is checked in Python
        (src/publisher/reminders.py): `deadline` is free text, not a date."""
        stmt = (
            select(Opportunity)
            .options(selectinload(Opportunity.raw_message))
            .where(
                Opportunity.status == OpportunityStatus.published,
                Opportunity.reminder_sent_at.is_(None),
                Opportunity.relevance >= min_score,
                Opportunity.deadline.is_not(None),
            )
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def count_reminders_since(self, since: datetime) -> int:
        from sqlalchemy import func

        stmt = select(func.count()).select_from(Opportunity).where(
            Opportunity.reminder_sent_at >= since
        )
        result = await self._session.execute(stmt)
        return result.scalar_one()

    async def count_by_status(self) -> dict[OpportunityStatus, int]:
        from sqlalchemy import func

        stmt = select(Opportunity.status, func.count()).group_by(Opportunity.status)
        result = await self._session.execute(stmt)
        return dict(result.all())

    async def count_by_category(self) -> dict[str | None, int]:
        from sqlalchemy import func

        stmt = select(Opportunity.category, func.count()).group_by(Opportunity.category)
        result = await self._session.execute(stmt)
        return {(cat.value if cat else None): count for cat, count in result.all()}

    async def get_digest_candidates(self, min_score: int, limit: int) -> list[Opportunity]:
        """Best pending, not-yet-digested opportunities for a daily digest run.

        Best-first by score, then soonest deadline, then oldest first —
        `deadline` is a free-text field (not always a real date), so this
        sorts it lexically as a best-effort tiebreak rather than parsing it;
        NULL/unparseable deadlines simply sort after ones that look dated.
        `digested_at IS NULL` is what keeps a row from being surfaced twice
        across days, or twice by a re-dispatch of the same day's workflow.
        """
        stmt = (
            select(Opportunity)
            .where(
                Opportunity.status == OpportunityStatus.pending,
                Opportunity.digested_at.is_(None),
                Opportunity.relevance >= min_score,
            )
            .order_by(
                Opportunity.relevance.desc(),
                Opportunity.deadline.is_(None).asc(),
                Opportunity.deadline.asc(),
                Opportunity.created_at.asc(),
            )
            .limit(limit)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def count_published_since(self, since: datetime) -> int:
        from sqlalchemy import func

        stmt = select(func.count()).select_from(Opportunity).where(
            Opportunity.status == OpportunityStatus.published,
            Opportunity.published_at >= since,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one()

    async def get_recently_published(self, since: datetime) -> list[Opportunity]:
        stmt = (
            select(Opportunity)
            .where(
                Opportunity.status == OpportunityStatus.published,
                Opportunity.published_at >= since,
            )
            .order_by(Opportunity.published_at.desc())
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def search(self, query: str, limit: int = 20) -> list[Opportunity]:
        stmt = (
            select(Opportunity)
            .where(Opportunity.title.ilike(f"%{query}%"))
            .order_by(Opportunity.created_at.desc())
            .limit(limit)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())
