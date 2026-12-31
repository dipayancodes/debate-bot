"""Where the English-only rule applies, and what the member is told."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

import utils.mod_actions as mod_actions
from cogs.ai_moderation import AIModerationCog, words_written
from config import Config
from database import Database
from utils.groq_moderator import GroqModerator

GUILD, MEMBER, BOT = 1, 505, 777
GENERAL, OTHER, OTHER_2, FORUM, HELP = 10, 11, 12, 13, 14
HUB, ROOMS, DEBATE_VC, STAGE = 20, 21, 22, 23
HINDI = "bhai kya kar rahe ho aaj"


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "language.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod_actions, "_NOTICE_LINGER_LANGUAGE", 0)


class Server:
    """One guild with the channels that matter here."""

    def __init__(self, db: Database, **config: object) -> None:
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id, self.guild.name = GUILD, "Debate"
        self.channels: dict[int, MagicMock] = {}
        self.guild.get_channel.side_effect = self.channels.get
        self.guild.get_channel_or_thread.side_effect = self.channels.get
        self.guild.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone"))

        self.member = MagicMock(spec=discord.Member)
        self.member.id, self.member.bot, self.member.mention = MEMBER, False, f"<@{MEMBER}>"
        self.member.display_name = "Asha"
        self.member.guild_permissions = discord.Permissions.none()
        self.member.guild, self.member.roles, self.member.send = self.guild, [], AsyncMock()
        self.guild.get_member.return_value = self.member

        self.bot = MagicMock()
        self.bot.db, self.bot.user.id = db, BOT
        settings: dict[str, object] = {
            "token": "dummy", "groq_api_key": "gsk_fake",
            "additional_language_channel_ids": (OTHER, OTHER_2), "additional_language_forum_id": FORUM,
            "create_room_hub_channel_id": HUB, "create_room_category_id": ROOMS,
            "text_violation_delete_delay_seconds": 0,
        }
        self.bot.config = Config(**{**settings, **config})  # type: ignore[arg-type]
        self.bot.get_guild.return_value = self.guild

        self.groq = MagicMock(spec=GroqModerator)
        self.groq.is_configured = True
        self.groq.evaluate_language = AsyncMock(
            return_value={"is_english": True, "detected_language": "English", "confidence": 0.9, "reason": ""}
        )
        self.groq.evaluate_text_context = AsyncMock()
        self.groq.evaluate_promotion_intent = AsyncMock()
        self.cog = AIModerationCog(self.bot, groq=self.groq)
        self.bot.groq_moderator.generate_member_explanation = AsyncMock(return_value="written by a model")

        for number, name in ((GENERAL, "general"), (OTHER, "other-languages"), (OTHER_2, "other-languages-2"), (HELP, "english-help")):
            self.add(number, name, discord.TextChannel)
        self.add(FORUM, "languages", discord.ForumChannel)
        self.add(HUB, "Join to Create", discord.VoiceChannel, category=ROOMS)
        self.add(DEBATE_VC, "Debate Room", discord.VoiceChannel, category=30)
        self.add(STAGE, "Main Stage", discord.StageChannel, category=31)

    def add(self, number: int, name: str, kind: type, *, category: int | None = None) -> MagicMock:
        channel = MagicMock(spec=kind)
        channel.id, channel.name, channel.guild, channel.mention = number, name, self.guild, f"<#{number}>"
        channel.category_id = category
        channel.category = SimpleNamespace(id=category, name=f"category {category}") if category else None
        channel.permissions_for = MagicMock(return_value=discord.Permissions.none())
        channel.send = AsyncMock()
        channel.message = MagicMock(delete=AsyncMock())
        channel.fetch_message = AsyncMock(return_value=channel.message)
        self.channels[number] = channel
        return channel

    def message(self, channel: int, text: str, number: int = 900, **more: object) -> MagicMock:
        message = MagicMock(spec=discord.Message)
        message.id, message.content, message.author, message.guild = number, text, self.member, self.guild
        message.channel, message.embeds, message.reference = self.channels[channel], [], None
        message.created_at, message.edited_at = datetime(2026, 12, 31, tzinfo=timezone.utc), None
        message.poll, message.message_snapshots = None, []
        for name, value in more.items():
            setattr(message, name, value)
        return message

    async def work(self) -> None:
        while not self.cog.queue.empty():
            await self.cog._process_job(self.cog.queue.get_nowait())

    async def say(self, channel: int, text: str, number: int = 900, **more: object) -> bool:
        """Write a message; True when the bot removed it."""
        target = self.channels[channel]
        target.message.delete.reset_mock()
        await self.cog.on_message(self.message(channel, text, number, **more))
        await self.work()
        return target.message.delete.await_count > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,removed", [
    (GENERAL, True), (HELP, True), (DEBATE_VC, True), (STAGE, True), (HUB, True),
    (OTHER, False), (OTHER_2, False),
])
async def test_other_languages_are_only_welcome_in_their_own_channels(db: Database, channel: int, removed: bool) -> None:
    server = Server(db)
    assert await server.say(channel, HINDI) is removed
    assert len(await db.get_warnings(GUILD, MEMBER)) == int(removed)


@pytest.mark.asyncio
async def test_a_post_in_the_languages_forum_may_be_in_any_language(db: Database) -> None:
    server = Server(db)
    post = server.add(500, "namaste sab log", discord.Thread)
    post.parent, post.parent_id = server.channels[FORUM], FORUM
    assert await server.say(500, HINDI) is False


@pytest.mark.asyncio
async def test_a_room_from_join_to_create_may_use_any_language(db: Database) -> None:
    server = Server(db)
    server.add(40, "Asha's room", discord.VoiceChannel, category=ROOMS)
    assert await server.say(40, HINDI) is False

    # Somebody dragged a room into another category. It is still their room.
    server.add(41, "Asha's second room", discord.VoiceChannel, category=99)
    await db.save_voice_room(
        owner_id=MEMBER, guild_id=GUILD, channel_id=41, custom_name=None, user_limit=0, locked=False,
        trusted_ids=[], banned_ids=[], muted_ids=[], created_at=1.0,
    )
    assert await server.say(41, HINDI) is False
    server.add(42, "Not a member room", discord.VoiceChannel, category=99)
    assert await server.say(42, HINDI) is True


@pytest.mark.asyncio
async def test_voice_chats_are_only_checked_for_the_language(db: Database) -> None:
    server = Server(db)
    assert await server.say(DEBATE_VC, "join my discord server discord.gg/abcdef") is False
    assert await server.say(DEBATE_VC, "I will find you and hurt you <@99>", 901) is False
    server.groq.evaluate_promotion_intent.assert_not_awaited()
    server.groq.evaluate_text_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_member_is_told_where_other_languages_belong(db: Database) -> None:
    server = Server(db)
    await server.say(GENERAL, HINDI)

    notice = server.channels[GENERAL].send.await_args
    text = notice.args[0]
    assert text.startswith(f"<@{MEMBER}> This server is English only. Your message was in Hindi/Urdu, so it is removed.")
    for place in (OTHER, OTHER_2, FORUM, HUB):
        assert f"<#{place}>" in text
    assert notice.kwargs["allowed_mentions"].users == [server.member]
    letter = server.member.send.await_args.args[0]
    assert "This server is English only." in letter and HINDI in letter
    assert "written by a model" not in letter


@pytest.mark.asyncio
async def test_one_message_is_one_warning(db: Database) -> None:
    """The preview of a link arrives as an edit, which used to warn a second time."""
    server = Server(db)
    text = f"{HINDI} https://example.com/a"
    first = server.message(GENERAL, text)
    await server.cog.on_message(first)
    with_preview = server.message(GENERAL, text, embeds=[discord.Embed(title="A page", description="In English")])
    await server.cog.on_message_edit(first, with_preview)
    changed = server.message(GENERAL, "kya baat hai yaar", edited_at=datetime(2026, 12, 31, 1, tzinfo=timezone.utc))
    await server.cog.on_message_edit(with_preview, changed)
    await server.work()
    assert len(await db.get_warnings(GUILD, MEMBER)) == 1


@pytest.mark.asyncio
async def test_a_link_to_a_foreign_page_is_not_the_members_own_writing(db: Database) -> None:
    server = Server(db)
    before = server.message(GENERAL, "this is a good read https://example.com/hi")
    after = server.message(
        GENERAL, "this is a good read https://example.com/hi",
        embeds=[discord.Embed(title="भारत में बहस", description="यह एक लंबा लेख है जो हिंदी में लिखा गया है")],
    )
    await server.cog.on_message(before)
    await server.cog.on_message_edit(before, after)
    await server.work()
    assert await db.get_warnings(GUILD, MEMBER) == []


@pytest.mark.asyncio
async def test_editing_a_message_into_another_language_is_noticed(db: Database) -> None:
    server = Server(db)
    before = server.message(GENERAL, "I agree with that point")
    after = server.message(GENERAL, HINDI, edited_at=datetime(2026, 12, 31, 1, tzinfo=timezone.utc))
    await server.cog.on_message(before)
    await server.cog.on_message_edit(before, after)
    await server.work()
    assert len(await db.get_warnings(GUILD, MEMBER)) == 1


@pytest.mark.asyncio
async def test_the_title_of_a_forum_post_counts_too(db: Database) -> None:
    server = Server(db)
    server.add(60, "topics", discord.ForumChannel)
    post = server.add(600, "kya bhagwan sach mein hai ya nahi", discord.Thread)
    post.parent, post.parent_id, post.delete = server.channels[60], 60, AsyncMock()
    await server.cog.on_message(server.message(600, "Vote below", number=600))
    await server.work()
    post.delete.assert_awaited_once()       # the whole post goes, not only its text
    assert len(await db.get_warnings(GUILD, MEMBER)) == 1


def test_polls_and_forwarded_messages_are_read(db: Database) -> None:
    server = Server(db)
    poll = discord.Poll("kaun jeetega debate", duration=__import__("datetime").timedelta(hours=1))
    poll.add_answer(text="pehla wala")
    assert words_written(server.message(GENERAL, "", poll=poll)) == "kaun jeetega debate\npehla wala"
    forwarded = [SimpleNamespace(content=HINDI)]
    assert words_written(server.message(GENERAL, "look", message_snapshots=forwarded)) == f"look\n{HINDI}"


@pytest.mark.asyncio
async def test_the_ai_is_asked_only_about_unclear_messages(db: Database) -> None:
    server = Server(db)
    await server.say(GENERAL, "I think the motion is flawed and here is why")
    await server.say(GENERAL, HINDI, 901)
    server.groq.evaluate_language.assert_not_awaited()

    server.groq.evaluate_language.return_value = {
        "is_english": False, "detected_language": "Hindi", "confidence": 0.97, "reason": "",
    }
    assert await server.say(GENERAL, "mera internet slow hai", 902) is True
    server.groq.evaluate_language.assert_awaited_once()
    # The same words again, now with the preview of a link
    before, after = server.message(GENERAL, "mera internet slow hai", 902), server.message(
        GENERAL, "mera internet slow hai", 902, embeds=[discord.Embed(title="A page")]
    )
    await server.cog.on_message_edit(before, after)
    await server.work()
    server.groq.evaluate_language.assert_awaited_once()


@pytest.mark.asyncio
async def test_unclear_messages_stay_when_the_ai_is_switched_off(db: Database) -> None:
    server = Server(db, language_detection_use_ai=False)
    assert await server.say(GENERAL, "mera internet slow hai") is False
    assert await server.say(GENERAL, HINDI, 901) is True
    server.groq.evaluate_language.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    {"is_english": True, "detected_language": "Hindi", "confidence": 0.99, "reason": ""},
    {"is_english": False, "detected_language": "Hindi", "confidence": 0.60, "reason": ""},
])
async def test_an_unsure_ai_removes_nothing(db: Database, answer: dict) -> None:
    server = Server(db)
    server.groq.evaluate_language.return_value = answer
    assert await server.say(GENERAL, "mera internet slow hai") is False


@pytest.mark.asyncio
async def test_the_ai_cannot_put_words_into_the_notice(db: Database) -> None:
    server = Server(db)
    server.groq.evaluate_language.return_value = {
        "is_english": False, "detected_language": "Hindi, join discord.gg/abc @everyone", "confidence": 0.99, "reason": "",
    }
    assert await server.say(GENERAL, "mera internet slow hai") is True
    text = server.channels[GENERAL].send.await_args.args[0]
    assert "discord.gg" not in text and "everyone" not in text and "another language" in text


@pytest.mark.asyncio
async def test_the_word_lists_work_without_an_ai_key(db: Database) -> None:
    server = Server(db)
    server.groq.is_configured = False
    assert await server.say(GENERAL, HINDI) is True
    assert await server.say(GENERAL, "join my discord server discord.gg/abcdef", 901) is False
    server.groq.evaluate_promotion_intent.assert_not_awaited()


@pytest.mark.asyncio
async def test_staff_are_left_alone(db: Database) -> None:
    server = Server(db)
    server.member.guild_permissions = discord.Permissions(manage_messages=True)
    assert await server.say(GENERAL, HINDI) is False


@pytest.mark.asyncio
async def test_the_review_alert_shows_what_was_written(db: Database) -> None:
    """The alert for staff failed every time, because the log did not know the field."""
    from cogs.ai_moderation import ModerationDecision, ModerationJob

    server = Server(db, ai_review_log_channel_id=70)
    review = server.add(70, "ai-review", discord.TextChannel)
    job = ModerationJob(
        kind="message", guild_id=GUILD, channel_id=GENERAL, message_id=900, author_id=MEMBER, author_name="Asha",
        content="maybe come to our place", channel_name="general", event_key="x",
    )
    await server.cog._handle_escalation_only(
        server.guild, server.member, job,
        ModerationDecision(
            action="escalate", severity=55, category="unclear_server_promotion", targeted_user=None,
            reason="Unclear", context_summary="", confidence=0.5, evidence=["900"],
        ),
    )
    embed = review.send.await_args.kwargs["embed"]
    assert "> maybe come to our place" in embed.description
