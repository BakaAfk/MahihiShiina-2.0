"""Static definitions & math for ORV Stories (/story) and Companion Pets (/pet).

Pure Python module (zero `disnake` dependencies) used by `EconomyDB`, combat engine,
economy/casino hooks, and automated unit tests.
"""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any

# ==============================================================================
# 1. ORV STORY / FABLE SYSTEM (HỆ THỐNG CÂU CHUYỆN - TOÀN TRÍ ĐỘC GIẢ)
# ==============================================================================

GRADE_HISTORICAL = 1
GRADE_LEGENDARY = 2
GRADE_MYTH = 3
GRADE_GIANT = 4

STORY_GRADE_META: dict[int, dict[str, Any]] = {
    GRADE_HISTORICAL: {"code": "historical", "name": "Cấp Lịch Sử", "tag": "[Lịch Sử]", "color": 0x60A5FA},
    GRADE_LEGENDARY: {"code": "legendary", "name": "Cấp Huyền Thoại", "tag": "[Huyền Thoại]", "color": 0xA855F7},
    GRADE_MYTH: {"code": "myth", "name": "Cấp Thần Thoại", "tag": "[Thần Thoại]", "color": 0xF59E0B},
    GRADE_GIANT: {"code": "giant", "name": "Câu Chuyện Khổng Lồ", "tag": "[Khổng Lồ]", "color": 0xEF4444},
}


@dataclass(frozen=True)
class StoryDef:
    id: str
    name: str
    category: str  # "life" | "casino" | "raid"
    lore_quote: str
    grades: dict[int, dict[str, Any]]  # grade_int -> {"title", "cond", "effect_desc", ...numeric params}

    @property
    def max_grade(self) -> int:
        return max(self.grades.keys())


STORY_DEFS: dict[str, StoryDef] = {
    "rebel_scenario": StoryDef(
        id="rebel_scenario",
        name="Kẻ Phản Kháng Kịch Bản",
        category="life",
        lore_quote="[Câu Chuyện 'Kẻ Phản Kháng Kịch Bản' đang cất tiếng cười nhạo những lối mòn an toàn!]",
        grades={
            1: {
                "title": "Kẻ Xé Nháp Kịch Bản",
                "cond": "Lần đầu chọn [Xé kịch bản!] và vượt qua thành công một Kịch Bản Phụ khi /work.",
                "effect_desc": "Nhân x1.05 thu nhập /work; 15% cơ hội nổ 'Thưởng Vượt Kịch Bản' nhân đôi lương gốc ca làm.",
                "work_mult": 1.05,
                "rebel_proc_chance": 0.15,
                "rebel_digestion": 0,
            },
            2: {
                "title": "Người Đi Ngược Dòng Phố Thị",
                "cond": "Phá vỡ thành công Kịch Bản Phụ ở 4 nghề nghiệp khác nhau.",
                "effect_desc": "Nhân x1.10 thu nhập /work; 22% cơ hội nổ 'Thưởng Vượt Kịch Bản' nhân đôi lương gốc.",
                "work_mult": 1.10,
                "rebel_proc_chance": 0.22,
                "rebel_digestion": 0,
            },
            3: {
                "title": "Bậc Thầy Đóng Vai Nhân Gian",
                "cond": "Phá vỡ thành công Kịch Bản Phụ ở đủ cả 7 nghề nghiệp trên server.",
                "effect_desc": "Nhân x1.16 thu nhập /work; 25% cơ hội nổ 'Thưởng Vượt Kịch Bản' và cộng thêm +3% Tiêu Hóa.",
                "work_mult": 1.16,
                "rebel_proc_chance": 0.25,
                "rebel_digestion": 3,
            },
            4: {
                "title": "Vị Vua Không Ngai Phố Thị",
                "cond": "Đã phá kịch bản đủ 7 nghề VÀ từ chối phong bì hối lộ 5,000 SC trong Kịch Bản Đặc Biệt.",
                "effect_desc": "Nhân x1.25 thu nhập /work; 30% cơ hội nổ 'Thưởng Vượt Kịch Bản' (+3% Tiêu Hóa) & lời dẫn độc quyền.",
                "work_mult": 1.25,
                "rebel_proc_chance": 0.30,
                "rebel_digestion": 3,
            },
        },
    ),
    "abyss_dancer": StoryDef(
        id="abyss_dancer",
        name="Kẻ Khiêu Vũ Trên Bờ Vực Điên Loạn",
        category="life",
        lore_quote="[Câu Chuyện 'Kẻ Khiêu Vũ Trên Bờ Vực Điên Loạn' hưng phấn trước những tiếng thì thầm mất kiểm soát!]",
        grades={
            1: {
                "title": "Uống Cạn Trong Màn Sương",
                "cond": "Đột phá /pathway advance thành công khi Tiêu Hóa < 75%, hoặc thành công ngay sau 1 lần Mất Kiểm Soát.",
                "effect_desc": "Giảm 6% thời gian chờ /work; giảm 5% phạt Tiêu Hóa nếu bị Mất Kiểm Soát.",
                "work_cd_pct": 6,
                "lose_ctrl_save": 5,
                "boss_low_hp_dmg_pct": 0,
                "advance_bonus_pct": 0,
            },
            2: {
                "title": "Cười Trước Tiếng Thì Thầm",
                "cond": "Đột phá Danh Sách thành công khi tỉ lệ hiển thị <= 50% mà không dùng Ấn Hộ Tâm.",
                "effect_desc": "Giảm 10% thời gian chờ /work; trong /boss khi máu dưới 40% đánh đau hơn +10%.",
                "work_cd_pct": 10,
                "lose_ctrl_save": 5,
                "boss_low_hp_dmg_pct": 10,
                "advance_bonus_pct": 0,
            },
            3: {
                "title": "Kẻ Chế Ngự Thần Tính",
                "cond": "Đột phá thành công lên hàng Bán Thần / Thiên Sứ (Danh Sách 4 -> 1) khi tỉ lệ <= 35%.",
                "effect_desc": "Giảm 15% thời gian chờ /work; +5% tỉ lệ /pathway advance & +15% sát thương /boss khi máu dưới 40%.",
                "work_cd_pct": 15,
                "lose_ctrl_save": 8,
                "boss_low_hp_dmg_pct": 15,
                "advance_bonus_pct": 5,
            },
        },
    ),
    "underworld_breaker": StoryDef(
        id="underworld_breaker",
        name="Kẻ Lật Kèo Đế Chế Ngầm",
        category="life",
        lore_quote="[Câu Chuyện 'Kẻ Lật Kèo Đế Chế Ngầm' tỏa ra sát khí của một kẻ từng bước lên từ đáy vực!]",
        grades={
            1: {
                "title": "Thoát Khỏi Bàn Tay Anh Thơ Nụ",
                "cond": "Từ cảnh bị cầm cố CCCD / cháy túi (<100 SC), tự chuộc nợ /id redeem hoặc tự cày lên >= 15,000 SC trong 24h.",
                "effect_desc": "Tăng +10% hạn mức Ngân hàng an toàn; giảm 15% tiền phạt khi /rob thất bại.",
                "bank_cap_pct": 10,
                "rob_fine_reduce_pct": 15,
                "shield_keep_chance": 0.0,
                "rob_reflect_bonus_pct": 0,
            },
            2: {
                "title": "Châu Chấu Đá Xe",
                "cond": "Thực hiện thành công /rob hoặc /id steal nhắm vào Đại Gia giàu gấp >= 10 lần bạn (hoặc phá vỡ Khiên của họ).",
                "effect_desc": "Tăng +18% hạn mức Ngân hàng; Khiên Bảo Vệ có 20% cơ hội không bị vỡ sau khi chặn trộm.",
                "bank_cap_pct": 18,
                "rob_fine_reduce_pct": 20,
                "shield_keep_chance": 0.20,
                "rob_reflect_bonus_pct": 10,
            },
            3: {
                "title": "Bóng Ma Bất Khả Xâm Phạm",
                "cond": "Đã lập kỳ tích 'Châu Chấu Đá Xe' VÀ khiến 3 lượt cướp/trộm nhắm vào bạn bị bật ngược nộp phạt.",
                "effect_desc": "Tăng +25% hạn mức Ngân hàng; Khiên có 35% cơ hội không vỡ khi chặn trộm & phản phạt /rob +25%.",
                "bank_cap_pct": 25,
                "rob_fine_reduce_pct": 25,
                "shield_keep_chance": 0.35,
                "rob_reflect_bonus_pct": 25,
            },
        },
    ),
    "sage_eye": StoryDef(
        id="sage_eye",
        name="Con Ngươi Của Hiền Giả",
        category="casino",
        lore_quote="[Câu Chuyện 'Con Ngươi Của Hiền Giả' nhìn thấu từng tử huyệt ẩn dưới lớp sương mù!]",
        grades={
            1: {
                "title": "Trực Giác Dò Mìn",
                "cond": "Mở sạch toàn bộ ô an toàn trong 1 ván /mines (2–3 bom, mức cược tối thiểu theo cấu hình).",
                "effect_desc": "Khi thắng PvE, cộng thêm +4% tiền lãi (tối đa +600 SC/ván, tiêu hao 10 Điểm Xác Suất).",
                "win_profit_pct": 4,
                "win_cap": 600,
                "prob_cost": 10,
            },
            2: {
                "title": "Thấu Thị Bãi Tử Thần",
                "cond": "Mở sạch toàn bộ ô an toàn trong 1 ván /mines (4–5 bom, đạt mức cược tối thiểu).",
                "effect_desc": "Khi thắng PvE, cộng thêm +8% tiền lãi (tối đa +1,200 SC/ván, tiêu hao 10 Điểm Xác Suất).",
                "win_profit_pct": 8,
                "win_cap": 1200,
                "prob_cost": 10,
            },
            3: {
                "title": "Nhãn Quan Vượt Định Mệnh",
                "cond": "Mở sạch toàn bộ ô an toàn trong 1 ván /mines (6–7 bom, đạt mức cược tối thiểu).",
                "effect_desc": "Khi thắng PvE, cộng thêm +14% tiền lãi (tối đa +2,200 SC/ván, tiêu hao 10 Điểm Xác Suất).",
                "win_profit_pct": 14,
                "win_cap": 2200,
                "prob_cost": 10,
            },
            4: {
                "title": "Con Mắt Của Kẻ Toàn Tri",
                "cond": "Mở sạch toàn bộ ô an toàn trong 1 ván /mines (8–12 bom, đạt mức cược tối thiểu).",
                "effect_desc": "Khi thắng PvE, cộng thêm +22% tiền lãi (tối đa +3,500 SC/ván, tiêu hao 10 Điểm Xác Suất).",
                "win_profit_pct": 22,
                "win_cap": 3500,
                "prob_cost": 10,
            },
        },
    ),
    "lie_eater": StoryDef(
        id="lie_eater",
        name="Kẻ Nuốt Lời Nói Dối",
        category="casino",
        lore_quote="[Câu Chuyện 'Kẻ Nuốt Lời Nói Dối' bóp méo kết quả thất bại thành một trò đùa của vận mệnh!]",
        grades={
            1: {
                "title": "Người Đọc Vị Nhà Cái",
                "cond": "Chơi >= 100 ván Casino chuẩn (cược >= mức tối thiểu, hệ số thắng >= x1.90) đạt tỉ lệ thắng >= 51%.",
                "effect_desc": "Khi thua cược PvE, 25% cơ hội hoàn lại 50% tiền cược (tối đa 1,500 SC, tốn 25 Điểm Xác Suất).",
                "proc_chance": 0.25,
                "refund_pct": 50,
                "refund_cap": 1500,
                "prob_cost": 25,
            },
            2: {
                "title": "Kẻ Cười Trước Bàn Cược",
                "cond": "Chơi >= 100 ván Casino chuẩn (hệ số thắng >= x1.90) đạt tỉ lệ thắng >= 54%.",
                "effect_desc": "Khi thua cược PvE, 35% cơ hội hoàn lại 65% tiền cược (tối đa 2,500 SC, tốn 25 Điểm Xác Suất).",
                "proc_chance": 0.35,
                "refund_pct": 65,
                "refund_cap": 2500,
                "prob_cost": 25,
            },
            3: {
                "title": "Lie Eater — Chúa Tể Xảo Ngôn",
                "cond": "Chơi >= 100 ván Casino chuẩn (hệ số thắng >= x1.90) đạt tỉ lệ thắng >= 58%.",
                "effect_desc": "Khi thua cược PvE, 45% cơ hội hoàn lại 80% tiền cược (tối đa 3,500 SC, tốn 20 Điểm Xác Suất).",
                "proc_chance": 0.45,
                "refund_pct": 80,
                "refund_cap": 3500,
                "prob_cost": 20,
            },
        },
    ),
    "supreme_skill": StoryDef(
        id="supreme_skill",
        name="Thực Lực Tối Thượng",
        category="casino",
        lore_quote="[Câu Chuyện 'Thực Lực Tối Thượng' khẳng định rằng vận may đỉnh cao cũng chính là thực lực!]",
        grades={
            2: {
                "title": "Đôi Tay Chạm Đỉnh 21",
                "cond": "Thắng 2 ván /bj liên tiếp bằng bài Natural Blackjack (cược >= mức tối thiểu).",
                "effect_desc": "Mỗi ngày 2 ván thua Blackjack đầu tiên được hoàn 50% cược (tối đa 2,500 SC, tốn 20 Xác Suất).",
                "daily_bj_saves": 2,
                "bj_refund_pct": 50,
                "bj_refund_cap": 2500,
                "prob_cost": 20,
                "nat_bj_bonus": 0.0,
            },
            3: {
                "title": "Thực Lực Tối Thượng",
                "cond": "Thắng 3 ván /bj liên tiếp bằng bài Natural Blackjack (cược >= mức tối thiểu).",
                "effect_desc": "Mỗi ngày 3 ván thua Blackjack đầu tiên được hoàn 100% cược (tối đa 4,000 SC, tốn 20 Xác Suất) & +0.1x Natural BJ.",
                "daily_bj_saves": 3,
                "bj_refund_pct": 100,
                "bj_refund_cap": 4000,
                "prob_cost": 20,
                "nat_bj_bonus": 0.1,
            },
        },
    ),
    "calamity_ender": StoryDef(
        id="calamity_ender",
        name="Người Chấm Dứt Tai Ương",
        category="raid",
        lore_quote="[Câu Chuyện 'Người Chấm Dứt Tai Ương' vang vọng uy áp khiến các thực thể dị thường phải dè chừng!]",
        grades={
            1: {
                "title": "Kẻ Sống Sót Phố Đèn Hơi Nước",
                "cond": "Đánh bại Boss 1 (Kẻ Thâu Đêm Mất Khống Chế) lần đầu tiên.",
                "effect_desc": "Tăng +5% Máu tối đa khi tham chiến /boss.",
                "boss_hp_pct": 5,
                "boss_atk_pct": 0,
                "start_tru_luc": 0,
                "extra_dig_chance": 0.0,
            },
            2: {
                "title": "Người Đập Vỡ Hành Lang Kính",
                "cond": "Đánh bại Boss 2 (Thực Thể Ký Sinh Gương Vỡ) mà không thành viên nào trong đội bị ngất.",
                "effect_desc": "Tăng +8% Máu tối đa và +8% Sức công khi tham chiến /boss.",
                "boss_hp_pct": 8,
                "boss_atk_pct": 8,
                "start_tru_luc": 0,
                "extra_dig_chance": 0.0,
            },
            3: {
                "title": "Kẻ Đối Diện Tòa Án Hư Không",
                "cond": "Đánh bại Boss 3 (Thẩm Phán Sương Mù Hư Không).",
                "effect_desc": "Tăng +10% Máu/Công trong /boss & vào trận có sẵn +1 tầng Trữ Lực ngay từ Vòng 1.",
                "boss_hp_pct": 10,
                "boss_atk_pct": 10,
                "start_tru_luc": 1,
                "extra_dig_chance": 0.0,
            },
            4: {
                "title": "Đại Sử Thi Trên Biển Sương Xám",
                "cond": "Tổ đội đủ 3 người cùng hạ gục Boss 3 trong <= 12 vòng mà cả 3 đều còn sống.",
                "effect_desc": "+12% Máu/Công, có sẵn +1 Trữ Lực đầu trận /boss, và 25% cơ hội nhận thêm +5% Tiêu Hóa khi thắng Boss.",
                "boss_hp_pct": 12,
                "boss_atk_pct": 12,
                "start_tru_luc": 1,
                "extra_dig_chance": 0.25,
            },
        },
    ),
    "beast_sovereign": StoryDef(
        id="beast_sovereign",
        name="Muôn Thú Hiệu Triệu",
        category="raid",
        lore_quote="[Câu Chuyện 'Muôn Thú Hiệu Triệu' kết nối khế ước tâm linh với bầy sinh vật dị giới!]",
        grades={
            1: {
                "title": "Người Bạn Của Bầy Linh Thú",
                "cond": "Sưu tầm đủ 10 loài Linh Thú khác nhau trong bộ sưu tập /pet.",
                "effect_desc": "Tăng thêm +10% hiệu lực toàn bộ chỉ số của Linh Thú đang đồng hành.",
                "pet_boost_pct": 10,
            },
            2: {
                "title": "Tiếng Gọi Giữa Rừng Sao",
                "cond": "Trong 1 lần quay /pet roll 10 mở ra >= 3 Linh Thú Tím (10%) hoặc >= 1 Linh Thú Cam (1%).",
                "effect_desc": "Tăng thêm +20% hiệu lực toàn bộ chỉ số của Linh Thú đang đồng hành.",
                "pet_boost_pct": 20,
            },
            3: {
                "title": "Chúa Tể Khế Ước Linh Hồn",
                "cond": "Trong 1 lần quay /pet roll 10 mở ra >= 1 Linh Thú Đỏ (0.1%) hoặc >= 2 Linh Thú Cam (1%).",
                "effect_desc": "Tăng thêm +35% hiệu lực toàn bộ chỉ số của Linh Thú đang đồng hành.",
                "pet_boost_pct": 35,
            },
            4: {
                "title": "Muôn Thú Triều Bái",
                "cond": "Trong 1 lần quay x10 nổ cùng lúc >= 1 Cam + >= 1 Đỏ (hoặc >= 2 Đỏ), HOẶC sưu tầm đủ 20/20 loài Linh Thú.",
                "effect_desc": "Tăng thêm +50% hiệu lực toàn bộ chỉ số của Linh Thú đang đồng hành.",
                "pet_boost_pct": 50,
            },
        },
    ),
}

STORY_ORDER: tuple[str, ...] = (
    "rebel_scenario",
    "abyss_dancer",
    "underworld_breaker",
    "sage_eye",
    "lie_eater",
    "supreme_skill",
    "calamity_ender",
    "beast_sovereign",
)

# 15-second ORV Sub-Scenarios triggered during /work (per mundane job)
WORK_SUB_SCENARIOS: dict[str, dict[str, str]] = {
    "scammer": {
        "title": "[Kịch Bản Phụ Bất Ngờ — Lương Tâm Kẻ Lừa Đảo]",
        "prompt": "Một cụ già sắp chuyển nhầm toàn bộ tiền tiết kiệm vào link giả của bạn. Kênh Tinh Lưu đang dõi theo lựa chọn của bạn!",
        "safe_btn": "Làm ngơ chốt đơn như kịch bản",
        "rebel_btn": "Xé kịch bản — Tự tay chặn giao dịch cảnh báo cụ!",
        "win_text": "Các Chòm Sao gật gù tán thưởng pha 'quay xe' không ai ngờ tới của một sì cam mơ!",
        "fail_text": "Trưởng nhóm phát hiện bạn tự hủy kèo nên trừ thưởng ca làm này.",
    },
    "congan": {
        "title": "[Kịch Bản Phụ Bất Ngờ — Chiếc Xe Sang Vượt Đèn Đỏ]",
        "prompt": "Một chiếc xe biển xanh phóng vọt qua chốt tuần tra giữa trưa nắng và ra hiệu 'bỏ qua đi'.",
        "safe_btn": "Quay mặt đi viết biên bản xe khác",
        "rebel_btn": "Xé kịch bản — Tuýt còi lập biên bản thẳng tay!",
        "win_text": "Cả ngã tư vỗ tay rần rần! Kênh Tinh Lưu khắc ghi khí phách không khoan nhượng của bạn!",
        "fail_text": "Bạn bị điều đi trực ca đêm mưa gió nên mất một nửa phụ cấp hôm nay.",
    },
    "codat": {
        "title": "[Kịch Bản Phụ Bất Ngờ — Lô Đất Quy Hoạch Ảo]",
        "prompt": "Sếp sàn BĐS bảo bạn nổ 'sắp mở cao tốc qua ruộng' để lùa cặp vợ chồng trẻ đặt cọc.",
        "safe_btn": "Đọc đúng bài văn mẫu của sàn",
        "rebel_btn": "Xé kịch bản — Chỉ thẳng bản đồ quy hoạch thật!",
        "win_text": "Cặp vợ chồng cảm kích giới thiệu cho bạn một mối đất sạch lãi đậm bất ngờ!",
        "fail_text": "Sàn cắt hoa hồng ca trực của bạn vì tội quá thật thà.",
    },
    "it96": {
        "title": "[Kịch Bản Phụ Bất Ngờ — Bản Deploy Chiều Thứ Sáu]",
        "prompt": "PM ép đẩy bản code đầy lỗ hổng lên Production lúc 17h59 chiều thứ Sáu cho kịp KPI.",
        "safe_btn": "Nhắm mắt bấm Merge rồi tắt máy",
        "rebel_btn": "Xé kịch bản — Chặn bản Merge & thức đêm viết lại lõi!",
        "win_text": "Bạn cứu toàn hệ thống khỏi thảm họa sập nguồn và nhận thưởng nóng từ CTO!",
        "fail_text": "Bạn kiệt sức gục trên bàn phím và tốn nửa tiền lương mua cà phê truyền nước.",
    },
    "trongloan": {
        "title": "[Kịch Bản Phụ Bất Ngờ — Ly Trà Của Thái Tử Trọng Loan]",
        "prompt": "Thái tử Trọng Loan đang nổi nóng vô cớ mắng oan nhân viên mới ngay giữa sảnh công ty.",
        "safe_btn": "Cúi đầu rót trà im lặng cho êm chuyện",
        "rebel_btn": "Xé kịch bản — Đứng ra nhận trách nhiệm & tranh luận thẳng!",
        "win_text": "Trọng Loan sững người rồi bật cười thưởng lớn vì lâu lắm mới thấy người dám nói thẳng!",
        "fail_text": "Bạn bị phạt dọn kho tới khuya và bị cắt nửa tiền bo ca này.",
    },
    "cacchau": {
        "title": "[Kịch Bản Phụ Bất Ngờ — Nồi Cơm Đêm Mưa Bão]",
        "prompt": "Giá thực phẩm tăng vọt, nhiều nơi cắt giảm một nửa khẩu phần nhưng các cháu đang đói bụng.",
        "safe_btn": "Múc vơi bát cơm đi để giữ lãi",
        "rebel_btn": "Xé kịch bản — Bù tiền túi nấu thêm chảo thịt đầy ắp!",
        "win_text": "Các cháu ăn no quay lại phụ dọn quán và kéo khách tới đông kín cả con hẻm!",
        "fail_text": "Nồi canh bị khê mất một mẻ trong lúc bạn tất bật xoay xở.",
    },
    "dunggay": {
        "title": "[Kịch Bản Phụ Bất Ngờ — Tuyển Thủ Cắm Net Nợ Cơm]",
        "prompt": "Một cậu nhóc tài năng đang đánh trận chung kết giải cỏ thì hết sạch giờ chơi ở máy số 14.",
        "safe_btn": "Tắt máy thẳng tay đúng quy định quán",
        "rebel_btn": "Xé kịch bản — Nạp free 2 tiếng + bê thêm dĩa cơm rang!",
        "win_text": "Cậu nhóc vô địch giải cỏ, trích thưởng trả gấp ba và biến quán Dũng Gầy thành thánh địa!",
        "fail_text": "Cục mạng quán net bất ngờ chập chờn làm bạn phải đền tiền giờ cho dàn máy B.",
    },
}

SPECIAL_BRIBE_SCENARIO: dict[str, Any] = {
    "title": "[Kịch Bản Khổng Lồ — Phong Bì Của Cục Quản Lý Phố Thị]",
    "prompt": (
        "Bạn đã phá vỡ kịch bản ở cả 7 nghề nghiệp! Một đặc sứ bí ẩn đặt lên bàn chiếc phong bì **5,000 SC** "
        "yêu cầu bạn ký cam kết 'từ nay ngoan ngoãn đi làm theo đúng khuôn mẫu'."
    ),
    "bribe_amount": 5000,
    "safe_btn": "Cầm ngay 5,000 SC bỏ túi",
    "rebel_btn": "Xé nát phong bì — Khai sinh Câu Chuyện Khổng Lồ!",
}


def get_story_def(story_id: str | None) -> StoryDef | None:
    if not story_id:
        return None
    return STORY_DEFS.get(str(story_id).strip().lower())


# ==============================================================================
# 2. COMPANION PET SYSTEM (HỆ THỐNG LINH THÚ ĐỒNG HÀNH — 20 LOÀI = 5 BẬC x 4 HỆ)
# ==============================================================================

PET_TIER_META: dict[str, dict[str, Any]] = {
    "common": {"name": "Phổ Thông", "tag": "[Phổ Thông]", "order": 1, "default_rate": 58.9, "dupe_essence": 5, "upg_mult": 1.0, "color": 0x94A3B8},
    "rare": {"name": "Hiếm", "tag": "[Hiếm]", "order": 2, "default_rate": 30.0, "dupe_essence": 12, "upg_mult": 1.4, "color": 0x38BDF8},
    "epic": {"name": "Sử Thi", "tag": "[Sử Thi]", "order": 3, "default_rate": 10.0, "dupe_essence": 30, "upg_mult": 2.0, "color": 0xA855F7},
    "legendary": {"name": "Huyền Thoại", "tag": "[Huyền Thoại]", "order": 4, "default_rate": 1.0, "dupe_essence": 100, "upg_mult": 3.2, "color": 0xF59E0B},
    "mythic": {"name": "Thần Thoại", "tag": "[Thần Thoại]", "order": 5, "default_rate": 0.1, "dupe_essence": 350, "upg_mult": 5.0, "color": 0xEF4444},
}

PET_ARCHETYPE_LABELS: dict[str, str] = {
    "work": "Hệ Phụ Việc (Kinh tế /work & /daily)",
    "boss": "Hệ Chinh Phạt (Trợ chiến /boss)",
    "guard": "Hệ Hộ Gia (Ngân hàng & Chống cướp)",
    "mystic": "Hệ Linh Cảm (Tu Vi & Tiêu hóa)",
}

# Star bonus table: Lv.10 (+45%) + 5★ (+55%) = exact 2.00x base stats!
PET_STAR_BONUS: dict[int, float] = {
    1: 0.00,
    2: 0.12,
    3: 0.25,
    4: 0.39,
    5: 0.55,
}

# Passive EXP needed to reach next level automatically via /work, /daily, /boss
PET_EXP_PER_LEVEL: dict[int, int] = {
    1: 20,
    2: 30,
    3: 45,
    4: 65,
    5: 90,
    6: 120,
    7: 155,
    8: 195,
    9: 240,
}


@dataclass(frozen=True)
class PetDef:
    id: str
    name: str
    tier: str       # "common" | "rare" | "epic" | "legendary" | "mythic"
    archetype: str  # "work" | "boss" | "guard" | "mystic"
    base_val: float
    sec_val: int    # Secondary effect (e.g. boss toughness scratch every 3 rounds, or extra digestion % chance)
    lore: str


PET_DEFS: dict[str, PetDef] = {
    # --- COMMON (58.9%) ---
    "chuot_quan_net": PetDef("chuot_quan_net", "Chuột Xám Gầm Máy 14", "common", "work", 4.0, 0, "Chuyên nhặt tiền lẻ rơi dưới gầm bàn phím quán Dũng Gầy."),
    "qua_den_hem_nho": PetDef("qua_den_hem_nho", "Quạ Đen Đèn Dầu", "common", "boss", 1.5, 0, "Đậu trên vai rỉa nhẹ hồi phục tinh thần sau mỗi hiệp đấu Boss."),
    "cho_co_giu_ngo": PetDef("cho_co_giu_ngo", "Chó Cỏ Trông Ngõ", "common", "guard", 6.0, 4, "Sủa vang mỗi khi có bóng kẻ trộm lảng vảng gần két sắt."),
    "buom_suong_trang": PetDef("buom_suong_trang", "Bướm Đêm Sương Trắng", "common", "mystic", 5.0, 5, "Phấn cánh lấp lánh giúp tâm trí tĩnh lặng khi tu luyện."),
    # --- RARE (30.0%) ---
    "meo_muop_thu_ngan": PetDef("meo_muop_thu_ngan", "Mèo Mướp Quầy Thu Ngân", "rare", "work", 8.0, 0, "Vẫy chân gọi khách chốt đơn đều đặn cho chủ nhân."),
    "soi_xam_hoi_nuoc": PetDef("soi_xam_hoi_nuoc", "Chó Săn Phố Hơi Nước", "rare", "boss", 2.0, 0, "Linh thú tuần đêm trung thành tiếp sức bền bỉ giữa sương mù."),
    "rua_dong_co": PetDef("rua_dong_co", "Rùa Đồng Khắc Chữ", "rare", "guard", 10.0, 7, "Mai đồng nặng trịch đè chặt nắp rương tài sản."),
    "hac_giay_linh_cam": PetDef("hac_giay_linh_cam", "Hạc Giấy Linh Cảm", "rare", "mystic", 9.0, 8, "Gấp từ trang nhật ký cổ dẫn lối linh tính tiêu hóa Ma Dược."),
    # --- EPIC / TÍM (10.0%) ---
    "tinh_linh_dong_xu": PetDef("tinh_linh_dong_xu", "Tinh Linh Đồng Xu Bạc", "epic", "work", 13.0, 0, "Mỗi bước chân đều ngân lên tiếng leng keng của vận may tài chính."),
    "linh_kenh_gac_dem": PetDef("linh_kenh_gac_dem", "Linh Khuyển Gác Đêm", "epic", "boss", 2.5, 1, "Hồi máu mỗi vòng và cứ 3 vòng lại lao vào cắn sứt 1 Định Lực Boss."),
    "tuong_da_ho_phap": PetDef("tuong_da_ho_phap", "Thạch Sư Khế Ước", "epic", "guard", 14.0, 10, "Tượng sư tử đá sống dậy trấn giữ két ngân hàng của gia chủ."),
    "ho_diep_mong_canh": PetDef("ho_diep_mong_canh", "Hồ Điệp Mộng Cảnh", "epic", "mystic", 14.0, 12, "Đôi cánh dệt từ mộng cảnh giúp hấp thu Tu Vi và Ma Dược êm ái."),
    # --- LEGENDARY / CAM (1.0%) ---
    "dokkaebi_tui_vang": PetDef("dokkaebi_tui_vang", "Tiểu Dokkaebi Thương Nhân", "legendary", "work", 20.0, 0, "Quản lý Kênh Tinh Lưu thu nhỏ chuyên chiết khấu hoa hồng hậu hĩnh."),
    "hoa_tien_thu_orv": PetDef("hoa_tien_thu_orv", "Hoa Tiên Thú Shin Yoosung", "legendary", "boss", 3.0, 1, "Linh thú huyền thoại tỏa sinh khí hồi máu và bào mòn Định Lực Boss."),
    "khe_uoc_anh_tho_nu": PetDef("khe_uoc_anh_tho_nu", "Hắc Báo Bảo Kê Phố Ngầm", "legendary", "guard", 18.0, 13, "Ngay cả đạo chích lão luyện cũng phải chùn tay trước đôi mắt vàng rực."),
    "con_roi_suong_xam": PetDef("con_roi_suong_xam", "Linh Thể Trên Sương Xám", "legendary", "mystic", 19.0, 16, "Sinh vật từ cung điện cổ trên biển sương mù dẫn dắt linh hồn thăng hoa."),
    # --- MYTHIC / ĐỎ (0.1%) ---
    "bihyeong_tinh_luu": PetDef("bihyeong_tinh_luu", "Đại Dokkaebi Bihyeong", "mythic", "work", 28.0, 0, "Trực tiếp mở luồng tài trợ Kênh Tinh Lưu đổ cơn mưa Coin về ví bạn."),
    "hac_long_vuc_tham": PetDef("hac_long_vuc_tham", "Ấu Long Hắc Hỏa Vực Thẳm", "mythic", "boss", 3.5, 2, "Phun ngọn lửa đen hồi phục chủ nhân và thiêu rụi 2 Định Lực Boss mỗi 3 vòng!"),
    "than_thu_tran_kho": PetDef("than_thu_tran_kho", "Cự Thú Nuốt Chửng Hư Không", "mythic", "guard", 22.0, 16, "Giấu trọn kho bạc của bạn vào chiều không gian thứ tư bất khả xâm phạm."),
    "thien_su_thoi_gian": PetDef("thien_su_thoi_gian", "Quạ Một Mắt Kính Độc Nhãn", "mythic", "mystic", 24.0, 20, "Đeo chiếc kính một mắt pha lê ăn cắp thời gian giúp Tu Vi & Tiêu Hóa bứt tốc."),
}

PET_ORDER: tuple[str, ...] = tuple(PET_DEFS.keys())

PETS_BY_TIER: dict[str, tuple[str, ...]] = {
    tier: tuple(pid for pid, p in PET_DEFS.items() if p.tier == tier)
    for tier in PET_TIER_META
}


def get_pet_def(pet_id: str | None) -> PetDef | None:
    if not pet_id:
        return None
    return PET_DEFS.get(str(pet_id).strip().lower())


def compute_pet_multiplier(level: int, stars: int, *, story_boost_pct: int = 0) -> float:
    """At Lv.1 & 1★ -> 1.00x; at Lv.10 (+45%) & 5★ (+55%) -> exact 2.00x (before story_boost_pct)."""
    lv = max(1, min(10, int(level)))
    st = max(1, min(5, int(stars)))
    raw_mult = 1.0 + 0.05 * (lv - 1) + PET_STAR_BONUS[st]
    if story_boost_pct > 0:
        raw_mult *= 1.0 + max(0, int(story_boost_pct)) / 100.0
    return round(raw_mult, 4)


def compute_pet_effects(pet_id: str | None, level: int = 1, stars: int = 1, *, story_boost_pct: int = 0) -> dict[str, Any]:
    pdef = get_pet_def(pet_id)
    out = {
        "work_pct": 0,
        "daily_pct": 0,
        "boss_heal_pct": 0.0,
        "boss_tough_break_3r": 0,
        "bank_cap_pct": 0,
        "rob_loss_reduce_pct": 0,
        "exp_pct": 0,
        "extra_digestion_chance": 0.0,
    }
    if pdef is None:
        return out

    mult = compute_pet_multiplier(level, stars, story_boost_pct=story_boost_pct)
    primary = pdef.base_val * mult
    if pdef.archetype == "work":
        out["work_pct"] = int(round(primary))
        out["daily_pct"] = int(round(primary * 0.75))
    elif pdef.archetype == "boss":
        out["boss_heal_pct"] = round(min(7.5, primary), 2)
        out["boss_tough_break_3r"] = int(pdef.sec_val)
    elif pdef.archetype == "guard":
        out["bank_cap_pct"] = int(round(primary))
        out["rob_loss_reduce_pct"] = min(30, int(round(pdef.sec_val * mult)))
    elif pdef.archetype == "mystic":
        out["exp_pct"] = int(round(primary))
        out["extra_digestion_chance"] = round(min(0.45, (pdef.sec_val * mult) / 100.0), 3)
    return out


def compute_pet_upgrade_cost(tier: str, current_level: int, *, essence_base: int = 10, coin_base: int = 800) -> tuple[int, int]:
    """Return (essence_cost, coin_cost) to upgrade from `current_level` -> `current_level + 1`."""
    t_mult = float(PET_TIER_META.get(tier, PET_TIER_META["common"])["upg_mult"])
    lv = max(1, min(9, int(current_level)))
    ess = max(1, int(round(essence_base * t_mult * (0.7 + 0.3 * lv))))
    coins = max(0, int(round(coin_base * t_mult * lv)))
    return ess, coins


def roll_single_pet_tier(
    *,
    pity_epic: int,
    pity_legendary: int,
    pity_mythic: int,
    cfg: dict[str, Any],
    min_rare: bool = False,
    rng: random.Random | None = None,
) -> str:
    r = rng or random
    cap_m = max(1, int(cfg.get("pity_mythic", 400)))
    cap_l = max(1, int(cfg.get("pity_legendary", 80)))
    cap_e = max(1, int(cfg.get("pity_epic", 15)))

    if pity_mythic + 1 >= cap_m:
        return "mythic"
    if pity_legendary + 1 >= cap_l:
        return "legendary"
    if pity_epic + 1 >= cap_e:
        # Weighted among epic/legendary/mythic
        tiers = ("mythic", "legendary", "epic")
    elif min_rare:
        tiers = ("mythic", "legendary", "epic", "rare")
    else:
        tiers = ("mythic", "legendary", "epic", "rare", "common")

    weights = {
        "common": max(0.0, float(cfg.get("rate_common", 58.9))),
        "rare": max(0.0, float(cfg.get("rate_rare", 30.0))),
        "epic": max(0.0, float(cfg.get("rate_epic", 10.0))),
        "legendary": max(0.0, float(cfg.get("rate_legendary", 1.0))),
        "mythic": max(0.0, float(cfg.get("rate_mythic", 0.1))),
    }
    pool_w = [weights[t] for t in tiers]
    total_w = sum(pool_w)
    if total_w <= 0:
        return tiers[-1]

    pick = r.random() * total_w
    acc = 0.0
    for t, w in zip(tiers, pool_w):
        acc += w
        if pick <= acc:
            return t
    return tiers[-1]
