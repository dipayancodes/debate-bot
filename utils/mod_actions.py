"""Shared moderation enforcement, DM notification, escalation, and logging helpers."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import discord

from utils.embeds import Colors, discord_ts, make_embed

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.mod_actions")


async def resolve_mod_log_channel(
    bot: DebateBot, guild: discord.Guild
) -> discord.TextChannel | None:
    """Resolve the server's moderation log channel from DB settings or env config."""
    settings = await bot.db.get_guild_settings(guild.id)
    channel_id = settings.get("mod_log_channel_id") or bot.config.moderation_log_channel_id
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


async def send_warning_dm(
    member: discord.abc.User,
    *,
    guild_name: str,
    reason: str,
    explanation: str,
    category: str,
    active_warnings: int,
    warnings_before_mute: int,
    removed_item_desc: str | None = None,
    triggered_mute: bool = False,
    mute_hours: int = 0,
) -> bool:
    """Send a professional, informative warning DM. Returns True if delivered."""
    removed_block = (
        f"\n**Removed Content:** {removed_item_desc}\n" if removed_item_desc else ""
    )
    escalation_note = (
        f"\n🔇 **Automatic Mute Applied:** Because you reached {warnings_before_mute}/{warnings_before_mute} "
        f"active warnings, a **{mute_hours}-hour** timeout has been applied and your active warning counter has been reset for the next cycle."
        if triggered_mute
        else f"\n**Warning Count:** {active_warnings}/{warnings_before_mute}"
    )

    body = (
        "**Subject: Server Moderation Warning**\n\n"
        "Hello!\n\n"
        f"You have received a moderation warning in **{guild_name}**.\n\n"
        f"**Category:** `{category}`\n"
        f"**Reason:** {reason}\n"
        f"**Explanation:** {explanation}\n"
        f"{removed_block}"
        "\nPlease remember that respectful disagreements and controversial debate topics are welcome, "
        "but personal harassment, threats, and prohibited content are not.\n"
        f"{escalation_note}\n\n"
        "Please follow the server rules to avoid further moderation action."
    )
    try:
        await member.send(body)
        return True
    except discord.HTTPException:
        return False


async def send_ban_dm(
    member: discord.abc.User,
    *,
    guild_name: str,
    reason: str,
    mute_count: int,
) -> bool:
    """Best-effort DM explaining an automated 3-mute ban."""
    body = (
        "**Subject: Server Moderation Ban Notice**\n\n"
        f"You have been banned from **{guild_name}**.\n\n"
        f"**Reason:** {reason}\n"
        f"**Completed Mutes:** `{mute_count}`\n\n"
        "If you believe this decision was made in error, please contact the server staff through their appeals process."
    )
    try:
        await member.send(body)
        return True
    except discord.HTTPException:
        return False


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
    override_timeout_seconds: int = 0,
) -> dict[str, Any]:
    """Record warning, apply 3-warning mute / 3-mute ban escalations, DM user, and log."""
    cfg = bot.config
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
    )
    if outcome.get("duplicate"):
        return outcome

    # Apply Discord timeout if 3rd warning triggered a mute (or severe override requested)
    mute_applied = False
    mute_error: str | None = None
    ban_applied = False
    ban_error: str | None = None

    effective_hours = outcome["mute_duration_hours"]
    if not outcome["triggered_mute"] and override_timeout_seconds > 0:
        effective_hours = max(1, round(override_timeout_seconds / 3600))

    if outcome["triggered_mute"]:
        until = discord.utils.utcnow() + timedelta(hours=effective_hours)
        try:
            await target.timeout(
                until,
                reason=f"Auto-mute ({cfg.warnings_before_mute} warnings): {reason[:200]}",
            )
            mute_applied = True
        except discord.HTTPException as exc:
            mute_error = str(exc)
            log.warning("Failed to apply timeout to %s in %s: %s", target.id, guild.id, exc)
    elif override_timeout_seconds > 0:
        capped_secs = min(override_timeout_seconds, cfg.max_mute_duration_hours * 3600)
        until = discord.utils.utcnow() + timedelta(seconds=capped_secs)
        try:
            await target.timeout(until, reason=f"AI moderation mute: {reason[:200]}")
            mute_applied = True
        except discord.HTTPException as exc:
            mute_error = str(exc)

    # Notify user via DM about warning/mute first (before potential ban!)
    dm_delivered = await send_warning_dm(
        target,
        guild_name=guild.name,
        reason=reason,
        explanation=explanation,
        category=category,
        active_warnings=outcome["active_warnings"],
        warnings_before_mute=cfg.warnings_before_mute,
        removed_item_desc=removed_item_desc,
        triggered_mute=outcome["triggered_mute"],
        mute_hours=effective_hours,
    )

    if outcome["triggered_ban"]:
        ban_reason = (
            f"Accumulated {outcome['total_mutes']}/{cfg.mutes_before_ban} mutes. Latest: {reason}"
        )
        await send_ban_dm(
            target,
            guild_name=guild.name,
            reason=ban_reason,
            mute_count=outcome["total_mutes"],
        )
        try:
            await guild.ban(
                target,
                reason=ban_reason[:500],
                delete_message_seconds=0,
            )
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
        status="failed" if (mute_error or ban_error) else "completed",
    )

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
    view: discord.ui.View | None = None,
) -> discord.Message | None:
    """Post a rich structured moderation event embed to the mod-log channel."""
    log_channel = await resolve_mod_log_channel(bot, guild)
    if log_channel is None:
        return None

    color = Colors.WARNING
    if ban_applied or action_label in ("ban", "delete_warn", "mute_recommendation"):
        color = Colors.DANGER
    elif action_label == "escalate":
        color = Colors.INFO

    user_line = f"{target.mention} (`{target}` • `{target.id}`)" if target else "Unknown user"
    channel_line = f"<#{channel_id}>" if channel_id else "—"
    dm_line = (
        "✅ Delivered"
        if dm_delivered is True
        else ("❌ Failed (DMs disabled)" if dm_delivered is False else "—")
    )

    desc_lines = [
        f"**Member:** {user_line}",
        f"**Action:** `{action_label}` • **Category:** `{category}`",
        f"**Severity:** `{severity}/100` • **Confidence:** `{confidence:.2f}`",
        f"**Channel:** {channel_line} • **Message ID:** `{message_id or '—'}`",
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
        hist_line = (
            f"Active Warnings: `{outcome.get('active_warnings', 0)}/{bot.config.warnings_before_mute}` • "
            f"Total Warnings: `{outcome.get('total_warnings', 0)}` • "
            f"Mutes: `{outcome.get('total_mutes', 0)}/{bot.config.mutes_before_ban}`"
        )
        if outcome.get("triggered_mute"):
            status_txt = (
                f"Applied **{outcome['mute_duration_hours']}h** timeout"
                if mute_applied
                else f"FAILED ({mute_error})"
            )
            hist_line += f"\n🔇 **3-Warning Mute Escalation:** {status_txt}"
        if outcome.get("triggered_ban"):
            status_txt = "Banned from server" if ban_applied else f"FAILED ({ban_error})"
            hist_line += f"\n🔨 **3-Mute Ban Escalation:** {status_txt}"
        desc_lines.append(f"\n**Punishment History:**\n{hist_line}")

    if view is None and outcome and (outcome.get("triggered_mute") or mute_applied) and target:
        from cogs.moderation import ModActionButton

        view = discord.ui.View(timeout=None)
        view.add_item(
            ModActionButton(
                action="untimeout",
                target_id=target.id,
                label="Lift Timeout",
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
