"""Member commands answer in #bot-commands, with a private link where they were typed."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import discord
import pytest
import pytest_asyncio
from discord import app_commands

from bot import EXTENSIONS, DebateBot
from config import Config
from database import Database
from utils import command_replies
from utils.command_replies import answer_channel, is_staff_command, used_in

GUILD, BOT, OWNER, SAM, BOO = 1, 2, 3, 40, 41
GENERAL, HOME, STAFF, MIND, SIGNUP, BOARD, VOICE, OPEN_THREAD, SECRET_THREAD, POLLS = range(60, 70)
DEBATES = 80
VIEW, SEND = discord.Permissions(view_channel=True).value, discord.Permissions(send_messages=True).value

# Every member command whose answer everyone can see. A new command has to be
# added here, or to one of the lists in utils/command_replies.py, on purpose.
PUBLIC = {
    "achievements", "changemymind", "debate accept", "debate cancel", "debate challenge", "debate coinflip",
    "debate create", "debate forfeit", "debate leaderboard", "debate list", "debate open", "debate profile",
    "debate rematch", "debate schedule", "debate topics", "debate-tools build", "debate-tools coach",
    "debate-tools evidence", "debate-tools explain-format", "debate-tools factcheck", "debate-tools fallacy-check",
    "debate-tools practice", "debate-tools rebuttal", "debate-tools steelman", "debate-tools summary",
    "devilsadvocate", "fallacy daily", "history", "hottake", "leaderboard", "matchmaking join", "ping", "poi",
    "poll create", "poll quick", "practice drill", "practice partner", "practice solo", "profile", "rank",
    "season info", "serverinfo", "stats head-to-head", "stats overview", "timer next", "timer pause", "timer prep",
    "timer skip", "timer start", "topic current", "topic random", "topic research", "topic vote",
    "tournament bracket", "tournament standings", "trivia", "userinfo",
}


def _channel(channel_id: int, name: str, kind: int = 0, parent: int | None = None, deny: int = 0) -> dict[str, Any]:
    return {
        "id": str(channel_id), "type": kind, "name": name, "position": channel_id, "guild_id": str(GUILD),
        "parent_id": str(parent) if parent else None, "bitrate": 64000, "user_limit": 0,
        "permission_overwrites": [{"id": str(GUILD), "type": 0, "allow": "0", "deny": str(deny)}],
    }


def _thread(thread_id: int, kind: int) -> dict[str, Any]:
    return {
        "id": str(thread_id), "type": kind, "name": "a thread", "guild_id": str(GUILD), "parent_id": str(GENERAL),
        "owner_id": str(SAM), "message_count": 0, "member_count": 1, "rate_limit_per_user": 0,
        "thread_metadata": {
            "archived": False, "auto_archive_duration": 60, "archive_timestamp": "2026-12-30T00:00:00+00:00",
            "locked": False,
        },
    }


def _member(user_id: int, name: str) -> dict[str, Any]:
    return {
        "user": {"id": str(user_id), "username": name, "discriminator": "0", "avatar": None, "bot": user_id == BOT},
        "roles": [], "joined_at": "2026-12-01T00:00:00+00:00", "deaf": False, "mute": False, "flags": 0,
    }


@pytest_asyncio.fixture
async def bot(tmp_path: Path):
    config = Config(
        token="dummy", db_path=tmp_path / "replies.db", channel_ids={"bot-commands": HOME},
        category_ids={"structured-debates": DEBATES},
    )
    db = Database(config.db_path)
    await db.connect()
    made = DebateBot(config=config, db=db)
    everyone = discord.Permissions(
        view_channel=True, send_messages=True, embed_links=True, attach_files=True, read_message_history=True
    )
    made._connection.user = discord.ClientUser(state=made._connection, data=_member(BOT, "helper")["user"])  # type: ignore[arg-type]
    guild = discord.Guild(state=made._connection, data={  # type: ignore[typeddict-item]
        "id": str(GUILD), "name": "Debate", "owner_id": str(OWNER), "member_count": 4,
        "roles": [{"id": str(GUILD), "name": "@everyone", "permissions": str(everyone.value), "position": 0}],
        "members": [_member(BOT, "helper"), _member(OWNER, "owner"), _member(SAM, "sam"), _member(BOO, "boo")],
        "channels": [
            _channel(GENERAL, "💬┊general"), _channel(HOME, "🤖┊bot-commands"), _channel(STAFF, "staff", deny=VIEW),
            _channel(MIND, "🔄┊change-my-mind"), _channel(DEBATES, "Structured debates", 4),
            _channel(SIGNUP, "debate-registration", parent=DEBATES),
            _channel(BOARD, "leaderboard", parent=DEBATES, deny=SEND), _channel(VOICE, "talk", 2),
            _channel(POLLS, "polls", deny=SEND),
        ],
        "threads": [_thread(OPEN_THREAD, 11), _thread(SECRET_THREAD, 12)],
    })
    made._connection._add_guild(guild)
    try:
        for extension in EXTENSIONS:
            await made.load_extension(extension)
        yield made
    finally:
        await made.close()


def _interaction(bot: DebateBot, name: str, channel: int = GENERAL, user: int = SAM, kind: int = 2) -> discord.Interaction:
    first, *rest = name.split()
    options: list[dict[str, Any]] = []
    for word in reversed(rest):
        options = [{"name": word, "type": 1, "options": options}]
    guild = bot.get_guild(GUILD)
    assert guild is not None
    found = guild.get_channel_or_thread(channel)
    raw = {"id": str(channel), "type": found.type.value, "name": found.name}  # type: ignore[union-attr]
    return discord.Interaction(state=bot._connection, data={  # type: ignore[typeddict-item]
        "id": "900", "application_id": str(BOT), "type": kind, "token": "t", "version": 1, "guild_id": str(GUILD),
        "channel_id": str(channel), "channel": raw, "member": {**_member(user, "sam"), "permissions": "0"},
        "data": {"id": "77", "name": first, "type": 1, "options": options}, "entitlements": [],
        "authorizing_integration_owners": {}, "context": 0, "attachment_size_limit": 1,
    })


class Discord:
    """What reaches Discord, in order: (what, text, options)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sent: list[tuple[str, Any, dict[str, Any]]] = []
        self.edits: list[dict[str, Any]] = []
        self.refuse_posts = False
        self.refused = 0
        seen = self

        async def defer(self: Any, *, ephemeral: bool = False, thinking: bool = False) -> None:
            self._response_type = discord.InteractionResponseType.deferred_channel_message
            seen.sent.append(("wait", None, {"ephemeral": ephemeral}))

        async def reply(self: Any, content: Any = None, **options: Any) -> None:
            self._response_type = discord.InteractionResponseType.channel_message
            seen.sent.append(("reply", content, options))

        async def form(self: Any, modal: Any) -> None:
            self._response_type = discord.InteractionResponseType.modal
            seen.sent.append(("form", modal, {}))

        async def later(self: Any, content: Any = None, **options: Any) -> Any:
            seen.sent.append(("later", content, options))
            return SimpleNamespace(id=1)

        async def edit(self: Any, **options: Any) -> None:
            seen.sent.append(("note", options.pop("content", None), options))

        async def post(self: Any, content: Any = None, **options: Any) -> Any:
            if seen.refuse_posts:
                seen.refused += 1
                raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")  # type: ignore[arg-type]
            seen.sent.append((f"post in {self.id}", content, options))

            async def change(**changes: Any) -> None:
                seen.edits.append(changes)

            return SimpleNamespace(id=500 + len(seen.sent), jump_url="https://discord.com/here", content=content, edit=change)

        monkeypatch.setattr(discord.InteractionResponse, "defer", defer)
        monkeypatch.setattr(discord.InteractionResponse, "send_message", reply)
        monkeypatch.setattr(discord.InteractionResponse, "send_modal", form)
        monkeypatch.setattr(discord.Webhook, "send", later)
        monkeypatch.setattr(discord.Interaction, "edit_original_response", edit)
        monkeypatch.setattr(discord.TextChannel, "send", post)

    def what(self) -> list[str]:
        return [what for what, _, _ in self.sent]


# ---------------------------------------------------------------------------
# Which answers move
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_command_is_sorted_on_purpose(bot: DebateBot) -> None:
    found = [c for c in bot.tree.walk_commands() if isinstance(c, app_commands.Command)]
    names = {command.qualified_name for command in found}
    staff = {command.qualified_name for command in found if is_staff_command(command)}
    listed = (
        command_replies.STAFF_COMMANDS | command_replies.PRIVATE_COMMANDS | command_replies.LIVE_COMMANDS
        | command_replies.DEBATE_COMMANDS | command_replies.OWN_CHANNELS.keys()
    )
    assert listed <= names, "a command in these lists does not exist"
    assert not staff & command_replies.PRIVATE_COMMANDS
    assert names - staff - command_replies.PRIVATE_COMMANDS == PUBLIC
    assert {"mod warn", "news run", "automate", "fetch", "invites who", "judge ballot", "tournament announce"} <= staff


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "channel", "moves"), [
    ("ping", GENERAL, True),
    ("ping", VOICE, True),
    ("ping", OPEN_THREAD, True),
    ("ping", HOME, False),
    ("ping", STAFF, False),  # what is said there must not turn up in public
    ("ping", SECRET_THREAD, False),
    ("help", GENERAL, False),  # private anyway
    ("mod warn", GENERAL, False),  # staff
    ("judge panel", GENERAL, False),
    ("timer start", GENERAL, True),
    ("timer start", VOICE, False),
    ("timer start", OPEN_THREAD, False),
    ("timer start", SIGNUP, False),
    ("debate create", SIGNUP, False),
    ("debate create", BOARD, True),  # members only read there
    ("debate create", VOICE, True),
    ("ping", SIGNUP, True),
    ("changemymind", MIND, False),
    ("changemymind", GENERAL, True),
    ("poll quick", POLLS, False),
    ("poll quick", MIND, True),
])
async def test_which_answers_move(bot: DebateBot, name: str, channel: int, moves: bool) -> None:
    home = answer_channel(_interaction(bot, name, channel), bot.config)
    assert (home is not None and home.id == HOME) is moves


@pytest.mark.asyncio
async def test_answers_stay_when_bot_commands_is_no_use(bot: DebateBot) -> None:
    guild = bot.get_guild(GUILD)
    assert guild is not None
    home = guild.get_channel(HOME)

    def hide_from(target: int, permission: int) -> None:
        home._overwrites = [discord.abc._Overwrites({"id": target, "type": 1, "allow": 0, "deny": permission})]  # type: ignore[union-attr,typeddict-item]

    hide_from(SAM, VIEW)
    assert answer_channel(_interaction(bot, "ping"), bot.config) is None  # a link Sam could not open
    assert answer_channel(_interaction(bot, "ping", user=BOO), bot.config) is not None
    hide_from(BOT, SEND)
    assert answer_channel(_interaction(bot, "ping", user=BOO), bot.config) is None


# ---------------------------------------------------------------------------
# What the member and the channel see
# ---------------------------------------------------------------------------


async def _typed(bot: DebateBot, name: str = "ping", channel: int = GENERAL) -> discord.Interaction:
    interaction = _interaction(bot, name, channel)
    assert await bot.tree.interaction_check(interaction)
    return interaction


@pytest.mark.asyncio
async def test_a_public_answer(bot: DebateBot, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = Discord(monkeypatch)
    interaction = await _typed(bot)
    assert interaction.channel_id == HOME and used_in(interaction) == GENERAL
    await interaction.response.send_message("Pong!", ephemeral=False)

    assert sent.what() == ["wait", f"post in {HOME}", "note"]
    assert sent.sent[0][2] == {"ephemeral": True}
    _, text, options = sent.sent[1]
    assert text == f"<@{SAM}> used </ping:77>\nPong!"
    pings = options["allowed_mentions"]
    assert pings.users is True and pings.roles is False and pings.everyone is False
    _, note, extra = sent.sent[2]
    assert note == f"Your </ping:77> answer was posted in <#{HOME}>."
    assert [(b.label, b.url) for b in extra["view"].children] == [("Click here to see it", "https://discord.com/here")]
    assert (await interaction.original_response()).id == 502  # what polls and lobbies remember

    await interaction.edit_original_response(content="Pong again!")
    assert sent.edits == [{"content": f"<@{SAM}> used </ping:77>\nPong again!"}]


@pytest.mark.asyncio
async def test_a_private_answer_stays(bot: DebateBot, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = Discord(monkeypatch)
    interaction = await _typed(bot)
    await interaction.response.send_message("Only for you", ephemeral=True)
    assert sent.sent == [("reply", "Only for you", {"ephemeral": True})]


@pytest.mark.asyncio
async def test_answers_after_a_wait(bot: DebateBot, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = Discord(monkeypatch)
    interaction = await _typed(bot, "rank")
    await interaction.response.defer()
    assert interaction.response.is_done()
    nobody = discord.AllowedMentions.none()
    message = await interaction.followup.send("One", allowed_mentions=nobody, wait=True)
    await interaction.followup.send("Two")
    await interaction.followup.send("A secret", ephemeral=True)

    assert sent.what() == ["wait", f"post in {HOME}", "note", f"post in {HOME}", "later"]
    assert message.content == f"<@{SAM}> used </rank:77>\nOne"
    pings = sent.sent[1][2]["allowed_mentions"]
    assert [user.id for user in pings.users] == [SAM] and pings.everyone is False and pings.roles is False
    assert sent.sent[3][1] == "Two"  # the ping and the note come once
    assert sent.sent[4] == ("later", "A secret", {"ephemeral": True, "wait": True})


@pytest.mark.asyncio
async def test_a_private_wait_makes_the_first_answer_private(bot: DebateBot, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = Discord(monkeypatch)
    interaction = await _typed(bot)
    await interaction.response.defer(ephemeral=True)
    await interaction.followup.send("Nothing found")
    await interaction.followup.send("Everyone should know")

    assert sent.what() == ["wait", "later", f"post in {HOME}", "later"]
    assert sent.sent[1][2]["ephemeral"] is True
    # The private answer is still there, so the note must not replace it.
    assert sent.sent[3][1].startswith("Your </ping:77> answer was posted")


@pytest.mark.asyncio
async def test_an_answer_too_long_for_the_heading(bot: DebateBot, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = Discord(monkeypatch)
    interaction = await _typed(bot)
    await interaction.response.send_message("x" * 1990)
    texts = [text for what, text, _ in sent.sent if what.startswith("post")]
    assert texts == [f"<@{SAM}> used </ping:77>", "x" * 1990]


@pytest.mark.asyncio
async def test_a_picture_that_cannot_be_posted_still_reaches_the_member(
    bot: DebateBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = Discord(monkeypatch)
    sent.refuse_posts = True
    interaction = await _typed(bot, "rank")
    await interaction.response.defer()
    picture = discord.File(io.BytesIO(b"the picture"), "rank.png", description="Rank")
    picture.fp.read()  # sending it has read it to the end
    await interaction.followup.send(file=picture, wait=True)

    assert sent.what() == ["wait", "later"]
    options = sent.sent[1][2]
    assert options["ephemeral"] is True
    assert options["file"].fp.read() == b"the picture" and options["file"].description == "Rank"

    await interaction.followup.send("And one more thing")
    assert sent.what() == ["wait", "later", "later"] and sent.sent[2][2]["ephemeral"] is True
    assert sent.refused == 1        # the channel is not tried again for the same command


@pytest.mark.asyncio
async def test_a_form_answers_in_the_same_place(bot: DebateBot, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = Discord(monkeypatch)
    interaction = await _typed(bot, "debate create")

    class Form(discord.ui.Modal, title="A form"):
        async def on_submit(self, submitted: discord.Interaction) -> None:
            await submitted.response.send_message("From the form")

    form = Form()
    await interaction.response.send_modal(form)
    submitted = _interaction(bot, "ignored", kind=5)
    await form.on_submit(submitted)

    assert sent.what() == ["form", "wait", f"post in {HOME}", "note"]
    assert sent.sent[2][1] == f"<@{SAM}> used </debate create:77>\nFrom the form"
    assert used_in(submitted) == GENERAL


@pytest.mark.asyncio
async def test_autocomplete_and_mistakes_never_stop_a_command(bot: DebateBot, monkeypatch: pytest.MonkeyPatch) -> None:
    autocomplete = _interaction(bot, "ping", kind=4)
    assert await bot.tree.interaction_check(autocomplete)
    assert type(autocomplete) is discord.Interaction

    def broken(*_: Any) -> None:
        raise RuntimeError("a mistake")

    monkeypatch.setattr(command_replies, "answer_channel", broken)
    interaction = _interaction(bot, "ping")
    assert await bot.tree.interaction_check(interaction)
    assert type(interaction) is discord.Interaction


def test_pings_a_command_asked_for_are_kept() -> None:
    asker = discord.Object(SAM)
    role = discord.Object(9)
    asked = command_replies._and_asker(discord.AllowedMentions(roles=[role], users=[discord.Object(BOO)]), asker)  # type: ignore[arg-type]
    assert asked.roles == [role] and [user.id for user in asked.users] == [BOO, SAM] and asked.everyone is False  # type: ignore[union-attr]
    assert command_replies._and_asker(discord.AllowedMentions(everyone=True), asker).users is True  # type: ignore[arg-type]
    assert command_replies._and_asker(discord.AllowedMentions(everyone=True), asker).everyone is True  # type: ignore[arg-type]
