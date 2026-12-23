"""Cẩm Nang Tân Thủ & Tra Cứu Toàn Tập cho hệ thống PvE Trấn Yêu Tháp (giao diện chia Tab tương tác)."""

from __future__ import annotations

import disnake

import config
from pve.data import get_game_data
from utils.ui import Theme, format_duration, make_embed, warning_embed

GUIDE_TABS: list[tuple[str, str, str]] = [
    ("tong_quan", "1. Tổng Quan & Tân Thủ", "Lộ trình 5 bước bắt đầu, Linh Lực và trần Cấp theo Cảnh Giới"),
    ("luu_phai", "2. Sáu Lưu Phái & Thần Thông", "Đặc trưng 6 Lưu Phái Kiếm Lai và Bản Mệnh Thần Thông"),
    ("binh_khi", "3. Binh Khí (16 Chính + 8 Phụ)", "Luật Song Thủ, sở trường và toàn bộ 24 Kỹ năng Binh Khí"),
    ("phap_bao", "4. Pháp Bảo, Phẩm, Set & Đồ Đỏ", "7 ô trang bị, 6 phẩm màu, Bảo hiểm Cam 80, 5 bộ Set & Unique"),
    ("lo_ren", "5. Lò Rèn Thống Nhất & Endgame", "Cường Hóa, Tẩy Luyện, Tế Luyện, Khắc Linh Văn, Tinh Luyện Đỏ"),
    ("chien_dau", "6. Chiến Đấu, Tâm Ma Vực & Tổ Đội", "Đánh Boss, Tâm Ma Vực Tầng 51+ và Bí Cảnh Tổ Đội 2–4 người"),
    ("hung_thu", "7. Hung Thú, Tài Nguyên & Lệnh", "World Boss 12:00 VN, bảng tài nguyên và tra cứu nhanh câu lệnh"),
]

GUIDE_TAB_CHOICES: dict[str, str] = {label: key for key, label, _ in GUIDE_TABS}


def _cfg_int(pve_cfg: dict, key: str, default: int) -> int:
    val = pve_cfg.get(key)
    if val is None:
        return int(default)
    try:
        return int(val)
    except (TypeError, ValueError):
        return int(default)


def build_pve_guide_embed(
    tab_key: str = "tong_quan",
    *,
    requester: disnake.abc.User | None = None,
) -> disnake.Embed:
    """Tạo Embed nội dung chi tiết cho từng Tab trong Cẩm Nang Trấn Yêu Tháp."""
    gd = get_game_data()
    pve_cfg = config.get_setting("PVE_CONFIG", {}) or {}
    st_max = _cfg_int(pve_cfg, "stamina_max", 120)
    regen_sec = _cfg_int(pve_cfg, "stamina_regen_sec", 180)
    regen_min = max(1, round(regen_sec / 60))
    full_refill_txt = format_duration(st_max * regen_sec)
    hunt_cost = _cfg_int(pve_cfg, "hunt_cost", 5)
    boss_cost = _cfg_int(pve_cfg, "boss_cost", 20)
    refund_pct = _cfg_int(pve_cfg, "loss_stamina_refund_pct", 50)
    spawn_h = _cfg_int(pve_cfg, "raid_spawn_hour", 12)
    raw_hunt_raid = pve_cfg.get("hunt_raid_spawn_chance")
    hunt_raid_chance = 0.5 if raw_hunt_raid is None else float(raw_hunt_raid)
    hunt_raid_txt = f"{hunt_raid_chance:g}%"

    tab_keys = [k for k, _, _ in GUIDE_TABS]
    if tab_key not in tab_keys:
        tab_key = "tong_quan"
    page_no = tab_keys.index(tab_key) + 1
    total_pages = len(tab_keys)
    footer_txt = f"Cẩm Nang Trấn Yêu Tháp • Mục {page_no}/{total_pages} • Chọn menu bên dưới để chuyển tab"

    if tab_key == "tong_quan":
        embed = make_embed(
            title="Cẩm Nang Trấn Yêu Tháp — 1. Tổng Quan & Lộ Trình Tân Thủ",
            description=(
                "**Trấn Yêu Tháp** là hệ thống nhập vai PvE gồm **5 Khu Vực × 10 Tầng (Cấp 1–50)** gắn liền trực tiếp với "
                "**Tu Vi, Cảnh Giới, Khí Vận** và tiền tệ **Shiina Coin (SC)** sẵn có của server.\n"
                "*Triết lý cốt lõi:* **Trang bị quyết định ~75–80% sức mạnh và bộ chiêu thức**, Lưu Phái là bản sắc phụ trợ."
            ),
            color=Theme.PRIMARY,
            footer=footer_txt,
            requester=requester,
        )
        embed.add_field(
            name="Lộ trình 5 bước trong 2 phút cho người mới",
            value=(
                "1. Gõ `/pve nhanvat` → Chọn **1 trong 6 Lưu Phái** miễn phí và nhận ngay **Vũ Khí Chính khởi đầu**.\n"
                "2. Gõ `/pve sanyeu so_lan:5` → Đánh quái tự động để kiếm Tu Vi, SC, Huyền Thiết và nhặt Pháp Bảo. "
                "Mỗi tầng thường thắng **3 trận** sẽ tự mở tầng tiếp theo.\n"
                "3. Gõ `/phapbao kho` hoặc bấm **Kho & Mặc Đồ** trong `/pve nhanvat` → Lắp đủ 7 ô Pháp Bảo mạnh nhất bằng giao diện chọn trực tiếp.\n"
                "4. Khi mở tới **Tầng 5** (hoặc 10, 15, ..., 50), gõ `/pve khieuchien` → Đánh **Yêu Vương theo lượt** bằng nút bấm để phá cổng tầng và nhận Pháp Bảo chắc chắn.\n"
                f"5. Mỗi ngày làm `/pve nhiemvu` (3 nhiệm vụ Tông Môn) và tham gia `/hungthu xem` lúc **{spawn_h:02d}:00 giờ VN**."
            ),
            inline=False,
        )
        embed.add_field(
            name="Linh Lực & Cấp độ liên thông Tu Luyện",
            value=(
                f"• **Linh Lực:** tối đa **{st_max}**, tự hồi **1 điểm mỗi {regen_min} phút** *(đầy bình sau {full_refill_txt})*. Săn Yêu tốn `{hunt_cost}`, Khiêu Chiến tốn `{boss_cost}` *(thua hoặc rút lui được hoàn lại {refund_pct}%)*.\n"
                "• **Cấp (1–50):** tính thẳng từ tổng **Tu Vi** (nhận từ cả PvE lẫn Chat/Voice). Các dòng Khí Vận tăng `% Tu Vi` đều có tác dụng trong tháp!\n"
                "• **Trần Cấp theo Cảnh Giới:** Phàm Nhân `7` → Luyện Khí `11` → Trúc Cơ `17` → Kết Tinh `23` → Kim Đan `30` → Nguyên Anh `38` → Hóa Thần `47` → Đăng Tiên `50`. "
                "Khi chạm trần, Tu Vi vẫn tích lũy bình thường — hãy gõ `/dotpha` để mở giới hạn cấp!"
            ),
            inline=False,
        )
        return embed

    if tab_key == "luu_phai":
        lines: list[str] = []
        for scfg in gd.schools.values():
            pas = scfg["passive"]
            sig = scfg["signature"]
            stat_parts = []
            for sk, sv in (scfg.get("stats") or {}).items():
                lbl = {
                    "crit": "Bạo Kích",
                    "cdmg": "Bạo Thương",
                    "hp_pct": "Sinh Lực",
                    "atk_pct": "Công",
                    "def_pct": "Thủ",
                }.get(sk, sk)
                stat_parts.append(f"+{sv}% {lbl}")
            tilt_txt = f" *({', '.join(stat_parts)})*" if stat_parts else ""
            lines.append(
                f"**{scfg['name']}**{tilt_txt}\n"
                f"• *Nội tại — {pas['name']}:* {pas['description']}\n"
                f"• *Thần Thông — {sig['name']}:* {sig['description']}"
            )
        return make_embed(
            title="Cẩm Nang Trấn Yêu Tháp — 2. Sáu Lưu Phái & Bản Mệnh Thần Thông",
            description=(
                "**Mọi Lưu Phái đều trang bị được tất cả 16 Vũ Khí Chính và 8 Vũ Khí Phụ.**\n"
                "Khi cầm Vũ Khí Chính trùng họ Lưu Phái của mình, bạn nhận thêm **+8% Công chính** (Sở trường). "
                "Muốn đổi Lưu Phái về sau, mua **Chuyển Tu Đan** trong `/shop` rồi gõ `/use`.\n\n"
                + "\n\n".join(lines)
            ),
            color=Theme.GOLD,
            footer=footer_txt,
            requester=requester,
        )

    if tab_key == "binh_khi":
        w_lines: list[str] = []
        for w in gd.weapons.values():
            sch = gd.schools[w["family"]]
            two = " **[Song Thủ]**" if w.get("two_handed") else ""
            sk = w["skill"]
            eff_cd = max(1, int(sk["cd"]) - (1 if w.get("two_handed") else 0))
            w_lines.append(f"• [{sch['name']}] **{w['name']}**{two}: *{sk['name']}* (CD {eff_cd}) — {sk['description']}")

        o_lines: list[str] = []
        for o in gd.offhands.values():
            sk = o["skill"]
            o_lines.append(f"• **{o['name']}**: *{sk['name']}* (CD {sk['cd']}) — {sk['description']}")

        embed = make_embed(
            title="Cẩm Nang Trấn Yêu Tháp — 3. Hệ Thống Binh Khí (16 Vũ Khí Chính & 8 Vũ Khí Phụ)",
            description=(
                "Kỹ năng chiến đấu đến trực tiếp từ vũ khí bạn đang cầm:\n"
                "• **Vũ khí 1 Tay + Vũ Khí Phụ:** có cả **Binh Khí Kỹ** lẫn **Phụ Khí Kỹ** (linh hoạt tạo khiên, hồi máu, phản đòn, khống chế, gọi khôi lỗi).\n"
                "• **Vũ khí Song Thủ (2 Tay):** không dùng được ô Vũ Khí Phụ, bù lại nhận **+12% Công chính** và **giảm 1 lượt hồi Binh Khí Kỹ**."
            ),
            color=Theme.INFO,
            footer=footer_txt,
            requester=requester,
        )
        embed.add_field(name="16 Vũ Khí Chính (nửa đầu)", value="\n".join(w_lines[:8]), inline=False)
        embed.add_field(name="16 Vũ Khí Chính (nửa sau)", value="\n".join(w_lines[8:]), inline=False)
        embed.add_field(name="8 Vũ Khí Phụ", value="\n".join(o_lines), inline=False)
        return embed

    if tab_key == "phap_bao":
        r_lines = [
            f"{rcfg['emoji']} **{rcfg['name']}** — Hệ số `×{rcfg['mult']:.2f}` • `{rcfg['affix_count']}` dòng Affix • Cường hóa tối đa `+{rcfg['max_enhance']}` • Luyện hóa `{rcfg['dust']} Linh Trần`"
            for rcfg in (gd.rarities[rid] for rid in gd.items_base["rarity_order"])
        ]
        s_lines = [
            f"• **Bộ {scfg['name']}** *(Boss Tầng {scfg['boss_floor']})*: **2 món** {scfg['bonus_2']['description']} | **4 món** {scfg['bonus_4']['description']}"
            for scfg in gd.sets.values()
        ]
        embed = make_embed(
            title="Cẩm Nang Trấn Yêu Tháp — 4. Pháp Bảo, Phẩm Màu, Set & Đồ Đỏ",
            description=(
                "**7 vị trí trang bị:** Vũ Khí Chính (Công), Vũ Khí Phụ (Thủ), Mũ (SL), Quần Áo (Thủ+SL), Giày (Tốc+Thủ), Nhẫn (Công+Bạo Kích), Dây Chuyền (SL+Bạo Thương).\n"
                "• **Phẩm Chất (0–100%):** dao động `±10%` chỉ số chính.\n"
                "• **Trần chỉ số:** Bạo Kích `75%` • Phá Giáp `40%` • Hấp Huyết `20%` • Hộ Thể `30%` • Định Thần `60%` • Hồi Nguyên `5%` • Cơ Duyên `50%`."
            ),
            color=Theme.PRIMARY,
            footer=footer_txt,
            requester=requester,
        )
        embed.add_field(name="6 Phẩm Màu & Bảo Hiểm Cam (80 lần)", value="\n".join(r_lines) + "\n*(Mỗi 80 lần mở đồ từ Boss/Rương chưa ra Cam sẽ chắc chắn nổ 🟧 Cam!)*", inline=False)
        embed.add_field(name="5 Bộ Trang Phục (Set Tím 4 món: Mũ · Quần Áo · Giày · Dây Chuyền)", value="\n".join(s_lines), inline=False)
        embed.add_field(
            name="Pháp Bảo Cam & Đỏ Có Tên (Unique)",
            value=(
                "• **17 Pháp Bảo Cam có tên:** rơi từ các Yêu Vương tầng 10–50 và Rương Hung Thú, mang **Dòng Truyền Thuyết** độc nhất.\n"
                "• **8 Pháp Bảo Đỏ (Thiên Ấn):** rơi ở Khu 5 / Kim Rương (Cấp ≥ 41) hoặc gom đủ **15 Mảnh Thiên Đạo** gõ `/pve luyenche` để tự chọn món!"
            ),
            inline=False,
        )
        return embed

    if tab_key == "lo_ren":
        embed = make_embed(
            title="Cẩm Nang Trấn Yêu Tháp — 5. Lò Rèn Thống Nhất & Endgame",
            description=(
                "Gõ **`/phapbao loren`** (hoặc bấm nút **Lò Rèn** trong Kho / Hồ Sơ) để mở **1 bảng tương tác duy nhất** "
                "cho toàn bộ tính năng rèn đồ — không cần gõ mã ID thủ công!"
            ),
            color=Theme.GOLD,
            footer=footer_txt,
            requester=requester,
        )
        embed.add_field(
            name="Cường Hóa (+1→+15), Tẩy Luyện, Kế Thừa & Hoán Hình",
            value=(
                "• **Cường Hóa (+1→+15):** mỗi cấp **+4% chỉ số chính**, tốn SC + **Huyền Thiết** (không vỡ đồ). "
                "Thất bại tích lũy **+50% tỉ lệ gốc** (Thiên Công). Từ **+13→+15** thất bại tụt 1 cấp — bật **Hộ Phù** (`/pve conghien`) chống tụt và **Thiên Công Phù** (`/shop`) +5% tỉ lệ.\n"
                "• **Mài Giũa & Tẩy Luyện:** *Mài Giũa* giữ loại dòng để roll lại số; *Tẩy Luyện* đổi cả loại + số (chi phí ×1.5 mỗi lần, tối đa ×8; dòng cố định Set luôn khóa an toàn).\n"
                "• **Kế Thừa & Hoán Hình:** chuyển cấp Cường Hóa sang món mới cùng ô (30% SC + Linh Trần), hoặc đổi loại Vũ Khí Chính/Phụ thường giữ nguyên phẩm & cường hóa.\n"
                "• **Luyện Hóa & Kho:** phân giải đồ dư lấy **Linh Trần** + hoàn 50% Huyền Thiết; dùng `/phapbao khoa` khóa đồ và `/phapbao morong` (+20 ô)."
            ),
            inline=False,
        )
        embed.add_field(
            name="Nâng Cấp Endgame: Tế Luyện, Khắc Linh Văn & Tinh Luyện Đồ Đỏ",
            value=(
                "• **Tế Luyện (mở sau Tầng 50):** **Thăng Cấp iLv → 50** cho Pháp Bảo Tím/Cam/Đỏ (giúp Set tầng thấp & Unique Cam luôn mạnh ở Endgame) và **Thăng Phẩm Set Tím → Cam** (tối đa `+15`, mở thêm dòng Affix thứ 4, giữ nguyên bộ Set).\n"
                "• **Khắc Linh Văn (cần +12 & qua Tầng 50):** dùng **Linh Văn Thạch** khắc **1 trong 12 Linh Văn** chiến đấu *(Cường Công, Phá Khiên, Truy Mệnh, Bạo Liệt, Khai Thuẫn, Phản Thủ, Bất Khuất, Hộ Thân, Tốc Hành, Cấm Liệu, Khôi Linh, Linh Văn Hồi)* — hỗ trợ *Khắc Mới* hoặc *Mài Giũa* chỉ số.\n"
                "• **Tinh Luyện Đồ Đỏ (Bậc 1 → 5):** khuếch đại trực tiếp Thiên Ấn của 8 Pháp Bảo Đỏ bằng **Mảnh Thiên Đạo** hoặc dung hợp **1 món Đồ Đỏ trùng tên** trong kho.\n"
                "• **Luyện Chế Đỏ (15 Mảnh):** rèn trực tiếp 1 trong 8 Pháp Bảo Đỏ ngay trong `/phapbao loren` hoặc `/pve luyenche`."
            ),
            inline=False,
        )
        return embed

    if tab_key == "chien_dau":
        z_lines = []
        for zid in sorted(gd.zones.keys()):
            z = gd.zones[zid]
            sb = gd.bosses_by_floor[z["sub_boss_floor"]]
            mb = gd.bosses_by_floor[z["boss_floor"]]
            z_lines.append(
                f"**Khu {zid} — {z['name']}** *(Tầng {z['floor_min']}–{z['floor_max']})*: "
                f"Tầng {sb['floor']} *{sb['name']}* • Tầng {mb['floor']} **{mb['name']}**"
            )
        embed = make_embed(
            title="Cẩm Nang Trấn Yêu Tháp — 6. Chiến Đấu, Tâm Ma Vực & Bí Cảnh Tổ Đội",
            description=(
                "Trận đánh vận hành bằng **Thanh Hành Động 1000 điểm** (mỗi nhịp cộng `Tốc`, ai chạm 1000 sẽ ra đòn). "
                "`/pve sanyeu` đánh tự động nhanh; `/pve khieuchien` & `/pve vuc` cho bạn điều khiển từng lượt bằng Button."
            ),
            color=Theme.GAME,
            footer=footer_txt,
            requester=requester,
        )
        embed.add_field(
            name="4 Mẹo sống còn khi Khiêu Chiến Yêu Vương (`/pve khieuchien`)",
            value=(
                "1. **Đọc cảnh báo [Tụ Lực]:** cứ mỗi hành động thứ `4, 8, 12...`, Boss tung đòn **200% sát thương** (có cảnh báo trước 1 lượt). "
                "Lúc đó hãy bật **Vũ Khí Phụ phòng thủ** (Hộ Thuẫn, Hồ Lô, Bát Quái Kính), Thần Thông tạo khiên, hoặc bấm **Thủ Thế** (−50% sát thương nhận + hồi 5% SL)!\n"
                "2. **Đan dược & AI Tự động:** mỗi trận Boss cấp sẵn **3 Hồi Huyết Đan miễn phí** (+30% SL/viên) và cho dùng tối đa **1 Đại Hoàn Đan** (+50% SL, `/shop`). Khi bấm **Tự động**, AI chiến thuật được phép tự dùng đan khi nguy kịch (bật/tắt tại trận hoặc `/pve caidat`).\n"
                "3. **Khắc chế cơ chế Boss:** ví dụ *Thụ Yêu Ngàn Năm* & *Tam Đầu Độc Giao* rất sợ hiệu ứng **Bỏng / Cấm hồi máu** (Phù Hạp, Sơn Thủy Cấm Chế Phù); *Cổ Thạch Khôi Lỗi* Thủ cực dày nên ưu tiên vũ khí có **Phá Giáp** (Trường Thương, Trọng Kiếm, Phù Bút, Cổ Cầm).\n"
                "4. **Tránh kéo quá dài:** giới hạn trận là **30 lượt**; từ **lượt 20** Boss sẽ **Cuồng Nộ (+50% Công)** *(riêng Viêm Ma Vương từ lượt 15)*."
            ),
            inline=False,
        )
        embed.add_field(name="5 Khu Vực & 10 Yêu Vương Trấn Tháp", value="\n".join(z_lines), inline=False)
        embed.add_field(
            name="Endgame: Tâm Ma Vực (`/pve vuc`) & Bí Cảnh Tổ Đội (`/pve bicanh`)",
            value=(
                "• **Tâm Ma Vực (`/pve vuc` — Tầng 51 → ∞):** mở sau khi hạ Yêu Vương Tầng 50. Chiến đấu **nhiều đợt liên tiếp** "
                "(2 đợt thường / 3 đợt tầng Boss 55, 60...) giữ nguyên SL, khiên, CD (hồi 10% SL giữa đợt). Mỗi tuần xoay vòng **Thiên Kiếp** "
                "(2–3 hiệu ứng toàn trận); nhận **Linh Văn Thạch**, trang bị iLv 50, **Mốc Thưởng Mùa** và đua **BXH Tâm Ma Vực**!\n"
                "• **Bí Cảnh Tổ Đội (`/pve bicanh` — Co-op 2–4 người):** mở từ Cấp 40 (hoặc qua Tầng 40), **3 vé miễn phí/tuần** *(thua hoàn vé)*. "
                "Phối hợp 6 Lưu Phái (Tank hút đòn & khiên nhóm, Nho Gia phá giáp chung, Như Ý giải khống chế cả đội, Kiếm Tu/Võ Phu dồn sát thương) "
                "chinh phục **3 Cấm Địa 3 Giai Đoạn** săn **Linh Văn Thạch**, Mảnh Thiên Đạo và thưởng **MVP**!"
            ),
            inline=False,
        )
        return embed

    # tab_key == "hung_thu"
    embed = make_embed(
        title="Cẩm Nang Trấn Yêu Tháp — 7. Hung Thú Giáng Thế, Tài Nguyên & Câu Lệnh",
        description=(
            f"**Hung Thú Giáng Thế (`/hungthu xem|tancong|muave|thongke`)** là World Boss chung của cả server:\n"
            f"• Xuất hiện lúc **{spawn_h:02d}:00 giờ VN** hằng ngày (tồn tại 22 giờ), và mỗi lượt `/pve sanyeu` cũng có **{hunt_raid_txt}** cơ hội đánh thức Hung Thú nếu server chưa có kỳ đang hoạt động!\n"
            "• Mỗi người có **3 vé miễn phí/ngày** (mua thêm tối đa 2 vé bằng SC). Điều kiện nhận thưởng: **Cảnh Giới ≥ Luyện Khí, Cấp ≥ 10** và tài khoản Discord ≥ 14 ngày.\n"
            "• Hạ gục nhận **Bảo Rương (Đồng → Ngân → Kim → Thiên Đạo)** lưu trong **Túi PvE (`/pve tui`)** để tự khai ấn Gacha bất cứ lúc nào + **Điểm Cống Hiến**; đòn kết liễu nhận thêm Ngân Rương + danh hiệu **「Trảm Yêu Giả」**!"
        ),
        color=Theme.INFO,
        footer=footer_txt,
        requester=requester,
    )
    embed.add_field(
        name="Bảng Tài Nguyên PvE",
        value=(
            "• **Shiina Coin (SC) & Tu Vi:** tiền & EXP chung của server, nhận từ Săn Yêu, Boss, Nhiệm Vụ, Rương.\n"
            "• **Huyền Thiết:** chỉ rơi trong PvE → dùng để **Cường Hóa** & **Tế Luyện**.\n"
            "• **Linh Trần:** nhận khi **Luyện Hóa** Pháp Bảo → dùng cho **Tẩy Luyện, Kế Thừa, Hoán Hình, Endgame Lò Rèn**.\n"
            "• **Linh Văn Thạch:** rơi từ **Tâm Ma Vực (`/pve vuc`)** & **Bí Cảnh Tổ Đội (`/pve bicanh`)** → dùng cho **Tế Luyện & Khắc Linh Văn**.\n"
            "• **Điểm Cống Hiến:** nhận từ **Hung Thú & Bí Cảnh** → đổi Hộ Phù, Cam Bảo Rương, Mảnh Thiên Đạo tại `/pve conghien`.\n"
            "• **Mảnh Thiên Đạo:** rơi ở Boss 45/50, Thiên Đạo Rương, Tâm Ma Vực, Bí Cảnh → rèn & **Tinh Luyện Đồ Đỏ**."
        ),
        inline=False,
    )
    embed.add_field(
        name="Tra Cứu Nhanh Toàn Bộ Câu Lệnh",
        value=(
            "• `/pve nhanvat` — Hồ sơ Tu Sĩ, chọn Lưu Phái, dùng Hồi Linh Đan\n"
            "• `/pve tui` — Túi Đồ PvE riêng (Bảo Rương chưa mở + khai ấn Gacha, tài nguyên & đan dược PvE)\n"
            f"• `/pve sanyeu [tang] [so_lan]` — Săn Yêu tự động 1–5 lượt ({hunt_raid_txt}/lượt triệu hồi Hung Thú)\n"
            "• `/pve khieuchien [tang]` — Đánh Yêu Vương theo lượt (Tầng 5–50)\n"
            "• `/pve vuc [tang]` — Tâm Ma Vực (Endgame Tầng 51→∞, Thiên Kiếp tuần, Mốc Mùa & BXH)\n"
            "• `/pve bicanh [bi_canh]` — Bí Cảnh Tổ Đội Co-op 2–4 người (3 vé/tuần)\n"
            "• `/hungthu xem|tancong|muave|thongke` — Hung Thú Giáng Thế server\n"
            "• `/phapbao loren [id]` — **Lò Rèn Thống Nhất** (Cường Hóa, Tẩy Luyện, Tế Luyện, Khắc Linh Văn, Tinh Luyện Đỏ, Kế Thừa, Hoán Hình)\n"
            "• `/phapbao kho|xem|mac|thao|tumac|khoa` — Quản lý kho, mặc đồ & tự động mặc\n"
            "• `/pve thap|top|nhiemvu|conghien|luyenche|caidat|huongdan` — Tiện ích Tông Môn"
        ),
        inline=False,
    )
    return embed


class PveGuideView(disnake.ui.View):
    """Bảng điều hướng Cẩm Nang Trấn Yêu Tháp bằng cả Dropdown Menu lẫn nút Trước / Tiếp."""

    def __init__(self, author_id: int, initial_tab: str = "tong_quan"):
        super().__init__(timeout=240.0)
        self.author_id = author_id
        self.tab_keys = [k for k, _, _ in GUIDE_TABS]
        self.index = self.tab_keys.index(initial_tab) if initial_tab in self.tab_keys else 0

        self.select = disnake.ui.StringSelect(
            placeholder="Chọn chuyên mục hướng dẫn Trấn Yêu Tháp...",
            options=self._build_options(),
            row=0,
        )
        self.select.callback = self._on_select
        self.add_item(self.select)

        self.prev_btn = disnake.ui.Button(label="< Mục trước", style=disnake.ButtonStyle.secondary, row=1)
        self.prev_btn.callback = self._on_prev
        self.add_item(self.prev_btn)

        self.page_btn = disnake.ui.Button(label="1/7", style=disnake.ButtonStyle.secondary, disabled=True, row=1)
        self.add_item(self.page_btn)

        self.next_btn = disnake.ui.Button(label="Mục tiếp >", style=disnake.ButtonStyle.primary, row=1)
        self.next_btn.callback = self._on_next
        self.add_item(self.next_btn)

        self._sync_controls()

    @property
    def current_tab(self) -> str:
        return self.tab_keys[self.index]

    def _build_options(self) -> list[disnake.SelectOption]:
        cur = self.current_tab
        return [
            disnake.SelectOption(
                label=label,
                value=key,
                description=desc,
                default=(key == cur),
            )
            for key, label, desc in GUIDE_TABS
        ]

    def _sync_controls(self) -> None:
        self.select.options = self._build_options()
        self.prev_btn.disabled = self.index <= 0
        self.next_btn.disabled = self.index >= len(self.tab_keys) - 1
        self.page_btn.label = f"Mục {self.index + 1}/{len(self.tab_keys)}"

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author_id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải bảng của bạn", "Hãy gõ `/pve huongdan` để mở cẩm nang riêng.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    async def _on_select(self, interaction: disnake.MessageInteraction):
        picked = self.select.values[0]
        if picked in self.tab_keys:
            self.index = self.tab_keys.index(picked)
        self._sync_controls()
        await interaction.response.edit_message(
            embed=build_pve_guide_embed(self.current_tab, requester=interaction.author),
            view=self,
        )

    async def _on_prev(self, interaction: disnake.MessageInteraction):
        self.index = max(0, self.index - 1)
        self._sync_controls()
        await interaction.response.edit_message(
            embed=build_pve_guide_embed(self.current_tab, requester=interaction.author),
            view=self,
        )

    async def _on_next(self, interaction: disnake.MessageInteraction):
        self.index = min(len(self.tab_keys) - 1, self.index + 1)
        self._sync_controls()
        await interaction.response.edit_message(
            embed=build_pve_guide_embed(self.current_tab, requester=interaction.author),
            view=self,
        )
