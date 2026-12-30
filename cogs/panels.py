"""Administrator command for publishing the numbered server rules."""

from __future__ import annotations

import logging
import re
from abc import abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from cogs.roles import build_role_hub_embed, build_role_hub_view
from utils.automation import Blocked, Context, Plan, Step
from utils.progression import PROGRESSION_RANKS
from utils.registry import ENGLISH_HELP, registered_id
from utils.resolvers import resolve_channel
from utils.search_and_ai import DEBATE_FORMATS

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
    return chunk_sections(build_rules_sections(guild, bot), max_len=1950)


def _english_help(guild: discord.Guild, bot: DebateBot) -> list[str]:
    """The help channel where any language is allowed, once it exists."""
    channel_id = registered_id(bot, guild.id, ENGLISH_HELP)
    return [f"<#{channel_id}>"] if channel_id is not None else []


def build_rules_sections(guild: discord.Guild, bot: DebateBot) -> list[str]:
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
    lang_list = ", ".join([c_lang_forum, *c_lang_chs, *_english_help(guild, bot)])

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
            "**8. Use the Right Channels, Home Turf & Private Rooms**\n"
            "Keep discussions in their matching channels and debate topic forums. In Home Turf, stay on "
            "the room's topic and listen to its Room Host. Respect Private Room limits (`Duo` to `Sextet`)."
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
            "and staff consent is strictly forbidden. Edited and deleted messages are kept in a staff log."
        ),
        (
            "**13. No NSFW or Illegal Content**\n"
            "Sexually explicit imagery, pornography, graphic gore, and illegal content are strictly "
            "prohibited everywhere, including images, GIFs, stickers, custom emojis, and links."
        ),
        (
            "**14. Voice, Stage & Home Turf Etiquette**\n"
            "Do not talk over speakers, use soundboards/voice-changers to disrupt, or ignore Stage "
            "moderators and Room Hosts. Mute your mic when not speaking in busy rooms."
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
    return sections


def build_faq_messages(guild: discord.Guild, bot: DebateBot) -> list[str]:
    return chunk_sections(build_faq_sections(guild, bot), 1900)


def build_faq_sections(guild: discord.Guild, bot: DebateBot) -> list[str]:
    """Build the FAQ as plain text (no embeds).

    Answers describe what this bot and server actually do, so the FAQ cannot
    drift from the implementation. Competition speech times are the published
    National Speech & Debate Association figures; the server's own `/timer`
    presets are shortened for Discord and are listed from DEBATE_FORMATS so the
    two can never disagree.
    """
    cfg = bot.config

    def ch(key: str, fallback: str) -> str:
        configured = cfg.channel_ids.get(key)
        if configured:
            channel = guild.get_channel(configured)
            if channel is not None:
                return channel.mention
            return f"<#{configured}>"
        return _ch_mention(guild, key, bot) or f"#{fallback}"

    rules = ch("rules", "rules")
    roles_ch = ch("roles", "roles")
    guide = (
        guild.get_channel(cfg.server_guide_channel_id).mention
        if cfg.server_guide_channel_id and guild.get_channel(cfg.server_guide_channel_id)
        else ch("server-guide", "server-guide")
    )
    tickets = ch("create-ticket", "create-ticket")
    appeals = ch("appeals", "appeals")
    report = ch("report-a-user", "report-a-user")
    bot_cmds = ch("bot-commands", "bot-commands")
    challenge = ch("challenge-board", "challenge-board")
    live = ch("live-debates", "live-debates")
    topic_day = ch("topic-of-the-day", "topic-of-the-day")
    topic_week = ch("topic-of-the-week", "topic-of-the-week")
    leaderboard = ch("leaderboard", "leaderboard")
    suggestions = ch("suggestions", "suggestions")
    language_forum = (
        guild.get_channel(cfg.additional_language_forum_id).mention
        if cfg.additional_language_forum_id and guild.get_channel(cfg.additional_language_forum_id)
        else "#languages"
    )

    ranks = " → ".join(f"**{name}** ({count:,})" for name, count, _attr in PROGRESSION_RANKS)
    timer_rows = "\n".join(
        f"> `{name}` — " + ", ".join(f"{phase} {secs // 60}:{secs % 60:02d}" for phase, secs in spec["phases"])
        for name, spec in DEBATE_FORMATS.items()
    )

    sections: list[str] = []

    sections.append(
        "# ❓ Frequently Asked Questions\n"
        "Everything below reflects how this server actually works right now. "
        f"For the full walkthrough see {guide}; for the rules themselves see {rules}."
    )

    sections.append(
        "## Getting started\n"
        "**Do I need debate experience?**\n"
        "> No. Most members have none. Plenty of people here only ever argue in the chat channels "
        "and never enter a formal round, and that's a completely normal way to use the server.\n\n"
        "**How do I actually start?**\n"
        f"> Read {rules}, grab your interests in {roles_ch}, then pick any argument that looks "
        f"interesting. {topic_day} is the easiest entry point — there's a new question every day "
        "with the strongest case already written for both sides.\n\n"
        "**How do I get roles?**\n"
        f"> {roles_ch} has a self-assign panel. Click a button, get the role, click again to remove "
        "it. Topic interests, debate styles, formats, and notification pings are all self-serve. "
        "Staff, judge, and specialist roles are granted by the team, not self-assigned."
    )

    sections.append(
        "## Debating here\n"
        "**What's the difference between the chat channels and a formal debate?**\n"
        "> Chat channels are unstructured — jump in any time. A formal debate has sides, rounds, "
        "timed speeches, and a result that goes on your record.\n\n"
        "**How do I start a formal debate?**\n"
        f"> `/debate create` opens a lobby anyone can join. `/debate challenge` calls out one "
        f"specific person. Open challenges get posted to {challenge} and timed rounds run in "
        f"{live}.\n\n"
        "**What happens in a round?**\n"
        "> A lobby fills up → the host starts it → the bot creates a thread and runs the rounds on "
        "a timer → voting opens → the result is recorded. Buttons drive the whole thing; you never "
        "need to remember a command mid-round.\n\n"
        "**Who decides who won?**\n"
        "> Audience votes by default. Debaters can't vote in their own debate and everyone gets one "
        "vote, which you can change while voting is open. Tournament rounds can be scored by Judges "
        "instead, using `/judge ballot`.\n\n"
        "**Can I argue a side I don't believe?**\n"
        "> Yes, and it's encouraged — that's what the **Devil's Advocate** and **Switch-Side** roles "
        "are for. Arguing a position well is a skill, not a confession."
    )

    sections.append(
        "## Formats and timers\n"
        "**Which formats does the bot run?**\n"
        f"{timer_rows}\n\n"
        "> Start one with `/timer start`, then `/timer next`, `/timer pause`, and `/timer skip`. "
        "The bot announces 30-second and 10-second warnings automatically.\n\n"
        "**Why are these shorter than real competition times?**\n"
        "> They're deliberately condensed for Discord. For reference, the official National Speech & "
        "Debate Association times are: **Lincoln-Douglas** — 6-minute affirmative constructive, "
        "3-minute cross-examination, 7-minute negative constructive, 3-minute cross-examination, "
        "4-minute first affirmative rebuttal, 6-minute negative rebuttal, 3-minute second "
        "affirmative rebuttal. **Public Forum** — four 4-minute speeches, three 3-minute crossfires "
        "including grand crossfire, and a 2-minute final focus, running about 35 minutes per round. "
        "`/formats` and `/debate-tools explain-format` cover the rules of each style.\n\n"
        "**What's a POI?**\n"
        "> A Point of Information: a brief interjection offered during an opponent's speech, which "
        "they may accept or decline. Use `/poi` during a live round."
    )

    sections.append(
        "## Ranks and stats\n"
        "**How do I rank up?**\n"
        "> By taking part. Every real message is one point, whatever it is about. Time in voice "
        "channels adds 25 points an hour for up to two hours a day, while you are unmuted and not "
        "alone.\n\n"
        f"**The ladder**\n> {ranks}\n\n"
        "> Ranks never go down. Once you've earned one, it's yours.\n\n"
        "**Why didn't my message count?**\n"
        "> It was probably a one-word reply, only emoji or a link, a command, nearly the same as "
        "something you just said, or past the limit of 12 a minute. Language channels, tickets and "
        "the chat inside voice rooms don't count, and neither do messages moderation removed.\n\n"
        "**Where do I see my progress?**\n"
        f"> `/profile` or `/rank` for your card, `/leaderboard` for the rankings — also posted in "
        f"{leaderboard} — `/achievements` for badges, and `/stats head-to-head` to compare yourself "
        f"with another member. Run these in {bot_cmds} to keep other channels clear."
    )

    sections.append(
        "## Language and moderation\n"
        "**Why was my message removed for language?**\n"
        f"> Channels are **English-only** so every member can follow every argument. "
        f"{', '.join([language_forum, *_english_help(guild, bot)])} and the other-languages channels "
        "exist precisely so you can use your own language — use those freely.\n\n"
        "**Will the bot warn me for arguing about violent topics?**\n"
        "> No. Debating war, crime, capital punishment, terrorism, atrocity or abuse is normal here "
        "and is explicitly allowed. The bot only acts on an attack aimed at a **specific real "
        "person** — a credible threat, sustained harassment, doxxing, or content sexualising a "
        "minor. Arguing that a government, profession or ideology deserves something is political "
        "speech, not a threat.\n\n"
        "**How do warnings work?**\n"
        f"> Warnings expire on a rolling window. {cfg.warnings_before_mute} active warnings leads to "
        f"a {24}-hour mute; {cfg.mute_strikes_before_ban} active mute strikes leads to a ban. Your "
        "roles are saved when you're muted and restored when it lifts. Anything the bot is unsure "
        "about goes to a human instead of being actioned.\n\n"
        "**I think a moderation action was wrong.**\n"
        f"> Appeal in {appeals} or open a ticket in {tickets}. Moderators can review and clear "
        "warnings, and every automated action is logged for staff to check.\n\n"
        "**Someone is breaking the rules.**\n"
        f"> Report them in {report}, or right-click their message → **Apps** → **Report DM "
        f"Advertising** for DM spam. Don't retaliate — let staff handle it."
    )

    sections.append(
        "## Everything else\n"
        "**Can I advertise my server?**\n"
        "> No. Invite links and recruitment pitches are removed automatically. Partnership enquiries "
        "go through a ticket.\n\n"
        "**Can I make my own voice room?**\n"
        "> Yes — join the **Join to Create** channel and the bot makes one you own. You can rename "
        "it, set a user limit, lock it, and trust or remove specific people. It deletes itself when "
        "empty and remembers your settings for next time.\n\n"
        "**Where do daily and weekly topics come from?**\n"
        f"> {topic_day} posts every day at 00:00 UTC and {topic_week} every Monday. Both are "
        "generated fresh from live web sources, with the strongest arguments for and against plus "
        "links to where the information came from.\n\n"
        "**I have an idea for the server.**\n"
        f"> Post it in {suggestions}. Suggestions genuinely do get adopted.\n\n"
        "**Is the bot open source?**\n"
        "> Ask staff — the maintainer can point you at it.\n\n"
        f"**My question isn't here.**\n> Open a ticket in {tickets} and a human will answer."
    )

    return sections


# ---------------------------------------------------------------------------
# Changing text that is already posted
# ---------------------------------------------------------------------------

_BOLD_LINE_RE = re.compile(r"^\*\*(.+?)\*\*$", re.MULTILINE)
MESSAGE_LIMIT = 2000


def paragraph_key(paragraph: str) -> str | None:
    """What a paragraph is about: its rule number, or the question it answers."""
    match = _BOLD_LINE_RE.search(paragraph)
    if match is None:
        return None
    title = match.group(1).strip()
    number = re.match(r"(\d+)\.", title)
    return f"rule {number.group(1)}" if number else title.casefold()


def replace_paragraphs(text: str, new: dict[str, str]) -> str:
    return "\n\n".join(
        new.get(paragraph_key(paragraph) or "", paragraph) for paragraph in text.split("\n\n")
    )


class _EditPostedText(Step):
    """Change a few paragraphs inside messages the bot has already posted.

    The messages are edited where they stand rather than posted again. Members
    confirm the rules by reacting to the last one, and a new message would
    start without those reactions.
    """

    section: str
    timeout = 120.0
    title: str
    about: str
    how_to_post: str
    paragraphs: frozenset[str]

    @abstractmethod
    def _channel_id(self, ctx: Context) -> int | None: ...

    @abstractmethod
    def _sections(self, ctx: Context) -> list[str]: ...

    async def _edits(self, ctx: Context) -> list[dict[str, str]]:
        channel_id = self._channel_id(ctx)
        if channel_id is None or channel_id not in ctx.channels:
            raise Blocked("the channel it is posted in was not found")
        new = {
            key: paragraph
            for paragraph in "\n\n".join(self._sections(ctx)).split("\n\n")
            if (key := paragraph_key(paragraph)) in self.paragraphs
        }
        me = ctx.bot.user.id if ctx.bot.user else 0
        found = False
        edits: list[dict[str, str]] = []
        for message in await ctx.rest.messages(channel_id):
            if int(message["author"]["id"]) != me:
                continue
            before = str(message["content"])
            if not any(paragraph_key(part) in new for part in before.split("\n\n")):
                continue
            found = True
            after = replace_paragraphs(before, new)
            if after != before:
                if len(after) > MESSAGE_LIMIT:
                    raise Blocked(f"the new text is too long for one message; {self.how_to_post}")
                edits.append({"id": str(message["id"]), "before": before, "after": after})
        if not found:
            raise Blocked(f"the bot has not posted them there; {self.how_to_post}")
        return edits

    async def plan(self, ctx: Context) -> Plan:
        line = f"{self.title}: {self.about}"
        try:
            edits = await self._edits(ctx)
        except Blocked as exc:
            return Plan("blocked", line, (str(exc),))
        return Plan("todo" if edits else "done", line)

    async def apply(self, ctx: Context) -> None:
        edits = await self._edits(ctx)
        channel_id = self._channel_id(ctx)
        assert channel_id is not None
        await ctx.record(
            f"Edit {self.title.lower()}",
            {
                "op": "restore_messages", "channel_id": channel_id,
                "name": ctx.channels[channel_id]["name"], "messages": edits,
            },
        )
        for edit in edits:
            await ctx.rest.edit_message(channel_id, int(edit["id"]), edit["after"])


@dataclass(slots=True)
class EditRulesText(_EditPostedText):
    section: str
    title = "Rules"
    about = (
        "rules 8 and 14 mention Home Turf and Room Hosts, rule 6 allows other languages in "
        "english-help, rule 12 says edited and deleted messages are logged"
    )
    how_to_post = "post them again with /rulespanel"
    paragraphs = frozenset({"rule 6", "rule 8", "rule 12", "rule 14"})

    def _channel_id(self, ctx: Context) -> int | None:
        channel = resolve_channel(ctx.guild, "rules", ctx.bot.config)
        return channel.id if channel is not None else None

    def _sections(self, ctx: Context) -> list[str]:
        return build_rules_sections(ctx.guild, ctx.bot)


@dataclass(slots=True)
class EditFaqText(_EditPostedText):
    section: str
    title = "FAQ"
    about = "corrects what counts toward ranks and adds english-help"
    how_to_post = "post it again with /faqpanel"
    paragraphs = frozenset({
        "how do i rank up?", "why didn't my message count?", "why was my message removed for language?",
    })

    def _channel_id(self, ctx: Context) -> int | None:
        channel = resolve_channel(ctx.guild, "faq", ctx.bot.config)
        return channel.id if channel is not None else None

    def _sections(self, ctx: Context) -> list[str]:
        return build_faq_sections(ctx.guild, ctx.bot)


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
        name="faqpanel",
        description="Post the full FAQ as plain-text messages (no embeds)",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    @app_commands.describe(channel="Channel to post the FAQ in (defaults to the configured #faq)")
    async def faqpanel_cmd(
        self, interaction: discord.Interaction, channel: discord.TextChannel | None = None
    ) -> None:
        assert interaction.guild is not None
        target: discord.abc.Messageable | None = channel
        if target is None:
            configured = self.bot.config.channel_ids.get("faq")
            target = interaction.guild.get_channel(configured) if configured else None
        if target is None:
            target = interaction.channel
        if not isinstance(target, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Set `CHANNEL_FAQ` or pass a text channel to post the FAQ in.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        chunks = build_faq_messages(interaction.guild, self.bot)
        for chunk in chunks:
            await target.send(
                content=chunk,
                allowed_mentions=discord.AllowedMentions.none(),
                suppress_embeds=True,
            )
        await interaction.followup.send(
            f"Posted **{len(chunks)}** FAQ message(s) in {target.mention}.", ephemeral=True
        )

    @app_commands.command(
        name="rolespanel",
        description="Post the Self-Assign Role Hub in the configured #roles channel",
    )
    @app_commands.describe(channel="Override the destination (defaults to the configured #roles)")
    @app_commands.checks.has_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def rolespanel_cmd(
        self, interaction: discord.Interaction, channel: discord.TextChannel | None = None
    ) -> None:
        """Post the role hub.

        This is the one panel that keeps its embed: it is a navigational hub of
        buttons, not prose to be read.
        """
        assert interaction.guild is not None
        target: discord.abc.Messageable | None = channel
        if target is None:
            configured = self.bot.config.channel_ids.get("roles")
            target = interaction.guild.get_channel(configured) if configured else None
        if target is None:
            target = resolve_channel(interaction.guild, "roles", self.bot.config)
        if target is None:
            target = interaction.channel
        if not isinstance(target, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Set `CHANNEL_ROLES` or pass a text channel to post the role panel in.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        await target.send(embed=build_role_hub_embed(), view=build_role_hub_view())
        await interaction.followup.send(
            f"Self-Assign Role Hub posted in {target.mention}.", ephemeral=True
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(PanelsCog(bot))
