"""Administrator /rulespanel and /guidepanel commands."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors
from utils.resolvers import resolve_channel, resolve_role

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.panels")

GUEST_ROOM_PAIRS: tuple[tuple[str, str], ...] = (
    ("Political Chamber", "Political Analyst"),
    ("Legal Tribunal", "Legal Scholar"),
    ("Economic Council", "Economist"),
    ("Philosophers' Circle", "Philosopher"),
    ("Theologians' Hall", "Theologian"),
    ("Scientific Society", "Scientist"),
    ("AI Think Tank", "AI Researcher"),
    ("Eco Guardians", "Environmental Expert"),
    ("Medical Council", "Medical Voice"),
    ("Historians' Archive", "Historian"),
    ("Educators' Forum", "Educator"),
    ("Diplomatic Corps", "Diplomat"),
    ("Sociology Circle", "Sociologist"),
    ("Sports Analysts Club", "Sports Analyst"),
    ("Media Critics Guild", "Media Critic"),
    ("Vegan Vanguard", "Vegan Advocate"),
    ("Flat Earth Vanguard", "Flat Earth Advocate"),
    ("Feminist Alliance", "Feminist Advocate"),
    ("Hindu Rakshak", "Hindu Studies Scholar"),
    ("Christian Guardian", "Christian Studies Scholar"),
    ("Muslim Muhafiz", "Islamic Studies Scholar"),
    ("Buddhist Dhamma Guardian", "Buddhist Studies Scholar"),
    ("Atheist Vanguard", "Atheist Advocate"),
    ("Jewish Shomer", "Jewish Studies Scholar"),
    ("Sikh Rakhwala", "Sikh Studies Scholar"),
)

TOPIC_INTEREST_LIST = (
    "Politics, Law, Economics, Philosophy, Religion, Science, AI, Environment, Health, "
    "History, Education, World Affairs, Society, Sports, Media, Veganism, Flat Earth, "
    "Feminism, Hinduism, Christianity, Islam, Buddhism, Atheism, Judaism, Sikhism"
)

SPECIALIST_LIST = ", ".join(spec for _, spec in GUEST_ROOM_PAIRS)


def _ch_mention(guild: discord.Guild, name: str, bot: DebateBot) -> str:
    ch = resolve_channel(guild, name, bot.config)
    if ch is not None:
        return ch.mention
    log.warning("Guide/Rules panel could not resolve channel '%s' in guild %s", name, guild.id)
    return f"#{name}"


def _ch_id_mention(guild: discord.Guild, channel_id: int | None, fallback: str) -> str:
    if channel_id:
        ch = guild.get_channel(channel_id)
        if ch is not None:
            return ch.mention
        return f"<#{channel_id}>"
    return fallback


def _role_mention(guild: discord.Guild, configured_id: int | None, name: str) -> str:
    role = resolve_role(guild, configured_id, name)
    return role.mention if role is not None else f"**{name}**"


def _parse_embed_color(hex_str: str) -> discord.Color:
    try:
        return discord.Color.from_str(hex_str)
    except ValueError:
        return Colors.PRIMARY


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
            "allowed. For example, saying *\"Your economic model ignores inflation\"* is great; saying "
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
            f"• **Active Warnings:** Each warning remains active for **{cfg.warning_active_minutes} minutes** "
            "(lifetime history is preserved permanently).\n"
            f"• **3 Active Warnings = Automatic Timeout:** Reaching {cfg.warnings_before_mute} active "
            "warnings triggers a Discord timeout and resets your active warning cycle.\n"
            f"• **3 Lifetime Mutes = Automatic Ban:** Accumulating {cfg.mutes_before_ban} mutes "
            "results in a server ban.\n"
            "• **Immediate Action:** Credible threats, explicit media, and server promotion are "
            "actioned immediately (server promotion follows its own 1-final-warning then 48h-mute track)."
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


def build_guide_embeds(guild: discord.Guild, bot: DebateBot) -> list[discord.Embed]:
    """Build the comprehensive member-facing Server Guide embeds (excluding all staff channels)."""
    cfg = bot.config
    color = _parse_embed_color(cfg.embed_color_hex)
    footer = cfg.embed_footer_text

    def ch(name: str) -> str:
        return _ch_mention(guild, name, bot)

    def role(rid: int | None, name: str) -> str:
        return _role_mention(guild, rid, name)

    c_lang_forum = _ch_id_mention(guild, cfg.additional_language_forum_id, "#language-forum")
    c_lang_chs = [
        _ch_id_mention(guild, cid, f"#language-channel-{idx}")
        for idx, cid in enumerate(cfg.additional_language_channel_ids, start=1)
    ]
    lang_mentions = ", ".join([c_lang_forum, *c_lang_chs]) if c_lang_chs else c_lang_forum

    guest_lines = [
        f"• {ch(room)} — *{spec}*" for room, spec in GUEST_ROOM_PAIRS
    ]

    rank_mentions = " → ".join(
        role(None, rname) for rname in cfg.rank_role_ids
    )

    page_specs: list[tuple[str, str]] = [
        (
            f"📖 Welcome to the {cfg.server_name} Server Guide",
            (
                f"**{cfg.server_name}** is a friendly, structured community for anyone who enjoys "
                "thoughtful arguments, learning how to reason better, and discussing big ideas across "
                "politics, philosophy, science, religion, law, culture, and everyday life.\n\n"
                "**🚀 Getting Started (5 Easy Steps):**\n"
                f"1. Read {ch('rules')} carefully and react with **✅** on the final message.\n"
                f"2. Complete verification in {ch('verification')}.\n"
                f"3. Pick your topic interests, debate styles, formats, and ping alerts in {ch('roles')}.\n"
                f"4. Introduce yourself in {ch('introductions')}!\n"
                f"5. Jump into {ch('general')}, browse a topic forum, or sign up in {ch('debate-registration')}."
            ),
        ),
        (
            "🏛️ Information, Support & Community Channels",
            (
                "**Information:**\n"
                f"• {ch('rules')} — Community rules & conduct expectations\n"
                f"• {ch('announcements')} — Major server news\n"
                f"• {ch('debate-updates')} — Debate league & bot updates\n"
                f"• {ch('welcome')} — Server welcome overview\n"
                f"• {ch('server-guide')} — This complete navigation guide\n"
                f"• {ch('faq')} — Quick answers to common questions\n"
                f"• {ch('roles')} — Self-assign role button hub\n"
                f"• {ch('verification')} — Member verification gateway\n\n"
                "**Support:**\n"
                f"• {ch('create-ticket')} — General help, partnerships, rank/format questions\n"
                f"• {ch('report-a-user')} — Confidentially report rule-breakers or DM advertising\n"
                f"• {ch('appeals')} — Moderation appeal instructions\n"
                f"• {ch('partnerships')} — Server partnership info\n"
                f"• {ch('staff-applications')} — Apply for moderation, judging, or event staff\n\n"
                "**Community:**\n"
                f"• {ch('general')} — Main English community chat\n"
                f"• {ch('introductions')} — Meet other debaters\n"
                f"• {ch('highlights')} — Best quotes and memorable debate moments\n"
                f"• {ch('suggestions')} — Share ideas for the server\n"
                f"• {ch('bot-commands')} — Run slash commands (`/profile`, `/leaderboard`, `/ai`, etc.)\n"
                f"• {ch('member-milestones')} — Celebrate rank-ups and tournament wins"
            ),
        ),
        (
            "💬 Off-Topic & Language Spaces",
            (
                f"**🌐 Language Spaces & English-Only Policy:**\n"
                f"All written channels are **English-only** *except* {lang_mentions}, where other "
                "languages are welcome! Voice channels allow any language.\n\n"
                "**☕ Off-Topic Hangouts:**\n"
                f"{ch('off-topic')}, {ch('memes')}, {ch('media')}, {ch('pets')}, "
                f"{ch('food-and-cooking')}, {ch('gaming')}, {ch('movies-and-tv')}, {ch('music')}, "
                f"{ch('books-and-reading')}, {ch('sports-talk')}, {ch('tech-and-gadgets')}, "
                f"{ch('travel-and-places')}, {ch('fitness-and-health')}, {ch('art-and-creativity')}, "
                f"{ch('anime-and-manga')}, {ch('cars-and-bikes')}, {ch('late-night-chat')}, "
                f"{ch('career-and-study')}, {ch('games-and-puzzles')}, {ch('word-games')}, "
                f"{ch('counting')}, {ch('vent-and-support')}, {ch('find-friends')}, "
                f"{ch('events-and-meetups')}, {ch('world-news')}, {ch('random-thoughts')}, and "
                f"{ch('giveaways')}."
            ),
        ),
        (
            "🗣️ Debate Topics (Forums) & Daily Discussion",
            (
                "**Debate Topic Forums** *(each debate is its own dedicated forum post!)*:\n"
                f"• {ch('politics-and-government')}, {ch('law-and-justice')}, {ch('economics-and-business')}\n"
                f"• {ch('philosophy-and-ethics')}, {ch('religion-and-belief')}, {ch('society-and-culture')}\n"
                f"• {ch('science-and-technology')}, {ch('artificial-intelligence')}, {ch('environment-and-climate')}\n"
                f"• {ch('health-and-medicine')}, {ch('history')}, {ch('education')}, {ch('international-relations')}\n"
                f"• {ch('sports')}, {ch('entertainment-and-media')}, {ch('topic-requests')}, {ch('open-topics')}\n\n"
                "**Daily Discussion:**\n"
                f"• {ch('topic-of-the-day')} — Automatic daily motion (00:00 UTC) with discussion threads\n"
                f"• {ch('topic-of-the-week')} — Automatic weekly deep-dive (Mondays 00:00 UTC) with For/Against threads\n"
                f"• {ch('polls')} — Quick community polls\n"
                f"• {ch('devils-advocate')} — Practice arguing the opposite side\n"
                f"• {ch('change-my-mind')} — Persuade others and earn Mind Changer credit\n"
                f"• {ch('quick-takes')} — Fast hot-takes & responses\n"
                f"• {ch('controversial-topics')} — Restricted-access forum for sensitive motions"
            ),
        ),
        (
            "⚖️ Structured Debates, Tournaments & Learning",
            (
                "**How a Structured Debate Works (Step-by-Step):**\n"
                f"1. Learn formats in {ch('debate-formats')} (Oxford, Lincoln-Douglas, Parliamentary, Public Forum, Policy, Karl Popper, Switch-Side, Speed, Casual).\n"
                f"2. Challenge someone in {ch('challenge-board')} or sign up in {ch('debate-registration')}.\n"
                f"3. Check upcoming times in {ch('debate-schedule')} and watch matches in {ch('live-debates')}.\n"
                f"4. After judging & audience voting, results post to {ch('results-and-scores')}, ELO updates in {ch('leaderboard')}, completed debates save in {ch('debate-archive')}, and you can ask for critique in {ch('feedback-requests')}.\n\n"
                "**Tournaments:**\n"
                f"• {ch('tournament-announcements')}, {ch('tournament-info')}, {ch('tournament-signup')}, "
                f"{ch('brackets')}, {ch('tournament-chat')}, {ch('hall-of-champions')}.\n\n"
                "**Learning & Improvement:**\n"
                f"• {ch('debate-basics')}, {ch('logical-fallacies')}, {ch('research-and-sources')}, "
                f"{ch('argument-writing')}, {ch('public-speaking')}, {ch('mentorship')}, {ch('resources')}."
            ),
        ),
        (
            "🎙️ Stage Channels, Voice Rooms & Private Rooms",
            (
                "**Stage Channels:**\n"
                f"• {ch('Main Debate Stage')}, {ch('Tournament Stage')}, {ch('Masterclass Stage')}, "
                f"{ch('Open Mic and Q&A')}, {ch('Community Stage')} — Audience listens and requests to speak.\n\n"
                "**Voice Channels:**\n"
                f"• Casual: {ch('Lounge')}, {ch('Open Discussion')}, {ch('Chill Room')}, {ch('Gaming Room 1')}, "
                f"{ch('Gaming Room 2')}, {ch('Music Room')}, {ch('Study Room')}\n"
                f"• Debates: {ch('Practice Room 1')}, {ch('Practice Room 2')}, {ch('Debate Room 1')}, "
                f"{ch('Debate Room 2')}, {ch('Debate Room 3')}, {ch('Spectator Room')}, {ch('AFK')}\n\n"
                "**Private Rooms (10 rooms each):**\n"
                "• **Solo 1–10** (limit 1) • **Duo 1–10** (limit 2) • **Trio 1–10** (limit 3) • "
                "**Quartet 1–10** (limit 4) • **Squad 1–10** (limit 5) • **Sextet 1–10** (limit 6)"
            ),
        ),
        (
            "🏛️ The 25 Topic Guest Rooms",
            (
                "Each Guest Room is dedicated to a specific field and paired with its verified **Topic Specialist** role. "
                "Specialists and invited guests host talks there, and members can join to listen and take part. "
                f"{role(cfg.guest_mod_role_id, 'Guest Mod')}s are temporary moderators who keep order **inside Guest Rooms only**.\n\n"
                + "\n".join(guest_lines[:13])
            ),
        ),
        (
            "🏛️ The 25 Topic Guest Rooms (Continued)",
            "\n".join(guest_lines[13:]),
        ),
        (
            "🎭 Roles, Ranks & Practical Tips",
            (
                "**Progression Ranks** *(tracked in database & shown on your profile card)*:\n"
                f"{rank_mentions}\n\n"
                "**Key Community & Debate Roles:**\n"
                f"• {role(cfg.head_judge_role_id, 'Head Judge')}, {role(cfg.chief_adjudicator_role_id, 'Chief Adjudicator')}, "
                f"{role(cfg.judge_role_id, 'Judge')} — Score structured debates & tournaments.\n"
                f"• {role(cfg.timekeeper_role_id, 'Timekeeper')} & {role(cfg.fact_checker_role_id, 'Fact-Checker')} — Manage round clocks & verify claims.\n"
                f"• {role(cfg.coach_role_id, 'Coach')} & {role(cfg.mentor_role_id, 'Mentor')} — Guide newer debaters in {ch('mentorship')}.\n"
                f"• {role(cfg.guest_mod_role_id, 'Guest Mod')} — Temporary Guest Room moderator.\n\n"
                f"**Self-Assign vs. Specialist Roles ({ch('roles')}):**\n"
                f"• **Topic Interest Roles (25, self-assign):** {TOPIC_INTEREST_LIST}.\n"
                f"• **Topic Specialist Roles (25, staff-verified, linked to Guest Rooms):** {SPECIALIST_LIST}.\n"
                "• Also pick **Debate Style**, **Format Specialist**, and **Notification** roles in the role hub.\n\n"
                "**💡 Newcomer Tips & Strict Promotion Reminder:**\n"
                f"• Use {ch('bot-commands')} for `/profile`, `/leaderboard`, and `/help`.\n"
                f"• Never advertise or send invite links to other Discord servers (here or in DMs) — report DM ads in {ch('report-a-user')}.\n"
                "• Debate ideas boldly, treat people kindly, and have fun!"
            ),
        ),
    ]

    embeds: list[discord.Embed] = []
    for idx, (title, desc) in enumerate(page_specs):
        emb = discord.Embed(
            title=title if idx == 0 or len(title) <= 256 else title[:256],
            description=desc[:4096],
            color=color,
        )
        emb.set_footer(text=footer)
        embeds.append(emb)
    return embeds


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

    @app_commands.command(
        name="guidepanel",
        description="Post the full newcomer Server Guide as clean, non-pinging embeds",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def guidepanel_cmd(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Please run this command in a text channel.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        embeds = build_guide_embeds(interaction.guild, self.bot)

        # Send in batches respecting Discord's 6000-char-per-message embed total
        batch: list[discord.Embed] = []
        batch_chars = 0
        sent_msgs = 0
        for emb in embeds:
            elen = len(emb.title or "") + len(emb.description or "") + len(emb.footer.text or "")
            if batch and (len(batch) >= 5 or batch_chars + elen > 5500):
                await interaction.channel.send(
                    embeds=batch, allowed_mentions=discord.AllowedMentions.none()
                )
                sent_msgs += 1
                batch = [emb]
                batch_chars = elen
            else:
                batch.append(emb)
                batch_chars += elen

        if batch:
            await interaction.channel.send(
                embeds=batch, allowed_mentions=discord.AllowedMentions.none()
            )
            sent_msgs += 1

        await interaction.followup.send(
            f"Posted **{len(embeds)}** Server Guide embed(s) across **{sent_msgs}** message(s) in {interaction.channel.mention}.",
            ephemeral=True,
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(PanelsCog(bot))
