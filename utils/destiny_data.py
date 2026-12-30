"""Quy Coc Bat Hoang inspired Khí Vận (Destiny) & Cultivation data definitions and roll logic."""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any


RARITY_META: dict[str, dict[str, str]] = {
    "gray": {"label": "Xám (Nghịch Cảnh)", "emoji": "🩶", "color": "#9CA3AF"},
    "green": {"label": "Lục", "emoji": "🟩", "color": "#22C55E"},
    "blue": {"label": "Lam", "emoji": "🟦", "color": "#3B82F6"},
    "purple": {"label": "Tím", "emoji": "🟪", "color": "#A855F7"},
    "orange": {"label": "Cam", "emoji": "🟧", "color": "#F97316"},
    "red": {"label": "Đỏ", "emoji": "🟥", "color": "#EF4444"},
}

# 8 Cultivation Realms — x2 Tu Vi thresholds & x2 Breakthrough fees
REALMS: list[dict[str, Any]] = [
    {"idx": 0, "name": "Phàm Nhân", "exp": 0, "fee": 0, "bt_slots": 0, "color": "#9CA3AF", "badge": "🌱"},
    {"idx": 1, "name": "Luyện Khí", "exp": 3000, "fee": 1000, "bt_slots": 1, "color": "#22C55E", "badge": "🌀"},
    {"idx": 2, "name": "Trúc Cơ", "exp": 10000, "fee": 3000, "bt_slots": 2, "color": "#3B82F6", "badge": "💠"},
    {"idx": 3, "name": "Kết Tinh", "exp": 28000, "fee": 7000, "bt_slots": 3, "color": "#6366F1", "badge": "💎"},
    {"idx": 4, "name": "Kim Đan", "exp": 64000, "fee": 14000, "bt_slots": 4, "color": "#A855F7", "badge": "🔮"},
    {"idx": 5, "name": "Nguyên Anh", "exp": 130000, "fee": 24000, "bt_slots": 5, "color": "#F97316", "badge": "🔥"},
    {"idx": 6, "name": "Hóa Thần", "exp": 240000, "fee": 40000, "bt_slots": 6, "color": "#EF4444", "badge": "⚡"},
    {"idx": 7, "name": "Đăng Tiên", "exp": 440000, "fee": 70000, "bt_slots": 6, "color": "#FACC15", "badge": "👑"},
]


def get_realm_info(realm_idx: int) -> dict[str, Any]:
    idx = max(0, min(len(REALMS) - 1, int(realm_idx)))
    return REALMS[idx]


def get_next_realm_info(realm_idx: int) -> dict[str, Any] | None:
    idx = int(realm_idx) + 1
    if 0 <= idx < len(REALMS):
        return REALMS[idx]
    return None


@dataclass(frozen=True)
class DestinyDef:
    code: str
    name: str
    layer: str  # "innate" | "breakthrough" | "acquired"
    rarity: str  # "gray" | "green" | "blue" | "purple" | "orange" | "red"
    summary: str
    effects: dict[str, Any]
    duration_sec: int = 0


INNATE_DESTINIES: list[DestinyDef] = [
    # --- Red (2.5%) ---
    DestinyDef(
        code="co_than_chi_khi",
        name="Cổ Thần Chi Khí",
        layer="innate",
        rarity="red",
        summary="+20% coin Activity, giảm 15% cooldown /work.",
        effects={"activity_coin_pct": 20, "work_cd_reduce_pct": 15},
    ),
    DestinyDef(
        code="do_than_tai_the",
        name="Đổ Thần Tái Thế",
        layer="innate",
        rarity="red",
        summary="Hoàn 8% tiền cược mỗi ván Casino PvE thua (tối đa 2,500/ván).",
        effects={"pve_cashback_pct": 8, "pve_cashback_cap": 2500},
    ),
    DestinyDef(
        code="thien_do_anh_tai",
        name="Thiên Đố Anh Tài",
        layer="innate",
        rarity="red",
        summary="+40% Tu Vi & +20% /daily, nhưng giảm -10% tỉ lệ /rob & +10% phạt khi /rob xịt.",
        effects={"exp_pct": 40, "daily_reward_pct": 20, "rob_chance_bonus": -10, "rob_fine_delta_pct": 10},
    ),
    DestinyDef(
        code="tu_bao_bon",
        name="Tụ Bảo Bồn",
        layer="innate",
        rarity="red",
        summary="Tăng trần Ngân hàng (+50% trần / +15% tài sản), miễn 100% phí rút Bank & thuế /pay, +15% /work.",
        effects={"bank_cap_pct": 50, "bank_pct_bonus": 15, "bank_fee_reduce_pct": 100, "pay_tax_reduce_pct": 100, "work_reward_pct": 15},
    ),
    DestinyDef(
        code="chi_mot_con_duong",
        name="Chỉ Một Con Đường",
        layer="innate",
        rarity="red",
        summary="-20% hồi chiêu /rob & /id steal, +20% tiền cướp được, nhưng /work bị giảm 99% giá trị.",
        effects={"rob_cd_reduce_pct": 20, "id_steal_cd_reduce_pct": 20, "rob_payout_pct": 20, "id_steal_payout_pct": 20, "work_crippled_99": True},
    ),
    DestinyDef(
        code="ky_quan_thu_8",
        name="Kỳ Quan Thứ 8",
        layer="innate",
        rarity="red",
        summary="Tiền gửi ngân hàng sinh lãi 5% mỗi 24h (tối đa 15,000/24h, cap gốc 300,000; mỗi lần gửi reset đồng hồ).",
        effects={"has_bank_interest": True, "bank_interest_pct": 5, "bank_interest_cap": 15000, "bank_interest_principal_cap": 300000},
    ),
    DestinyDef(
        code="ngai_vang_troi_cao",
        name="Ngai Vàng Trời Cao",
        layer="innate",
        rarity="red",
        summary="Hoàn 30% tiền khi bị /rob hoặc /id steal (tổng hoàn cap 70%), +30% tiền nhận khi phản kích.",
        effects={"rob_refund_pct": 30, "rob_counter_bonus_pct": 30},
    ),
    # --- Orange (8.5%) ---
    DestinyDef(
        code="cong_dan_mau_muc",
        name="Công Dân Mẫu Mực",
        layer="innate",
        rarity="orange",
        summary="+25% thưởng /work, nhưng không thể dùng /rob và /id steal nữa.",
        effects={"work_reward_pct": 25, "forbid_rob_and_steal": True},
    ),
    DestinyDef(
        code="cham_ma_chac",
        name="Chậm Mà Chắc",
        layer="innate",
        rarity="orange",
        summary="Mỗi 1% giảm hồi chiêu /work chuyển thành +1.2% thưởng /work; +100% hồi chiêu và +80% thưởng /work.",
        effects={"has_slow_and_steady": True, "work_reward_pct": 80},
    ),
    DestinyDef(
        code="gia_tri_thang_du",
        name="Giá Trị Thặng Dư",
        layer="innate",
        rarity="orange",
        summary="Mỗi lần /work nhận thêm 0.5% tổng tiền mặt (tối đa 200, chỉ nhân buff Story).",
        effects={"has_surplus_value": True, "surplus_value_cap": 200},
    ),
    DestinyDef(
        code="quy_coc_noi_mon",
        name="Quỷ Cốc Nội Môn",
        layer="innate",
        rarity="orange",
        summary="+15% coin Activity, +20% Tu Vi.",
        effects={"activity_coin_pct": 15, "exp_pct": 20},
    ),
    DestinyDef(
        code="dao_chich_chi_to",
        name="Đạo Chích Chi Tổ",
        layer="innate",
        rarity="orange",
        summary="+12% tỉ lệ /rob, giảm 20% cooldown /rob, nhưng phạt thêm +10% khi thất bại.",
        effects={"rob_chance_bonus": 12, "rob_cd_reduce_pct": 20, "rob_fine_delta_pct": 10},
    ),
    DestinyDef(
        code="kim_chung_trao",
        name="Kim Chung Tráo",
        layer="innate",
        rarity="orange",
        summary="Giảm 35% tiền bị cướp khi bị /rob, +25% trần / +10% hạn mức Bank & giảm 50% phí rút Bank.",
        effects={"rob_defense_reduce_pct": 35, "bank_cap_pct": 25, "bank_pct_bonus": 10, "bank_fee_reduce_pct": 50},
    ),
    DestinyDef(
        code="phuc_loc_song_toan",
        name="Phúc Lộc Song Toàn",
        layer="innate",
        rarity="orange",
        summary="+20% thưởng /daily, +15% thưởng /work.",
        effects={"daily_reward_pct": 20, "work_reward_pct": 15},
    ),
    DestinyDef(
        code="thien_co_than_toan",
        name="Thiên Cơ Thần Toán",
        layer="innate",
        rarity="orange",
        summary="Hoàn 5% tiền thua PvE (cap 1,500) & giảm 10% giá Shop (trừ Gô bồ ban).",
        effects={"pve_cashback_pct": 5, "pve_cashback_cap": 1500, "shop_discount_pct": 10},
    ),
    # --- Purple (17%) ---
    DestinyDef(
        code="linh_khi_tu_the",
        name="Linh Khí Tụ Thể",
        layer="innate",
        rarity="purple",
        summary="+12% coin Activity, +15% Tu Vi.",
        effects={"activity_coin_pct": 12, "exp_pct": 15},
    ),
    DestinyDef(
        code="ban_tay_vang",
        name="Bàn Tay Vàng",
        layer="innate",
        rarity="purple",
        summary="+15% thưởng /work, giảm 10% cooldown /work.",
        effects={"work_reward_pct": 15, "work_cd_reduce_pct": 10},
    ),
    DestinyDef(
        code="hac_y_nhan",
        name="Hắc Y Nhân",
        layer="innate",
        rarity="purple",
        summary="+8% tỉ lệ /rob, giảm 15% tiền phạt khi /rob thất bại.",
        effects={"rob_chance_bonus": 8, "rob_fine_delta_pct": -15},
    ),
    DestinyDef(
        code="ngan_kho_chuyen_gia",
        name="Ngân Khố Chuyên Gia",
        layer="innate",
        rarity="purple",
        summary="Tăng +20% trần / +8% hạn mức Bank, giảm 50% phí rút Bank và 50% thuế /pay.",
        effects={"bank_cap_pct": 20, "bank_pct_bonus": 8, "bank_fee_reduce_pct": 50, "pay_tax_reduce_pct": 50},
    ),
    DestinyDef(
        code="van_khi_dai_su",
        name="Vận Khí Đại Sư",
        layer="innate",
        rarity="purple",
        summary="Tăng +50% xác suất nhận được Phúc Duyên tốt khi gặp Kỳ Ngộ.",
        effects={"ky_ngo_good_bonus_pct": 50},
    ),
    DestinyDef(
        code="vu_cong_thiet_hai",
        name="Vũ Công Thiết Hài",
        layer="innate",
        rarity="purple",
        summary="Mỗi lần /work, /rob, /id steal nhận +1% giảm hồi chiêu cộng dồn (tối đa 35%, reset 00:00).",
        effects={"has_iron_shoe_dancer": True, "iron_shoe_cap_pct": 35},
    ),
    DestinyDef(
        code="qua_tai_dong_co",
        name="Quá Tải Động Cơ",
        layer="innate",
        rarity="purple",
        summary="Giảm 20% hồi chiêu /work, nhưng mỗi lần /work có 20% xác suất hồi chiêu tiếp theo tăng lên 3 giờ.",
        effects={"work_cd_reduce_pct": 20, "has_engine_overload": True},
    ),
    # --- Blue (30%) ---
    DestinyDef(
        code="xac_nhap_ma",
        name="Xác Nhập Ma",
        layer="innate",
        rarity="blue",
        summary="Tăng +5% xác suất rơi nguyên liệu đột phá Danh Sách khi /work.",
        effects={"pathway_material_bonus_pct": 5},
    ),
    DestinyDef(
        code="nham_mat_chon_bua",
        name="Nhắm Mắt Chọn Bừa",
        layer="innate",
        rarity="blue",
        summary="Không cần đoán biệt danh khi /id steal; mỗi lần tự động 50% đoán đúng / 50% đoán sai.",
        effects={"has_blind_steal_guess": True},
    ),
    DestinyDef(
        code="can_man_tu_si",
        name="Cần Mẫn Tu Sĩ",
        layer="innate",
        rarity="blue",
        summary="+8% coin từ Chat, Voice và Reaction.",
        effects={"activity_coin_pct": 8},
    ),
    DestinyDef(
        code="tho_san_cham_chi",
        name="Thợ Săn Chăm Chỉ",
        layer="innate",
        rarity="blue",
        summary="+10% thưởng /work.",
        effects={"work_reward_pct": 10},
    ),
    DestinyDef(
        code="ngo_tinh_kha",
        name="Ngộ Tính Khá",
        layer="innate",
        rarity="blue",
        summary="+15% Tu Vi từ mọi hoạt động.",
        effects={"exp_pct": 15},
    ),
    DestinyDef(
        code="can_trong",
        name="Cẩn Trọng",
        layer="innate",
        rarity="blue",
        summary="Giảm 20% tiền phạt khi /rob thất bại.",
        effects={"rob_fine_delta_pct": -20},
    ),
    DestinyDef(
        code="tiet_kiem",
        name="Tiết Kiệm",
        layer="innate",
        rarity="blue",
        summary="Tăng trần Ngân hàng (+12% trần / +5% tổng tài sản).",
        effects={"bank_cap_pct": 12, "bank_pct_bonus": 5},
    ),
    # --- Green (42%) ---
    DestinyDef(
        code="cham_chi",
        name="Chăm Chỉ",
        layer="innate",
        rarity="green",
        summary="+5% coin Chat, Voice và Reaction.",
        effects={"activity_coin_pct": 5},
    ),
    DestinyDef(
        code="khoe_manh",
        name="Khỏe Mạnh",
        layer="innate",
        rarity="green",
        summary="+6% thưởng /work.",
        effects={"work_reward_pct": 6},
    ),
    DestinyDef(
        code="nhanh_nhen",
        name="Nhanh Nhẹn",
        layer="innate",
        rarity="green",
        summary="Giảm 8% cooldown /work.",
        effects={"work_cd_reduce_pct": 8},
    ),
    DestinyDef(
        code="may_man_nho",
        name="May Mắn Nhỏ",
        layer="innate",
        rarity="green",
        summary="+5% thưởng /daily.",
        effects={"daily_reward_pct": 5},
    ),
    DestinyDef(
        code="binh_tam",
        name="Bình Tâm",
        layer="innate",
        rarity="green",
        summary="+8% Tu Vi từ mọi hoạt động.",
        effects={"exp_pct": 8},
    ),
]


BREAKTHROUGH_DESTINIES: list[DestinyDef] = [
    DestinyDef(
        code="nghich_thien_chuyen_van",
        name="Nghịch Thiên Chuyển Vận",
        layer="breakthrough",
        rarity="red",
        summary="1 lần/ngày khi thua PvE từ 1,000 coin trở lên, tự hoàn 50% cược (tối đa 3,000).",
        effects={"has_daily_reversal": True},
    ),
    DestinyDef(
        code="hap_tinh_dai_phap",
        name="Hấp Tinh Đại Pháp",
        layer="breakthrough",
        rarity="red",
        summary="Khi bị người khác /rob, nhận ngay +150 Tu Vi và giảm 40% tiền bị cướp.",
        effects={"has_hap_tinh": True, "rob_defense_reduce_pct": 40},
    ),
    DestinyDef(
        code="than_tai_nhap_the",
        name="Thần Tài Nhập Thể",
        layer="breakthrough",
        rarity="red",
        summary="Mỗi mốc chuỗi /daily chia hết cho 5 tặng thêm 1 Hộp Quà Bí Ẩn miễn phí.",
        effects={"has_than_tai_streak": True},
    ),
    DestinyDef(
        code="dan_dao_tong_su",
        name="Đan Đạo Tông Sư",
        layer="breakthrough",
        rarity="orange",
        summary="Tăng +25% thời lượng các Bùa Timed trong Shop (Bùa x2 Activity, Bảo Hiểm 24h).",
        effects={"buff_duration_pct": 25},
    ),
    DestinyDef(
        code="bach_chien_bat_bai",
        name="Bách Chiến Bất Bại",
        layer="breakthrough",
        rarity="orange",
        summary="Thắng 3 ván PvE liên tiếp nhận thêm +500 coin & +200 Tu Vi (cooldown 6 giờ).",
        effects={"has_bach_chien": True},
    ),
    DestinyDef(
        code="tu_linh_tran",
        name="Tụ Linh Trận",
        layer="breakthrough",
        rarity="orange",
        summary="Khi ở trong Voice từ 3 người trở lên, nhận thêm +25% coin & +25% Tu Vi.",
        effects={"voice_group_bonus_pct": 25},
    ),
    DestinyDef(
        code="than_hanh_bach_bien",
        name="Thần Hành Bách Biến",
        layer="breakthrough",
        rarity="purple",
        summary="Giảm 18% cooldown /work và giảm 15% cooldown /rob.",
        effects={"work_cd_reduce_pct": 18, "rob_cd_reduce_pct": 15},
    ),
    DestinyDef(
        code="linh_thach_ho_the",
        name="Linh Thạch Hộ Thể",
        layer="breakthrough",
        rarity="purple",
        summary="Tăng +30% trần / +10% hạn mức Bank, giảm 50% phí rút Bank và giảm 50% Kỳ Ngộ Xám.",
        effects={"bank_cap_pct": 30, "bank_pct_bonus": 10, "bank_fee_reduce_pct": 50, "ky_ngo_debuff_reduce_pct": 50},
    ),
    DestinyDef(
        code="chung_tay_gop_suc",
        name="Chung Tay Góp Sức",
        layer="breakthrough",
        rarity="purple",
        summary="Trang bị 3 Companion khác tier sẽ tăng tổng chỉ số của chúng thêm 30%.",
        effects={"pet_synergy_diff_tiers_pct": 30},
    ),
    DestinyDef(
        code="cap_doi_hoan_hao",
        name="Cặp Đôi Hoàn Hảo",
        layer="breakthrough",
        rarity="orange",
        summary="Companion trang bị tăng +50% chỉ số (+75% nếu 2 con giống nhau). Chỉ trang bị tối đa 2 Companion.",
        effects={"pet_duo_bonus_pct": 50, "pet_duo_same_bonus_pct": 75, "pet_max_slots_override": 2},
    ),
    DestinyDef(
        code="chien_huu_tot_nhat",
        name="Chiến Hữu Tốt Nhất",
        layer="breakthrough",
        rarity="orange",
        summary="Trang bị 3 Companion giống hệt nhau sẽ tăng tổng chỉ số của họ thêm 30%.",
        effects={"pet_synergy_same_trio_pct": 30},
    ),
]


ACQUIRED_DESTINIES: list[DestinyDef] = [
    DestinyDef(
        code="thuong_nhan_lang_thang",
        name="Thương Nhân Lang Thang",
        layer="acquired",
        rarity="orange",
        summary="Trong 2 giờ, giảm 50% giá mọi vật phẩm trong /shop cho lần mua đầu tiên của mỗi item.",
        effects={"has_wandering_merchant": True, "wandering_merchant_discount_pct": 50},
        duration_sec=7200,
    ),
    DestinyDef(
        code="gioi_han_duoi",
        name="Giới Hạn Dưới",
        layer="acquired",
        rarity="gray",
        summary="Trong 6 giờ, bạn chỉ có thể cược tối thiểu 1,000 trong Casino.",
        effects={"casino_min_bet_floor": 1000},
        duration_sec=21600,
    ),
    DestinyDef(
        code="co_phuc_cung_huong",
        name="Có Phúc Cùng Hưởng",
        layer="acquired",
        rarity="purple",
        summary="Trong 6 giờ, bạn và 2 người active bất kỳ nhận +30% buff /work, nhưng tiền /work chia đều cho cả 3.",
        effects={"has_shared_blessing": True, "work_reward_pct": 30},
        duration_sec=21600,
    ),
    DestinyDef(
        code="tai_than_chieu_co",
        name="Tài Thần Chiếu Cố",
        layer="acquired",
        rarity="orange",
        summary="+30% coin Activity và +30% thưởng /work trong 6 giờ.",
        effects={"activity_coin_pct": 30, "work_reward_pct": 30},
        duration_sec=21600,
    ),
    DestinyDef(
        code="hong_phuc_te_thien",
        name="Hồng Phúc Tề Thiên",
        layer="acquired",
        rarity="orange",
        summary="Hoàn 15% tiền thua mỗi ván PvE (tối đa 1,500/ván) trong 4 giờ.",
        effects={"pve_cashback_pct": 15, "pve_cashback_cap": 1500},
        duration_sec=14400,
    ),
    DestinyDef(
        code="linh_tuyen_tay_le",
        name="Linh Tuyền Tẩy Lễ",
        layer="acquired",
        rarity="purple",
        summary="+50% Tu Vi từ mọi hoạt động trong 6 giờ.",
        effects={"exp_pct": 50},
        duration_sec=21600,
    ),
    DestinyDef(
        code="thuan_buom_xuoi_gio",
        name="Thuận Buồm Xuôi Gió",
        layer="acquired",
        rarity="blue",
        summary="+10% tỉ lệ /rob, giảm 20% cooldown /work trong 4 giờ.",
        effects={"rob_chance_bonus": 10, "work_cd_reduce_pct": 20},
        duration_sec=14400,
    ),
    DestinyDef(
        code="dao_tam_bat_on",
        name="Đạo Tâm Bất Ổn",
        layer="acquired",
        rarity="gray",
        summary="Nghịch cảnh 2h: -15% thưởng /work, nhưng trong họa có phúc (+30% Tu Vi).",
        effects={"work_reward_pct": -15, "exp_pct": 30},
        duration_sec=7200,
    ),
    DestinyDef(
        code="lo_tai_dao_hoa",
        name="Lộ Tài Đáo Họa",
        layer="acquired",
        rarity="gray",
        summary="Nghịch cảnh 2h: Kẻ khác /rob bạn tăng +10% tỉ lệ thành công, nhưng bạn nhận +20% coin Activity.",
        effects={"rob_vulnerability_bonus": 10, "activity_coin_pct": 20},
        duration_sec=7200,
    ),
]


ALL_DESTINIES: dict[str, DestinyDef] = {
    d.code: d for d in (*INNATE_DESTINIES, *BREAKTHROUGH_DESTINIES, *ACQUIRED_DESTINIES)
}


KY_NGO_SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "old_beggar",
        "title": "Kỳ Ngộ: Lão Ăn Mày Bí Ẩn",
        "description": "Một lão ăn mày áo rách chặn đường bạn bên quán trà, giơ ra cuốn tàn phổ ố vàng nói nhỏ: *'Hữu duyên 150 coin thôi tiểu hữu!'*",
        "opt_a": {
            "label": "Mua cuốn tàn phổ (-150 coin)",
            "cost": 150,
            "outcomes": [
                {"weight": 45, "text": "Bên trong quả nhiên là bí kíp thất truyền! Nhận **+350 Tu Vi** và Hậu Thiên **Linh Tuyền Tẩy Lễ** (6h).", "exp": 350, "coins": 0, "destiny": "linh_tuyen_tay_le"},
                {"weight": 35, "text": "Trong sách kẹp sẵn một túi ngân lượng cổ! Nhận **+450 coin** và Hậu Thiên **Tài Thần Chiếu Cố** (6h).", "exp": 120, "coins": 450, "destiny": "tai_than_chieu_co"},
                {"weight": 20, "text": "Là sách giả vẽ linh tinh... Bạn tức tối nhận **Đạo Tâm Bất Ổn** (2h).", "exp": 60, "coins": 0, "destiny": "dao_tam_bat_on"},
            ],
        },
        "opt_b": {
            "label": "Từ chối khéo léo",
            "cost": 0,
            "outcomes": [
                {"weight": 70, "text": "Lão giả mỉm cười khen bạn giữ vững bản tâm. Nhận **+100 Tu Vi** & **Thuận Buồm Xuôi Gió** (4h).", "exp": 100, "coins": 0, "destiny": "thuan_buom_xuoi_gio"},
                {"weight": 30, "text": "Bạn bước đi bình an, nhặt được **+120 coin** rơi bên đường.", "exp": 50, "coins": 120, "destiny": None},
            ],
        },
    },
    {
        "id": "ancient_altar",
        "title": "Kỳ Ngộ: Tế Đàn Cổ Đại",
        "description": "Bạn tình cờ phát hiện một tế đàn rêu phong tỏa linh khí nhàn nhạt giữa rừng sâu.",
        "opt_a": {
            "label": "Ngồi thiền hấp thụ linh khí",
            "cost": 0,
            "outcomes": [
                {"weight": 45, "text": "Linh khí quán đỉnh! Nhận **+300 Tu Vi** và Hậu Thiên **Linh Tuyền Tẩy Lễ** (6h).", "exp": 300, "coins": 0, "destiny": "linh_tuyen_tay_le"},
                {"weight": 35, "text": "Phát hiện Hộ Tâm Đan trên bệ đá! Nhận **Hồng Phúc Tề Thiên** (4h) & **+150 Tu Vi**.", "exp": 150, "coins": 0, "destiny": "hong_phuc_te_thien"},
                {"weight": 20, "text": "Linh khí hỗn loạn làm hơi choáng váng, nhận **Đạo Tâm Bất Ổn** (2h) và **+120 Tu Vi**.", "exp": 120, "coins": 0, "destiny": "dao_tam_bat_on"},
            ],
        },
        "opt_b": {
            "label": "Tìm kiếm linh thạch quanh tế đàn",
            "cost": 0,
            "outcomes": [
                {"weight": 60, "text": "Đào được một hũ tiền cổ! Nhận **+380 coin**.", "exp": 60, "coins": 380, "destiny": None},
                {"weight": 25, "text": "Nhặt được bùa tài lộc phát sáng, nhận **Tài Thần Chiếu Cố** (6h).", "exp": 80, "coins": 150, "destiny": "tai_than_chieu_co"},
                {"weight": 15, "text": "Ánh sáng rương báu thu hút kẻ gian dòm ngó... Nhận **Lộ Tài Đáo Họa** (2h) và **+220 coin**.", "exp": 60, "coins": 220, "destiny": "lo_tai_dao_hoa"},
            ],
        },
    },
    {
        "id": "wandering_alchemist",
        "title": "Kỳ Ngộ: Luyện Đan Sư Du Hành",
        "description": "Một luyện đan sư vừa nổ lò mời bạn thử viên đan vừa ra lò với giá hữu nghị **200 coin**.",
        "opt_a": {
            "label": "Mua uống thử (-200 coin)",
            "cost": 200,
            "outcomes": [
                {"weight": 50, "text": "Là Cực Phẩm Tụ Linh Đan! Nhận **+420 Tu Vi** & **Hồng Phúc Tề Thiên** (4h).", "exp": 420, "coins": 0, "destiny": "hong_phuc_te_thien"},
                {"weight": 30, "text": "Đan hương lan tỏa thu hút vận may, nhận **Tài Thần Chiếu Cố** (6h) & **+200 Tu Vi**.", "exp": 200, "coins": 0, "destiny": "tai_than_chieu_co"},
                {"weight": 20, "text": "Đan dược hơi khét... Đau bụng nhận **Đạo Tâm Bất Ổn** (2h) nhưng cũng tăng **+150 Tu Vi**.", "exp": 150, "coins": 0, "destiny": "dao_tam_bat_on"},
            ],
        },
        "opt_b": {
            "label": "Giúp thu dọn tàn lò giúp lão",
            "cost": 0,
            "outcomes": [
                {"weight": 65, "text": "Lão cảm ơn tặng bạn **+180 coin** và **Thuận Buồm Xuôi Gió** (4h).", "exp": 90, "coins": 180, "destiny": "thuan_buom_xuoi_gio"},
                {"weight": 35, "text": "Bạn nhặt được mảnh linh thảo sót lại, nhận **+180 Tu Vi**.", "exp": 180, "coins": 50, "destiny": None},
            ],
        },
    },
    {
        "id": "silver_meteor",
        "title": "Kỳ Ngộ: Thiên Thạch Rơi Ban Đêm",
        "description": "Một luồng lưu tinh lướt qua bầu trời rơi xuống vùng ngoại ô không xa.",
        "opt_a": {
            "label": "Lập tức phi thân tới xem",
            "cost": 0,
            "outcomes": [
                {"weight": 45, "text": "Hấp thụ Tinh Thần Chi Lực! Nhận **+320 Tu Vi** và **Linh Tuyền Tẩy Lễ** (6h).", "exp": 320, "coins": 0, "destiny": "linh_tuyen_tay_le"},
                {"weight": 35, "text": "Nhặt được mảnh thiên thạch quý bán được **+420 coin** & **Thuận Buồm Xuôi Gió** (4h).", "exp": 100, "coins": 420, "destiny": "thuan_buom_xuoi_gio"},
                {"weight": 20, "text": "Khoe chiến lợi phẩm hơi to tiếng... Nhận **Lộ Tài Đáo Họa** (2h) & **+250 coin**.", "exp": 80, "coins": 250, "destiny": "lo_tai_dao_hoa"},
            ],
        },
        "opt_b": {
            "label": "Đứng từ xa chắp tay ước nguyện",
            "cost": 0,
            "outcomes": [
                {"weight": 55, "text": "Thiên đạo cảm ứng! Nhận **Hồng Phúc Tề Thiên** (4h) & **+120 Tu Vi**.", "exp": 120, "coins": 0, "destiny": "hong_phuc_te_thien"},
                {"weight": 45, "text": "Lòng thanh thản nhẹ nhàng, nhận **+140 Tu Vi** & **+100 coin**.", "exp": 140, "coins": 100, "destiny": None},
            ],
        },
    },
    {
        "id": "wandering_merchant",
        "title": "Kỳ Ngộ: Thương Nhân Lang Thang",
        "description": "Một thương nhân mặc áo choàng sờn cũ mở chiếc rương phát sáng trước mặt bạn: *'Hữu duyên gặp gỡ, giảm nửa giá lần đầu mỗi món trong cửa hàng!'*",
        "opt_a": {
            "label": "Nhận thẻ ưu đãi Thương Nhân (2h)",
            "cost": 0,
            "outcomes": [
                {"weight": 75, "text": "Nhận **Thương Nhân Lang Thang** (2h): Giảm **50%** giá lần mua đầu tiên của mỗi vật phẩm trong `/shop`!", "exp": 80, "coins": 0, "destiny": "thuong_nhan_lang_thang"},
                {"weight": 25, "text": "Thương nhân còn tặng thêm **+200 coin** làm quà gặp mặt cùng **Thương Nhân Lang Thang** (2h)!", "exp": 100, "coins": 200, "destiny": "thuong_nhan_lang_thang"},
            ],
        },
        "opt_b": {
            "label": "Hỏi thăm tin đồn chiếu bạc",
            "cost": 0,
            "outcomes": [
                {"weight": 50, "text": "Hứng thú dâng cao nhưng dính lời nguyền **Giới Hạn Dưới** (6h): chỉ có thể cược tối thiểu **1,000** trong Casino!", "exp": 120, "coins": 0, "destiny": "gioi_han_duoi"},
                {"weight": 50, "text": "Thương nhân rủ bạn chia lộc cùng đồng đạo! Kích hoạt **Có Phúc Cùng Hưởng** (6h): bạn và 2 người active bất kỳ tăng **+30%** `/work` và chia đều tiền làm việc.", "exp": 100, "coins": 0, "destiny": "co_phuc_cung_huong"},
            ],
        },
    },
]


INNATE_RARITY_WEIGHTS: list[tuple[str, float]] = [
    ("green", 42.0),
    ("blue", 30.0),
    ("purple", 17.0),
    ("orange", 8.5),
    ("red", 2.5),
]

BREAKTHROUGH_RARITY_WEIGHTS: list[tuple[str, float]] = [
    ("purple", 50.0),
    ("orange", 35.0),
    ("red", 15.0),
]


def _pick_weighted_rarity(weights: list[tuple[str, float]]) -> str:
    r = random.uniform(0.0, sum(w for _, w in weights))
    upto = 0.0
    for rar, weight in weights:
        upto += weight
        if r <= upto:
            return rar
    return weights[0][0]


def roll_innate_destinies(
    count: int = 3,
    *,
    exclude_codes: set[str] | tuple[str, ...] = (),
    guarantee_orange_plus: bool = False,
) -> list[DestinyDef]:
    """Roll `count` unique innate destinies; guarantees at least 1 Orange/Red when `guarantee_orange_plus=True`."""
    excluded = set(exclude_codes)
    chosen: list[DestinyDef] = []
    by_rarity: dict[str, list[DestinyDef]] = {}
    for d in INNATE_DESTINIES:
        by_rarity.setdefault(d.rarity, []).append(d)

    for idx in range(max(1, int(count))):
        if guarantee_orange_plus and idx == 0:
            rar = random.choices(["orange", "red"], weights=[77.0, 23.0], k=1)[0]
        else:
            rar = _pick_weighted_rarity(INNATE_RARITY_WEIGHTS)

        pool = [d for d in by_rarity.get(rar, []) if d.code not in excluded]
        if not pool:
            pool = [d for d in INNATE_DESTINIES if d.code not in excluded]
        if not pool:
            pool = list(INNATE_DESTINIES)
        pick = random.choice(pool)
        excluded.add(pick.code)
        chosen.append(pick)
    return chosen


def roll_breakthrough_choices(
    exclude_codes: set[str] | tuple[str, ...] = (),
    count: int = 3,
) -> list[DestinyDef]:
    """Roll `count` unique Nghịch Thiên Cải Mệnh choices not currently owned if possible."""
    excluded = set(exclude_codes)
    chosen: list[DestinyDef] = []
    by_rarity: dict[str, list[DestinyDef]] = {}
    for d in BREAKTHROUGH_DESTINIES:
        by_rarity.setdefault(d.rarity, []).append(d)

    for _ in range(max(1, int(count))):
        rar = _pick_weighted_rarity(BREAKTHROUGH_RARITY_WEIGHTS)
        pool = [d for d in by_rarity.get(rar, []) if d.code not in excluded]
        if not pool:
            pool = [d for d in BREAKTHROUGH_DESTINIES if d.code not in excluded]
        if not pool:
            pool = [d for d in BREAKTHROUGH_DESTINIES if d not in chosen]
        if not pool:
            break
        pick = random.choice(pool)
        excluded.add(pick.code)
        chosen.append(pick)
    return chosen


def pick_ky_ngo_scenario() -> dict[str, Any]:
    return random.choice(KY_NGO_SCENARIOS)


def pick_ky_ngo_outcome(
    opt_data: dict[str, Any],
    *,
    good_bonus_pct: int = 0,
    debuff_reduce_pct: int = 0,
) -> dict[str, Any]:
    outcomes = opt_data["outcomes"]
    weights: list[float] = []
    for o in outcomes:
        w = float(o["weight"])
        d_code = o.get("destiny")
        d_def = ALL_DESTINIES.get(d_code) if d_code else None
        if d_def and d_def.rarity == "gray" and debuff_reduce_pct > 0:
            w = max(1.0, w * (1.0 - min(80, debuff_reduce_pct) / 100.0))
        elif d_def and d_def.rarity in ("orange", "purple") and good_bonus_pct > 0:
            w = w * (1.0 + min(100, good_bonus_pct) / 100.0)
        weights.append(w)
    return random.choices(outcomes, weights=weights, k=1)[0]


def compute_modifiers(
    destiny_codes: list[str] | tuple[str, ...],
    *,
    innate_amp_pct: int = 0,
) -> dict[str, Any]:
    """Aggregate all active destiny effects into a normalized dict with anti-inflation Hard Caps.

    `innate_amp_pct`: hệ số cường hóa buff từ Tiên Thiên (từ Câu Chuyện Tài Lộc Quá Lớn: +10% hoặc +20%).
    """
    mods: dict[str, Any] = {
        "activity_coin_pct": 0,
        "exp_pct": 0,
        "work_reward_pct": 0,
        "daily_reward_pct": 0,
        "work_cd_reduce_pct": 0,
        "rob_cd_reduce_pct": 0,
        "id_steal_cd_reduce_pct": 0,
        "rob_payout_pct": 0,
        "id_steal_payout_pct": 0,
        "rob_refund_pct": 0,
        "rob_counter_bonus_pct": 0,
        "rob_chance_bonus": 0,
        "rob_fine_delta_pct": 0,
        "rob_defense_reduce_pct": 0,
        "rob_vulnerability_bonus": 0,
        "bank_cap_pct": 0,
        "bank_pct_bonus": 0,
        "bank_fee_reduce_pct": 0,
        "pay_tax_reduce_pct": 0,
        "shop_discount_pct": 0,
        "pve_cashback_pct": 0,
        "pve_cashback_cap": 0,
        "buff_duration_pct": 0,
        "ky_ngo_good_bonus_pct": 0,
        "ky_ngo_debuff_reduce_pct": 0,
        "voice_group_bonus_pct": 0,
        "pathway_material_bonus_pct": 0,
        "bank_interest_pct": 0,
        "bank_interest_cap": 0,
        "bank_interest_principal_cap": 0,
        "iron_shoe_cap_pct": 0,
        "surplus_value_cap": 0,
        "wandering_merchant_discount_pct": 0,
        "casino_min_bet_floor": 0,
        "pet_synergy_diff_tiers_pct": 0,
        "pet_duo_bonus_pct": 0,
        "pet_duo_same_bonus_pct": 0,
        "pet_max_slots_override": 0,
        "pet_synergy_same_trio_pct": 0,
        "has_daily_reversal": False,
        "has_hap_tinh": False,
        "has_than_tai_streak": False,
        "has_bach_chien": False,
        "work_crippled_99": False,
        "forbid_rob_and_steal": False,
        "has_bank_interest": False,
        "has_slow_and_steady": False,
        "has_iron_shoe_dancer": False,
        "has_engine_overload": False,
        "has_surplus_value": False,
        "has_blind_steal_guess": False,
        "has_wandering_merchant": False,
        "has_shared_blessing": False,
    }

    _MAX_KEYS = {
        "pve_cashback_cap",
        "bank_interest_pct",
        "bank_interest_cap",
        "bank_interest_principal_cap",
        "iron_shoe_cap_pct",
        "surplus_value_cap",
        "wandering_merchant_discount_pct",
        "casino_min_bet_floor",
        "pet_max_slots_override",
    }
    _INNATE_AMP_KEYS = {
        "activity_coin_pct",
        "exp_pct",
        "work_reward_pct",
        "daily_reward_pct",
        "work_cd_reduce_pct",
        "rob_cd_reduce_pct",
        "id_steal_cd_reduce_pct",
        "rob_payout_pct",
        "id_steal_payout_pct",
        "rob_refund_pct",
        "rob_counter_bonus_pct",
        "rob_defense_reduce_pct",
        "bank_cap_pct",
        "bank_pct_bonus",
        "pathway_material_bonus_pct",
    }
    amp_mult = 1.0 + max(0, int(innate_amp_pct)) / 100.0

    for code in destiny_codes:
        d = ALL_DESTINIES.get(code)
        if not d:
            continue
        for k, v in d.effects.items():
            if isinstance(v, bool):
                mods[k] = bool(mods.get(k, False) or v)
            elif k in _MAX_KEYS:
                mods[k] = max(int(mods.get(k, 0)), int(v))
            elif k in mods:
                val = int(v)
                if d.layer == "innate" and amp_mult > 1.0 and k in _INNATE_AMP_KEYS and val > 0:
                    val = int(round(val * amp_mult))
                mods[k] = int(mods[k]) + val

    # Anti-inflation Hard Caps (mở rộng trần work_reward_pct khi có Chậm Mà Chắc / Có Phúc Cùng Hưởng)
    work_reward_cap = 180 if mods["has_slow_and_steady"] else 90
    mods["activity_coin_pct"] = max(-20, min(45, int(mods["activity_coin_pct"])))
    mods["exp_pct"] = max(0, min(90, int(mods["exp_pct"])))
    mods["work_reward_pct"] = max(-25, min(work_reward_cap, int(mods["work_reward_pct"])))
    mods["daily_reward_pct"] = max(0, min(55, int(mods["daily_reward_pct"])))
    mods["work_cd_reduce_pct"] = max(0, min(50, int(mods["work_cd_reduce_pct"])))
    mods["rob_cd_reduce_pct"] = max(0, min(50, int(mods["rob_cd_reduce_pct"])))
    mods["id_steal_cd_reduce_pct"] = max(0, min(50, int(mods["id_steal_cd_reduce_pct"])))
    mods["rob_payout_pct"] = max(0, min(40, int(mods["rob_payout_pct"])))
    mods["id_steal_payout_pct"] = max(0, min(40, int(mods["id_steal_payout_pct"])))
    mods["rob_refund_pct"] = max(0, min(70, int(mods["rob_refund_pct"])))
    mods["rob_counter_bonus_pct"] = max(0, min(50, int(mods["rob_counter_bonus_pct"])))
    mods["rob_chance_bonus"] = max(-20, min(25, int(mods["rob_chance_bonus"])))
    mods["rob_fine_delta_pct"] = max(-40, min(30, int(mods["rob_fine_delta_pct"])))
    mods["rob_defense_reduce_pct"] = max(0, min(60, int(mods["rob_defense_reduce_pct"])))
    mods["rob_vulnerability_bonus"] = max(0, min(20, int(mods["rob_vulnerability_bonus"])))
    mods["bank_cap_pct"] = max(0, min(100, int(mods["bank_cap_pct"])))
    mods["bank_pct_bonus"] = max(0, min(20, int(mods["bank_pct_bonus"])))
    mods["bank_fee_reduce_pct"] = max(0, min(100, int(mods["bank_fee_reduce_pct"])))
    mods["pay_tax_reduce_pct"] = max(0, min(100, int(mods["pay_tax_reduce_pct"])))
    mods["shop_discount_pct"] = max(0, min(15, int(mods["shop_discount_pct"])))
    mods["pve_cashback_pct"] = max(0, min(20, int(mods["pve_cashback_pct"])))
    mods["pve_cashback_cap"] = max(0, min(3000, int(mods["pve_cashback_cap"])))
    mods["buff_duration_pct"] = max(0, min(35, int(mods["buff_duration_pct"])))
    mods["ky_ngo_good_bonus_pct"] = max(0, min(80, int(mods["ky_ngo_good_bonus_pct"])))
    mods["ky_ngo_debuff_reduce_pct"] = max(0, min(60, int(mods["ky_ngo_debuff_reduce_pct"])))
    mods["voice_group_bonus_pct"] = max(0, min(35, int(mods["voice_group_bonus_pct"])))
    mods["pathway_material_bonus_pct"] = max(0, min(15, int(mods["pathway_material_bonus_pct"])))
    return mods


def compute_work_payout(
    raw_reward: int,
    *,
    destiny_mods: dict[str, Any],
    pathway_work_pct: int = 0,
    pet_work_pct: int = 0,
    story_work_pct: int = 0,
    tier_unknown_work_pct: int = 0,
    story_amp_pct: float = 0.0,
    iron_shoe_stack_pct: int = 0,
    wallet_cash: int = 0,
) -> dict[str, Any]:
    """Công thức tính thưởng /work 3 tầng chuẩn hóa:
    Work = Work_cơ_bản * (1 + TiênThiên + NghịchThiên + Path + Pet) * (1 + Story) * (1 + Tier???)
    + Giá trị thặng dư (chỉ nhân buff Story).
    """
    base = max(1, int(raw_reward))
    # Chậm Mà Chắc: chuyển toàn bộ % giảm CD work (kể cả Vũ Công Thiết Hài) thành +1.2% work mỗi 1%
    cd_convert_bonus = 0.0
    if destiny_mods.get("has_slow_and_steady"):
        total_cd_red = max(0, int(destiny_mods.get("work_cd_reduce_pct", 0))) + max(0, int(iron_shoe_stack_pct))
        total_cd_red = min(70, total_cd_red)
        cd_convert_bonus = total_cd_red * 1.2

    tier1_pct = (
        float(destiny_mods.get("work_reward_pct", 0))
        + cd_convert_bonus
        + float(pathway_work_pct)
        + float(pet_work_pct)
    )
    amp_mult = 1.0 + max(0.0, float(story_amp_pct)) / 100.0
    eff_story_pct = max(0.0, float(story_work_pct)) * amp_mult
    eff_tier3_pct = max(0.0, float(tier_unknown_work_pct)) * amp_mult

    val = base * max(0.1, 1.0 + tier1_pct / 100.0)
    val = val * (1.0 + eff_story_pct / 100.0)
    val = val * (1.0 + eff_tier3_pct / 100.0)

    # Giá trị thặng dư: +0.5% tổng tiền mặt, cap 200, chỉ áp dụng buff Story
    surplus_bonus = 0
    if destiny_mods.get("has_surplus_value") and wallet_cash > 0:
        cap = int(destiny_mods.get("surplus_value_cap", 200) or 200)
        raw_surplus = min(cap, int(wallet_cash * 0.005))
        if raw_surplus > 0:
            surplus_bonus = max(1, int(round(raw_surplus * (1.0 + eff_story_pct / 100.0))))

    total = max(1, int(round(val)) + surplus_bonus)

    # Chỉ Một Con Đường: giảm 99% giá trị /work
    if destiny_mods.get("work_crippled_99"):
        total = max(1, int(round(total * 0.01)))

    return {
        "total": total,
        "tier1_pct": round(tier1_pct, 2),
        "story_pct": round(eff_story_pct, 2),
        "tier3_pct": round(eff_tier3_pct, 2),
        "surplus_bonus": surplus_bonus,
        "cd_convert_bonus": round(cd_convert_bonus, 2),
    }
