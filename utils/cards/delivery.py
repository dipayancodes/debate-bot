"""From facts to a picture in the chat."""

from __future__ import annotations

import asyncio
import io
import logging
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable, Iterable

import discord

from utils.embeds import Colors, make_embed

log = logging.getLogger("debate_bot.cards")

AVATAR_TIMEOUT = 8.0
ALT_TEXT_LIMIT = 1024
BUTTON_TIMEOUT = 300.0

# Two at a time: drawing is quick, and a crowd asking for cards at the same
# moment should not take the whole computer.
_DRAWING = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cards")


class AvatarCache:
    """The most recently used avatars, kept for half an hour."""

    def __init__(self, max_items: int = 256, ttl_seconds: float = 1800.0) -> None:
        self.max_items = max_items
        self.ttl_seconds = ttl_seconds
        self._store: OrderedDict[str, tuple[float, bytes]] = OrderedDict()

    def get(self, key: str) -> bytes | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        stored_at, data = entry
        if time.monotonic() - stored_at > self.ttl_seconds:
            del self._store[key]
            return None
        self._store.move_to_end(key)
        return data

    def set(self, key: str, data: bytes) -> None:
        self._store[key] = (time.monotonic(), data)
        self._store.move_to_end(key)
        while len(self._store) > self.max_items:
            self._store.popitem(last=False)


_AVATARS = AvatarCache()


async def avatar_of(person: discord.abc.User | None, size: int = 512) -> bytes | None:
    """A member's picture, or None. A picture that cannot be had never costs a card."""
    if person is None:
        return None
    asset = person.display_avatar.replace(size=size, format="png")
    known = _AVATARS.get(asset.url)
    if known is not None:
        return known
    try:
        data = await asyncio.wait_for(asset.read(), timeout=AVATAR_TIMEOUT)
    except Exception as exc:  # Discord's picture server has its own bad days
        log.debug("No avatar for %s: %s", person.id, exc)
        return None
    _AVATARS.set(asset.url, data)
    return data


async def avatars_of(people: Iterable[discord.abc.User | None], size: int = 128) -> list[bytes | None]:
    """Several pictures at once instead of one after the other."""
    return list(await asyncio.gather(*(avatar_of(person, size) for person in people)))


async def render_in_thread(render: Callable[..., bytes], **facts: Any) -> bytes:
    return await asyncio.get_running_loop().run_in_executor(_DRAWING, partial(render, **facts))


@dataclass(slots=True)
class Card:
    """A card, and the same facts in words.

    The words are read out to members who cannot see the picture. They are
    also what is sent if the picture cannot be drawn.
    """

    render: Callable[..., bytes]
    facts: dict[str, Any]
    filename: str
    title: str
    lines: list[str] = field(default_factory=list)

    async def payload(self) -> dict[str, Any]:
        """``{"file": ...}`` or ``{"embed": ...}``, as send() takes them."""
        words = "\n".join(self.lines)
        try:
            png = await render_in_thread(self.render, **self.facts)
        except Exception:
            log.exception("The card %s could not be drawn; sending its text instead", self.filename)
            return {"embed": make_embed(title=self.title[:256], description=words[:4000], color=Colors.PRIMARY)}
        described = f"{self.title}\n{words}".strip()
        if len(described) > ALT_TEXT_LIMIT:
            described = described[: ALT_TEXT_LIMIT - 1] + "…"
        return {"file": discord.File(io.BytesIO(png), filename=self.filename, description=described)}

    async def edit_payload(self) -> dict[str, Any]:
        """The same for replacing the card in a message that is already there."""
        payload = await self.payload()
        if "file" in payload:
            return {"attachments": [payload["file"]], "embed": None}
        return {"attachments": [], "embed": payload["embed"]}


class CardView(discord.ui.View):
    """Buttons under a card. They are taken away when they stop working."""

    def __init__(self) -> None:
        super().__init__(timeout=BUTTON_TIMEOUT)
        self.message: discord.Message | None = None

    async def on_timeout(self) -> None:
        if self.message is None:
            return
        try:
            await self.message.edit(view=None)
        except discord.HTTPException:
            log.debug("Could not take the buttons off an old card", exc_info=True)

    async def send(self, interaction: discord.Interaction, card: Card, **more: Any) -> None:
        """Send a card with these buttons, in answer to a deferred interaction."""
        self.message = await interaction.followup.send(**await card.payload(), view=self, wait=True, **more)

    async def replace(self, interaction: discord.Interaction, card: Card) -> None:
        self.message = await interaction.edit_original_response(**await card.edit_payload(), view=self)
