"""Pure, deterministic-testable casino game math, deck helpers, and shared config guards."""

from __future__ import annotations

import math
import random
from typing import NamedTuple, Sequence

import disnake

import config
from utils.economy_db import fmt_coins

SUITS = ("♠", "♥", "♦", "♣")
SUIT_RANK = {"♣": 1, "♦": 2, "♥": 3, "♠": 4}
RANKS = ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
RANK_ORDER = {r: idx for idx, r in enumerate(RANKS, start=2)}


class Card(NamedTuple):
    rank: str
    suit: str

    def __str__(self) -> str:
        return f"{self.rank}{self.suit}"

    @property
    def bj_value(self) -> int:
        if self.rank in ("J", "Q", "K"):
            return 10
        if self.rank == "A":
            return 11
        return int(self.rank)


def create_deck(*, shuffle: bool = True) -> list[Card]:
    deck = [Card(rank, suit) for suit in SUITS for rank in RANKS]
    if shuffle:
        random.shuffle(deck)
    return deck


def hand_value(cards: Sequence[Card]) -> int:
    total = sum(c.bj_value for c in cards)
    aces = sum(1 for c in cards if c.rank == "A")
    while total > 21 and aces > 0:
        total -= 10
        aces -= 1
    return total


def is_natural_blackjack(cards: Sequence[Card]) -> bool:
    return len(cards) == 2 and hand_value(cards) == 21


def format_hand(cards: Sequence[Card], *, hide_second: bool = False) -> str:
    if hide_second and len(cards) >= 2:
        return f"`{cards[0]}` `??`"
    return " ".join(f"`{c}`" for c in cards)


def highcard_winner(card_a: Card, card_b: Card) -> int:
    """Compare two cards: returns 1 if A wins, 2 if B wins, 0 if identical."""
    key_a = (RANK_ORDER[card_a.rank], SUIT_RANK[card_a.suit])
    key_b = (RANK_ORDER[card_b.rank], SUIT_RANK[card_b.suit])
    if key_a > key_b:
        return 1
    if key_b > key_a:
        return 2
    return 0


# --- Slots ---
# (code, display, weight, triple_multiplier)
SLOT_SYMBOLS = (
    ("777", "[7]", 4, 25.0),
    ("GEM", "[DM]", 8, 12.0),
    ("BELL", "[BL]", 14, 6.0),
    ("GRAPE", "[GR]", 20, 4.0),
    ("LEMON", "[LM]", 24, 3.0),
    ("CHERRY", "[CH]", 30, 2.5),
)


def spin_slots() -> tuple[tuple[str, str, int, float], ...]:
    weights = [s[2] for s in SLOT_SYMBOLS]
    return tuple(random.choices(SLOT_SYMBOLS, weights=weights, k=3))


def evaluate_slots(reels: Sequence[tuple[str, str, int, float]], bet: int) -> tuple[int, float, str]:
    """Return (payout, multiplier, label) for 3-reel slot outcome."""
    codes = [r[0] for r in reels]
    if codes[0] == codes[1] == codes[2]:
        mult = float(reels[0][3])
        label = "JACKPOT 777!" if codes[0] == "777" else f"Nổ hũ x3 ({reels[0][0]})!"
        return int(round(bet * mult)), mult, label
    # Any pair
    if codes[0] == codes[1] or codes[1] == codes[2] or codes[0] == codes[2]:
        if codes.count("777") == 2:
            return int(round(bet * 2.5)), 2.5, "Cặp đôi 777!"
        if codes.count("GEM") == 2:
            return int(round(bet * 1.8)), 1.8, "Cặp đôi Kim Cương!"
        return int(round(bet * 1.25)), 1.25, "Trùng 2 ô!"
    return 0, 0.0, "Không trúng thưởng."


# --- Tài Xỉu (Sic Bo) ---

def roll_taixiu() -> tuple[int, int, int]:
    return (random.randint(1, 6), random.randint(1, 6), random.randint(1, 6))


def evaluate_taixiu(dice: tuple[int, int, int], choice: str, bet: int) -> tuple[int, bool, str]:
    """Evaluate Tài Xỉu choice ('tai', 'xiu', 'chan', 'le', 'triple')."""
    d1, d2, d3 = dice
    total = d1 + d2 + d3
    is_triple = (d1 == d2 == d3)
    ch = choice.lower()

    if ch == "triple":
        if is_triple:
            return bet * 25, True, f"Bộ ba đồng nhất `{d1}-{d2}-{d3}`! Trả thưởng x25!"
        return 0, False, f"Tổng `{total}` — Không ra bộ ba."

    if ch == "tai":
        if is_triple:
            return 0, False, f"Ra bộ ba `{d1}-{d2}-{d3}` (nhà cái ăn cửa Tài/Xỉu)."
        if 11 <= total <= 17:
            return bet * 2, True, f"Tổng `{total}` — **TÀI** thắng!"
        return 0, False, f"Tổng `{total}` — Ra **XỈU**."

    if ch == "xiu":
        if is_triple:
            return 0, False, f"Ra bộ ba `{d1}-{d2}-{d3}` (nhà cái ăn cửa Tài/Xỉu)."
        if 4 <= total <= 10:
            return bet * 2, True, f"Tổng `{total}` — **XỈU** thắng!"
        return 0, False, f"Tổng `{total}` — Ra **TÀI**."

    if ch == "chan":
        if is_triple:
            return 0, False, f"Ra bộ ba `{d1}-{d2}-{d3}` (nhà cái ăn cửa Chẵn/Lẻ)."
        if total % 2 == 0:
            return bet * 2, True, f"Tổng `{total}` — **CHẴN** thắng!"
        return 0, False, f"Tổng `{total}` — Ra **LẺ**."

    if ch == "le":
        if is_triple:
            return 0, False, f"Ra bộ ba `{d1}-{d2}-{d3}` (nhà cái ăn cửa Chẵn/Lẻ)."
        if total % 2 == 1:
            return bet * 2, True, f"Tổng `{total}` — **LẺ** thắng!"
        return 0, False, f"Tổng `{total}` — Ra **CHẴN**."

    return 0, False, "Cửa cược không hợp lệ."


# --- Mines (4x4 = 16 cells) ---

def mines_multiplier(revealed: int, bombs: int, *, total_cells: int = 16, rtp: float = 0.97) -> float:
    """Compute fair payout multiplier for revealing `revealed` safe cells out of `total_cells` with `bombs`."""
    if revealed <= 0:
        return 1.0
    safe_cells = total_cells - bombs
    if revealed > safe_cells or safe_cells <= 0:
        return 1.0
    prob = math.comb(safe_cells, revealed) / math.comb(total_cells, revealed)
    if prob <= 0:
        return 1.0
    return round(max(1.01, (1.0 / prob) * rtp), 2)


# --- PvP Helpers ---

def apply_house_rake(pot: int, rake_pct: int | None = None) -> tuple[int, int]:
    """Return (net_pot, rake_amount)."""
    pct = int(config.get_nested("CASINO_CONFIG.pvp_house_rake_pct", 0) or 0) if rake_pct is None else int(rake_pct)
    pct = max(0, min(15, pct))
    rake = (int(pot) * pct) // 100
    return max(0, int(pot) - rake), rake


def rps_winner(choice_a: str, choice_b: str) -> int:
    """Rock-Paper-Scissors: returns 0 (tie), 1 (A wins), 2 (B wins)."""
    if choice_a == choice_b:
        return 0
    wins = {
        ("rock", "scissors"),
        ("scissors", "paper"),
        ("paper", "rock"),
    }
    return 1 if (choice_a, choice_b) in wins else 2


# --- Shared Config Guard ---

def check_casino_allowed(
    inter: disnake.ApplicationCommandInteraction,
    *,
    mode: str,
    game_key: str,
    bet: int,
    allow_zero_bet: bool = False,
) -> str | None:
    """Validate guild, feature flag, per-game toggle, allowed channels, and bet limits.

    Returns None if allowed, or a Vietnamese error message string.
    """
    if inter.guild is None:
        return "Trò chơi Casino chỉ hoạt động trong server."
    if not config.is_feature_enabled("economy", True):
        return "Hệ thống Economy đang tắt nên không thể chơi Casino."

    flag = "casino_pve" if mode == "pve" else "casino_pvp"
    if not config.is_feature_enabled(flag, True):
        return f"Chế độ Casino {mode.upper()} hiện đang tạm tắt trong cấu hình server."

    c_cfg = config.get_setting("CASINO_CONFIG", {}) or {}
    games_map = c_cfg.get("games") or {}
    if not games_map.get(game_key, True):
        return f"Trò chơi `{game_key}` hiện đang tạm tắt bởi quản trị viên."

    allowed_channels = [int(x) for x in (c_cfg.get("allowed_channel_ids") or []) if x]
    if allowed_channels and inter.channel and inter.channel.id not in allowed_channels:
        mentions = ", ".join(f"<#{cid}>" for cid in allowed_channels[:5])
        return f"Casino chỉ được phép chơi tại các kênh: {mentions}."

    if allow_zero_bet and bet == 0:
        return None

    min_bet = int(c_cfg.get("min_bet", 10))
    if config.is_feature_enabled("cultivation", True) and inter.guild is not None:
        from utils.economy_db import get_economy_db
        mods = get_economy_db().get_destiny_modifiers(inter.guild.id, inter.author.id)
        min_floor = int(mods.get("casino_min_bet_floor", 0) or 0)
        if min_floor > min_bet:
            min_bet = min_floor
    max_bet = int(c_cfg.get("pvp_max_bet", 250000) if mode == "pvp" else c_cfg.get("max_bet", 50000))
    if bet < min_bet:
        return f"Mức cược tối thiểu là **{fmt_coins(min_bet)}**."
    if bet > max_bet:
        return f"Mức cược tối đa cho chế độ {mode.upper()} là **{fmt_coins(max_bet)}**."

    return None
