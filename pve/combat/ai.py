"""AI tự động chiến đấu cho Săn Yêu, nút Tự động trong Khiêu Chiến và Hung Thú (SPEC §6.7)."""

from __future__ import annotations

from pve.combat.model import BattleState
from pve.data import get_game_data


def choose_ai_action(state: BattleState) -> tuple[str, str | None]:
    """Chọn hành động tối ưu theo đúng thứ tự ưu tiên SPEC §6.7 (khớp `sim_v22.mjs`):

    1. Sinh Lực < 35% và còn Hồi Huyết Đan -> `("potion", None)`
    2. Boss sắp Tụ Lực (`boss_charging`):
       - Phụ Khí phòng thủ (`shield` / `heal` / `reflect`) sẵn sàng -> `("offhand_skill", None)`
       - Thần Thông phòng thủ (Kim Giáp Phù / Giáp Hoàn / Mặc Thủ) sẵn sàng -> `("signature", ...)`
       - Chưa có khiên -> `("guard", None)`
    3. Thần Thông tấn công sẵn sàng -> `("signature", ...)`
    4. Binh Khí Kỹ sẵn sàng -> `("weapon_skill", None)`
    5. Phụ Khí tấn công / khống chế / triệu hồi sẵn sàng -> `("offhand_skill", None)`
    6. Đánh thường -> `("basic", None)`
    """
    gd = get_game_data()
    p = state.player
    b = state.enemy

    # (1) Uống Hồi Huyết Đan khi nguy kịch
    if p.cur_hp < p.max_hp * 0.35 and p.potions_left > 0:
        return "potion", None

    off_cfg = gd.offhands.get(p.offhand_id) if (p.offhand_id and not p.two_handed) else None
    off_type = off_cfg["skill"]["type"] if off_cfg else None

    # Nếu đang bị hiệu ứng xấu nặng (Bỏng/Độc/Làm Chậm) và cầm Như Ý sẵn sàng
    if off_type == "cleanse" and p.offhand_cd == 0 and (p.dots or p.spd_down_turns > 0 or p.atk_down_turns > 0):
        return "offhand_skill", None

    # (2) Đỡ đòn Tụ Lực của Yêu Vương / Hung Thú
    if state.boss_charging:
        if off_cfg and p.offhand_cd == 0 and off_type in ("shield", "heal", "reflect"):
            return "offhand_skill", None
        if p.school_id == "phu_luc" and p.talisman_cd == 0 and p.talismans.get("kim", 0) > 0:
            return "signature", "kim"
        if p.school_id == "binh_gia" and p.sig_cd == 0:
            return "signature", None
        if p.school_id == "mac_gia" and p.sig_cd == 0:
            return "signature", None
        if p.shield <= 0:
            return "guard", None

    # (3) Bản Mệnh Thần Thông tấn công
    if p.school_id in ("kiem_tu", "vo_phu", "nho_gia") and p.sig_cd == 0:
        return "signature", None
    if p.school_id == "phu_luc" and p.talisman_cd == 0:
        if p.talismans.get("cam", 0) > 0 and b.spd_down_turns == 0:
            return "signature", "cam"
        if p.talismans.get("loi", 0) > 0:
            return "signature", "loi"
        if p.talismans.get("cam", 0) > 0:
            return "signature", "cam"

    # (4) Binh Khí Kỹ
    if p.weapon_id and p.weapon_id in gd.weapons and p.weapon_cd == 0:
        return "weapon_skill", None

    # (5) Phụ Khí tấn công / khống chế / khôi lỗi
    if off_cfg and p.offhand_cd == 0 and off_type in ("dmg", "stun", "debuff", "puppet"):
        return "offhand_skill", None

    # (6) Đánh thường
    return "basic", None
