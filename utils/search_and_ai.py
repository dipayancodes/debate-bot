"""Tavily web search (with budget/cache), trafilatura article extraction, and Groq debate AI tools."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import ssl
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import aiohttp
import httpx
import trafilatura
from groq import AsyncGroq
from tavily import TavilyClient

if TYPE_CHECKING:
    from config import Config
    from database import Database

log = logging.getLogger("debate_bot.search_ai")

ALL_TOPIC_CATEGORIES: tuple[str, ...] = (
    "Politics",
    "Law",
    "Economics",
    "Philosophy",
    "Religion",
    "Science",
    "AI",
    "Environment",
    "Health",
    "History",
    "Education",
    "World Affairs",
    "Society",
    "Sports",
    "Media",
    "Veganism",
    "Flat Earth",
    "Feminism",
    "Hinduism",
    "Christianity",
    "Islam",
    "Buddhism",
    "Atheism",
    "Judaism",
    "Sikhism",
)

DEFAULT_CATEGORY_FORUM_MAP: dict[str, str] = {
    "politics": "politics-and-government",
    "law": "law-and-justice",
    "economics": "economics-and-business",
    "philosophy": "philosophy-and-ethics",
    "religion": "religion-and-belief",
    "hinduism": "religion-and-belief",
    "christianity": "religion-and-belief",
    "islam": "religion-and-belief",
    "buddhism": "religion-and-belief",
    "atheism": "religion-and-belief",
    "judaism": "religion-and-belief",
    "sikhism": "religion-and-belief",
    "science": "science-and-technology",
    "flat earth": "science-and-technology",
    "ai": "artificial-intelligence",
    "environment": "environment-and-climate",
    "health": "health-and-medicine",
    "veganism": "health-and-medicine",
    "history": "history",
    "education": "education",
    "world affairs": "international-relations",
    "society": "society-and-culture",
    "feminism": "society-and-culture",
    "sports": "sports",
    "media": "entertainment-and-media",
}

DEBATE_FORMATS: dict[str, dict[str, Any]] = {
    "Oxford": {
        "desc": "Formal motion ('This house believes...') with opening speeches, rebuttal, and audience swing vote.",
        "phases": [("Opening For", 300), ("Opening Against", 300), ("Rebuttal For", 180), ("Rebuttal Against", 180), ("Closing", 120)],
    },
    "Lincoln-Douglas": {
        "desc": "1v1 value-centered debate focusing on ethics, philosophy, and principles.",
        "phases": [("Affirmative Constructive", 360), ("Cross-Ex", 180), ("Negative Constructive", 420), ("Rebuttal", 240)],
    },
    "Parliamentary": {
        "desc": "Government vs. Opposition with Points of Information (POIs) allowed during speeches.",
        "phases": [("Prime Minister", 300), ("Leader of Opposition", 300), ("Member Gov", 240), ("Member Opp", 240)],
    },
    "Public Forum": {
        "desc": "Accessible 2v2 current-events format with crossfire questioning.",
        "phases": [("Constructive", 240), ("Crossfire", 180), ("Summary", 180), ("Final Focus", 120)],
    },
    "Policy": {
        "desc": "Evidence-heavy policy proposal debating harms, plan, and solvency.",
        "phases": [("1AC", 360), ("1NC", 360), ("1AR", 240), ("1NR", 240)],
    },
    "Karl Popper": {
        "desc": "3v3 structured educational format emphasizing cross-examination and research.",
        "phases": [("A1", 300), ("N1", 300), ("Cross-Ex", 180), ("Summary", 240)],
    },
    "Switch-Side": {
        "desc": "Debaters argue one side in Round 1 and switch to argue the opposite side in Round 2.",
        "phases": [("Round 1", 240), ("Side Switch Prep", 120), ("Round 2", 240)],
    },
    "Speed": {
        "desc": "Fast-paced 2-minute rounds testing concise logic and quick rebuttals.",
        "phases": [("Opening For", 120), ("Opening Against", 120), ("Rapid Rebuttal", 90)],
    },
    "Casual": {
        "desc": "Relaxed open-floor discussion with light structure and flexible turn times.",
        "phases": [("Open Floor", 300)],
    },
}


def resolve_topic_forum_name(category: str, config: Config) -> str:
    key = category.strip().casefold()
    if key in config.topic_category_forum_map:
        return config.topic_category_forum_map[key]
    return DEFAULT_CATEGORY_FORUM_MAP.get(key, "open-topics")


async def _fetch_article_text(session: aiohttp.ClientSession, url: str) -> str:
    try:
        async with session.get(url, headers={"User-Agent": "DebateBot/1.0"}) as resp:
            if resp.status != 200:
                return ""
            html = await resp.text(errors="ignore")
            extracted = await asyncio.to_thread(
                trafilatura.extract, html, include_comments=False, include_tables=False
            )
            return (extracted or "")[:2200]
    except Exception:
        return ""


async def search_web_with_budget(
    db: Database,
    config: Config,
    query: str,
    *,
    user_id: int = 0,
    is_scheduled: bool = False,
) -> dict[str, Any]:
    """Run a cached, budget-enforced Tavily basic search and extract top article text."""
    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")
    month_str = now.strftime("%Y-%m")
    cache_key = hashlib.sha256(query.strip().lower().encode("utf-8")).hexdigest()

    cached = await db.get_search_cache(cache_key, config.search_cache_hours * 3600)
    if cached is not None:
        return cached

    if not config.tavily_api_key:
        return {"is_live": False, "retrieved_date": today_str, "articles": [], "note": "TAVILY_API_KEY not configured."}

    allowed, note = await db.check_and_consume_search_budget(
        user_id=user_id,
        period_month=month_str,
        today_str=today_str,
        cooldown_seconds=config.search_user_cooldown_seconds,
        daily_cap=config.search_user_daily_cap,
        global_monthly_budget=config.search_global_monthly_budget,
        is_scheduled=is_scheduled,
    )
    if not allowed:
        return {"is_live": False, "retrieved_date": today_str, "articles": [], "note": note}

    try:
        client = TavilyClient(api_key=config.tavily_api_key)
        raw = await asyncio.to_thread(
            client.search,
            query=query,
            search_depth=config.tavily_search_depth,
            max_results=config.tavily_max_results,
        )
        results = raw.get("results") or []
    except Exception as exc:
        log.warning("Tavily search failed for '%s': %s", query, exc)
        return {"is_live": False, "retrieved_date": today_str, "articles": [], "note": f"Search error: {exc}"}

    articles: list[dict[str, str]] = []
    ssl_ctx = ssl.create_default_context()
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=ssl_ctx),
        timeout=aiohttp.ClientTimeout(total=8),
    ) as session:
        top_items = results[:3]
        texts = await asyncio.gather(
            *(_fetch_article_text(session, item.get("url", "")) for item in top_items)
        )
        for item, body in zip(top_items, texts):
            articles.append(
                {
                    "title": str(item.get("title", "Source"))[:140],
                    "url": str(item.get("url", "")),
                    "snippet": (body or str(item.get("content", "")))[:1400],
                }
            )

    payload = {
        "is_live": True,
        "retrieved_date": today_str,
        "articles": articles,
        "note": "Live web search",
    }
    await db.set_search_cache(cache_key, payload)
    return payload


_AI_CLIENT: AsyncGroq | None = None
_AI_HTTP: httpx.AsyncClient | None = None
_AI_CLIENT_KEY: str = ""
_AI_LOCK = asyncio.Lock()


async def get_ai_client(config: Config) -> AsyncGroq | None:
    """Return a shared Groq client, creating it on first use.

    Previously every tool call built and tore down a fresh AsyncGroq plus httpx
    client, which meant a new TLS handshake and connection pool per command.
    The client is reused for the process lifetime and rebuilt only if the key changes.
    """
    global _AI_CLIENT, _AI_HTTP, _AI_CLIENT_KEY
    api_key = config.effective_ai_api_key
    if not api_key:
        return None
    async with _AI_LOCK:
        if _AI_CLIENT is not None and _AI_CLIENT_KEY == api_key:
            return _AI_CLIENT
        await _close_ai_client_locked()
        _AI_HTTP = httpx.AsyncClient(
            verify=ssl.create_default_context(),
            timeout=30.0,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        _AI_CLIENT = AsyncGroq(api_key=api_key, http_client=_AI_HTTP, max_retries=2)
        _AI_CLIENT_KEY = api_key
        return _AI_CLIENT


async def _close_ai_client_locked() -> None:
    global _AI_CLIENT, _AI_HTTP, _AI_CLIENT_KEY
    if _AI_CLIENT is not None:
        try:
            await _AI_CLIENT.close()
        except Exception:  # pragma: no cover - best effort
            log.debug("Closing the shared Groq client failed", exc_info=True)
        _AI_CLIENT = None
    if _AI_HTTP is not None:
        try:
            await _AI_HTTP.aclose()
        except Exception:  # pragma: no cover - best effort
            log.debug("Closing the shared HTTP client failed", exc_info=True)
        _AI_HTTP = None
    _AI_CLIENT_KEY = ""


async def close_ai_clients() -> None:
    """Release the shared Groq/HTTP clients on shutdown."""
    async with _AI_LOCK:
        await _close_ai_client_locked()


async def generate_balanced_topic(
    db: Database,
    config: Config,
    *,
    category: str = "Politics",
    difficulty: str = "intermediate",
    user_id: int = 0,
    use_web: bool = False,
    is_scheduled: bool = False,
    allow_sensitive: bool = True,
) -> dict[str, Any]:
    """Generate a balanced 'This house believes that...' motion with optional live web sources."""
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    recent_motions = await db.get_recent_motions(config.guild_id or 0, limit=25)

    search_data = {"is_live": False, "retrieved_date": today_str, "articles": [], "note": "Background reference"}
    if use_web:
        query = f"latest {category} policy debate news controversy {datetime.now(timezone.utc).strftime('%B %Y')}"
        search_data = await search_web_with_budget(
            db, config, query, user_id=user_id, is_scheduled=is_scheduled
        )

    client = await get_ai_client(config)
    if client is None:
        return {
            "motion": f"This house believes that {category.lower()} policies should prioritize public transparency over institutional speed.",
            "background": "A balanced debate topic is available from a local fallback.",
            "args_for": ["Increases public accountability.", "Reduces hidden bias.", "Builds long-term institutional trust."],
            "args_against": ["Slows urgent decision-making.", "Creates compliance overhead.", "Can expose sensitive negotiations."],
            "key_terms": [category, "Accountability", "Policy Tradeoff"],
            "difficulty": difficulty,
            "suggested_format": "Oxford",
            "sensitive": False,
            "sources": [],
            "is_live": False,
            "retrieved_date": today_str,
        }

    system_prompt = (
        "You are an expert debate motion writer. Create balanced, neutral, two-sided motions.\n"
        "RULES:\n"
        "1. Phrase the motion starting with 'This house believes that...'.\n"
        "2. Both sides MUST have strong, defensible arguments.\n"
        "3. For religion, belief, gender, or identity topics, debate ideas, practices, or policies — NEVER demean believers or any group.\n"
        "4. Do NOT repeat any motion in recent_motions.\n"
        f"5. {'Avoid sensitive/NSFW/graphic themes completely.' if not allow_sensitive else 'Mark sensitive=true only if the motion involves polarizing adult/sensitive policy themes.'}\n"
        "Respond ONLY with valid JSON containing keys:\n"
        '{"motion": str, "background": str, "args_for": [3 strings], "args_against": [3 strings], '
        '"key_terms": [3-5 strings], "difficulty": "beginner"|"intermediate"|"advanced", '
        '"suggested_format": str, "sensitive": bool}'
    )
    user_payload = {
        "category": category,
        "requested_difficulty": difficulty,
        "recent_motions_to_avoid": recent_motions[:15],
        "web_articles": search_data["articles"],
        "retrieved_date": search_data["retrieved_date"],
    }
    try:
        resp = await client.chat.completions.create(
            model=config.effective_ai_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
            response_format={"type": "json_object"},
            temperature=0.6,
            max_tokens=1500,
        )
        data = json.loads(resp.choices[0].message.content or "{}")
    except Exception as exc:
        log.warning("AI topic generation failed: %s", exc)
        data = {}

    sources = [
        {"title": a["title"], "url": a["url"], "date": search_data["retrieved_date"]}
        for a in search_data["articles"]
        if a.get("url")
    ][:4]

    return {
        "motion": str(data.get("motion") or f"This house believes that modern {category} frameworks require fundamental reform."),
        "background": str(data.get("background") or "A contemporary debate balancing competing societal values."),
        "args_for": list(data.get("args_for") or ["Promotes fairness.", "Addresses systemic gaps.", "Encourages innovation."])[:3],
        "args_against": list(data.get("args_against") or ["Risks unintended costs.", "Disrupts proven stability.", "Lacks clear consensus."])[:3],
        "key_terms": list(data.get("key_terms") or [category, "Policy", "Tradeoff"])[:5],
        "difficulty": str(data.get("difficulty") or difficulty),
        "suggested_format": str(data.get("suggested_format") or "Oxford"),
        "sensitive": bool(data.get("sensitive", False)) if allow_sensitive else False,
        "sources": sources,
        "is_live": bool(search_data["is_live"]),
        "retrieved_date": search_data["retrieved_date"],
    }


async def run_ai_debate_tool(
    db: Database,
    config: Config,
    *,
    tool_kind: str,
    user_input: str,
    user_id: int = 0,
) -> dict[str, Any]:
    """Execute debate practice and research tools (factcheck uses Tavily web search)."""
    search_data = {"is_live": False, "articles": [], "note": ""}
    if tool_kind in ("factcheck", "research", "evidence"):
        search_data = await search_web_with_budget(db, config, user_input, user_id=user_id)

    client = await get_ai_client(config)
    if client is None:
        return {"text": "This tool is temporarily unavailable. Please try again shortly.", "sources": [], "is_live": False}

    instructions = {
        "practice": "Act as a sparring debate opponent. Present a sharp counter-argument and ask one probing question.",
        "coach": "Give constructive, neutral debate coaching on structure, clarity, and persuasion.",
        "fallacy-check": "Identify any logical fallacies in the text neutrally, explaining why or confirming sound logic.",
        "factcheck": "Fact-check the claim neutrally using the provided web sources. Cite URLs and state uncertainty honestly.",
        "build": "Build a balanced case outline (thesis, 3 contentions, anticipated counter-argument).",
        "rebuttal": "Draft a structured rebuttal addressing the strongest opposing points fairly.",
        "steelman": "Present the strongest, most charitable 'steelman' version of the opposing position.",
        "summary": "Summarize the debate text neutrally, highlighting key clashes and strongest points on both sides.",
        "evidence": "Summarize credible evidence and empirical context relevant to the claim, citing provided sources.",
        "explain-format": "Explain this debate format's structure, speaker roles, timings, and strategy tips.",
    }
    sys_msg = (
        f"You are a neutral debate assistant for the 'Debate' server.\n"
        f"{instructions.get(tool_kind, 'Help the user analyze this debate topic neutrally.')}\n"
        "Stay unbiased, concise (under 1500 characters), and admit uncertainty when sources are lacking. "
        "Do not mention how this response was produced or refer to yourself as an artificial intelligence or model."
    )
    user_msg = user_input
    if search_data["articles"]:
        user_msg += "\n\nWeb Sources:\n" + json.dumps(search_data["articles"], ensure_ascii=False)

    try:
        resp = await client.chat.completions.create(
            model=config.effective_ai_model,
            messages=[
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": user_msg[:4000]},
            ],
            temperature=0.3,
            max_tokens=900,
        )
        text = (resp.choices[0].message.content or "").strip()
    except Exception:
        log.exception("Debate practice or research request failed")
        text = "This tool is temporarily unavailable. Please try again shortly."

    sources = [a["url"] for a in search_data["articles"] if a.get("url")]
    return {"text": text[:1900], "sources": sources, "is_live": bool(search_data["is_live"])}
