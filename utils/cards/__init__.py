"""The image cards: one design per purpose, all cut from the server's crest.

Each card has its own file. ``canvas`` and ``lettering`` hold what they share,
``delivery`` turns a card into something Discord can show.
"""

from utils.cards.achievements import Badge, render_achievements_card
from utils.cards.delivery import Card, CardView, avatar_of, avatars_of, render_in_thread
from utils.cards.head_to_head import Side, render_head_to_head_card
from utils.cards.history import PastDebate, render_history_card
from utils.cards.leaderboard import Entry, render_leaderboard_card
from utils.cards.lettering import add_fallback_font
from utils.cards.milestone import render_rank_up_card, render_unlocked_card
from utils.cards.profile import render_profile_card
from utils.cards.rank import render_rank_card
from utils.cards.season import render_season_card
from utils.cards.server_info import render_server_info_card
from utils.cards.stats import render_stats_card
from utils.cards.tournament import Contestant, Match, render_bracket_card, render_standings_card
from utils.cards.user_info import render_user_info_card

__all__ = [
    "Badge", "Card", "CardView", "Contestant", "Entry", "Match", "PastDebate", "Side",
    "add_fallback_font", "avatar_of", "avatars_of", "render_in_thread",
    "render_achievements_card", "render_bracket_card", "render_head_to_head_card", "render_history_card",
    "render_leaderboard_card", "render_profile_card", "render_rank_card", "render_rank_up_card",
    "render_season_card", "render_server_info_card", "render_standings_card", "render_stats_card",
    "render_unlocked_card", "render_user_info_card",
]
