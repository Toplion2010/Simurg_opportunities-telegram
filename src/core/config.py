from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Telegram Bot
    BOT_TOKEN: str
    ADMIN_IDS: list[int] = []

    # Telethon userbot
    TELETHON_API_ID: int
    TELETHON_API_HASH: str
    TELETHON_SESSION: str = "simurg"
    # Portable session for hosts with an ephemeral filesystem (Railway et al.), where
    # the .session file would be wiped on redeploy and startup would then block forever
    # waiting for a login code. Takes precedence over the file when set.
    # Generate with: python -m scripts.export_session_string
    TELETHON_SESSION_STRING: str = ""

    # Optional second personal account, used ONLY to react to published posts
    # (never to fetch source channels) -- an extra engagement reaction
    # alongside the primary userbot's. Unset = feature off, no second
    # reaction. Same API_ID/API_HASH app, a different account's session.
    # Generate with: TELETHON_SESSION=<name> python -m scripts.export_session_string
    TELETHON_SESSION_STRING_2: str = ""
    TELETHON_SESSION_2: str = "simurg2"

    # Destination channels — audience-based routing (school vs university)
    DEST_CHANNEL_ID_SCHOOL: int
    DEST_CHANNEL_ID_UNIVERSITY: int
    # Category-based routing, layered ON TOP of the audience channels above: a
    # Kazakhstan hackathon also goes here (src/publisher/sender.py). 0 = off,
    # and a sentinel default rather than a bare int because botcheck.yml and
    # vercelcheck.yml boot Settings() with fake env that has no such variable.
    DEST_CHANNEL_ID_HACKATHON: int = 0

    # LLM — Groq (primary) or OpenAI-compatible
    GROQ_API_KEY: str = ""
    # Groq deprecated its Llama chat models outright (llama-3.3-70b-versatile
    # 404s as of 2026-08-17 -- "does not exist or you do not have access to
    # it"). openai/gpt-oss-120b is the closest available replacement: still
    # supports json_mode/structured_outputs like the extractor needs, similar
    # capability tier to a 70B model. Verified via GET /v1/models against the
    # live key -- see run 32148224763.
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    # Comma-separated, tried when GROQ_MODEL is out of quota or errors. Groq's
    # free limits are per model (100 requests and 200k tokens a day each, read
    # from the live API 2026-12-24), so this roughly doubles daily capacity.
    GROQ_FALLBACK_MODELS: str = "openai/gpt-oss-20b"
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"

    # OpenAI — used only for embeddings when ENABLE_EMBEDDING_DEDUP=true
    OPENAI_API_KEY: str = ""
    OPENAI_EMBED_MODEL: str = "text-embedding-3-small"

    # Gemini — live per-post card background generation (image_gen.py)
    GEMINI_API_KEY: str = ""
    # Cheapest image model first ($0.0336/image vs $0.039 for 2.5-flash-image).
    GEMINI_IMAGE_MODEL: str = "gemini-3.1-flash-lite-image"
    # Tried in order when the primary returns 503/429. Congestion is per-model,
    # so a sibling usually answers instantly while the primary is saturated.
    # gemini-3-pro-image is deliberately absent: at $0.134-$0.24/image it costs
    # 3.4-6x the primary, and it was being reached on every 4th retry.
    GEMINI_IMAGE_FALLBACK_MODELS: str = (
        "gemini-2.5-flash-image,gemini-3.1-flash-image"
    )
    # Emergency brake for the per-post background generation. Separate from
    # GEMINI_API_KEY so image spend can be stopped without also disabling
    # ENABLE_IMAGE_ANALYSIS below, which reads the same key.
    ENABLE_LIVE_BACKGROUND: bool = True
    # Text extraction fallback once every Groq model is out. The per-run cap
    # bounds spend, since this key may be on a billed project. 0 turns it off.
    GEMINI_EXTRACT_MODELS: str = "gemini-3.5-flash-lite"
    GEMINI_EXTRACT_MAX_PER_RUN: int = 20
    # Gemini vision — reads text/details out of a post's attached poster image so
    # facts shown only on the image (e.g. a prize amount) reach the extractor.
    # gemini-flash-latest was overloaded for most posters in December 2026
    # (20 read, 80+ failed) and hangs for 30s when it is, so it is the backup.
    GEMINI_VISION_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_VISION_FALLBACK_MODELS: str = "gemini-flash-latest"
    ENABLE_IMAGE_ANALYSIS: bool = True

    # Database
    DATABASE_URL: str
    DATABASE_POOL_SIZE: int = 10

    # Redis
    REDIS_URL: str = "redis://redis:6379/0"
    DEDUP_TTL_SECONDS: int = 2_592_000  # 30 days

    # Processing — batch runs 5x/day. Value is UTC hours (comma-separated, apscheduler
    # cron field syntax). Default below = 6,10,14,18,22 Astana time (GMT+5) converted to UTC.
    PROCESSOR_CRON_HOURS: str = "1,5,9,13,17"
    # Pause between messages so a backlog doesn't exhaust the LLM provider's rate
    # limit — Groq's free tier 429s long before the extractor's own retry can help.
    # Groq free tier caps tokens-per-minute at 12k; one extraction costs ~2.5k, so
    # anything under ~13s/message starts hitting 429s mid-run.
    LLM_THROTTLE_SECONDS: float = 15.0
    # Messages processed per run. Two Groq models at 200k tokens/day each and
    # ~2.6k tokens per extraction is ~150 messages/day, and GitHub actually
    # starts 2-3 of the 5 scheduled runs. A run that hits the quota early stops
    # and leaves the rest queued. ~18s each, so 60 is ~18 min of batch.yml's 90.
    MAX_MESSAGES_PER_RUN: int = 60
    # Stop starting new messages after this long. Cursors are only saved when
    # the loop ends, so a run killed by batch.yml's 90-minute timeout would
    # lose its progress and repeat the same work next time.
    MAX_PROCESSING_SECONDS: int = 3000
    PUBLISHER_POLL_SECONDS: int = 60

    # Background library
    BACKGROUNDS_DIR: str = "backgrounds"
    BACKGROUND_REFRESH_SECONDS: int = 300
    BACKGROUND_HISTORY_SIZE: int = 20

    # Web collector — scraped opportunity catalogs (src/collector/web/).
    # A second collector KIND alongside Telegram; see src/collector/web/README
    # notes in base.py for the source contract.
    #
    # Items per run, per source. Deliberately small: ExtracurricularHub alone
    # has ~1,760 listings, and a full first pass at this rate takes ~48 days.
    # That is the point — it keeps the admin queue reviewable and means a bad
    # parse costs 40 junk rows, not 1,760. Raise it via the workflow's --limit
    # input for a one-off backfill once the parse looks right.
    WEB_MAX_ITEMS_PER_RUN: int = 40
    # Pause between detail-page fetches. These are small, volunteer-run sites.
    WEB_FETCH_SLEEP_SECONDS: float = 1.0
    WEB_REQUEST_TIMEOUT_SECONDS: float = 20.0
    WEB_REQUEST_RETRIES: int = 2
    # sirel.org returns 403 to a default library user-agent and 200 to a browser
    # one, so this has to look like a browser — but it still names the project
    # and a contact URL, because an aggregator that identifies itself is what
    # keeps this legible to the sites as traffic rather than as an attack.
    WEB_USER_AGENT: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 "
        "(+https://t.me/simurg_opportunities; student-opportunity aggregator)"
    )
    # A paid in-person program is admitted anyway when the fee is at or below
    # this (USD) — the "or a small fee" limb of the admission rule.
    WEB_SMALL_FEE_USD: float = 50.0
    # Above that fee, one extra request to the opportunity's OWN site decides
    # it, because the catalogs are prose-free and never mention aid: across 45
    # real listings ZERO contained funding language, while 6 of 6 of the items
    # this filter had rejected turned out to offer a scholarship or need-based
    # aid on their official page. Bounded per run — it is a request each.
    WEB_FUNDING_CHECK_MAX_PER_RUN: int = 15
    # OFF by default and it must stay that way without a token budget attached.
    # Groq's free tier is ~100k tokens/day and already near ~87k; routing even
    # the admitted subset of ~1,900 catalog items through extractor.py would
    # starve the Telegram pipeline, which is the core product. Web sources are
    # structured enough to build a DTO deterministically (see to_dto.py).
    WEB_INGEST_USE_LLM: bool = False

    # Daily digest (src/routines/daily_digest.py) — surfaces the best pending
    # opportunities once a day instead of leaving the whole queue to manual
    # browsing. Score is src/core/scoring.py's 0-100 across six axes
    # (affordability, attendance-ability, selectivity, prestige, topic fit,
    # output value — see that module's docstring). Recalibrated for that
    # rubric's real distribution: across the live pending backlog the median
    # was 33, the 90th percentile 46, and the max 66 — the old 90/95
    # thresholds (calibrated for the previous 3-axis scorer) were
    # unreachable and would have silently starved the digest.
    DIGEST_MIN_SCORE: int = 40
    # Pending items scoring below this are left out of the bot's queue screens.
    # Hidden, never rejected: 0 brings them all back. Of ~380 admin approvals
    # on the current scale only one scored under 30 (2026-12-25), while ~1,470
    # of 3,149 pending rows did. Unrated items always show.
    QUEUE_MIN_SCORE: int = 30
    # The "⏰ Closing Soon" queue: pending items whose deadline (or event, if
    # there's no deadline) is at most URGENT_DAYS away. They leave the other
    # queues, and URGENT_EXTRA_POSTS of them a day may publish on top of
    # DAILY_PUBLISH_CAP. Each one is another billed image.
    URGENT_DAYS: int = 2
    URGENT_MIN_SCORE: int = 40
    URGENT_EXTRA_POSTS: int = 2
    # 60 -> 75: only clearly strong opportunities skip human review now. A day
    # with none still auto-posts its single best candidate if it clears
    # DAILY_PICK_MIN_SCORE, so the channel isn't left silent.
    AUTO_APPROVE_SCORE: int = 75
    DAILY_PICK_MIN_SCORE: int = 60
    DAILY_DIGEST_SIZE: int = 5
    # Telegram Stories on the channels (src/publisher/story.py). Off until the
    # channels reach boost level 1: Telegram refuses channel stories with
    # BOOSTS_REQUIRED before that, so every attempt just failed and alerted.
    # While off, the 📸 Story button says so and nothing is queued.
    ENABLE_STORIES: bool = False
    # A published hackathon whose prize pool reaches this (rough USD
    # conversion, src/core/prize.py) gets a Telegram Story automatically.
    AUTO_STORY_PRIZE_USD: int = 5000
    # A second "N days left" post, with a fresh image, for strong programs
    # nearing their deadline (src/publisher/reminders.py). The cap bounds the
    # extra Gemini image spend per day.
    REMINDER_MIN_SCORE: int = 70
    REMINDER_DAYS_BEFORE: int = 14
    DAILY_REMINDER_CAP: int = 2
    # Ceiling on actual channel posts per day, enforced in
    # publisher/scheduler.py regardless of whether a row was auto-approved
    # today or approved manually on an earlier day.
    #
    # 10 -> 5: ten posts a day was more than the channel wanted to read and
    # each post is a billed Gemini image generation, so the cap is also the
    # main lever on spend. The backlog this leaves is no longer arbitrary --
    # scheduler.py now orders the due list soonest-deadline-first, so the five
    # that go out are the five closest to closing, and the rest wait.
    DAILY_PUBLISH_CAP: int = 5

    # Branded redirects (api/index.py, GET /<slug>). The public base URL itself
    # is only needed by whoever WRITES links (hackathon-watcher); the redirect
    # side just answers whatever host it is served on, so moving to a custom
    # domain later is a DNS + watcher env change, nothing here.
    SIMURG_UTM_SOURCE: str = "simurg_hackathons"
    SIMURG_UTM_MEDIUM: str = "telegram"
    # Where an unknown / unresolvable slug lands instead of a bare 404.
    SIMURG_REDIRECT_FALLBACK_URL: str = "https://t.me/simurg_hackathons"

    # Per-channel branding on published cards and the caption footer
    # (src/publisher/branding.py, sender._send_card). Public @handles of the
    # channels behind DEST_CHANNEL_ID_*; the wordmark is derived from them.
    SIMURG_HANDLE_SCHOOL: str = "@simurg_opportunities"
    SIMURG_HANDLE_UNIVERSITY: str = "@Simurg_Opportunities_University"
    SIMURG_HANDLE_HACKATHON: str = "@simurg_hackathons"
    ENABLE_CARD_BRANDING: bool = True
    # Post covers come from the source (its Telegram photo, else a link's
    # preview image, else the plain phoenix) instead of the Gemini/Playwright
    # card, and go out unbranded. See src/publisher/source_cover.py.
    # Set SIMURG_NEW_POSTS=0 to bring the generated card back.
    SIMURG_NEW_POSTS: bool = True

    # Feature flags
    ENABLE_EMBEDDING_DEDUP: bool = False
    SIMILARITY_THRESHOLD: float = 0.92

    # Environment
    ENVIRONMENT: str = "production"
    LOCAL_DEV: bool = False  # set to true to use fakeredis (no Redis server needed)

    @field_validator("ADMIN_IDS", mode="before")
    @classmethod
    def parse_admin_ids(cls, v: str | list) -> list[int]:
        if isinstance(v, list):
            return v
        import json
        return json.loads(v)

    @field_validator("DEST_CHANNEL_ID_HACKATHON", mode="before")
    @classmethod
    def blank_channel_to_off(cls, v: str | int | None) -> str | int:
        # A missing ${{ secrets.X }} expands to the EMPTY STRING in GitHub
        # Actions and the env var is still set, so pydantic gets int("") and
        # Settings() raises at boot — killing every batch and drain run, not
        # just this feature. Coerce blank back to the "off" sentinel so the
        # workflow env lines can merge before the secret exists.
        if v is None or (isinstance(v, str) and not v.strip()):
            return 0
        return v

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def force_async_driver(cls, v: str) -> str:
        # Managed hosts (Neon, Supabase, Railway, Heroku) inject a plain
        # postgresql:// URL, which SQLAlchemy resolves to the sync psycopg2 driver
        # and then rejects under create_async_engine.
        if v.startswith("postgres://"):
            v = v.replace("postgres://", "postgresql+asyncpg://", 1)
        elif v.startswith("postgresql://"):
            v = v.replace("postgresql://", "postgresql+asyncpg://", 1)

        if "+asyncpg" not in v or "?" not in v:
            return v

        # asyncpg takes none of libpq's query params: sslmode=require (Neon's
        # default) raises TypeError at connect time. Translate it to the driver's
        # own `ssl` arg and drop the rest.
        base, _, query = v.partition("?")
        keep: list[str] = []
        for part in query.split("&"):
            if not part:
                continue
            key, _, value = part.partition("=")
            if key == "sslmode":
                if value not in ("disable", "allow"):
                    keep.append("ssl=require")
            elif key in ("channel_binding", "options", "target_session_attrs"):
                continue  # libpq-only, unsupported by asyncpg
            else:
                keep.append(part)

        return f"{base}?{'&'.join(keep)}" if keep else base
