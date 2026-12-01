"""Server channel & permission blueprint setup, inspection, and lock controls."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.channel_catalog import (
    CHANNEL_BLUEPRINT,
    CategorySpec,
    ChannelKind,
    ChannelSpec,
    build_category_overwrites,
    build_channel_overwrites,
)
from utils.embeds import Colors, make_embed

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger(__name__)

KIND_TAG: dict[ChannelKind, str] = {
    "text": "[T]",
    "announcement": "[A]",
    "forum": "[F]",
    "voice": "[V]",
    "stage": "[S]",
    "media": "[M]",
}


class ChannelLockButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"chanlock:(?P<action>lock|unlock):(?P<channel_id>\d+)",
):
    """Persistent button to toggle lock/unlock state on a channel."""

    def __init__(
        self,
        action: str,
        channel_id: int,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"chanlock:{action}:{channel_id}",
            )
        )
        self.action = action
        self.channel_id = channel_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> ChannelLockButton:
        return cls(
            action=match.group("action"),
            channel_id=int(match.group("channel_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.guild_permissions.manage_channels:
            await interaction.response.send_message(
                "You need **Manage Channels** permission to toggle channel locks.",
                ephemeral=True,
            )
            return

        channel = interaction.guild.get_channel(self.channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
            await interaction.response.send_message("Channel not found.", ephemeral=True)
            return

        await interaction.response.defer()
        overwrite = channel.overwrites_for(interaction.guild.default_role)
        locking = self.action == "lock"
        overwrite.send_messages = False if locking else None
        overwrite.send_messages_in_threads = False if locking else None
        overwrite.create_public_threads = False if locking else None
        await channel.set_permissions(
            interaction.guild.default_role,
            overwrite=overwrite,
            reason=f"Channel {'locked' if locking else 'unlocked'} by {interaction.user}",
        )

        next_action = "unlock" if locking else "lock"
        next_btn = ChannelLockButton(
            action=next_action,
            channel_id=channel.id,
            label="Unlock Channel" if locking else "Lock Channel",
            emoji="🔓" if locking else "🔒",
            style=discord.ButtonStyle.success if locking else discord.ButtonStyle.danger,
        )
        view = discord.ui.View(timeout=None)
        view.add_item(next_btn)

        embed = make_embed(
            title=f"{'🔒 Channel Locked' if locking else '🔓 Channel Unlocked'}",
            description=(
                f"{channel.mention} has been {'locked' if locking else 'unlocked'} by {interaction.user.mention}."
            ),
            color=Colors.DANGER if locking else Colors.SUCCESS,
        )
        await interaction.edit_original_response(embed=embed, view=view)


class BlueprintView(discord.ui.View):
    """Interactive category browser for the 15-category server channel blueprint."""

    def __init__(self, author_id: int, page: int = 0) -> None:
        super().__init__(timeout=300)
        self.author_id = author_id
        self.page = page % len(CHANNEL_BLUEPRINT)

    def build_embed(self) -> discord.Embed:
        cat = CHANNEL_BLUEPRINT[self.page]
        lines = []
        for ch in cat.channels:
            tag = KIND_TAG[ch.kind]
            extra = []
            if ch.user_limit:
                extra.append(f"limit {ch.user_limit}")
            if ch.policy not in ("standard", "voice_standard"):
                extra.append(ch.policy.replace("_", " "))
            extra_str = f" *({', '.join(extra)})*" if extra else ""
            lines.append(f"`{tag}` **{ch.name}**{extra_str}")

        total_channels = sum(len(c.channels) for c in CHANNEL_BLUEPRINT)
        return make_embed(
            title=f"🗂️ Channel Blueprint ({self.page + 1}/{len(CHANNEL_BLUEPRINT)}) — {cat.name}",
            description="\n".join(lines),
            color=Colors.INFO,
            footer=f"Category policy: {cat.policy} • Total blueprint: {len(CHANNEL_BLUEPRINT)} categories, {total_channels} channels",
        )

    async def _turn(self, interaction: discord.Interaction, delta: int) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Run `/channels blueprint` to browse on your own.", ephemeral=True
            )
            return
        self.page = (self.page + delta) % len(CHANNEL_BLUEPRINT)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="◀ Prev Category", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._turn(i, -1)

    @discord.ui.button(label="Next Category ▶", style=discord.ButtonStyle.primary)
    async def next_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._turn(i, 1)


class ChannelSetupConfirmView(discord.ui.View):
    """Confirmation and execution buttons for /channels setup_server."""

    def __init__(
        self,
        cog: ChannelsCog,
        author_id: int,
        categories: tuple[CategorySpec, ...],
    ) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.author_id = author_id
        self.categories = categories

    @discord.ui.button(
        label="Create & Configure Channels",
        emoji="🚀",
        style=discord.ButtonStyle.success,
    )
    async def execute_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.author_id or not interaction.guild:
            await interaction.response.send_message("Admin only.", ephemeral=True)
            return

        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

        total_ch = sum(len(c.channels) for c in self.categories)
        await interaction.response.edit_message(
            embed=make_embed(
                title="⏳ Building Server Channels & Permissions...",
                description=(
                    f"Creating/updating **{len(self.categories)}** categories and **{total_ch}** channels.\n"
                    "Progress updates after each category..."
                ),
                color=Colors.WARNING,
            ),
            view=self,
        )

        async def _progress(idx: int, total: int, cat_name: str) -> None:
            try:
                await interaction.edit_original_response(
                    embed=make_embed(
                        title="⏳ Building Server Channels & Permissions...",
                        description=(
                            f"Working on category **{idx}/{total}**: `{cat_name}`\n"
                            "Applying role overwrites and channel types..."
                        ),
                        color=Colors.WARNING,
                    )
                )
            except discord.HTTPException:
                pass

        report = await self.cog.apply_channel_setup(
            interaction.guild, self.categories, progress_cb=_progress
        )
        await interaction.edit_original_response(embed=report, view=None)

    @discord.ui.button(label="Browse Blueprint", emoji="📋", style=discord.ButtonStyle.primary)
    async def preview_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        view = BlueprintView(interaction.user.id)
        await interaction.response.send_message(
            embed=view.build_embed(), view=view, ephemeral=True
        )

    @discord.ui.button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.secondary)
    async def cancel_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Admin only.", ephemeral=True)
            return
        await interaction.response.edit_message(
            embed=make_embed(
                title="Channel Setup Cancelled",
                description="No channels were created or modified.",
                color=Colors.NEUTRAL,
            ),
            view=None,
        )


def _find_category(guild: discord.Guild, name: str) -> discord.CategoryChannel | None:
    target = name.casefold()
    for cat in guild.categories:
        if cat.name.casefold() == target:
            return cat
    return None


def _find_channel_in_category(
    category: discord.CategoryChannel, name: str
) -> discord.abc.GuildChannel | None:
    target = name.casefold()
    for ch in category.channels:
        if ch.name.casefold() == target:
            return ch
    return None


class ChannelsCog(
    commands.GroupCog,
    group_name="channels",
    description="Build server categories/channels, assign permissions, and lock channels",
):
    """Slash commands and interactive buttons for server channel setup and management."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    async def apply_channel_setup(
        self,
        guild: discord.Guild,
        categories: tuple[CategorySpec, ...],
        progress_cb=None,
    ) -> discord.Embed:
        created_cats = 0
        reused_cats = 0
        created_ch = 0
        updated_ch = 0
        fallbacks: list[str] = []
        errors: list[str] = []

        mod_log_id: int | None = None
        debate_reg_id: int | None = None

        for idx, cat_spec in enumerate(categories, start=1):
            if progress_cb is not None:
                await progress_cb(idx, len(categories), cat_spec.name)

            cat_overwrites = build_category_overwrites(guild, cat_spec.policy)
            cat_obj = _find_category(guild, cat_spec.name)
            try:
                if cat_obj is None:
                    cat_obj = await guild.create_category(
                        name=cat_spec.name,
                        overwrites=cat_overwrites,
                        reason="Debate Bot server channel setup",
                    )
                    created_cats += 1
                else:
                    await cat_obj.edit(
                        overwrites=cat_overwrites,
                        reason="Debate Bot channel permission sync",
                    )
                    reused_cats += 1
            except discord.HTTPException as exc:
                errors.append(f"Category {cat_spec.name}: {exc}")
                continue

            for ch_spec in cat_spec.channels:
                ch_overwrites = build_channel_overwrites(guild, ch_spec, cat_spec.policy)
                existing = _find_channel_in_category(cat_obj, ch_spec.name)

                if existing is not None:
                    try:
                        await self._update_existing_channel(existing, ch_spec, ch_overwrites)
                        updated_ch += 1
                        if ch_spec.name == "mod-log":
                            mod_log_id = existing.id
                        elif ch_spec.name == "debate-registration":
                            debate_reg_id = existing.id
                    except discord.HTTPException as exc:
                        errors.append(f"{ch_spec.name}: {exc}")
                    continue

                try:
                    new_ch, fb = await self._create_channel(
                        guild, cat_obj, ch_spec, ch_overwrites
                    )
                    created_ch += 1
                    if fb:
                        fallbacks.append(fb)
                    if ch_spec.name == "mod-log":
                        mod_log_id = new_ch.id
                    elif ch_spec.name == "debate-registration":
                        debate_reg_id = new_ch.id
                except discord.HTTPException as exc:
                    errors.append(f"{ch_spec.name}: {exc}")

        # Auto-link mod-log and debate-registration in SQLite settings
        settings_updates = {}
        if mod_log_id:
            settings_updates["mod_log_channel_id"] = mod_log_id
        if debate_reg_id:
            settings_updates["debate_channel_id"] = debate_reg_id
        if settings_updates:
            await self.bot.db.update_guild_settings(guild.id, **settings_updates)

        lines = [
            f"📁 **Categories:** `{created_cats}` created, `{reused_cats}` updated",
            f"💬 **Channels:** `{created_ch}` created, `{updated_ch}` updated",
        ]
        if mod_log_id or debate_reg_id:
            linked = []
            if debate_reg_id:
                linked.append(f"Debate channel → <#{debate_reg_id}>")
            if mod_log_id:
                linked.append(f"Mod log → <#{mod_log_id}>")
            lines.append("🔗 **Auto-Linked Bot Settings:** " + " • ".join(linked))

        if fallbacks:
            lines.append(
                f"⚠️ **Community Feature Fallbacks ({len(fallbacks)}):** Enable **Community** in Server Settings "
                "if any `[A]`/`[F]`/`[M]`/`[S]` channels fell back to standard text/voice."
            )
        if errors:
            lines.append(f"❌ **Errors ({len(errors)}):** " + "; ".join(errors[:5]))

        return make_embed(
            title="✅ Server Channels & Permissions Ready",
            description="\n".join(lines),
            color=Colors.SUCCESS if not errors else Colors.WARNING,
            footer="Next: run /roles panel inside #roles to post the self-assign role buttons!",
        )

    async def _update_existing_channel(
        self,
        channel: discord.abc.GuildChannel,
        spec: ChannelSpec,
        overwrites: dict,
    ) -> None:
        if isinstance(channel, discord.TextChannel):
            await channel.edit(
                overwrites=overwrites,
                topic=spec.topic or channel.topic,
                slowmode_delay=spec.slowmode,
                reason="Debate Bot channel sync",
            )
        elif isinstance(channel, discord.ForumChannel):
            await channel.edit(
                overwrites=overwrites,
                topic=spec.topic or channel.topic,
                slowmode_delay=spec.slowmode,
                reason="Debate Bot channel sync",
            )
        elif isinstance(channel, discord.VoiceChannel):
            await channel.edit(
                overwrites=overwrites,
                user_limit=spec.user_limit,
                reason="Debate Bot channel sync",
            )
        elif isinstance(channel, discord.StageChannel):
            await channel.edit(
                overwrites=overwrites,
                reason="Debate Bot channel sync",
            )

    async def _create_channel(
        self,
        guild: discord.Guild,
        category: discord.CategoryChannel,
        spec: ChannelSpec,
        overwrites: dict,
    ) -> tuple[discord.abc.GuildChannel, str | None]:
        reason = "Debate Bot server channel setup"
        if spec.kind == "text":
            ch = await guild.create_text_channel(
                name=spec.name,
                category=category,
                topic=spec.topic or discord.utils.MISSING,
                slowmode_delay=spec.slowmode,
                overwrites=overwrites,
                reason=reason,
            )
            return ch, None

        if spec.kind == "announcement":
            try:
                ch = await guild.create_text_channel(
                    name=spec.name,
                    category=category,
                    news=True,
                    topic=spec.topic or discord.utils.MISSING,
                    overwrites=overwrites,
                    reason=reason,
                )
                return ch, None
            except discord.HTTPException:
                ch = await guild.create_text_channel(
                    name=spec.name,
                    category=category,
                    topic=spec.topic or discord.utils.MISSING,
                    overwrites=overwrites,
                    reason=reason,
                )
                return ch, f"{spec.name} ([A] -> [T])"

        if spec.kind == "forum":
            try:
                ch = await guild.create_forum(
                    name=spec.name,
                    category=category,
                    topic=spec.topic or discord.utils.MISSING,
                    slowmode_delay=spec.slowmode,
                    overwrites=overwrites,
                    reason=reason,
                )
                return ch, None
            except discord.HTTPException:
                ch = await guild.create_text_channel(
                    name=spec.name,
                    category=category,
                    topic=spec.topic or discord.utils.MISSING,
                    overwrites=overwrites,
                    reason=reason,
                )
                return ch, f"{spec.name} ([F] -> [T])"

        if spec.kind == "media":
            try:
                ch = await guild.create_forum(
                    name=spec.name,
                    category=category,
                    media=True,
                    overwrites=overwrites,
                    reason=reason,
                )
                return ch, None
            except discord.HTTPException:
                try:
                    ch = await guild.create_forum(
                        name=spec.name,
                        category=category,
                        overwrites=overwrites,
                        reason=reason,
                    )
                    return ch, f"{spec.name} ([M] -> [F])"
                except discord.HTTPException:
                    ch = await guild.create_text_channel(
                        name=spec.name,
                        category=category,
                        overwrites=overwrites,
                        reason=reason,
                    )
                    return ch, f"{spec.name} ([M] -> [T])"

        if spec.kind == "stage":
            try:
                ch = await guild.create_stage_channel(
                    name=spec.name,
                    category=category,
                    overwrites=overwrites,
                    reason=reason,
                )
                return ch, None
            except discord.HTTPException:
                ch = await guild.create_voice_channel(
                    name=spec.name,
                    category=category,
                    overwrites=overwrites,
                    reason=reason,
                )
                return ch, f"{spec.name} ([S] -> [V])"

        # voice
        ch = await guild.create_voice_channel(
            name=spec.name,
            category=category,
            user_limit=spec.user_limit,
            overwrites=overwrites,
            reason=reason,
        )
        return ch, None

    @app_commands.command(
        name="setup_server",
        description="Create all 15 categories / 179 channels and assign role permissions",
    )
    @app_commands.describe(
        category="Optional single category to build/sync instead of all 15"
    )
    @app_commands.choices(
        category=[
            app_commands.Choice(name=c.name, value=c.name) for c in CHANNEL_BLUEPRINT
        ]
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True, manage_roles=True)
    @app_commands.guild_only()
    async def channels_setup_server(
        self,
        interaction: discord.Interaction,
        category: app_commands.Choice[str] | None = None,
    ) -> None:
        assert interaction.guild is not None
        chosen_cats = (
            tuple(c for c in CHANNEL_BLUEPRINT if c.name == category.value)
            if category
            else CHANNEL_BLUEPRINT
        )
        total_ch = sum(len(c.channels) for c in chosen_cats)
        has_community = "COMMUNITY" in interaction.guild.features

        community_note = (
            "✅ **Community Mode is enabled** — Announcement `[A]`, Forum `[F]`, Media `[M]`, and Stage `[S]` channels are supported."
            if has_community
            else (
                "⚠️ **Community Mode is NOT enabled** in Server Settings → Enable Community. "
                "Announcement `[A]`, Forum `[F]`, Media `[M]`, and Stage `[S]` channels require Community Mode (otherwise they fall back to standard Text/Voice)."
            )
        )

        embed = make_embed(
            title="🏗️ Server Channel & Permission Setup",
            description=(
                f"Ready to create/sync **{len(chosen_cats)}** category(ies) and **{total_ch}** channel(s) "
                "with role overwrites for Leadership, Moderation, Judging, `Topic Moderator`, `Event Staff`, "
                "`Coach`/`Mentor`, `Restricted Access`, `Debate Cooldown`, and `Muted`.\n\n"
                f"{community_note}\n\n"
                "💡 *Tip: Run `/roles setup_server` first so all 100 roles exist when channel permissions are applied!*"
            ),
            color=Colors.PRIMARY,
        )
        view = ChannelSetupConfirmView(self, interaction.user.id, chosen_cats)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(
        name="blueprint",
        description="Browse the full 15-category, 179-channel blueprint and permission policies",
    )
    @app_commands.guild_only()
    async def channels_blueprint(self, interaction: discord.Interaction) -> None:
        view = BlueprintView(interaction.user.id)
        await interaction.response.send_message(
            embed=view.build_embed(), view=view, ephemeral=True
        )

    @app_commands.command(name="lock", description="Lock the current channel for @everyone with an Unlock button")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def channels_lock(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        if not isinstance(interaction.channel, (discord.TextChannel, discord.ForumChannel)):
            await interaction.response.send_message(
                "Only text or forum channels can be locked here.", ephemeral=True
            )
            return
        await interaction.response.defer()
        overwrite = interaction.channel.overwrites_for(interaction.guild.default_role)
        overwrite.send_messages = False
        overwrite.send_messages_in_threads = False
        overwrite.create_public_threads = False
        await interaction.channel.set_permissions(
            interaction.guild.default_role,
            overwrite=overwrite,
            reason=f"Locked by {interaction.user}",
        )
        view = discord.ui.View(timeout=None)
        view.add_item(
            ChannelLockButton(
                action="unlock",
                channel_id=interaction.channel.id,
                label="Unlock Channel",
                emoji="🔓",
                style=discord.ButtonStyle.success,
            )
        )
        embed = make_embed(
            title="🔒 Channel Locked",
            description=f"{interaction.channel.mention} was locked by {interaction.user.mention}.",
            color=Colors.DANGER,
        )
        await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="unlock", description="Unlock the current channel for @everyone with a Lock button")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def channels_unlock(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        if not isinstance(interaction.channel, (discord.TextChannel, discord.ForumChannel)):
            await interaction.response.send_message(
                "Only text or forum channels can be unlocked here.", ephemeral=True
            )
            return
        await interaction.response.defer()
        overwrite = interaction.channel.overwrites_for(interaction.guild.default_role)
        overwrite.send_messages = None
        overwrite.send_messages_in_threads = None
        overwrite.create_public_threads = None
        await interaction.channel.set_permissions(
            interaction.guild.default_role,
            overwrite=overwrite,
            reason=f"Unlocked by {interaction.user}",
        )
        view = discord.ui.View(timeout=None)
        view.add_item(
            ChannelLockButton(
                action="lock",
                channel_id=interaction.channel.id,
                label="Lock Channel",
                emoji="🔒",
                style=discord.ButtonStyle.danger,
            )
        )
        embed = make_embed(
            title="🔓 Channel Unlocked",
            description=f"{interaction.channel.mention} was unlocked by {interaction.user.mention}.",
            color=Colors.SUCCESS,
        )
        await interaction.followup.send(embed=embed, view=view)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(ChannelsCog(bot))
