"""Daily news digest for the announcement channel.

Posts one digest a day at 00:00 UTC: a short anchor-style header that pings the
news role, then one or two plain-text messages per debate topic, each carrying
that topic's biggest stories rewritten in plain English with bare source links.

How a story gets in: more than a hundred outlets are read through their own
feeds, stories about the same event are put together, and the events that most
newsrooms carry lead their topic. An AI model has the last word on what is big
and which topic it belongs to.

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
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.news_events import Event, looks_posted, words_of
from utils.news_feeds import (
    TOPICS,
    News,
    NewsStory,
    TopicSpec,
    file_events,
    find_events,
    news_session,
    read_news,
    topic_weight,
    write_out,
)
from utils.news_sources import outlet_key, region_counts, source_name
from utils.search_and_ai import choose_news_events, rewrite_news_stories

log = logging.getLogger(__name__)

DISCORD_LIMIT = 2000
# Leave room for the topic heading and a safety margin against a long headline.
TOPIC_BUDGET = 1900

# Reading a hundred outlets and writing sixty explanations takes a while, most
# of it waiting for the AI account's limit per minute. The digest is prepared
# this long before it is due, so that it still arrives on the hour.
PREPARE_AHEAD = timedelta(minutes=25)
# How long after the hour it may still wait for the AI.
LATEST = timedelta(minutes=10)
# How many events per topic the model can choose from, and how many it names
# beyond what is needed, for stories that turn out to have no text.
SHORTLIST, SPARE = 9, 2
# Several previews in a row read the feeds once.
KEEP_NEWS_SECONDS = 600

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


MOST_LINKS = 3


def _story_block(story: NewsStory, body: str, links_shown: int = MOST_LINKS) -> str:
    sources = [(story.source, story.url), *((source_name(url), url) for url in story.extra_urls)][:links_shown]
    links = " · ".join(f"{name} <{url}>" for name, url in sources)
    return f"## {story.title}\n{body}\nSource{'s' if len(sources) > 1 else ''}: {links}\n\n"


def render_topic_messages(spec: TopicSpec, stories: list[NewsStory], *,
                          budget: int = TOPIC_BUDGET,
                          max_messages: int = 2) -> list[tuple[str, list[NewsStory]]]:
    """Render one topic as one message, or two when the explanations are long.

    Bodies are full explanations rather than one-line summaries, so three of
    them no longer fit in a single 2,000-character message. Continuing into a
    second message keeps both things the digest is for -- covering the day's
    stories, and explaining each one properly -- instead of trading one away.
    When they do not all fit into that, the links to further outlets give way.

    Returns ``(text, stories_included)`` pairs so only stories that actually
    appear get recorded as posted; anything left over stays eligible tomorrow.
    """
    pending = [s for s in stories if (s.best_text or "").strip()]
    messages: list[tuple[str, list[NewsStory]]] = []
    for links_shown in range(MOST_LINKS, 0, -1):
        messages = _lay_out(spec, pending, budget, max_messages, links_shown)
        if sum(len(used) for _text, used in messages) == len(pending):
            break
    return messages


def _lay_out(spec: TopicSpec, pending: list[NewsStory], budget: int, max_messages: int,
             links_shown: int) -> list[tuple[str, list[NewsStory]]]:
    messages: list[tuple[str, list[NewsStory]]] = []
    index = 0
    while index < len(pending) and len(messages) < max_messages:
        heading = f"# {spec.heading}\n\n" if not messages else f"# {spec.heading} (continued)\n\n"
        out = heading
        used: list[NewsStory] = []
        while index < len(pending):
            story = pending[index]
            body = (story.best_text or "").strip()
            block = _story_block(story, body, links_shown)
            if len(out) + len(block) > budget:
                if used:
                    break  # carry this story into the next message
                # A single story that overflows an empty message is trimmed
                # rather than dropped, cutting at a sentence end where possible.
                room = budget - len(out) - len(_story_block(story, "", links_shown)) - 1
                if room < 120:
                    index += 1
                    break
                trimmed = body[:room]
                cut = max(trimmed.rfind(". "), trimmed.rfind("! "), trimmed.rfind("? "))
                if cut > 100:
                    trimmed = trimmed[: cut + 1]
                block = _story_block(story, trimmed.rstrip(), links_shown)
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


def next_posting(now: datetime, hour: int) -> datetime:
    """When the next digest is due. During the due minute itself, that is now."""
    due = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return due if now < due + timedelta(minutes=1) else due + timedelta(days=1)


class NewsCog(commands.Cog):
    """Collects, rewrites and posts the daily news digest."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._running = False
        self._last_run_date: str = ""
        self._news: tuple[float, News] | None = None

    async def cog_load(self) -> None:
        self.news_loop.start()

    async def cog_unload(self) -> None:
        self.news_loop.cancel()

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------

    @tasks.loop(minutes=1)
    async def news_loop(self) -> None:
        """Prepare the digest shortly before the configured UTC hour, and post it then.

        A minute loop with a date guard rather than ``tasks.loop(time=...)``:
        it survives a restart in the middle of the target minute without either
        double-posting or skipping the day.
        """
        cfg = self.bot.config
        if not getattr(cfg, "news_enabled", True) or not cfg.news_channel_id:
            return
        now = datetime.now(timezone.utc)
        due = next_posting(now, getattr(cfg, "news_hour_utc", 0))
        day = due.strftime("%Y-%m-%d")
        if due - now > PREPARE_AHEAD or self._last_run_date == day:
            return
        self._last_run_date = day
        try:
            await self.run_digest(due=due)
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

    async def gather(self, *, exclude: set[str], per_topic: int, max_age_hours: int,
                     posted_titles: list[str] | None = None, only: TopicSpec | None = None,
                     deadline: float = 0.0) -> list[tuple[TopicSpec, list[NewsStory]]]:
        """Find the day's biggest news per topic and write it out.

        Returns only topics with stories. ``deadline`` is until when it may
        wait for the AI account's limit; without one it does not wait.
        """
        specs = [only] if only else list(TOPICS)
        collected: list[tuple[TopicSpec, list[NewsStory]]] = []
        async with news_session() as session:
            news = await self._read_news(session, max_age_hours)

            def sort_out() -> dict[str, list[Event]]:
                posted = [set(words_of(title)) for title in posted_titles or ()]
                events = [event for event in find_events(news, exclude_urls=exclude)
                          if not looks_posted(event.lead().title, posted)]
                return file_events(events, max_age_hours=max_age_hours)

            # Some thousand stories take a second or two, in which the bot must stay responsive.
            filed = await asyncio.to_thread(sort_out)
            log.info("News filed: %s", ", ".join(f"{key} {len(found)}" for key, found in filed.items()) or "none")

            chosen = await self._choose(
                {spec.key: filed[spec.key] for spec in specs if spec.key in filed},
                want=per_topic + SPARE, deadline=deadline,
            )
            quoted: Counter[str] = Counter()
            for spec in specs:
                stories = await self._write_topic(session, chosen.get(spec.key, []), per_topic, quoted)
                if stories:
                    collected.append((spec, stories))
                else:
                    log.info("No fresh stories for %s; skipping", spec.key)

        for spec, stories in collected:
            await self._rewrite(spec, stories, deadline)
        return collected

    async def _read_news(self, session: aiohttp.ClientSession, max_age_hours: int) -> News:
        if self._news is None or time.monotonic() - self._news[0] > KEEP_NEWS_SECONDS:
            self._news = (time.monotonic(), await read_news(session, max_age_hours=max_age_hours))
        return self._news[1]

    async def _choose(self, filed: dict[str, list[Event]], *, want: int, deadline: float) -> dict[str, list[Event]]:
        """The biggest events per topic, chosen by the model or else by coverage."""
        numbered: dict[str, Event] = {}
        listed: dict[str, list[tuple[str, int, str]]] = {}
        for topic, events in filed.items():
            for event in events[:SHORTLIST]:
                name = f"e{len(numbered) + 1}"
                numbered[name] = event
                listed.setdefault(topic, []).append((name, event.size, event.lead().title))
        chosen = await choose_news_events(self.bot.config, listed, want=want, deadline=deadline)
        if chosen is None:
            return {topic: events[:want] for topic, events in filed.items()}
        return {topic: [numbered[name] for name in names] for topic, names in chosen.items()}

    async def _write_topic(self, session: aiohttp.ClientSession, events: list[Event], per_topic: int,
                           quoted: Counter[str]) -> list[NewsStory]:
        """The first events that have something to say, quoting as many different outlets as possible."""
        leads: list[NewsStory] = []
        for event in events:
            lead = event.lead(quoted)
            others = event.others(lead, 2, quoted)
            quoted.update(outlet_key(story.source) for story in (lead, *others))
            lead.extra_urls, lead.carried_by = [story.url for story in others], event.size
            leads.append(lead)
        ready = await asyncio.gather(
            *(write_out(session, event, lead) for event, lead in zip(events, leads)), return_exceptions=True
        )
        return [lead for lead, ok in zip(leads, ready) if ok is True][:per_topic]

    async def _rewrite(self, spec: TopicSpec, stories: list[NewsStory], deadline: float = 0.0) -> None:
        payload = [
            {"id": str(i), "title": s.title, "material": s.best_material}
            for i, s in enumerate(stories) if s.best_material
        ]
        if not payload:
            return
        try:
            rewrites = await rewrite_news_stories(self.bot.config, spec.heading, payload, deadline=deadline)
        except Exception as exc:
            log.warning("Rewrite call for %s failed: %s", spec.key, exc)
            return
        for i, story in enumerate(stories):
            text = rewrites.get(str(i))
            if text:
                story.rewritten = text

    async def run_digest(self, *, channel: discord.abc.Messageable | None = None,
                         announce: bool = True, due: datetime | None = None) -> dict[str, int]:
        """Build and post the digest, at ``due`` if that is still ahead.

        Returns a small summary for logging.
        """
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
            posted_before = await self.bot.db.get_recent_news(
                guild_id, within_days=getattr(cfg, "news_dedupe_days", 7)
            )
            collected = await self.gather(
                exclude=set(posted_before),
                posted_titles=list(posted_before.values()),
                per_topic=getattr(cfg, "news_stories_per_topic", 4),
                max_age_hours=getattr(cfg, "news_max_age_hours", 24),
                deadline=((due or datetime.now(timezone.utc)) + LATEST).timestamp(),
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

            if due is not None:
                await discord.utils.sleep_until(due)
            total_stories = sum(len(used) for _, _, used in rendered)
            topic_count = len({spec.key for spec, _, _ in rendered})
            header = build_header(
                self._role_mention(),
                max(datetime.now(timezone.utc), due) if due else datetime.now(timezone.utc),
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
                    posted.extend((url, spec.key, s.title) for s in used for url in (s.url, *s.extra_urls))
                # Stay well clear of the per-channel send rate limit.
                await asyncio.sleep(1.2)

            await self.bot.db.record_posted_news(guild_id, posted)
            log.info("News digest posted: %d topics, %d stories, %d messages",
                     topic_count, total_stories, len(rendered) + 1)
            return {"topics": topic_count, "stories": total_stories}
        finally:
            self._running = False
            self._news = None  # some thousand stories, not needed until tomorrow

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
        spec = specs[0]
        collected = await self.gather(
            exclude=set(), only=spec, per_topic=getattr(cfg, "news_stories_per_topic", 4),
            max_age_hours=getattr(cfg, "news_max_age_hours", 24), deadline=time.time() + 180,
        )
        if not collected:
            await interaction.followup.send(
                f"No fresh stories found for **{spec.heading}** right now.",
                ephemeral=True,
            )
            return
        stories = collected[0][1]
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
        async with news_session() as session:
            news = await read_news(session, max_age_hours=getattr(self.bot.config, "news_max_age_hours", 24))
        self._news = (time.monotonic(), news)
        await interaction.followup.send(sources_report(news), ephemeral=True, suppress_embeds=True)


def sources_report(news: News) -> str:
    """Which outlets answered, and which feeds did not."""
    working = [feed for feed in news.feeds if not feed.problem]
    broken = [feed for feed in news.feeds if feed.problem]
    outlets = {feed.outlet for feed in working}
    silent = sorted({feed.outlet for feed in broken} - outlets)
    spread = region_counts([story.url for story in news.stories])
    lines = [
        f"**{len(outlets)} outlets answered**, through {len(working)} of {len(news.feeds)} feeds, "
        f"with {len(news.stories)} stories from the last days.",
        f"Google News answered on {news.google_pages} pages about which stories are carried widely.",
        "By region: " + ", ".join(
            f"{region} {count}" for region, count in sorted(spread.items(), key=lambda pair: -pair[1])
        ),
    ]
    if silent:
        lines.append(f"Outlets with no working feed: {', '.join(silent)}")
    if broken:
        lines.append("Feeds that did not work (they are skipped):")
    text = "\n".join(lines)
    for feed in broken:
        line = f"\n- {feed.outlet}: {feed.problem} <{feed.url}>"
        if len(text) + len(line) > DISCORD_LIMIT - 40:
            text += "\n- and more"
            break
        text += line
    return text


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(NewsCog(bot))
