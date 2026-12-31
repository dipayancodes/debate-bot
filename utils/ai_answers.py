"""What every request to the AI has to reckon with: the model thinks first.

Its thinking counts towards ``max_tokens``. When that is used up before the
answer starts, there is no answer. In JSON mode the whole request then fails,
with "json_validate_failed" and an empty text.
"""

from __future__ import annotations

import json
from typing import Any

# The models that can be told how much to think. Others turn the setting away.
_CAN_THINK_LESS = frozenset({"openai/gpt-oss-120b", "openai/gpt-oss-20b"})


def think_less(model: str) -> dict[str, Any]:
    """The setting that keeps the thinking short, for models that know it."""
    # By way of extra_body, because older versions of the Groq library do not know it.
    return {"extra_body": {"reasoning_effort": "low"}} if model in _CAN_THINK_LESS else {}


def read_json(answer: str | None) -> dict[str, Any]:
    """The JSON object in an answer, also with words around it. Empty if there is none."""
    text = (answer or "").rpartition("</think>")[2]
    for part in (text, text[text.find("{"): text.rfind("}") + 1]):
        try:
            data = json.loads(part)
        except json.JSONDecodeError:
            continue
        return data if isinstance(data, dict) else {}
    return {}
