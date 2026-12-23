"""Daily news digest for the announcement channel.

Posts one digest a day at 00:00 UTC: a short anchor-style header that pings the
news role, then one plain-text message per debate topic, each carrying that
topic's freshest stories rewritten in plain English with bare source links.

Three constraints shape the design, and all three are Discord's rather than
ours:

* **2,000 characters a message.** Fifteen topics with three or four stories
  each is roughly 27,000 characters, so the digest cannot be one message. One
  message per topic is the natural unit and lands near 1,300-1,800 characters.
* **10 publishes per channel per hour.** Crossposting all fifteen messages
  would fail partway through, so only the header is published. Followers get
  one notification rather than fifteen, which is also what keeps a followed
  channel followed.
* **Push notifications render markdown raw.** A ``#`` heading as the first line
  of the pinged message shows up as a literal ``#`` on a phone, so the header
  is deliberately plain prose.

Embeds are suppressed two ways -- the message flag and angle-bracketed URLs --
because the digest must never sprout a link preview card.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.news_feeds import (
    TOPICS,
    NewsStory,
    TopicSpec,
    collect_pool,
    collect_topic,
    distribute,
    rank_stories,
    hydrate_bodies,
    topic_weight,
)
from utils.search_and_ai import rewrite_news_stories

log = logging.getLogger(__name__)

DISCORD_LIMIT = 2000
# Leave room for the topic heading and a safety margin against a long headline.
TOPIC_BUDGET = 1900

# Rotated so the digest does not open with the same sentence every morning.
# Plain prose on purpose: this is the line a phone notification previews.
_OPENERS: tuple[str, ...] = (
    "Good morning. These are the top stories making news around the world today",
    "Here is your daily briefing — the stories leading the news around the world today",
    "Good morning. Here is what the world is talking about today",
    "Today's headlines, in brief — the stories leading the news around the world",
)


def _fmt_date(when: datetime) -> str:
    # %-d is not portable to Windows, where this bot runs.
    return f"{when.day} {when.strftime('%B %Y')}"


def build_header(role_mention: str, when: datetime, *, topic_count: int,
                 story_count: int, seed: int | None = None) -> str:
    """The pinged message. Plain prose, no markdown heading."""
    rng = random.Random(seed if seed is not None else when.toordinal())
    opener = rng.choice(_OPENERS)
    weekday = when.strftime("%A")
    return (
        f"{role_mention}\n\n"
        f"{opener} — {weekday}, {_fmt_date(when)}.\n"
        f"{story_count} stories across {topic_count} topics, in plain English, with sources."
    )


def _story_block(story: NewsStory, body: str) -> str:
    links = " · ".join(f"<{u}>" for u in [story.url, *story.extra_urls][:3])
    return f"## {story.title}\n{body}\n{links}\n\n"


def render_topic_messages(spec: TopicSpec, stories: list[NewsStory], *,
                          budget: int = TOPIC_BUDGET,
                          max_messages: int = 2) -> list[tuple[str, list[NewsStory]]]:
    """Render one topic as one message, or two when the explanations are long.

    Bodies are full explanations rather than one-line summaries, so three of
    them no longer fit in a single 2,000-character message. Continuing into a
    second message keeps both things the digest is for -- covering the day's
    stories, and explaining each one properly -- instead of trading one away.

    Returns ``(text, stories_included)`` pairs so only stories that actually
    appear get recorded as posted; anything left over stays eligible tomorrow.
    """
    pending = [s for s in stories if (s.best_text or "").strip()]
    if not pending:
        return []

    messages: list[tuple[str, list[NewsStory]]] = []
    index = 0
    while index < len(pending) and len(messages) < max_messages:
        heading = f"# {spec.heading}\n\n" if not messages else f"# {spec.heading} (continued)\n\n"
        out = heading
        used: list[NewsStory] = []
        while index < len(pending):
            story = pending[index]
            body = (story.best_text or "").strip()
            block = _story_block(story, body)
            if len(out) + len(block) > budget:
                if used:
                    break  # carry this story into the next message
                # A single story that overflows an empty message is trimmed
                # rather than dropped, cutting at a sentence end where possible.
                room = budget - len(out) - len(_story_block(story, "")) - 1
                if room < 120:
                    index += 1
                    break
                trimmed = body[:room]
                cut = max(trimmed.rfind(". "), trimmed.rfind("! "), trimmed.rfind("? "))
                if cut > 100:
                    trimmed = trimmed[: cut + 1]
                block = _story_block(story, trimmed.rstrip())
            out += block
            used.append(story)
            index += 1
        if used:
            messages.append((out.rstrip(), used))
        elif not messages:
            break
    return messages


def render_topic_message(spec: TopicSpec, stories: list[NewsStory], *,
                         budget: int = TOPIC_BUDGET) -> tuple[str, list[NewsStory]]:
    """First message for a topic. Retained for callers that want just one."""
    rendered = render_topic_messages(spec, stories, budget=budget, max_messages=1)
    return rendered[0] if rendered else ("", [])


class NewsCog(commands.Cog):
    """Collects, rewrites and posts the daily news digest."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._running = False
        self._last_run_date: str = ""

    async def cog_load(self) -> None:
        self.news_loop.start()

    async def cog_unload(self) -> None:
        self.news_loop.cancel()

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------

    @tasks.loop(minutes=1)
    async def news_loop(self) -> None:
        """Fire once at the configured UTC hour.

        A minute loop with a date guard rather than ``tasks.loop(time=...)``:
        it survives a restart in the middle of the target minute without either
        double-posting or skipping the day.
        """
        cfg = self.bot.config
        if not getattr(cfg, "news_enabled", True) or not cfg.news_channel_id:
            return
        now = datetime.now(timezone.utc)
        if now.hour != getattr(cfg, "news_hour_utc", 0) or now.minute != 0:
            return
        today = now.strftime("%Y-%m-%d")
        if self._last_run_date == today:
            return
        self._last_run_date = today
        try:
            await self.run_digest()
        except Exception:
            log.exception("Daily news digest failed")

    @news_loop.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()
        self._report_schedule()

    def _report_schedule(self) -> None:
        """Say at boot whether the digest can run, and when it next will.

        The loop returns early and silently when it is not configured, so a
        missing NEWS_CHANNEL_ID looked exactly like a working bot that simply
        had nothing to say. It is now stated once at startup.
        """
        cfg = self.bot.config
        problems: list[str] = []
        if not getattr(cfg, "news_enabled", True):
            problems.append("NEWS_ENABLED is false")
        if not cfg.news_channel_id:
            problems.append("NEWS_CHANNEL_ID is not set in .env")
        elif self.bot.get_channel(cfg.news_channel_id) is None:
            problems.append(
                f"channel {cfg.news_channel_id} is not visible to the bot "
                "(check View Channel)"
            )
        if not getattr(cfg, "news_role_id", 0):
            problems.append("NEWS_ROLE_ID is not set, so nobody will be pinged")

        if problems:
            log.warning("Daily news digest will NOT run: %s", "; ".join(problems))
            return

        hour = getattr(cfg, "news_hour_utc", 0)
        now = datetime.now(timezone.utc)
        nxt = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        hours_away = (nxt - now).total_seconds() / 3600
        log.info(
            "Daily news digest armed: posts to channel %s at %02d:00 UTC "
            "(next run in %.1f hours)",
            cfg.news_channel_id, hour, hours_away,
        )

    # ------------------------------------------------------------------
    # The digest
    # ------------------------------------------------------------------

    async def gather(self, *, exclude: set[str], per_topic: int,
                     max_age_hours: int) -> list[tuple[TopicSpec, list[NewsStory]]]:
        """Collect, classify and rewrite. Returns only topics with stories.

        Everything is pulled into one pool and then filed by what the story is
        about, rather than by which feed carried it. A topic left short after
        that gets a targeted search of its own.
        """
        collected: list[tuple[TopicSpec, list[NewsStory]]] = []
        seen: set[str] = set(exclude)

        async with aiohttp.ClientSession() as session:
            try:
                pool = await collect_pool(
                    session, max_age_hours=max_age_hours, exclude_urls=seen
                )
            except Exception as exc:
                log.warning("Building the news pool failed: %s", exc)
                pool = []
            buckets = distribute(pool)
            log.info("News pool: %d stories classified into %d topics",
                     len(pool), len(buckets))

            for spec in TOPICS:
                stories = rank_stories(buckets.get(spec.key, []))[:per_topic]
                if len(stories) < per_topic:
                    # Thin bucket: search specifically for this topic. Normal
                    # for history, philosophy and religion, which no section
                    # feed covers.
                    try:
                        extra = await collect_topic(
                            session, spec, max_age_hours=max_age_hours,
                            want=per_topic - len(stories),
                            exclude_urls=seen | {s.url for s in stories},
                        )
                        stories.extend(extra)
                    except Exception as exc:
                        log.warning("Top-up search for %s failed: %s", spec.key, exc)
                if not stories:
                    log.info("No fresh stories for %s; skipping", spec.key)
                    continue
                try:
                    await hydrate_bodies(session, stories)
                except Exception as exc:
                    log.debug("Body fetch for %s failed: %s", spec.key, exc)
                # Claim these URLs so one story cannot appear under two topics.
                seen.update(s.url for s in stories)
                collected.append((spec, stories))

        for spec, stories in collected:
            await self._rewrite(spec, stories)
        return collected

    async def _rewrite(self, spec: TopicSpec, stories: list[NewsStory]) -> None:
        payload = [
            {
                "id": str(i),
                "title": s.title,
                "material": s.body or s.summary,
            }
            for i, s in enumerate(stories)
            if (s.body or s.summary)
        ]
        if not payload:
            return
        try:
            rewrites = await rewrite_news_stories(self.bot.config, spec.heading, payload)
        except Exception as exc:
            log.warning("Rewrite call for %s failed: %s", spec.key, exc)
            return
        for i, story in enumerate(stories):
            text = rewrites.get(str(i))
            if text:
                story.rewritten = text

    async def run_digest(self, *, channel: discord.abc.Messageable | None = None,
                         announce: bool = True) -> dict[str, int]:
        """Build and post the digest. Returns a small summary for logging."""
        cfg = self.bot.config
        guild_id = cfg.guild_id or 0
        target = channel
        if target is None:
            resolved = self.bot.get_channel(cfg.news_channel_id)
            if resolved is None:
                log.warning("News channel %s not found or not visible to the bot",
                            cfg.news_channel_id)
                return {"topics": 0, "stories": 0}
            target = resolved

        if self._running:
            log.info("News digest already running; skipping this trigger")
            return {"topics": 0, "stories": 0}
        self._running = True
        try:
            exclude = await self.bot.db.get_recent_news_urls(
                guild_id, within_days=getattr(cfg, "news_dedupe_days", 7)
            )
            collected = await self.gather(
                exclude=exclude,
                per_topic=getattr(cfg, "news_stories_per_topic", 4),
                max_age_hours=getattr(cfg, "news_max_age_hours", 24),
            )
            if not collected:
                log.warning("News digest found no fresh stories in any topic")
                return {"topics": 0, "stories": 0}

            # Strongest topic first: most fresh stories, then most recent.
            collected.sort(key=lambda pair: topic_weight(pair[1]), reverse=True)

            rendered: list[tuple[TopicSpec, str, list[NewsStory]]] = []
            for spec, stories in collected:
                for text, used in render_topic_messages(spec, stories):
                    rendered.append((spec, text, used))
            if not rendered:
                return {"topics": 0, "stories": 0}

            total_stories = sum(len(used) for _, _, used in rendered)
            topic_count = len({spec.key for spec, _, _ in rendered})
            header = build_header(
                self._role_mention(),
                datetime.now(timezone.utc),
                topic_count=topic_count,
                story_count=total_stories,
            )

            head_msg = await self._send(target, header)
            # Only the header is published: fifteen crossposts would exceed
            # Discord's limit of ten per channel per hour.
            if announce and head_msg is not None:
                await self._publish(head_msg)

            posted: list[tuple[str, str, str]] = []
            for spec, text, used in rendered:
                sent = await self._send(target, text)
                if sent is not None:
                    posted.extend((s.url, spec.key, s.title) for s in used)
                # Stay well clear of the per-channel send rate limit.
                await asyncio.sleep(1.2)

            await self.bot.db.record_posted_news(guild_id, posted)
            log.info("News digest posted: %d topics, %d stories, %d messages",
                     topic_count, total_stories, len(rendered) + 1)
            return {"topics": topic_count, "stories": total_stories}
        finally:
            self._running = False

    # ------------------------------------------------------------------
    # Discord plumbing
    # ------------------------------------------------------------------

    def _role_mention(self) -> str:
        role_id = getattr(self.bot.config, "news_role_id", 0)
        return f"<@&{role_id}>" if role_id else ""

    async def _send(self, target: discord.abc.Messageable,
                    content: str) -> discord.Message | None:
        try:
            return await target.send(
                content[:DISCORD_LIMIT],
                suppress_embeds=True,
                allowed_mentions=discord.AllowedMentions(
                    roles=True, users=False, everyone=False
                ),
            )
        except discord.HTTPException as exc:
            log.warning("Could not post news message: %s", exc)
            return None

    async def _publish(self, message: discord.Message) -> None:
        """Crosspost the header, if the channel is an announcement channel."""
        channel = message.channel
        if not isinstance(channel, discord.TextChannel) or not channel.is_news():
            return
        try:
            await message.publish()
        except discord.HTTPException as exc:
            # A 429 here means the 10/hour publish budget is spent; the digest
            # itself is already posted, so this is worth a line and nothing more.
            log.warning("Could not publish the news header: %s", exc)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    news_group = app_commands.Group(
        name="news", description="Daily news digest controls."
    )

    @news_group.command(name="run", description="Post the news digest now (admin).")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def news_run(self, interaction: discord.Interaction,
                       announce: bool = True) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.run_digest(announce=announce)
        if not result["stories"]:
            await interaction.followup.send(
                "No digest was posted — no fresh stories were found, or the news "
                "channel is not reachable. Check the logs for which.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            f"Posted **{result['stories']}** stories across "
            f"**{result['topics']}** topics.",
            ephemeral=True,
        )

    async def topic_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Offer the fifteen categories as a picker.

        The parameter was free text with no options, so the only way to learn
        a category's name was to read the source. Discord allows 25 choices
        and all fifteen fit.
        """
        needle = (current or "").casefold()
        return [
            app_commands.Choice(name=spec.heading.title(), value=spec.key)
            for spec in TOPICS
            if not needle or needle in spec.key or needle in spec.heading.casefold()
        ][:25]

    @news_group.command(
        name="preview",
        description="Build one category and show it here without posting (admin).",
    )
    @app_commands.describe(topic="Which category to build. Leave empty for the first one.")
    @app_commands.autocomplete(topic=topic_autocomplete)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def news_preview(self, interaction: discord.Interaction,
                           topic: str | None = None) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        cfg = self.bot.config
        specs = [s for s in TOPICS if topic is None or s.key == topic.casefold()]
        if not specs:
            await interaction.followup.send(
                "Unknown category. Pick one from the list that appears as you "
                "type, or use one of these:\n"
                + ", ".join(f"`{spec.key}`" for spec in TOPICS),
                ephemeral=True,
            )
            return
        async with aiohttp.ClientSession() as session:
            spec = specs[0]
            stories = await collect_topic(
                session, spec,
                max_age_hours=getattr(cfg, "news_max_age_hours", 24),
                want=getattr(cfg, "news_stories_per_topic", 4),
            )
            if stories:
                await hydrate_bodies(session, stories)
        if not stories:
            await interaction.followup.send(
                f"No fresh stories found for **{spec.heading}** right now.",
                ephemeral=True,
            )
            return
        await self._rewrite(spec, stories)
        rendered = render_topic_messages(spec, stories)
        if not rendered:
            await interaction.followup.send("Nothing renderable.", ephemeral=True)
            return
        for text, _used in rendered:
            await interaction.followup.send(
                text[:DISCORD_LIMIT], ephemeral=True, suppress_embeds=True
            )

    @news_group.command(
        name="sources",
        description="Check which news feeds are reachable right now (admin).",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def news_sources(self, interaction: discord.Interaction) -> None:
        """Verify every feed from where the bot actually runs."""
        await interaction.response.defer(ephemeral=True, thinking=True)
        from utils.news_feeds import (
            BBC_FEEDS, NEWS_REGIONS, fetch_bbc_section, fetch_regional_top,
            filter_trusted,
        )
        from utils.news_sources import TRUSTED_SOURCES, region_counts

        lines: list[str] = []
        pool: list[NewsStory] = []
        async with aiohttp.ClientSession() as session:
            for gl, hl in NEWS_REGIONS:
                got = await fetch_regional_top(session, gl, hl)
                kept = filter_trusted(got)
                pool.extend(kept)
                lines.append(f"{'OK  ' if got else 'FAIL'} {gl} edition: "
                             f"{len(got)} items, {len(kept)} from vetted outlets")
            for section in BBC_FEEDS:
                got = await fetch_bbc_section(session, section)
                pool.extend(filter_trusted(got))
                lines.append(f"{'OK  ' if got else 'FAIL'} BBC {section}: {len(got)}")

        spread = region_counts([s.trust_url for s in pool])
        lines.append("")
        lines.append(f"allowlist: {len(set(TRUSTED_SOURCES))} outlets")
        lines.append("coverage by region: " + ", ".join(
            f"{k}={v}" for k, v in sorted(spread.items(), key=lambda kv: -kv[1])
        ))
        body = "\n".join(lines)
        await interaction.followup.send(
            f"**Feed check**\n```\n{body[:1800]}\n```", ephemeral=True
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(NewsCog(bot))
