"""Is this message English? Decided from word lists, without an AI model.

:func:`detect_language` tells three cases apart:

* Certainly another language: another alphabet, or a language typed in English
  letters ("kaise ho bhai", "jak sie masz"), which its small everyday words
  give away.
* Certainly English. Slang, typos, names, one borrowed word and a foreign
  phrase in quotation marks are all still English.
* Unclear. ``needs_ai`` is set and the caller may ask a model. Nothing is ever
  removed on this answer alone.

The words are in ``assets/words``: ``english.txt`` is a public word list,
``extra.txt`` has chat slang, names, loanwords and fixed phrases, and
``foreign.txt`` has one line per language. A word that is on both sides, such
as "main" (Hindi "I") or "die" (German "the"), is evidence of neither.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

__all__ = ["LanguageVerdict", "detect_language"]

_WORDS_DIR = Path(__file__).resolve().parent.parent / "assets" / "words"


@dataclass(slots=True)
class LanguageVerdict:
    """What was found out about the language of a message."""

    is_english: bool
    language: str = "English"
    confidence: float = 1.0
    method: str = "empty"
    needs_ai: bool = False
    marker_hits: tuple[str, ...] = field(default_factory=tuple)

    @property
    def actionable(self) -> bool:
        """True when this is certainly another language, with no model needed."""
        return not self.is_english and not self.needs_ai


# --------------------------------------------------------------------------
# Other alphabets
# --------------------------------------------------------------------------

# Unicode block ranges -> the language a reader would name.
_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0370, 0x03FF, "Greek"),
    (0x0400, 0x052F, "Russian"),        # Cyrillic
    (0x0530, 0x058F, "Armenian"),
    (0x0590, 0x05FF, "Hebrew"),
    (0x0600, 0x06FF, "Arabic"),
    (0x0700, 0x074F, "Syriac"),
    (0x0750, 0x077F, "Arabic"),
    (0x0780, 0x07BF, "Dhivehi"),
    (0x08A0, 0x08FF, "Arabic"),
    (0x0900, 0x097F, "Hindi"),          # Devanagari
    (0x0980, 0x09FF, "Bengali"),
    (0x0A00, 0x0A7F, "Punjabi"),        # Gurmukhi
    (0x0A80, 0x0AFF, "Gujarati"),
    (0x0B00, 0x0B7F, "Odia"),
    (0x0B80, 0x0BFF, "Tamil"),
    (0x0C00, 0x0C7F, "Telugu"),
    (0x0C80, 0x0CFF, "Kannada"),
    (0x0D00, 0x0D7F, "Malayalam"),
    (0x0D80, 0x0DFF, "Sinhala"),
    (0x0E00, 0x0E7F, "Thai"),
    (0x0E80, 0x0EFF, "Lao"),
    (0x0F00, 0x0FFF, "Tibetan"),
    (0x1000, 0x109F, "Burmese"),
    (0x10A0, 0x10FF, "Georgian"),
    (0x1100, 0x11FF, "Korean"),
    (0x1200, 0x139F, "Amharic"),
    (0x1780, 0x17FF, "Khmer"),
    (0x1800, 0x18AF, "Mongolian"),
    (0x1C50, 0x1C7F, "Santali"),
    (0x1F00, 0x1FFF, "Greek"),
    (0x3040, 0x30FF, "Japanese"),
    (0x3100, 0x312F, "Chinese"),
    (0x3400, 0x4DBF, "Chinese"),
    (0x4E00, 0x9FFF, "Chinese"),
    (0xABC0, 0xABFF, "Manipuri"),
    (0xAC00, 0xD7AF, "Korean"),
    (0x20000, 0x323AF, "Chinese"),
)

# Letters of another alphabet that stand alone are part of a face or a formula,
# as in "ಠ_ಠ", "(づ ◕‿◕ )づ" and "Δx". Only two or more in a row are writing.
_WRITING = 2
# Greek letters side by side are often still a formula.
_WRITING_GREEK = 3


@lru_cache(maxsize=4096)
def _script_of(char: str) -> str:
    code = ord(char)
    if code < 0x0370:
        return ""
    for start, end, name in _SCRIPT_RANGES:
        if start <= code <= end:
            return name
    return ""


def _other_script(text: str) -> tuple[str, float, int]:
    """The most common other alphabet, its share of all letters, and how many
    separate pieces of text are written in it."""
    letters = sum(1 for char in text if char.isalpha())
    found: Counter[str] = Counter()
    pieces = 0
    run, run_script = "", ""
    for char in text + " ":
        script = _script_of(char)
        if script and script == run_script:
            run += char
            continue
        if len(run) >= (_WRITING_GREEK if run_script == "Greek" else _WRITING):
            found[run_script] += sum(1 for one in run if one.isalpha())
            pieces += 1
        run, run_script = (char, script) if script else ("", "")
    # Japanese is written with Chinese characters in between.
    if found["Japanese"] and found["Chinese"]:
        found["Japanese"] += found.pop("Chinese")
    if not letters or not found:
        return "", 0.0, 0
    name, count = found.most_common(1)[0]
    return name, count / letters, pieces


# --------------------------------------------------------------------------
# The word lists
# --------------------------------------------------------------------------

_WORD_RE = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*")
_FOLDS = str.maketrans(
    {"ı": "i", "ł": "l", "đ": "d", "ø": "o", "ß": "ss", "æ": "ae", "œ": "oe", "ð": "d", "þ": "th", "ə": "e"}
)


def _fold(word: str) -> str:
    """The word without its accents."""
    if word.isascii():
        return word
    parts = unicodedata.normalize("NFD", word)
    return "".join(char for char in parts if not unicodedata.combining(char)).translate(_FOLDS)


# What a word is evidence of.
_ENGLISH = "english"
_NAME = "name"          # a person or a place: no evidence of anything
_LOAN = "loan"          # a foreign word that people sprinkle over English
_STRONG = "strong"      # a word of these languages and not of English
_WEAK = "weak"          # the same, but only one or two letters long
_UNKNOWN = "unknown"

_NONE: frozenset[int] = frozenset()


@dataclass(slots=True, frozen=True)
class _Words:
    # everything that is fine in an English sentence, names included
    english: frozenset[str]
    # first word -> the fixed phrases that start with it, longest first
    phrases: dict[str, tuple[tuple[str, ...], ...]]
    languages: tuple[str, ...]
    # word -> (what it is, the languages that have it), for every word that is
    # more than plain English
    known: dict[str, tuple[str, frozenset[int]]]
    # first word -> phrases of other languages, longest first
    sayings: dict[str, tuple[tuple[str, ...], ...]]


def _read_lines(name: str) -> Iterator[str]:
    for line in (_WORDS_DIR / name).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            yield line


@lru_cache(maxsize=1)
def _words() -> _Words:
    english = set(_read_lines("english.txt"))
    names: set[str] = set()
    loans: set[str] = set()
    phrases: dict[str, list[tuple[str, ...]]] = {}
    section = ""
    for line in _read_lines("extra.txt"):
        heading = re.match(r"\[(\w+)\]", line)
        if heading:
            section = heading[1]
        elif section == "english":
            english.update(line.split())
        elif section == "names":
            names.update(line.split())
        elif section == "loans":
            loans.update(line.split())
        elif section == "phrases":
            words = tuple(_WORD_RE.findall(line.casefold()))
            if words:
                phrases.setdefault(words[0], []).append(words)

    languages: list[str] = []
    of: dict[str, set[int]] = {}
    sayings: dict[str, set[tuple[str, ...]]] = {}
    for line in _read_lines("foreign.txt"):
        name, _, rest = line.partition(":")
        languages.append(name.strip())
        for word in rest.split():
            for form in {word, _fold(word)}:
                of.setdefault(form, set()).add(len(languages) - 1)
                if "_" in form:
                    parts = tuple(form.split("_"))
                    sayings.setdefault(parts[0], set()).add(parts)

    known: dict[str, tuple[str, frozenset[int]]] = {}
    for word, found in of.items():
        kind = _ENGLISH if word in english else _STRONG if len(word) > 2 else _WEAK
        known[word] = (kind, frozenset(found))
    for group, kind in ((names - english, _NAME), (loans, _LOAN)):
        for word in group:
            known[word] = (kind, frozenset(of.get(word, ())))
    english |= names
    return _Words(
        english=frozenset(english),
        phrases={first: tuple(sorted(group, key=len, reverse=True)) for first, group in phrases.items()},
        languages=tuple(languages),
        known=known,
        sayings={first: tuple(sorted(group, key=len, reverse=True)) for first, group in sayings.items()},
    )


# --------------------------------------------------------------------------
# One word
# --------------------------------------------------------------------------

_NOISE_RE = re.compile(
    r"(?:a*(?:ha|he|hi|ho|hu){2,}h?a*|(?:lo)+l+|h+a+h+|x+d+|h+|m+|z+|h?m+h*m*|a+h+|o+h+|e+h+|u+h+m*|a+w+"
    r"|o+|a+|e+|u+|i+|x+|o+f+|y+a+y+|e+w+|g+r+)"
)

_PREFIXES = (
    "anti", "auto", "bio", "co", "counter", "crypto", "cyber", "de", "dis", "eco", "ex", "geo", "hyper", "inter",
    "intra", "macro", "mega", "micro", "mis", "mono", "multi", "neo", "non", "out", "over", "poly", "post", "pre",
    "pro", "proto", "pseudo", "psycho", "quasi", "re", "self", "semi", "socio", "sub", "super", "techno", "trans",
    "ultra", "un", "under", "up",
)
_SUFFIXES = (
    "able", "al", "ally", "an", "ans", "bro", "bros", "core", "cracy", "crat", "cratic", "crats", "dom", "ed", "er",
    "ers", "es", "est", "ful", "gate", "hood", "ian", "ians", "ible", "ic", "ical", "ically", "ics", "ier", "ies",
    "iest", "ing", "ings", "isation", "ise", "ised", "ish", "ising", "ism", "isms", "ist", "istic", "ists", "ities",
    "ity", "ization", "ize", "ized", "izes", "izing", "land", "less", "like", "ly", "maxing", "maxxing", "ment",
    "ments", "ness", "ological", "ologist", "ologists", "ology", "or", "ors", "phobe", "phobes", "phobia", "phobic",
    "pilled", "s", "ship", "tard", "tion", "tions", "verse", "wise", "y",
)


def _spellings(word: str) -> Iterator[str]:
    """The word, and the word without drawn-out letters: "sooo", "heyy"."""
    yield word
    if re.search(r"(.)\1\1", word):
        yield re.sub(r"(.)\1{2,}", r"\1\1", word)
        yield re.sub(r"(.)\1{2,}", r"\1", word)
        yield re.sub(r"(.)\1+", r"\1", word)
    elif len(word) > 2 and word[-1] == word[-2]:
        yield word[:-1]


def _is_built_from_english(word: str) -> bool:
    """"neoliberalism", "unfollowed", "girlboss": English put together."""
    english = _words().english
    if len(word) < 6:
        return False
    for suffix in _SUFFIXES:
        stem = word.removesuffix(suffix)
        if stem == word or len(stem) < 4:
            continue
        if stem in english or stem + "e" in english:
            return True
        if len(stem) > 4 and stem[-1] == stem[-2] and stem[:-1] in english:
            return True
        if stem.endswith("i") and stem[:-1] + "y" in english:
            return True
    for prefix in _PREFIXES:
        if word.startswith(prefix) and len(word) - len(prefix) >= 4 and word[len(prefix):] in english:
            return True
    return any(word[:cut] in english and word[cut:] in english for cut in range(4, len(word) - 3))


@lru_cache(maxsize=20_000)
def _classify(word: str) -> tuple[str, frozenset[int]]:
    """What a word is evidence of, and the languages that have it."""
    words = _words()
    for form in (word, _fold(word)):
        if form in words.known:
            return words.known[form]
        if form in words.english:
            return _ENGLISH, _NONE
    if _NOISE_RE.fullmatch(word):
        return _ENGLISH, _NONE
    if "'" in word and all(len(part) <= 2 or part in words.english for part in word.split("'")):
        return _ENGLISH, _NONE
    if word.endswith("in") and len(word) > 4 and word + "g" in words.english:
        return _ENGLISH, _NONE
    for form in _spellings(word):
        for spelling in (form, _fold(form)):
            if spelling in words.known:
                return words.known[spelling]
            if spelling in words.english:
                return _ENGLISH, _NONE
    if _is_built_from_english(word):
        return _ENGLISH, _NONE
    return _UNKNOWN, _NONE


@lru_cache(maxsize=20_000)
def _is_typo(word: str) -> bool:
    """One slip away from an English word: a letter too many, wrong or swapped."""
    if len(word) < 5 or not word.isascii():
        return False
    english = _words().english
    for at in range(len(word)):
        if word[:at] + word[at + 1:] in english:
            return True
        if at + 1 < len(word) and word[:at] + word[at + 1] + word[at] + word[at + 2:] in english:
            return True
        for letter in "abcdefghijklmnopqrstuvwxyz":
            if word[:at] + letter + word[at:] in english:
                return True
            if len(word) > 5 and word[:at] + letter + word[at + 1:] in english:
                return True
    return False


# --------------------------------------------------------------------------
# The message as words
# --------------------------------------------------------------------------

_CODE_RE = re.compile(r"```[\s\S]*?```|`[^`]+`")
_LINK_RE = re.compile(r"https?://\S+|www\.\S+|\b[\w-]+\.(?:com|org|net|gg|io|tv|co|uk|in)\b\S*", re.IGNORECASE)
_MENTION_RE = re.compile(
    r"<a?:\w+:\d+>|<@[!&]?\d+>|<#\d+>|</[^>]+:\d+>|<t:-?\d+(?::\w)?>|<id:\w+>|:\w{2,}:|@\w+|(?<!\w)#\w+"
)
_ZERO_WIDTH_RE = re.compile(r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_QUOTED_LINE_RE = re.compile(r"^[ \t]*>.*$", re.MULTILINE)
_QUOTED_RE = re.compile(
    r"\"[^\"\n]{1,300}\"|“[^”\n]{1,300}”|«[^»\n]{1,300}»|(?<![^\W_])'[^'\n]{2,200}'(?![^\W_])|\*[^*\n]{1,200}\*"
)
_HYPHENATED_RE = re.compile(r"(?<![^\W\d_])[^\W\d_]+(?:-[^\W\d_]+)+")
_SENTENCE_START_RE = re.compile(r"(?:^|[.!?\n:]\s*)")
# Arabic typed with digits for the letters English does not have: "7abibi".
_DIGIT_WORD_RE = re.compile(r"(?<!\w)(?=[a-z']*[23567][a-z])[a-z2356789']{3,}(?!\w)", re.IGNORECASE)
_DIGIT_LETTERS = str.maketrans({"2": "", "3": "a", "5": "kh", "6": "t", "7": "h", "8": "gh", "9": "q"})

# Anything longer is somebody leaning on the keyboard.
_LONGEST_WORD = 30
# Without this many words outside the quotation marks, the quote is the message.
_WORDS_AROUND_A_QUOTE = 3


def _plain(text: str) -> str:
    """The text without code, links, mentions and emoji names."""
    # NFKC turns the letters of "fancy text" generators back into plain ones.
    cleaned = unicodedata.normalize("NFKC", _ZERO_WIDTH_RE.sub("", text or ""))
    cleaned = cleaned.replace("’", "'").replace("‘", "'").replace("ʼ", "'")
    for pattern in (_CODE_RE, _LINK_RE, _MENTION_RE):
        cleaned = pattern.sub(" ", cleaned)
    return cleaned


def _join_hyphens(match: re.Match[str]) -> str:
    joined = match[0].replace("-", "")
    return joined if joined.casefold() in _words().english else match[0]


def _starts_with(
    listed: list[tuple[str, bool]], at: int, phrases: tuple[tuple[str, ...], ...]
) -> tuple[str, ...] | None:
    """The longest of the phrases that stands at this place."""
    for phrase in phrases:
        if tuple(word for word, _ in listed[at:at + len(phrase)]) == phrase:
            return phrase
    return None


def _tokens(plain: str) -> list[tuple[str, bool]]:
    """The words to judge, each with whether it is written like a name."""
    words = _words()
    plain = _HYPHENATED_RE.sub(_join_hyphens, plain)
    for pattern in (_QUOTED_LINE_RE, _QUOTED_RE):
        rest = pattern.sub(" ", plain)
        if len(_WORD_RE.findall(rest)) >= _WORDS_AROUND_A_QUOTE:
            plain = rest

    found = list(_WORD_RE.finditer(plain))
    shouted = sum(1 for match in found if len(match[0]) > 1 and match[0].isupper()) > len(found) / 2
    starts = {match.end() for match in _SENTENCE_START_RE.finditer(plain)}
    listed = [
        (match[0].casefold(), not shouted and match.start() not in starts and match[0][0].isupper()
         and not match[0].isupper())
        for match in found
    ]
    tokens: list[tuple[str, bool]] = []
    at = 0
    while at < len(listed):
        first = listed[at][0]
        if phrase := _starts_with(listed, at, words.phrases.get(first, ())):
            at += len(phrase)       # "carpe diem" is fine anywhere
        elif saying := _starts_with(listed, at, words.sayings.get(first, ())):
            tokens.append(("_".join(saying), False))
            at += len(saying)
        else:
            if 1 < len(first) <= _LONGEST_WORD and not any(_script_of(char) for char in first):
                tokens.append(listed[at])
            at += 1
    for match in _DIGIT_WORD_RE.finditer(plain):
        spelled = match[0].casefold().translate(_DIGIT_LETTERS)
        if words.known.get(spelled, ("",))[0] in (_STRONG, _LOAN):
            tokens.append((spelled, False))
    return tokens


# --------------------------------------------------------------------------
# The verdict
# --------------------------------------------------------------------------

# Small grammar words that only somebody writing English uses.
_GRAMMAR = frozenset("""
the a an is are was were be been being am i you he she it we they me him her us them my your his its our their to of
in on at for with from by about as into like through after over between out against during without before under around
among and but or if because so than that this these those then when where how why what which who whom whose not no yes
do does did have has had will would can could should shall may might must there here all any some more most other such
only own same just very too also even still well got get getting going went said says say dont cant wont im ive thats
whats lets hes shes theyre youre aint didnt doesnt isnt gonna wanna don't can't won't i'm i've that's what's it's
you're they're he's she's isn't aren't wasn't didn't doesn't
""".split())

# Words that show the message talks about foreign words instead of using them.
_ABOUT_WORDS = frozenset("""
mean means meaning meanings meant translate translates translated translation translations word words phrase phrases
saying called spell spelled spelt spelling pronounce pronounced pronunciation language languages slang quote quoted
lyric lyrics song songs title subtitle subtitles
""".split())

_WEAK_WEIGHT = 0.4
_ACCENT_WEIGHT = 0.7


def _english(method: str, *, needs_ai: bool = False, hits: tuple[str, ...] = (), confidence: float = 0.95) -> LanguageVerdict:
    return LanguageVerdict(True, "English", confidence, method, needs_ai=needs_ai, marker_hits=hits)


def detect_language(text: str) -> LanguageVerdict:
    """Decide whether a message is English. See the module description."""
    plain = _plain(text)
    script, share, pieces = _other_script(plain)
    if share >= 0.30:
        return LanguageVerdict(False, script, min(0.99, 0.85 + share * 0.14), "script")
    if share >= 0.12 and pieces > 1:
        # One name or word in another alphabet is normal, several may not be.
        return _english("mixed-script", needs_ai=True, confidence=0.6)

    tokens = _tokens(plain)
    if not tokens:
        return _english("empty", confidence=1.0)
    judged = [(word, named, *_classify(word)) for word, named in tokens]

    # A capital letter in the middle of a sentence makes a name. Films and
    # songs count as names too, once there is English around them.
    lowercase_english = sum(1 for _, named, kind, _ in judged if kind == _ENGLISH and not named)
    judged = [
        (word, _NAME, _NONE)
        if named and (kind == _UNKNOWN or (kind != _ENGLISH and lowercase_english >= 2))
        else (word, kind, languages)
        for word, named, kind, languages in judged
    ]

    # Which language fits best? Every word counts once, however often it is used.
    evidence: dict[int, float] = defaultdict(float)
    strong: Counter[int] = Counter()
    support: Counter[int] = Counter()
    for word, kind, languages in set(judged):
        for number in languages:
            if kind == _STRONG:
                # A whole phrase, "no_se", says as much as two words.
                count = 2 if "_" in word else 1
                evidence[number] += count
                strong[number] += count
            elif kind == _WEAK:
                evidence[number] += _WEAK_WEIGHT
            else:
                support[number] += 5 if kind == _LOAN else 1
    candidates = tuple(evidence) or tuple(support)
    best = max(
        candidates,
        key=lambda number: (evidence.get(number, 0.0), strong[number], support[number], -number),
        default=-1,
    )
    markers = strong[best]

    foreign: list[str] = []     # words of the best language
    unknown: list[str] = []     # neither English nor of the best language
    english = grammar = shared = names = 0
    loans: list[str] = []
    about_words = False
    for word, kind, languages in judged:
        fits = best in languages
        if kind in (_STRONG, _WEAK):
            (foreign if fits else unknown).extend(word.split("_"))
        elif kind == _UNKNOWN:
            unknown.append(word)
        elif kind == _LOAN:
            if fits:
                loans.append(word)
        elif kind == _NAME:
            names += 1
        elif fits and (markers or not evidence):
            shared += 1
        else:
            english += 1
            grammar += word in _GRAMMAR
            about_words = about_words or word in _ABOUT_WORDS
    if markers or not english:
        foreign += loans
    other = len(foreign) + len(unknown)
    share = other / (other + english) if other else 0.0
    accented = len({word for word in unknown if not word.isascii()})
    weight = evidence.get(best, 0.0) + min(accented, 3) * _ACCENT_WEIGHT
    language = _words().languages[best] if best >= 0 else "another language"
    hits = tuple(dict.fromkeys(foreign))
    shared_words = {word for word, kind, languages in judged if kind == _ENGLISH and best in languages}

    certain = 0.0
    if markers >= 2 and share >= 0.6:
        certain = 0.92 + 0.02 * min(markers - 2, 3)
    elif markers >= 3 and share >= 0.5 and not grammar and english <= 2:
        certain = 0.92      # "vc aao sab log, debate hai"
    elif markers and weight >= 1.8 and share >= 0.6:
        certain = 0.91
    elif not english and not unknown and markers and len(set(foreign) | shared_words) >= 2:
        certain = 0.91      # "kaise ho", "kya bhai"
    elif not english and not unknown and not names and not markers and len(set(loans)) >= 2:
        certain = 0.90      # "hola amigo", "arre yaar"
    if certain and not (about_words and grammar and english >= 3):
        return LanguageVerdict(False, language, certain, "words", marker_hits=hits)

    mixed = (
        certain
        or (markers >= 2 and share >= 0.2)
        or (markers and weight >= 1.4 and share >= 0.4)
        or (markers and other >= 3 and share >= 0.5)
        or (markers and unknown and not english)
    )
    if mixed:
        return _english("mixed-words", needs_ai=True, hits=hits, confidence=0.5)
    strange = {word for word in unknown if not _is_typo(word)}
    if len(strange) >= 2 and other / (other + english + shared) >= 0.5:
        return _english("unknown-words", needs_ai=True, hits=tuple(sorted(strange)), confidence=0.4)
    return _english("words", hits=hits)
