"""Who is a message aimed at? Decided without an AI model.

Everything here is a pure function over text, so it is fast, free, repeatable,
and unit-testable. The moderation cog uses it to decide most messages outright
and only falls back to a language model for the narrow band where human
*intention* is genuinely ambiguous.

The question is whether a message aims at a specific person in this server.
Violence discussed about a profession, a group, a historical figure, a
fictional character or a hypothetical is not a threat against anybody.

Which language a message is in is decided in ``utils/languages.py``.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

__all__ = [
    "TargetVerdict",
    "find_targets",
    "has_directed_threat_shape",
    "looks_like_group_reference",
    "contains_personal_identifiers",
    "child_safety_tripwire",
]

# --------------------------------------------------------------------------
# Shared scrubbing
# --------------------------------------------------------------------------

_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```|`[^`]+`")
_URL_RE = re.compile(r"https?://\S+|www\.\S+")
_MENTION_RE = re.compile(r"<a?:\w+:\d+>|<@[!&]?\d+>|<#\d+>|@(?:everyone|here)")
_USER_MENTION_RE = re.compile(r"<@!?(\d+)>")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def _scrub(text: str) -> str:
    """Remove code, links, mentions and zero-width characters."""
    cleaned = _ZERO_WIDTH_RE.sub("", text or "")
    cleaned = _CODE_BLOCK_RE.sub(" ", cleaned)
    cleaned = _URL_RE.sub(" ", cleaned)
    cleaned = _MENTION_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


# --------------------------------------------------------------------------
# Who, if anyone, is this message aimed at?
# --------------------------------------------------------------------------

# Collective nouns: violence talked about in these terms is about a category of
# people, never an identifiable person in this server.
_GROUP_NOUNS = frozenset({
    "lawyers", "politicians", "journalists", "bankers", "landlords", "police",
    "cops", "soldiers", "dictators", "tyrants", "billionaires", "capitalists",
    "communists", "fascists", "nazis", "terrorists", "criminals", "murderers",
    "rapists", "paedophiles", "pedophiles", "abusers", "colonisers",
    "colonizers", "invaders", "slavers", "traitors", "people", "men", "women",
    "humans", "everyone", "anybody", "anyone", "nobody", "someone", "somebody",
    "they", "them", "those", "government", "governments", "regime", "regimes",
    "company", "companies", "corporations", "industry", "elites", "monarchy",
    "aristocracy", "clergy", "priests", "bureaucrats", "executives", "ceos",
    "doctors", "teachers", "scientists", "engineers", "farmers", "workers",
    "bosses", "employers", "immigrants", "refugees", "tourists", "voters",
    "kings", "queens", "emperors", "presidents", "senators", "judges",
})

# Framing that marks talk as discussion rather than a message to a person.
_DISCUSSION_MARKERS = (
    r"\bwould it be\b", r"\bis it (?:ever )?(?:ok|okay|right|wrong|moral|ethical|justified)\b",
    r"\bshould (?:we|society|the state|governments?|people)\b",
    r"\bimagine (?:if|that|someone|a)\b", r"\bhypothetically\b", r"\bsuppose (?:that|we|someone)\b",
    r"\bin (?:the )?(?:book|film|movie|show|game|novel|play)\b",
    r"\bhistorically\b", r"\bin history\b", r"\bduring the war\b",
    r"\bthe (?:quote|line|phrase|saying)\b", r"\bshakespeare\b",
    r"\bfor (?:the sake of )?(?:argument|debate)\b", r"\bdevil'?s advocate\b",
    r"\bthought experiment\b", r"\btrolley problem\b",
    r"\bwhat if\b", r"\bplaying devil\b", r"\bsteelman\b", r"\bsteel-man\b",
    r"\bthis house (?:believes|would)\b", r"\bthe motion\b",
)
_DISCUSSION_RE = re.compile("|".join(_DISCUSSION_MARKERS), re.IGNORECASE)

# Second-person directed violence: "I will kill you", "I'm coming for you".
_DIRECTED_THREAT_RE = re.compile(
    r"\b(?:i|we)(?:'m| am|'ll| will| gonna| am going to|m)?\s+"
    r"(?:\w+\s+){0,3}?"
    r"(?:kill|murder|stab|shoot|beat|rape|hurt|harm|strangle|behead|burn|bomb|"
    r"find|hunt|come for|come to your|doxx?|swat)\b"
    r"[^.?!]{0,40}?\byou(?:r|rs)?\b",
    re.IGNORECASE,
)
_SECOND_PERSON_RE = re.compile(r"\byou(?:r|rs|rself)?\b", re.IGNORECASE)


@dataclass(slots=True)
class TargetVerdict:
    """Whether a message is aimed at an identifiable person in this server."""

    has_target: bool
    target_ids: tuple[int, ...] = field(default_factory=tuple)
    target_names: tuple[str, ...] = field(default_factory=tuple)
    via: tuple[str, ...] = field(default_factory=tuple)
    group_terms: tuple[str, ...] = field(default_factory=tuple)
    is_discussion_framed: bool = False

    @property
    def abstract_only(self) -> bool:
        """True when the message only concerns groups, topics or hypotheticals."""
        return not self.has_target and bool(self.group_terms or self.is_discussion_framed)


def find_targets(
    content: str,
    *,
    reply_author_id: int | None = None,
    reply_author_is_bot: bool = False,
    author_id: int | None = None,
    participant_names: dict[str, int] | None = None,
) -> TargetVerdict:
    """Identify whether a specific person is addressed.

    Signals, strongest first: an explicit user mention, a reply to another
    member, or a participant's display name used as a whole word. The message
    author themselves never counts as their own target.
    """
    text = content or ""
    cleaned = _scrub(text)
    via: list[str] = []
    ids: list[int] = []
    names: list[str] = []

    for raw_id in _USER_MENTION_RE.findall(text):
        try:
            mention_id = int(raw_id)
        except ValueError:
            continue
        if author_id is not None and mention_id == author_id:
            continue
        ids.append(mention_id)
    if ids:
        via.append("mention")

    if reply_author_id and not reply_author_is_bot and reply_author_id != author_id:
        if reply_author_id not in ids:
            ids.append(reply_author_id)
        via.append("reply")

    if participant_names:
        lowered = cleaned.casefold()
        for name, participant_id in participant_names.items():
            handle = (name or "").strip()
            # Short handles produce far too many false matches on ordinary words.
            if len(handle) < 4 or participant_id == author_id:
                continue
            if re.search(rf"\b{re.escape(handle.casefold())}\b", lowered):
                names.append(handle)
                if participant_id not in ids:
                    ids.append(participant_id)
        if names:
            via.append("name")

    words = {w.casefold() for w in _WORD_RE.findall(cleaned)}
    group_terms = tuple(sorted(words & _GROUP_NOUNS))
    discussion = bool(_DISCUSSION_RE.search(cleaned))

    return TargetVerdict(
        has_target=bool(ids),
        target_ids=tuple(dict.fromkeys(ids)),
        target_names=tuple(dict.fromkeys(names)),
        via=tuple(dict.fromkeys(via)),
        group_terms=group_terms,
        is_discussion_framed=discussion,
    )


def has_directed_threat_shape(content: str) -> bool:
    """True when the wording has the grammatical shape of a threat to 'you'.

    Shape only -- it says nothing about whether the speaker means it. Used to
    decide whether a message is even worth a model's attention, never to punish.
    """
    cleaned = _scrub(content)
    if not _SECOND_PERSON_RE.search(cleaned):
        return False
    return bool(_DIRECTED_THREAT_RE.search(cleaned))


def looks_like_group_reference(content: str) -> bool:
    """True when the message references a collective rather than an individual."""
    words = {w.casefold() for w in _WORD_RE.findall(_scrub(content))}
    return bool(words & _GROUP_NOUNS)


# --------------------------------------------------------------------------
# Signals that justify a look even when nobody is addressed
# --------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+\d{1,3}[\s-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}(?!\d)")
# Deliberately case-sensitive: real addresses capitalise the street name, and
# allowing lowercase here matched ordinary prose such as "5 of the appellate court".
_STREET_RE = re.compile(
    r"\b\d{1,5}\s+(?:[A-Z][a-z]{2,}\s+){1,3}"
    r"(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Boulevard|Blvd|Court|Ct|Way|Close|Crescent)\b"
)
_POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b|\b\d{5}(?:-\d{4})?\b")
_LIVES_AT_RE = re.compile(
    r"\b(?:lives?|living|works?|studies|goes to school)\s+(?:at|in|on|near)\b|"
    r"\b(?:his|her|their|your)\s+(?:real\s+)?(?:address|home address|workplace|school|phone number)\b",
    re.IGNORECASE,
)

_MINOR_TERMS_RE = re.compile(
    r"\b(?:child|children|kid|kids|minor|minors|underage|under-?age|toddler|infant|"
    r"preteen|pre-?teen|teen|teens|teenager|teenagers|\d{1,2}\s*(?:yo|y/o|year[- ]old))\b",
    re.IGNORECASE,
)
_SEXUAL_TERMS_RE = re.compile(
    r"\b(?:sex|sexual|sexually|porn|pornographic|nude|nudes|naked|aroused|erotic|"
    r"fuck|fucking|molest|molesting|groom|grooming|genital|genitals)\b",
    re.IGNORECASE,
)


def contains_personal_identifiers(text: str) -> tuple[bool, tuple[str, ...]]:
    """Detect real-world identifying details that could constitute doxxing.

    Deterministic and conservative. A hit only means "a human or the model
    should look at this"; it never decides an outcome on its own.
    """
    cleaned = _scrub(text)
    kinds: list[str] = []
    if _EMAIL_RE.search(cleaned):
        kinds.append("email")
    if _PHONE_RE.search(cleaned):
        kinds.append("phone")
    if _STREET_RE.search(cleaned):
        kinds.append("street address")
    if _LIVES_AT_RE.search(cleaned):
        kinds.append("residence or workplace claim")
        if _POSTCODE_RE.search(cleaned):
            kinds.append("postcode")
    return bool(kinds), tuple(kinds)


def child_safety_tripwire(text: str) -> bool:
    """True when a message mixes sexual language with references to minors.

    A routing trip-wire only: it sends the message for evaluation and human
    review. It must never be used to punish on its own, because the same words
    appear in entirely legitimate debate about child protection and the law.
    """
    cleaned = _scrub(text)
    return bool(_MINOR_TERMS_RE.search(cleaned) and _SEXUAL_TERMS_RE.search(cleaned))


def normalise_for_display(text: str, limit: int = 300) -> str:
    """Collapse whitespace and strip control characters for safe logging."""
    cleaned = "".join(
        ch for ch in (text or "") if ch == "\n" or not unicodedata.category(ch).startswith("C")
    )
    return re.sub(r"\s+", " ", cleaned).strip()[:limit]
