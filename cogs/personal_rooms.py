"""Member-owned voice rooms with persistent settings and controls."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands

from cogs.community import readable_name
from cogs.voice_activities import allow_activities
from cogs.voice_activities import is_on as activities_are_on
from utils.embeds import Colors, make_embed

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.personal_rooms")
_CREATE_COOLDOWN = 300
_EMPTY_DELETE_DELAY = 20


def _ids(settings: dict[str, Any], key: str) -> list[int]:
    try:
        return [int(value) for value in json.loads(settings.get(key, "[]"))]
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _display_name(member: discord.Member) -> str:
    name = readable_name(member.display_name).strip(" .-'_") or "Member"
    return name[:80]


def _is_room_moderator(member: discord.Member, bot: DebateBot) -> bool:
    if member.guild_permissions.administrator or member.guild_permissions.moderate_members:
        return True
    role_ids = {
        getattr(bot.config, name, None)
        for name in ("moderator_role_id", "head_moderator_role_id", "administrator_role_id")
    }
    return any(role.id in role_ids for role in member.roles)


class RenameRoomModal(discord.ui.Modal, title="Rename Voice Room"):
    name = discord.ui.TextInput(label="Room name", max_length=90, required=True)

    def __init__(self, cog: PersonalRoomsCog, channel_id: int) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.channel_id = channel_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.rename_room(interaction, self.channel_id, str(self.name.value))


class RoomLimitModal(discord.ui.Modal, title="Set Room Limit"):
    limit = discord.ui.TextInput(label="Members (0 to 99; 0 means unlimited)", max_length=2, required=True)

    def __init__(self, cog: PersonalRoomsCog, channel_id: int) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.channel_id = channel_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            value = int(str(self.limit.value).strip())
        except ValueError:
            await interaction.response.send_message("Enter a whole number from 0 to 99.", ephemeral=True)
            return
        if not 0 <= value <= 99:
            await interaction.response.send_message("The room limit must be from 0 to 99.", ephemeral=True)
            return
        await self.cog.set_room_limit(interaction, self.channel_id, value)


class RoomPanelView(discord.ui.View):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.channel_id = channel_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("This control is only available in the server.", ephemeral=True)
            return False
        room = await self.cog.bot.db.get_voice_room(channel_id=self.channel_id)
        if room is None or room["owner_id"] != interaction.user.id:
            await interaction.response.send_message("Only the room owner can use this.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Rename", emoji="\U0001f4dd", style=discord.ButtonStyle.primary, custom_id="personal-room:rename", row=0)
    async def rename(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(RenameRoomModal(self.cog, self.channel_id))

    @discord.ui.button(label="Room Limit", emoji="\U0001f465", style=discord.ButtonStyle.secondary, custom_id="personal-room:limit", row=0)
    async def limit(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(RoomLimitModal(self.cog, self.channel_id))

    @discord.ui.button(label="Lock / Unlock", emoji="\U0001f512", style=discord.ButtonStyle.secondary, custom_id="personal-room:lock", row=0)
    async def lock(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            changed = await self.cog.toggle_lock(interaction.guild, self.channel_id)
            await self.cog.update_panel(interaction.guild, self.channel_id)
        except discord.HTTPException:
            log.exception("Could not change lock state for personal room %s", self.channel_id)
            await interaction.followup.send("Could not update this room right now.", ephemeral=True)
            return
        if changed is not None:
            await interaction.followup.send("Room locked." if changed else "Room unlocked.", ephemeral=True)
        else:
            await interaction.followup.send("Could not update this room right now.", ephemeral=True)

    @discord.ui.button(label="Trust", emoji="\u2705", style=discord.ButtonStyle.success, custom_id="personal-room:trust", row=1)
    async def trust(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        view = TrustMemberView(self.cog, self.channel_id)
        await interaction.response.send_message("Choose a member to trust in this room:", view=view, ephemeral=True)

    @discord.ui.button(label="Untrust", emoji="\u21a9\ufe0f", style=discord.ButtonStyle.secondary, custom_id="personal-room:untrust", row=1)
    async def untrust(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        room = await self.cog.bot.db.get_voice_room(channel_id=self.channel_id)
        trusted = _ids(room or {}, "trusted_ids_json")
        if not trusted:
            await interaction.response.send_message("There are no trusted members to remove.", ephemeral=True)
            return
        view = UntrustMemberView(self.cog, self.channel_id, trusted)
        await interaction.response.send_message("Choose a member to untrust:", view=view, ephemeral=True)

    @discord.ui.button(label="Mod", emoji="\U0001f6e1\ufe0f", style=discord.ButtonStyle.danger, custom_id="personal-room:mod", row=1)
    async def mod(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_message(
            "Choose a room action:", view=RoomModActionView(self.cog, self.channel_id), ephemeral=True
        )

    @discord.ui.button(label="Room Log", emoji="\U0001f4dc", style=discord.ButtonStyle.secondary, custom_id="personal-room:log", row=1)
    async def room_log(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.cog.send_room_log(interaction, self.channel_id)


class TrustMemberView(discord.ui.View):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int) -> None:
        super().__init__(timeout=120)
        self.cog = cog
        self.channel_id = channel_id
        self.add_item(TrustMemberSelect(cog, channel_id))


class TrustMemberSelect(discord.ui.UserSelect):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int) -> None:
        super().__init__(placeholder="Select one member", min_values=1, max_values=1)
        self.cog = cog
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        target = self.values[0]
        try:
            await self.cog.change_trust(interaction, self.channel_id, target.id, True)
        except discord.HTTPException:
            log.exception("Could not trust a member in personal room %s", self.channel_id)
            await interaction.followup.send("Could not update room access right now.", ephemeral=True)


class UntrustMemberView(discord.ui.View):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int, trusted: list[int]) -> None:
        super().__init__(timeout=120)
        self.add_item(UntrustMemberSelect(cog, channel_id, trusted))


class UntrustMemberSelect(discord.ui.Select):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int, trusted: list[int]) -> None:
        self.cog = cog
        self.channel_id = channel_id
        options = [discord.SelectOption(label=f"Member {user_id}", value=str(user_id)) for user_id in trusted[:25]]
        super().__init__(placeholder="Select a trusted member", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await self.cog.change_trust(interaction, self.channel_id, int(self.values[0]), False)
        except discord.HTTPException:
            log.exception("Could not untrust a member in personal room %s", self.channel_id)
            await interaction.followup.send("Could not update room access right now.", ephemeral=True)


class RoomModActionView(discord.ui.View):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int) -> None:
        super().__init__(timeout=120)
        self.add_item(RoomModActionSelect(cog, channel_id))


class RoomModActionSelect(discord.ui.Select):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int) -> None:
        self.cog = cog
        self.channel_id = channel_id
        options = [
            discord.SelectOption(label="Ban from room", value="ban"),
            discord.SelectOption(label="Kick from room", value="kick"),
            discord.SelectOption(label="Mute in room", value="mute"),
            discord.SelectOption(label="Transfer ownership", value="transfer"),
            discord.SelectOption(label="Unban from room", value="unban"),
            discord.SelectOption(label="Unmute in room", value="unmute"),
        ]
        super().__init__(placeholder="Choose an action", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        action = self.values[0]
        room = await self.cog.bot.db.get_voice_room(channel_id=self.channel_id)
        if not room:
            await interaction.response.send_message("This room is no longer available.", ephemeral=True)
            return
        if action in {"unban", "unmute"}:
            key = "banned_ids_json" if action == "unban" else "muted_ids_json"
            ids = _ids(room, key)
            if not ids:
                await interaction.response.send_message("There are no members to select for that action.", ephemeral=True)
                return
            await interaction.response.edit_message(
                content="Choose a member:", view=RoomStoredTargetView(self.cog, self.channel_id, action, ids)
            )
        else:
            await interaction.response.edit_message(
                content="Choose a member:", view=RoomActionTargetView(self.cog, self.channel_id, action)
            )


class RoomActionTargetView(discord.ui.View):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int, action: str) -> None:
        super().__init__(timeout=120)
        self.add_item(RoomActionTargetSelect(cog, channel_id, action))


class RoomActionTargetSelect(discord.ui.UserSelect):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int, action: str) -> None:
        super().__init__(placeholder="Select one member", min_values=1, max_values=1)
        self.cog = cog
        self.channel_id = channel_id
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        target = self.values[0]
        if not isinstance(target, discord.Member):
            await interaction.response.send_message("Select a current server member.", ephemeral=True)
            return
        try:
            await self.cog.apply_member_action(interaction, self.channel_id, self.action, target)
        except discord.HTTPException:
            log.exception("Could not complete %s action in personal room %s", self.action, self.channel_id)
            await interaction.followup.send("Could not complete that room action right now.", ephemeral=True)


class RoomStoredTargetView(discord.ui.View):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int, action: str, ids: list[int]) -> None:
        super().__init__(timeout=120)
        self.add_item(RoomStoredTargetSelect(cog, channel_id, action, ids))


class RoomStoredTargetSelect(discord.ui.Select):
    def __init__(self, cog: PersonalRoomsCog, channel_id: int, action: str, ids: list[int]) -> None:
        self.cog = cog
        self.channel_id = channel_id
        self.action = action
        options = [discord.SelectOption(label=f"Member {user_id}", value=str(user_id)) for user_id in ids[:25]]
        super().__init__(placeholder="Select one member", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await self.cog.apply_stored_action(interaction, self.channel_id, self.action, int(self.values[0]))
        except discord.HTTPException:
            log.exception("Could not complete %s action in personal room %s", self.action, self.channel_id)
            await interaction.followup.send("Could not complete that room action right now.", ephemeral=True)


class PersonalRoomsCog(commands.Cog):
    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._restored_guilds: set[int] = set()
        self._panel_locks: dict[int, asyncio.Lock] = {}
        self._restore_task: asyncio.Task[None] | None = None

    async def cog_load(self) -> None:
        # asyncio.create_task uses the loop already running inside cog_load, so this
        # works during tests and tooling that load extensions before login.
        self._restore_task = asyncio.create_task(
            self._restore_after_ready(), name="personal_rooms_restore"
        )

    async def cog_unload(self) -> None:
        if self._restore_task is not None:
            self._restore_task.cancel()
            try:
                await self._restore_task
            except (asyncio.CancelledError, Exception):
                pass
            self._restore_task = None

    async def _restore_after_ready(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            # Extension loaded outside a live client (tests/tooling); on_ready
            # performs the same idempotent restore once the bot is connected.
            return
        for guild in self.bot.guilds:
            await self.restore_rooms(guild)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            await self.restore_rooms(guild)

    async def restore_rooms(self, guild: discord.Guild) -> None:
        if guild.id in self._restored_guilds:
            return
        self._restored_guilds.add(guild.id)
        hub_id = self.bot.config.create_room_hub_channel_id
        hub = guild.get_channel(hub_id) if hub_id else None
        if not isinstance(hub, discord.VoiceChannel):
            log.error("Join-to-create voice channel %s is missing from guild %s", hub_id, guild.id)
        category_id = self.bot.config.create_room_category_id
        category = guild.get_channel(category_id) if category_id else None
        if not isinstance(category, discord.CategoryChannel):
            log.error("Personal voice-room category %s is missing from guild %s", category_id, guild.id)
        elif isinstance(hub, discord.VoiceChannel) and hub.category_id != category.id:
            log.warning(
                "Join-to-create channel %s is outside configured personal-room category %s",
                hub.id,
                category.id,
            )
        rooms = await self.bot.db.list_voice_rooms(guild.id)
        for room in rooms:
            channel_id = int(room["channel_id"])
            if channel_id < 1:
                continue
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.VoiceChannel):
                await self.bot.db.delete_voice_room(owner_id=room["owner_id"])
                continue
            try:
                await self._apply_settings(guild, channel, room["owner_id"], room)
            except discord.HTTPException:
                log.exception("Could not restore settings for personal room %s", channel_id)
            await self._post_panel(guild, channel, room["owner_id"])

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        moved = before.channel is not None and after.channel is not None and before.channel != after.channel
        if before.channel and before.channel.id != (after.channel.id if after.channel else None):
            old = await self.bot.db.get_voice_room(channel_id=before.channel.id)
            if old:
                await self.bot.db.record_voice_room_event(
                    member.guild.id, before.channel.id, member.id, "moved out" if moved else "left"
                )
                await self.update_panel(member.guild, before.channel.id)
                self.bot.loop.create_task(self._delete_if_empty(member.guild, before.channel.id))
        if after.channel and before.channel != after.channel:
            room = await self.bot.db.get_voice_room(channel_id=after.channel.id)
            if room:
                await self.bot.db.record_voice_room_event(
                    member.guild.id, after.channel.id, member.id, "moved in" if moved else "joined"
                )
                await self.update_panel(member.guild, after.channel.id)
        hub_id = self.bot.config.create_room_hub_channel_id
        if after.channel and hub_id and after.channel.id == hub_id and (not before.channel or before.channel.id != hub_id):
            log.info("Member %s joined personal-room hub %s", member.id, hub_id)
            await self._create_or_join_room(member)

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel
    ) -> None:
        if not isinstance(after, discord.VoiceChannel):
            return
        room = await self.bot.db.get_voice_room(channel_id=after.id)
        if room:
            if room.get("panel_message_id"):
                await self.update_panel(after.guild, after.id)

    async def _create_or_join_room(self, member: discord.Member) -> None:
        existing = await self.bot.db.get_voice_room(owner_id=member.id)
        if existing and int(existing["channel_id"]) > 0:
            room = member.guild.get_channel(int(existing["channel_id"]))
            if isinstance(room, discord.VoiceChannel):
                try:
                    await member.move_to(room, reason="Returning to personal voice room")
                    return
                except discord.HTTPException:
                    log.exception("Could not move room owner %s to their room", member.id)
        category_id = self.bot.config.create_room_category_id
        category = member.guild.get_channel(category_id) if category_id else None
        if not isinstance(category, discord.CategoryChannel):
            await self._notify_hub(member, "Personal rooms are not available right now. Please contact the moderators.")
            return
        if not await self.bot.db.voice_room_cooldown_ready(member.guild.id, member.id, _CREATE_COOLDOWN):
            await self._notify_hub(member, "You can create another room after your room cooldown ends.")
            return
        settings = await self.bot.db.get_voice_settings(member.id, member.guild.id)
        default_name = f"{_display_name(member)}'s VC"
        channel_name = (settings.get("custom_name") or default_name)[:100]
        try:
            room = await member.guild.create_voice_channel(
                channel_name,
                category=category,
                user_limit=int(settings.get("user_limit", 0)),
                reason=f"Personal room for {member} ({member.id})",
            )
            created_at = time.time()
            await self.bot.db.save_voice_room(
                owner_id=member.id, guild_id=member.guild.id, channel_id=room.id,
                custom_name=settings.get("custom_name"), user_limit=int(settings.get("user_limit", 0)),
                locked=bool(settings.get("locked", 0)), trusted_ids=_ids(settings, "trusted_ids_json"),
                banned_ids=_ids(settings, "banned_ids_json"), muted_ids=_ids(settings, "muted_ids_json"),
                created_at=created_at,
                last_rename_at=settings.get("last_rename_at"),
            )
            await self._apply_settings(member.guild, room, member.id, settings)
            await self._post_panel(member.guild, room, member.id, created_at=created_at)
            await member.move_to(room, reason="Personal room created")
        except discord.HTTPException as exc:
            log.exception("Could not create personal room for %s: %s", member.id, exc)
            await self._notify_hub(member, "I could not create your room just now. Please try again shortly.")

    async def _notify_hub(self, member: discord.Member, text: str) -> None:
        hub = member.guild.get_channel(self.bot.config.create_room_hub_channel_id or 0)
        if isinstance(hub, discord.VoiceChannel):
            try:
                await hub.send(text, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

    async def _delete_if_empty(self, guild: discord.Guild, channel_id: int) -> None:
        await asyncio.sleep(_EMPTY_DELETE_DELAY)
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.VoiceChannel) or channel.members:
            return
        room = await self.bot.db.get_voice_room(channel_id=channel_id)
        if not room:
            return
        try:
            await channel.delete(reason="Personal room empty")
        except discord.HTTPException:
            log.exception("Could not delete empty personal room %s", channel_id)
            return
        await self.bot.db.delete_voice_room(channel_id=channel_id)
        self._panel_locks.pop(channel_id, None)

    async def _apply_settings(
        self, guild: discord.Guild, channel: discord.VoiceChannel, owner_id: int, settings: dict[str, Any]
    ) -> None:
        everyone = channel.overwrites_for(guild.default_role)
        everyone.connect = False if settings.get("locked") else None
        if activities_are_on(self.bot, guild.id):
            allow_activities(everyone)
        await channel.set_permissions(guild.default_role, overwrite=everyone, reason="Apply personal room lock")
        owner = guild.get_member(owner_id)
        if owner:
            await self._set_member_permissions(channel, owner, allow_connect=True)
        for user_id in _ids(settings, "trusted_ids_json"):
            member = guild.get_member(user_id)
            if member:
                await self._set_member_permissions(channel, member, allow_connect=True)
        for user_id in _ids(settings, "banned_ids_json"):
            target = guild.get_member(user_id) or discord.Object(id=user_id)
            current = channel.overwrites_for(target)
            current.view_channel = False
            current.connect = False
            await channel.set_permissions(target, overwrite=current, reason="Apply personal room ban")
        for user_id in _ids(settings, "muted_ids_json"):
            target = guild.get_member(user_id) or discord.Object(id=user_id)
            current = channel.overwrites_for(target)
            current.speak = False
            await channel.set_permissions(target, overwrite=current, reason="Apply personal room mute")

    async def _set_member_permissions(
        self, channel: discord.VoiceChannel, member: discord.Member, *, allow_connect: bool
    ) -> None:
        muted_role_id = self.bot.config.muted_role_id
        if muted_role_id and any(role.id == muted_role_id for role in member.roles):
            return
        overwrite = channel.overwrites_for(member)
        overwrite.view_channel = True
        overwrite.connect = True if allow_connect else None
        await channel.set_permissions(member, overwrite=overwrite, reason="Apply personal room access")

    async def _post_panel(
        self, guild: discord.Guild, channel: discord.VoiceChannel, owner_id: int,
        *, created_at: float | None = None,
    ) -> None:
        lock = self._panel_locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            room = await self.bot.db.get_voice_room(owner_id=owner_id)
            if not room:
                return
            message: discord.Message | None = None
            panel_id = room.get("panel_message_id")
            if panel_id:
                try:
                    message = await channel.fetch_message(panel_id)
                except discord.NotFound:
                    message = None
                except discord.HTTPException:
                    log.exception("Could not fetch personal room panel %s", panel_id)
                    return

            if message is None:
                existing = await self._find_room_panels(channel)
                if existing:
                    message = min(existing, key=lambda item: item.created_at)

            embed = self._panel_embed(guild, channel, room, created_at or room["created_at"])
            view = RoomPanelView(self, channel.id)
            if message is None:
                try:
                    message = await channel.send(
                        embed=embed,
                        view=view,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except discord.HTTPException:
                    log.exception("Could not post personal room panel for %s", channel.id)
                    return
            else:
                try:
                    await message.edit(
                        embed=embed,
                        view=view,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except discord.HTTPException:
                    log.exception("Could not refresh personal room panel %s", message.id)
                    return

            await self.bot.db.update_voice_room(owner_id, panel_message_id=message.id)
            self.bot.add_view(view, message_id=message.id)
            await self._remove_duplicate_room_panels(channel, keep_message_id=message.id)

    async def _find_room_panels(self, channel: discord.VoiceChannel) -> list[discord.Message]:
        bot_user = self.bot.user
        if bot_user is None:
            return []
        panels: list[discord.Message] = []
        try:
            async for message in channel.history(limit=100, oldest_first=False):
                if message.author.id == bot_user.id and any(
                    embed.title == "Voice Control Panel" for embed in message.embeds
                ):
                    panels.append(message)
        except discord.HTTPException:
            log.exception("Could not scan panel messages in personal room %s", channel.id)
        return panels

    async def _remove_duplicate_room_panels(
        self, channel: discord.VoiceChannel, *, keep_message_id: int
    ) -> None:
        for message in await self._find_room_panels(channel):
            if message.id == keep_message_id:
                continue
            try:
                # pyrefly: ignore[unexpected-keyword]
                await message.delete(reason="Removing duplicate personal room control panel")
            except discord.HTTPException:
                log.exception("Could not remove duplicate room panel %s", message.id)

    def _panel_embed(
        self, guild: discord.Guild, channel: discord.VoiceChannel, room: dict[str, Any], created_at: float
    ) -> discord.Embed:
        owner = guild.get_member(room["owner_id"])
        limit = int(room.get("user_limit", 0))
        trusted = _ids(room, "trusted_ids_json")
        banned = _ids(room, "banned_ids_json")
        owner_status = "In room" if owner and owner.voice and owner.voice.channel == channel else "Away"
        created = discord.utils.format_dt(datetime.fromtimestamp(created_at, timezone.utc), style="R")
        locked = bool(room.get("locked"))
        # Decoration only: the same ten fields carrying the same values, with
        # glyphs and a crest thumbnail. Colour follows the lock state so the
        # panel reads at a glance.
        embed = make_embed(
            title="\U0001f3a7\u2002Voice Control Panel",
            color=Colors.DANGER if locked else Colors.PRIMARY,
        )
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.add_field(name="\U0001f3f7\ufe0f\u2002Room", value=f"**{channel.name}**", inline=True)
        embed.add_field(
            name="\U0001f451\u2002Owner",
            value=owner.mention if owner else f"`{room['owner_id']}`",
            inline=True,
        )
        embed.add_field(
            name="\U0001f3a4\u2002Voice Status",
            value=f"\U0001f7e2 {owner_status}" if owner_status == "In room" else f"\u26aa {owner_status}",
            inline=True,
        )
        embed.add_field(
            name="\U0001f465\u2002Members",
            value=f"**{len(channel.members)}** / {limit or 'Unlimited'}",
            inline=True,
        )
        embed.add_field(name="\U0001f30d\u2002Region", value=channel.rtc_region or "Automatic", inline=True)
        embed.add_field(name="\U0001f4e1\u2002Bitrate", value=f"{channel.bitrate // 1000} kbps", inline=True)
        embed.add_field(
            name="\U0001f6aa\u2002Access",
            value="\U0001f512 **Locked**" if locked else "\U0001f513 Unlocked",
            inline=True,
        )
        embed.add_field(name="\u2705\u2002Trusted", value=str(len(trusted)), inline=True)
        embed.add_field(name="\U0001f6ab\u2002Banned", value=str(len(banned)), inline=True)
        embed.add_field(name="\U0001f556\u2002Created", value=created, inline=True)
        embed.set_footer(text="Only the room owner can use these controls")
        return embed

    async def update_panel(self, guild: discord.Guild, channel_id: int) -> None:
        room = await self.bot.db.get_voice_room(channel_id=channel_id)
        channel = guild.get_channel(channel_id)
        if not room or not isinstance(channel, discord.VoiceChannel):
            return
        message = None
        if room.get("panel_message_id"):
            try:
                message = await channel.fetch_message(room["panel_message_id"])
            except discord.NotFound:
                pass
            except discord.HTTPException:
                log.exception("Could not fetch personal room panel %s", room["panel_message_id"])
                return
        if message is None:
            await self._post_panel(guild, channel, room["owner_id"])
            return
        try:
            await message.edit(
                embed=self._panel_embed(guild, channel, room, room["created_at"]),
                view=RoomPanelView(self, channel.id),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            log.exception("Could not update personal room panel %s", channel.id)

    async def _owner_room(
        self, interaction: discord.Interaction, channel_id: int
    ) -> tuple[discord.VoiceChannel, dict[str, Any]] | None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return None
        room = await self.bot.db.get_voice_room(channel_id=channel_id)
        channel = interaction.guild.get_channel(channel_id)
        if not room or room["owner_id"] != interaction.user.id or not isinstance(channel, discord.VoiceChannel):
            return None
        return channel, room

    async def _say_room(self, guild: discord.Guild, channel_id: int, text: str) -> None:
        channel = guild.get_channel(channel_id)
        if isinstance(channel, discord.VoiceChannel):
            try:
                await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.debug("Could not post room notice in channel %s", channel_id)

    async def rename_room(self, interaction: discord.Interaction, channel_id: int, name: str) -> None:
        owned = await self._owner_room(interaction, channel_id)
        if owned is None:
            await interaction.response.send_message("Only the room owner can use this.", ephemeral=True)
            return
        channel, room = owned
        now = time.time()
        settings = await self.bot.db.get_voice_settings(interaction.user.id, interaction.guild.id)
        last = settings.get("last_rename_at")
        if last and now - float(last) < 300:
            remain = int(300 - (now - float(last)))
            await interaction.response.send_message(f"Please wait {remain // 60 + 1} minute(s) before requesting another name review.", ephemeral=True)
            return
        moderator = getattr(self.bot, "groq_moderator", None)
        if moderator is None:
            await interaction.response.send_message("Name review is unavailable right now. Please try again shortly.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        approved, explanation = await moderator.review_room_name(name)
        if not approved:
            if "couldn't check" in explanation.casefold():
                await interaction.followup.send("I could not review that name right now. Please try again shortly.", ephemeral=True)
                return
            await self.bot.db.update_voice_room(
                room["owner_id"], last_rename_at=now
            )
            await interaction.followup.send("That room name is not allowed. Please wait five minutes before requesting another name.", ephemeral=True)
            await self._say_room(interaction.guild, channel_id, f"<@{interaction.user.id}>, that room name was not allowed. You can request another rename after five minutes.")
            return
        try:
            await channel.edit(name=name.strip()[:100], reason=f"Personal room renamed by owner {interaction.user.id}")
        except discord.HTTPException as exc:
            if exc.status == 429:
                await interaction.followup.send("Discord is limiting channel renames. Please try again shortly.", ephemeral=True)
            else:
                await interaction.followup.send("Could not rename the room right now.", ephemeral=True)
            return
        await self.bot.db.update_voice_room(room["owner_id"], custom_name=name.strip()[:100])
        await self.update_panel(interaction.guild, channel_id)
        await interaction.followup.send("Room name updated.", ephemeral=True)

    async def set_room_limit(self, interaction: discord.Interaction, channel_id: int, limit: int) -> None:
        owned = await self._owner_room(interaction, channel_id)
        if owned is None:
            await interaction.response.send_message("Only the room owner can use this.", ephemeral=True)
            return
        channel, room = owned
        await interaction.response.defer(ephemeral=True)
        try:
            await channel.edit(user_limit=limit, reason=f"Room limit changed by {interaction.user}")
            await self.bot.db.update_voice_room(room["owner_id"], user_limit=limit)
        except discord.HTTPException:
            await interaction.followup.send("Could not update the room limit.", ephemeral=True)
            return
        await self.update_panel(interaction.guild, channel_id)
        await interaction.followup.send("Room limit updated.", ephemeral=True)

    async def toggle_lock(self, guild: discord.Guild, channel_id: int) -> bool | None:
        room = await self.bot.db.get_voice_room(channel_id=channel_id)
        channel = guild.get_channel(channel_id)
        if not room or not isinstance(channel, discord.VoiceChannel):
            return None
        locked = not bool(room.get("locked"))
        await self.bot.db.update_voice_room(room["owner_id"], locked=int(locked))
        settings = await self.bot.db.get_voice_room(owner_id=room["owner_id"])
        if settings:
            await self._apply_settings(guild, channel, room["owner_id"], settings)
        return locked

    async def change_trust(
        self, interaction: discord.Interaction, channel_id: int, user_id: int, trust: bool
    ) -> None:
        owned = await self._owner_room(interaction, channel_id)
        if owned is None:
            await interaction.response.send_message("Only the room owner can use this.", ephemeral=True)
            return
        channel, room = owned
        if user_id == interaction.user.id:
            await interaction.response.send_message("You cannot change your own room access this way.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        trusted = set(_ids(room, "trusted_ids_json"))
        banned = set(_ids(room, "banned_ids_json"))
        if trust:
            trusted.add(user_id)
            banned.discard(user_id)
        else:
            trusted.discard(user_id)
        await self.bot.db.update_voice_room(
            room["owner_id"], trusted_ids_json=json.dumps(sorted(trusted)), banned_ids_json=json.dumps(sorted(banned))
        )
        target = interaction.guild.get_member(user_id) or discord.Object(id=user_id)
        overwrite = channel.overwrites_for(target)
        if trust:
            member = interaction.guild.get_member(user_id)
            if member:
                await self._set_member_permissions(channel, member, allow_connect=True)
        elif user_id not in banned:
            overwrite.view_channel = None
            overwrite.connect = None
            await channel.set_permissions(target, overwrite=overwrite, reason="Member untrusted in personal room")
        await self.update_panel(interaction.guild, channel_id)
        await interaction.followup.send("Member trusted in this room." if trust else "Member untrusted.", ephemeral=True)

    async def apply_member_action(
        self, interaction: discord.Interaction, channel_id: int, action: str, target: discord.Member
    ) -> None:
        owned = await self._owner_room(interaction, channel_id)
        if owned is None:
            await interaction.response.send_message("Only the room owner can use this.", ephemeral=True)
            return
        channel, room = owned
        if target.bot or target.id == interaction.user.id or _is_room_moderator(target, self.bot):
            await interaction.response.send_message("You cannot target yourself, bots, or moderators and administrators.", ephemeral=True)
            return
        if action == "transfer" and (target.voice is None or target.voice.channel != channel):
            await interaction.response.send_message("The new owner must be inside this room.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if action == "transfer":
            await self.transfer_owner(interaction, channel, room, target)
            return
        if action == "kick":
            if target.voice and target.voice.channel == channel:
                await target.move_to(None, reason=f"Removed from personal room by {interaction.user}")
            await self._say_room(interaction.guild, channel_id, f"{target.display_name} was removed from this room.")
        elif action == "ban":
            banned = set(_ids(room, "banned_ids_json")); banned.add(target.id)
            trusted = set(_ids(room, "trusted_ids_json")); trusted.discard(target.id)
            await self.bot.db.update_voice_room(
                room["owner_id"], banned_ids_json=json.dumps(sorted(banned)), trusted_ids_json=json.dumps(sorted(trusted))
            )
            overwrite = channel.overwrites_for(target)
            overwrite.view_channel = False; overwrite.connect = False
            await channel.set_permissions(target, overwrite=overwrite, reason="Banned from personal room")
            if target.voice and target.voice.channel == channel:
                await target.move_to(None, reason="Banned from personal room")
            await self._say_room(interaction.guild, channel_id, f"{target.display_name} was banned from this room.")
        elif action == "mute":
            muted = set(_ids(room, "muted_ids_json")); muted.add(target.id)
            await self.bot.db.update_voice_room(room["owner_id"], muted_ids_json=json.dumps(sorted(muted)))
            overwrite = channel.overwrites_for(target); overwrite.speak = False
            await channel.set_permissions(target, overwrite=overwrite, reason="Muted in personal room")
            await self._say_room(interaction.guild, channel_id, f"{target.display_name} was muted in this room.")
        await self.bot.db.record_voice_room_event(interaction.guild.id, channel_id, target.id, f"{action} by owner")
        await self.update_panel(interaction.guild, channel_id)
        await interaction.followup.send("Room action completed.", ephemeral=True)

    async def apply_stored_action(
        self, interaction: discord.Interaction, channel_id: int, action: str, user_id: int
    ) -> None:
        owned = await self._owner_room(interaction, channel_id)
        if owned is None:
            await interaction.response.send_message("Only the room owner can use this.", ephemeral=True)
            return
        channel, room = owned
        await interaction.response.defer(ephemeral=True)
        target = interaction.guild.get_member(user_id) or discord.Object(id=user_id)
        if action == "unban":
            banned = set(_ids(room, "banned_ids_json")); banned.discard(user_id)
            await self.bot.db.update_voice_room(room["owner_id"], banned_ids_json=json.dumps(sorted(banned)))
            overwrite = channel.overwrites_for(target); overwrite.view_channel = None; overwrite.connect = None
            await channel.set_permissions(target, overwrite=overwrite, reason="Unbanned from personal room")
        else:
            muted = set(_ids(room, "muted_ids_json")); muted.discard(user_id)
            await self.bot.db.update_voice_room(room["owner_id"], muted_ids_json=json.dumps(sorted(muted)))
            overwrite = channel.overwrites_for(target); overwrite.speak = None
            await channel.set_permissions(target, overwrite=overwrite, reason="Unmuted in personal room")
        await self._say_room(interaction.guild, channel_id, f"<@{user_id}> was {action}ed in this room.")
        await self.update_panel(interaction.guild, channel_id)
        await interaction.followup.send("Room action completed.", ephemeral=True)

    async def transfer_owner(
        self, interaction: discord.Interaction, channel: discord.VoiceChannel,
        room: dict[str, Any], new_owner: discord.Member,
    ) -> None:
        existing = await self.bot.db.get_voice_room(owner_id=new_owner.id)
        if existing and int(existing["channel_id"]) > 0 and int(existing["channel_id"]) != channel.id:
            await interaction.followup.send("That member already owns another personal room.", ephemeral=True)
            return
        settings = await self.bot.db.get_voice_settings(new_owner.id, interaction.guild.id)
        custom_name = settings.get("custom_name") or f"{_display_name(new_owner)}'s VC"
        try:
            await channel.edit(name=custom_name[:100], user_limit=int(settings.get("user_limit", 0)), reason=f"Room ownership transferred by {interaction.user}")
        except discord.HTTPException:
            await interaction.followup.send("Could not transfer this room right now.", ephemeral=True)
            return
        old_user_ids = {
            room["owner_id"],
            *_ids(room, "trusted_ids_json"),
            *_ids(room, "banned_ids_json"),
            *_ids(room, "muted_ids_json"),
        }
        for user_id in old_user_ids:
            target = interaction.guild.get_member(user_id) or discord.Object(id=user_id)
            await channel.set_permissions(target, overwrite=None, reason="Clear former owner's room settings")
        await self.bot.db.delete_voice_room(owner_id=room["owner_id"])
        await self.bot.db.save_voice_room(
            owner_id=new_owner.id, guild_id=interaction.guild.id, channel_id=channel.id,
            custom_name=settings.get("custom_name"), user_limit=int(settings.get("user_limit", 0)),
            locked=bool(settings.get("locked", 0)), trusted_ids=_ids(settings, "trusted_ids_json"),
            banned_ids=_ids(settings, "banned_ids_json"), muted_ids=_ids(settings, "muted_ids_json"),
            created_at=room["created_at"], panel_message_id=room.get("panel_message_id"),
            last_rename_at=settings.get("last_rename_at"),
        )
        await self._apply_settings(interaction.guild, channel, new_owner.id, settings)
        await self.update_panel(interaction.guild, channel.id)
        await self._say_room(interaction.guild, channel.id, f"Room ownership was transferred to {new_owner.display_name}.")
        await self.bot.db.record_voice_room_event(interaction.guild.id, channel.id, new_owner.id, "ownership transferred")
        await interaction.followup.send("Room ownership transferred.", ephemeral=True)

    async def send_room_log(self, interaction: discord.Interaction, channel_id: int) -> None:
        events = await self.bot.db.get_voice_room_events(interaction.guild.id, channel_id)
        if not events:
            await interaction.response.send_message("There are no room events yet.", ephemeral=True)
            return
        lines = []
        for event in reversed(events):
            stamp = discord.utils.format_dt(datetime.fromtimestamp(event["created_at"], timezone.utc), style="t")
            member = interaction.guild.get_member(event["user_id"])
            name = member.display_name if member else f"Member {event['user_id']}"
            lines.append(f"{stamp} — {name}: {event['action']}")
        channel = interaction.guild.get_channel(channel_id)
        if not isinstance(channel, discord.VoiceChannel):
            await interaction.response.send_message("This room is no longer available.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await channel.send(
                "**Recent room activity**\n" + "\n".join(lines)[:1850],
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            await interaction.followup.send("Could not post the room log right now.", ephemeral=True)
            return
        await interaction.followup.send("Room activity posted in the room chat.", ephemeral=True)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(PersonalRoomsCog(bot))
