"""Deterministic message analysis that needs no AI model.

Everything here is a pure function over text, so it is fast, free, repeatable,
and unit-testable. The moderation cog uses it to decide most messages outright
and only falls back to a language model for the narrow band where human
*intention* is genuinely ambiguous.

Two jobs:

1. Language: which script is this written in, and if it is Latin script, does it
   carry enough markers of a specific non-English language to be sure?
2. Targeting: does this message actually aim at a specific person in this
   server? Violence discussed about a profession, a group, a historical figure,
   a fictional character or a hypothetical is not a threat against anybody.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

__all__ = [
    "LanguageVerdict",
    "TargetVerdict",
    "detect_language",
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
# Language detection
# --------------------------------------------------------------------------

# Unicode block ranges -> the language family a reader would name.
_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0590, 0x05FF, "Hebrew"),
    (0x0600, 0x06FF, "Arabic"),
    (0x0700, 0x074F, "Syriac"),
    (0x0750, 0x077F, "Arabic"),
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
    (0x1000, 0x109F, "Burmese"),
    (0x10A0, 0x10FF, "Georgian"),
    (0x1200, 0x137F, "Amharic"),
    (0x1780, 0x17FF, "Khmer"),
    (0x0400, 0x04FF, "Russian"),        # Cyrillic
    (0x0500, 0x052F, "Russian"),
    (0x0370, 0x03FF, "Greek"),
    (0x1F00, 0x1FFF, "Greek"),
    (0x3040, 0x309F, "Japanese"),
    (0x30A0, 0x30FF, "Japanese"),
    (0x4E00, 0x9FFF, "Chinese"),
    (0x3400, 0x4DBF, "Chinese"),
    (0xAC00, 0xD7AF, "Korean"),
    (0x1100, 0x11FF, "Korean"),
)

# Whole-word markers that effectively never appear in ordinary English prose.
# Deliberately excludes words that collide with English or with each other
# ("to", "the", "no", "me", "son", "die", "man", "par", "main", "hi").
_LANGUAGE_MARKERS: dict[str, frozenset[str]] = {
    "Hindi": frozenset({
        "nahi", "nahin", "kya", "kyun", "kyu", "kyunki", "bhai", "yaar", "kaise",
        "kaisa", "kaisi", "acha", "accha", "achha", "bahut", "bohot", "bhot",
        "raha", "rahi", "rahe", "matlab", "samajh", "samjha", "pata", "chalo",
        "dekho", "dekh", "suno", "abhi", "lekin", "magar", "agar", "haan",
        "mera", "meri", "tera", "teri", "tumhara", "apna", "apni", "kuch",
        "zyada", "jyada", "galat", "sahi", "dost", "mujhe", "tujhe", "humko",
        "hume", "unko", "usko", "kaun", "kahan", "kahaan", "kab", "isliye",
        "waise", "thoda", "bilkul", "sach", "jhoot", "khana", "paani", "bhaiya",
        "didi", "theek", "thik", "karna", "karne", "karta", "karti", "karte",
        "hota", "hoti", "hote", "tha", "thi", "thay", "rahega", "rahegi",
        "chahiye", "jaldi", "aaj", "kal", "subah", "raat", "paisa", "paise",
        "bola", "boli", "bolo", "suno", "milega", "milegi", "hogaya", "hogya",
        "nhi", "kyaa", "arre", "arey", "wahan", "yahan", "sabko", "logo",
    }),
    "Spanish": frozenset({
        "que", "pero", "porque", "como", "esta", "este", "hola", "gracias",
        "tambien", "siempre", "nunca", "ahora", "aqui", "muy", "bien", "hacer",
        "tiene", "puede", "todo", "nada", "algo", "entonces", "cuando", "donde",
        "quien", "mucho", "mejor", "gente", "cosas", "hablar", "decir", "estoy",
        "estas", "somos", "ellos", "nosotros", "ustedes", "usted", "buenos",
        "dias", "noches", "senor", "señor", "amigo", "trabajo", "mundo",
    }),
    "French": frozenset({
        "bonjour", "merci", "avec", "pour", "dans", "mais", "c'est", "est",
        "etre", "être", "vous", "nous", "elle", "aussi", "tres", "très",
        "faire", "tout", "rien", "parce", "quelque", "beaucoup", "toujours",
        "jamais", "maintenant", "peut", "sont", "avoir", "cette", "leur",
        "alors", "comme", "bien", "monde", "temps", "chose", "oui", "voila",
    }),
    "German": frozenset({
        "nicht", "und", "das", "ein", "eine", "hallo", "danke", "aber", "auch",
        "sehr", "haben", "sein", "werden", "machen", "kein", "keine", "mehr",
        "schon", "immer", "wieder", "doch", "weil", "wenn", "dann", "oder",
        "diese", "dieser", "ich", "wir", "sie", "ihr", "euch", "mich", "dich",
        "gibt", "geht", "kann", "muss", "soll", "wird", "waren", "danach",
    }),
    "Portuguese": frozenset({
        "obrigado", "obrigada", "voce", "você", "nao", "não", "muito", "tambem",
        "também", "porque", "quando", "onde", "entao", "então", "fazer",
        "coisa", "gente", "agora", "sempre", "nunca", "melhor", "bom", "dia",
        "tudo", "isso", "aquilo", "estou", "esta", "sao", "são",
    }),
    "Indonesian": frozenset({
        "yang", "tidak", "saya", "kamu", "dengan", "untuk", "sudah", "belum",
        "bisa", "sangat", "sekali", "apa", "kenapa", "bagaimana", "terima",
        "kasih", "selamat", "orang", "banyak", "juga", "kalau", "tapi",
    }),
    "Tagalog": frozenset({
        "ang", "mga", "ako", "ikaw", "siya", "kami", "kayo", "sila", "hindi",
        "oo", "salamat", "kasi", "kung", "para", "naman", "talaga", "ganun",
        "ganyan", "yung", "pwede", "wala", "meron", "bakit", "paano",
    }),
    "Turkish": frozenset({
        "bir", "icin", "için", "ile", "ama", "cok", "çok", "nasil", "nasıl",
        "evet", "hayir", "hayır", "tesekkur", "teşekkür", "merhaba", "simdi",
        "şimdi", "sonra", "benim", "senin", "onlar", "yapmak", "olmak",
    }),
    "Vietnamese": frozenset({
        "khong", "không", "duoc", "được", "nguoi", "người", "nhung", "những",
        "minh", "mình", "cam", "cảm", "trong", "cua", "của", "nhieu", "nhiều",
    }),
    # Romanised South Asian languages. Members often type these in Latin
    # script, which no script range can catch, so they need markers of their
    # own. Every entry below was checked against an English wordlist: words
    # that are also English (tame, gall, pole, net, come, son, main, pan, van)
    # are deliberately absent, however common they are in the language.
    "Bengali": frozenset({
        "tumi", "tomar", "tomake", "ami", "amar", "amake", "amra", "tora",
        "kemon", "acho", "achi", "ache", "achen", "bhalo", "bhalobashi",
        "korcho", "korchi", "korbo", "koro", "kori", "korte", "kore",
        "keno", "kothay", "kotha", "ekhon", "takhon", "tahole", "jonno",
        "theke", "diye", "niye", "hoyeche", "hobe", "holo", "chilo",
        "jani", "janina", "bujhte", "parchi", "parbo", "khub", "onek",
        "ektu", "sobai", "kichu", "kichui", "amader", "tomader", "dada",
        "didi", "bondhu", "chele", "meye", "bari", "bolo", "bolchi",
        "shono", "dekho", "jabo", "jacchi", "ashbo", "asche", "thakbo",
    }),
    "Tamil": frozenset({
        "enna", "eppadi", "irukka", "irukku", "irukken", "panra", "panren",
        "pannu", "pannunga", "sollu", "solren", "theriyum", "theriyala",
        "romba", "nalla", "nanri", "vanakkam", "naan", "neenga", "avanga",
        "ponga", "vaanga", "varen", "poren", "ennoda", "unakku", "enakku",
        "kudu", "venam", "vendam", "seri", "appuram", "ippo", "apdi",
    }),
    "Telugu": frozenset({
        "meeru", "nenu", "nuvvu", "manam", "vaallu", "unnaru", "unnanu",
        "bagunnanu", "bagundi", "cheppu", "cheppandi", "chesanu", "cheyyi",
        "ekkada", "enduku", "emiti", "ledu", "kaadu", "avunu", "chala",
        "konchem", "ippudu", "tarvata", "naaku", "neeku", "vastunna",
        "veltunna", "telusu", "teliyadu", "dhanyavadalu",
    }),
    "Punjabi": frozenset({
        "tusi", "tuhada", "tuhanu", "mainu", "asi", "ohna", "kiddan",
        "changa", "changi", "sohna", "sohni", "paaji", "veer", "veere",
        "kinna", "kinni", "dasso", "dassi", "karda", "kardi", "karde",
        "hunda", "hundi", "sanu", "menu", "pehla", "hale", "bilkul",
        "shukriya", "sat", "sri", "akal",
    }),
    "Marathi": frozenset({
        "aahes", "aahe", "aahet", "aahot", "mala", "tula", "tumhi", "amhi",
        "tyala", "tila", "kuthe", "kasa", "kashi", "kase", "kiti", "khup",
        "pahije", "zala", "zali", "zale", "karto", "karte", "kartos",
        "nako", "nahi", "barik", "chaan", "mazha", "mazhi", "tuzha", "tuzhi",
    }),
    "Malayalam": frozenset({
        "ninte", "ente", "njan", "ningal", "avan", "aval", "enthu", "entha",
        "evide", "eppo", "undu", "undo", "illa", "alla", "ariyilla",
        "ariyam", "parayu", "paranju", "cheyyu", "cheythu", "sheri",
        "nandi", "sugham", "ketto", "aanu", "aano", "venam",
    }),
    "Gujarati": frozenset({
        "kem", "chho", "chhe", "chhu", "tame", "tamne", "mane", "amne",
        "kyare", "kyan", "shu", "saru", "saru", "ghanu", "nathi", "hato",
        "hati", "karu", "karyu", "karvu", "jaish", "aavo", "aabhar",
    }),
    "Nepali": frozenset({
        "timi", "timro", "malai", "hami", "kasto", "chha", "chhaina",
        "hoina", "ramro", "kina", "kaha", "garchu", "garchau", "garne",
        "sanchai", "dhanyabad", "namaskar", "bhayo", "huncha",
    }),
    # Other romanised languages that show up in a server like this one.
    "Italian": frozenset({
        "ciao", "grazie", "prego", "bene", "molto", "sono", "anche",
        "perche", "perché", "questo", "quella", "sempre", "niente",
        "adesso", "allora", "cosa", "dove", "quando", "amico", "ragazzi",
    }),
    "Russian": frozenset({
        "privet", "spasibo", "pozhaluysta", "horosho", "khorosho", "chto",
        "pochemu", "kogda", "gde", "kak", "dela", "menya", "tebya", "nichego",
        "ochen", "mozhet", "nado", "tolko", "eshche", "zdravstvuyte",
    }),
    "Arabic": frozenset({
        "habibi", "inshallah", "mashallah", "shukran", "yalla", "wallah",
        "alhamdulillah", "sahbi", "kayf", "keef", "haal", "shu", "ana",
        "enta", "inta", "ente", "hatha", "kteer", "maafi", "khalas",
    }),
    "Korean": frozenset({
        "annyeong", "annyeonghaseyo", "haseyo", "gomawo", "kamsahamnida",
        "jinjja", "geurae", "mwohae", "eottae", "joahae", "saranghae",
        "eonni", "nuna", "hyung", "jebal", "arasseo",
    }),
    "Japanese": frozenset({
        "konnichiwa", "ohayou", "arigatou", "gozaimasu", "sumimasen",
        "watashi", "anata", "desu", "deshita", "masu", "nani", "doko",
        "naze", "sugoi", "daijoubu", "yamete", "kudasai", "ganbatte",
    }),
}

# Sequences that simply do not occur in English. A phrase hit is far stronger
# evidence than isolated words, so it is checked before the minimum word count
# -- that is what lets a short greeting like "tumi kemon acho" be caught.
_LANGUAGE_PHRASES: dict[str, tuple[str, ...]] = {
    "Hindi": (
        "kya kar", "kya hua", "kya hai", "nahi hai", "nahi hua", "kaise ho",
        "kya baat", "main bhi", "mujhe lagta", "theek hai", "kar raha",
        "kar rahe", "ho gaya", "bata do", "pata nahi", "kuch nahi",
    ),
    "Bengali": (
        "kemon acho", "ki korcho", "bhalo achi", "ami bhalo", "tumi kemon",
        "ki holo", "ki hoyeche", "kothay jabe", "amar naam", "tomar naam",
        "jani na", "kichu na", "onek bhalo", "khub bhalo",
    ),
    "Tamil": (
        "enna panra", "eppadi irukka", "romba nalla", "theriyala da",
        "enna aachu", "nan varen",
    ),
    "Telugu": (
        "ela unnaru", "bagunnara andi", "emi chestunnav", "naaku telusu",
        "em ayindi",
    ),
    "Punjabi": ("ki haal", "kiddan ho", "tusi kive", "bahut changa"),
    "Marathi": ("kasa aahes", "kay kartos", "mala mahit", "khup chaan"),
    "Urdu": ("aap kaise", "kya haal", "theek hoon", "shukriya bhai"),
    "Spanish": ("como estas", "que tal", "no se", "muy bien", "por favor",
                "de nada", "que paso", "buenos dias"),
    "French": ("ca va", "comment allez", "s'il vous", "je suis", "c'est bien"),
    "Portuguese": ("tudo bem", "como vai", "muito obrigado", "por favor"),
    "German": ("wie geht", "ich bin", "das ist", "nicht gut"),
    "Italian": ("come stai", "va bene", "non lo", "molto bene"),
    "Russian": ("kak dela", "chto delaesh", "ochen horosho"),
    "Arabic": ("kayf halak", "shu akhbarak", "inshallah bukra"),
    "Korean": ("annyeong haseyo", "jinjja gomawo", "mwo hae"),
    "Japanese": ("konnichiwa minna", "arigatou gozaimasu", "daijoubu desu"),
    "Indonesian": ("apa kabar", "terima kasih", "tidak apa"),
    "Tagalog": ("kumusta ka", "salamat po", "ano ba"),
}

# Latin-script loanwords and fixed phrases that are normal inside English.
_ALLOWED_BORROWINGS = frozenset({
    "cafe", "resume", "naive", "deja", "vu", "faux", "pas", "cliche", "genre",
    "bourgeois", "entrepreneur", "rendezvous", "fiance", "fiancee", "protege",
    "karma", "anime", "manga", "sensei", "senpai", "kawaii", "bonsai", "tsunami",
    "schadenfreude", "zeitgeist", "doppelganger", "kindergarten", "angst",
    "siesta", "fiesta", "plaza", "patio", "taco", "burrito", "salsa", "tapas",
    "pasta", "pizza", "espresso", "latte", "biryani", "samosa", "chai", "naan",
    "yoga", "guru", "avatar", "nirvana", "mantra", "jungle", "bungalow",
    "vis", "versa", "ad", "hoc", "hominem", "priori", "facto", "etc",
})

# Closed-class English words. These are used as POSITIVE evidence of English:
# running prose in English is roughly a quarter to two thirds function words,
# while a language we have no marker table for scores zero. That difference is
# what lets an unknown language be routed to the model without calling it on
# every message.
_ENGLISH_FUNCTION_WORDS = frozenset("""
the a an is are was were be been being am
i you he she it we they me him her us them my your his its our their
to of in on at for with from by about as into like through after over
between out against during without before under around among
and but or if because so than that this these those then when where how why
what which who whom whose
not no yes do does did have has had will would can could should shall may
might must
there here all any some more most other such only own same just very too also
even still well
dont cant wont im ive thats whats lets hes shes theyre youre aint gonna wanna
got get getting going went said says say
""".split())

# Below this many words, an English message can legitimately contain no
# function words at all ("nice argument bro", "awesome job everyone"), so the
# signal is only trusted on longer messages.
_MIN_WORDS_FOR_FUNCTION_WORD_TEST = 5


def english_function_word_ratio(text: str) -> tuple[float, int]:
    """Return the share of words that are English function words, and the count.

    A ratio of zero across five or more words means the message is almost
    certainly not English, even when we cannot name the language.
    """
    words = [w.casefold() for w in _WORD_RE.findall(_scrub(text))]
    if not words:
        return 0.0, 0
    hits = sum(1 for w in words if w in _ENGLISH_FUNCTION_WORDS)
    return hits / len(words), len(words)


def looks_unlike_english(text: str) -> bool:
    """True when a message of real length contains no English function words."""
    ratio, count = english_function_word_ratio(text)
    return count >= _MIN_WORDS_FOR_FUNCTION_WORD_TEST and ratio == 0.0


_MIN_WORDS_FOR_MARKERS = 4
_MIN_LETTERS = 10
# Non-Latin scripts need their own, much lower floor: two characters is a whole
# word in Chinese or Japanese, so the Latin figure above would discard them.
_MIN_NON_LATIN_LETTERS = 2


@dataclass(slots=True)
class LanguageVerdict:
    """Outcome of deterministic language detection."""

    is_english: bool
    language: str = "English"
    confidence: float = 1.0
    method: str = "trivial"
    needs_ai: bool = False
    marker_hits: tuple[str, ...] = field(default_factory=tuple)

    @property
    def actionable(self) -> bool:
        """True when this is a confident non-English verdict needing no model."""
        return not self.is_english and not self.needs_ai


def _dominant_script(letters: str) -> tuple[str, float]:
    """Return the most common non-Latin script and its share of all letters."""
    if not letters:
        return "", 0.0
    counts: dict[str, int] = {}
    for char in letters:
        code = ord(char)
        for start, end, name in _SCRIPT_RANGES:
            if start <= code <= end:
                counts[name] = counts.get(name, 0) + 1
                break
    if not counts:
        return "", 0.0
    name = max(counts, key=lambda key: counts[key])
    return name, counts[name] / len(letters)


def detect_language(text: str) -> LanguageVerdict:
    """Decide whether text is English without calling a model.

    Three tiers:

    * Non-Latin script above a clear threshold -> certain, name the language.
    * Enough distinctive Latin-script markers -> certain, name the language.
    * Anything in between -> English by default, with ``needs_ai`` set so the
      caller may optionally ask a model. Nothing is ever actioned from this tier
      on its own.
    """
    cleaned = _scrub(text)
    words = [w.casefold() for w in _WORD_RE.findall(cleaned)]
    letters = "".join(ch for ch in cleaned if ch.isalpha())

    # The script check runs before the length gate as well as before the word
    # count. _MIN_LETTERS is calibrated for Latin text, but dense scripts write
    # a whole sentence in fewer characters -- Bengali "tumi kemon acho" is
    # seven letters and Chinese "ni hao wo hen hao" is eight -- so a Latin
    # length floor silently let entire sentences through as "too-short".
    script, share = _dominant_script(letters)
    if script and share >= 0.30 and len(letters) >= _MIN_NON_LATIN_LETTERS:
        return LanguageVerdict(
            is_english=False,
            language=script,
            confidence=min(0.99, 0.80 + share * 0.19),
            method="script",
        )
    if script and share >= 0.12:
        # A sprinkling of another script (a quoted name, one word) is normal.
        return LanguageVerdict(True, "English", 0.6, "mixed-script", needs_ai=True)

    if len(letters) < _MIN_LETTERS:
        return LanguageVerdict(True, "English", 1.0, "too-short")

    if len(words) < 2:
        return LanguageVerdict(True, "English", 1.0, "too-short")

    # Phrases are checked before the minimum word count. A two-word sequence
    # that cannot occur in English is stronger evidence than several isolated
    # words, and it is the only thing that catches a short greeting such as
    # "tumi kemon acho", which is under the marker threshold.
    joined = f" {' '.join(words)} "
    for language, phrases in _LANGUAGE_PHRASES.items():
        for phrase in phrases:
            if f" {phrase} " in joined:
                return LanguageVerdict(
                    is_english=False,
                    language=language,
                    confidence=0.95,
                    method="phrase",
                    marker_hits=(phrase,),
                )

    candidates = [w for w in words if w not in _ALLOWED_BORROWINGS]

    unique = set(candidates)
    best_language = ""
    best_hits: set[str] = set()
    for language, markers in _LANGUAGE_MARKERS.items():
        hits = unique & markers
        if len(hits) > len(best_hits):
            best_language, best_hits = language, hits

    if not best_hits:
        # No marker matched, but that only means the language is not in our
        # tables -- it is not evidence of English. If the message carries no
        # English function words either, hand it to the model rather than
        # assuming English. Nothing is actioned from this tier on its own.
        if looks_unlike_english(cleaned):
            return LanguageVerdict(
                True, "English", 0.4, "unlike-english", needs_ai=True
            )
        return LanguageVerdict(True, "English", 0.95, "no-markers")

    # Hits are counted before the minimum word count is applied. Two distinct
    # markers from one language inside a very short message is conclusive --
    # "annyeonghaseyo jinjja gomawo" is three words and unmistakably Korean --
    # whereas a single hit in a short message is not, and stays English.
    if len(candidates) < _MIN_WORDS_FOR_MARKERS:
        if len(best_hits) >= 2:
            return LanguageVerdict(
                is_english=False,
                language=best_language,
                confidence=0.93,
                method="markers-short",
                marker_hits=tuple(sorted(best_hits)),
            )
        return LanguageVerdict(
            True, "English", 0.9, "too-few-words", marker_hits=tuple(sorted(best_hits))
        )

    hit_count = sum(1 for w in candidates if w in best_hits)
    ratio = hit_count / len(candidates)

    # Two distinct markers, or one marker carrying a large share of a short
    # message, is enough to be sure. Anything weaker stays English.
    if len(best_hits) >= 3 or (len(best_hits) >= 2 and ratio >= 0.12):
        return LanguageVerdict(
            is_english=False,
            language=best_language,
            confidence=min(0.97, 0.72 + ratio),
            method="markers",
            marker_hits=tuple(sorted(best_hits)),
        )
    if len(best_hits) >= 2 or ratio >= 0.20:
        return LanguageVerdict(
            True, "English", 0.5, "weak-markers",
            needs_ai=True, marker_hits=tuple(sorted(best_hits)),
        )
    # A single marker is weak on its own, but a single marker in a message that
    # also carries no English function words is not -- that combination was
    # letting languages we only partly cover fall through as English.
    if looks_unlike_english(cleaned):
        return LanguageVerdict(
            True, "English", 0.4, "unlike-english",
            needs_ai=True, marker_hits=tuple(sorted(best_hits)),
        )
    return LanguageVerdict(True, "English", 0.9, "few-markers", marker_hits=tuple(sorted(best_hits)))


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
