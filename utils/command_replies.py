"""Member commands answer in #bot-commands, wherever they were typed.

The commands themselves know nothing about this. When one is used in another
channel, its interaction is changed so that everything the command shows in
public goes to #bot-commands with a ping for the member. Where they typed it,
the member gets a private note with a link. Answers that were private anyway
stay private and stay where they are.

Staff commands are left alone, and so are the few commands that only make sense
in the channel they are used in, such as the timer of a running debate.
"""

from __future__ import annotations

import io
import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands

from utils.resolvers import resolve_channel

if TYPE_CHECKING:
    from config import Config

log = logging.getLogger("debate_bot.command_replies")

HOME = "bot-commands"
MESSAGE_LIMIT = 2000
_ANSWERS = "command_answers"
_MISSING: Any = discord.utils.MISSING

# Staff commands that look for the right role in their own code. All other
# staff commands are recognised by the permission they ask for.
STAFF_COMMANDS = frozenset({
    "judge ballot", "judge feedback", "judge panel", "judge result",
    "tournament advance", "tournament announce", "tournament champion", "tournament create",
    "tournament report", "tournament schedule", "tournament seed",
})

# Only the member ever sees the answer to these, so there is nothing to move.
PRIVATE_COMMANDS = frozenset({
    "archive export", "archive save", "archive search", "audience vote", "channels blueprint",
    "debate decline", "debate info", "debate register", "formats", "glossary", "help",
    "matchmaking leave", "resources", "roles catalog", "settings", "topic history",
    "topic suggest", "tournament signup", "tournament withdraw",
})

# Part of a talk that is going on: useless anywhere else.
LIVE_COMMANDS = frozenset({
    "debate coinflip", "poi", "timer next", "timer pause", "timer prep", "timer skip", "timer start",
})

# Set up and end debates, which is what the debate channels are for.
DEBATE_COMMANDS = frozenset({
    "debate accept", "debate cancel", "debate challenge", "debate create", "debate forfeit",
    "debate open", "debate rematch", "matchmaking join", "practice partner",
})
DEBATE_CATEGORIES = ("structured-debates", "tournaments")

# These write the posts that a channel of their own is made of.
OWN_CHANNELS = {
    "changemymind": "change-my-mind",
    "devilsadvocate": "devils-advocate",
    "hottake": "quick-takes",
    "poll create": "polls",
    "poll quick": "polls",
}


def is_staff_command(command: app_commands.Command[Any, ..., Any]) -> bool:
    if command.qualified_name in STAFF_COMMANDS:
        return True
    step: Any = command
    while step is not None:
        if step.default_permissions is not None:
            return True
        step = step.parent
    return any(getattr(check, "__qualname__", "").startswith("has_permissions.") for check in command.checks)


def used_in(interaction: discord.Interaction) -> int | None:
    """The channel a command was typed in, also when its answer went elsewhere."""
    answers = interaction.extras.get(_ANSWERS)
    return answers.typed_in if answers is not None else interaction.channel_id


class MemberCommandTree(app_commands.CommandTree):
    """The bot's commands, with the answers of member commands in one channel."""

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        # Autocomplete comes through here too, and has no answer to move.
        if interaction.type is discord.InteractionType.application_command:
            try:
                home = answer_channel(interaction, self.client.config)  # type: ignore[attr-defined]
                if home is not None:
                    assert interaction.command is not None and interaction.data is not None
                    name = f"</{interaction.command.qualified_name}:{interaction.data['id']}>"  # type: ignore[typeddict-item]
                    _redirect(interaction, home, name)
            except Exception:  # Where an answer goes must never decide whether there is one.
                log.exception("Could not work out where a command should answer")
        return True


def answer_channel(interaction: discord.Interaction, config: Config) -> discord.TextChannel | None:
    """Where the answer belongs, or None if it stays where the command was used."""
    guild, channel, command = interaction.guild, interaction.channel, interaction.command
    if guild is None or channel is None or not isinstance(command, app_commands.Command):
        return None
    name = command.qualified_name
    if name in PRIVATE_COMMANDS or is_staff_command(command):
        return None
    home = resolve_channel(guild, HOME, config)
    if not isinstance(home, discord.TextChannel) or home.id in (channel.id, getattr(channel, "parent_id", None)):
        return None
    if not _open_to_all(channel, guild) or _belongs_here(name, channel, guild, config):
        return None
    mine = home.permissions_for(guild.me)
    if not (mine.view_channel and mine.send_messages and mine.embed_links and mine.attach_files):
        log.warning("I cannot post in #%s, so commands answer where they are used", home.name)
        return None
    if isinstance(interaction.user, discord.Member) and not home.permissions_for(interaction.user).view_channel:
        return None  # a link they could not open
    return home


def _open_to_all(channel: Any, guild: discord.Guild) -> bool:
    """What is said in a hidden channel must not turn up in a public one."""
    if isinstance(channel, discord.Thread):
        if channel.is_private():
            return False
        channel = channel.parent
    return isinstance(channel, discord.abc.GuildChannel) and channel.permissions_for(guild.default_role).view_channel


def _belongs_here(name: str, channel: Any, guild: discord.Guild, config: Config) -> bool:
    own = OWN_CHANNELS.get(name)
    if own is not None:
        found = resolve_channel(guild, own, config)
        return found is not None and found.id in (channel.id, getattr(channel, "parent_id", None))
    if name not in LIVE_COMMANDS | DEBATE_COMMANDS:
        return False
    if isinstance(channel, discord.Thread):
        return True
    if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        return name in LIVE_COMMANDS
    if channel.category_id not in {config.category_ids.get(key) for key in DEBATE_CATEGORIES} - {None}:
        return False
    # Not in #leaderboard and the like, where members only read.
    return channel.permissions_for(guild.default_role).send_messages


# ---------------------------------------------------------------------------
# The changed interaction
# ---------------------------------------------------------------------------


def _redirect(interaction: discord.Interaction, home: discord.TextChannel, command: str) -> None:
    interaction.extras[_ANSWERS] = _Answers(interaction, home, command)
    # Polls, lobbies and timers note the channel their message is in.
    interaction.channel = home
    interaction.__class__ = _Redirected


class _Redirected(discord.Interaction):
    """An interaction that answers through :class:`_Answers`."""

    __slots__ = ()

    @property
    def _answers(self) -> _Answers:
        return self.extras[_ANSWERS]

    @property
    def response(self) -> Any:
        return self._answers.response

    @property
    def followup(self) -> Any:
        return self._answers.followup

    async def original_response(self) -> Any:
        return self._answers.first or await super().original_response()

    async def edit_original_response(self, **options: Any) -> Any:
        return await self._answers.edit(options)

    async def delete_original_response(self) -> None:
        if self._answers.first is not None:
            await self._answers.first.delete()
        else:
            await super().delete_original_response()


class _Answers:
    """Everything one command says, sorted into public and private."""

    def __init__(self, interaction: discord.Interaction, home: discord.TextChannel, command: str) -> None:
        self.interaction = interaction
        self.home = home
        self.command = command
        self.typed_in = interaction.channel_id
        self.webhook = interaction.followup  # the real one, from before the change
        self.response = _Response(interaction, self)
        self.followup = _Followup(self)
        self.first: discord.Message | None = None  # the first message in #bot-commands
        self.private_next = False  # the command asked for a private answer
        self.original_used = False  # the private answer in place is taken
        self.failed = False  # posting in #bot-commands did not work

    @property
    def heading(self) -> str:
        return f"{self.interaction.user.mention} used {self.command}"

    async def post(self, content: Any, options: dict[str, Any]) -> Any:
        """Show something in public, which means in #bot-commands."""
        options = {key: value for key, value in options.items() if value is not _MISSING}
        text = None if content in (None, _MISSING) else str(content)
        if self.failed:
            return await self.whisper(text, options)
        sent = {**options, "allowed_mentions": _and_asker(options.get("allowed_mentions"), self.interaction.user)}
        starts = self.first is None
        try:
            if starts:
                joined = f"{self.heading}\n{text}" if text else self.heading
                if len(joined) > MESSAGE_LIMIT or isinstance(options.get("view"), discord.ui.LayoutView):
                    await self.home.send(self.heading, allowed_mentions=sent["allowed_mentions"])
                    joined = text
                text_sent = joined
            else:
                text_sent = text
            message = await self.home.send(text_sent, **sent)
        except discord.HTTPException as exc:
            log.warning("Could not post the answer to %s in #%s: %s", self.command, self.home.name, exc)
            self.failed = True
            return await self.whisper(text, _afresh(options))
        if starts:
            self.first = message
            await self._leave_note(message)
        return message

    async def whisper(self, content: str | None, options: dict[str, Any]) -> Any:
        """Show something only to the member, where they are."""
        options = {key: value for key, value in options.items() if key != "delete_after"}
        if content is not None:
            options["content"] = content
        self.original_used = True
        return await self.webhook.send(**{**options, "ephemeral": True, "wait": True})

    async def edit(self, options: dict[str, Any]) -> Any:
        if self.first is not None:
            if options.get("content") is not None and self.first.content.startswith(self.heading):
                options = {**options, "content": f"{self.heading}\n{options['content']}"[:MESSAGE_LIMIT]}
            return await self.first.edit(**options)
        if self.private_next or self.original_used:
            return await discord.Interaction.edit_original_response(self.interaction, **options)
        files = [item for item in options.pop("attachments", None) or () if isinstance(item, discord.File)]
        shown = {key: value for key, value in options.items() if value is not None}
        return await self.post(shown.pop("content", None), {**shown, **({"files": files} if files else {})})

    async def _leave_note(self, message: discord.Message) -> None:
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Click here to see it", url=message.jump_url))
        note = f"Your {self.command} answer was posted in {self.home.mention}."
        try:
            if self.original_used:
                await self.webhook.send(note, view=view, ephemeral=True)
            else:
                self.original_used = True
                await discord.Interaction.edit_original_response(self.interaction, content=note, view=view)
        except discord.HTTPException:
            log.debug("Could not leave the note about %s", self.command, exc_info=True)


class _Response(discord.InteractionResponse):
    """The first answer. It is always a private one, because of the note."""

    def __init__(self, parent: discord.Interaction, answers: _Answers) -> None:
        super().__init__(parent)
        self._answers = answers

    async def defer(self, *, ephemeral: bool = False, thinking: bool = False) -> Any:
        self._answers.private_next = ephemeral
        return await super().defer(ephemeral=True, thinking=True)

    async def send_message(self, content: Any = None, **options: Any) -> Any:
        if options.get("ephemeral"):
            self._answers.original_used = True
            return await super().send_message(content, **options)
        options.pop("ephemeral", None)
        # Discord waits three seconds for this. A picture can take longer.
        await super().defer(ephemeral=True, thinking=True)
        return await self._answers.post(content, options)

    async def send_modal(self, modal: Any, /) -> Any:
        answers, on_submit = self._answers, modal.on_submit

        async def submitted(interaction: discord.Interaction) -> None:
            _redirect(interaction, answers.home, answers.command)
            interaction.extras[_ANSWERS].typed_in = answers.typed_in
            await on_submit(interaction)

        modal.on_submit = submitted
        return await super().send_modal(modal)


class _Followup:
    """Later answers. Everything but sending is left to the real webhook."""

    def __init__(self, answers: _Answers) -> None:
        self._answers = answers

    async def send(self, content: Any = _MISSING, **options: Any) -> Any:
        options.pop("wait", None)
        # Discord makes the first answer private if the wait for it was.
        private = options.pop("ephemeral", False) or self._answers.private_next
        self._answers.private_next = False
        if private:
            shown = {key: value for key, value in options.items() if value is not _MISSING}
            return await self._answers.whisper(None if content is _MISSING else content, shown)
        return await self._answers.post(content, options)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._answers.webhook, name)


def _and_asker(wanted: discord.AllowedMentions | None, asker: discord.abc.User) -> discord.AllowedMentions:
    """The pings the command asked for, plus the member who used it."""
    if wanted is None:
        return discord.AllowedMentions(everyone=False, roles=False, users=True)
    users = wanted.users
    if isinstance(users, (list, tuple)):
        users = [*users, asker]
    elif users is discord.mentions.default:  # not mentioned, which means allowed
        users = True
    elif users is not True:
        users = [asker]
    roles = wanted.roles if wanted.roles is True or isinstance(wanted.roles, (list, tuple)) else False
    return discord.AllowedMentions(everyone=wanted.everyone is True, roles=roles, users=users)


def _afresh(options: dict[str, Any]) -> dict[str, Any]:
    """The same files again, for a second attempt after sending them failed."""

    def again(file: discord.File) -> discord.File:
        file.fp.seek(0)
        return discord.File(io.BytesIO(file.fp.read()), file.filename, spoiler=file.spoiler, description=file.description)

    options = dict(options)
    if isinstance(options.get("file"), discord.File):
        options["file"] = again(options["file"])
    if options.get("files"):
        options["files"] = [again(file) for file in options["files"]]
    return options
