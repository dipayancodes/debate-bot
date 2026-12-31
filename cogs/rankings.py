"""Profiles, ranks, statistics, match history, achievements, seasons and leaderboards.

Every command here answers with its own card. What a card shows is collected
in utils/member_cards.py, how it looks is decided in utils/cards, and who
stands where is worked out in utils/standings.py.

When a month is over, its leaderboard is posted in the leaderboard channel.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import cards
from utils.cards.wording import ordinal
from utils.member_cards import (
    achievements_card, head_to_head_card, history_card, month_card, profile_card, rank_card, season_card,
    stats_card,
)
from utils.standings import BOARDS, Standing, load_standings, standing_of

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.rankings")

MemberCard = Callable[["DebateBot", discord.Member], Awaitable[cards.Card]]

# A month's leaderboard that was missed is still posted in the first days of
# the next month, for instance when the bot was off at midnight.
LATE_DAYS = 10


def month_before(now: datetime) -> tuple[datetime, datetime]:
    """The start and the end of the last month that is over, in UTC."""
    end = now.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (end - timedelta(days=1)).replace(day=1), end


class MemberCardView(cards.CardView):
    """Refresh, and a way to the leaderboard, under a card about one member."""

    def __init__(self, bot: DebateBot, member: discord.Member, build: MemberCard) -> None:
        super().__init__()
        self.bot = bot
        self.member = member
        self.build = build

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def refresh_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer()
        # The member as they are now: a name or a role may have changed since
        self.member = self.member.guild.get_member(self.member.id) or self.member
        await self.replace(interaction, await self.build(self.bot, self.member))

    @discord.ui.button(label="Leaderboard", emoji="🏆", style=discord.ButtonStyle.primary)
    async def leaderboard_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        view = LeaderboardView(self.bot, self.member.guild, interaction.user.id)
        await view.send(interaction, await view.card(), ephemeral=True)


class HistoryView(cards.CardView):
    """Turning the pages of a member's debates."""

    def __init__(self, bot: DebateBot, member: discord.Member) -> None:
        super().__init__()
        self.bot = bot
        self.member = member
        self.page = 0

    async def card(self) -> cards.Card:
        card, pages = await history_card(self.bot, self.member, self.page)
        self.page = max(0, min(self.page, pages - 1))
        self.newer_btn.disabled = self.page == 0
        self.older_btn.disabled = self.page >= pages - 1
        return card

    @discord.ui.button(label="Newer", emoji="◀️", style=discord.ButtonStyle.secondary)
    async def newer_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer()
        self.page -= 1
        await self.replace(interaction, await self.card())

    @discord.ui.button(label="Older", emoji="▶️", style=discord.ButtonStyle.secondary)
    async def older_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer()
        self.page += 1
        await self.replace(interaction, await self.card())


class LeaderboardView(cards.CardView):
    """The leaderboard: five ways to rank the members, ten to a page."""

    PER_PAGE = 10

    def __init__(self, bot: DebateBot, guild: discord.Guild, viewer_id: int, board: str = "points") -> None:
        super().__init__()
        self.bot = bot
        self.guild = guild
        self.viewer_id = viewer_id
        self.board = board
        self.page = 0
        for key, entry in BOARDS.items():
            button = discord.ui.Button(label=entry.label, custom_id=f"board:{key}", row=0)
            button.callback = self._switch_to(key)
            self.add_item(button)

    def _switch_to(self, board: str) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def callback(interaction: discord.Interaction) -> None:
            self.board, self.page = board, 0
            await self._turn(interaction)

        return callback

    def _entry(self, person: Standing, avatar: bytes | None) -> cards.Entry:
        board = BOARDS[self.board]
        member = self.guild.get_member(person.user_id)
        return cards.Entry(
            place=person.place, name=member.display_name if member else "Former member",
            username=member.name if member else "", avatar=avatar,
            value=board.value(person), unit=board.unit(person), you=person.user_id == self.viewer_id,
        )

    async def card(self) -> cards.Card:
        board = BOARDS[self.board]
        standings = await load_standings(self.bot.db, self.guild, self.board)
        pages = max(1, -(-len(standings) // self.PER_PAGE))
        self.page = max(0, min(self.page, pages - 1))
        self.previous_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page >= pages - 1
        for item in self.children:
            if isinstance(item, discord.ui.Button) and (item.custom_id or "").startswith("board:"):
                chosen = item.custom_id == f"board:{self.board}"
                item.style = discord.ButtonStyle.primary if chosen else discord.ButtonStyle.secondary

        shown = standings[self.page * self.PER_PAGE:(self.page + 1) * self.PER_PAGE]
        viewer = standing_of(standings, self.viewer_id)
        if viewer in shown:
            viewer = None
        people = [*shown, *([viewer] if viewer else [])]
        members = [self.guild.get_member(person.user_id) for person in people]
        # The first three are shown large
        large = 3 if self.page == 0 else 0
        pictures = [*await cards.avatars_of(members[:large], 512), *await cards.avatars_of(members[large:])]
        entries = [self._entry(person, picture) for person, picture in zip(people, pictures)]
        you = entries.pop() if viewer else None
        return cards.Card(
            cards.render_leaderboard_card,
            dict(title=board.title, entries=entries, you=you, page=self.page, pages=pages,
                 total=len(standings), empty=board.empty),
            "leaderboard.png", f"Leaderboard: {board.title}",
            [f"{ordinal(e.place)}: {e.name}, {e.value} {e.unit}" for e in [*entries, *([you] if you else [])]]
            or [board.empty],
        )

    async def _turn(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        self.viewer_id = interaction.user.id
        await self.replace(interaction, await self.card())

    @discord.ui.button(label="Previous", emoji="◀️", style=discord.ButtonStyle.secondary, row=1)
    async def previous_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.page -= 1
        await self._turn(interaction)

    @discord.ui.button(label="Next", emoji="▶️", style=discord.ButtonStyle.secondary, row=1)
    async def next_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.page += 1
        await self._turn(interaction)


async def send_member_card(
    bot: DebateBot, interaction: discord.Interaction, member: discord.Member | None, build: MemberCard
) -> None:
    """Answer a command with a card about somebody, or about whoever asked."""
    target = member or interaction.user
    if not isinstance(target, discord.Member):
        await interaction.response.send_message("That member is not in this server.", ephemeral=True)
        return
    await interaction.response.defer()
    await MemberCardView(bot, target, build).send(interaction, await build(bot, target))


async def send_leaderboard(bot: DebateBot, interaction: discord.Interaction, board: str = "points") -> None:
    assert interaction.guild is not None
    await interaction.response.defer()
    view = LeaderboardView(bot, interaction.guild, interaction.user.id, board)
    await view.send(interaction, await view.card())


class RankingsCog(commands.Cog):
    """One command for each card about a member, and the lists that compare them."""

    stats_group = app_commands.Group(name="stats", description="View debater statistics and head-to-head records")
    season_group = app_commands.Group(name="season", description="View debate season information")

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._try_again: dict[int, datetime] = {}

    async def cog_load(self) -> None:
        self.monthly_loop.start()

    async def cog_unload(self) -> None:
        self.monthly_loop.cancel()

    @tasks.loop(minutes=1)
    async def monthly_loop(self) -> None:
        now = datetime.now(timezone.utc)
        if now.day > LATE_DAYS:
            return
        for guild in self.bot.guilds:
            if now < self._try_again.get(guild.id, now):
                continue
            try:
                await self.post_month(guild, now)
            except Exception:
                log.exception("The monthly leaderboard of %s could not be posted; trying again in an hour", guild.id)
                self._try_again[guild.id] = now + timedelta(hours=1)

    @monthly_loop.before_loop
    async def _before_monthly_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def post_month(self, guild: discord.Guild, now: datetime) -> bool:
        """Post last month's leaderboard, once. True if it was posted now."""
        number = self.bot.config.channel_ids.get("leaderboard")
        channel = guild.get_channel(number) if number else None
        if not isinstance(channel, discord.TextChannel):
            return False
        start, end = month_before(now)
        done = f"monthly_leaderboard:{guild.id}:{start:%Y-%m}"
        if await self.bot.db.migration_flag_exists(done):
            return False
        card = await month_card(self.bot, guild, start, end)
        if card is not None:
            await channel.send(
                f"**Leaderboard for {start:%B %Y}**\nThe most points earned last month. "
                "`/leaderboard` shows who leads overall.",
                **await card.payload(),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        await self.bot.db.set_migration_flag(done)
        return card is not None

    @app_commands.command(name="profile", description="A member's profile: who they are as a debater")
    @app_commands.describe(member="Whose profile (yours if left empty)")
    @app_commands.guild_only()
    async def profile_cmd(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        await send_member_card(self.bot, interaction, member, profile_card)

    @app_commands.command(name="rank", description="A member's rank, and what the next one takes")
    @app_commands.describe(member="Whose rank (yours if left empty)")
    @app_commands.guild_only()
    async def rank_cmd(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        await send_member_card(self.bot, interaction, member, rank_card)

    @app_commands.command(name="history", description="A member's debates, newest first")
    @app_commands.describe(member="Whose debates (yours if left empty)")
    @app_commands.guild_only()
    async def history_cmd(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        target = member or interaction.user
        if not isinstance(target, discord.Member):
            await interaction.response.send_message("That member is not in this server.", ephemeral=True)
            return
        await interaction.response.defer()
        view = HistoryView(self.bot, target)
        card = await view.card()
        if view.newer_btn.disabled and view.older_btn.disabled:
            await interaction.followup.send(**await card.payload())  # one page: nothing to turn
        else:
            await view.send(interaction, card)

    @app_commands.command(name="achievements", description="The achievements a member has earned, and those still open")
    @app_commands.describe(member="Whose achievements (yours if left empty)")
    @app_commands.guild_only()
    async def achievements_cmd(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        await send_member_card(self.bot, interaction, member, achievements_card)

    @app_commands.command(name="leaderboard", description="Who leads the server")
    @app_commands.describe(sort_by="What to rank by (points if left empty)")
    @app_commands.choices(sort_by=[
        app_commands.Choice(name="Points (messages and voice)", value="points"),
        app_commands.Choice(name="Messages", value="messages"),
        app_commands.Choice(name="Time in voice", value="voice"),
        app_commands.Choice(name="Debates won", value="wins"),
        app_commands.Choice(name="Debates taken part in", value="debates"),
    ])
    @app_commands.guild_only()
    async def leaderboard_cmd(
        self, interaction: discord.Interaction, sort_by: app_commands.Choice[str] | None = None
    ) -> None:
        await send_leaderboard(self.bot, interaction, sort_by.value if sort_by else "points")

    @stats_group.command(name="overview", description="A member's debate record and daily activity")
    @app_commands.describe(member="Whose statistics (yours if left empty)")
    @app_commands.guild_only()
    async def stats_overview(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        await send_member_card(self.bot, interaction, member, stats_card)

    @stats_group.command(name="head-to-head", description="Compare two debaters")
    @app_commands.describe(member_a="First debater", member_b="Second debater (you if left empty)")
    @app_commands.guild_only()
    async def stats_h2h(
        self, interaction: discord.Interaction, member_a: discord.Member, member_b: discord.Member | None = None
    ) -> None:
        other = member_b or interaction.user
        if not isinstance(other, discord.Member):
            await interaction.response.send_message("That member is not in this server.", ephemeral=True)
            return
        await interaction.response.defer()
        card = await head_to_head_card(self.bot, member_a, other)
        await interaction.followup.send(**await card.payload())

    @season_group.command(name="info", description="How long the season still runs, and who leads it")
    @app_commands.guild_only()
    async def season_info(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        card = await season_card(self.bot, interaction.guild)
        await interaction.followup.send(**await card.payload())


async def setup(bot: DebateBot) -> None:
    # Optional fonts from the settings, for characters the cards' own fonts lack
    for path in (bot.config.font_path, bot.config.font_bold_path):
        cards.add_fallback_font(path)
    await bot.add_cog(RankingsCog(bot))
