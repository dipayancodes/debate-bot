"""Topic generation (/topic), suggestion review, and automatic Daily/Weekly topic scheduler."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.embeds import Colors, make_embed
from utils.mod_actions import post_bot_log
from utils.resolvers import resolve_channel, resolve_role
from utils.search_and_ai import (
    ALL_TOPIC_CATEGORIES,
    generate_balanced_topic,
    resolve_topic_forum_name,
    run_ai_debate_tool,
)

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.topics")

WEEKLY_TABS: dict[str, str] = {
    "main": "Main Discussion",
    "for": "Argue For",
    "against": "Argue Against",
    "evidence": "Evidence and Sources",
    "questions": "Questions and Clarifications",
}

_THREAD_LOCKS: dict[str, asyncio.Lock] = {}
_BUTTON_COOLDOWNS: dict[tuple[int, str], float] = {}


def _check_button_cooldown(user_id: int, key: str, seconds: float = 5.0) -> bool:
    now = time.monotonic()
    last = _BUTTON_COOLDOWNS.get((user_id, key), 0.0)
    if (now - last) < seconds:
        return False
    _BUTTON_COOLDOWNS[(user_id, key)] = now
    return True


def _build_topic_embed(data: dict[str, Any], category: str, *, title_prefix: str = "💡 Topic") -> discord.Embed:
    live_tag = "🌐 Live Web Sources" if data.get("is_live") else "🧠 Background Reference (Not Live)"
    embed = make_embed(
        title=f"{title_prefix}: {data['motion'][:220]}",
        description=data.get("background", ""),
        color=Colors.PRIMARY,
        footer=f"Category: {category} • {data.get('difficulty', 'intermediate').title()} • {data.get('suggested_format', 'Oxford')} • {live_tag}",
    )
    args_for = data.get("args_for") or []
    args_against = data.get("args_against") or []
    if args_for:
        embed.add_field(
            name="🟢 Strongest Arguments FOR",
            value="\n".join(f"• {a}" for a in args_for[:3])[:1000],
            inline=True,
        )
    if args_against:
        embed.add_field(
            name="🔴 Strongest Arguments AGAINST",
            value="\n".join(f"• {a}" for a in args_against[:3])[:1000],
            inline=True,
        )
    terms = data.get("key_terms") or []
    if terms:
        embed.add_field(name="📚 Key Terms", value=", ".join(terms[:6]), inline=False)
    sources = data.get("sources") or []
    if sources:
        src_lines = [
            f"• [{s.get('title', 'Source')[:60]}]({s['url']}) *(retrieved {s.get('date', '')})*"
            for s in sources[:4]
            if s.get("url")
        ]
        if src_lines:
            embed.add_field(name="🔗 Sources", value="\n".join(src_lines)[:1000], inline=False)
    return embed


async def _create_or_join_topic_thread(
    interaction: discord.Interaction,
    *,
    schedule_kind: str,
    tab_key: str,
    thread_title: str,
    welcome_text: str,
    topic_id: int,
) -> None:
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return
    if not _check_button_cooldown(interaction.user.id, f"{schedule_kind}:{tab_key}"):
        await interaction.response.send_message("Please wait a few seconds before clicking again.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    bot: DebateBot = interaction.client  # type: ignore[assignment]
    lock_key = f"{interaction.guild.id}:{schedule_kind}:{tab_key}"
    lock = _THREAD_LOCKS.setdefault(lock_key, asyncio.Lock())

    async with lock:
        sched = await bot.db.get_topic_schedule(interaction.guild.id, schedule_kind)
        thread_ids: dict[str, int] = json.loads(sched["thread_ids_json"]) if sched else {}
        existing_tid = thread_ids.get(tab_key)
        thread: discord.Thread | None = None

        if existing_tid:
            ch = interaction.guild.get_thread(existing_tid)
            if ch is None:
                try:
                    fetched = await interaction.guild.fetch_channel(existing_tid)
                    if isinstance(fetched, discord.Thread):
                        ch = fetched
                except discord.HTTPException:
                    ch = None
            if isinstance(ch, discord.Thread):
                thread = ch

        if thread is None and interaction.message and isinstance(interaction.channel, discord.TextChannel):
            try:
                thread = await interaction.message.create_thread(
                    name=thread_title[:100],
                    auto_archive_duration=1440,
                )
                thread_ids[tab_key] = thread.id
                if sched:
                    await bot.db.upsert_topic_schedule(
                        guild_id=interaction.guild.id,
                        schedule_kind=schedule_kind,
                        last_period_key=sched["last_period_key"],
                        message_id=sched["message_id"],
                        channel_id=sched["channel_id"],
                        thread_ids=thread_ids,
                        archived=bool(sched["archived"]),
                    )
                await thread.send(welcome_text)
            except discord.HTTPException as exc:
                await interaction.followup.send(f"Could not create discussion thread: {exc}", ephemeral=True)
                return

        if thread is not None:
            try:
                await thread.add_user(interaction.user)
            except discord.HTTPException:
                pass
            await interaction.followup.send(
                f"Joined the discussion thread: {thread.mention}", ephemeral=True
            )


class DailyTopicButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"daily:(?P<action>discuss|sources):(?P<topic_id>\d+)",
):
    """Persistent buttons for the automatic Daily Topic post."""

    def __init__(
        self,
        action: str,
        topic_id: int,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.primary,
        disabled: bool = False,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"daily:{action}:{topic_id}",
                disabled=disabled,
            )
        )
        self.action = action
        self.topic_id = topic_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> DailyTopicButton:
        return cls(
            action=match.group("action"),
            topic_id=int(match.group("topic_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
            disabled=item.disabled,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        topic = await bot.db.get_topic_by_id(self.topic_id)
        if not topic:
            await interaction.response.send_message("Topic record not found.", ephemeral=True)
            return

        if self.action == "sources":
            sources = json.loads(topic.get("sources_json") or "[]")
            if not sources:
                await interaction.response.send_message(
                    "No external web sources were attached; this response uses background reference material.", ephemeral=True
                )
                return
            lines = [f"• [{s.get('title', 'Source')}]({s['url']}) *(retrieved {s.get('date', '')})*" for s in sources]
            await interaction.response.send_message("\n".join(lines), ephemeral=True)
            return

        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        short_motion = topic["motion"][:65]
        await _create_or_join_topic_thread(
            interaction,
            schedule_kind="daily",
            tab_key="discuss",
            thread_title=f"{date_str} | {short_motion}",
            welcome_text=(
                f"Welcome to today's Topic of the Day: **{topic['motion']}**\n"
                "Please debate respectfully, back up your claims, and follow the server rules!"
            ),
            topic_id=self.topic_id,
        )


class WeeklyTopicButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"weekly:(?P<tab>main|for|against|evidence|questions|sources):(?P<topic_id>\d+)",
):
    """Persistent buttons for the automatic Weekly Topic post."""

    def __init__(
        self,
        tab: str,
        topic_id: int,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        disabled: bool = False,
        row: int | None = None,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"weekly:{tab}:{topic_id}",
                disabled=disabled,
                row=row,
            )
        )
        self.tab = tab
        self.topic_id = topic_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> WeeklyTopicButton:
        return cls(
            tab=match.group("tab"),
            topic_id=int(match.group("topic_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
            disabled=item.disabled,
            row=item.row,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        topic = await bot.db.get_topic_by_id(self.topic_id)
        if not topic:
            await interaction.response.send_message("Topic record not found.", ephemeral=True)
            return

        if self.tab == "sources":
            sources = json.loads(topic.get("sources_json") or "[]")
            if not sources:
                await interaction.response.send_message(
                    "No external web sources were attached; this response uses background reference material.", ephemeral=True
                )
                return
            lines = [f"• [{s.get('title', 'Source')}]({s['url']}) *(retrieved {s.get('date', '')})*" for s in sources]
            await interaction.response.send_message("\n".join(lines), ephemeral=True)
            return

        week_num = datetime.now(timezone.utc).strftime("%W")
        tab_name = WEEKLY_TABS[self.tab]
        await _create_or_join_topic_thread(
            interaction,
            schedule_kind="weekly",
            tab_key=self.tab,
            thread_title=f"Week {week_num} | {tab_name}",
            welcome_text=(
                f"**Week {week_num} — {tab_name}**\nMotion: **{topic['motion']}**\n"
                "Please keep arguments focused, respectful, and aligned with the server rules."
            ),
            topic_id=self.topic_id,
        )


def build_daily_view(topic_id: int, *, disabled: bool = False) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        DailyTopicButton(
            "discuss", topic_id, label="Discuss This Topic", emoji="💬", style=discord.ButtonStyle.primary, disabled=disabled
        )
    )
    view.add_item(
        DailyTopicButton(
            "sources", topic_id, label="View Sources", emoji="🔗", style=discord.ButtonStyle.secondary, disabled=disabled
        )
    )
    return view


def build_weekly_view(topic_id: int, *, disabled: bool = False) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for idx, (tab_key, label) in enumerate(WEEKLY_TABS.items()):
        style = discord.ButtonStyle.success if tab_key == "for" else (
            discord.ButtonStyle.danger if tab_key == "against" else discord.ButtonStyle.primary
        )
        view.add_item(
            WeeklyTopicButton(tab_key, topic_id, label=label, style=style, disabled=disabled, row=idx // 3)
        )
    view.add_item(
        WeeklyTopicButton("sources", topic_id, label="View Sources", emoji="🔗", style=discord.ButtonStyle.secondary, disabled=disabled, row=1)
    )
    return view


class SuggestReviewButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"topicsug:(?P<action>approve|reject):(?P<sug_id>\d+)",
):
    """Staff Approve/Reject buttons for /topic suggest."""

    def __init__(
        self,
        action: str,
        sug_id: int,
        *,
        label: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        disabled: bool = False,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label, style=style, custom_id=f"topicsug:{action}:{sug_id}", disabled=disabled
            )
        )
        self.action = action
        self.sug_id = sug_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> SuggestReviewButton:
        return cls(
            action=match.group("action"),
            sug_id=int(match.group("sug_id")),
            label=item.label,
            style=item.style,
            disabled=item.disabled,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("Only staff can review topic suggestions.", ephemeral=True)
            return
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        status = "approved" if self.action == "approve" else "rejected"
        updated = await bot.db.update_topic_suggestion(self.sug_id, status, interaction.user.id)
        if not updated:
            await interaction.response.send_message("Suggestion not found.", ephemeral=True)
            return
        view = discord.ui.View(timeout=None)
        view.add_item(SuggestReviewButton("approve", self.sug_id, label="Approve", style=discord.ButtonStyle.success, disabled=True))
        view.add_item(SuggestReviewButton("reject", self.sug_id, label="Reject", style=discord.ButtonStyle.danger, disabled=True))
        await interaction.response.edit_message(view=view)
        await interaction.followup.send(
            f"Topic suggestion #{self.sug_id} **{status}** by {interaction.user.mention}.", ephemeral=True
        )


class TopicSuggestModal(discord.ui.Modal, title="Suggest a Debate Topic"):
    category = discord.ui.TextInput(label="Category", placeholder="e.g. Philosophy, AI, Law", max_length=40)
    motion = discord.ui.TextInput(label="Motion", placeholder="This house believes that...", max_length=200)
    rationale = discord.ui.TextInput(label="Why is it balanced/interesting?", style=discord.TextStyle.paragraph, required=False, max_length=400)

    def __init__(self, bot: DebateBot) -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        sug_id = await self.bot.db.create_topic_suggestion(
            interaction.guild.id,
            interaction.user.id,
            self.category.value.strip(),
            self.motion.value.strip(),
            self.rationale.value.strip(),
        )
        embed = make_embed(
            title=f"💡 Topic Suggestion #{sug_id}",
            description=(
                f"**Category:** {self.category.value}\n"
                f"**Motion:** {self.motion.value}\n"
                f"**Rationale:** {self.rationale.value or '—'}\n"
                f"**Submitted by:** {interaction.user.mention}"
            ),
            color=Colors.INFO,
        )
        view = discord.ui.View(timeout=None)
        view.add_item(SuggestReviewButton("approve", sug_id, label="Approve", style=discord.ButtonStyle.success))
        view.add_item(SuggestReviewButton("reject", sug_id, label="Reject", style=discord.ButtonStyle.danger))

        req_ch = resolve_channel(interaction.guild, "topic-requests", self.bot.config)
        if isinstance(req_ch, discord.ForumChannel):
            await req_ch.create_thread(name=f"Suggestion #{sug_id}: {self.motion.value[:70]}", embed=embed, view=view)
            await interaction.response.send_message(f"Submitted to {req_ch.mention}!", ephemeral=True)
        elif isinstance(req_ch, discord.TextChannel):
            await req_ch.send(embed=embed, view=view)
            await interaction.response.send_message(f"Submitted to {req_ch.mention}!", ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, view=view)


class TopicsCog(
    commands.GroupCog,
    group_name="topic",
    description="Generate, research, suggest, and vote on debate topics",
):
    """Topic commands + automatic Daily/Weekly topic scheduler."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.scheduled_topics_task.start()

    async def cog_unload(self) -> None:
        self.scheduled_topics_task.cancel()

    @tasks.loop(minutes=1)
    async def scheduled_topics_task(self) -> None:
        guild_id = self.bot.config.guild_id
        if not guild_id:
            return
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return

        now = datetime.now(timezone.utc)
        today_key = now.strftime("%Y-%m-%d")
        week_key = now.strftime("%Y-W%W")

        # Check Daily Topic
        daily_sched = await self.bot.db.get_topic_schedule(guild_id, "daily")
        daily_hm = self.bot.config.topic_daily_time_utc
        if (daily_sched is None or daily_sched["last_period_key"] != today_key) and now.strftime("%H:%M") >= daily_hm:
            await self._post_scheduled_topic(guild, "daily", today_key, daily_sched)

        # Archive old daily/weekly threads after delay
        await self._check_archive_delay(guild, "daily", today_key)
        await self._check_archive_delay(guild, "weekly", week_key)

        # Check Weekly Topic
        weekly_sched = await self.bot.db.get_topic_schedule(guild_id, "weekly")
        weekly_day = self.bot.config.topic_weekly_day.strip().lower()
        weekly_hm = self.bot.config.topic_weekly_time_utc
        is_target_day_or_missed = (
            now.strftime("%A").lower() == weekly_day
            or (weekly_sched is not None and weekly_sched["last_period_key"] != week_key and now.weekday() > 0)
        )
        if (weekly_sched is None or weekly_sched["last_period_key"] != week_key) and is_target_day_or_missed and now.strftime("%H:%M") >= weekly_hm:
            await self._post_scheduled_topic(guild, "weekly", week_key, weekly_sched)

    @scheduled_topics_task.before_loop
    async def before_scheduled_topics(self) -> None:
        await self.bot.wait_until_ready()

    async def _check_archive_delay(self, guild: discord.Guild, kind: str, current_key: str) -> None:
        sched = await self.bot.db.get_topic_schedule(guild.id, kind)
        if not sched or sched["archived"] or sched["last_period_key"] == current_key:
            return
        delay_secs = self.bot.config.topic_thread_archive_delay_hours * 3600
        if (time.time() - sched["posted_at"]) < delay_secs:
            return
        thread_ids = json.loads(sched.get("thread_ids_json") or "{}")
        for tid in thread_ids.values():
            th = guild.get_thread(tid)
            if th is not None:
                try:
                    await th.edit(archived=True, reason="Scheduled topic cycle archive")
                except discord.HTTPException:
                    pass
        await self.bot.db.upsert_topic_schedule(
            guild_id=guild.id,
            schedule_kind=kind,
            last_period_key=sched["last_period_key"],
            message_id=sched["message_id"],
            channel_id=sched["channel_id"],
            thread_ids=thread_ids,
            archived=True,
        )

    async def _post_scheduled_topic(
        self,
        guild: discord.Guild,
        kind: str,
        period_key: str,
        prev_sched: dict[str, Any] | None,
    ) -> None:
        ch_name = "topic-of-the-day" if kind == "daily" else "topic-of-the-week"
        channel = resolve_channel(guild, ch_name, self.bot.config)
        if not isinstance(channel, discord.TextChannel):
            await post_bot_log(
                self.bot,
                guild,
                title=f"❌ Scheduled {kind.title()} Topic Failed",
                description=f"Could not resolve channel `{ch_name}`.",
            )
            return

        category = random.choice(
            ("Politics", "Law", "Economics", "Philosophy", "Science", "AI", "Environment", "History", "Education", "World Affairs", "Society")
        )
        try:
            data = await generate_balanced_topic(
                self.bot.db,
                self.bot.config,
                category=category,
                difficulty="intermediate",
                use_web=True,
                is_scheduled=True,
                allow_sensitive=False,
            )
            topic_id = await self.bot.db.save_topic_history(
                guild_id=guild.id,
                category=category,
                motion=data["motion"],
                difficulty=data["difficulty"],
                format_name=data["suggested_format"],
                background=data["background"],
                args_for=data["args_for"],
                args_against=data["args_against"],
                key_terms=data["key_terms"],
                sources=data["sources"],
                is_live=data["is_live"],
                sensitive=False,
                source_type=kind,
            )

            # Disable old buttons if present
            if prev_sched and prev_sched.get("message_id") and prev_sched.get("channel_id"):
                old_ch = guild.get_channel(prev_sched["channel_id"])
                if isinstance(old_ch, discord.TextChannel):
                    try:
                        old_msg = await old_ch.fetch_message(prev_sched["message_id"])
                        old_view = build_daily_view(topic_id, disabled=True) if kind == "daily" else build_weekly_view(topic_id, disabled=True)
                        await old_msg.edit(view=old_view)
                    except discord.HTTPException:
                        pass

            if kind == "daily":
                role = resolve_role(guild, self.bot.config.topic_of_the_day_role_id, "Topic of the Day")
                ping = role.mention if role else None
                allowed = discord.AllowedMentions(roles=[role]) if role else discord.AllowedMentions.none()
                embed = _build_topic_embed(data, category, title_prefix="📅 Topic of the Day")
                msg = await channel.send(content=ping, embed=embed, view=build_daily_view(topic_id), allowed_mentions=allowed)
            else:
                embed = _build_topic_embed(data, category, title_prefix="🗓️ Topic of the Week")
                msg = await channel.send(
                    embed=embed, view=build_weekly_view(topic_id), allowed_mentions=discord.AllowedMentions.none()
                )

            await self.bot.db.upsert_topic_schedule(
                guild_id=guild.id,
                schedule_kind=kind,
                last_period_key=period_key,
                message_id=msg.id,
                channel_id=channel.id,
                thread_ids={},
                archived=False,
            )
        except Exception as exc:
            await post_bot_log(
                self.bot,
                guild,
                title=f"❌ Scheduled {kind.title()} Topic Error",
                description=f"Posting failed for `{period_key}`: {exc}",
            )

    @app_commands.command(name="random", description="Generate a balanced random debate motion")
    @app_commands.describe(category="Topic category", difficulty="Difficulty level")
    @app_commands.choices(
        difficulty=[
            app_commands.Choice(name="Beginner", value="beginner"),
            app_commands.Choice(name="Intermediate", value="intermediate"),
            app_commands.Choice(name="Advanced", value="advanced"),
        ]
    )
    @app_commands.guild_only()
    async def topic_random(
        self,
        interaction: discord.Interaction,
        category: str | None = None,
        difficulty: app_commands.Choice[str] | None = None,
    ) -> None:
        assert interaction.guild_id is not None
        await interaction.response.defer()
        cat = category if category in ALL_TOPIC_CATEGORIES else random.choice(ALL_TOPIC_CATEGORIES)
        diff = difficulty.value if difficulty else "intermediate"
        data = await generate_balanced_topic(
            self.bot.db, self.bot.config, category=cat, difficulty=diff, user_id=interaction.user.id, use_web=False
        )
        await self.bot.db.save_topic_history(
            guild_id=interaction.guild_id,
            category=cat,
            motion=data["motion"],
            difficulty=data["difficulty"],
            format_name=data["suggested_format"],
            background=data["background"],
            args_for=data["args_for"],
            args_against=data["args_against"],
            key_terms=data["key_terms"],
            is_live=False,
            sensitive=data["sensitive"],
            source_type="random",
        )
        await interaction.followup.send(embed=_build_topic_embed(data, cat))

    @app_commands.command(name="current", description="Generate a current-events motion using live Tavily web search")
    @app_commands.describe(category="Topic category")
    @app_commands.guild_only()
    async def topic_current(
        self, interaction: discord.Interaction, category: str = "Politics"
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        cat = category if category in ALL_TOPIC_CATEGORIES else "Politics"
        data = await generate_balanced_topic(
            self.bot.db, self.bot.config, category=cat, user_id=interaction.user.id, use_web=True
        )
        await self.bot.db.save_topic_history(
            guild_id=interaction.guild.id,
            category=cat,
            motion=data["motion"],
            difficulty=data["difficulty"],
            format_name=data["suggested_format"],
            background=data["background"],
            args_for=data["args_for"],
            args_against=data["args_against"],
            key_terms=data["key_terms"],
            sources=data["sources"],
            is_live=data["is_live"],
            sensitive=data["sensitive"],
            source_type="current",
        )
        target_forum_name = (
            "controversial-topics"
            if data["sensitive"]
            else resolve_topic_forum_name(cat, self.bot.config)
        )
        forum_ch = resolve_channel(interaction.guild, target_forum_name, self.bot.config)
        embed = _build_topic_embed(data, cat, title_prefix="📰 Current Topic")
        if forum_ch:
            embed.add_field(name="Recommended Forum", value=forum_ch.mention, inline=False)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="research", description="Research a debate topic using current web sources")
    @app_commands.describe(topic="Topic or claim to research")
    @app_commands.guild_only()
    async def topic_research(
        self, interaction: discord.Interaction, topic: app_commands.Range[str, 3, 250]
    ) -> None:
        await interaction.response.defer()
        res = await run_ai_debate_tool(
            self.bot.db, self.bot.config, tool_kind="research", user_input=topic, user_id=interaction.user.id
        )
        embed = make_embed(
            title=f"🔎 Topic Research: {topic[:120]}",
            description=res["text"],
            color=Colors.INFO,
            footer="Live web sources" if res["is_live"] else "Background reference (not live)",
        )
        if res["sources"]:
            embed.add_field(name="Sources", value="\n".join(res["sources"][:4]), inline=False)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="suggest", description="Submit a topic suggestion for staff approval")
    @app_commands.guild_only()
    async def topic_suggest(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(TopicSuggestModal(self.bot))

    @app_commands.command(name="vote", description="Start a quick vote on two candidate debate motions")
    @app_commands.describe(motion_a="First motion", motion_b="Second motion")
    @app_commands.guild_only()
    async def topic_vote(
        self, interaction: discord.Interaction, motion_a: str, motion_b: str
    ) -> None:
        assert interaction.guild_id is not None and interaction.channel_id is not None
        poll = await self.bot.db.create_poll(
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            question="Which motion should we debate next?",
            creator_id=interaction.user.id,
            options=[motion_a[:80], motion_b[:80]],
            multi_select=False,
            duration_minutes=15,
        )
        from cogs.polls import build_poll_embed, build_poll_view

        await interaction.response.send_message(
            embed=build_poll_embed(poll, [0, 0], 0),
            view=build_poll_view(poll),
        )
        msg = await interaction.original_response()
        await self.bot.db.set_poll_message(poll["id"], msg.id)

    @app_commands.command(name="history", description="View recently posted and scheduled debate topics")
    @app_commands.guild_only()
    async def topic_history(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        rows = await self.bot.db.get_topic_history_rows(interaction.guild_id, limit=10)
        lines = [
            f"`#{r['id']}` [{r['source_type']}] **{r['category']}** — {r['motion'][:100]}"
            for r in rows
        ]
        await interaction.response.send_message(
            embed=make_embed(
                title="📚 Recent Topic History",
                description="\n".join(lines) if lines else "No topics recorded yet.",
                color=Colors.INFO,
            ),
            ephemeral=True,
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(TopicsCog(bot))
