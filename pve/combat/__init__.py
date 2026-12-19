"""Combat engine thuần cho Trấn Yêu Tháp (Săn Yêu, Khiêu Chiến Yêu Vương, Hung Thú Giáng Thế)."""

from pve.combat.ai import choose_ai_action
from pve.combat.builders import (
    build_boss_battle,
    build_monster_battle,
    build_player_combatant,
    build_raid_battle,
)
from pve.combat.engine import (
    REGISTERED_EFFECT_HANDLERS,
    advance_until_player_turn,
    calc_hit_damage,
    execute_player_action,
    run_auto_battle,
)
from pve.combat.model import BattleState, Combatant, DotEffect, PuppetState

__all__ = [
    "BattleState",
    "Combatant",
    "DotEffect",
    "PuppetState",
    "REGISTERED_EFFECT_HANDLERS",
    "advance_until_player_turn",
    "build_boss_battle",
    "build_monster_battle",
    "build_player_combatant",
    "build_raid_battle",
    "calc_hit_damage",
    "choose_ai_action",
    "execute_player_action",
    "run_auto_battle",
]
