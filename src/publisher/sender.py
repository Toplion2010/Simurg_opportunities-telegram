from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from aiogram import Bot
from aiogram.types import BufferedInputFile
from telethon import TelegramClient

from src.core.config import Settings
from src.core.enums import Audience, Category, OpportunityStatus
from src.core.exceptions import PublishError
from src.core.geo import match_kazakhstan
from src.core.logging import get_logger
from src.core.scoring import infer_is_online
from src.db.models.opportunity import Opportunity
from src.publisher.formatter import attribution_footer, format_opportunity
from src.publisher.reactions import add_reactions

logger = get_logger(__name__)

# Telegram's hard limit for a photo caption. Truncating the formatted HTML to
# fit risks cutting inside a tag (e.g. an unclosed <a>), which trades this
# error for a "can't parse entities" one. Sending the photo with a short
# caption and the full text as a follow-up message loses nothing instead.
_CAPTION_LIMIT = 1024


@dataclass
class PublishResult:
    """Outcome of publishing to one or more channels.

    A non-empty ``succeeded`` with a non-empty ``failed`` is a *partial* publish:
    the opportunity is still marked published (it's live somewhere) so the
    scheduler never resends it, and the admin is warned about the failed leg.
    """

    succeeded: list[int] = field(default_factory=list)
    failed: list[tuple[int, str]] = field(default_factory=list)  # (chat_id, error)


class OpportunitySender:
    def __init__(
        self, settings: Settings, telethon_clients: list[TelegramClient] | None = None
    ) -> None:
        self._settings = settings
        # Optional -- when given connected userbot clients, freshly published
        # posts also get a reaction from each of those personal accounts (see
        # src/publisher/reactions.py). Absent it, only the bot reacts.
        self._telethon_clients = telethon_clients or []

    def _resolve_targets(self, opp: Opportunity) -> list[int]:
        school = self._settings.DEST_CHANNEL_ID_SCHOOL
        university = self._settings.DEST_CHANNEL_ID_UNIVERSITY
        # Total over the 3 Audience members — 'none' structurally can't exist here.
        if opp.audience == Audience.school:
            targets = [school]
        elif opp.audience == Audience.university:
            targets = [university]
        else:
            targets = [school, university]  # both

        # Extras go LAST, so if a rate limit hits mid-loop in publish() the
        # audience channels are already out and only the optional leg is lost.
        for chat_id in self._extra_channels(opp):
            # A fat-fingered secret equal to the school or university id would
            # otherwise double-post the same card to that channel.
            if chat_id not in targets:
                targets.append(chat_id)
        return targets

    def _extra_channels(self, opp: Opportunity) -> list[int]:
        """Dedicated channels an opportunity ALSO belongs in.

        Never replaces audience routing — a failure here must not cost the
        school/university post (see the ``if not result.succeeded`` guard in
        publish()). An unset channel is deliberately a silent no-op rather than
        an error: nothing is stranded by it, since the audience channels still
        receive the post either way.

        Reading opp.category/opp.location after a commit is safe —
        create_session_factory sets expire_on_commit=False (src/db/session.py:7).
        """
        chat_id = self._settings.DEST_CHANNEL_ID_HACKATHON
        if not chat_id or opp.category != Category.Hackathon:
            return []
        # The hackathons channel combines BOTH Kazakhstan-local hackathons
        # (attendable in person, no travel) AND online/remote ones (attendable
        # from anywhere, including internationally-organized hackathons) --
        # a KZ student can actually take part in either. A purely in-person
        # hackathon abroad is excluded: neither attendable locally nor online.
        token = match_kazakhstan(opp.location)
        is_online = infer_is_online(opp.location) is True
        if not token and not is_online:
            return []
        # The matched reason, so a misroute is diagnosable from this line alone.
        logger.info(
            "hackathon_channel_routed",
            opp_id=opp.id,
            location=opp.location,
            matched=token or "online",
        )
        return [chat_id]

    async def _send_text(self, opp: Opportunity, bot: Bot, targets: list[int], banner: str,
                         checked_on: date):
        """Image-free send for university-only posts (see _text_only). A text
        message allows 4096 chars, so the caption is never trimmed."""
        result = PublishResult()
        first_sent = None
        for chat_id in targets:
            text = (banner + format_opportunity(opp) + "\n\n"
                    + attribution_footer(self._handle_for(chat_id), checked_on))
            try:
                sent = await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
                first_sent = first_sent or sent
                result.succeeded.append(chat_id)
                await add_reactions(bot, chat_id, sent.message_id, self._telethon_clients)
            except Exception as e:
                logger.exception(
                    "publish_failed_channel", opp_id=opp.id, chat_id=chat_id, error=str(e)
                )
                result.failed.append((chat_id, str(e)))
        logger.info("published_text_only", opp_id=opp.id, targets=targets)
        return result, first_sent

    async def publish(self, opp: Opportunity, bot: Bot) -> PublishResult:
        targets = self._resolve_targets(opp)
        result, first_sent = await self._send_card(opp, bot, targets, banner="")

        # Total failure (nothing sent) → raise so nothing commits and it's retried.
        if not result.succeeded:
            raise PublishError(f"Failed to publish opportunity {opp.id} to any channel")

        # Enough for story.py to later fetch THIS live message's real photo;
        # which channel it came from doesn't matter, every target got the same bytes.
        opp.published_chat_id = first_sent.chat.id
        opp.published_message_id = first_sent.message_id

        # Any success (full OR partial) → mark published so the scheduler won't resend
        # to the channel(s) that already received it.
        opp.status = OpportunityStatus.published
        opp.published_at = datetime.now(tz=timezone.utc).replace(tzinfo=None)
        logger.info(
            "opportunity_published",
            opp_id=opp.id,
            title=opp.title,
            audience=opp.audience.value,
            # category/targets are the only after-the-fact evidence of WHERE a
            # post went, which matters now that routing is no longer a pure
            # function of audience.
            category=opp.category.value if opp.category else None,
            targets=targets,
            succeeded=result.succeeded,
            failed=[c for c, _ in result.failed],
        )
        return result

    async def publish_reminder(self, opp: Opportunity, bot: Bot, days_left: int) -> PublishResult:
        """A second post for an already-published opportunity whose deadline is
        near: same channels and text, a freshly generated image, and a banner.
        Leaves status and the published-message reference alone."""
        banner = f"⏰ <b>{days_left} {'day' if days_left == 1 else 'days'} left to apply!</b>\n\n"
        result, _ = await self._send_card(opp, bot, self._resolve_targets(opp), banner=banner)
        if not result.succeeded:
            raise PublishError(f"Failed to post reminder for opportunity {opp.id} to any channel")
        logger.info(
            "reminder_published",
            opp_id=opp.id,
            days_left=days_left,
            succeeded=result.succeeded,
            failed=[c for c, _ in result.failed],
        )
        return result

    def _handle_for(self, chat_id: int) -> str:
        """Public @handle of a target channel, for its card and caption footer."""
        s = self._settings
        return {
            s.DEST_CHANNEL_ID_SCHOOL: s.SIMURG_HANDLE_SCHOOL,
            s.DEST_CHANNEL_ID_UNIVERSITY: s.SIMURG_HANDLE_UNIVERSITY,
            s.DEST_CHANNEL_ID_HACKATHON: s.SIMURG_HANDLE_HACKATHON,
        }.get(chat_id, s.SIMURG_HANDLE_SCHOOL)

    def _branded(self, img_bytes: bytes, chat_id: int, checked_on: date) -> bytes:
        if not self._settings.ENABLE_CARD_BRANDING:
            return img_bytes
        # Lazy: Pillow is not installed on Vercel, which imports this module.
        from src.publisher.branding import brand_card, hackathons_brand, opportunities_brand

        handle = self._handle_for(chat_id)
        is_hackathons = bool(self._settings.DEST_CHANNEL_ID_HACKATHON) and (
            chat_id == self._settings.DEST_CHANNEL_ID_HACKATHON
        )
        brand = hackathons_brand(handle) if is_hackathons else opportunities_brand(handle)
        return brand_card(img_bytes, brand, checked_on)

    def _text_only(self, targets: list[int]) -> bool:
        """A post bound ONLY for the university channel goes out as plain text:
        no Gemini background, no render. When it also goes to another channel,
        that channel's card is rendered anyway and the university gets it too."""
        university = self._settings.DEST_CHANNEL_ID_UNIVERSITY
        return bool(targets) and all(chat_id == university for chat_id in targets)

    async def _cover(self, opp: Opportunity) -> bytes:
        """The image for this post, made ONCE and reused for every target.

        SIMURG_NEW_POSTS: the source's own photo, else a link's preview image,
        else the phoenix (never fails). Otherwise the Gemini + Playwright card,
        which is expensive and non-deterministic per call."""
        if self._settings.SIMURG_NEW_POSTS:
            from src.publisher.source_cover import source_cover

            img_bytes, origin = await source_cover(opp, self._telethon_clients)
            logger.info("cover_chosen", opp_id=opp.id, origin=origin)
            return img_bytes
        try:
            from src.publisher.image_gen import generate_card
            return await generate_card(opp)
        except Exception as e:
            logger.exception("publish_failed", opp_id=opp.id, error=str(e))
            raise PublishError(f"Failed to render card for opportunity {opp.id}: {e}") from e

    async def _send_card(self, opp: Opportunity, bot: Bot, targets: list[int], banner: str):
        """Make one image (see _cover) and send it, with `banner` + the post text,
        to every target. Returns (PublishResult, first successfully sent message).

        With the generated card, each target gets its own copy branded with
        that channel's wordmark/@handle (source covers go out as they are);
        every caption ends in the matching attribution
        footer ("✓ Checked by Simurg · <date>" + @handle)."""
        checked_on = date.today()

        if self._text_only(targets):
            return await self._send_text(opp, bot, targets, banner, checked_on)

        img_bytes = await self._cover(opp)

        result = PublishResult()
        first_sent = None
        for chat_id in targets:
            handle = self._handle_for(chat_id)
            footer = "\n\n" + attribution_footer(handle, checked_on)
            # format_opportunity trims the About section to fit _CAPTION_LIMIT
            # when possible, so the common case (an overlong description) stays
            # a single message. `caption` keeps the untrimmed text for the rare
            # case where even eligibility/prize/notes alone don't fit — the
            # last-resort follow-up message below.
            caption = banner + format_opportunity(opp) + footer
            photo_caption = banner + format_opportunity(
                opp, max_length=_CAPTION_LIMIT - len(banner) - len(footer)
            ) + footer
            overlong = len(photo_caption) > _CAPTION_LIMIT
            if overlong:
                photo_caption = banner + f"<b>✨ {opp.title or 'Opportunity'}</b>" + footer
            try:
                card = img_bytes if self._settings.SIMURG_NEW_POSTS else self._branded(
                    img_bytes, chat_id, checked_on
                )
                photo = BufferedInputFile(card, filename="card.jpg")
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=photo,
                    caption=photo_caption,
                    parse_mode="HTML",
                )
                if overlong:
                    await bot.send_message(chat_id=chat_id, text=caption, parse_mode="HTML")
                first_sent = first_sent or sent
                result.succeeded.append(chat_id)
                # Cosmetic and best-effort -- add_reactions swallows its own
                # errors, so a reaction failure never turns this into a
                # failed publish.
                await add_reactions(bot, chat_id, sent.message_id, self._telethon_clients)
            except Exception as e:
                logger.exception(
                    "publish_failed_channel", opp_id=opp.id, chat_id=chat_id, error=str(e)
                )
                result.failed.append((chat_id, str(e)))
        return result, first_sent
