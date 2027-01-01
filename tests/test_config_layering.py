"""Tests for layered configuration and the secret guard.

Settings come from three places, highest priority first: real environment
variables, .env, then .env.example. The last is committed to the repository,
so it holds everything that is not a credential -- channel IDs, role IDs,
toggles -- and the loader must never read a credential from it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from config import (
    _parse_id_pairs,
    is_secret_setting,
    load_config,
    load_shared_defaults,
    looks_like_real_secret,
)

# Fixture values for "a credential someone pasted by mistake". They are long
# and carry no placeholder wording, which is all our heuristic looks at, but
# they are deliberately NOT shaped like a real Discord or Groq credential:
# GitHub's push protection scans this repository and cannot tell a convincing
# fake from a live token, so a realistic-looking fixture blocks the push.
LOOKS_LIKE_A_CREDENTIAL = "abcdefghijklmnopqrstuvwxyz0123456789abcdef"
ALSO_LOOKS_LIKE_ONE = "zyxwvutsrqponmlkjihgfedcba9876543210fedcba"

MANAGED_PREFIXES = ("TOKEN", "GROQ", "GUILD_ID", "NEWS_", "SHARED_", "DEMO_",
                    "WEBHOOK", "DATABASE_URL")


@pytest.fixture(autouse=True)
def _clean_env():
    """Settings are read from os.environ, so leakage between tests would hide
    exactly the bugs these tests exist to catch."""
    saved = {k: v for k, v in os.environ.items() if k.startswith(MANAGED_PREFIXES)}
    for key in saved:
        del os.environ[key]
    yield
    for key in [k for k in os.environ if k.startswith(MANAGED_PREFIXES)]:
        del os.environ[key]
    os.environ.update(saved)


def _logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What config.py wrote. Python may report a leftover task of another test at any moment."""
    return [record.getMessage() for record in caplog.records if record.name == "config"]


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body.strip() + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Which settings count as secret
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "TOKEN", "DISCORD_BOT_TOKEN", "GROQ_API_KEY", "TAVILY_API_KEY",
    "DB_PASSWORD", "SOME_SECRET", "WEBHOOK_URL", "LOG_WEBHOOK_URL",
    "DATABASE_URL", "APP_PRIVATE_KEY",
])
def test_credentials_are_recognised(name: str) -> None:
    assert is_secret_setting(name)


@pytest.mark.parametrize("name", [
    "GUILD_ID", "NEWS_CHANNEL_ID", "NEWS_ROLE_ID", "NEWS_ENABLED",
    "MOD_LOG_CHANNEL_ID", "PROGRESSION_THRESHOLDS", "ENGLISH_ONLY_ENABLED",
])
def test_ordinary_settings_are_not_treated_as_secret(name: str) -> None:
    """These must still load from the shared file, or the layering is useless."""
    assert not is_secret_setting(name)


@pytest.mark.parametrize("value", [
    LOOKS_LIKE_A_CREDENTIAL,
    ALSO_LOOKS_LIKE_ONE,
])
def test_real_looking_credentials_are_flagged(value: str) -> None:
    assert looks_like_real_secret(value)


@pytest.mark.parametrize("value", [
    "your-bot-token-here", "<replace-with-your-token>", "CHANGE_ME",
    "put-your-key-here", "xxxxxxxxxxxxxxxxxxxxxxxx", "", "   ",
    "example-value-placeholder",
])
def test_placeholders_are_not_flagged(value: str) -> None:
    assert not looks_like_real_secret(value)


# ---------------------------------------------------------------------------
# Layering
# ---------------------------------------------------------------------------

def test_shared_settings_load_from_the_example_file(tmp_path: Path) -> None:
    example = _write(tmp_path, ".env.example", """
        NEWS_CHANNEL_ID=1579568327662108732
        NEWS_ROLE_ID=1579568977875836988
        NEWS_ENABLED=true
    """)
    filled = load_shared_defaults(example)
    assert filled == 3
    assert os.environ["NEWS_CHANNEL_ID"] == "1579568327662108732"


def test_env_wins_over_the_shared_file(tmp_path: Path) -> None:
    """The private file is the override, not the other way round."""
    os.environ["NEWS_CHANNEL_ID"] = "111"
    example = _write(tmp_path, ".env.example", "NEWS_CHANNEL_ID=222")
    load_shared_defaults(example)
    assert os.environ["NEWS_CHANNEL_ID"] == "111"


def test_blank_values_do_not_override_anything(tmp_path: Path) -> None:
    example = _write(tmp_path, ".env.example", """
        NEWS_CHANNEL_ID=
        NEWS_ROLE_ID=123
    """)
    assert load_shared_defaults(example) == 1
    assert "NEWS_CHANNEL_ID" not in os.environ


def test_a_missing_example_file_is_not_an_error(tmp_path: Path) -> None:
    assert load_shared_defaults(tmp_path / "nope.example") == 0


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------

def test_a_credential_in_the_shared_file_is_never_loaded(tmp_path: Path) -> None:
    """The whole point: this file is public, so a token in it must be inert."""
    example = _write(tmp_path, ".env.example", f"""
        TOKEN={LOOKS_LIKE_A_CREDENTIAL}
        GROQ_API_KEY={ALSO_LOOKS_LIKE_ONE}
        NEWS_ROLE_ID=1579568977875836988
    """)
    load_shared_defaults(example)
    assert "TOKEN" not in os.environ
    assert "GROQ_API_KEY" not in os.environ
    # The non-secret setting beside them still loads.
    assert os.environ["NEWS_ROLE_ID"] == "1579568977875836988"


def test_an_exposed_credential_is_reported_as_a_security_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    example = _write(tmp_path, ".env.example",
                     f"TOKEN={LOOKS_LIKE_A_CREDENTIAL}")
    with caplog.at_level("ERROR"):
        load_shared_defaults(example)
    message = _logged(caplog)[0]
    assert "SECURITY" in message
    assert "TOKEN" in message
    assert "rotate" in message


def test_placeholders_in_the_shared_file_raise_no_alarm(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The committed file is supposed to carry placeholders; they are fine."""
    example = _write(tmp_path, ".env.example", """
        TOKEN=your-bot-token-here
        GROQ_API_KEY=your-groq-api-key-here
    """)
    with caplog.at_level("ERROR"):
        load_shared_defaults(example)
    assert not _logged(caplog)


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------

def test_load_config_reads_ids_from_shared_and_the_token_from_private(
    tmp_path: Path,
) -> None:
    env = _write(tmp_path, ".env", """
        TOKEN=the-real-private-token-value
        GUILD_ID=1576130292861894809
    """)
    example = _write(tmp_path, ".env.example", f"""
        TOKEN={LOOKS_LIKE_A_CREDENTIAL}
        GUILD_ID=99
        NEWS_CHANNEL_ID=1579568327662108732
        NEWS_ROLE_ID=1579568977875836988
        NEWS_ENABLED=true
    """)
    cfg = load_config(env_file=env, example_file=example)

    assert cfg.token == "the-real-private-token-value"
    assert LOOKS_LIKE_A_CREDENTIAL not in cfg.token
    assert cfg.guild_id == 1576130292861894809          # .env wins
    assert cfg.news_channel_id == 1579568327662108732   # from the shared file
    assert cfg.news_role_id == 1579568977875836988
    assert cfg.news_enabled is True


def test_the_repository_example_file_carries_no_live_credential() -> None:
    """Guards the real file in this repository, not a fixture.

    It is committed and the repository is public, so a credential here is
    exposed the moment it is pushed.
    """
    path = Path(__file__).resolve().parent.parent / ".env.example"
    if not path.is_file():
        pytest.skip(".env.example not present")
    offenders = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        if is_secret_setting(name.strip()) and looks_like_real_secret(value):
            offenders.append(name.strip())
    assert not offenders, f"live credentials in .env.example: {offenders}"


def test_room_lists_allow_one_labelled_pair_per_line() -> None:
    text = "\n111=222  # The Lab, Scientist\n\n333 = 444, 555=666\n# a whole line of comment\n"
    assert _parse_id_pairs(text, "ROOMS") == ((111, 222), (333, 444), (555, 666))
    assert _parse_id_pairs("", "ROOMS") == _parse_id_pairs(None, "ROOMS") == ()
    with pytest.raises(RuntimeError, match="ROOMS"):
        _parse_id_pairs("111", "ROOMS")


def test_the_real_file_lists_every_home_turf_room_once() -> None:
    from dotenv import dotenv_values

    path = Path(__file__).resolve().parent.parent / ".env.example"
    if not path.is_file():
        pytest.skip(".env.example not present")
    values = dotenv_values(path)
    subjects = _parse_id_pairs(values["HOME_TURF_SUBJECT_ROOMS"], "subjects")
    viewpoints = _parse_id_pairs(values["HOME_TURF_VIEWPOINT_ROOMS"], "viewpoints")
    assert (len(subjects), len(viewpoints)) == (15, 10)
    rooms, roles = zip(*subjects, *viewpoints)
    # The same role on two rooms is how Equal Ground ended up with the wrong host.
    assert len(set(rooms)) == len(set(roles)) == 25
