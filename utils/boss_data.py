"""Static definitions for the Co-op Beyonder Boss Raid minigame (/boss).

Pure Python module (zero `disnake` imports) so both the Discord cog and offline
Monte Carlo balance tests can import it directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

BOSS_ASSET_DIR = Path(__file__).resolve().parents[1] / "dashboard" / "static" / "bosses"

# Base growth table g(S) = 1.28^(9 - S) across Sequence 9 -> Sequence 0.
# At equal Sequence (DEF = 0.5 * K_S), baseline Hyperbolic mitigation is 33.3%.
SEQUENCE_BASE_STATS: dict[int, dict[str, int]] = {
    9: {"hp": 560, "atk": 95, "def": 50, "dodge": 20, "k_s": 100, "boss_hp": 820, "boss_atk": 96, "boss_def": 45, "boss_acc": 20},
    8: {"hp": 717, "atk": 122, "def": 64, "dodge": 23, "k_s": 128, "boss_hp": 1050, "boss_atk": 123, "boss_def": 58, "boss_acc": 23},
    7: {"hp": 918, "atk": 156, "def": 82, "dodge": 26, "k_s": 164, "boss_hp": 1344, "boss_atk": 157, "boss_def": 74, "boss_acc": 26},
    6: {"hp": 1174, "atk": 199, "def": 105, "dodge": 29, "k_s": 210, "boss_hp": 1720, "boss_atk": 201, "boss_def": 94, "boss_acc": 29},
    5: {"hp": 1503, "atk": 255, "def": 134, "dodge": 32, "k_s": 268, "boss_hp": 2202, "boss_atk": 258, "boss_def": 121, "boss_acc": 32},
    4: {"hp": 1924, "atk": 326, "def": 172, "dodge": 35, "k_s": 344, "boss_hp": 2818, "boss_atk": 330, "boss_def": 155, "boss_acc": 35},
    3: {"hp": 2463, "atk": 418, "def": 220, "dodge": 38, "k_s": 440, "boss_hp": 3607, "boss_atk": 422, "boss_def": 198, "boss_acc": 38},
    2: {"hp": 3153, "atk": 535, "def": 281, "dodge": 41, "k_s": 563, "boss_hp": 4617, "boss_atk": 540, "boss_def": 254, "boss_acc": 41},
    1: {"hp": 4035, "atk": 685, "def": 360, "dodge": 44, "k_s": 721, "boss_hp": 5910, "boss_atk": 692, "boss_def": 324, "boss_acc": 44},
    0: {"hp": 5165, "atk": 876, "def": 461, "dodge": 47, "k_s": 922, "boss_hp": 7565, "boss_atk": 885, "boss_def": 415, "boss_acc": 47},
}

TOUGHNESS_BY_PARTY: dict[int, int] = {1: 8, 2: 15, 3: 22}
SEALS_NORMAL_BY_PARTY: dict[int, int] = {1: 2, 2: 4, 3: 6}
SEALS_CLIMAX_BY_PARTY: dict[int, int] = {1: 3, 2: 6, 3: 9}
SPLASH_RATIO_BY_PARTY: dict[int, float] = {1: 0.0, 2: 0.40, 3: 0.65}

# Intermediate sequences (8, 6, 4, 2, 1) grant +3% passive efficiency per step above the milestone.
INTERMEDIATE_BONUS_BY_SEQ: dict[int, int] = {
    9: 0,
    8: 3,
    7: 0,
    6: 3,
    5: 0,
    4: 3,
    3: 0,
    2: 3,
    1: 6,
    0: 0,
}


@dataclass(frozen=True)
class BossDef:
    id: str
    tier: int  # 1, 2, or 3
    name: str
    subtitle: str
    min_recommended_seq: int  # Highest sequence number (weakest, e.g. 9)
    max_recommended_seq: int  # Lowest sequence number (strongest, e.g. 7)
    default_sync_seq: int
    image_filename: str
    fee_config_key: str
    enable_config_key: str
    default_fee: int
    exp_reward: int
    hp_mult: float
    atk_mult: float
    def_mult: float
    phase_colors: tuple[int, ...]
    phase_gate_pct: int  # 0 if none, e.g. 35 for Boss 3 Demigod phase gate
    lore: str
    counter_tips: tuple[str, ...]

    @property
    def image_path(self) -> Path:
        return BOSS_ASSET_DIR / self.image_filename


BOSS_DEFS: dict[str, BossDef] = {
    "nightwatcher": BossDef(
        id="nightwatcher",
        tier=1,
        name="Kẻ Thâu Đêm Mất Khống Chế",
        subtitle="Danh Sách 9 - 7 • Di Cảnh Phố Đèn Hơi Nước",
        min_recommended_seq=9,
        max_recommended_seq=7,
        default_sync_seq=7,
        image_filename="boss1_nightwatcher.jpg",
        fee_config_key="fee_boss_1",
        enable_config_key="boss_1_enabled",
        default_fee=400,
        exp_reward=150,
        hp_mult=1.00,
        atk_mult=1.00,
        def_mult=1.00,
        phase_colors=(0x9B93C9, 0xC96E6E),
        phase_gate_pct=0,
        lore=(
            "Một cựu Thanh Tra Trực Đêm gục ngã trước tiếng thì thầm dưới ánh đèn đồng thau nứt vỡ. "
            "Chiếc áo măng-tô đen rách toạc hóa thành lưỡi hái bóng tối và xiềng xích trói linh hồn."
        ),
        counter_tips=(
            "[PHÁ GIÁP: BỔ DỌC] ra đòn chậm (-40 Chính xác): chọn [Né Tránh] để phản kích 1.25x ATK.",
            "[QUÉT RỘNG: XIỀNG XÍCH] đánh 3 hit gây Choáng: chọn [Phòng Thủ] để miễn Choáng và nạp Trữ Lực.",
            "Khi máu dưới 45%, Boss gồng [TỤ LỰC: BÀI THƠ ÁC MỘNG]: cả đội dồn [Tấn Công] phá Ấn Nghi Thức.",
        ),
    ),
    "mirror_parasite": BossDef(
        id="mirror_parasite",
        tier=2,
        name="Thực Thể Ký Sinh Gương Vỡ",
        subtitle="Danh Sách 6 - 4 • Hành Lang Kính Thánh Đường",
        min_recommended_seq=6,
        max_recommended_seq=4,
        default_sync_seq=5,
        image_filename="boss2_mirror.jpg",
        fee_config_key="fee_boss_2",
        enable_config_key="boss_2_enabled",
        default_fee=1000,
        exp_reward=280,
        hp_mult=1.05,
        atk_mult=1.00,
        def_mult=1.10,
        phase_colors=(0x8CB4D8, 0xC484A0),
        phase_gate_pct=0,
        lore=(
            "Tấm gương bạc cổ trong thánh đường sụp đổ chứa đựng vô số bàn tay linh thể và dây rối ký sinh. "
            "Mọi đòn đánh mù quáng vào mặt gương đều bị dội ngược thành mảnh kính cắt xé kẻ tấn công."
        ),
        counter_tips=(
            "Pha 1 mỗi 3 vòng dựng [ÁM ẢNH: GƯƠNG GAI PHẢN XẠ] dội 60% sát thương của người bấm [Tấn Công]: hãy bấm [Phòng Thủ] nạp Trữ Lực.",
            "Pha 2 (< 50% HP) chỉ mặt thành viên thấp máu nhất bằng [PHÁ GIÁP: KÝ SINH TỬ HUYỆT]: người bị gọi tên bấm [Né Tránh], đồng đội bấm [Phòng Thủ] đỡ hộ.",
        ),
    ),
    "void_arbiter": BossDef(
        id="void_arbiter",
        tier=3,
        name="Thẩm Phán Sương Mù Hư Không",
        subtitle="Danh Sách 3 - 0 (Bán Thần) • Tòa Án Trên Biển Sương Xám",
        min_recommended_seq=3,
        max_recommended_seq=0,
        default_sync_seq=3,
        image_filename="boss3_arbiter.jpg",
        fee_config_key="fee_boss_3",
        enable_config_key="boss_3_enabled",
        default_fee=2500,
        exp_reward=450,
        hp_mult=1.08,
        atk_mult=1.06,
        def_mult=1.05,
        phase_colors=(0x7BA7CC, 0xD4AF6A, 0xCE7878),
        phase_gate_pct=35,
        lore=(
            "Thực thể Bán Thần không mặt khoác trường bào phán quan lơ lửng trên biển sương mù hư không. "
            "Cán cân đồng và búa sét trong tay nó áp đặt các Sắc Lệnh Cấm trực tiếp lên quy tắc chiến đấu."
        ),
        counter_tips=(
            "Pha 2 (65% -> 35% HP) ban hành Sắc Lệnh: gặp [Cấm Bạo Lực] hãy ưu tiên [Né Tránh] lấy Phản kích x2; gặp [Cấm Lẩn Trốn] hãy bấm [Phòng Thủ] nhận thẳng 2 Trữ Lực.",
            "Có Khóa Chuyển Pha tại 35% HP (giảm 75% sát thương tràn qua mốc 35%).",
            "Pha 3 (< 35% HP) dựng [TỤ LỰC: XỬ QUYẾT HƯ KHÔNG] (Ấn 3/6/9): đem Trữ Lực xả vỡ Ấn trong 1 vòng để làm Boss sập giáp DEF = 0.",
        ),
    ),
}

BOSS_ORDER: tuple[str, ...] = ("nightwatcher", "mirror_parasite", "void_arbiter")


def get_boss_def(boss_id: str | None) -> BossDef | None:
    if not boss_id:
        return None
    return BOSS_DEFS.get(str(boss_id).strip().lower())


def pick_recommended_boss_for_seq(sequence_num: int) -> BossDef:
    if sequence_num <= 3:
        return BOSS_DEFS["void_arbiter"]
    if sequence_num <= 6:
        return BOSS_DEFS["mirror_parasite"]
    return BOSS_DEFS["nightwatcher"]


def clamp_sync_seq_for_boss(boss: BossDef, host_seq: int) -> int:
    """Clamp combat sync sequence into the Boss's designed Sequence bracket so stats stay balanced."""
    # Note: Sequence 9 is weaker (higher integer), Sequence 0 is stronger (lower integer).
    return max(boss.max_recommended_seq, min(boss.min_recommended_seq, int(host_seq)))


# 35 Passive Milestones across the 7 Beyonder Pathways (unlocked when player_seq <= milestone_seq).
PATHWAY_PASSIVES: dict[str, list[dict[str, Any]]] = {
    "fool": [
        {"seq": 9, "code": "fool_9", "name": "Linh Cảm", "desc": "+8% tỉ lệ Né trước [PHÁ GIÁP]; lần né hụt đầu tiên giảm phạt từ 1.15x xuống 0.75x."},
        {"seq": 7, "code": "fool_7", "name": "Hình Nhân Giấy", "desc": "Đầu trận & khi phá Định Lực nhận 1 Hình Nhân (tối đa 2); Né hụt tự đốt Hình Nhân biến thành Né thành công và vẫn Phản kích."},
        {"seq": 5, "code": "fool_5", "name": "Dây Linh Thể", "desc": "Né thành công gắn 1 Dây lên Boss (tối đa 3): mỗi tầng -5% ATK Boss và +8% DMG toàn đội."},
        {"seq": 3, "code": "fool_3", "name": "Hình Chiếu Lịch Sử", "desc": "Bấm Phòng Thủ khi đang có 2 Trữ Lực gọi bóng lịch sử tự đánh 0.75x ATK mà không tốn Trữ Lực."},
        {"seq": 0, "code": "fool_0", "name": "Ngu Hóa", "desc": "1 lần/trận trước [THẢM HỌA] hoặc đòn chí tử: hạ sát thương đòn đó xuống 0.30x và dội 4 phá Định Lực."},
    ],
    "door": [
        {"seq": 9, "code": "door_9", "name": "Xuyên Tường", "desc": "Phạt Mỏi Né liên tiếp giảm một nửa, từ -25% xuống -12% mỗi vòng."},
        {"seq": 7, "code": "door_7", "name": "Ghi Chép", "desc": "Đồng đội Crit/Phản kích (hoặc mỗi 2 vòng khi Solo) tích 1 Ấn; đòn Tấn Công kế chém thêm 0.45x ATK."},
        {"seq": 5, "code": "door_5", "name": "Lưu Đày Chớp Nhoáng", "desc": "Né thành công kéo đồng đội %HP thấp nhất vào khe nứt, giảm 30% DMG người đó nhận trong vòng."},
        {"seq": 3, "code": "door_3", "name": "Trùng Điệp Môn", "desc": "Phản Kích sau khi Né đánh 2 lần (2 x 0.60x ATK) và phá tổng cộng 3 Định Lực."},
        {"seq": 0, "code": "door_0", "name": "Vạn Môn Chi Chủ", "desc": "Mỗi 4 vòng mở Cổng Tinh Giới 1 vòng: xóa sạch Mỏi Né cả đội và +25% Xuyên giáp (Pen) cho Tấn Công."},
    ],
    "error": [
        {"seq": 9, "code": "error_9", "name": "Móc Túi", "desc": "Đòn Tấn Công Chí mạng cướp 6% DEF của Boss chuyển sang bản thân trong 2 vòng (trần 18%)."},
        {"seq": 7, "code": "error_7", "name": "Khai Thác Lỗ Hổng", "desc": "Khi Boss vỡ Định Lực hoặc đánh trượt bất kỳ ai, đòn Tấn Công kế tiếp 100% Chí mạng."},
        {"seq": 5, "code": "error_5", "name": "Đánh Cắp Ý Đồ", "desc": "Phòng Thủ trước đòn kèm Buff/Ám Ảnh của Boss cướp hiệu ứng biến thành +15% ATK toàn đội trong 2 vòng."},
        {"seq": 3, "code": "error_3", "name": "Ký Sinh Sinh Mệnh", "desc": "Hút máu bằng 20% DMG Chí mạng (trần 12% Max HP/vòng); máu dư truyền sang đồng đội thấp máu nhất."},
        {"seq": 0, "code": "error_0", "name": "Lỗi Thời Gian", "desc": "Tối đa 2 lần/trận khi Boss vỡ Định Lực: kéo dài debuff Suy Yếu (+40% DMG nhận vào) thêm 1 vòng phụ."},
    ],
    "sun": [
        {"seq": 9, "code": "sun_9", "name": "Khúc Ca Dũng Khí", "desc": "Khi bấm Phòng Thủ, toàn đội được cộng +12% ATK ở vòng kế tiếp."},
        {"seq": 7, "code": "sun_7", "name": "Ánh Sáng Ấm", "desc": "Hồi máu khi Phòng Thủ tăng lên 8% Max HP bản thân và lan hồi 5% Max HP cho đồng đội."},
        {"seq": 5, "code": "sun_5", "name": "Thanh Tẩy", "desc": "Phòng Thủ tạo Khiên Thánh Quang (10% Max HP) cho cả đội trong 1 vòng và xóa Choáng/Debuff."},
        {"seq": 3, "code": "sun_3", "name": "Thương Ánh Sáng", "desc": "Tích lượng Khiên/Hồi máu thành Hào Quang; Tấn Công xả thêm tối đa +55% ATK sát thương chuẩn + 1 phá Định Lực."},
        {"seq": 0, "code": "sun_0", "name": "Chân Dương Vĩnh Hằng", "desc": "+15% DMG toàn đội; 1 lần/trận cứu 1 thành viên sắp gục giữ lại ở 15% Max HP kèm Khiên."},
    ],
    "phong_phap": [
        {"seq": 9, "code": "pp_9", "name": "Gieo Xúc Xắc", "desc": "Mỗi đòn Tấn Công tích 1 tầng Xúc Xắc (tối đa 3), mỗi tầng cộng +6% Tỉ lệ Chí mạng."},
        {"seq": 7, "code": "pp_7", "name": "Đòn Bẩy Vốn", "desc": "Luôn ra đòn đầu tiên ở Khung 0; khi Né thành công nhận thêm +1 tầng Trữ Lực."},
        {"seq": 5, "code": "pp_5", "name": "Tất Tay Đa Cấp", "desc": "Đủ 3 tầng Xúc Xắc, đòn Tấn Công kế nổ thêm 0.55x ATK xuyên 40% DEF và phá +1 Định Lực."},
        {"seq": 3, "code": "pp_3", "name": "Thanh Khoản Cá Mập", "desc": "Sát thương Chí mạng tăng từ 1.50x lên 1.75x; mỗi cú Crit bắn thêm 0.20x ATK xuyên giáp."},
        {"seq": 0, "code": "pp_0", "name": "Phán Quyết Tư Bản", "desc": "Mỗi khi đồng đội phá Định Lực hoặc Phản kích, giáng đòn truy thu 0.35x ATK (tối đa 2 lần/vòng)."},
    ],
    "thong_tri_vn": [
        {"seq": 9, "code": "tt_9", "name": "Nhắc Nhở Hành Chính", "desc": "Khi Phòng Thủ, Che Chắn đỡ hộ đồng đội tăng từ 25% lên 35%, phần sát thương đỡ hộ giảm thêm 20%."},
        {"seq": 7, "code": "tt_7", "name": "Biên Bản Tạm Giữ", "desc": "Đòn đơn làm mất > 25% Max HP bị treo trả góp 40% sát thương chia 2 vòng sau; Phòng Thủ xóa nửa nợ còn lại."},
        {"seq": 5, "code": "tt_5", "name": "Đồng Thanh Hiệp Lực", "desc": "Co-op chọn 3 nút khác nhau hoặc cùng Tấn Công lúc Boss vỡ Định Lực: đội +18% DMG (Solo: +12% ATK & DEF)."},
        {"seq": 3, "code": "tt_3", "name": "Lệnh Giới Nghiêm", "desc": "Mỗi 3 vòng khi Phòng Thủ, đóng dấu Đình Chỉ giảm 20% DMG đòn kế của Boss."},
        {"seq": 0, "code": "tt_0", "name": "Chỉ Thị Tối Cao", "desc": "Chia sẻ 20% hiệu lực Trữ Lực khi Phòng Thủ; sống qua [THẢM HỌA] hoặc phá [TỤ LỰC] hồi 12% HP + 1 Trữ Lực toàn đội."},
    ],
    "com_chuot": [
        {"seq": 9, "code": "cc_9", "name": "Vét Cơm Chuột", "desc": "Mỗi lần Phòng Thủ hoặc Né nhặt 1 Hạt Cơm (tối đa 4); Tấn Công ăn hết hồi 3% Max HP & +12% DMG mỗi hạt."},
        {"seq": 7, "code": "cc_7", "name": "Gặm Nhấm Dây Mạng", "desc": "Tấn Công & Phản kích gắn độc Gặm Nhấm (tối đa 4 tầng, 2 vòng): cuối vòng rút 0.18x ATK/tầng xuyên 50% DEF."},
        {"seq": 5, "code": "cc_5", "name": "Tay Càng Gầy Đánh Càng Hay", "desc": "Mỗi 10% HP đã mất tăng +4% ATK & +3% Né (trần +28% ATK, +21% Né khi dưới 30% máu)."},
        {"seq": 3, "code": "cc_3", "name": "Truyền Nước Cầm Hơi", "desc": "1 lần/trận chịu đòn chí tử giữ lại 1 HP, miễn sát thương phần còn lại của vòng và nạp đầy 4 Hạt Cơm."},
        {"seq": 0, "code": "cc_0", "name": "Cơm Chuột Lão Tổ", "desc": "Trần độc lên 6 tầng; khi Boss vỡ Định Lực kích nổ ngay 100% tổng sát thương độc hiện có mà không mất tầng."},
    ],
}


def get_unlocked_passives(pathway_id: str, sequence_num: int) -> list[dict[str, Any]]:
    entries = PATHWAY_PASSIVES.get(pathway_id, [])
    return [item for item in entries if int(sequence_num) <= int(item["seq"])]


def has_passive(pathway_id: str, sequence_num: int, milestone_seq: int) -> bool:
    return pathway_id in PATHWAY_PASSIVES and int(sequence_num) <= int(milestone_seq)
