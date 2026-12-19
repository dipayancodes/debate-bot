"""Role hierarchy setup, self-assign button panels, and staff role assignment cog."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors, make_embed
from utils.role_catalog import (
    CATEGORY_ORDER,
    ROLE_CATALOG,
    SELF_ASSIGN_CATEGORIES,
    STAFF_ASSIGN_CATEGORIES,
    RoleSpec,
    build_permissions,
    roles_by_category,
)

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger(__name__)


def _find_role(guild: discord.Guild, name: str) -> discord.Role | None:
    target = name.casefold()
    for role in guild.roles:
        if not role.is_default() and not role.managed and role.name.casefold() == target:
            return role
    return None


def build_role_hub_embed() -> discord.Embed:
    return make_embed(
        title="🎭 Server Role Selection",
        description=(
            "Customize your profile and debate preferences using the buttons below!\n\n"
            "• 📚 **Topic Interests** — Pick topics you love debating (`15` roles)\n"
            "• 🎭 **Debate Styles** — Show your style & availability (`9` roles)\n"
            "• 🏛️ **Format Specialist** — Highlight formats you compete in (`8` roles)\n"
            "• 🔔 **Notifications** — Opt into server & event alerts (`7` roles)\n"
            "• 👤 **My Self-Roles** — View or clear your current self-assigned roles"
        ),
        color=Colors.PRIMARY,
        footer="Click any button to open your personal toggle board.",
    )


# Kept so older call sites continue to resolve.
_build_role_hub_embed = build_role_hub_embed


def build_role_hub_view() -> discord.ui.View:
    """Build the persistent Self-Assign Role Hub view."""
    view = discord.ui.View(timeout=None)
    view.add_item(
        SelfRoleHubButton("topics", label="Topic Interests", emoji="📚", style=discord.ButtonStyle.primary, row=0)
    )
    view.add_item(
        SelfRoleHubButton("styles", label="Debate Styles", emoji="🎭", style=discord.ButtonStyle.primary, row=0)
    )
    view.add_item(
        SelfRoleHubButton("formats", label="Format Specialist", emoji="🏛️", style=discord.ButtonStyle.primary, row=0)
    )
    view.add_item(
        SelfRoleHubButton("notifications", label="Notifications", emoji="🔔", style=discord.ButtonStyle.secondary, row=1)
    )
    view.add_item(
        SelfRoleHubButton("myroles", label="My Self-Roles", emoji="👤", style=discord.ButtonStyle.secondary, row=1)
    )
    return view


class SelfRoleHubButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"rolehub:(?P<key>topics|styles|formats|notifications|myroles)",
):
    """Persistent button on the Role Hub opening an ephemeral role toggle board."""

    def __init__(
        self,
        key: str,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.primary,
        row: int | None = None,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"rolehub:{key}",
                row=row,
            )
        )
        self.key = key

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> SelfRoleHubButton:
        return cls(
            key=match.group("key"),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
            row=item.row,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This button can only be used inside a server.", ephemeral=True
            )
            return

        if self.key == "myroles":
            self_specs = [r for r in ROLE_CATALOG if r.self_assign]
            self_names = {r.name.casefold() for r in self_specs}
            owned = [
                role.mention
                for role in reversed(interaction.user.roles)
                if role.name.casefold() in self_names
            ]
            embed = make_embed(
                title=f"👤 Your Self-Assigned Roles ({len(owned)})",
                description=" ".join(owned) if owned else "You have not picked any self-assign roles yet.",
                color=Colors.INFO,
            )
            view = ClearSelfRolesView(interaction.user.id)
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            return

        category_name, emoji = SELF_ASSIGN_CATEGORIES[self.key]
        view = SelfRolePickerView(interaction.guild, interaction.user, category_name, emoji)
        await interaction.response.send_message(
            embed=view.build_embed(), view=view, ephemeral=True
        )


class ClearSelfRolesView(discord.ui.View):
    """Ephemeral button to clear all self-assignable roles."""

    def __init__(self, user_id: int) -> None:
        super().__init__(timeout=120)
        self.user_id = user_id

    @discord.ui.button(label="Clear All Self-Roles", emoji="🧹", style=discord.ButtonStyle.danger)
    async def clear_all(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        self_names = {r.name.casefold() for r in ROLE_CATALOG if r.self_assign}
        to_remove = [
            role
            for role in interaction.user.roles
            if role.name.casefold() in self_names
            and role.position < interaction.guild.me.top_role.position
        ]
        if not to_remove:
            await interaction.response.send_message(
                "No removable self-assign roles found.", ephemeral=True
            )
            return
        await interaction.user.remove_roles(*to_remove, reason="User cleared self-assign roles")
        await interaction.response.edit_message(
            embed=make_embed(
                title="👤 Self-Assigned Roles Cleared",
                description=f"Removed **{len(to_remove)}** self-assignable role(s).",
                color=Colors.SUCCESS,
            ),
            view=None,
        )


class SelfRoleToggleButton(discord.ui.Button):
    """Individual role toggle button inside an ephemeral SelfRolePickerView."""

    def __init__(self, role: discord.Role | None, spec: RoleSpec, owned: bool, row: int) -> None:
        label = f"✓ {spec.name}" if owned else spec.name
        super().__init__(
            label=label[:80],
            style=discord.ButtonStyle.success if owned else discord.ButtonStyle.secondary,
            disabled=(role is None),
            row=row,
        )
        self.role_id = role.id if role else None
        self.spec = spec

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, SelfRolePickerView)
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        role = interaction.guild.get_role(self.role_id) if self.role_id else None
        if not role:
            await interaction.response.send_message(
                f"Role **{self.spec.name}** does not exist yet. Ask an admin to run `/roles setup_server`.",
                ephemeral=True,
            )
            return
        if role.position >= interaction.guild.me.top_role.position:
            await interaction.response.send_message(
                f"I cannot manage **{role.name}** because it is above my highest role.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        if role in interaction.user.roles:
            await interaction.user.remove_roles(role, reason="Self-assign role toggle")
            note = f"Removed **{role.name}**."
        else:
            await interaction.user.add_roles(role, reason="Self-assign role toggle")
            note = f"Added **{role.name}**."

        view.rebuild_buttons(interaction.guild, interaction.user)
        await interaction.edit_original_response(
            embed=view.build_embed(status_note=note),
            view=view,
        )


class SelfRolePickerView(discord.ui.View):
    """Ephemeral button board for toggling roles within a self-assign category."""

    def __init__(
        self,
        guild: discord.Guild,
        member: discord.Member,
        category_name: str,
        emoji: str,
    ) -> None:
        super().__init__(timeout=300)
        self.category_name = category_name
        self.emoji = emoji
        self.missing_count = 0
        self.rebuild_buttons(guild, member)

    def rebuild_buttons(self, guild: discord.Guild, member: discord.Member) -> None:
        self.clear_items()
        specs = roles_by_category(self.category_name)
        member_role_ids = {r.id for r in member.roles}
        self.missing_count = 0

        for idx, spec in enumerate(specs[:20]):
            role = _find_role(guild, spec.name)
            if role is None:
                self.missing_count += 1
            owned = bool(role and role.id in member_role_ids)
            self.add_item(SelfRoleToggleButton(role, spec, owned=owned, row=idx // 5))

    def build_embed(self, status_note: str | None = None) -> discord.Embed:
        desc = "Click any button below to toggle that role on or off.\nGreen (`✓`) means currently equipped."
        if self.missing_count:
            desc += f"\n\n⚠️ *{self.missing_count} role(s) not created yet — an admin can run `/roles setup_server`.*"
        if status_note:
            desc += f"\n\n**Last update:** {status_note}"
        return make_embed(
            title=f"{self.emoji} {self.category_name}",
            description=desc,
            color=Colors.PRIMARY,
        )


class CatalogView(discord.ui.View):
    """Interactive category browser for all 100 roles, hierarchy, and hex colors."""

    def __init__(self, author_id: int, page: int = 0) -> None:
        super().__init__(timeout=300)
        self.author_id = author_id
        self.page = page % len(CATEGORY_ORDER)

    def build_embed(self) -> discord.Embed:
        category = CATEGORY_ORDER[self.page]
        specs = roles_by_category(category)
        lines = []
        for idx, r in enumerate(specs, start=1):
            tags = []
            if r.hoist:
                tags.append("Hoisted")
            if r.mentionable:
                tags.append("Mentionable")
            if r.self_assign:
                tags.append("Self-Assign")
            tag_str = f" • *{' / '.join(tags)}*" if tags else ""
            lines.append(f"`{idx:02d}.` **{r.name}** — `{r.hex_color}`{tag_str}")

        return make_embed(
            title=f"🎨 Role Hierarchy ({self.page + 1}/{len(CATEGORY_ORDER)}) — {category}",
            description="\n".join(lines),
            color=specs[0].discord_color if specs else Colors.PRIMARY,
            footer=f"Ordered top-to-bottom • Total catalog: {len(ROLE_CATALOG)} roles",
        )

    async def _turn(self, interaction: discord.Interaction, delta: int) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Run `/roles catalog` to browse on your own.", ephemeral=True
            )
            return
        self.page = (self.page + delta) % len(CATEGORY_ORDER)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="◀ Prev Category", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._turn(i, -1)

    @discord.ui.button(label="Next Category ▶", style=discord.ButtonStyle.primary)
    async def next_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._turn(i, 1)


class PostHubShortcutView(discord.ui.View):
    """One-click button shown after /roles setup_server to post the Self-Assign Panel."""

    def __init__(self, author_id: int) -> None:
        super().__init__(timeout=300)
        self.author_id = author_id

    @discord.ui.button(label="Post Self-Assign Panel Here", emoji="📌", style=discord.ButtonStyle.success)
    async def post_here(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Admin only.", ephemeral=True)
            return
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message("Cannot post in this channel.", ephemeral=True)
            return
        await interaction.channel.send(
            embed=build_role_hub_embed(), view=build_role_hub_view()
        )
        button.disabled = True
        button.label = "Panel Posted!"
        await interaction.response.edit_message(view=self)


class SetupConfirmView(discord.ui.View):
    """Confirmation & execution buttons for /roles setup_server."""

    def __init__(self, cog: RolesCog, author_id: int) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.author_id = author_id

    @discord.ui.button(
        label="Create & Arrange All 100 Roles",
        emoji="🚀",
        style=discord.ButtonStyle.success,
    )
    async def execute_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Admin only.", ephemeral=True)
            return
        if not interaction.guild:
            return

        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(
            embed=make_embed(
                title="⏳ Setting Up Server Roles...",
                description=(
                    f"Creating/updating **{len(ROLE_CATALOG)}** roles and arranging the hierarchy.\n"
                    "This takes ~30–60 seconds due to Discord rate limits. Please wait..."
                ),
                color=Colors.WARNING,
            ),
            view=self,
        )

        report = await self.cog.apply_role_setup(interaction.guild)
        await interaction.edit_original_response(
            embed=report,
            view=PostHubShortcutView(self.author_id),
        )

    @discord.ui.button(label="Browse Colors & Order", emoji="🎨", style=discord.ButtonStyle.primary)
    async def preview_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        view = CatalogView(interaction.user.id)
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
                title="Setup Cancelled",
                description="No roles were created or modified.",
                color=Colors.NEUTRAL,
            ),
            view=None,
        )


class StaffRoleToggleButton(discord.ui.Button):
    """Button for staff to grant or revoke a verified/earned role on a member."""

    def __init__(self, role: discord.Role | None, spec: RoleSpec, owned: bool, row: int) -> None:
        label = f"✓ {spec.name}" if owned else spec.name
        super().__init__(
            label=label[:80],
            style=discord.ButtonStyle.success if owned else discord.ButtonStyle.secondary,
            disabled=(role is None),
            row=row,
        )
        self.role_id = role.id if role else None
        self.spec = spec

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, StaffAssignView)
        if not interaction.guild:
            return
        if interaction.user.id != view.staff_id:
            await interaction.response.send_message(
                "Only the invoking staff member can use this panel.", ephemeral=True
            )
            return

        member = interaction.guild.get_member(view.target_id)
        role = interaction.guild.get_role(self.role_id) if self.role_id else None
        if not member or not role:
            await interaction.response.send_message("Member or role not found.", ephemeral=True)
            return
        if role.position >= interaction.guild.me.top_role.position:
            await interaction.response.send_message(
                f"Cannot manage **{role.name}** — it sits at or above my highest role.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        if role in member.roles:
            await member.remove_roles(role, reason=f"Updated by {interaction.user}")
            note = f"Removed **{role.name}** from {member.mention}."
        else:
            await member.add_roles(role, reason=f"Assigned by {interaction.user}")
            note = f"Assigned **{role.name}** to {member.mention}."

        view.rebuild(interaction.guild, member)
        await interaction.edit_original_response(
            embed=view.build_embed(member, note=note),
            view=view,
        )


class StaffCategorySwitchButton(discord.ui.Button):
    """Switch staff assignment category."""

    def __init__(self, category: str, active: bool) -> None:
        short = {
            "Topic Specialist Roles": "Specialists",
            "Progression Ranks": "Ranks",
            "Achievements": "Achievements",
            "Judging and Coaching": "Judging",
            "Tournament Roles": "Tournament",
        }.get(category, category)
        super().__init__(
            label=short,
            style=discord.ButtonStyle.primary if active else discord.ButtonStyle.secondary,
            row=3,
        )
        self.category = category

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, StaffAssignView)
        if interaction.user.id != view.staff_id or not interaction.guild:
            await interaction.response.send_message("Unauthorized.", ephemeral=True)
            return
        member = interaction.guild.get_member(view.target_id)
        if not member:
            await interaction.response.send_message("Member left the server.", ephemeral=True)
            return
        view.category = self.category
        view.rebuild(interaction.guild, member)
        await interaction.response.edit_message(
            embed=view.build_embed(member), view=view
        )


class StaffAssignView(discord.ui.View):
    """Interactive staff panel to grant/revoke Specialist, Rank, Achievement, Judge, and Tournament roles."""

    def __init__(
        self,
        guild: discord.Guild,
        target: discord.Member,
        staff_id: int,
        category: str = "Topic Specialist Roles",
    ) -> None:
        super().__init__(timeout=300)
        self.target_id = target.id
        self.staff_id = staff_id
        self.category = category
        self.rebuild(guild, target)

    def rebuild(self, guild: discord.Guild, member: discord.Member) -> None:
        self.clear_items()
        specs = roles_by_category(self.category)
        owned_ids = {r.id for r in member.roles}

        for idx, spec in enumerate(specs[:15]):
            role = _find_role(guild, spec.name)
            owned = bool(role and role.id in owned_ids)
            self.add_item(StaffRoleToggleButton(role, spec, owned=owned, row=idx // 5))

        for cat in STAFF_ASSIGN_CATEGORIES:
            self.add_item(StaffCategorySwitchButton(cat, active=(cat == self.category)))

    def build_embed(self, member: discord.Member, note: str | None = None) -> discord.Embed:
        desc = (
            f"Managing **{self.category}** for {member.mention}.\n"
            "Click any role button to grant (`✓`) or revoke it."
        )
        if note:
            desc += f"\n\n**Last change:** {note}"
        return make_embed(
            title=f"🛡️ Staff Role Assignment — {member.display_name}",
            description=desc,
            color=Colors.INFO,
        )


class RolesCog(
    commands.GroupCog,
    group_name="roles",
    description="Create, arrange, and self-assign server roles",
):
    """Slash commands and persistent buttons for server role setup and self-assignment."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    async def apply_role_setup(self, guild: discord.Guild) -> discord.Embed:
        """Create missing roles, style existing ones, and arrange the hierarchy."""
        me = guild.me
        bot_top_pos = me.top_role.position
        bot_perms = me.guild_permissions

        created = 0
        updated = 0
        skipped_above: list[str] = []
        errors: list[str] = []
        catalog_roles: list[discord.Role] = []

        for spec in ROLE_CATALOG:
            existing = _find_role(guild, spec.name)
            perms = build_permissions(spec.perm_preset, bot_perms)

            if existing is not None:
                catalog_roles.append(existing)
                if existing.managed:
                    # Integration-managed roles cannot be edited at all.
                    skipped_above.append(f"{existing.name} (integration-managed)")
                    continue
                if existing.position >= bot_top_pos:
                    skipped_above.append(existing.name)
                    continue
                try:
                    await existing.edit(
                        colour=spec.discord_color,
                        hoist=spec.hoist,
                        mentionable=spec.mentionable,
                        permissions=perms,
                        reason="Debate Bot role setup & styling",
                    )
                    updated += 1
                except discord.HTTPException as exc:
                    errors.append(f"{spec.name}: {exc}")
            else:
                try:
                    new_role = await guild.create_role(
                        name=spec.name,
                        colour=spec.discord_color,
                        hoist=spec.hoist,
                        mentionable=spec.mentionable,
                        permissions=perms,
                        reason="Debate Bot one-time role setup",
                    )
                    catalog_roles.append(new_role)
                    created += 1
                except discord.Forbidden:
                    # Retry without privileged permissions if permission grant was rejected
                    try:
                        new_role = await guild.create_role(
                            name=spec.name,
                            colour=spec.discord_color,
                            hoist=spec.hoist,
                            mentionable=spec.mentionable,
                            reason="Debate Bot one-time role setup (safe permissions)",
                        )
                        catalog_roles.append(new_role)
                        created += 1
                    except discord.HTTPException as exc:
                        errors.append(f"{spec.name}: {exc}")
                except discord.HTTPException as exc:
                    errors.append(f"{spec.name}: {exc}")

        # Re-fetch bot top position in case roles changed
        bot_top_pos = guild.me.top_role.position
        editable_catalog = [
            r
            for r in catalog_roles
            if not r.is_default() and not r.managed and r.position < bot_top_pos
        ]

        # Only the catalog roles are permuted, and only across the position slots
        # they already occupy. Every other role in the server -- separators,
        # integration/bot roles, Muted, and anything the owner added by hand --
        # keeps its exact position, so an existing hierarchy is never flattened.
        reordered = 0
        if len(editable_catalog) > 1:
            slots = sorted((r.position for r in editable_catalog), reverse=True)
            positions = {
                role: slot for role, slot in zip(editable_catalog, slots)
            }
            moved = {role: slot for role, slot in positions.items() if role.position != slot}
            if moved:
                try:
                    await guild.edit_role_positions(
                        positions=positions,
                        reason="Debate Bot catalog hierarchy arrangement",
                    )
                    reordered = len(moved)
                except discord.HTTPException as exc:
                    errors.append(f"Reordering failed: {exc}")

        summary_lines = [
            f"✅ **Created:** `{created}` role(s)",
            f"🎨 **Updated Styling/Colors:** `{updated}` role(s)",
            f"📐 **Hierarchy Arranged:** `{reordered}` catalog role(s) repositioned "
            "(no other server roles were moved)",
        ]
        if skipped_above:
            summary_lines.append(
                f"⚠️ **Skipped (above bot's highest role):** {', '.join(skipped_above[:10])}"
            )
        if errors:
            summary_lines.append(
                f"❌ **Issues ({len(errors)}):** " + "; ".join(errors[:5])
            )

        summary_lines.append(
            "\n💡 **Tip:** In **Server Settings → Roles**, keep the bot's role near the top "
            "(just below `Owner` / `Co-Owner`) so it can assign all ranks, specialist roles, and self-roles!"
        )

        return make_embed(
            title="✅ Role Setup & Hierarchy Complete",
            description="\n".join(summary_lines),
            color=Colors.SUCCESS if not errors else Colors.WARNING,
            footer="Click 'Post Self-Assign Panel Here' below to launch the interactive role board.",
        )

    @app_commands.command(
        name="setup_server",
        description="One-time setup: create, color, and arrange all 100 server roles",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def roles_setup_server(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        bot_role = interaction.guild.me.top_role
        embed = make_embed(
            title="🛠️ One-Time Debate Server Role Setup",
            description=(
                f"This will create any missing roles from the **12-category ({len(ROLE_CATALOG)}-role)** "
                "Debate Server blueprint, apply cohesive colors & hoist settings, and arrange the full hierarchy:\n\n"
                "**Top → Bottom Order:**\n"
                "`1.` Leadership → `2.` Moderation → `3.` Judging & Coaching → `4.` Achievements → "
                "`5.` Progression Ranks *(Grandmaster down to Newcomer)* → `6.` Topic Specialists → "
                "`7.` Tournament Roles → `8.` Topic Interests → `9.` Debate Style → "
                "`10.` Format Specialist → `11.` Notifications → `12.` System Roles\n\n"
                f"**Bot's Current Role:** {bot_role.mention} (position `{bot_role.position}`)\n"
                "⚠️ *Make sure the bot's role is dragged high in Server Settings → Roles so it can sort and assign roles below it.*"
            ),
            color=Colors.PRIMARY,
        )
        view = SetupConfirmView(self, interaction.user.id)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(
        name="panel",
        description="Post the permanent Self-Assign Role Hub with interactive buttons",
    )
    @app_commands.describe(channel="Channel to post the role panel in (defaults to current)")
    @app_commands.checks.has_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def roles_panel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        target = channel or interaction.channel
        if not isinstance(target, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Please choose a text channel or thread.", ephemeral=True
            )
            return

        if target.id == interaction.channel_id:
            await interaction.response.send_message(
                embed=build_role_hub_embed(), view=build_role_hub_view()
            )
        else:
            await target.send(embed=build_role_hub_embed(), view=build_role_hub_view())
            await interaction.response.send_message(
                f"Self-assign Role Panel posted in {target.mention}!", ephemeral=True
            )

    @app_commands.command(
        name="catalog",
        description="Browse all 12 role categories, hierarchy order, and hex colors",
    )
    @app_commands.guild_only()
    async def roles_catalog(self, interaction: discord.Interaction) -> None:
        view = CatalogView(interaction.user.id)
        await interaction.response.send_message(
            embed=view.build_embed(), view=view, ephemeral=True
        )

    @app_commands.command(
        name="assign",
        description="Staff tool: assign or remove Specialist, Rank, Achievement, Judge, or Tournament roles",
    )
    @app_commands.describe(
        member="Member to manage roles for",
        category="Starting role category",
    )
    @app_commands.choices(
        category=[
            app_commands.Choice(name=c, value=c) for c in STAFF_ASSIGN_CATEGORIES
        ]
    )
    @app_commands.checks.has_permissions(manage_roles=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def roles_assign(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        category: app_commands.Choice[str] | None = None,
    ) -> None:
        assert interaction.guild is not None
        chosen = category.value if category else STAFF_ASSIGN_CATEGORIES[0]
        view = StaffAssignView(interaction.guild, member, interaction.user.id, category=chosen)
        await interaction.response.send_message(
            embed=view.build_embed(member), view=view, ephemeral=True
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(RolesCog(bot))
