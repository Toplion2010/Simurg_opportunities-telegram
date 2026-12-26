from datetime import date, datetime, timezone

from aiogram import Bot
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from telethon import TelegramClient

from src.core.config import Settings
from src.core.enums import OpportunityStatus
from src.core.logging import get_logger
from src.db.base import is_connection_lost
from src.db.repositories.opportunity import OpportunityRepository
from src.publisher.deadlines import (
    closes_in_days,
    deadline_sort_key,
    event_has_ended,
    is_expired,
    local_today,
)
from src.publisher.sender import OpportunitySender
from src.publisher.story import wants_auto_story

logger = get_logger(__name__)


def remaining_publish_cap(daily_cap: int, already_published: int) -> int:
    """How many more opportunities may publish today, given how many already
    have. Never negative -- a cap lowered mid-day, or a burst of manual
    approvals, must not turn into a negative slice."""
    return max(0, daily_cap - already_published)


def apply_daily_cap(
    due: list, published_today: list, cap: int, extra: int, urgent_days: int, today: date
) -> list:
    """The rows that may publish now: `cap` a day, plus `extra` that only rows
    closing within `urgent_days` can use. Urgent ones go first."""

    def is_urgent(opp) -> bool:
        collected = opp.created_at.date() if opp.created_at else today
        closes = closes_in_days(opp.deadline, opp.duration, collected, today)
        return closes is not None and closes[0] <= urgent_days

    urgent_done = sum(is_urgent(o) for o in published_today)
    normal_done = len(published_today) - urgent_done
    extra_left = max(0, extra - urgent_done)
    normal_left = remaining_publish_cap(cap, normal_done + max(0, urgent_done - extra))

    urgent = [o for o in due if is_urgent(o)][: extra_left + normal_left]
    normal_left -= max(0, len(urgent) - extra_left)
    return urgent + [o for o in due if not is_urgent(o)][:normal_left]


def partition_by_deadline(
    opportunities: list, today: date
) -> tuple[list, list]:
    """Split a due-for-publish list into (publishable, expired).

    `get_due_for_publish` orders by scheduled_at/created_at -- approval order,
    which has nothing to do with when an application actually closes. That is
    how a hackathon whose registration closed on the 12th went out on the 13th:
    it had simply been approved earlier than the rows around it. Ordering here
    is by deadline, soonest first, so the posts most at risk of going stale are
    the ones that fit under the daily cap.

    Rows with no parseable deadline ("Rolling", prose, NULL) sort last and are
    only expire once their event is over -- see src/publisher/deadlines.py on
    why the uncertain case resolves toward publishing.
    """
    live, expired = [], []
    for opp in opportunities:
        collected = opp.created_at.date() if opp.created_at else today
        over = is_expired(opp.deadline, today) or event_has_ended(
            opp.duration, opp.deadline, collected, today
        )
        (expired if over else live).append(opp)
    live.sort(key=lambda o: deadline_sort_key(o.deadline, today))
    return live, expired


def split_manual(opportunities: list) -> tuple[list, list]:
    """Split into (admin's own posts, everything else), order preserved."""
    manual, rest = [], []
    for opp in opportunities:
        raw = getattr(opp, "raw_message", None)
        external_id = (raw.external_id if raw is not None else None) or ""
        (manual if external_id.startswith("manual:") else rest).append(opp)
    return manual, rest


class PublishNotStartedError(Exception):
    """The database connection dropped while choosing what to publish, before
    anything was sent to Telegram -- so running publish_scheduled() again
    cannot post anything twice. Only this phase is retry-safe: once a send has
    happened, a dropped connection can lose the commit that marks the row
    published, and a retry would post it again."""


async def _select_batch(
    settings: Settings,
    session: AsyncSession,
    repo: OpportunityRepository,
    now: datetime,
) -> list:
    """Everything publish_scheduled() does before its first send: load what's
    due, retire expired rows, apply the daily cap. Returns the rows to send,
    in order. Re-running it is harmless -- the only write (rejecting expired
    rows) is idempotent."""
    due = await repo.get_due_for_publish(now)

    # Log the empty case too. Without it, "nobody approved anything" and
    # "every publish blew up" produce identical (silent) logs, which is what
    # made this failure invisible for days.
    logger.info("publishing_due_opportunities", count=len(due))
    if not due:
        return []
    today = local_today()

    # Retire anything whose deadline has already passed and re-order the
    # rest soonest-deadline-first, BEFORE the cap trims the list -- a cap
    # applied to approval order is what let a closed opportunity take one
    # of the day's slots. Expired rows are marked rejected so they leave
    # the approved pool instead of being re-examined every run.
    due, expired = partition_by_deadline(due, today)
    if expired:
        logger.info(
            "expired_deadline_rejected",
            count=len(expired),
            ids=[o.id for o in expired],
        )
        for opp in expired:
            opp.status = OpportunityStatus.rejected
        await session.commit()
    if not due:
        return []

    # DAILY_PUBLISH_CAP bounds actual channel posts per day regardless of
    # WHEN a row was approved -- daily_digest.py's auto-approvals and a
    # human tap from days ago both flow through this same due-for-publish
    # list, so the cap has to live here, not in the digest step, to be a
    # true ceiling (URGENT_EXTRA_POSTS on top, for rows about to close).
    # Anything trimmed simply stays 'approved' for a later run to pick up.
    #
    # The admin's own posts (src/processor/manual.py) are exempt and go
    # first: the cap rations collected content, and someone who just
    # pressed "Publish" expects to see the post, not wait for tomorrow.
    manual, due = split_manual(due)
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    published_today = await repo.get_recently_published(start_of_day)
    kept = apply_daily_cap(
        due,
        published_today,
        settings.DAILY_PUBLISH_CAP,
        settings.URGENT_EXTRA_POSTS,
        settings.URGENT_DAYS,
        today,
    )
    if len(kept) < len(due):
        logger.info(
            "daily_publish_cap_trimmed",
            due=len(due),
            already_published=len(published_today),
            cap=settings.DAILY_PUBLISH_CAP,
            kept=len(kept),
        )
    return manual + kept


async def publish_scheduled(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    bot: Bot,
    telethon_clients: list[TelegramClient] | None = None,
) -> None:
    # Optional: connected userbot client(s) so freshly published posts also
    # get a reaction from those personal accounts, not just the bot (see
    # src/publisher/reactions.py). Absent it (no caller passed any, or
    # TELETHON isn't configured), publishing is unaffected -- only the bot
    # reacts.
    sender = OpportunitySender(settings, telethon_clients=telethon_clients)
    now = datetime.now(tz=timezone.utc)

    async with session_factory() as session:
        repo = OpportunityRepository(session)
        try:
            due = await _select_batch(settings, session, repo, now)
        except Exception as e:
            if is_connection_lost(e):
                raise PublishNotStartedError(str(e)) from e
            raise
        if not due:
            return

        # Read identity for everything up front: rollback() expires EVERY
        # object in the session, not just the one that failed, so touching
        # opp.id/opp.title on a later iteration triggers a lazy reload.
        # AsyncSession refuses that implicit IO and raises MissingGreenlet,
        # which aborts the loop and skips every remaining opportunity. The
        # identity must travel alongside the object -- keying a dict by
        # opp.id still reads opp.id.
        work = [(opp, opp.id, opp.title or "Untitled") for opp in due]

        failures: list[str] = []
        partials: list[str] = []
        for opp, opp_id, title in work:
            try:
                # A previous failure's rollback expired this row; reload it
                # explicitly (awaited, so no implicit IO), including the
                # selectin-loaded raw_message the card renderer reads.
                if sa_inspect(opp).expired_attributes:
                    await session.refresh(opp)
                    await session.refresh(opp, ["raw_message"])
                result = await sender.publish(opp, bot)
                # Queued here so publish_stories(), which runs right after this
                # in the same job, posts it together with the post.
                if settings.ENABLE_STORIES and wants_auto_story(opp, settings.AUTO_STORY_PRIZE_USD):
                    opp.story_requested_at = now.replace(tzinfo=None)
                    logger.info("auto_story_queued", opp_id=opp_id)
                await session.commit()
                if result.failed:
                    failed_ids = [c for c, _ in result.failed]
                    logger.warning(
                        "scheduled_partial_publish",
                        opp_id=opp_id,
                        failed=failed_ids,
                    )
                    # The row is already marked published, so this leg is never
                    # retried. Naming the channel that dropped it is the only
                    # way the admin learns without reading CI logs — and with
                    # category routing layered on audience routing, a silently
                    # missing third post is easy to never notice.
                    partials.append(
                        f"#{opp_id} {title}: sent to {result.succeeded}, FAILED {failed_ids}"
                    )
            except Exception as e:
                logger.exception("scheduled_publish_error", opp_id=opp_id)
                await session.rollback()
                failures.append(f"#{opp_id} {title}: {type(e).__name__}: {e}")

        # An approved post that never reaches the channel is the one failure the
        # admin must not have to read CI logs to discover. A post that reached
        # only some of its channels counts: it is marked published and will
        # never be retried.
        if failures or partials:
            from src.core.notify import notify_admins

            lines: list[str] = []
            if failures:
                lines.append(
                    "⚠️ Failed to publish {} approved opportunit{}:".format(
                        len(failures), "y" if len(failures) == 1 else "ies"
                    )
                )
                lines += [f"• {f}" for f in failures[:10]]
            if partials:
                lines.append(
                    "⚠️ Published to only SOME channels ({}, not retried):".format(len(partials))
                )
                lines += [f"• {p}" for p in partials[:10]]

            await notify_admins(bot, settings.ADMIN_IDS, "\n".join(lines))
