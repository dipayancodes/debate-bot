"""The model thinks before it answers. Whatever it does to itself that way, the bot copes."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from groq import AsyncGroq

import utils.search_and_ai as search_and_ai
from config import Config
from utils.ai_answers import read_json, think_less
from utils.groq_moderator import GroqModerator

SOON = 4102444800.0  # 2100
# What the live bot got: the thinking took all the room, and nothing was left for the answer.
NO_ROOM = 400, {"error": {
    "message": "Failed to validate JSON. Please adjust your prompt. See 'failed_generation' for more details.",
    "type": "invalid_request_error", "code": "json_validate_failed", "failed_generation": "",
}}


def says(text: str | None, reason: str = "stop") -> tuple[int, dict[str, Any]]:
    message = {"role": "assistant", "content": text}
    return 200, {"id": "1", "object": "chat.completion", "created": 1, "model": "m",
                 "choices": [{"index": 0, "finish_reason": reason, "message": message}]}


def groq(answer: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]) -> tuple[AsyncGroq, list[dict[str, Any]]]:
    """The real library, with a server that is played by ``answer``."""
    asked: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        status, data = answer(asked[-1])
        return httpx.Response(status, json=data, headers={"retry-after": data["wait"]} if "wait" in data else None)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return AsyncGroq(api_key="x", max_retries=0, http_client=http), asked


def one_after_the_other(*answers: tuple[int, dict[str, Any]]) -> Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]:
    waiting = iter(answers)
    return lambda _request: next(waiting)


# ---------------------------------------------------------------------------
# Reading an answer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [
    '{"a": {"b": 1}}',
    '```json\n{"a": {"b": 1}}\n```',
    'Here you are:\n{"a": {"b": 1}}\nAnything else?',
    '<think>maybe {"a": 2}, or {not</think>\n{"a": {"b": 1}}',
])
def test_an_answer_is_found_with_words_around_it(answer: str) -> None:
    assert read_json(answer) == {"a": {"b": 1}}


@pytest.mark.parametrize("answer", [None, "", "no idea", '{"a": ', "[1, 2]", "}{", "7"])
def test_no_answer_is_no_error(answer: str | None) -> None:
    assert read_json(answer) == {}


def test_only_models_that_know_the_setting_get_it() -> None:
    assert think_less(Config(token="x").effective_ai_model) == {"extra_body": {"reasoning_effort": "low"}}
    assert think_less(Config(token="x").groq_safety_model) == {}
    assert think_less("qwen/some-model") == {}


# ---------------------------------------------------------------------------
# The news
# ---------------------------------------------------------------------------

# As much as a day ever has: fifteen topics with nine long headlines each.
FULL = {
    f"topic{t}": [(f"e{t * 9 + n}", 12, f"{t} {n} " + "Parliament votes on the new water law again. " * 4) for n in range(9)]
    for t in range(15)
}
CHOICE = {topic: [lines[0][0], lines[3][0]] for topic, lines in FULL.items()}


def ask_with(monkeypatch: pytest.MonkeyPatch, answer: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]) -> list[dict[str, Any]]:
    client, asked = groq(answer)
    monkeypatch.setattr(search_and_ai, "get_ai_client", AsyncMock(return_value=client))
    return asked


@pytest.mark.asyncio
async def test_the_model_is_told_to_think_little_about_the_news(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = ask_with(monkeypatch, lambda request: says(json.dumps(CHOICE)) if request.get("reasoning_effort") == "low" else NO_ROOM)
    assert await search_and_ai.choose_news_events(Config(token="x"), FULL, want=6, deadline=SOON) == CHOICE
    request, = asked
    assert request["response_format"] == {"type": "json_object"}
    # A small account takes 8,000 tokens a minute, and a token has some four characters.
    size = sum(len(message["content"]) for message in request["messages"]) / 4 + request["max_tokens"]
    assert size < 8000 and request["max_tokens"] >= 2000


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [NO_ROOM, says(""), says(None, "length"), says("I would rather not.")])
async def test_the_second_try_is_a_different_one(monkeypatch: pytest.MonkeyPatch, first: tuple[int, dict[str, Any]]) -> None:
    asked = ask_with(monkeypatch, one_after_the_other(first, says(f"Sure:\n{json.dumps(CHOICE)}")))
    assert await search_and_ai.choose_news_events(Config(token="x"), FULL, want=6, deadline=SOON) == CHOICE
    assert ["response_format" in request for request in asked] == [True, False]
    assert all(request["reasoning_effort"] == "low" for request in asked)


@pytest.mark.asyncio
async def test_two_tries_are_enough(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    asked = ask_with(monkeypatch, lambda _request: NO_ROOM)
    assert await search_and_ai.choose_news_events(Config(token="x"), FULL, want=6, deadline=SOON) is None
    assert len(asked) == 2
    assert "takes what most outlets carry instead" in caplog.text and "json_validate_failed" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("wait", "deadline", "waited"), [
    ("12", SOON, True),
    ("3000", SOON, False),  # that is the limit of the day
    ("12", 0.0, False),     # the digest is due
])
async def test_the_limit_of_a_minute_is_waited_for(
    monkeypatch: pytest.MonkeyPatch, wait: str, deadline: float, waited: bool
) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(search_and_ai.asyncio, "sleep", sleep)
    asked = ask_with(monkeypatch, one_after_the_other((429, {"wait": wait}), says(json.dumps(CHOICE))))
    chosen = await search_and_ai.choose_news_events(Config(token="x"), FULL, want=6, deadline=deadline)
    assert (chosen, len(asked), sleep.await_count) == ((CHOICE, 2, 1) if waited else (None, 1, 0))


@pytest.mark.asyncio
@pytest.mark.parametrize(("topics", "usable"), [(15, True), (8, True), (7, False), (0, False)])
async def test_a_choice_for_a_few_topics_is_no_choice(monkeypatch: pytest.MonkeyPatch, topics: int, usable: bool) -> None:
    some = dict(list(CHOICE.items())[:topics])
    ask_with(monkeypatch, lambda _request: says(json.dumps(some | {"weather": ["e1"]})))
    chosen = await search_and_ai.choose_news_events(Config(token="x"), FULL, want=6, deadline=SOON)
    assert chosen == (some if usable else None)


@pytest.mark.asyncio
async def test_the_explanations_get_a_second_try_as_well(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "The parliament has passed a law about water."
    asked = ask_with(monkeypatch, one_after_the_other(NO_ROOM, says(json.dumps({"rewrites": {"0": text}}))))
    found = await search_and_ai.rewrite_news_stories(Config(token="x"), "Law", [{"id": "0", "title": "Water law", "material": "It passed."}])
    assert found == {"0": text}
    assert [(request.get("reasoning_effort"), "response_format" in request) for request in asked] == [(None, True), ("low", False)]


# ---------------------------------------------------------------------------
# Topics, and the practice tools
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_topic_may_be_thought_about_first(monkeypatch: pytest.MonkeyPatch) -> None:
    topic = {"motion": "Should cities ban cars?", "background": "Some do.", "args_for": ["a", "b", "c"], "args_against": ["d", "e", "f"]}
    asked = ask_with(monkeypatch, one_after_the_other(NO_ROOM, says(json.dumps(topic))))
    db = MagicMock(get_recent_motions=AsyncMock(return_value=[]))
    made = await search_and_ai.generate_balanced_topic(db, Config(token="x"), style="general", cadence="daily")
    assert (made["motion"], made["args_for"]) == (topic["motion"], topic["args_for"])
    assert [request.get("reasoning_effort") for request in asked] == [None, "low"]
    assert all(request["max_tokens"] >= 2500 for request in asked)


@pytest.mark.asyncio
async def test_a_practice_answer_is_never_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    ask_with(monkeypatch, one_after_the_other(says("A fair point, but who pays?"), says("", "length")))
    answers = [await search_and_ai.run_ai_debate_tool(MagicMock(), Config(token="x"), tool_kind="practice", user_input="Tax the rich")
               for _ in range(2)]
    assert [answer["text"] for answer in answers] == [
        "A fair point, but who pays?", "This tool is temporarily unavailable. Please try again shortly.",
    ]


# ---------------------------------------------------------------------------
# Moderation
# ---------------------------------------------------------------------------


def moderator(answer: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]) -> tuple[GroqModerator, list[dict[str, Any]]]:
    writer = GroqModerator(Config(token="x", groq_api_key="x"))
    writer._client, asked = groq(answer)
    return writer, asked


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [NO_ROOM, says("", "length")])
async def test_a_check_without_an_answer_gets_more_room(first: tuple[int, dict[str, Any]]) -> None:
    answer = '{"is_english": false, "detected_language": "Hindi", "confidence": 0.9, "reason": "x"}'
    writer, asked = moderator(one_after_the_other(first, says(answer)))
    found = await writer.evaluate_language("kya haal hai bhai")
    assert (found["is_english"], found["detected_language"]) == (False, "Hindi")
    assert [request["max_tokens"] for request in asked] == [800, 1600]
    assert ["response_format" in request for request in asked] == [True, False]
    assert not any("reasoning_effort" in request for request in asked)  # this model would turn it away


@pytest.mark.asyncio
async def test_a_message_is_judged_with_care_and_only_then_briefly() -> None:
    verdict = json.dumps({"decision": "allow", "severity": 0, "confidence": 0.9, "category": "none", "reason": "fine"})
    writer, asked = moderator(one_after_the_other(NO_ROOM, says(verdict)))
    decision = await writer.evaluate_text_context(
        channel_name="general", category_name="", channel_type="text", context_messages=[],
        target_message={"id": "1", "author": "Ann", "content": "Kill the bill"},
    )
    assert decision.action == "allow" and decision.error is None
    assert [request.get("reasoning_effort") for request in asked] == [None, "low"]


@pytest.mark.asyncio
async def test_the_next_model_is_asked_when_one_never_answers() -> None:
    writer, asked = moderator(lambda request: says("" if request["model"] == writer.active_text_model else '{"verdict": "promote"}'))
    found = await writer.evaluate_promotion_intent(text="join us", source_type="message", candidates=[])
    assert found["verdict"] == "promote"
    assert [request["model"] for request in asked] == [writer.active_text_model] * 2 + ["openai/gpt-oss-20b"]


@pytest.mark.asyncio
async def test_an_explanation_for_a_member_is_words_or_nothing() -> None:
    writer, asked = moderator(lambda _request: says("Please stay on the topic."))
    assert await writer.generate_member_explanation(action="warning", reason="off topic") == "Please stay on the topic."
    assert len(asked) == 1 and "response_format" not in asked[0]  # it is a sentence, not JSON

    writer, _asked = moderator(lambda _request: says("", "length"))
    assert await writer.generate_member_explanation(action="warning", reason="off topic") is None
