# Hackathon Watcher

A free, serverless hackathon watcher. It runs entirely on GitHub Actions
cron — no persistent server, no paid services. It fetches listings from 11
sources (`config.SOURCES` is the source of truth — currently Devpost,
dev.events, MLH, Devfolio, reskilll, ETHGlobal, hackathon.com,
allhackathons.com, Hack Club Hackathons, lablab.ai, and mlcontests.json),
deduplicates them, filters for relevance, enriches Devpost items from
their detail page (description, prize breakdown, eligibility, sponsors),
and posts new ones to a Telegram channel.

**Prize gate** (`pipeline/gate.py`): a hackathon is posted only if it has a
cash prize above $0 or a non-cash prize with real value (internship,
interview, funded travel, hardware, cloud credits of $500+). Certificates,
swag and "networking" do not count. Skipped items are logged with the reason
and recorded in `seen.json` with a `skipped` field. `PRIZE_GATE_ENABLED` in
`config.py` turns it off.

**Covers** (`pipeline/cover.py`), no AI generation:
- **A**: the event's own art, posted as it is (its own size and shape, no
  crop, no Simurg band), if it is at least 600 px wide and not logo-shaped
  (aspect 0.5 to 3.0). Never enlarged; very large art is scaled down to
  2048 px.
- **C**: otherwise, the Simurg phoenix cover (`assets/simurg_cover.jpg`) with
  the format, organizer and prize, and the Simurg band. The title is never
  on the image.

To check covers by eye, put a spec in `manual_posts/` (add `image_url` for
cover A) and run `python manual_post.py <spec> --channel @simurg_hackathons
--dry-run --out out/`.

## Setup

### 1. Create the bot

1. Talk to [@BotFather](https://t.me/BotFather) on Telegram, send `/newbot`,
   follow the prompts. You'll get a token like `123456:ABC-DEF...` — this
   is `TELEGRAM_BOT_TOKEN`.
2. Create the Telegram channel you want posts to go to (public or private).
3. Add the bot to the channel as an **administrator** with permission to
   post messages.

### 2. Get the channel's numeric chat id

- If the channel is public, forward any message from it to
  [@userinfobot](https://t.me/userinfobot) — it replies with the chat id
  (looks like `-100XXXXXXXXXX`).
- If private, post a message in the channel, then call
  `https://api.telegram.org/bot<TOKEN>/getUpdates` and read the `chat.id`
  field of the update.

This is `TELEGRAM_CHAT_ID`.

### 3. Add GitHub Secrets

In this repo's Settings → Secrets and variables → Actions, add:

- `HACKATHON_WATCHER_BOT_TOKEN` — the bot token from step 1
- `HACKATHON_WATCHER_CHAT_ID` — the chat id from step 2

(Named with a `HACKATHON_WATCHER_` prefix deliberately, so they can't be
confused with any other bot's secrets in this repo.)

### 4. Seed the state before enabling the cron

Run once, locally, **before** the workflow's first scheduled run — this
prevents the first real run from dumping every hackathon currently live
into the channel at once:

```bash
cd hackathon-watcher
pip install -r requirements.txt
python main.py --seed
git add state/seen.json
git commit -m "hackathon-watcher: seed initial state"
git push
```

### 5. Images

Covers need no key (see **Covers** above). AI cover generation via Gemini is
still in `pipeline/image_gen.py` but off (`IMAGE_GEN_ENABLED = False`).

### 6. Enable the workflow

The workflow (`.github/workflows/hackathon-check.yml`) runs every 3 hours
and on manual dispatch. Nothing else to enable — it starts running once
merged to the default branch, and only *new* hackathons (not seeded ones)
get posted.

### 7. Simurg branding (links, footer, cards)

- **Branded links.** The post title links to `SIMURG_PUBLIC_BASE_URL/<slug>`
  (default: the Vercel domain). Slugs are minted by `pipeline/links.py` and
  stored in Neon's `short_links` table (migration `0010`); the Vercel function
  (`api/index.py`) answers `302` to the organizer URL with
  `utm_source/utm_medium/utm_campaign` appended. Needs the `DATABASE_URL`
  secret — without it posts link straight to the organizer, as before.
- **Footer.** Every post ends with `✓ Checked by Simurg · <date>` and
  `@simurg_hackathons` (`SIMURG_CHANNEL_HANDLE`).
- **Cards.** `pipeline/branding.py` overlays the logo, wordmark, handle,
  check line and a faint diagonal watermark on every image. Swap the logo by
  replacing `assets/simurg_mark.png` or pointing `SIMURG_LOGO_PATH` elsewhere;
  `SIMURG_CARD_BRANDING=0` turns it off.
- **Descriptions** always end on a complete sentence (`pipeline/description.py`).

## CLI

```
python main.py [options]

-r, --resources NAME [NAME...]  run only these sources
-n, --dry-run                   fetch/dedup/filter, print, persist nothing
-l, --limit N                   cap items processed per source
-f, --force                     ignore seen.json, re-process everything
    --seed                      populate seen.json without posting
    --no-enrich                 skip the detail-page enrichment step
    --no-image-gen              skip Gemini fallback image generation
    --match TEXT                only titles containing TEXT (with -f: re-post one)
```

Examples:

```bash
python main.py --dry-run                     # see what would post, right now
python main.py -r devpost mlh -n -l 5         # debug two sources, capped
python main.py --seed                         # one-time backlog seed
```

## Adding a source

Write `sources/<name>.py` with a class implementing `Source.fetch() ->
list[Hackathon]` (see `sources/base.py`), then add one entry to
`config.SOURCES`:

```python
"myname": {"module": "sources.myname", "priority": 6, "enabled": True},
```

`priority` breaks dedup ties (lower wins). No other file needs to change —
`main.py` resolves sources dynamically.

## Configuration

All tunables live in `config.py`: filter thresholds (`ONLINE_ONLY`,
`STILL_OPEN`, `MIN_PRIZE`, `EXCLUDE_THEMES`, `INCLUDE_THEMES`),
`MAX_POSTS_PER_RUN`, per-source settings, HTTP timeout/retry knobs,
enrichment (`ENRICH_ENABLED`, `ENRICH_TIMEOUT_TOTAL`), and image
generation (`IMAGE_GEN_ENABLED`, `GEMINI_IMAGE_MODEL`,
`IMAGE_GEN_RETRY_SCHEDULE`).

## Tests

```bash
cd hackathon-watcher
pytest tests/
```

Parser tests run against saved HTML/JSON fixtures in `tests/fixtures/`, so
selector rot on the live sites shows up in CI without a network call.
