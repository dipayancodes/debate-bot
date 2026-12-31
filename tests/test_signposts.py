"""People who ask in a chat are shown the channel they are looking for."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

from cogs.ai_moderation import AIModerationCog
from cogs.signposts import SignpostsCog
from config import Config
from database import Database
from utils.groq_moderator import GroqModerator
from utils.signposts import Wanted, asked_for

# --------------------------------------------------------------------------
# What is somebody looking for?
# --------------------------------------------------------------------------

REPORT = """
report
reports
report pls
Report!
how do i report someone
how to report
how do I report a member?
where do i report
where can i report this guy
i want to report someone
i wanna report a user
I need to report @Rahul
<@123456789012345678> i will report you
report him
report this guy
report <@123456789012345678>
pls report this user
can someone report him
can i report a mod
who do i report to
whom should I report this to
is there a report channel
where is the report channel?
how do i file a report
i'd like to file a report against a member
how can i make a report
i want to make a report about a member
someone is harassing me
this guy is harassing me in dms
that user keeps spamming
someone keeps dming me ads, how do i report
im gonna report you
we should report him
mods report this guy
can you report him for me
he should be reported
how does the report system work
somebody is threatening me
i have to report an incident
i want to complain about a mod
repot him
reporting this guy
bro where to report that guy
how 2 report
is there any way to report somebody
guys how can i report a person here
i am going to report this member
can i get this user reported
need to report someone asap
where should i go to report a user
i got scammed by a member, where do i report
report this person pls
sir report him
who handles reports
where do reports go
i want to report harassment
i'd like to report abuse
he keeps sending me creepy dms
she is insulting me
a member is sending me invites, how to report
yo report this dude
Can we report members here?
is it possible to report someone
how to report to mods
want to report
i have a report to make
how do u guys take reports
""".strip().splitlines()

HELP = """
i need a mod
i need help with the server
can someone help me with the server?
need help in this server
any mods here?
any mod online?
mods
mods pls
mod help
admins help me
@everyone any admin?
can a mod help me
where are the mods
how do i contact the staff
how can i talk to an admin
who is the owner?
i can't see the channels
i cant talk in vc
I can't send messages in general
why can't i speak in the stage
my role is missing
i lost my role
my rank didn't update
the bot is not working
bot isnt responding
why was i muted
why am i muted?
why did i get a warning
unmute me
how do i make a ticket
i want to create a ticket
where is the help desk
where do i open a ticket
i need help from the staff
server related help
I have a problem with my roles
having trouble with verification
can an admin change my nickname
technical issue with voice chat, need help with the bot
i need support from the staff
i can't access the debate channels
how do i get verified
can u help me with this server
i need some help regarding the server
hey can any mod help me out
is there any moderator available
admin please help
sir mods please help me
i need to talk with a moderator
how to contact admin
how do i reach the mods
who do i ask for help here
hand raise is not working
i cant hear anyone in vc
i am not able to join the voice channel
not able to speak in vc
cannot see any channels
i dont see the debate channels
why cant i type here
i cant type in this channel
my roles got removed
my verification is stuck
verification is not working
i didnt get the role
havent received my role yet
how do i get my role back
bot not working
the bot is down
command not working
this command doesnt work
i got muted for no reason
i was muted by mistake
i got a warning for nothing
how do i appeal
who can i contact about a problem
need assistance from staff
i have an issue in this server
create a ticket for me
how to open ticket
ticket pls
where to get help
where can i get help
""".strip().splitlines()

GUIDE = """
hi im new here
hello everyone I'm new here
I am new
im new to this server
just joined
just joined the server
hey guys new here, what do i do
how does this server work
how does this server work?
how do i use this server
how to use the server
what is this server about
what's this server for?
what do you guys do here
what can i do here?
where do i start
where do i start?
idk what to do here
i don't know how to use this server
server guide
where is the server guide?
is there a guide?
what are the rules
what are the rules here?
where can i find the rules
how do i join a debate
how do i start a debate?
how can i debate here
how to join tournament
how do i get roles
how to get a role
how do i change my color role
how do i rank up
how does ranking work
how do ranks work here?
which channel is for debates
what channel should i use for memes
where can i debate?
where do i introduce myself
how do i use the bot
what are the bot commands?
first time here
how do i host a debate here
newbie here
i am new to debating
how do i become a judge
how to create a voice room
where is the roles channel
whats this server
how do i challenge someone
im confused about this server
guys someone plz tell me how this server works
what's the process of joining a debate
how can one take part in tournaments
I'm a newbie, what should I do
sir i am new
can anyone guide me about this server
what to do in this server
what should i do in this server
how to go in vc
how to speak in stage
how can I speak on stage
how to get permission to speak on stage
where is rules channel
what are the roles for
what is the use of this server
what is this channel for
is this a debate server
what kind of server is this
can someone explain this server to me
explain how this server works
tell me about this server
how does it work here
i joined just now
i've just joined
just came here
new member
newcomer here
i'm new, can someone explain how debates work here
how do the debates work here
how do u join vc
can i join the debate
where do debates happen
how do i get debater role
what do the ranks mean
how many messages for next rank
how to see my rank
how do i check my level
how to find a debate partner
i want to debate, where do i go
is there a tutorial
any instructions for new people
show me the rules
rules?
where rules
i am new and dont know anything
i don't understand this server
""".strip().splitlines()

# The same words in a debate, in small talk, or about something else.
SOMETHING_ELSE = """
the UN report says climate change is accelerating
according to a report by Amnesty, thousands were displaced
the IPCC reports are alarming
BBC reporting on this was biased
have you read the Mueller report?
news reports say otherwise
it was reported that three people died
reports suggest the economy is shrinking
which report are you talking about?
where did you read that report
how did the report conclude that
the report is wrong
a new report shows inflation is down
i read a report on poverty
she is a reporter
I would report it to the police
would you report your friend for stealing?
if your friend commits a crime, should you report him to the police?
should doctors report patients to the authorities
you should report that to the police
people don't report crimes because they fear stigma
rape is underreported
crime reporting is unreliable
book report due tomorrow
foreign aid helps poor countries
god help us
can someone help me understand utilitarianism
help me with my essay
can anyone help me with ielts speaking
i need help with my homework
that doesn't help your argument
thanks for the help
help me refute this
i need a moderator for this debate
we need a moderator for the debate tonight
the moderator of the debate was biased
the staff at my school are rude
the government has no support
i support the owner of the shop
the owner of the company should pay
the admin of trump is terrible
the trump administration
new evidence came out
that's a new argument
this is new to me
i'm new to philosophy but i think kant is wrong
new here as in newly built?
how does democracy work
how does the stock market work
how does this work in practice
how do governments work
how do i respond to this argument
how do you define freedom
what is this argument even
what are the rules of parliamentary debate
what are the rules of war
where did you get that from
where do i even begin with this argument
where can i find evidence for that
what do people do when they lose faith
how do people get rich
how do i get a job
how do i change my mind on this
how to start a business
how to make a bomb was the topic of the book
where is the logic
where is god
which channel did the BBC show air on
the channel tunnel is long
he joined the army
i just joined a gym
just joined the call
i joined yesterday
what's the point of life
what is the purpose of government
what's the topic today
any thoughts?
any idea why?
is there any evidence
is there a god
can you guide me on this topic
moral guide
is there any proof of that
who is the owner of twitter
who is the president
i cant see your point
i can't speak for everyone
i cant hear you
i can't find the source
we can't accept that role of the state
the role of women is changing
my point still stands
why am i wrong
why was he banned from twitter
why are we removing statues
the bot is funny
bots are ruining twitter
this place is nice
i love this server
great server guys
welcome to the server
good morning everyone
how are you
what do you do
what do you do for work
what are you doing here
which role did he play in the war
the role of religion in politics
ranked choice voting is better
how do countries rank up in gdp
tickets to the concert were expensive
i got a parking ticket
split ticket voting
the biden harris ticket
free speech should have limits
abuse of power
he is threatening ukraine
russia is threatening us
israel is harassing palestinians
the police are abusing people
someone stole my wallet
stage fright is real
i won the debate
debates here are fun
let's debate
wanna debate?
who wants to debate
how was the debate
mods are asleep post memes
the mods here are great
good moderators are rare
discord is down
reddit mods lol
support for ukraine is falling
do you support abortion
what's your stance on abortion
i am a new father
new year new me
happy new year
how do you become a lawyer
how to become president
how to get verified on twitter
i have an issue with your logic
the problem with this argument
trouble with socialism is you run out of money
tournament of champions
who won the tournament
where are the arguments
where is your evidence
what does the bible say here
what do you mean here
what is happening here
how does that work
how does it work
send link
guide dogs are cute
the judge ruled against him
the judges were biased
how do judges get appointed
how do i write a good opening speech
how do i improve my debating
how do i get better at debating
can you explain the rules of evidence
""".strip().splitlines()

# Words of the server that a debate uses for something else, and other people's
# microphones, voices and bans.
SAME_WORDS_OTHER_MEANING = """
the mic is broken again lol
my mic is broken
mic not working
my mic is not working
fix your mic
your mic is so bad
discord is broken
discord not loading for me
discord is lagging
my voice is gone
i lost my voice
my voice is broken today
your points are wrong
those points are wrong
both points are wrong
all your points are missing something
your points dont work
the points still dont work
your points are not showing anything
no points lost
you lost points there
you are missing the points
points are missing here
the judge is wrong
the judges are wrong
the judge got it wrong
the rules are broken
the rules are wrong
rules are missing
he broke the rules
the vote is wrong
the poll is wrong
that poll is broken
the ranking is wrong
those rankings are wrong
the levels are wrong
level up
the category is wrong
wrong category
wrong channel
wrong channel sorry
sorry wrong channel
wrong server lol
wrong thread
oops wrong chat
wrong vc
the voice is missing
voices are missing in this debate
what is the issue
what's wrong
the problem is not the server
the issue is the rank
he has a permission issue
no permission needed
permission is not needed
you dont have permission
they dont have permission
i dont have permission from my mom
rank and file
the threads are gone
the thread is dead
this channel is dead
the server is dead
server is dead
this server is dead lol
this vc is dead
vc is dead
general is dead
the chat is dead
bot is dead lol
bots are not people
bots dont have feelings
the bot is wrong
that bot is wrong
the bot got it wrong
bots are the problem
the menu is wrong
no roles for women
gender roles are broken
gender roles are wrong
the roles are not equal
roles are not the problem
role models are missing
i lost
we lost
who lost
i lost the debate
i lost the match
i lost my partner
the match is stuck
my partner is missing
my opponent left
my opponent is missing
my opponent disappeared
where is my opponent
where is the judge
help
help me
help me out here
can you help me
can someone help me understand
help me with my argument
help me prepare for a debate
someone help him lol
that's not helping
i need help with homework
i need help with my essay
i need help with math
i need help in life
i need help with my argument about guns
need help finding sources
can anyone help me find a source
i need a new mic
can i ask something
can i ask a question
i have a question
i have a question for you
any questions
new here in this topic
i am new to politics
i'm new to philosophy
new topic
new round
start
let's start
how do i start my speech
how do we begin the speech
how did you get that
what are the rules for this debate
those rules are unfair
the rules of logic
what is the topic today
who is the judge
is there a debate today
any debate tonight
where are you from
how do i win this argument
how does the government work
how does capitalism work
how does this work
his report is missing
report card
reports are wrong
that report is broken
i reported it
i already reported it
did you report it
i reported him already
he got reported
he was banned from twitter
i got banned from reddit
i was banned on twitter
i got kicked out of class
i was warned by my mom
i got a warning from my boss
unban him
free my boy unban him
mute him
someone mute him please
mute yourself
unmute yourself
you are muted
youre muted
you are on mute
ur muted bro
can you unmute
please unmute
unmute please
are you muted
why are you muted
why is he muted
why was he banned
your points are weak
my points are stronger than yours
my points still stand
my points are not wrong
so my points are wrong?
my point is not wrong
you never address my points
you didnt address any of my points
none of my points were addressed
i lost my point
i lost my train of thought
i have three points
can i make a point
can i make two points here
let me make my points first
my name is alex
my name is not important
my message is clear
my message is simple
the message is not getting through
my level of english is not good
my english level is b1
my level is not that high
i am on another level
that is next level
at a national level
at some level you are right
sea levels are rising and we cant stop it
the issue is not the issue here
no issue
no problem
what is your problem
whats the problem with that
i have an issue with that argument
i have a problem with your first point
the problem with the un is that it has no power
there is an error in your logic
you made an error
thats an error on your part
can you verify that
verify your claims
verify your sources
is that verified
that has been verified by scientists
is that a verified account
unverified claims
can anyone verify this
how do we verify that this is true
fox is not a news channel
which channel did you see that on
what channel was it on
the channel is owned by murdoch
the english channel is cold
the suez channel is stuck
his youtube channel got banned
i have a youtube channel
subscribe to my channel
check my channel
my channel is not monetized
i cant find my ticket for the concert
i got a speeding ticket
my ticket was expensive
i bought tickets for the game
the ticket price is too high
plane tickets are expensive now
trump is on the ticket
who is on the ticket
i play this role in a movie
my role as a father is important
what is the role of the state
what role does religion play
whats the role of the un
the role of women has changed
the roles have reversed
his role is not clear
my role is to ask questions
i cant find a role for religion in politics
rank these arguments
how would you rank these presidents
i rank him second
my rank in the army was sergeant
command economy
the ten commands
at your command
who gave the command
you cant command respect
you sound like a bot
you are a bot
are you a bot
is this a bot
is this guy a bot
that guy is a bot
im not a bot
i am not a bot lol
i think he is a bot
twitter is full of bots
russian bots are everywhere
i am talking to a bot
stop talking like a bot
we have permission from the government
you need permission to build here
i dont need your permission
i never gave permission
who gave you permission
did he get permission
hands down the best
hands up dont shoot
on the other hand i cant see why
i cant find any source for that
i cant see how that helps
i cant hear anything
i cant talk right now
i cant speak now im at work
i cant join tonight
i cant join the debate tonight
i cant come on stage today
i cant open that link
i cant open the article its paywalled
i cant access that site from my country
the link does not work
that link is broken
your link is not working
the site is down
communism does not work
sanctions dont work
prisons do not work
the war on drugs is not working
this argument does not work
that analogy is broken
the system isnt working for poor people
democracy is broken
the constitution is stuck in the past
i am stuck at home
i got banned from tiktok lol
i was banned from my school library
i was kicked out of the group
i got a warning at work
he got a warning from the teacher
guns should be banned
abortion is banned in texas
books were removed from libraries
they removed the statue
they removed his post on facebook
my post got removed on reddit
who removed the statue
warning graphic content
trigger warning
spoiler warning
mute button exists for a reason
i will mute you
i muted him
block and mute
mods are asleep
the mods are great here
i love the mods
good mods
shoutout to the mods
thanks to the admins
the owner of the company resigned
twitter staff were fired
the staff at my hospital are on strike
hospital staff need better pay
we need more staff in hospitals
teachers and support staff deserve more
the admin of trump
trumps admin is a mess
biden admin failed
the team lost
we need help from the government
ukraine needs help from the us
refugees need help
poor people need help
foreign aid does not help
that helps a lot
this really helped me
can you help him with his argument
i need help understanding utilitarianism
i need some help here with the argument
support for the war is falling
i support the death penalty
who supports this
you have my support
new laws are needed
im new to this topic
i am new to this subject
its a new start
where do we start
where should we start with this topic
where do i even start with this
how do we start a revolution
how do i change my mind
how can i change my view on this
how to join the eu
how can ukraine join nato
how do countries join the eu
how do people become judges
how do judges get chosen in the us
how do you become a judge
how do i become a lawyer
how do i become a better debater
how can i become a better debater
how do debates work in parliament
how does the voting work in the us
how does the electoral college work
what are the rules of engagement
what are the rules in islam about this
what is this debate about
what are we debating
what are we talking about
what is going on here
what happened here
what happened in this chat
what are you guys doing
what are you guys talking about
who made this rule
rules are rules
i dont understand the rules of cricket
i dont understand your point
i dont understand this argument
i dont get it
i have no idea what you mean
im so confused by your logic
im lost
im confused
i am confused about your position
""".strip().splitlines()


@pytest.mark.parametrize("wanted,text", [
    *((Wanted.REPORT, text) for text in REPORT),
    *((Wanted.HELP, text) for text in HELP),
    *((Wanted.GUIDE, text) for text in GUIDE),
])
def test_a_question_about_the_server_is_understood(wanted: Wanted, text: str) -> None:
    found = asked_for(text)
    assert found is not None and found.sure and found.wanted is wanted, (text, found)


@pytest.mark.parametrize("text", [*SOMETHING_ELSE, *SAME_WORDS_OTHER_MEANING])
def test_a_debate_is_not_interrupted(text: str) -> None:
    found = asked_for(text)
    assert found is None or not found.sure, (text, found)


def test_quoting_somebody_is_not_asking() -> None:
    assert asked_for("> how do i report someone\nlol") is None
    assert asked_for('he said "how does this server work" and left') is None


def test_a_long_argument_is_never_a_question_about_the_server() -> None:
    assert asked_for("I want to report him because " + "he broke every rule of the game " * 12) is None


# --------------------------------------------------------------------------
# Who gets an answer, and where
# --------------------------------------------------------------------------

GUILD, MEMBER = 1, 505
GENERAL, REPORTS, TICKETS, SERVER_GUIDE, STAFF, VOICE = 10, 11, 12, 13, 14, 15


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "signposts.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


class Server:
    def __init__(self, db: Database, **config: object) -> None:
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id = GUILD
        self.channels: dict[int, MagicMock] = {}
        self.guild.get_channel.side_effect = self.channels.get
        for number, name, kind, category in (
            (GENERAL, "general", discord.TextChannel, "Community"), (REPORTS, "report-a-user", discord.TextChannel, "Support"),
            (TICKETS, "create-ticket", discord.TextChannel, "Support"), (SERVER_GUIDE, "server-guide", discord.TextChannel, "Information"),
            (STAFF, "team-talk", discord.TextChannel, "Staffs"), (VOICE, "Debate Room", discord.VoiceChannel, "Voice"),
        ):
            channel = MagicMock(spec=kind)
            channel.id, channel.name, channel.guild, channel.mention = number, name, self.guild, f"<#{number}>"
            channel.category = SimpleNamespace(id=number * 100, name=category)
            channel.permissions_for = MagicMock(return_value=discord.Permissions(send_messages=True))
            self.channels[number] = channel

        self.bot = MagicMock()
        self.bot.db = db
        self.bot.config = Config(
            token="dummy", server_guide_channel_id=SERVER_GUIDE,
            channel_ids={"report-a-user": REPORTS, "create-ticket": TICKETS, "server-guide": SERVER_GUIDE},
            **config,  # type: ignore[arg-type]
        )
        self.model = MagicMock(spec=GroqModerator)
        self.model.what_is_wanted = AsyncMock(return_value="none")
        moderation = AIModerationCog(self.bot, groq=self.model)
        self.bot.get_cog.side_effect = {"AIModerationCog": moderation}.get
        self.cog = SignpostsCog(self.bot)

    def member(self, number: int = MEMBER, *, days: float = 90, permissions: discord.Permissions | None = None) -> MagicMock:
        member = MagicMock(spec=discord.Member)
        member.id, member.bot, member.mention = number, False, f"<@{number}>"
        member.guild_permissions = permissions or discord.Permissions.none()
        member.joined_at = discord.utils.utcnow() - timedelta(days=days)
        return member

    async def say(self, text: str, *, channel: int = GENERAL, by: MagicMock | None = None, **more: object) -> str | None:
        """Write a message; the text of the bot's reply, if there is one."""
        message = MagicMock(spec=discord.Message)
        message.content, message.guild, message.channel = text, self.guild, self.channels[channel]
        message.author, message.type = by or self.member(), discord.MessageType.default
        message.reply = AsyncMock()
        for name, value in more.items():
            setattr(message, name, value)
        await self.cog.on_message(message)
        self.last = message.reply.await_args
        return self.last.args[0] if self.last else None


@pytest.mark.asyncio
@pytest.mark.parametrize("text,channel", [
    ("how do i report someone", REPORTS), ("i need help with the server", TICKETS), ("how does this server work", SERVER_GUIDE),
])
async def test_the_person_is_pinged_with_the_right_channel(db: Database, text: str, channel: int) -> None:
    server = Server(db)
    asker = server.member()
    answer = await server.say(text, by=asker)
    assert answer is not None and f"<#{channel}>" in answer
    assert len(answer) < 130
    assert server.last.kwargs["mention_author"] is True
    pings = server.last.kwargs["allowed_mentions"]
    assert pings.replied_user is True and pings.users == [asker] and not pings.roles and not pings.everyone


@pytest.mark.asyncio
async def test_the_chat_of_a_voice_channel_counts_too(db: Database) -> None:
    assert await Server(db).say("how do i report someone", channel=VOICE)


@pytest.mark.asyncio
async def test_the_same_pointer_is_not_repeated(db: Database) -> None:
    server = Server(db)
    asker = server.member()
    assert await server.say("how do i report someone", by=asker)
    assert await server.say("guys how to report", by=asker) is None
    assert await server.say("i need help with the server", by=asker)            # another question
    assert await server.say("how do i report someone", by=server.member(506))    # another person


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", [STAFF, REPORTS, TICKETS, SERVER_GUIDE])
async def test_no_pointer_where_it_makes_no_sense(db: Database, channel: int) -> None:
    assert await Server(db).say("how do i report someone", channel=channel) is None


@pytest.mark.asyncio
async def test_a_ticket_is_left_alone(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(db)
    monkeypatch.setattr(db, "get_ticket_channel_ids", AsyncMock(return_value={GENERAL}))
    assert await server.say("i need help with the server") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("permissions", [
    discord.Permissions(administrator=True), discord.Permissions(manage_messages=True), discord.Permissions(moderate_members=True),
])
async def test_the_team_gets_no_pointers(db: Database, permissions: discord.Permissions) -> None:
    server = Server(db)
    assert await server.say("how do i report someone", by=server.member(permissions=permissions)) is None


@pytest.mark.asyncio
async def test_bots_and_joining_notices_get_none(db: Database) -> None:
    server = Server(db)
    robot = server.member()
    robot.bot = True
    assert await server.say("how do i report someone", by=robot) is None
    assert await server.say("im new here", type=discord.MessageType.new_member) is None


@pytest.mark.asyncio
async def test_unclear_messages_go_to_the_ai_and_only_a_few_an_hour(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cogs.signposts.AI_QUESTIONS_AN_HOUR", 2)
    server = Server(db)
    unclear = "bro reporting is so useless lol"
    found = asked_for(unclear)
    assert found is not None and not found.sure
    assert await server.say(unclear) is None
    server.model.what_is_wanted.return_value = "report"
    assert f"<#{REPORTS}>" in (await server.say(unclear) or "")
    assert await server.say(unclear, by=server.member(507)) is None
    assert server.model.what_is_wanted.await_count == 2


@pytest.mark.asyncio
async def test_somebody_new_is_shown_the_guide_once(db: Database) -> None:
    server = Server(db)
    newcomer = server.member(days=0.1)
    answer = await server.say("hello everyone", by=newcomer)
    assert answer == f"Welcome! You can learn how to use the server in <#{SERVER_GUIDE}>."
    assert await server.say("what is the topic today", by=newcomer) is None
    assert await server.say("hello everyone", by=server.member(508)) is None     # here for months


@pytest.mark.asyncio
async def test_somebody_new_with_a_question_gets_the_answer_first(db: Database) -> None:
    server = Server(db)
    newcomer = server.member(days=0.1)
    assert f"<#{REPORTS}>" in (await server.say("how do i report someone", by=newcomer) or "")
    assert (await server.say("ok thanks", by=newcomer) or "").startswith("Welcome!")

    other = server.member(509, days=0.1)
    assert f"<#{SERVER_GUIDE}>" in (await server.say("hi im new here", by=other) or "")
    assert await server.say("ok thanks", by=other) is None                      # has seen the guide


@pytest.mark.asyncio
async def test_a_greeting_in_another_language_is_left_to_the_language_rule(db: Database) -> None:
    server = Server(db)
    assert await server.say("bhai kya kar rahe ho", by=server.member(days=0.1)) is None


@pytest.mark.asyncio
async def test_pointers_can_be_switched_off(db: Database) -> None:
    assert await Server(db, signposts_enabled=False).say("how do i report someone") is None


@pytest.mark.asyncio
async def test_a_message_deleted_in_the_meantime_is_no_problem(db: Database) -> None:
    server = Server(db)
    gone = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=400), "Unknown message"))
    await server.say("how do i report someone", reply=gone)
    gone.assert_awaited_once()


@pytest.mark.asyncio
async def test_no_answer_is_tried_where_the_bot_cannot_write(db: Database) -> None:
    server = Server(db)
    server.channels[GENERAL].permissions_for.return_value = discord.Permissions(view_channel=True)
    assert await server.say("how do i report someone") is None
    server.channels[GENERAL].permissions_for.return_value = discord.Permissions(send_messages=True)
    assert await server.say("how do i report someone") is not None
