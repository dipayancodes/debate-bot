"""Tests for deterministic language and targeting rules in utils.text_rules."""

from __future__ import annotations

import pytest

from utils.text_rules import detect_language




# --------------------------------------------------------------------------
# Romanised (transliterated) non-English
#
# A member writing Bengali or Hindi in Latin letters produces no non-Latin
# script at all, so script detection cannot see it. These cases are carried
# entirely by the marker and phrase tables.
# --------------------------------------------------------------------------

ROMANISED = [
    ("Hindi", "bhai kya kar rahe ho aaj"),
    ("Hindi", "mujhe lagta hai ye galat hai yaar"),
    ("Bengali", "tumi kemon acho ami bhalo achi"),
    ("Bengali", "ki korcho ekhon bolo amake"),
    ("Bengali", "amar naam dipayan ami kolkata theke"),
    ("Spanish", "hola como estas amigo mio"),
    ("Urdu", "aap kaise hain mujhe batao"),
    ("Tamil", "enna panra nee eppadi irukka"),
    ("Telugu", "meeru ela unnaru nenu bagunnanu"),
    ("Punjabi", "ki haal hai tusi kiddan ho"),
    ("Marathi", "tu kasa aahes mi theek aahe"),
    ("Malayalam", "ninte peru enthu evide aanu"),
    ("Gujarati", "kem chho tame saru chhe"),
    ("Nepali", "timro naam ke ho malai bhanana"),
    ("Russian", "privet kak dela spasibo bolshoe"),
    ("Arabic", "habibi kayf halak inshallah bukra"),
    ("Italian", "ciao come stai molto bene grazie"),
    ("Korean", "annyeonghaseyo jinjja gomawo"),
]


@pytest.mark.parametrize("language,text", ROMANISED)
def test_romanised_non_english_is_detected(language: str, text: str) -> None:
    verdict = detect_language(text)
    assert not verdict.is_english, f"{language} missed: {text!r}"
    assert verdict.language == language
    assert verdict.confidence >= 0.9


# Native scripts, including the dense ones that write a full sentence in
# fewer characters than the Latin length floor allows.
NATIVE_SCRIPT = [
    ("Bengali", "তুমি কেমন আছো"),
    ("Chinese", "你好我很好谢谢你"),
    ("Chinese", "你好"),
    ("Russian", "привет как дела"),
    ("Japanese", "こんにちは元気ですか"),
    ("Arabic", "مرحبا كيف حالك"),
    ("Korean", "안녕하세요 잘 지내세요"),
    ("Hindi", "मुझे लगता है यह सही नहीं है"),
]


@pytest.mark.parametrize("language,text", NATIVE_SCRIPT)
def test_dense_scripts_are_not_discarded_as_too_short(language: str, text: str) -> None:
    """Regression: a Latin-length floor was dropping whole sentences.

    "তুমি কেমন আছো" is a complete Bengali sentence in seven letters, which is
    under the ten-letter minimum calibrated for English.
    """
    verdict = detect_language(text)
    assert not verdict.is_english, f"{language} missed: {text!r}"
    assert verdict.language == language


# The corpus that must never be actioned. Several entries contain words that
# are also markers in another language (tame, gall, pole, net, come, son, main,
# pan, van) and exist here to keep those out of the marker tables.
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
]


@pytest.mark.parametrize("text", PLAIN_ENGLISH)
def test_plain_english_is_never_actioned(text: str) -> None:
    verdict = detect_language(text)
    assert verdict.is_english, f"false positive on {text!r} ({verdict.language}, {verdict.marker_hits})"
    assert not verdict.actionable


# A foreign word quoted inside an English sentence is normal and must not be
# treated as a non-English message.
@pytest.mark.parametrize("text", [
    "I love 日本 food and the culture there too",
    "The word привет means hello in Russian apparently",
    "She said नमस्ते which is a common greeting",
])
def test_quoted_foreign_terms_inside_english_are_not_actioned(text: str) -> None:
    assert not detect_language(text).actionable
