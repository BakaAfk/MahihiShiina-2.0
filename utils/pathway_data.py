"""Mundane Jobs & Secret Beyonder Pathway (Quỷ Bí Chi Chủ) data and balanced math.

All 7 jobs share identical base /work pay; each job has its own funny /work flavor
scenarios and secretly grants +2% drop chance to its related Pathway.
All 7 Pathways share identical Sequence 9 -> 0 breakthrough caps and /work bonuses.
"""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any

# Balanced Sequence progression: 9 (lowest) down to 0 (True God / Chân Thần).
# max_breakthrough_pct: max success chance when advancing TO this sequence at 100% digestion.
SEQUENCE_RULES: dict[int, dict[str, Any]] = {
    9: {"work_bonus_pct": 5, "materials_needed": 1, "max_breakthrough_pct": 100, "tier_label": "Phi Phàm Nhân"},
    8: {"work_bonus_pct": 10, "materials_needed": 1, "max_breakthrough_pct": 100, "tier_label": "Phi Phàm Nhân"},
    7: {"work_bonus_pct": 16, "materials_needed": 1, "max_breakthrough_pct": 85, "tier_label": "Phi Phàm Nhân (Trung Vị)"},
    6: {"work_bonus_pct": 22, "materials_needed": 1, "max_breakthrough_pct": 75, "tier_label": "Phi Phàm Nhân (Trung Vị)"},
    5: {"work_bonus_pct": 30, "materials_needed": 1, "max_breakthrough_pct": 65, "tier_label": "Phi Phàm Nhân (Cao Vị)"},
    4: {"work_bonus_pct": 40, "materials_needed": 2, "max_breakthrough_pct": 55, "tier_label": "Bán Thần"},
    3: {"work_bonus_pct": 52, "materials_needed": 2, "max_breakthrough_pct": 45, "tier_label": "Bán Thần"},
    2: {"work_bonus_pct": 65, "materials_needed": 2, "max_breakthrough_pct": 35, "tier_label": "Thiên Sứ"},
    1: {"work_bonus_pct": 80, "materials_needed": 3, "max_breakthrough_pct": 25, "tier_label": "Thiên Sứ"},
    0: {"work_bonus_pct": 100, "materials_needed": 3, "max_breakthrough_pct": 15, "tier_label": "Chân Thần"},
}

# Drop rate & digestion constants (giảm 5 lần theo bản cân bằng Đợt 1)
LOTM_GROUP_DROP_CHANCE = 0.03        # 3% total across the 4 LOTM pathways (mortal)
SPECIAL_GROUP_DROP_CHANCE = 0.02     # 2% total across the special pathways (mortal)
AFFINITY_DROP_BONUS = 0.004          # +0.4% bonus for the pathway linked to current job

BEYONDER_LOTM_DROP_CHANCE = 0.01     # 1% after drinking a potion
BEYONDER_SPECIAL_DROP_CHANCE = 0.006 # 0.6% after drinking a potion
BEYONDER_AFFINITY_BONUS = 0.002      # +0.2% affinity bonus after drinking a potion

POTION_PITY_WORKS = 200              # Guaranteed potion drop on 200th /work
DIGESTION_TRIGGER_CHANCE = 0.044     # 4.4% chance /work triggers potion digestion (giảm 5x)
DIGESTION_GAIN_MIN = 20
DIGESTION_GAIN_MAX = 30
MATERIAL_DROP_CHANCE = 0.024         # 2.4% chance /work drops a Beyonder Characteristic (giảm 5x)
MATERIAL_PITY_WORKS = 40             # Guaranteed characteristic every 40 works
LOSE_CONTROL_DIGESTION_PENALTY = 20  # Lose 20% digestion on failed breakthrough

# Hiệu ứng chuyên biệt cho từng Con Đường theo Danh Sách (index 0 = DS 9, ..., index 9 = DS 0)
PATHWAY_EFFECT_TABLES: dict[str, dict[str, tuple[float, ...]]] = {
    "fool": {
        "exp_bonus_pct": (10, 16, 24, 30, 40, 50, 60, 70, 80, 100),
    },
    "door": {
        "pet_exp_bonus_pct": (10, 16, 24, 30, 40, 50, 60, 70, 80, 100),
    },
    "error": {
        "pet_gacha_epic_add_pct": (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0),
        "pet_gacha_leg_add_pct": (0.15, 0.30, 0.45, 0.60, 0.80, 1.00, 1.20, 1.45, 1.70, 2.00),
        "pet_gacha_mythic_add_pct": (0.02, 0.05, 0.08, 0.12, 0.16, 0.20, 0.25, 0.30, 0.35, 0.40),
    },
    "sun": {
        "work_bonus_pct": (10, 20, 30, 50, 75, 100, 125, 150, 175, 200),
    },
    "com_chuot": {
        "pve_material_bonus_pct": (5, 10, 15, 20, 25, 30, 35, 40, 45, 50),
    },
    "chung_mat": {
        "cd_stamina_refund_pct": (5, 6, 8, 9, 11, 13, 15, 18, 21, 25),
    },
    "oldest_dream": {
        "story_amp_pct": (3, 5, 7, 10, 13, 16, 20, 25, 30, 35),
    },
    # Hai con đường special cũ giữ nguyên thưởng /work chuẩn của SEQUENCE_RULES
    "phong_phap": {
        "work_bonus_pct": (5, 10, 16, 22, 30, 40, 52, 65, 80, 100),
    },
    "thong_tri_vn": {
        "work_bonus_pct": (5, 10, 16, 22, 30, 40, 52, 65, 80, 100),
    },
}

FIRST_DISCOVERY_LORE = (
    "**Bí Mật Thế Giới Phi Phàm**\n"
    "Bạn vừa chạm vào một vật phẩm không thuộc về thế giới người thường. "
    "Thông điệp này **chỉ một mình bạn nhìn thấy**.\n\n"
    "Thế giới tồn tại những **Con Đường Thành Thần** đi ngược từ **Danh Sách 9** lên **Danh Sách 0**:\n"
    "- **Danh Sách 9, 8, 7, 6, 5:** Phi Phàm Nhân\n"
    "- **Danh Sách 4, 3:** Bán Thần\n"
    "- **Danh Sách 2, 1:** Thiên Sứ\n"
    "- **Danh Sách 0:** Chân Thần\n\n"
    "Uống Ma Dược sẽ khiến bạn trở thành **Phi Phàm Nhân** (hiện trong `/balance`) và tăng thưởng `/work` theo Danh Sách. "
    "Hoặc bạn có thể **cất vào kho** để chờ đợi con đường khác."
)


@dataclass(frozen=True)
class PathwayDef:
    id: str
    name: str
    group: str  # "lotm" | "special"
    emoji: str
    potion_item_name: str
    characteristic_name: str
    # Index 0 = Seq 9, Index 9 = Seq 0
    sequences: tuple[str, str, str, str, str, str, str, str, str, str]

    def sequence_name(self, seq: int) -> str:
        if seq < 0 or seq > 9:
            return "Người Thường"
        return self.sequences[9 - seq]


@dataclass(frozen=True)
class JobDef:
    id: str
    name: str
    emoji: str
    affinity_pathway_id: str
    description: str
    work_scenarios: tuple[str, ...]


PATHWAYS: dict[str, PathwayDef] = {
    "fool": PathwayDef(
        id="fool",
        name="Con Đường Kẻ Khờ (The Fool)",
        group="lotm",
        emoji="🃏",
        potion_item_name="Lá Bài Báng Bổ: Kẻ Khờ",
        characteristic_name="Mảnh Sương Mù Xám",
        sequences=(
            "Chiêm Bốc Gia",
            "Thằng Hề",
            "Ma Thuật Sư",
            "Vô Diện Nhân",
            "Bí Ngẫu Đại Sư",
            "Quỷ Pháp Sư",
            "Học Giả Cổ Đại",
            "Kỳ Tích Sư",
            "Quỷ Bí Thị Giả",
            "Ngu Giả (The Fool)",
        ),
    ),
    "door": PathwayDef(
        id="door",
        name="Con Đường Cánh Cửa (Door)",
        group="lotm",
        emoji="🚪",
        potion_item_name="Chìa Khóa Tinh Giới",
        characteristic_name="Tinh Thể Không Gian",
        sequences=(
            "Học Đồ",
            "Đùa Cợt Sư",
            "Chiêm Tinh Gia",
            "Ký Lục Quan",
            "Lữ Hành Gia",
            "Bí Pháp Sư",
            "Người Du Hành Tinh Giới",
            "Kẻ Đi Lang Thang",
            "Chìa Khóa Vạn Tinh",
            "Cánh Cửa (Door)",
        ),
    ),
    "error": PathwayDef(
        id="error",
        name="Con Đường Sai Lầm (Error)",
        group="lotm",
        emoji="🧐",
        potion_item_name="Chiếc Kính Một Tròng Pha Lê",
        characteristic_name="Mảnh Thời Chi Trùng",
        sequences=(
            "Kẻ Trộm",
            "Kẻ Lừa Đảo",
            "Nhà Giải Mã",
            "Đạo Hỏa Nhân",
            "Đạo Mộng Giả",
            "Ký Sinh Giả",
            "Thầy Dạy Khinh Nhờn",
            "Ngựa Gỗ Thành Troy",
            "Thời Chi Trùng",
            "Sai Lầm (Error)",
        ),
    ),
    "sun": PathwayDef(
        id="sun",
        name="Con Đường Thái Dương (Sun)",
        group="lotm",
        emoji="☀️",
        potion_item_name="Huy Hiệu Nhật Luân Cổ",
        characteristic_name="Tia Sáng Thuần Khiết",
        sequences=(
            "Ca Tụng Giả",
            "Kỳ Quang Nhân",
            "Thái Dương Thần Quan",
            "Công Chứng Viên",
            "Quang Chi Tế Ti",
            "Vô Ám Giả",
            "Chính Nghĩa Phán Quan",
            "Trục Quang Giả",
            "Thuần Bạch Thiên Sứ",
            "Thái Dương (Sun)",
        ),
    ),
    "phong_phap": PathwayDef(
        id="phong_phap",
        name="con đường hậu duệ phong pháp",
        group="special",
        emoji="🎲",
        potion_item_name="Bộ 3 Con Xúc Xắc Bị Nguyền",
        characteristic_name="Hợp Đồng Cầm Cố Đỏ",
        sequences=(
            "gieo 3 con xúc xắc",
            "vay tiền bạn đại học",
            "cho tôi mượn cccd",
            "nhà máy dệt here we go",
            "trả xong nợ gia nhập đa cấp",
            "chiến binh bđs",
            "trader tiền ảo",
            "thánh nhân dạy làm giàu",
            "trương mĩ lan",
            "vin vượng",
        ),
    ),
    "thong_tri_vn": PathwayDef(
        id="thong_tri_vn",
        name="con duong thong tri viet nam",
        group="special",
        emoji="⭐",
        potion_item_name="Tờ Giấy Mời Lên Phường",
        characteristic_name="Con Dấu Đỏ Quyền Lực",
        sequences=(
            "minh huy",
            "công an thử việc",
            "congan gương mẫu",
            "congandanhdan",
            "congan xin",
            "congan xin hon",
            "congan vip",
            "thu truong bo cong",
            "cong an jj do nch la xin hon",
            "to lam",
        ),
    ),
    "com_chuot": PathwayDef(
        id="com_chuot",
        name="con đường thừa kế cơm chuột",
        group="special",
        emoji="🐭",
        potion_item_name="Hộp Cơm Chuột Nửa Đêm",
        characteristic_name="Phiếu Nợ Tiền Net Cổ",
        sequences=(
            "vào net lần đầu",
            "trốn mẹ đi net",
            "trở thanh quytu danh dientu",
            "nhap mon va lo rang",
            "cam net an com chuot",
            "no tien choi net",
            "tung oi hnay tao bi om",
            "bi om phai truyen",
            "tay cang gay danh cang hay",
            "com chuot lao to",
        ),
    ),
    "chung_mat": PathwayDef(
        id="chung_mat",
        name="Con Đường Chung Mạt",
        group="special",
        emoji="⏳",
        potion_item_name="Di Vật Chung Mạt",
        characteristic_name="Mảnh Vỡ Thời Không",
        sequences=(
            "Hạt giống sinh mệnh",
            "Mầm non ký ức",
            "Cánh hoa vạn sắc",
            "Linh thể vô tức",
            "Hành giả vận mệnh",
            "Tiên phong điềm báo",
            "Khách viếng tang lễ",
            "Lệnh sứ tuyệt diệt",
            "Ngụy thần chi chủ",
            "Chung mạt quân vương",
        ),
    ),
    "oldest_dream": PathwayDef(
        id="oldest_dream",
        name="Con Đường ■■",
        group="special",
        emoji="🌌",
        potion_item_name="Trang Sách Kịch Bản Cổ",
        characteristic_name="Mảnh Ký Ức Tinh Tú",
        sequences=(
            "Hóa thân",
            "Người sống sót của kịch bản",
            "Tinh tọa",
            "Vua của thế giới không ngai",
            "Thảm họa",
            "Chòm sao thần thoại",
            "Vua Dokkaebi",
            "Kẻ hành hương ngày tận thế",
            "Mưu lược gia thần bí",
            "Oldest Dream",
        ),
    ),
}

LOTM_PATHWAY_IDS: tuple[str, ...] = ("fool", "door", "error", "sun")
SPECIAL_PATHWAY_IDS: tuple[str, ...] = ("phong_phap", "thong_tri_vn", "com_chuot", "chung_mat", "oldest_dream")
PATHWAY_ORDER: tuple[str, ...] = LOTM_PATHWAY_IDS + SPECIAL_PATHWAY_IDS

# Note: descriptions stay 100% mundane to keep Beyonder Pathways completely secret!
JOBS: dict[str, JobDef] = {
    "scammer": JobDef(
        id="scammer",
        name="sì cam mơ",
        emoji="🎭",
        affinity_pathway_id="error",
        description="Bán khóa học làm giàu, chốt đơn online và gửi link lạ khắp cõi mạng.",
        work_scenarios=(
            "gửi tin nhắn 'chúc mừng bạn trúng SH' nhưng bị đối phương chửi ngược",
            "bán khóa học 'tự do tài chính sau 3 ngày' chốt được 2 đơn",
            "mở shop bán SSD 2TB giá 99k giao về toàn USB 8GB độ vỏ",
            "tư vấn đầu tư tiền ảo lãi 500% một tuần trong group chat",
            "giả làm tổng đài chăm sóc khách hàng nhưng quên tắt tiếng gà gáy phía sau",
        ),
    ),
    "congan": JobDef(
        id="congan",
        name="congan",
        emoji="🚓",
        affinity_pathway_id="thong_tri_vn",
        description="Đứng chốt kiểm tra giấy tờ, tuần tra khu phố và xử lý hồ sơ.",
        work_scenarios=(
            "đứng chốt kiểm tra giấy tờ xe giữa trưa nắng 40 độ",
            "nhắc nhở thanh niên chạy xe không gương quay đầu trong hòa bình",
            "ngồi gõ biên bản nhanh hơn cả tuyển thủ Esport",
            "đi tuần tra khu phố dẹp gọn hội đá bóng dưới lòng đường",
            "kiểm tra CCCD gắn chip cho cả xóm từ sáng đến chiều",
        ),
    ),
    "codat": JobDef(
        id="codat",
        name="cò đất",
        emoji="🏘️",
        affinity_pathway_id="phong_phap",
        description="Dẫn khách đi xem đất nền, phân lô bán nền và chốt kèo bất động sản.",
        work_scenarios=(
            "dẫn khách xem lô đất 'mặt tiền đường lớn' nhưng đang là ruộng lúa",
            "hô hào 'chốt ngay hôm nay không mai tăng gấp đôi' giữa trưa nắng",
            "ngồi quán trà đá vẽ sơ đồ phân lô bán nền như chuyên gia tài chính",
            "chốt thành công 1 lô đất ven đô và tự thưởng ly cà phê sữa đá",
            "livestream giới thiệu biệt thự view sông (thực ra là view mương thoát nước)",
        ),
    ),
    "it96": JobDef(
        id="it96",
        name="it sinh năm 96",
        emoji="💻",
        affinity_pathway_id="door",
        description="Vua của mọi nghề, fix bug xuyên đêm và uống cà phê thay nước.",
        work_scenarios=(
            "fix được 1 bug thì đẻ ra thêm 4 bug mới",
            "copy code trên mạng về chạy được mà không hiểu tại sao",
            "ngồi debug 3 tiếng hóa ra thiếu đúng một dấu chấm phẩy",
            "deploy code lên server chiều thứ 6 rồi tắt điện thoại đi ngủ",
            "kể chuyện 'học Bách Khoa cơ khí sinh năm 96 chuyển sang làm IT'",
        ),
    ),
    "trongloan": JobDef(
        id="trongloan",
        name="nhân viên trọng loan",
        emoji="🏢",
        affinity_pathway_id="fool",
        description="Làm thuê chăm chỉ dưới trướng Thái tử Trọng Loan kiếm lương qua ngày.",
        work_scenarios=(
            "làm thuê cho Thái tử Trọng Loan từ sáng tới tối mịt",
            "bưng trà rót nước cho sếp Trọng Loan được bo thêm tiền lẻ",
            "chạy việc vặt khắp công ty Trọng Loan không kịp thở",
            "ngồi trực quầy cho Trọng Loan nhưng ngủ gật mất 2 tiếng",
            "tăng ca xuyên đêm ở văn phòng Trọng Loan ăn mì tôm trừ bữa",
        ),
    ),
    "cacchau": JobDef(
        id="cacchau",
        name="cac chau an nhieu lam",
        emoji="🍚",
        affinity_pathway_id="sun",
        description="Nấu cơm, múc canh và lo chuyện ăn uống cho các cháu khắp xóm.",
        work_scenarios=(
            "nấu một nồi cơm siêu to khổng lồ vì các cháu ăn nhiều lắm",
            "đứng múc canh mỏi cả tay mà các cháu vẫn xin thêm bát nữa",
            "đi chợ sáng sớm mua đồ ăn cho các cháu ăn lấy sức",
            "chiên 50 cái trứng ốp la nhưng cháy mất 3 cái vẫn bán được",
            "dọn rửa cả núi bát đũa sau bữa ăn của các cháu",
        ),
    ),
    "dunggay": JobDef(
        id="dunggay",
        name="quan net dũng gầy",
        emoji="🖥️",
        affinity_pathway_id="com_chuot",
        description="Trông quán net, nạp giờ chơi và bưng cơm rang cho anh em cày đêm.",
        work_scenarios=(
            "nạp 10k giờ chơi cho khách ngồi cày rank tới sáng ở quán net Dũng Gầy",
            "bưng dĩa cơm rang dưa bò nóng hổi ra máy số 14",
            "đi khởi động lại cục mạng vì cả quán net đang gào lên lag quá",
            "ghi sổ nợ tiền net cho mấy anh em quen mặt cuối tháng trả",
            "lau bàn phím dính nước ngọt sau ca đêm ở quán net Dũng Gầy",
        ),
    ),
}

JOB_ORDER: tuple[str, ...] = (
    "scammer",
    "congan",
    "codat",
    "it96",
    "trongloan",
    "cacchau",
    "dunggay",
)


def get_job_def(job_id: str | None) -> JobDef | None:
    if not job_id:
        return None
    return JOBS.get(str(job_id).strip().lower())


def get_pathway_def(pathway_id: str | None) -> PathwayDef | None:
    if not pathway_id:
        return None
    return PATHWAYS.get(str(pathway_id).strip().lower())


def get_pathway_effects(pathway_id: str | None, sequence_num: int | None) -> dict[str, float]:
    """Trả về dict hiệu ứng chuyên biệt cho Con Đường tại Danh Sách `sequence_num`."""
    pdef = get_pathway_def(pathway_id)
    if pdef is None or sequence_num is None or sequence_num < 0 or sequence_num > 9:
        return {}
    idx = 9 - int(sequence_num)
    table = PATHWAY_EFFECT_TABLES.get(pdef.id, {})
    return {k: vals[idx] for k, vals in table.items()}


def format_pathway_effect_summary(pathway_id: str | None, sequence_num: int | None) -> str:
    """Mô tả ngắn gọn hiệu ứng của Con Đường tại Danh Sách hiện tại."""
    eff = get_pathway_effects(pathway_id, sequence_num)
    if not eff:
        return "Không có hiệu ứng"
    if "work_bonus_pct" in eff:
        return f"+{int(eff['work_bonus_pct'])}% thưởng /work"
    if "exp_bonus_pct" in eff:
        return f"+{int(eff['exp_bonus_pct'])}% Tu Vi nhận được"
    if "pet_exp_bonus_pct" in eff:
        return f"+{int(eff['pet_exp_bonus_pct'])}% EXP Companion"
    if "pet_gacha_mythic_add_pct" in eff:
        return (
            f"Gacha Companion: +{eff['pet_gacha_epic_add_pct']:.1f}% Epic, "
            f"+{eff['pet_gacha_leg_add_pct']:.2f}% Leg, "
            f"+{eff['pet_gacha_mythic_add_pct']:.2f}% Mythic"
        )
    if "pve_material_bonus_pct" in eff:
        return f"+{int(eff['pve_material_bonus_pct'])}% nguyên liệu PvE (Linh Trần, Huyền Thiết, Linh Văn Trần)"
    if "cd_stamina_refund_pct" in eff:
        return f"{int(eff['cd_stamina_refund_pct'])}% tỉ lệ hoàn cooldown work/rob/id steal hoặc hoàn Linh Lực PvE"
    if "story_amp_pct" in eff:
        return f"+{int(eff['story_amp_pct'])}% cường hóa hiệu ứng Câu Chuyện"
    return "Không có hiệu ứng"


def aggregate_pathway_effects(
    active_pathway_id: str | None,
    active_sequence: int | None,
    *,
    has_all_paths_seq3: bool = False,
) -> dict[str, float]:
    """Tổng hợp hiệu ứng Con Đường đang kích hoạt (gộp thêm buff DS 3 mọi đường nếu có Chân Vương Của Vạn Lối)."""
    totals: dict[str, float] = {
        "work_bonus_pct": 0.0,
        "exp_bonus_pct": 0.0,
        "pet_exp_bonus_pct": 0.0,
        "pet_gacha_epic_add_pct": 0.0,
        "pet_gacha_leg_add_pct": 0.0,
        "pet_gacha_mythic_add_pct": 0.0,
        "pve_material_bonus_pct": 0.0,
        "cd_stamina_refund_pct": 0.0,
        "story_amp_pct": 0.0,
    }
    if has_all_paths_seq3:
        # Nhận buff Danh Sách 3 của tất cả mọi con đường; với đường đang chọn, lấy mức cao hơn giữa DS hiện tại và DS 3
        for pid in PATHWAY_ORDER:
            seq_use = 3
            if active_pathway_id == pid and active_sequence is not None and active_sequence < 3:
                seq_use = int(active_sequence)
            eff = get_pathway_effects(pid, seq_use)
            for k, v in eff.items():
                if k == "work_bonus_pct":
                    # Tránh cộng chồng 3 đường work (sun + 2 đường cũ) vượt mức: lấy giá trị cao nhất cho work_bonus_pct
                    totals[k] = max(totals[k], float(v))
                elif k in totals:
                    totals[k] = max(totals[k], float(v))
    elif active_pathway_id and active_sequence is not None:
        eff = get_pathway_effects(active_pathway_id, active_sequence)
        for k, v in eff.items():
            if k in totals:
                totals[k] = float(v)
    return totals


def get_sequence_info(pathway_id: str | None, sequence_num: int | None) -> dict[str, Any]:
    """Return balanced sequence metadata for a player (mortal if pathway_id is None)."""
    pdef = get_pathway_def(pathway_id)
    if pdef is None or sequence_num is None or sequence_num < 0 or sequence_num > 9:
        return {
            "is_beyonder": False,
            "pathway_id": None,
            "pathway_name": "Người Thường",
            "pathway_emoji": "🧑",
            "sequence": None,
            "sequence_label": "Người Thường",
            "sequence_name": "Chưa thức tỉnh",
            "tier_label": "Phàm Nhân",
            "work_bonus_pct": 0,
            "effects": {},
            "effect_summary": "Không có hiệu ứng",
            "next_sequence": 9,
            "materials_for_next": 1,
            "max_breakthrough_pct": 100,
        }

    seq = int(sequence_num)
    rule = SEQUENCE_RULES[seq]
    next_seq = seq - 1 if seq > 0 else None
    materials_for_next = SEQUENCE_RULES[next_seq]["materials_needed"] if next_seq is not None else 0
    max_bt_pct = SEQUENCE_RULES[next_seq]["max_breakthrough_pct"] if next_seq is not None else 0
    effects = get_pathway_effects(pdef.id, seq)
    return {
        "is_beyonder": True,
        "pathway_id": pdef.id,
        "pathway_name": pdef.name,
        "pathway_emoji": pdef.emoji,
        "sequence": seq,
        "sequence_label": f"Danh Sách {seq}",
        "sequence_name": pdef.sequence_name(seq),
        "tier_label": rule["tier_label"],
        "work_bonus_pct": int(effects.get("work_bonus_pct", 0)),
        "effects": effects,
        "effect_summary": format_pathway_effect_summary(pdef.id, seq),
        "next_sequence": next_seq,
        "materials_for_next": materials_for_next,
        "max_breakthrough_pct": max_bt_pct,
    }


def compute_pathway_drop_weights(
    job_id: str | None,
    *,
    is_beyonder: bool = False,
    current_pathway_id: str | None = None,
    lotm_drop_chance: float = LOTM_GROUP_DROP_CHANCE,
    special_drop_chance: float = SPECIAL_GROUP_DROP_CHANCE,
    affinity_drop_bonus: float = AFFINITY_DROP_BONUS,
    beyonder_lotm_drop_chance: float = BEYONDER_LOTM_DROP_CHANCE,
    beyonder_special_drop_chance: float = BEYONDER_SPECIAL_DROP_CHANCE,
    beyonder_affinity_bonus: float = BEYONDER_AFFINITY_BONUS,
) -> dict[str, float]:
    """Return per-pathway absolute drop probability for a single /work."""
    lotm_total = float(beyonder_lotm_drop_chance if is_beyonder else lotm_drop_chance)
    spec_total = float(beyonder_special_drop_chance if is_beyonder else special_drop_chance)
    aff_bonus = float(beyonder_affinity_bonus if is_beyonder else affinity_drop_bonus)

    lotm_ids = [pid for pid in LOTM_PATHWAY_IDS if not (is_beyonder and pid == current_pathway_id)]
    spec_ids = [pid for pid in SPECIAL_PATHWAY_IDS if not (is_beyonder and pid == current_pathway_id)]

    weights: dict[str, float] = {}
    if lotm_ids:
        per_lotm = lotm_total / len(lotm_ids)
        for pid in lotm_ids:
            weights[pid] = per_lotm
    if spec_ids:
        per_spec = spec_total / len(spec_ids)
        for pid in spec_ids:
            weights[pid] = per_spec

    jdef = get_job_def(job_id)
    if jdef is not None and jdef.affinity_pathway_id in weights:
        weights[jdef.affinity_pathway_id] += aff_bonus

    return weights


def roll_pathway_potion_drop(
    job_id: str | None,
    *,
    is_beyonder: bool = False,
    current_pathway_id: str | None = None,
    guaranteed: bool = False,
    lotm_drop_chance: float = LOTM_GROUP_DROP_CHANCE,
    special_drop_chance: float = SPECIAL_GROUP_DROP_CHANCE,
    affinity_drop_bonus: float = AFFINITY_DROP_BONUS,
    beyonder_lotm_drop_chance: float = BEYONDER_LOTM_DROP_CHANCE,
    beyonder_special_drop_chance: float = BEYONDER_SPECIAL_DROP_CHANCE,
    beyonder_affinity_bonus: float = BEYONDER_AFFINITY_BONUS,
    rng: random.Random | None = None,
) -> PathwayDef | None:
    """Roll whether a /work drops a Pathway potion, and which one.

    When `guaranteed=True` (80-work pity), a potion ALWAYS drops, still weighted by
    `compute_pathway_drop_weights` so off-banner ("lệch rate") outcomes remain possible.
    """
    r = rng or random
    weights = compute_pathway_drop_weights(
        job_id,
        is_beyonder=is_beyonder,
        current_pathway_id=current_pathway_id,
        lotm_drop_chance=lotm_drop_chance,
        special_drop_chance=special_drop_chance,
        affinity_drop_bonus=affinity_drop_bonus,
        beyonder_lotm_drop_chance=beyonder_lotm_drop_chance,
        beyonder_special_drop_chance=beyonder_special_drop_chance,
        beyonder_affinity_bonus=beyonder_affinity_bonus,
    )
    total_prob = sum(weights.values())
    if total_prob <= 0:
        return None

    if not guaranteed and r.random() >= total_prob:
        return None

    pick_roll = r.random() * total_prob
    acc = 0.0
    chosen_id = next(iter(weights))
    for pid, w in weights.items():
        acc += w
        if pick_roll <= acc:
            chosen_id = pid
            break
    return PATHWAYS[chosen_id]


def compute_breakthrough_chance(next_seq: int, digestion: int) -> float:
    """Actual breakthrough % = max_breakthrough_pct(next_seq) * (digestion / 100)."""
    rule = SEQUENCE_RULES.get(int(next_seq))
    if not rule:
        return 0.0
    max_pct = float(rule["max_breakthrough_pct"])
    dig = max(0, min(100, int(digestion)))
    return round(max_pct * (dig / 100.0), 2)


def make_digestion_bar(digestion: int, width: int = 12) -> str:
    pct = max(0, min(100, int(digestion)))
    filled = int(round((pct / 100.0) * width))
    return "█" * filled + "░" * (width - filled) + f" {pct}%"
