"""Is a message English? Tests for ``utils/languages.py`` and its word files."""

from __future__ import annotations

import time

import pytest

from utils.languages import _words, detect_language

# --------------------------------------------------------------------------
# Other languages
# --------------------------------------------------------------------------

# In English letters nothing but the words themselves gives a language away.
ROMANISED = [
    ("Hindi/Urdu", "bhai kya kar rahe ho aaj"),
    ("Hindi/Urdu", "mujhe lagta hai ye galat hai yaar"),
    ("Hindi/Urdu", "aap kaise hain mujhe batao"),
    ("Bengali", "tumi kemon acho ami bhalo achi"),
    ("Bengali", "ki korcho ekhon bolo amake"),
    ("Bengali", "amar naam dipayan ami kolkata theke"),
    ("Spanish", "hola como estas amigo mio"),
    ("Tamil", "enna panra nee eppadi irukka"),
    ("Telugu", "meeru ela unnaru nenu bagunnanu"),
    ("Punjabi", "ki haal hai tusi kiddan ho"),
    ("Marathi", "tu kasa aahes mi theek aahe"),
    ("Malayalam", "ninte peru enthu evide aanu"),
    ("Kannada", "yenu madtidiya chennagide alva"),
    ("Gujarati", "kem chho tame saru chhe"),
    ("Nepali", "timro naam ke ho malai bhanana"),
    ("Russian", "privet kak dela spasibo bolshoe"),
    ("Arabic", "habibi kayf halak inshallah bukra"),
    ("Persian", "salam chetori khoobi azizam"),
    ("Greek", "ti kaneis file eimai kala"),
    ("Korean", "annyeonghaseyo jinjja gomawo"),
    ("Japanese", "konnichiwa genki desu ka"),
    ("Chinese", "wo men zai zhe"),
    ("Thai", "sawatdee krap sabai dee mai khun"),
]

LATIN_ALPHABET = [
    ("Italian", "ciao come stai molto bene grazie"),
    ("French", "je ne sais pas pourquoi tu dis ça"),
    ("German", "das ist nicht gut aber wir haben keine andere Wahl"),
    ("Portuguese", "eu não sei o que você está falando"),
    ("Dutch", "hoe gaat het met jou vandaag"),
    ("Polish", "jak sie masz dzisiaj przyjacielu"),
    ("Romanian", "ce mai faci prietene astazi bine"),
    ("Hungarian", "mit csinalsz ma barátom jol vagyok"),
    ("Esperanto", "kiel vi fartas mi estas bone"),
    ("Turkish", "nasılsın bugün iyi misin kardeşim"),
    ("Indonesian", "kamu dari mana aku tidak tahu"),
    ("Tagalog", "kumusta ka hindi ko alam kung bakit"),
    ("Swahili", "habari yako rafiki yangu"),
    ("Swedish", "hej hur mår du idag"),
    ("Finnish", "mitä kuuluu minä olen kotona"),
    ("Vietnamese", "xin chào các bạn khỏe không"),
]

NATIVE_SCRIPT = [
    ("Bengali", "তুমি কেমন আছো"),
    ("Chinese", "你好我很好谢谢你"),
    ("Chinese", "你好"),
    ("Russian", "привет как дела"),
    ("Japanese", "こんにちは元気ですか"),
    ("Arabic", "مرحبا كيف حالك"),
    ("Korean", "안녕하세요 잘 지내세요"),
    ("Hindi", "मुझे लगता है यह सही नहीं है"),
    ("Hindi", "नमस्ते"),
    ("Armenian", "Բարեւ ինչպես ես"),
    ("Tibetan", "བཀྲ་ཤིས་བདེ་ལེགས"),
]


@pytest.mark.parametrize("language,text", ROMANISED + LATIN_ALPHABET + NATIVE_SCRIPT)
def test_another_language_is_recognised_without_the_ai(language: str, text: str) -> None:
    verdict = detect_language(text)
    assert not verdict.is_english, f"{language} missed: {text!r} ({verdict})"
    assert verdict.language == language
    assert verdict.confidence >= 0.9
    assert verdict.actionable and not verdict.needs_ai


@pytest.mark.parametrize("text", [
    "kaise ho", "kya bhai", "kya hua", "haan bhai", "arre yaar", "bhai sun na", "bakwas mat kar",
    "kemon acho", "ki korcho", "ki re bhai", "pagol naki", "hola amigo", "que tal", "no se", "tudo bem",
    "come stai", "je suis fatigue", "ich liebe dich", "apa kabar", "mahal kita", "kto ty", "wo ai ni",
    "nahiiii yaaaar", "KYA KAR RAHA HAI", "Kya Kar Raha Hai", "7abibi wenak ma3lish ya sa7bi",
])
def test_two_or_three_words_are_enough(text: str) -> None:
    assert detect_language(text).actionable, text


@pytest.mark.parametrize("text", [
    "mera internet slow hai",
    "bro I was thinking ki kal debate rakhte hai what do you say",
    "zxcv plorvi drenka smolvo",                      # words of no list at all
    "dil chahta hai is the best movie ever",           # a title without capitals
    "what does kya haal hai mean",
    "varna and jati are different concepts",
    "She wrote नमस्ते and then привет in the chat today",
])
def test_what_the_lists_cannot_place_is_left_to_the_ai(text: str) -> None:
    verdict = detect_language(text)
    assert verdict.needs_ai, verdict
    assert not verdict.actionable


# --------------------------------------------------------------------------
# English
# --------------------------------------------------------------------------

PLAIN_ENGLISH = [
    "I think the motion is fundamentally flawed and here is why",
    "Can we debate this tomorrow at around eight in the evening",
    "The main point is that no one can estimate that cost accurately",
    "He said the data was not accurate so we should check the source",
    "This house believes that we should abolish the monarchy entirely",
    "lol that was so funny bro i cant stop laughing right now",
    "gg wp that was a close round, well argued on both sides",
    "The rebuttal was weak because it never addressed the core claim",
    "I am going to come back to that point in my second speech",
    "Pan am flights were a thing before the airline went under",
    "The van der Waals forces are weaker than covalent bonds",
    "My son is studying law and he loves constitutional theory",
    "Please tame your language a bit, this is getting heated",
    "That argument has a lot of gall considering what you said earlier",
    "He fell down the pole during the climbing exercise",
    "The net result is that nobody actually won the exchange",
    "Ok so basically the judge said the first speaker won on clash",
    "I was at the cafe and had an espresso, then came home",
    "Deja vu, we had this exact debate last month",
    "The chai was great but the biryani was better honestly",
    "The evidence does not support that conclusion at all",
    # These were once taken for French, Spanish, Punjabi and Bengali.
    "I chose to pour my heart into this debate",
    "He chose the temps over the full time staff",
    "In Spanish 'buenos dias' means good morning",
    "sat with sri and veer near the menu",
    "my heart will ache if we lose Bari and Hale",
]

SHORT_AND_CASUAL = [
    "ok", "lol", "me too", "no u", "gg wp", "hi guys am new here", "wru from", "im gonna go eat rn brb",
    "nice argument bro", "awesome job everyone", "congrats mate well played", "pls join vc 2", "hbu", "idk tbh",
    "haaaaaa nooooo wayyyyy brooooo", "hahahahaha", "asdfghjkl", "stfu", "sup", "who wanna 1v1 me",
    "sorry my english bad", "ngl that was lowkey fire fr fr", "u r so dum lmaoo", "good nyt",
]

NAMES = [
    "modi rahul gandhi kejriwal yogi adityanath", "Modi and Rahul Gandhi debated Kejriwal in Delhi",
    "Erdoğan met Şimşek in Ankara", "São Paulo is bigger than Rio de Janeiro", "Beyoncé and Müller",
    "I watched Dil Chahta Hai yesterday and loved it", "Real Madrid vs Barcelona el clasico tonight",
    "Nietzsche's Übermensch and Heidegger's Dasein", "Lok Sabha and Rajya Sabha elections",
    "The caste system in India, e.g. Brahmins, Kshatriyas, Vaishyas and Shudras", "Mia Khalifa",
]

SETTLED_PHRASES = [
    "carpe diem", "c'est la vie", "in vino veritas", "ad hominem and tu quoque are fallacies",
    "assalamu alaikum", "wa alaikum assalam bro", "eid mubarak everyone", "sat sri akal", "jai shree ram",
    "allahu akbar", "mazel tov", "ich bin ein berliner", "slava ukraini", "hakuna matata",
]

ONE_FOREIGN_WORD = [
    "hola", "namaste", "ok bhai", "thanks yaar", "bhai I think you are wrong about this", "nahi", "habibi come to dubai",
    "He kept saying नमस्ते to everyone at the conference entrance", "I love 日本 food and the culture there too",
    "The word privet means hello in Russian", "I am from kolkata bhai",
]

NOT_WRITING = [
    "", "   ", "😂😂😂", "ಠ_ಠ", "(づ｡◕‿‿◕｡)づ", "¯\\_(ツ)_/¯", "(ノಠ益ಠ)ノ彡┻━┻", "(ง'̀-'́)ง", "Δx = 5 and Δy = 3", "π",
    "https://example.com/article?id=5", "https://fr.wikipedia.org/wiki/Je_ne_sais_pas", "<@123> <#456> <:kya:789>",
    "`kya kar raha hai`", "```py\nmera = tera\n```", "def __init__(self): return",
]


@pytest.mark.parametrize("text", PLAIN_ENGLISH + SHORT_AND_CASUAL + NAMES + SETTLED_PHRASES + ONE_FOREIGN_WORD + NOT_WRITING)
def test_english_is_neither_removed_nor_sent_to_the_ai(text: str) -> None:
    verdict = detect_language(text)
    assert verdict.is_english, f"false alarm on {text!r}: {verdict}"
    assert not verdict.needs_ai, f"{text!r} would cost an AI call: {verdict}"


@pytest.mark.parametrize("text", [
    "She said \"kya kar raha hai bhai\" to him and left",
    "> bhai kya kar rahe ho\nwhat did he mean by that",
    "he wrote *mujhe lagta hai galat* in the paper, I think",
])
def test_a_quote_is_not_held_against_the_person_quoting(text: str) -> None:
    assert not detect_language(text).actionable


def test_quotation_marks_around_everything_do_not_help() -> None:
    assert detect_language('"bhai kya kar rahe ho aaj"').actionable
    assert detect_language("> bhai kya kar rahe ho aaj").actionable


@pytest.mark.parametrize("text", ["𝓴𝔂𝓪 𝓴𝓪𝓻 𝓻𝓪𝓱𝓪 𝓱𝓪𝓲", "ｋｙａ ｋａｒ ｒａｈａ ｈａｉ", "k\u200bya ka\u200br ra\u200bha h\u200bai"])
def test_fancy_letters_do_not_help(text: str) -> None:
    assert detect_language(text).actionable


def test_fancy_letters_in_english_are_english() -> None:
    assert detect_language("𝓱𝓮𝓵𝓵𝓸 𝔀𝓸𝓻𝓵𝓭, 𝔀𝓮𝓵𝓬𝓸𝓶𝓮 𝓽𝓸 𝓽𝓱𝓮 𝓼𝓮𝓻𝓿𝓮𝓻").is_english


# --------------------------------------------------------------------------
# The word files
# --------------------------------------------------------------------------


def test_the_word_files_are_complete() -> None:
    words = _words()
    assert len(words.english) > 45_000
    assert len(words.languages) == len(set(words.languages)) > 60
    assert {"the", "colour", "color", "lol", "bruh", "delhi", "don't"} <= words.english


def test_a_word_of_both_sides_is_not_evidence_of_another_language() -> None:
    words = _words()
    hindi = words.languages.index("Hindi/Urdu")
    for word in ("main", "log", "hum", "par", "to", "me", "he", "is"):
        kind, languages = words.known[word]
        assert kind == "english" and hindi in languages, word


@pytest.mark.parametrize("text", [
    "a" * 4000, "ha" * 2000, "lo" * 2000 + "x", "a-" * 2000, "'a" * 2000, "\"" * 4000, "7a" * 2000, "\n" * 4000,
    "*a " * 1300, "> " * 2000, "qwx" * 1300, " ".join(f"q{chr(97 + i % 26)}{chr(97 + i // 26)}vbnz" for i in range(500)),
])
def test_odd_messages_do_not_hold_the_bot_up(text: str) -> None:
    _words()
    started = time.perf_counter()
    detect_language(text)
    assert time.perf_counter() - started < 0.5
