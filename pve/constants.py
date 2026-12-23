"""Hằng số cốt lõi của hệ thống PvE Trấn Yêu Tháp."""

from __future__ import annotations

SLOT_IDS: tuple[str, ...] = (
    "weapon",
    "offhand",
    "helmet",
    "armor",
    "boots",
    "ring",
    "necklace",
)

SET_SLOT_IDS: tuple[str, ...] = ("helmet", "armor", "boots", "necklace")

RARITY_IDS: tuple[str, ...] = ("pham", "luc", "lam", "tim", "cam", "do")

RARITY_INDEX: dict[str, int] = {rid: idx for idx, rid in enumerate(RARITY_IDS)}

SCHOOL_IDS: tuple[str, ...] = (
    "kiem_tu",
    "vo_phu",
    "phu_luc",
    "nho_gia",
    "binh_gia",
    "mac_gia",
)

TWO_HANDED_WEAPON_IDS: frozenset[str] = frozenset(
    {
        "trong_kiem",
        "song_chuy",
        "truong_thuong",
        "cuong_cung",
        "co_cam",
    }
)

# Trần chỉ số nhân vật theo SPEC §3 (đơn vị %)
STAT_CAPS: dict[str, float] = {
    "crit": 75.0,
    "pen": 40.0,
    "ls": 20.0,
    "dr": 30.0,
    "ten": 60.0,
    "regen": 5.0,
    "mf": 50.0,
}

# Cài đặt mặc định của nhân vật PvE
DEFAULT_CHARACTER_SETTINGS: dict[str, str] = {
    "display_mode": "day_du",  # day_du | gon
    "auto_dismantle": "none",  # none | pham | luc | lam
    "auto_equip": "off",  # off | on
    "auto_use_items": "on",  # on | off (AI Khiêu Chiến tự dùng Đại Hoàn Đan khi cần)
}

# Danh sách tất cả mã hiệu ứng (Set 4 món + Pháp Bảo Cam/Đỏ có tên) phải có handler trong combat engine
ALL_REGISTERED_EFFECT_CODES: frozenset[str] = frozenset(
    {
        # Set 4 món
        "set_thu_linh_4",
        "set_thach_khoi_4",
        "set_doc_giao_4",
        "set_viem_ma_4",
        "set_han_long_4",
        # Cam không phải binh khí
        "unique_truy_phong_hai",
        "unique_kinh_cuc_quan",
        "unique_thach_tam_dao_bao",
        "unique_liep_sat_quan",
        "unique_hon_don_hoa_gioi",
        "unique_suong_hoa_dao_bao",
        "unique_lang_ba_bang_hai",
        "unique_huyet_nguyet_ngoc_boi",
        "unique_tu_bao_gioi_chi",
        # Cam binh khí / phụ khí
        "unique_am_da_song_kiem",
        "unique_loi_am_song_chuy",
        "unique_huyet_ma_dao",
        "unique_xuan_thu_gioi_xich",
        "unique_ba_vuong_thuong",
        "unique_phan_thien_phu_hap",
        "unique_xao_thu_khoi_ti",
        "unique_thien_co_no",
        # Đỏ (8 Pháp Bảo)
        "unique_khai_thien_dao",
        "unique_hu_vo_song_kiem",
        "unique_tinh_ha_phu_but",
        "unique_thanh_nhan_gioi_xich",
        "unique_tran_quoc_than_thuan",
        "unique_van_co_khoi_ti",
        "unique_thoi_khong_gioi_chi",
        "unique_niet_ban_ngoc_boi",
    }
)

# 8 Thiên Kiếp tuần của Tâm Ma Vực (Tầng 51 → ∞)
ABYSS_AFFIX_IDS: tuple[str, ...] = (
    "bang_tam",
    "thiet_giap",
    "huyet_kho",
    "phan_chan",
    "tat_phong",
    "cuong_bao",
    "loi_kiep",
    "hu_vo_giap",
)

# 12 Linh Văn Khắc Linh (mở khóa ở Cường Hóa +12 sau khi qua Tầng 50)
ENGRAVING_IDS: tuple[str, ...] = (
    "lv_cuong_cong",
    "lv_pha_khien",
    "lv_truy_menh",
    "lv_bao_liet",
    "lv_khai_thuan",
    "lv_phan_thu",
    "lv_bat_khuat",
    "lv_ho_than",
    "lv_toc_hanh",
    "lv_cam_lieu",
    "lv_khoi_linh",
    "lv_linh_van_hoi",
)
