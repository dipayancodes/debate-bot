"""Shared moderation enforcement, DM notification, escalation, and multi-channel logging."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import discord

from utils.embeds import Colors, make_embed
from utils.role_mutes import RoleMuteError, apply_role_mute

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.mod_actions")

_user_locks: dict[tuple[int, int], asyncio.Lock] = {}


def get_user_lock(guild_id: int, user_id: int) -> asyncio.Lock:
    """Return a per-(guild, user) asyncio Lock to prevent concurrent punishment races."""
    key = (guild_id, user_id)
    lock = _user_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _user_locks[key] = lock
    return lock


async def resolve_log_channel(
    bot: DebateBot, guild: discord.Guild, log_type: str = "general"
) -> discord.TextChannel | None:
    """Resolve the specific log channel for a log_type, falling back to MOD_LOG_CHANNEL_ID."""
    cfg = bot.config
    settings = await bot.db.get_guild_settings(guild.id)
    fallback_id = cfg.moderation_log_channel_id or settings.get("mod_log_channel_id")

    type_map: dict[str, int | None] = {
        "general": fallback_id,
        "warning": cfg.warning_log_channel_id,
        "deletion": cfg.deletion_log_channel_id,
        "mute": cfg.mute_log_channel_id,
        "ban": cfg.ban_log_channel_id,
        "visual": cfg.visual_mod_log_channel_id,
        "language": cfg.language_mod_log_channel_id,
        "ai_review": cfg.ai_review_log_channel_id,
        "promotion": cfg.promotion_log_channel_id,
        "mod_action": cfg.mod_actions_log_channel_id,
        "bot_log": cfg.bot_log_channel_id,
    }
    channel_id = type_map.get(log_type) or fallback_id
    if not channel_id:
        return None

    channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            fetched = await guild.fetch_channel(channel_id)
            if isinstance(fetched, discord.TextChannel):
                channel = fetched
        except discord.HTTPException:
            return None
    return channel if isinstance(channel, discord.TextChannel) else None


async def resolve_mod_log_channel(
    bot: DebateBot, guild: discord.Guild
) -> discord.TextChannel | None:
    """Backward-compatible helper returning the primary mod-log channel."""
    return await resolve_log_channel(bot, guild, "general")


async def post_bot_log(
    bot: DebateBot,
    guild: discord.Guild | None,
    *,
    title: str,
    description: str,
    color: discord.Color = Colors.WARNING,
) -> None:
    """Send a technical/diagnostic message to BOT_LOG_CHANNEL_ID (no secrets)."""
    if guild is None:
        return
    ch = await resolve_log_channel(bot, guild, "bot_log")
    if ch is None:
        return
    embed = make_embed(title=title, description=description[:3900], color=color)
    try:
        await ch.send(embed=embed)
    except discord.HTTPException:
        pass


async def send_warning_dm(
    member: discord.abc.User,
    *,
    active_warnings: int,
    warnings_before_mute: int,
    dm_kind: str = "warning",
    triggered_mute: bool = False,
    mute_hours: int = 0,
) -> bool:
    """Send a short, friendly, professional moderation DM without internal AI details."""
    if triggered_mute:
        body = (
            "You've received the server's Muted role due to repeated rule violations. "
            "Your previous roles were saved and can be restored by a moderator with `/unmute`."
        )
    elif dm_kind == "visual":
        body = (
            "Hey! Your recent image was removed because it violated the server's "
            f"visual-content rules. Warning: {active_warnings}/{warnings_before_mute}."
        )
    elif dm_kind == "language":
        body = (
            "Hey! Please use English when chatting outside the designated language channels. "
            f"Your message has been removed. Warning: {active_warnings}/{warnings_before_mute}."
        )
    else:
        body = (
            "Hey! You've received a warning for your recent message. "
            f"Please keep the server rules in mind. Warning: {active_warnings}/{warnings_before_mute}."
        )

    try:
        await member.send(body)
        return True
    except discord.HTTPException:
        return False


async def send_ban_dm(member: discord.abc.User) -> bool:
    """Send a short, friendly ban notification DM."""
    body = "Your account has been banned from the server due to repeated moderation violations."
    try:
        await member.send(body)
        return True
    except discord.HTTPException:
        return False


async def send_role_mute_dm(
    member: discord.abc.User,
    *,
    guild_name: str,
    reason: str,
) -> bool:
    """Tell a member why they received Muted and that their roles are saved for unmute."""
    body = (
        f"You have been muted in **{guild_name}** with the server's Muted role.\n\n"
        f"**Reason:** {reason or 'No reason provided'}\n\n"
        "Your previous role list has been saved, and your other assignable roles have been removed while you are muted. "
        "A moderator can restore them with `/unmute`."
    )
    try:
        await member.send(body)
        return True
    except discord.HTTPException:
        return False


async def send_promotion_dm(
    member: discord.abc.User,
    *,
    is_mute: bool,
    mute_hours: int = 48,
) -> bool:
    """Send a short, friendly server-promotion DM."""
    if is_mute:
        body = (
            "You've received the server's Muted role for promoting another server after a final warning. "
            "Your saved roles can be restored by a moderator with `/unmute`."
        )
    else:
        body = (
            "Hey! Your message was removed because inviting people to other servers "
            "isn't allowed here. This is your final warning."
        )
    try:
        await member.send(body)
        return True
    except discord.HTTPException:
        return False


async def _delayed_delete_task(
    bot: DebateBot,
    guild: discord.Guild,
    channel_id: int,
    message_id: int,
    delay_seconds: int,
    reason: str,
) -> None:
    """Wait delay_seconds, then delete a confirmed serious text violation safely."""
    try:
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        ch = guild.get_channel_or_thread(channel_id)
        if not isinstance(ch, (discord.TextChannel, discord.Thread)):
            return
        msg = await ch.fetch_message(message_id)
        await msg.delete()
    except discord.NotFound:
        # Already deleted — preserve moderation record cleanly
        pass
    except discord.HTTPException as exc:
        await post_bot_log(
            bot,
            guild,
            title="⚠️ Delayed Deletion Failed",
            description=f"Could not delete message `{message_id}` in <#{channel_id}>: {exc}",
        )


async def apply_escalation_punishments(
    bot: DebateBot,
    guild: discord.Guild,
    target: discord.Member,
    *,
    moderator_id: int,
    reason: str,
    explanation: str,
    category: str,
    severity: int = 50,
    confidence: float = 1.0,
    channel_id: int | None = None,
    message_id: int | None = None,
    evidence: str = "",
    event_key: str | None = None,
    removed_item_desc: str | None = None,
    context_summary: str = "",
    action_label: str = "warn",
    log_type: str = "warning",
    dm_kind: str = "warning",
    delay_delete_seconds: int = 0,
    force_role_mute: bool = False,
) -> dict[str, Any]:
    """Record rolling-window warning, apply 3-warning mute / 3-mute ban, DM user, and route logs."""
    cfg = bot.config
    async with get_user_lock(guild.id, target.id):
        outcome = await bot.db.record_warning_with_escalation(
            guild_id=guild.id,
            user_id=target.id,
            username=str(target),
            moderator_id=moderator_id,
            reason=reason,
            category=category,
            message_id=message_id,
            channel_id=channel_id,
            evidence=evidence,
            severity=severity,
            confidence=confidence,
            event_key=event_key,
            warnings_before_mute=cfg.warnings_before_mute,
            mutes_before_ban=cfg.mutes_before_ban,
            first_mute_duration_hours=cfg.first_mute_duration_hours,
            max_mute_duration_hours=cfg.max_mute_duration_hours,
            warning_active_minutes=cfg.warning_active_minutes,
        )
        if outcome.get("duplicate"):
            return outcome

        mute_applied = False
        mute_error: str | None = None
        ban_applied = False
        ban_error: str | None = None

        mute_requested = outcome["triggered_mute"] or force_role_mute
        if mute_requested:
            try:
                mute_applied = await apply_role_mute(
                    bot.db,
                    guild,
                    target,
                    reason=f"{reason[:200]} (moderation by {moderator_id})",
                )
            except RoleMuteError as exc:
                mute_error = str(exc)
                mute_applied = exc.muted_assigned
                log.warning("Failed to apply Muted role to %s in %s: %s", target.id, guild.id, exc)

            # A staff review can force a role mute before the normal warning
            # threshold; add that punishment to the same permanent mute history.
            if mute_applied and force_role_mute and not outcome["triggered_mute"]:
                direct_mute = await bot.db.record_direct_mute(
                    guild_id=guild.id,
                    user_id=target.id,
                    username=str(target),
                    moderator_id=moderator_id,
                    reason=reason,
                    category=category,
                    duration_hours=0,
                    severity=severity,
                    mutes_before_ban=cfg.mutes_before_ban,
                )
                outcome["total_mutes"] = direct_mute["total_mutes"]
                outcome["triggered_ban"] = outcome["triggered_ban"] or direct_mute["triggered_ban"]

        if mute_applied:
            dm_delivered = await send_role_mute_dm(
                target, guild_name=guild.name, reason=explanation or reason
            )
        else:
            dm_delivered = await send_warning_dm(
                target,
                active_warnings=outcome["active_warnings"],
                warnings_before_mute=cfg.warnings_before_mute,
                dm_kind=dm_kind,
            )

        if not dm_delivered:
            await post_bot_log(
                bot,
                guild,
                title="📭 DM Delivery Failed",
                description=f"Could not DM {target.mention} (`{target.id}`) for `{action_label}`.",
            )

        if outcome["triggered_ban"]:
            ban_reason = (
                f"Accumulated {outcome['total_mutes']}/{cfg.mutes_before_ban} mutes. Latest: {reason}"
            )
            await send_ban_dm(target)
            try:
                await guild.ban(target, reason=ban_reason[:500], delete_message_seconds=0)
                ban_applied = True
            except discord.HTTPException as exc:
                ban_error = str(exc)
                log.error("Failed to ban %s in %s: %s", target.id, guild.id, exc)

        log_id = await bot.db.log_moderation_event(
            guild_id=guild.id,
            user_id=target.id,
            username=str(target),
            action=action_label,
            category=category,
            reason=explanation,
            context_summary=context_summary,
            severity=severity,
            confidence=confidence,
            channel_id=channel_id,
            message_id=message_id,
            evidence=evidence,
            dm_delivered=dm_delivered,
            log_type=log_type,
            status="failed" if (mute_error or ban_error) else "completed",
        )

        # Route logs to dedicated channels without duplicating when IDs match
        primary_ch = await resolve_log_channel(bot, guild, log_type)
        sent_channel_ids: set[int] = set()
        if primary_ch is not None:
            sent_channel_ids.add(primary_ch.id)

        await post_mod_log_embed(
            bot,
            guild,
            target=target,
            action_label=action_label,
            category=category,
            explanation=explanation,
            context_summary=context_summary,
            severity=severity,
            confidence=confidence,
            channel_id=channel_id,
            message_id=message_id,
            evidence=evidence,
            dm_delivered=dm_delivered,
            outcome=outcome,
            mute_applied=mute_applied,
            mute_error=mute_error,
            ban_applied=ban_applied,
            ban_error=ban_error,
            removed_item_desc=removed_item_desc,
            log_id=log_id,
            log_type=log_type,
        )

        if removed_item_desc:
            del_ch = await resolve_log_channel(bot, guild, "deletion")
            if del_ch and del_ch.id not in sent_channel_ids:
                sent_channel_ids.add(del_ch.id)
                await post_mod_log_embed(
                    bot,
                    guild,
                    target=target,
                    action_label=action_label,
                    category=category,
                    explanation=explanation,
                    context_summary=context_summary,
                    severity=severity,
                    confidence=confidence,
                    channel_id=channel_id,
                    message_id=message_id,
                    evidence=evidence,
                    dm_delivered=dm_delivered,
                    outcome=outcome,
                    removed_item_desc=removed_item_desc,
                    log_id=log_id,
                    log_type="deletion",
                )

        if outcome["triggered_mute"] or mute_applied:
            mute_ch = await resolve_log_channel(bot, guild, "mute")
            if mute_ch and mute_ch.id not in sent_channel_ids:
                sent_channel_ids.add(mute_ch.id)
                await post_mod_log_embed(
                    bot,
                    guild,
                    target=target,
                    action_label="auto_mute",
                    category=category,
                    explanation=explanation,
                    context_summary=context_summary,
                    severity=severity,
                    confidence=confidence,
                    channel_id=channel_id,
                    message_id=message_id,
                    evidence=evidence,
                    dm_delivered=dm_delivered,
                    outcome=outcome,
                    mute_applied=mute_applied,
                    mute_error=mute_error,
                    log_id=log_id,
                    log_type="mute",
                )

        if outcome["triggered_ban"]:
            ban_ch = await resolve_log_channel(bot, guild, "ban")
            if ban_ch and ban_ch.id not in sent_channel_ids:
                sent_channel_ids.add(ban_ch.id)
                await post_mod_log_embed(
                    bot,
                    guild,
                    target=target,
                    action_label="auto_ban",
                    category=category,
                    explanation=explanation,
                    context_summary=context_summary,
                    severity=severity,
                    confidence=confidence,
                    channel_id=channel_id,
                    message_id=message_id,
                    evidence=evidence,
                    dm_delivered=dm_delivered,
                    outcome=outcome,
                    ban_applied=ban_applied,
                    ban_error=ban_error,
                    log_id=log_id,
                    log_type="ban",
                )

        if delay_delete_seconds > 0 and channel_id and message_id:
            asyncio.create_task(
                _delayed_delete_task(
                    bot, guild, channel_id, message_id, delay_delete_seconds, reason
                )
            )

    outcome.update(
        {
            "dm_delivered": dm_delivered,
            "mute_applied": mute_applied,
            "mute_error": mute_error,
            "ban_applied": ban_applied,
            "ban_error": ban_error,
            "log_id": log_id,
        }
    )
    return outcome


async def apply_promotion_strike(
    bot: DebateBot,
    guild: discord.Guild,
    target: discord.Member,
    *,
    moderator_id: int,
    object_id: str,
    source_type: str,
    content_excerpt: str,
    reason: str,
    event_key: str,
    channel_id: int | None = None,
    message_id: int | None = None,
    removed_item_desc: str | None = None,
) -> dict[str, Any]:
    """Enforce the strict separate server-promotion track (1st=final warning, 2nd+=mute, 3 mutes=ban)."""
    cfg = bot.config
    async with get_user_lock(guild.id, target.id):
        outcome = await bot.db.record_promotion_strike(
            guild_id=guild.id,
            user_id=target.id,
            username=str(target),
            moderator_id=moderator_id,
            object_id=object_id,
            source_type=source_type,
            content_excerpt=content_excerpt,
            event_key=event_key,
            mute_duration_hours=cfg.promotion_mute_duration_hours,
            mutes_before_ban=cfg.mutes_before_ban,
            reset_days=cfg.promotion_strike_reset_days,
        )
        if outcome.get("duplicate"):
            return outcome

        mute_applied = False
        mute_error: str | None = None
        ban_applied = False
        ban_error: str | None = None

        if outcome["triggered_mute"]:
            try:
                mute_applied = await apply_role_mute(
                    bot.db,
                    guild,
                    target,
                    reason=f"Server promotion repeat offense (strike #{outcome['strike_number']})",
                )
            except RoleMuteError as exc:
                mute_error = str(exc)
                mute_applied = exc.muted_assigned

        if mute_applied:
            dm_delivered = await send_role_mute_dm(
                target, guild_name=guild.name, reason=reason
            )
        else:
            dm_delivered = await send_promotion_dm(target, is_mute=False)
        if not dm_delivered:
            await post_bot_log(
                bot,
                guild,
                title="📭 Promotion DM Failed",
                description=f"Could not DM {target.mention} (`{target.id}`) for promotion strike #{outcome['strike_number']}.",
            )

        if outcome["triggered_ban"]:
            await send_ban_dm(target)
            try:
                await guild.ban(
                    target,
                    reason=f"Accumulated {outcome['total_mutes']} mutes (server promotion)",
                    delete_message_seconds=0,
                )
                ban_applied = True
            except discord.HTTPException as exc:
                ban_error = str(exc)

        log_id = await bot.db.log_moderation_event(
            guild_id=guild.id,
            user_id=target.id,
            username=str(target),
            action=f"promotion_{outcome['action_taken']}",
            category="server_promotion",
            reason=reason,
            context_summary=f"Source: {source_type} | Excerpt: {content_excerpt[:200]}",
            severity=90,
            confidence=1.0,
            channel_id=channel_id,
            message_id=message_id,
            evidence=object_id,
            dm_delivered=dm_delivered,
            log_type="promotion",
            status="failed" if (mute_error or ban_error) else "completed",
        )

        promo_ch = await resolve_log_channel(bot, guild, "promotion")
        sent_ids: set[int] = {promo_ch.id} if promo_ch else set()
        await post_mod_log_embed(
            bot,
            guild,
            target=target,
            action_label=f"promotion_{outcome['action_taken']}",
            category="server_promotion",
            explanation=reason,
            context_summary=f"Source: {source_type} | Strike #{outcome['strike_number']}",
            severity=90,
            confidence=1.0,
            channel_id=channel_id,
            message_id=message_id,
            evidence=content_excerpt[:250],
            dm_delivered=dm_delivered,
            outcome=outcome,
            mute_applied=mute_applied,
            mute_error=mute_error,
            ban_applied=ban_applied,
            ban_error=ban_error,
            removed_item_desc=removed_item_desc,
            log_id=log_id,
            log_type="promotion",
        )

        if outcome["triggered_mute"]:
            mute_ch = await resolve_log_channel(bot, guild, "mute")
            if mute_ch and mute_ch.id not in sent_ids:
                sent_ids.add(mute_ch.id)
                await post_mod_log_embed(
                    bot,
                    guild,
                    target=target,
                    action_label="promotion_mute",
                    category="server_promotion",
                    explanation=reason,
                    context_summary=f"Promotion Strike #{outcome['strike_number']}",
                    severity=90,
                    confidence=1.0,
                    channel_id=channel_id,
                    message_id=message_id,
                    evidence=object_id,
                    dm_delivered=dm_delivered,
                    outcome=outcome,
                    mute_applied=mute_applied,
                    mute_error=mute_error,
                    log_id=log_id,
                    log_type="mute",
                )

        if outcome["triggered_ban"]:
            ban_ch = await resolve_log_channel(bot, guild, "ban")
            if ban_ch and ban_ch.id not in sent_ids:
                await post_mod_log_embed(
                    bot,
                    guild,
                    target=target,
                    action_label="auto_ban",
                    category="server_promotion",
                    explanation=reason,
                    context_summary="Reached 3 lifetime mutes via promotion escalation",
                    severity=100,
                    confidence=1.0,
                    channel_id=channel_id,
                    message_id=message_id,
                    evidence=object_id,
                    dm_delivered=dm_delivered,
                    outcome=outcome,
                    ban_applied=ban_applied,
                    ban_error=ban_error,
                    log_id=log_id,
                    log_type="ban",
                )

    outcome.update(
        {
            "dm_delivered": dm_delivered,
            "mute_applied": mute_applied,
            "mute_error": mute_error,
            "ban_applied": ban_applied,
            "ban_error": ban_error,
            "log_id": log_id,
        }
    )
    return outcome


async def post_mod_log_embed(
    bot: DebateBot,
    guild: discord.Guild,
    *,
    target: discord.abc.User | None,
    action_label: str,
    category: str,
    explanation: str,
    context_summary: str,
    severity: int,
    confidence: float,
    channel_id: int | None,
    message_id: int | None,
    evidence: str,
    dm_delivered: bool | None,
    outcome: dict[str, Any] | None = None,
    mute_applied: bool = False,
    mute_error: str | None = None,
    ban_applied: bool = False,
    ban_error: str | None = None,
    removed_item_desc: str | None = None,
    log_id: int | None = None,
    log_type: str = "general",
    view: discord.ui.View | None = None,
) -> discord.Message | None:
    """Post a rich structured moderation event embed to the routed log channel."""
    log_channel = await resolve_log_channel(bot, guild, log_type)
    if log_channel is None:
        return None

    color = Colors.WARNING
    if ban_applied or action_label in ("ban", "auto_ban", "delete_warn", "promotion_mute"):
        color = Colors.DANGER
    elif action_label in ("escalate", "ai_review"):
        color = Colors.INFO

    user_line = f"{target.mention} (`{target}` • `{target.id}`)" if target else "Unknown user"
    channel_line = f"<#{channel_id}>" if channel_id else "—"
    msg_link = (
        f"https://discord.com/channels/{guild.id}/{channel_id}/{message_id}"
        if channel_id and message_id
        else None
    )
    msg_display = f"[`{message_id}`]({msg_link})" if msg_link else f"`{message_id or '—'}`"
    dm_line = (
        "✅ Delivered"
        if dm_delivered is True
        else ("❌ Failed (DMs disabled)" if dm_delivered is False else "—")
    )

    desc_lines = [
        f"**Member:** {user_line}",
        f"**Action:** `{action_label}` • **Category:** `{category}`",
        f"**Severity:** `{severity}/100` • **Confidence:** `{confidence:.2f}`",
        f"**Channel:** {channel_line} • **Message:** {msg_display}",
        f"**DM Notice:** {dm_line}",
    ]
    if removed_item_desc:
        desc_lines.append(f"**Removed:** {removed_item_desc}")
    if explanation:
        desc_lines.append(f"\n**Explanation:**\n{explanation}")
    if context_summary:
        desc_lines.append(f"\n**Conversation Context:**\n{context_summary}")
    if evidence:
        desc_lines.append(f"\n**Evidence / Refs:** `{evidence[:300]}`")

    if outcome:
        if "strike_number" in outcome:
            hist_line = (
                f"Promotion Strike: `#{outcome['strike_number']}` • "
                f"Lifetime Mutes: `{outcome.get('total_mutes', 0)}/{bot.config.mutes_before_ban}`"
            )
        else:
            hist_line = (
                f"Active Warnings: `{outcome.get('active_warnings', 0)}/{bot.config.warnings_before_mute}` • "
                f"Total Warnings: `{outcome.get('total_warnings', 0)}` • "
                f"Mutes: `{outcome.get('total_mutes', 0)}/{bot.config.mutes_before_ban}`"
            )
        if outcome.get("triggered_mute"):
            status_txt = (
                "Assigned the Muted role and saved previous roles"
                if mute_applied
                else f"FAILED ({mute_error})"
            )
            hist_line += f"\n🔇 **Mute Escalation:** {status_txt}"
        if outcome.get("triggered_ban"):
            status_txt = "Banned from server" if ban_applied else f"FAILED ({ban_error})"
            hist_line += f"\n🔨 **Ban Escalation:** {status_txt}"
        desc_lines.append(f"\n**Punishment History:**\n{hist_line}")

    if view is None and mute_applied and target:
        from cogs.moderation import ModActionButton

        view = discord.ui.View(timeout=None)
        view.add_item(
            ModActionButton(
                action="unmute_role",
                target_id=target.id,
                label="Unmute + Restore Roles",
                emoji="🔓",
                style=discord.ButtonStyle.success,
            )
        )

    embed = make_embed(
        title=f"🛡️ Moderation Log #{log_id or '—'} — {action_label.replace('_', ' ').title()}",
        description="\n".join(desc_lines)[:4000],
        color=color,
    )
    try:
        return await log_channel.send(embed=embed, view=view)
    except discord.HTTPException as exc:
        log.warning("Could not send mod log message in guild %s: %s", guild.id, exc)
        return None
