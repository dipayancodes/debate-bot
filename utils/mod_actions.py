"""Shared moderation enforcement, DM notification, escalation, and multi-channel logging."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands

from utils.embeds import Colors, make_embed
from utils.role_mutes import RoleMuteError, apply_role_mute, get_muted_role

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.mod_actions")

# Everything people can write in. Voice and stage channels have a chat too.
CHATS = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.Thread)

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
    bot: DebateBot | None = None,
    guild_id: int | None = None,
    reason: str = "",
    message_source: str | None = None,
    highlighted_message: str | None = None,
    member_text: str | None = None,
) -> bool:
    """Send the fixed warning format with a fresh, short explanation.

    ``member_text`` is sent as it is when the caller already has the right words.
    """
    explanation = member_text or await _member_explanation(bot, "warning", reason)
    highlighted_message = _safe_highlight(highlighted_message)
    lines = [
        "Hello,",
        "",
        "You have been warned for violating the server rules.",
        explanation,
    ]
    if message_source:
        lines.extend(["", f"Message Source: {message_source}"])
    if highlighted_message:
        lines.extend(["", "Highlighted Message:", *[f"> {line}" for line in highlighted_message.splitlines()]])
    lines.extend(
        [
            "",
            "Please be careful going forward. Repeated violations can lead to stricter moderation action, including removal from the server.",
        ]
    )
    return await _send_dm(member, "\n".join(lines))


async def own_channel_link(bot: DebateBot | None, member: discord.abc.User) -> str | None:
    """A link to the one channel a muted member can still see.

    On a server with onboarding, people see the channels they picked. A new one
    may only turn up once they follow a link to it or are mentioned there.
    """
    rooms = bot.get_cog("MutedRoomsCog") if bot is not None else None
    if not isinstance(rooms, commands.Cog) or not isinstance(member, discord.Member):
        return None
    return await rooms.link_for(member)  # type: ignore[attr-defined]


async def send_role_mute_dm(
    member: discord.abc.User,
    *,
    bot: DebateBot | None = None,
    reason: str = "",
    message_source: str | None = None,
    highlighted_message: str | None = None,
    member_text: str | None = None,
) -> bool:
    """Send the fixed 24-hour mute format with no internal escalation details."""
    if member_text:
        explanation = member_text
    elif reason.strip():
        explanation = await _member_explanation(bot, "mute", reason)
    else:
        explanation = "No reason was given."
    highlighted_message = _safe_highlight(highlighted_message)
    lines = [
        "Hello,",
        "",
        "You have been muted for violating the server rules.",
        explanation,
        "This mute lasts for 24 hours.",
    ]
    channel = await own_channel_link(bot, member)
    if channel:
        lines.append(f"Your own channel shows how much time is left: {channel}")
    if message_source:
        lines.extend(["", f"Message Source: {message_source}"])
    if highlighted_message:
        lines.extend(["", "Highlighted Message:", *[f"> {line}" for line in highlighted_message.splitlines()]])
    lines.extend(
        [
            "",
            "Please be careful going forward. Further violations can lead to longer restrictions or permanent removal from the server.",
        ]
    )
    return await _send_dm(member, "\n".join(lines))


async def send_ban_dm(
    member: discord.abc.User,
    *,
    bot: DebateBot | None = None,
    reason: str = "",
    message_source: str | None = None,
    highlighted_message: str | None = None,
) -> bool:
    """Send the fixed ban format before a bot-issued ban."""
    explanation = await _member_explanation(bot, "ban", reason) if reason else "violating the server rules"
    highlighted_message = _safe_highlight(highlighted_message)
    lines = [
        "Hello,",
        "",
        "You have been banned from the server for violating the server rules.",
        "",
        f"Reason: {explanation}",
    ]
    if message_source:
        lines.extend(["", f"Message Source: {message_source}"])
    if highlighted_message:
        lines.extend(["", "Highlighted Message:", *[f"> {line}" for line in highlighted_message.splitlines()]])
    lines.extend(
        [
            "",
            "Appeal: If you believe this ban was issued incorrectly, you may join our appeal server here:",
            "https://discord.gg/jTVKfAESBh",
            "and submit an appeal for review.",
        ]
    )
    return await _send_dm(member, "\n".join(lines))


async def _member_explanation(bot: DebateBot | None, action: str, reason: str) -> str:
    fallback = {
        "warning": "Please keep your messages respectful and focused on the discussion.",
        "mute": "A message in the server did not meet the community rules.",
        "ban": "You were banned for violating the server rules.",
    }.get(action, "Please follow the server rules going forward.")
    writer = getattr(bot, "groq_moderator", None) if bot is not None else None
    if writer is not None:
        try:
            generated = await writer.generate_member_explanation(action=action, reason=reason)
            # Only ever interpolate a real string into a member-facing notice.
            if isinstance(generated, str) and generated.strip():
                return generated.strip()
        except Exception:
            log.exception("Could not write a member-facing moderation explanation")
    return fallback


async def _send_dm(member: discord.abc.User, body: str) -> bool:
    try:
        await member.send(body)
        return True
    except discord.HTTPException:
        return False


def _safe_highlight(text: str | None) -> str | None:
    if not text:
        return None
    neutralized = (
        text.replace("@everyone", "@\u200beveryone")
        .replace("@here", "@\u200bhere")
        .replace("<@", "<@\u200b")
        .replace("<@&", "<@\u200b&")
    )
    return neutralized[:300]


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
        if not isinstance(ch, CHATS):
            return
        if isinstance(ch, discord.Thread) and ch.id == message_id:
            # Forum/thread starter: deleting the thread removes the whole post.
            await ch.delete(reason=reason[:500])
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
    message_content: str | None = None,
    evidence: str = "",
    event_key: str | None = None,
    removed_item_desc: str | None = None,
    context_summary: str = "",
    action_label: str = "warn",
    log_type: str = "warning",
    dm_kind: str = "warning",
    delay_delete_seconds: int = 0,
    force_role_mute: bool = False,
    member_text: str | None = None,
) -> dict[str, Any]:
    """Record warnings, apply role mutes, and enforce expiring active mute strikes.

    ``member_text`` is what the member reads, in the channel and in the DM.
    Without it the DM explanation is written from ``reason``.
    """
    cfg = bot.config
    async with get_user_lock(guild.id, target.id):
        if message_id is not None:
            await bot.db.remove_rank_message(message_id)
        automatic = bool(bot.user and moderator_id == bot.user.id) and not force_role_mute
        active_strikes = await bot.db.count_active_mute_strikes(guild.id, target.id)
        if automatic and active_strikes >= cfg.mute_strikes_before_ban:
            dedup = f"auto-ban:{event_key or f'{guild.id}:{target.id}:{time.time_ns()}'}"
            if not await bot.db.claim_event_once(dedup):
                return {"duplicate": True}
            source = (
                f"https://discord.com/channels/{guild.id}/{channel_id}/{message_id}"
                if channel_id and message_id
                else None
            )
            highlight = _safe_highlight(message_content)
            delivered = await send_ban_dm(
                target,
                bot=bot,
                reason=explanation or reason,
                message_source=source,
                highlighted_message=highlight,
            )
            if not delivered:
                await post_bot_log(
                    bot, guild, title="📭 Ban DM Delivery Failed",
                    description=f"Could not DM {target.mention} (`{target.id}`) before an automatic ban.",
                )
            ban_error = None
            banned = False
            try:
                await guild.ban(target, reason=reason[:500], delete_message_seconds=0)
                banned = True
            except discord.HTTPException as exc:
                ban_error = str(exc)
                log.exception("Could not automatically ban member %s in guild %s", target.id, guild.id)
            if banned:
                await bot.db.record_ban(
                    guild_id=guild.id,
                    user_id=target.id,
                    username=str(target),
                    moderator_id=moderator_id,
                    reason=reason,
                    source="automatic",
                    message_id=message_id,
                    channel_id=channel_id,
                )
            else:
                await bot.db.record_moderation_action(
                    guild_id=guild.id,
                    user_id=target.id,
                    action="ban_failed",
                    reason=reason,
                    moderator_id=moderator_id,
                    message_id=message_id,
                    channel_id=channel_id,
                    source="automatic",
                )
            await bot.db.log_moderation_event(
                guild_id=guild.id, user_id=target.id, username=str(target), action="auto_ban",
                category=category, reason=explanation, context_summary=context_summary,
                severity=severity, confidence=confidence, channel_id=channel_id,
                message_id=message_id, evidence=evidence, dm_delivered=delivered,
                log_type="ban", status="failed" if ban_error else "completed",
            )
            outcome = {
                "duplicate": False, "triggered_mute": False, "triggered_ban": True,
                "ban_applied": banned, "ban_error": ban_error, "active_warnings": 0,
                "total_warnings": 0, "total_mutes": 0,
            }
            await post_mod_log_embed(
                bot, guild, target=target, action_label="auto_ban", category=category,
                explanation=explanation, context_summary=context_summary, severity=severity,
                confidence=confidence, channel_id=channel_id, message_id=message_id,
                evidence=evidence, dm_delivered=delivered, outcome=outcome,
                ban_applied=banned, ban_error=ban_error, log_type="ban",
            )
            return outcome

        muted_role = get_muted_role(guild, cfg)
        member_already_muted = (
            (muted_role is not None and muted_role in target.roles)
            or await bot.db.get_muted_member_roles(guild.id, target.id) is not None
        )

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
            warning_active_minutes=cfg.warning_active_minutes,
            member_already_muted=member_already_muted,
        )
        if outcome.get("duplicate"):
            return outcome

        mute_applied = False
        mute_error: str | None = None
        ban_applied = False
        ban_error: str | None = None
        mute_requested = bool(outcome.get("triggered_mute") or force_role_mute)
        mute_record_id = outcome.get("mute_id")
        if mute_requested:
            shown_reason = explanation or reason
            if outcome.get("triggered_mute") and cfg.warnings_before_mute > 1:
                shown_reason = f"{cfg.warnings_before_mute} warnings in a short time. The last one: {shown_reason}"
            try:
                mute_applied = await apply_role_mute(
                    bot.db, guild, target,
                    reason=f"{reason[:300]} (moderation by {moderator_id})",
                    shown_reason=shown_reason, config=cfg, issuer_id=moderator_id,
                )
            except RoleMuteError as exc:
                mute_error = str(exc)
                mute_applied = exc.muted_assigned
                log.warning("Failed to apply Muted role to %s in %s: %s", target.id, guild.id, exc)
                await post_bot_log(
                    bot, guild, title="⚠️ Role Mute Failed",
                    description=f"Could not mute {target.mention} (`{target.id}`): {exc}",
                )

            if mute_applied:
                if force_role_mute and not outcome.get("triggered_mute"):
                    direct = await bot.db.record_direct_mute(
                        guild_id=guild.id, user_id=target.id, username=str(target),
                        moderator_id=moderator_id, reason=reason, category=category,
                        severity=severity,
                    )
                    mute_record_id = direct["mute_id"]
                elif mute_record_id:
                    await bot.db.add_mute_strike(guild.id, target.id, mute_record_id)

        source = (
            f"https://discord.com/channels/{guild.id}/{channel_id}/{message_id}"
            if channel_id and message_id
            else None
        )
        highlight = _safe_highlight(message_content)
        if mute_applied:
            dm_delivered = await send_role_mute_dm(
                target, bot=bot, reason=explanation or reason,
                message_source=source, highlighted_message=highlight, member_text=member_text,
            )
        else:
            dm_delivered = await send_warning_dm(
                target, bot=bot, guild_id=guild.id, reason=explanation or reason,
                message_source=source, highlighted_message=highlight, member_text=member_text,
            )

        # The one-line channel notice is posted whether or not a mute was
        # applied, and whether or not the DM landed. Most members have DMs from
        # server members closed, so the DM alone frequently reaches no one --
        # previously this only ran on the no-mute path, so the member who was
        # muted was told nothing anywhere they could see it.
        if message_id is not None and channel_id is not None and category != "manual_warning":
            await _post_warning_notice(
                bot, guild, target, channel_id, category, explanation or reason,
                member_text=member_text,
                linger=_NOTICE_LINGER_LANGUAGE
                if ("language" in category.casefold() or "non_english" in category.casefold())
                else _NOTICE_LINGER_DEFAULT,
            )

        if not dm_delivered:
            await post_bot_log(
                bot, guild, title="📭 DM Delivery Failed",
                description=f"Could not DM {target.mention} (`{target.id}`) for `{action_label}`.",
            )

        await bot.db.record_moderation_action(
            guild_id=guild.id, user_id=target.id,
            action="mute" if mute_applied else "warning", reason=reason,
            moderator_id=moderator_id, message_id=message_id, channel_id=channel_id,
            source="automatic" if automatic else "staff",
        )
        log_id = await bot.db.log_moderation_event(
            guild_id=guild.id, user_id=target.id, username=str(target),
            action=action_label, category=category, reason=explanation,
            context_summary=context_summary, severity=severity, confidence=confidence,
            channel_id=channel_id, message_id=message_id, evidence=evidence,
            dm_delivered=dm_delivered, log_type=log_type,
            status="failed" if mute_error else "completed",
        )

        primary_ch = await resolve_log_channel(bot, guild, log_type)
        sent_channel_ids = {primary_ch.id} if primary_ch else set()
        await post_mod_log_embed(
            bot, guild, target=target, action_label=action_label, category=category,
            explanation=explanation, context_summary=context_summary, severity=severity,
            confidence=confidence, channel_id=channel_id, message_id=message_id,
            evidence=evidence, dm_delivered=dm_delivered, outcome=outcome,
            mute_applied=mute_applied, mute_error=mute_error,
            ban_applied=ban_applied, ban_error=ban_error,
            removed_item_desc=removed_item_desc, log_id=log_id, log_type=log_type,
            message_content=message_content,
        )
        if removed_item_desc:
            del_ch = await resolve_log_channel(bot, guild, "deletion")
            if del_ch and del_ch.id not in sent_channel_ids:
                sent_channel_ids.add(del_ch.id)
                await post_mod_log_embed(
                    bot, guild, target=target, action_label=action_label, category=category,
                    explanation=explanation, context_summary=context_summary, severity=severity,
                    confidence=confidence, channel_id=channel_id, message_id=message_id,
                    evidence=evidence, dm_delivered=dm_delivered, removed_item_desc=removed_item_desc,
                    log_id=log_id, log_type="deletion",
                )
        if mute_requested:
            mute_ch = await resolve_log_channel(bot, guild, "mute")
            if mute_ch and mute_ch.id not in sent_channel_ids:
                sent_channel_ids.add(mute_ch.id)
                await post_mod_log_embed(
                    bot, guild, target=target, action_label="auto_mute" if automatic else "manual_mute",
                    category=category, explanation=explanation, context_summary=context_summary,
                    severity=severity, confidence=confidence, channel_id=channel_id,
                    message_id=message_id, evidence=evidence, dm_delivered=dm_delivered,
                    outcome=outcome, mute_applied=mute_applied, mute_error=mute_error,
                    log_id=log_id, log_type="mute",
                )
        if delay_delete_seconds > 0 and channel_id and message_id:
            asyncio.create_task(
                _delayed_delete_task(bot, guild, channel_id, message_id, delay_delete_seconds, reason)
            )

    outcome.update({
        "dm_delivered": dm_delivered,
        "mute_applied": mute_applied,
        "mute_error": mute_error,
        "ban_applied": ban_applied,
        "ban_error": ban_error,
        "log_id": log_id,
        "mute_record_id": mute_record_id,
        "active_mute_strikes": active_strikes + int(mute_applied),
    })
    return outcome


# How long the one-line channel notice stays up. Language notices linger
# longer: they are often the only copy the member actually sees, because DMs
# from server members are closed by default for many accounts.
_NOTICE_LINGER_DEFAULT = 10
_NOTICE_LINGER_LANGUAGE = 45


async def _post_warning_notice(
    bot: DebateBot,
    guild: discord.Guild,
    target: discord.Member,
    channel_id: int,
    category: str,
    reason: str,
    member_text: str | None = None,
    linger: int = 10,
) -> None:
    channel = guild.get_channel_or_thread(channel_id)
    if not isinstance(channel, CHATS):
        return
    category_text = category.casefold()
    if "promotion" in category_text:
        request = "avoid promoting other servers"
    elif "language" in category_text or "non_english" in category_text:
        request = "use English in this channel"
    elif any(word in category_text for word in ("harassment", "threat", "hate", "abuse", "slur")):
        request = "keep the conversation respectful"
    else:
        request = "follow the server rules"
    safe_reason = (
        reason.replace("@everyone", "@\u200beveryone")
        .replace("@here", "@\u200bhere")
        .replace("<@", "<@\u200b")
    )
    safe_reason = re.sub(r"\s+", " ", safe_reason).strip(" .")[:130]
    detail = f" {safe_reason}." if safe_reason else ""
    text = f"{target.mention} {member_text}" if member_text else f"{target.mention}, please {request}.{detail}"
    try:
        notice = await channel.send(
            text,
            allowed_mentions=discord.AllowedMentions(users=[target], roles=False, everyone=False),
        )
        asyncio.create_task(_delete_notice_after(notice, linger))
    except discord.HTTPException:
        log.debug("Could not post the brief warning notice in %s", channel_id)


async def _delete_notice_after(message: discord.Message, seconds: int) -> None:
    await asyncio.sleep(seconds)
    try:
        await message.delete()
    except discord.HTTPException:
        pass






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
    message_content: str | None = None,
) -> discord.Message | None:
    """Post a rich structured moderation event embed to the routed log channel."""
    log_channel = await resolve_log_channel(bot, guild, log_type)
    if log_channel is None:
        return None

    color = Colors.WARNING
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
    if quoted := _safe_highlight(message_content):
        desc_lines.append("\n**What was written:**\n" + "\n".join(f"> {line}" for line in quoted.splitlines()))
    if explanation:
        desc_lines.append(f"\n**Explanation:**\n{explanation}")
    if context_summary:
        desc_lines.append(f"\n**Conversation Context:**\n{context_summary}")
    if evidence:
        desc_lines.append(f"\n**Evidence / Refs:** `{evidence[:300]}`")

    if outcome:
        hist_line = (
            f"Active Warnings: `{outcome.get('active_warnings', 0)}` • "
            f"Total Warnings: `{outcome.get('total_warnings', 0)}` • "
            f"Total Mutes: `{outcome.get('total_mutes', 0)}` • "
            f"Active Mute Strikes: `{outcome.get('active_mute_strikes', 0)}`"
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
