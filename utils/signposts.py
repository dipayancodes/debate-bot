"""Which channel is somebody looking for? Rules over plain text, no AI.

Three questions keep coming up in public chats and each has a channel of its
own: how to report a person, how to get help from the team, and how the server
works. :func:`asked_for` finds them.

"Report", "help" and "new" are ordinary words in a debate ("the UN report
says", "foreign aid helps"), so a word alone is never enough. A message that
only looks like one of the questions is returned with ``sure=False``; the
caller may then ask a model, and stays silent without one.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

__all__ = ["Signpost", "Wanted", "asked_for"]


class Wanted(Enum):
    """What somebody is looking for."""

    REPORT = "report"
    HELP = "help"
    GUIDE = "guide"


@dataclass(frozen=True, slots=True)
class Signpost:
    wanted: Wanted
    sure: bool


# A question about the server is short. Long messages are arguments.
_LONGEST_QUESTION = 300

_CODE_OR_LINK_RE = re.compile(r"```[\s\S]*?```|`[^`]*`|https?://\S+|www\.\S+|<a?:\w+:\d+>|<t:[^>]+>|</[^>]+>")
_QUOTE_LINE_RE = re.compile(r"^[ \t]*>.*$", re.MULTILINE)
_QUOTED_RE = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”")
_PERSON_RE = re.compile(r"<@!?\d+>|(?<!\w)@(?!everyone|here)\w+")
_ROLE_OR_CHANNEL_RE = re.compile(r"<@&\d+>|<#\d+>|@everyone|@here")


def _plain(text: str) -> str:
    """Lower case, one space between words, no apostrophes, people as "@someone"."""
    text = unicodedata.normalize("NFKC", text or "").replace("’", "'").replace("‘", "'")
    text = _CODE_OR_LINK_RE.sub(" ", text)
    text = _QUOTED_RE.sub(" ", _QUOTE_LINE_RE.sub(" ", text))
    text = _ROLE_OR_CHANNEL_RE.sub(" ", _PERSON_RE.sub(" @someone ", text))
    text = re.sub(r"(?<=\w)'(?=\w)", "", text.casefold())
    text = re.sub(r"([a-z])\1{2,}", r"\1\1", text)
    text = re.sub(r"\b(?:repport|reprot|repot|raport|reoprt)(?=(?:s|ed|ing)?\b)", "report", text)
    return re.sub(r"[^\S\n]+", " ", text).strip()


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{pattern})" for pattern in patterns), re.MULTILINE)


# Building blocks. "Gap" is a few words inside one sentence.
_GAP = r"[^.?!\n]{0,40}?"
_I = r"(?:i|we|u|you|one|someone|somebody|anyone|people|ppl)"
_POLITE = r"(?:pls|please|plz|plss|ok|okay|hey|hi|hello|yo|bro|bruh|guys|sir|so|um|uh|wait|excuse me|mods?|admins?|staff)"
_PERSON = (
    r"(?:@someone|some ?(?:one|body)|any ?(?:one|body)|him|her|them|(?:a|an|the|this|that|these|those|some|another|other|"
    r"my|one|two|multiple|certain)(?: \w+){0,3}? (?:guys?|users?|members?|persons?|people|players?|dude|man|men|girl|boy|"
    r"kid|friend|accounts?|mods?|moderators?|admins?|staff|spammers?|scammers?|trolls?|idiot|creep|weirdo|"
    r"messages?|msgs?|posts?|dms?|abuse|harassment|scams?|spam|threats?|incident|violation|behaviou?r))"
)
_TEAM = r"(?:mods?|moderators?|admins?|staff(?: members?| team)?|owner|server owner|mod ?team|support team)"
_SERVER = r"(?:server|serv|srvr|discord|disc|community|place)"
_THIS_SERVER = rf"(?:this|the|dis|ur|your|our) (?:\w+ )?{_SERVER}"
_HERE = rf"(?:here|(?:in|on|to|of|about|for|with) {_THIS_SERVER}|(?:in|on) (?:this|here))"
_PLACE = (
    r"(?:channels?|vcs?|voice|voice chats?|chats?|stages?|rooms?|general|mic|commands?|server|nickname|nick|"
    r"roles?(?! (?:of|for|in|as) (?!me\b|here\b|this server|the server))|"
    r"bot|forums?|threads?|polls?)"
)
_HAS = (
    r"(?:is|are|was|were|has|have|got|isnt|arent|didnt|doesnt|wasnt|hasnt|havent|dont|wont|not|still|disappeared|vanished)"
)
_THING = r"(?:messages?|msgs?|images?|pictures?|pics?|gifs?|files?|links?|voice notes?|stickers?|emojis?|reactions?)"
_END = r"\s*(?:pls|please|plz|now|bro|guys|sir|mods?|here|anyone|anybody)?\s*[?.!]*\s*$"

# ----------------------------------------------------------------------
# Reporting somebody
# ----------------------------------------------------------------------

_REPORT = _any(
    # "report", "report pls"
    rf"^(?:{_POLITE}[, ]+)*(?:i )?(?:want (?:to )?|need (?:to )?)?reports?(?:ing)?{_END}",
    # "how do i report", "where can i report this", "who do i report to"
    rf"\b(?:how|where|whom|who (?:do|can|should|to)|which channel|what channel)\b{_GAP}\b(?:to|i|we|you|u|one|someone|do|can|should) report(?:ing)?\b(?! (?:cards?|says|said|having|that (?!guy|user|member|person|dude|one\b)))",
    r"\bhow (?:does|do) (?:the )?report(?:s|ing)?(?: system)? work\b",
    # "i want to report someone", "can someone report this guy", "im reporting him"
    r"\b(?:i|we|ill|im|id|lemme|let me|gonna|going to|want to|wanna|need to|have to|gotta|like to|trying to|please|pls|plz|"
    r"(?:can|could|may|should|shall|will) (?:i|we|you|u|someone|somebody|anyone|any ?1))(?: (?:just|also|now|to|really|please|pls))* "
    rf"report(?:ing)? {_PERSON}\b",
    r"\b(?:i|we) (?:want|need|wanna|would like|wish|have|am trying|am going)(?: to)? report\b(?! (?:on|that|the|how|what))",
    r"\b(?:ill|im|i will|i am|im gonna|gonna|going to|we will|well) report(?:ing)? (?:you|u|ya|yall|all of you)\b(?! (?:that|the|what|how))",
    rf"^(?:{_POLITE}[, ]+|im |i am )*reporting {_PERSON}\b",
    r"\b(?:he|she|@someone|(?:this|that) (?:guy|user|member|person|dude)) (?:should|must|needs to|has to|gotta|deserves to) (?:be|get) reported\b",
    # "report him", "report @user"
    rf"^(?:{_POLITE}[, ]+|just |everyone |everybody |go )*report {_PERSON}\b",
    r"\b(?:should|must|gotta|need to|better|lets|go) (?:be )?report(?:ed|ing)? (?:@someone|him|her|this (?:guy|user|member|person|dude)|that (?:guy|user|member|person|dude))\b",
    # "file a report against a member"
    rf"\b(?:how|where|want|wanna|need|like|can i|could i|going|gonna|let me|lemme|ill|im)\b{_GAP}"
    r"\b(?:make|making|file|filing|submit|submitting|open|opening|write|create|creating|lodge|raise|send|put in) (?:a|an|my|the)? ?(?:\w+ )?report\b"
    r"(?! (?:on|about) (?!him|her|them|@someone|a (?:user|member)|this (?:guy|user|member)))",
    r"\breports? (?:channel|section|form|button|ticket|option|command|user|member|panel)\b",
    r"\b(?:channel|place|button|way|somewhere) (?:for|to) report(?:s|ing)?\b",
    r"\breport to (?:make|file|submit|give)\b|\b(?:who|how)\b[^.?!\n]{0,20}\b(?:handles?|takes?|reviews?|checks?|receives?) (?:the |member |user )?reports\b",
    # without the word
    r"\b(?:someone|somebody|@someone|he|she|(?:a|one|some|this|that) (?:guy|user|member|dude|person|kid)) (?:is |was |has been |keeps |keep |kept |just |started |wont stop )+"
    rf"(?:harassing|bullying|threatening|spamming|scamming|stalking|doxxing|doxing|insulting|abusing|dming|sending)(?: (?:me|us|my dms?|in (?:my )?dms?|this (?:chat|channel|server)|the (?:chat|channel|server)|everyone here|(?:other )?members|girls)\b|{_END})",
    r"\b(?:complain|complaint)s? (?:about|against|on) (?:@someone|(?:a|this|that|another|some) (?:guy|user|member|mod|moderator|person|admin))\b",
)

# A report that is a document, or reporting as journalism.
_REPORT_IS_A_PAPER = _any(
    r"\breports? (?:says?|said|states?|stated|shows?|showed|shown|suggests?|suggested|claims?|claimed|indicates?|finds?|found|"
    r"reveals?|revealed|confirms?|confirmed|concludes?|concluded|that|of|on|about|by|from|published|came|is|was|are|were|has|have|had|card)\b",
    r"\b(?:the|da|this|that|these|those|his|her|their|its|your|ur|my|our|a|an|any|every|each|no|recent|latest|new|official|annual|"
    r"news|media|police|crime|medical|lab|book|school|weather|un|us|uk|bbc|cnn|ipcc|amnesty|who|government|\w+s) (?:\w+ ){0,2}?reports?\b",
    r"\breport(?:ed|edly|er|ers|age)\b",
    r"\breporting (?:on|from|that|by|of|for|bias|standards)\b|\b(?:good|bad|biased|fair|news|media|honest|investigative|war|under) ?reporting\b",
)
# "I would report it to the police" is an argument, not a request.
_REPORT_ELSEWHERE = _any(
    r"\breport(?:ing|ed)?\b[^.?!\n]{0,40}\bto (?:the |a |my |your |his |her |their |local )?(?:police|cops?|authorit\w+|fbi|cia|teachers?|"
    r"boss|manager|hr|school|principal|government|embassy|court|judge|un|icc|parents?|doctor|irs|tax|media|press|discord|twitter|youtube|instagram|reddit)\b",
    r"\b(?:would|wouldnt|if)\b[^.?!\n]{0,40}\breport\b",
)

# ----------------------------------------------------------------------
# Help from the team
# ----------------------------------------------------------------------

_TEAM_FOR_A_DEBATE = _any(
    rf"\b{_TEAM} (?:for|of|to (?:judge|moderate|host|run)) (?:the|this|our|my|a|an|that|tonights|todays)? ?(?:\w+ )?(?:debates?|match|rounds?|discussion|panel|event|tournament|stage)\b",
    r"\b(?:moderated?|moderating) (?:a|the|this|our) (?:debate|discussion|round)\b",
)

_HELP = _any(
    # the team
    r"\b(?:need|want|looking for|require|call|ping|contact|reach|reach out to|talk to|speak to|speak with|talk with|message|dm|find|get)"
    rf"(?: to)? (?:a|an|the|any|some|one of the|ur|your)? ?(?:\w+ )?{_TEAM}(?:{_END}|\b{_GAP}(?:\bhelp\b|\burgent\w*\b|\bhere\b|\babout\b|\bfor help\b))",
    rf"\b(?:any|are there|where are|where is|wheres|is there|is any)(?: the| any| a| an)? (?:active |online )?{_TEAM}\b{_GAP}(?:\bhere\b|\bonline\b|\baround\b|\bactive\b|\bavailable\b|\bawake\b|\bthere\b|\bwho can\b|\?|$)",
    rf"\b(?:who are|who is|whos)(?: the| an?)? {_TEAM}(?: {_HERE})?{_END}",
    r"\b(?:contact|reach|talk to|message|call|ask) (?:the )?support\b(?! of)",
    rf"^(?:{_POLITE}[, ]+)*(?:mods?|admins?|staff)(?: (?:pls|please|plz|help|here|come|asap|now))*{_END}",
    r"\b(?:mods?|admins?|moderators?|staff)\b,? (?:(?:pls|please|plz|can|could|u|you|someone|kindly) )*(?:help|assist|fix)\b",
    rf"\b(?:can|could|will) (?:a|an|any|some|one of the)? ?{_TEAM}\b{_GAP}\b(?:help|assist|fix|check|look|unmute|unban|give|change|verify|remove|delete|add|explain|tell)\b",
    # help, with the server
    rf"\bhelp(?: \w+){{0,3}}? (?:with|about|regarding|related to|for|on|in|using) (?:\w+ ){{0,3}}?(?:{_SERVER}|channels?|roles?|vcs?|voice chat|bot|bots|tickets?|verif\w+|ranks?|mute|ban|warning|access|permissions?|nickname|commands?)\b",
    rf"\b{_SERVER}[ -]related (?:help|support|issues?|problems?|questions?)\b",
    rf"\b(?:i|we|need|have|having|got|facing|any|some|a|my)\b{_GAP}\b(?:role|bot|verification|rank|ticket|{_SERVER})(?: related)? (?:help|issues?|problems?)\b",
    rf"\b(?:problems?|issues?|trouble) (?:with|in|using|regarding|about) (?:the |this |my |ur |your )?(?:{_SERVER}|channels?|roles?|vc|voice chat|bot|tickets?|verification|ranks?)\b",
    # something does not work
    r"\b(?:i|we|it|still) (?:still )?(?:cant|cannot|can not|couldnt|am not able to|im not able to|not able to|am unable to|im unable to|unable to)(?: even| really| \w+ly)? "
    rf"(?:(?:see|access|join|enter|talk|speak|type|send|write|chat|open|find|use|change|get|hear|view|text|post|unmute|connect|react|click)\b{_GAP}\b{_PLACE}|"
    rf"(?:send|post|upload|share|attach|put|use)\b{_GAP}\b{_THING})\b",
    rf"\bwhy (?:cant|couldnt) (?:i|we) (?:see|access|join|enter|talk|speak|type|send|write|chat|open|use|change|view|post|unmute)(?: (?:\w+ ){{0,3}}?(?:{_PLACE}|{_THING})\b| {_HERE}|{_END})",
    rf"\bim not able to (?:talk|speak|type|write|chat|post|unmute|see anything|join)(?: {_HERE})?{_END}",
    rf"\b(?:my (?:roles?|rank|xp|verification|ticket|nickname)|the (?:verification|leaderboard)) {_HAS}\b"
    r"[^.?!\n]{0,30}\b(?:gone|missing|work\w*|updat\w+|chang\w+|removed|reset|show\w*|wrong|disappeared|stuck|broken|count\w*|back|added|approved)\b",
    # "my points are wrong" is what people say in a debate
    rf"\bmy (?:level|points|name|warning|mute|messages?) {_HAS}\b[^.?!\n]{{0,30}}\b(?:gone|missing|updat\w+|removed|reset|show\w*|disappeared|stuck|count(?:ed|ing)|added)\b",
    r"\b(?:i )?(?:lost|didnt get|havent got\w*|didnt receive|never got|cant get) my (?:\w+ )?(?:roles?|rank|points|level|verification)\b",
    r"\b(?:the |this |ur |your )?bot(?:s)? (?:is |isnt |is not |not |doesnt |does not |wont |aint )(?:\w+ )?(?:working|responding|broken|down|offline|bugged|glitch\w*|laggy|respond|work|reply)\b",
    r"\bwhy (?:am|was|did|have|is|are|were|do) (?:i|my|we)\b[^.?!\n]{0,40}\b(?:muted|warned|warn|banned|kicked|removed|deleted|timed out|restricted|unverified|mute|warning)\b",
    r"\b(?:unmute|unban|untimeout) me\b|\bhow (?:do|can|to)(?: i)? (?:get|be) (?:unmuted|unbanned|verified)\b(?! (?:on|in|by) (?!here|this))",
    # tickets
    r"\b(?:make|create|open|raise|start|submit)(?: a| an| my| the)?(?: (?:support|help|new|private))? tickets?\b",
    r"\bwhere(?:s| is| are| do i find)?(?: the)? (?:tickets?|help ?desk|support)(?: channel)?\s*[?.!]*\s*$",
    rf"\b(?:where|how|who)\b{_GAP}\b(?:get|ask for|find|contact) (?:\w+ )?(?:help|support|assistance) (?:here|from (?:the )?{_TEAM}|{_HERE})",
    rf"\bneed (?:some |any |ur |your )?(?:help|support|assistance) (?:here )?(?:{_HERE}|from (?:the |a )?{_TEAM})(?! (?:with|about|on|understanding|finding|to)\b)",
)

# ----------------------------------------------------------------------
# How the server works
# ----------------------------------------------------------------------

_DO = r"(?:do|does|did|can|could|should|would|to|must)"
_EVENT = (
    r"(?:debates?|tournaments?|match|matches|rounds?|duels?|challenges?|voice|vcs?|voice chats?|voice rooms?|stages?|events?|rooms?|"
    r"polls?|partner|opponent|teams?|topics?|posts?|threads?|forums?|server)"
)
_STANDING = r"(?:roles?|ranks?|levels?|colou?rs?|badges?|nickname|nick|points?|xp|titles?|verified|verification|judge|debater|host|mod|moderator|staff)"
_OFFICE = r"(?:judges?|debaters?|hosts?|mods?|moderators?)"

_GUIDE = _any(
    # somebody new
    r"\b(?:im|i am|am|we are|were|m) (?:(?:kinda|quite|very|really|totally|completely|pretty|a bit|just|literally|also|so|still) )*(?:a )?"
    r"(?:new ?(?:here|bie|comer|member|joiner|joinee)|new (?:to|in|on) (?:here|discord|debat\w+|it|"
    rf"(?:this|the|ur|your) (?:\w+ )?{_SERVER}|(?:all )?this(?=\s*(?:$|[,.!;:?)\n]|(?:and|so|but|can|how|what|where|please|pls|plz|idk|dont|stuff|thing|whole)\b))))\b",
    rf"^(?:{_POLITE}[, ]+|every(?:one|body)[, ]+|all[, ]+)*(?:im|i am|am) new{_END}",
    r"\bnew here\b(?! (?:too|as|in)\b)|\b(?:newbie|newcomer|new member|new joiner|noob) here\b",
    rf"\b(?:just|recently|newly|freshly) joined(?: (?:here|in|now|today|yesterday|(?:this|the|ur|your|dis) (?:\w+ )?{_SERVER}))?{_END}",
    rf"\bjust joined (?:this|the|ur|your|dis) (?:\w+ )?{_SERVER}\b",
    rf"\b(?:my )?first (?:time|day|debate) (?:here|{_HERE})\b",
    # how it works, what it is
    rf"\bhow (?:{_DO} )?(?:\w+ )?{_THIS_SERVER} (?:works?|functions?|runs?|goes?)\b",
    r"\bhow (?:server|discord server) works?\b",
    rf"\bhow (?:{_DO} )?(?:{_I} )?(?:use|navigate|get around|get started|start|begin|explore|understand|enjoy|participate|take part|join in)(?: {_THIS_SERVER}| {_HERE})\b",
    rf"\bhow (?:{_DO} )?(?:{_I} )?(?:get started|navigate)\b",
    r"\bhow (?:does|do) (?:this|it|things|everything|stuff|that) (?:all )?works? (?:here|around here|in here)\b",
    rf"\b(?:what|whats)(?: is| are)?(?: exactly)? (?:this|dis) (?:\w+ )?{_SERVER}\b(?! (?:of|in|to))",
    rf"\bwhat (?:is|are) (?:the )?(?:purpose|point|goal|aim|theme|topic) of {_THIS_SERVER}\b",
    rf"\bwhat (?:do|does|can|should|could) {_I} (?:guys |all |even |usually |actually )?do {_HERE}",
    rf"\bwhat(?:s| is)? {_THIS_SERVER} (?:is )?(?:about|for)\b",
    rf"\bwhat happens {_HERE}\b",
    rf"\bwhere (?:do|can|should|to) ?(?:i|we)? ?(?:start|begin|go|go first)(?: here)?{_END}",
    rf"\b(?:dont|do not|idk|not sure|no idea|no clue|dunno|confused|lost)\b{_GAP}\b(?:(?:use|using|navigate|about|in|with) {_THIS_SERVER}|what to do (?:here|{_HERE})|how (?:this|it|things|everything) works? here|how to (?:use this|join (?:a )?debate)|(?:where|how) to (?:start|begin|go){_END})",
    # the guide, the rules
    rf"\b(?:server|bot) ?guide\b|\b(?:user|beginners?|newbie|starter)s? guide{_END}",
    rf"\b(?:where|is there|any|got|have|send|show|link|need|want|can i (?:get|see))\b{_GAP}\b(?:guide|tutorial|walkthrough|instructions)\b(?: (?:for|to|about|of|on|here|channel){_GAP}(?:{_SERVER}|here|{_EVENT}))?{_END}",
    rf"\b(?:what|where)(?: is| are| r|s)? (?:can i (?:find|read|see) )?(?:the |ur |your |any )?(?:server )?rules(?: (?:channel|here|{_HERE}))?{_END}",
    rf"^(?:{_POLITE}[, ]+)*(?:show|send|tell|give)(?: me)? (?:the |ur |your )?(?:server )?rules{_END}|^(?:the |any )?(?:server )?rules\s*\?",
    r"\b(?:guide|tutorial|instructions|help|info|information) (?:for|to) (?:new|beginners?|newbies?|newcomers?|noobs?)\b",
    # taking part
    rf"\bhow (?!(?:do|does|did) (?:the |these |those )?{_EVENT}\b)(?:{_DO} )?(?:{_I} )?(?:join|start|create|make|host|enter|participate in|take part in|open|find|get into|get in|sign up for|register for|schedule|begin|judge|watch|attend|suggest|run|do|have|set up|setup|compete in|challenge) "
    rf"(?:a |an |the |in |for |some |my |my own |our |your |ur |one of the |someone (?:to|in|for) (?:a )?)*(?:\w+ )?{_EVENT}\b{_GAP}(?:\bhere\b|\?|$)",
    rf"\bhow (?:{_DO} )?(?:{_I} )?(?:debate|get (?:a )?debate|challenge (?:someone|somebody|people|@someone)|rank up|level up|earn points|get points) ?(?:here|{_HERE}|on here|in here)?{_END}",
    rf"\bhow (?:{_DO} )?(?:{_I} )?(?:get|change|pick|choose|select|obtain|earn|gain|remove|have|add|unlock|switch|become|apply for|apply to be)"
    rf"(?: to be| to)? (?:a |an |the |my |more |new |different |that |this |some |own |verified |higher |another )*(?:\w+ ){{0,2}}?{_STANDING}(?: {_HERE}| on here)?{_END}",
    r"\bhow (?:do|does) (?:the |these |those |ur |your )?(?:ranks?|ranking|ranking system|roles?|levels?|leveling|levelling|points?|point system|xp|leaderboard|tickets?|commands?|bot|bots|voice rooms?|debates?|tournaments?|challenges?|matchmaking|verification) work(?:s|ing)?(?: (?:here|in here|in this server|on this server))?\s*[?.!]*\s*$",
    r"\bhow (?:do i |can i |to |do you |does one |can one )?(?:get to )?(?:speak|talk|come|go) (?:up )?(?:in|on|to|into) (?:the |a |this )?(?:stage|vc|voice|voice chat)\b",
    r"\b(?:raise|raising) (?:my |a |ur |your )?hand\b[^.?!\n]{0,20}\b(?:stage|vc|how|work)\b|\bhow\b[^.?!\n]{0,20}\braise (?:my |a |ur |your )?hand\b",
    # finding a channel
    rf"\b(?:which|what) channels?\b{_GAP}(?:\bfor\b|\bto\b|\bshould\b|\bdo i\b|\bcan i\b|\?)",
    r"\bwhere (?:do|can|should|could|to|am|is) ?(?:i|we|the|a)? ?(?:allowed to |supposed to )?(?:debate|introduce (?:myself|ourselves)|post (?:my|this|a|an)|share (?:my|this)|ask (?:questions?|for)|put (?:my|this)|suggest|talk about|find (?:the |a |an )?(?:guide|rules|roles?|commands?|channels?|partner|opponent|debates?|tournaments?|leaderboard|schedule|topics?))\b[^.?!\n]{0,40}(?:\?|$)",
    r"\bwhere(?:s| is| are) (?:the |ur |your )?(?:\w+ )?(?:guide|roles?|introductions?|intro|leaderboard|verification|debate|debates|general|challenge|commands?|topics?|polls?|news|tournaments?|faq|announcements?|motions?) ?(?:channel|section|page|tab|room)\b",
    r"\b(?:what|which) (?:are|r|is) (?:the |ur |your |all the )?(?:bot |slash )?commands?\b|\bhow (?:do i |to |can i |do you )?use (?:the |this |ur |these )?(?:bot|bots|commands?|slash commands?)\b|\b(?:bot|slash) commands? ?(?:list)?\s*\?",
)

# Messages that mention the same things without asking.
_NOT_ASKING = _any(
    r"\b(?:im|i am) new (?:to|in|at) (?!this|the server|here|ur|your|all this|discord|debat|it\b)",
    r"\beven (?:know|begin|start)\b",
    r"\b(?:become|be|get)(?: a| an)? (?:better|good|great)\b",
    rf"\bhow (?:do|does|did|can) (?:you|u|one|someone|somebody|anyone|people|ppl|we) (?:become|get to be)\b[^.?!\n]{{0,15}}\b{_OFFICE}{_END}",
    r"^(?:\w+ )?where (?:do|should|can) we\b",
)

# ----------------------------------------------------------------------
# The same questions in words nobody thought of
# ----------------------------------------------------------------------

# A message counts when it asks for something, names a part of the server, and
# has no other subject: "what do the ranks mean" does, "how do countries rank
# in GDP" does not. These are the words that are not a subject of their own.
_FILLER = frozenset("""
a an the this that these those it its i im ive id me my mine myself we our us you u ya your ur yall he she him her his
they them their someone somebody anyone anybody everyone everybody people ppl person guys guy bro bruh sir maam dude
friend friends admin admins mod mods moderator moderators staff team owner member members user users newbie newcomer
beginner noob is are am was were be been being do does did doing done have has had having can could should would will
shall may might must cant cannot couldnt dont doesnt didnt wont isnt arent wasnt havent hasnt not no yes yeah to of in
on at for from by with about into onto up down out off over through after before during between under again back here
there where wheres when how hows what whats which who whos whom why and or but if so because as than then too also just
only even still yet already really actually currently exactly properly correctly now today tonight tomorrow later soon
please pls plz plss kindly thanks thank thx hey hi hello yo ok okay excuse sorry um uh oh well any anything some
something every everything all many much more most other another one ones same different new first next last long often
time times day way ways thing things stuff kind kinds type types sort process steps step possible allowed supposed able
get gets getting got give gives go goes going come came coming join joined joining joins start starts started starting
begin use used uses using find found see seeing seen check know knows knowing tell explain show understand take takes
taking part participate make makes create creating open opening put work works working happen happens happening held
hold holding mean means meaning speak talk talking say enter leave ask asking learn need needs needed want wants wanna
wanted like would love let lemme try trying tried help helps helping guide instructions tutorial info information
details idea clue idk confused lost look looking see send share post write type typing click press choose pick change
add remove become apply become earn gain reach unlock increase set run host invite invited wait listen hear watch
""".split())

_SERVER_WORDS = frozenset("""
server servers discord channel channels role roles rank ranks ranking ranked level levels leveling xp points vc vcs voice
bot bots command commands leaderboard verification category categories thread threads forum forums ticket
tickets nickname permission permissions slash menu panel onboarding badge badges
""".split())
# Only the server has these. The others can be somebody's own ("I lost my
# voice"), a part of an argument ("your points are wrong") or Discord's.
_ONLY_THE_SERVERS = frozenset("""
server channel channels role roles rank vc vcs bot command commands leaderboard verification ticket tickets nickname
permission permissions slash onboarding hand
""".split())
# Part of the server and of every second argument. They need "here", or a verb
# of taking part, to count.
_DEBATE_WORDS = frozenset("""
debate debates debating debater tournament tournaments match matches round rounds partner opponent opponents judge
judges judging poll polls event events topic topics schedule message messages intro introduction introductions
introduce challenge challenges room rooms stage stages hand raise raised raising rules rule
""".split())

_ASKS = _any(
    r"^(?:how|where|wheres|what|whats|which|can|could|may|is|are|do|does|should|any|anyone|tell|explain|show|need|want)\b",
    r"\b(?:how|where|what|whats|which|tell me|explain|show me|idk|dont know|do not know|dont understand|dont get|confused|"
    r"no idea|want to|wanna|need|guide me|can i|can we|can anyone|is there|are there|is this)\b",
)
_TAKES_PART = _any(
    r"\b(?:join|start|create|host|enter|participate|take part|find|held|happens?|happening|works?|begin|open|sign up|get|become|"
    r"watch|listen|apply|allowed|process)\b",
    r"\bhere\b",
)
_TROUBLE = _any(
    r"\b(?:not|isnt|doesnt|dont|wont|didnt|stopped|arent|never) (?:\w+ )?(?:work\w*|load\w*|respond\w*|show\w*|open\w*|connect\w*|get|got|see|received?|have)\b",
    r"\b(?:cant|cannot|can not|couldnt|unable|not able|havent|hasnt|broken|stuck|bugged|glitch\w*|missing|gone|lost|disappeared|removed|issue|issues|problem|problems|error|wrong|trouble)\b",
    r"\bget (?:\w+ ){0,2}back\b",
)
# Trouble that somebody has, and a thing that has stopped working.
_MY_TROUBLE = _any(r"\b(?:i|im|ive|id|me|my|we|weve|our|us)\b")
_SOMEBODY_ELSES = _any(r"\b(?:you|u|youre|your|ur|he|hes|his|she|shes|her|they|theyre|their|its)\b")
_BROKEN = _any(
    r"\b(?:not|isnt|doesnt|dont|wont|didnt|stopped|arent) (?:\w+ )?(?:work\w*|load\w*|respond\w*|show\w*|open\w*|connect\w*)\b",
    r"\b(?:broken|stuck|bugged|glitch\w*|error|errors|not found)\b",
    r"\b(?:cant|cannot|can not|couldnt|unable to|not able to) (?:\w+ )?(?:see|find|open|join|access|use|get|connect|write|type|speak|talk)\b",
)
_TROUBLE_WORDS = frozenset("""
not isnt broken stuck bugged glitch glitched glitching glitchy missing gone lost disappeared removed issue issues problem
problems error errors wrong trouble unable stopped received receive loading load respond responding response connect
connecting reason mistake nothing fix fixed appeal contact reach support assistance urgent urgently kick kicked ban
banned mute muted unmute warn warned warning warnings timeout timed restricted access see
""".split())
_NOT_ELSEWHERE = (
    r"(?! (?:out |off )?(?:from|on|in|by|of|at) (?!here|this|the server|the vc|the chat|vc|voice|chat|mistake|accident|the bot|a mod|the mods|an admin|staff))"
)
_PUNISHED = _any(
    rf"\bi (?:got|was|am|have been|been|just got)(?: \w+)? (?:muted|warned|banned|kicked|timed out|restricted)\b{_NOT_ELSEWHERE}",
    rf"\bi got (?:a|another|the)(?: \w+)? (?:warning|mute|ban|timeout)\b{_NOT_ELSEWHERE}",
    r"\b(?:how|where|can i|want to|wanna|like to)\b[^.?!\n]{0,20}\bappeal\b(?! to\b)",
    r"\bappeal (?:my|the|a|this) (?:\w+ )?(?:mute|ban|warning|kick|timeout|punishment)\b",
)
_WHERE_IS_HELP = _any(
    rf"\b(?:where|how|who)\b[^.?!\n]{{0,25}}\b(?:get|find|ask for|ask|contact|go for)(?: to)?(?: some| any| for| the)* (?:help|support|assistance|staff|team)(?: here)?{_END}",
    rf"\bwho\b[^.?!\n]{{0,20}}\b(?:contact|ask|talk to|message|dm)\b[^.?!\n]{{0,30}}(?:help|problems?|issues?|questions?|here){_END}",
    rf"^(?:{_POLITE}[, ]+)*tickets?{_END}",
)
_NEWCOMER = _any(
    r"\b(?:im|i am|am) new\b(?=\s*(?:$|[,.!;:?)]|and\b|so\b|but\b|can\b|how\b|what\b|please\b|pls\b|idk\b|dont\b|to (?:(?:this |the )?(?:server|discord|community)|here|debat\w+)))",
    rf"^(?:{_POLITE}[, ]+)*(?:a )?new (?:member|joiner|user|person){_END}",
    r"^(?:\w+ )?i(?:ve)? (?:just )?joined (?:just now|recently|today|now|a (?:minute|few minutes) ago)\b",
    rf"\b(?:just|recently) (?:came|got|arrived)(?: in| into)? (?:here|{_HERE}){_END}",
)


def _other_subjects(plain: str, *known: frozenset[str]) -> int:
    """How many different words are about something else than the server."""
    words = set(re.findall(r"[^\W\d_]+", plain.replace("@someone", " ")))
    return sum(1 for word in words if len(word) > 1 and word not in _FILLER and not any(word in group for group in known))


def _in_other_words(plain: str) -> Signpost | None:
    words = set(plain.split()) | set(re.findall(r"[^\W\d_]+", plain))
    if re.search(r"\breport(?:s|ing|ed)?\b", plain) and not _REPORT_ELSEWHERE.search(plain):
        if re.search(r"(?:^|\b(?:i|we|ive|weve) (?:\w+ )?)reported\b", plain):
            return Signpost(Wanted.REPORT, sure=False)      # done already, and perhaps waiting
        others = _other_subjects(plain, _REPORT_WORDS)
        personal = re.search(rf"\breport(?:ed|ing)? {_PERSON}|\b{_PERSON} reported\b", plain)
        asks = _ASKS.search(plain) or re.search(r"\b(?:i|we|id|ill|ive|im)\b", plain)
        paper = _REPORT_IS_A_PAPER.search(plain)
        if not others and asks and (personal or not paper):
            return Signpost(Wanted.REPORT, sure=True)
        if not paper:
            return Signpost(Wanted.REPORT, sure=False)
        return None
    if _PUNISHED.search(plain) or _WHERE_IS_HELP.search(plain):
        return Signpost(Wanted.HELP, sure=True)
    server = words & _SERVER_WORDS
    if words & {"raise", "raising", "raised"} and "hand" in words:
        server.add("hand")
    others = _other_subjects(plain, _SERVER_WORDS, _DEBATE_WORDS, _TROUBLE_WORDS)
    if server & _ONLY_THE_SERVERS and _TROUBLE.search(plain) and not _TEAM_FOR_A_DEBATE.search(plain):
        mine = _MY_TROUBLE.search(plain) is not None
        if mine or (_BROKEN.search(plain) and not _SOMEBODY_ELSES.search(plain)):
            if not others:
                return Signpost(Wanted.HELP, sure=True)
            if others == 1:
                return Signpost(Wanted.HELP, sure=False)
    if _NEWCOMER.search(plain):
        return Signpost(Wanted.GUIDE, sure=True)
    if _ASKS.search(plain) and (server or (words & _DEBATE_WORDS and _TAKES_PART.search(plain))):
        if not others and not _SMALL_TALK.search(plain):
            return Signpost(Wanted.GUIDE, sure=not _NOT_ASKING.search(plain))
        if others == 1 and server & _PLAINLY_SERVER:
            return Signpost(Wanted.GUIDE, sure=False)
    return None


_REPORT_WORDS = frozenset("""
report reports reporting reported channel server ticket mod mods harassment abuse abusing spam spamming spammer scam scammer
scammed bully bullying threat threats threatening insult insulting rude toxic behaviour behavior issue problem incident rule
rules breaking broke asap urgent dm dms message messages account accounts replied reply answer answered handle handles
""".split())
# Words that hardly turn up in an argument.
_PLAINLY_SERVER = frozenset({"server", "channel", "channels", "vc", "vcs", "bot", "discord", "command", "commands"})
# About the debate that is going on, not about how it is done here.
_SMALL_TALK = _any(
    r"\bhow (?:was|were|is|are|did)\b",
    r"\b(?:who|what|which) (?:\w+ )?(?:won|wins|win|lost)\b",
    r"\bwhat(?:s| is| was| are)? (?:the |todays |tonights |your |ur |this )*(?:topic|topics|debate|match|round|rounds|event)\b",
    r"\b(?:want to|wanna|lets|anyone (?:want|wanna|up|down)|who wants)\b[^.?!\n]{0,20}\b(?:debate|match|round|practice|vc|voice|stage)\b(?![^\n]*\b(?:how|where|what|which)\b)",
    r"\b(?:can|could|will|would) (?:you|u|someone|anyone|somebody|we)\b[^.?!\n]{0,15}\b(?:join|come|debate|judge|speak|talk|host|start|open|listen|hear)\b",
    r"\bis (?:this|that|it) (?:a |the )?(?:debate|match|round|topic|rule)\b(?! server)",
    r"\b(?:are|r|is|arent|isnt) (?:you|u|yall|this|that|it|he|she|they|@someone)(?: \w+){0,2}? bots?\b",
    r"\b(?:did|do) (?:you|u|he|she|they)\b[^.?!\n]{0,15}\b(?:see|hear|watch|say|find|get|read)\b|\bwas (?:it|that|this|he|she)\b",
    r"\b(?:dont|do not|didnt|no) need\b|\bwhere (?:do|should|can) we\b|\bstart with\b",
)


def asked_for(text: str) -> Signpost | None:
    """What this message is looking for, if it is one of the three questions."""
    plain = _plain(text)
    if not plain or len(plain) > _LONGEST_QUESTION:
        return None
    if _REPORT.search(plain) and not _REPORT_ELSEWHERE.search(plain):
        return Signpost(Wanted.REPORT, sure=True)
    if _HELP.search(plain) and not _TEAM_FOR_A_DEBATE.search(plain):
        return Signpost(Wanted.HELP, sure=True)
    if _GUIDE.search(plain) and not _NOT_ASKING.search(plain):
        return Signpost(Wanted.GUIDE, sure=True)
    return _in_other_words(plain)
