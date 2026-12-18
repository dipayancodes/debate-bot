"""Administrator command for publishing the numbered server rules."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.resolvers import resolve_channel

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.panels")

def _ch_mention(guild: discord.Guild, name: str, bot: DebateBot) -> str:
    ch = resolve_channel(guild, name, bot.config)
    if ch is not None:
        return ch.mention
    log.warning("Guide/Rules panel could not resolve channel '%s' in guild %s", name, guild.id)
    return f"#{name}"


def _ch_id_mention(guild: discord.Guild, channel_id: int | None, fallback: str) -> str:
    if channel_id is not None:
        channel = guild.get_channel(channel_id)
        if channel is not None:
            return channel.mention
        # A raw <#id> mention still renders correctly in Discord even when the
        # channel is missing from the local cache, so prefer it over plain text.
        log.warning("Rules panel could not resolve channel ID %s in guild %s", channel_id, guild.id)
        return f"<#{channel_id}>"
    return fallback


def chunk_sections(sections: list[str], max_len: int) -> list[str]:
    """Pack consecutive sections cleanly under max_len without splitting inside a section."""
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for sec in sections:
        sep = 2 if current else 0
        if len(sec) > max_len:
            if current:
                chunks.append("\n\n".join(current))
                current = []
                current_len = 0
            # Split oversized section cleanly by lines
            lines = sec.splitlines()
            buf: list[str] = []
            buf_len = 0
            for line in lines:
                lsep = 1 if buf else 0
                if buf_len + lsep + len(line) > max_len and buf:
                    chunks.append("\n".join(buf))
                    buf = [line]
                    buf_len = len(line)
                else:
                    buf.append(line)
                    buf_len += lsep + len(line)
            if buf:
                chunks.append("\n".join(buf))
            continue

        if current_len + sep + len(sec) > max_len:
            chunks.append("\n\n".join(current))
            current = [sec]
            current_len = len(sec)
        else:
            current.append(sec)
            current_len += sep + len(sec)

    if current:
        chunks.append("\n\n".join(current))
    return chunks


def build_rules_messages(guild: discord.Guild, bot: DebateBot) -> list[str]:
    """Build the full rules text split at rule boundaries under 2000 characters each."""
    cfg = bot.config
    c_rules = _ch_mention(guild, "rules", bot)
    c_roles = _ch_mention(guild, "roles", bot)
    c_controversial = _ch_mention(guild, "controversial-topics", bot)
    c_report = _ch_mention(guild, "report-a-user", bot)
    c_ticket = _ch_mention(guild, "create-ticket", bot)
    c_appeals = _ch_mention(guild, "appeals", bot)
    c_lang_forum = _ch_id_mention(guild, cfg.additional_language_forum_id, "#language-forum")
    c_lang_chs = [
        _ch_id_mention(guild, cid, f"#language-channel-{idx}")
        for idx, cid in enumerate(cfg.additional_language_channel_ids, start=1)
    ]
    lang_list = ", ".join([c_lang_forum, *c_lang_chs]) if c_lang_chs else c_lang_forum

    sections = [
        (
            f"# 📜 Welcome to {cfg.server_name} — Official Community Rules\n"
            f"Welcome to **{cfg.server_name}**! We are a friendly, organized, English-only debate "
            "community built for thoughtful discussion across every topic and niche. By participating "
            f"here, you agree to follow every rule in {c_rules} so debates stay fair, safe, and enjoyable."
        ),
        (
            "**1. Respect Every Member**\n"
            "Treat everyone with basic human decency. Disagreements can be passionate, but personal "
            "insults, bullying, dogpiling, mocking members' identities, or wishing harm on anyone is not "
            "allowed. For example, saying *\"Your argument ignores inflation\"* is great; saying "
            "*\"You're pathetic and I hope you fail at life\"* crosses the line."
        ),
        (
            "**2. Debate the Argument, Not the Person**\n"
            "Attack claims, logic, and evidence — never the individual making them. Ad hominem attacks, "
            "name-calling aimed at demeaning someone, and personal harassment derail discussions and "
            "will be moderated."
        ),
        (
            "**3. No Hate Speech or Discrimination**\n"
            "Slurs, dehumanizing language, or attacks targeting people based on race, ethnicity, "
            "nationality, religion, gender, sexual orientation, disability, or background are prohibited. "
            "**Important distinction:** *People are protected, not ideas.* Unpopular opinions and "
            "critical debates on religion, gender, politics, law, or history are welcome when argued "
            "civilly without demeaning or harassing groups of people."
        ),
        (
            "**4. Good-Faith Debating**\n"
            "Engage honestly with your opponent's actual position. Deliberate strawmanning, sealioning, "
            "badgering members who step away from a debate, rage-baiting, and trolling undermine the "
            "purpose of the community."
        ),
        (
            "**5. Honest Sourced Evidence & No Misinformation**\n"
            "Do not fabricate statistics, alter quotes, or invent sources to win an argument. When "
            "citing factual claims, provide accurate context and real sources when asked."
        ),
        (
            "**6. English-Only Written Communication & Language Spaces**\n"
            f"All written channels, threads, and forum posts must be in **English** except inside our "
            f"designated language spaces: {lang_list}. You are free to speak **any language** in voice "
            "channels, stage rooms, and private rooms."
        ),
        (
            "**7. Follow Debate Formats, Timers & Judge Decisions**\n"
            "In structured debates and tournaments, respect round timers, speaking order, and staff "
            "directions from Judges, Chief Adjudicators, Head Judges, and Timekeepers. Judge rulings "
            f"are final; if you believe a mistake occurred, open a private ticket in {c_ticket} rather "
            "than arguing in public channels."
        ),
        (
            "**8. Use the Right Channels, Guest Rooms & Private Rooms**\n"
            "Keep discussions in their matching channels and debate topic forums. Respect Guest Room "
            "topics, Guest Mod guidance, and Private Room capacity limits (`Solo` through `Sextet`)."
        ),
        (
            "**9. Sensitive & Controversial Topics**\n"
            f"Highly sensitive or polarizing topics belong in {c_controversial} (restricted access) "
            "or properly framed topic forums. Keep educational, historical, and legal discussions "
            "respectful and analytical."
        ),
        (
            "**10. No Spam, Flooding, or Unrelated Advertising**\n"
            "Do not flood chat with walls of text, copypastas, mass pings, mic-spam, or unsolicited "
            "self-promotion, referral links, or commercial advertisements."
        ),
        (
            "**11. STRICT NO SERVER PROMOTION RULE**\n"
            "Inviting or advertising **any other Discord server** (including your own) is strictly "
            "prohibited everywhere: messages, embeds, forum posts, thread titles, voice channel names "
            "and statuses, scheduled events, member nicknames, and unsolicited DMs to members. "
            "Merely mentioning or recommending another server in normal conversation without inviting "
            "people to join is fine. **Consequences:** 1st confirmed violation = immediate removal + "
            "final warning; 2nd+ violation = immediate removal + **48-hour mute** (counts toward "
            f"the 3-mute ban limit). Report DM advertising in {c_report} with screenshots showing "
            "both the sender and the message."
        ),
        (
            "**12. Privacy & Safety**\n"
            "Never share anyone's personal information (doxxing), private DMs without consent, or "
            "make real-world threats. Recording voice or stage debates without explicit participant "
            "and staff consent is strictly forbidden."
        ),
        (
            "**13. No NSFW or Illegal Content**\n"
            "Sexually explicit imagery, pornography, graphic gore, and illegal content are strictly "
            "prohibited everywhere, including images, GIFs, stickers, custom emojis, and links."
        ),
        (
            "**14. Voice, Stage & Guest Room Etiquette**\n"
            "Do not talk over speakers, use soundboards/voice-changers to disrupt, or ignore Stage "
            "moderators and Guest Mods. Mute your mic when not speaking in busy rooms."
        ),
        (
            "**15. No Impersonation & No Alt Accounts**\n"
            "Do not impersonate staff, judges, bots, or other members. Using alternate accounts to "
            "evade mutes/bans, bypass cooldowns, or manipulate debate votes/ELO rankings will result "
            "in an immediate ban."
        ),
        (
            "**16. Fair Play in Rankings & Tournaments**\n"
            "Match-fixing, win-trading, vote-brigading, and sandbagging are prohibited. Compete "
            "honestly so leaderboard ratings and tournament titles stay meaningful."
        ),
        (
            "**17. How to Report & Get Help**\n"
            f"• Report rule-breaking or DM advertising privately in {c_report}.\n"
            f"• Ask questions, request partnerships, or get help in {c_ticket}.\n"
            f"• Submit moderation appeals in {c_appeals} or a support ticket."
        ),
        (
            "**18. Consequences, Escalation & Appeals**\n"
            "Our moderation is friendly and context-aware — normal banter and genuine debate are "
            "always welcome. When misconduct occurs:\n"
            "moderators may issue a warning, temporarily restrict access, or remove a member, "
            "depending on the conduct and its impact. Serious threats and server advertising may "
            "lead to immediate action. If you believe a decision was made in error, contact the "
            f"moderation team through {c_appeals} or {c_ticket}."
        ),
        (
            "**19. Discord Terms of Service & Community Guidelines**\n"
            "All members must follow Discord's Terms of Service and Community Guidelines at all times."
        ),
        (
            "**20. Staff Authority & Rule Updates**\n"
            "Moderators and Administrators may step in to protect the community even in edge cases "
            "not explicitly listed, and rules may be updated as the server grows.\n\n"
            f"Once you've read everything, react with ✅ below and head to {c_roles} to pick your roles!"
        ),
    ]
    return chunk_sections(sections, max_len=1950)




class PanelsCog(commands.Cog):
    """Administrator commands to publish the server Rules and Server Guide panels."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="rulespanel",
        description="Post the full numbered server rules as consecutive messages with ✅ reaction",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def rulespanel_cmd(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Please run this command in a text channel.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        chunks = build_rules_messages(interaction.guild, self.bot)
        last_msg: discord.Message | None = None
        for chunk in chunks:
            last_msg = await interaction.channel.send(
                content=chunk,
                allowed_mentions=discord.AllowedMentions.none(),
            )

        if last_msg is not None:
            try:
                await last_msg.add_reaction("✅")
            except discord.HTTPException:
                pass

        await interaction.followup.send(
            f"Posted **{len(chunks)}** rules message(s) in {interaction.channel.mention}.",
            ephemeral=True,
        )



async def setup(bot: DebateBot) -> None:
    await bot.add_cog(PanelsCog(bot))
