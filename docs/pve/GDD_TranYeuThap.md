# ⛩️ GDD — "TRẤN YÊU THÁP": Hệ thống PvE cho MahihiShiina 2.0
*Concept A (Diablo-lite) được chuyển thể theo bối cảnh Tu Tiên × Quỷ Bí, tiền tệ Shiina Coin và kiến trúc hiện có của bot.*

> [!NOTE]
> **Cơ sở chuyển thể.** Tôi đã clone và đọc repo [BakaAfk/MahihiShiina-2.0](https://github.com/BakaAfk/MahihiShiina-2.0) tại `C:\Users\LOQ\.gemini\antigravity\scratch\MahihiShiina-2.0`. Các file chính:
> - `CONTEXT.md`, `ARCHITECTURE.md`, `config.py`
> - `utils/economy_db.py`, `utils/destiny_data.py`, `utils/pathway_data.py`, `utils/ui.py`
> - `cogs/Economy/*`, `events/economy_activity.py`
>
> Mọi tên lệnh, tên tiền và cơ chế "hiện có" trong tài liệu đều lấy từ code thật. Những gì **mới đề xuất** được ghi rõ là *(mới)*.
>
> **Về số liệu:** chỉ số chiến đấu (boss, quái, nhân vật) **giữ nguyên** bản đã mô phỏng ở GDD v1. Kinh tế SC và đường lên cấp được **hiệu chỉnh lại** theo thu nhập thực tế của bot (xem §7).

---

## 0. Bot hiện có gì & cách tích hợp

### 0.1 Ảnh chụp hệ thống hiện tại (từ code)
| Mảng | Hiện trạng | Ảnh hưởng đến PvE |
|---|---|---|
| **Stack** | Python + `disnake`, **1 process** trên Wispbyte (RAM thấp), SQLite `data/economy.db` (WAL, `BEGIN IMMEDIATE`, `threading.Lock`), bắt buộc `asyncio.to_thread` | Không dùng Redis. Engine chiến đấu viết bằng Python thuần, nhẹ. Bảng PvE đặt **trong `economy.db`** để trừ SC và cộng đồ trong **cùng một transaction** |
| **Tiền tệ** | **Shiina Coin (SC)**, tên/ký hiệu chỉnh trong `ECONOMY_CONFIG`; có Ví (`balance`, bị `/rob`) và Ngân hàng (`bank`) | Thưởng PvE trả vào **Ví**, chi phí trừ từ **Ví**, định dạng bằng `fmt_coins()` |
| **Thu nhập SC** | `/daily` 250 (+50/streak, trần 700) · `/work` 80–180 mỗi 30 phút · Chat 8–15/tin (cooldown 60 giây) · Voice 5/phút · Reaction 2 | Người chơi tích cực kiếm khoảng **1.500–4.000 SC/ngày**. PvE phải được cân theo mốc này (§7.7) |
| **Tu Luyện** | **Tu Vi** (Chat 10–18/tin, Voice 8/phút), **8 Cảnh Giới** từ Phàm Nhân đến Đăng Tiên, `/dotpha` tốn phí SC 1k → 70k | **Tu Vi chính là EXP của PvE**, Cảnh Giới quyết định **cấp tối đa** (§3.1) |
| **Khí Vận** | 6 màu: Xám (Nghịch Cảnh) / Lục / Lam / Tím / Cam / Đỏ; Tiên Thiên, Nghịch Thiên, Hậu Thiên; Kỳ Ngộ; trần chống lạm phát trong `compute_modifiers` | **Rarity Pháp Bảo dùng đúng thang màu này**. `exp_pct` tự động tăng Tu Vi nhận từ PvE |
| **Con Đường Phi Phàm** | 7 Con Đường (4 Quỷ Bí + 3 meme), Danh Sách 9 → 0, Ma Dược, Tiêu Hóa, Đặc Tính | Phi Phàm Nhân có **1 năng lực chiến đấu** theo Con Đường; đánh boss có cơ hội tăng Tiêu Hóa (§3.5) |
| **Shop/Túi đồ** | `/shop view|buy`, `/use`, `/inventory`; vật phẩm có `effect_code`, `max_per_user`; bảng `user_buffs` | Vật phẩm tiêu hao của PvE bán qua `/shop` với `effect_code` mới (§7.6) |
| **UI** | `utils/ui.py`: `make_embed`, `success/warning/info_embed`, `Theme`, thanh tiến độ `█░`, **hạn chế emoji** | Mock embed (§10) theo đúng phong cách này |
| **Cấu hình** | `FEATURE_FLAGS`, `*_CONFIG` + `CONFIG_VALIDATION_RULES`, chỉnh qua `/config` hoặc Admin Web | Thêm `FEATURE_FLAGS.pve_tower` và `PVE_CONFIG` *(mới)* |
| **Trùng tên** | Bot đã có "Casino **PvE**" (`casino_pve`, `pve_cashback_pct`, `Bách Chiến Bất Bại`) | Hệ thống mới gọi là **"Trấn Yêu Tháp"**, mã `pve_tower`. **Không** tính vào chuỗi thắng Casino PvE |

### 0.2 Bảng đổi tên: Concept A → Trấn Yêu Tháp
| Concept A (v1) | Bản Mahihi | Ghi chú |
|---|---|---|
| Hệ thống PvE / Tháp Vực Thẳm | **Trấn Yêu Tháp** (50 tầng, 5 khu) | |
| Level / EXP | **Cấp** (1–50), tính từ **Tu Vi** | Dùng chung Tu Vi hiện có |
| Stamina | **Linh Lực** | |
| Class | **Tu Pháp**: Thể Tu / Ảnh Tu / Pháp Tu | |
| Trang bị | **Pháp Bảo** | |
| Vàng | **Shiina Coin (SC)** | Tiền chung của bot |
| Đá Cường Hóa | **Huyền Thiết** | Chỉ rơi trong PvE; là nút thắt chống "SC mua sức mạnh" |
| Bụi Ma Thuật | **Linh Trần** | Từ Luyện Hóa (phân giải) |
| Huy Hiệu Săn Boss | **Điểm Cống Hiến** | Từ Hung Thú |
| Mảnh Thần Thoại | **Mảnh Thiên Đạo** | 15 mảnh → Luyện Chế 1 Pháp Bảo Đỏ |
| Common → Mythic | ⬜ **Phàm** · 🟩 **Lục** · 🟦 **Lam** · 🟪 **Tím** · 🟧 **Cam** · 🟥 **Đỏ** | Cùng màu với Khí Vận. Xám vẫn dành cho Nghịch Cảnh |
| Hunt | **Săn Yêu** (`/sanyeu`) | |
| Boss solo | **Khiêu Chiến** (`/khieuchien`) | |
| World Boss | **Hung Thú Giáng Thế** (`/hungthu`) | |
| Cường hóa / Tẩy luyện / Kế thừa / Phân giải | **Cường Hóa / Tẩy Luyện / Kế Thừa / Luyện Hóa** | |
| Captcha "Lính Gác" / Jail | **Tâm Ma Khảo Nghiệm** / **Tẩu Hỏa Nhập Ma** | |
| Daily quest | **Nhiệm Vụ Tông Môn** (`/nhiemvu`) | |

### 0.3 Năm nguyên tắc tích hợp
1. **Dùng lại, không nhân bản.** Tu Vi, Cảnh Giới, Khí Vận, Con Đường Phi Phàm, Kỳ Ngộ, `/shop`, `/use`, `/cooldowns`, `transactions`, `emit_log`, `utils/ui.py` đều được tận dụng.
2. **SC là tiền chung**, nên PvE phải là **nơi tiêu SC nhiều hơn nơi phát SC** ở giai đoạn sau, đồng thời có trần phát SC mỗi ngày nhờ Linh Lực.
3. **Huyền Thiết chỉ rơi trong PvE.** Người thắng Casino có nhiều SC cũng không thể "mua" sức mạnh vô hạn.
4. **Cảnh Giới là cổng tiến trình.** `/dotpha` (phí hiện có) trở thành mốc bắt buộc trong PvE, giúp hệ thống Tu Luyện có ý nghĩa hơn.
5. **Tôn trọng ràng buộc vận hành:** không chặn event loop, không thêm dependency nặng, dữ liệu game commit trong `game_data/pve/` vì thư mục `data/` bị gitignore.

---

## 1. Tầm nhìn

> *"Yêu thú trấn dưới tháp ngàn năm. Mỗi tầng phá được là một cơ duyên, mỗi Pháp Bảo rơi ra là một lần thiên đạo gieo quẻ."*

| Trụ cột | Cách thể hiện trong bot |
|---|---|
| **Pháp Bảo là ngôi sao** | Dòng chỉ số (affix) ngẫu nhiên, 6 màu phẩm, Pháp Bảo Cam/Đỏ có hiệu ứng riêng |
| **Quyết định thay vì spam** | Khiêu Chiến theo lượt bằng Button; Linh Lực thay cho cooldown ngắn |
| **Không trừng phạt nặng** | Thua không mất Tu Vi; Cường Hóa không vỡ đồ; mọi chỗ có may rủi đều có bảo hiểm (pity), giống bảo hiểm Cam/Đỏ của Tẩy Tủy Đan |
| **Cộng đồng server** | Hung Thú riêng từng server (`guild_id`), có bảng Cống Hiến |
| **Gắn với hệ thống cũ** | Tu Vi → Cấp, Cảnh Giới → trần cấp, Phi Phàm → năng lực chiến đấu, Kỳ Ngộ có thể xuất hiện khi Săn Yêu |

---

## 2. Core loop

```mermaid
flowchart TD
    CHAT["💬 Chat / Voice / /work / /daily (hiện có)"] --> TUVI["Tu Vi + SC"]
    LL["⚡ Linh Lực hồi 1 điểm / 6 phút"] --> HUNT["/sanyeu · Săn Yêu tự động"]
    LL --> BOSS["/khieuchien · boss tầng theo lượt"]
    HUNT --> R1["Tu Vi + SC + Huyền Thiết · 12% rơi Pháp Bảo"]
    BOSS --> R2["1-2 Pháp Bảo chắc chắn · nhiều SC/Huyền Thiết hơn"]
    R1 --> TUVI
    R2 --> TUVI
    TUVI --> LV["Cấp tăng theo Tu Vi"]
    LV --> CAP{"Chạm trần cấp của Cảnh Giới?"}
    CAP -- Có --> DP["/dotpha (hiện có) · trả phí SC · chọn Nghịch Thiên"]
    DP --> LV
    R1 --> PB{"Pháp Bảo mới tốt hơn?"}
    R2 --> PB
    PB -- Có --> EQ["/phapbao mac · + Kế Thừa cường hóa"]
    PB -- Không --> LH["/phapbao luyenhoa → Linh Trần"]
    EQ --> CH["/phapbao cuonghoa · SC + Huyền Thiết"]
    LH --> TL["/phapbao tayluyen"]
    CH --> POW["Chiến lực tăng"]
    TL --> POW
    LV --> POW
    POW --> TOWER["Mở tầng / khu mới của Trấn Yêu Tháp"]
    TOWER --> LL
    POW --> HT["/hungthu · Hung Thú server · 3 vé/ngày"]
    HT --> CHS["Điểm Cống Hiến + Bảo Rương"]
    CHS --> SHOPCH["/conghien · Rương Cam chọn slot, Mảnh Thiên Đạo"]
    SHOPCH --> POW
```

**Lịch mẫu một ngày:**
| Lúc | Hành động | Thời gian |
|---|---|---|
| Sáng | `/daily` (hiện có) → `/sanyeu so_lan:5` ×4 → `/khieuchien` 1 lần → xử lý Pháp Bảo | ~5 phút |
| Trưa 12:00 | Hung Thú xuất hiện → `/hungthu` 1–3 lần | ~1 phút |
| Cả ngày | Chat/Voice như bình thường → Tu Vi tăng (hiện có) | — |
| Tối | Linh Lực đầy lại → săn + 2–3 boss → `/phapbao cuonghoa`, `/dotpha` nếu chạm trần | ~10 phút |

---

## 3. Nhân vật (Tu Sĩ)

### 3.1 Tu Vi → Cấp, Cảnh Giới → Trần cấp
**Cấp** không có thanh EXP riêng. Nó được **tính trực tiếp từ tổng Tu Vi** (cột `user_cultivation.exp` hiện có), dùng công thức của GDD v1:
```
Tu Vi cần để lên từ Cấp L → L+1 = 10 × L² + 80 × L
Cấp hiện tại = min( Cấp tính từ tổng Tu Vi , Trần cấp của Cảnh Giới hiện tại )
```

**Phát hiện quan trọng:** các mốc Tu Vi của Cảnh Giới hiện có rơi **gần như đúng ranh giới khu** của Trấn Yêu Tháp. Không cần sửa bảng `REALMS`.
| Cảnh Giới (hiện có) | Tu Vi để vào | Phí `/dotpha` | Cấp khi đủ Tu Vi | **Trần cấp** *(mới)* | Khu tương ứng |
|---|---|---|---|---|---|
| 🌱 Phàm Nhân | 0 | — | 1 | **7** | Khu 1 (đầu) |
| 🌀 Luyện Khí | 3.000 | 1.000 | 7 | **11** | Khu 1, boss Lv10 |
| 💠 Trúc Cơ | 10.000 | 3.000 | 11 | **17** | Khu 2 (đầu) |
| 💎 Kết Tinh | 28.000 | 7.000 | 17 | **23** | Khu 2, boss Lv20 |
| 🔮 Kim Đan | 64.000 | 14.000 | 23 | **30** | Khu 3, boss Lv30 |
| 🔥 Nguyên Anh | 130.000 | 24.000 | 30 | **38** | Khu 4 (đầu) |
| ⚡ Hóa Thần | 240.000 | 40.000 | 38 | **47** | Khu 4–5, boss Lv40 & Lv45 |
| 👑 Đăng Tiên | 440.000 | 70.000 | 47 | **50** | Khu 5, boss Lv50 |

> **Lý do thiết kế:**
> - Trần cấp bằng đúng cấp mà người chơi đạt được khi chạm mốc Tu Vi của Cảnh Giới kế tiếp. Ví dụ đủ 10.000 Tu Vi là Cấp 11, đúng bằng trần của Luyện Khí. Muốn mạnh hơn thì phải `/dotpha`.
> - **Tu Vi không bị lãng phí:** khi chạm trần, Tu Vi vẫn cộng dồn. Sau khi đột phá, cấp nhảy lên ngay theo số Tu Vi đã tích.
> - Phí đột phá (tổng **159.000 SC**) có sẵn trong bot và trở thành **money sink lớn** của PvE, không cần tạo phí mới.
> - **Người chơi cũ** đã có Tu Vi cao sẽ vào tháp với cấp tương ứng (phần thưởng cho người tích cực). Tuy vậy họ vẫn phải mở tầng từ đầu và chưa có Pháp Bảo, mà Pháp Bảo chiếm khoảng 65% sức mạnh. Lợi thế có nhưng không phá game.

### 3.2 Chỉ số (tên Tu Tiên, giữ ký hiệu ngắn để dễ đọc)
| Chỉ số | Tên hiển thị | Vai trò | Trần |
|---|---|---|---|
| HP | **Sinh Lực** | Chạm 0 là thua | — |
| ATK | **Công** | Cơ sở mọi sát thương | — |
| DEF | **Thủ** | Giảm sát thương theo tỉ lệ (§5.2) | — |
| SPD | **Tốc** | Tần suất hành động | — |
| CRIT | **Bạo Kích** | % đòn chí mạng | 75% |
| CDMG | **Bạo Thương** | Hệ số chí mạng, gốc 150% | — |
| PEN | **Phá Giáp** | Bỏ qua % Thủ | 40% |
| LS | **Hấp Huyết** | % sát thương hồi thành Sinh Lực | 20% |
| BDMG | **Trấn Yêu** | +% sát thương lên boss / Hung Thú | — |
| DR | **Hộ Thể** | −% sát thương nhận | 30% |
| TEN | **Định Thần** | % kháng khống chế | 60% |
| REGEN | **Hồi Nguyên** | % Sinh Lực hồi đầu lượt | 5% |
| MF | **Cơ Duyên** | Tăng tỉ lệ rơi Pháp Bảo Lam trở lên | 50% |

Lý do có trần và lý do không có chỉ số Né giữ nguyên như GDD v1: tránh "tường may rủi" và tránh nhân vật bất tử.

**Chỉ số gốc theo Cấp:** Sinh Lực `100 + 20×(Cấp−1)` · Công `10 + 2×(Cấp−1)` · Thủ `5 + (Cấp−1)` · Tốc 100 · Bạo Kích 5% · Bạo Thương 150%.

### 3.3 Tu Pháp (3 class)
> [!IMPORTANT]
> **Đã được thay thế bởi [Phụ lục v2.2 — Chiến đấu bằng Trang Bị](file:///C:/Users/LOQ/.gemini/antigravity/brain/d4ea339f-4f39-4349-ba86-f418a89bd48d/gdd_phu_luc_v22_trang_bi.md):** 6 Lưu Phái theo Kiếm Lai (yếu tố phụ, mỗi phái 1 Bản Mệnh Thần Thông), chiêu thức đến từ vũ khí (16 Chủ Khí + 8 Phụ Khí). Thể Tu / Ảnh Tu / Pháp Tu bên dưới chỉ còn là tài liệu lịch sử.
Chọn lần đầu khi dùng `/nhanvat`, qua Select Menu, theo kiểu bảng chọn của `/khivan`. Đổi Tu Pháp cần **Chuyển Tu Đan** (5.000 SC ở `/shop`, cùng mức giá với *Thuốc Chuyển Đổi Con Đường*).

| | 🗿 **Thể Tu** | 🌑 **Ảnh Tu** | 🔥 **Pháp Tu** |
|---|---|---|---|
| Vai trò | Luyện thân, trâu bền | Sát thủ bóng tối, chí mạng | Pháp thuật diện rộng, mỏng manh |
| Hệ số Sinh Lực / Công / Thủ | ×1.15 / ×1.05 / ×1.10 | ×0.95 / ×1.10 / ×1.00 | ×0.90 / ×1.25 / ×0.95 |
| Tốc gốc | 95 | 110 | 100 |
| Bonus | — | +10% Bạo Kích, +20% Bạo Thương | — |
| Binh khí sở trường (+10% Công binh khí) | **Trọng Đao** | **Chủy Thủ** | **Pháp Trượng** |
| **Nội tại** | **Bất Động Như Sơn**: Sinh Lực < 30% thì +30% Thủ | **Huyết Ảnh**: đòn đầu mỗi trận chắc chắn chí mạng; mỗi đòn chí mạng hồi 6% Sinh Lực tối đa | **Pháp Lực Thâm Hậu**: chiêu thức bỏ qua 25% Thủ |

| Tu Pháp | Chiêu thức | Mở ở Cấp | Hiệu ứng | Hồi chiêu |
|---|---|---|---|---|
| 🗿 | **Bá Đao Trảm** | 1 | 180% Công | 3 |
| 🗿 | **Kim Cương Hộ Thể** | 10 | Khiên bằng 20% Sinh Lực tối đa | 5 |
| 🗿 | **Cuồng Đao Loạn Vũ** | 25 | 3 nhát × 90% Công | 5 |
| 🌑 | **Ảnh Sát** | 1 | 140% Công, +30% Bạo Kích cho đòn này | 3 |
| 🌑 | **Vạn Độc Thủ** | 10 | 100% Công + **Độc** 25% Công/lượt × 3 lượt (bỏ qua Thủ) | 4 |
| 🌑 | **Đoạt Mệnh** | 25 | 250% Công; mục tiêu dưới 30% Sinh Lực thì 375% | 5 |
| 🔥 | **Hỏa Cầu Thuật** | 1 | 170% Công + **Bỏng** 15% Công/lượt × 2 lượt | 3 |
| 🔥 | **Băng Tâm Quyết** | 10 | −40% sát thương nhận trong 3 lượt | 5 |
| 🔥 | **Thiên Hỏa Lưu Tinh** | 25 | 320% Công | 6 |

> Hệ số và chiêu thức giống hệt GDD v1, chỉ đổi tên, vì đây là bộ số đã được mô phỏng (winrate 55–99%). Cấp 10 là lúc mở chiêu phòng thủ, trùng với lúc phải đột phá Luyện Khí và gặp boss Lv10.

### 3.4 Liên kết Khí Vận (hiện có)
- **`exp_pct`** (trần 80%) và **`CULTIVATION_CONFIG.exp_multiplier`** áp dụng **tự động** cho Tu Vi nhận từ PvE, vì PvE gọi chung hàm `add_cultivation_exp()`. Người có Khí Vận "Thiên Đố Anh Tài" (+40% Tu Vi) sẽ lên cấp nhanh hơn. Khí Vận có giá trị thêm mà không cần sửa code.
- **Kỳ Ngộ khi Săn Yêu** *(mới)*: thêm `CULTIVATION_CONFIG.hunt_event_chance = 1.0` (%). Mỗi lần săn có 1% gọi `maybe_trigger_ky_ngo(source="hunt")`, vẫn dùng cooldown 6 giờ hiện có.
- **Nghịch Thiên dành cho PvE** *(mới, tùy chọn)*: thêm vào `BREAKTHROUGH_DESTINIES` kèm trần mới trong `compute_modifiers`:

| Mã | Tên | Màu | Hiệu ứng | Trần |
|---|---|---|---|---|
| `chien_y_ngut_troi` | Chiến Ý Ngút Trời | 🟪 Tím | +6% Công trong Trấn Yêu Tháp | `pve_atk_pct` ≤ 10 |
| `kim_than_bat_hoai` | Kim Thân Bất Hoại | 🟪 Tím | +8% Sinh Lực trong Trấn Yêu Tháp | `pve_hp_pct` ≤ 12 |
| `doat_bao_thien_van` | Đoạt Bảo Thiên Vận | 🟧 Cam | +10% Cơ Duyên | Vẫn tính trần Cơ Duyên 50% |
| `hung_thu_khac_tinh` | Hung Thú Khắc Tinh | 🟧 Cam | +12% sát thương lên Hung Thú | `pve_raid_dmg_pct` ≤ 15 |
| `linh_luc_vo_tan` | Linh Lực Vô Tận | 🟥 Đỏ | +20 Linh Lực tối đa, hồi nhanh hơn 10% | `pve_stamina_max` ≤ +20 |

> **Lưu ý cân bằng:** thêm 5 dòng vào pool Nghịch Thiên sẽ làm loãng các dòng kinh tế cũ khi `/dotpha`. Nếu muốn giữ nguyên trải nghiệm cũ, có thể tách các dòng này thành pool riêng. Đây là một câu hỏi cần bạn chốt (§12).

### 3.5 Liên kết Con Đường Phi Phàm (hiện có)
Phi Phàm Nhân nhận **1 năng lực chiến đấu** theo Con Đường. Năng lực mạnh dần theo Danh Sách, chia 4 bậc: **Danh Sách 9–5 / 4–3 / 2–1 / 0**. Bảy Con Đường có cùng "ngân sách sức mạnh", giống cách `pathway_data.py` cho mọi Con Đường cùng bonus `/work`.

| Con Đường | Năng lực chiến đấu | Bậc 1 / 2 / 3 / 4 |
|---|---|---|
| 🃏 Kẻ Khờ | **Thế Thân Giấy**: đòn đầu tiên trong trận gây ≥15% Sinh Lực tối đa bị giảm sát thương | −50 / 60 / 70 / 80% |
| 🚪 Cánh Cửa | **Lữ Hành Tinh Giới**: cộng Tốc | +5 / 8 / 11 / 15 |
| 🧐 Sai Lầm | **Kẻ Trộm Vận Mệnh**: cộng Cơ Duyên (vẫn tính trần 50%) | +4 / 6 / 8 / 10% |
| ☀️ Thái Dương | **Quang Chi Tẩy Lễ**: hồi Sinh Lực mỗi lượt; cứ 4 lượt giải 1 hiệu ứng xấu | 1 / 1,5 / 2 / 2,5% |
| 🎲 Hậu Duệ Phong Pháp | **Gieo 3 Con Xúc Xắc**: đầu trận gieo 3 xúc xắc; tổng ≥ 11 thì +X% Công cả trận, ngược lại +X/2% Hộ Thể | X = 6 / 9 / 12 / 15 |
| ⭐ Thống Trị VN | **Giấy Mời Lên Phường**: đầu trận "lập biên bản", Công của đối thủ bị giảm | −5 / 7 / 9 / 12% |
| 🐭 Thừa Kế Cơm Chuột | **Tay Càng Gãy Đánh Càng Hay**: Sinh Lực < 50% thì tăng sát thương | +8 / 11 / 14 / 18% |

- **Diễn pháp (Tiêu Hóa)** *(mới)*: mỗi lần thắng boss có **10%** cơ hội cộng **+5 đến +10% Tiêu Hóa** Ma Dược. Đây là cách "diễn vai" trong Quỷ Bí. Mức này thấp hơn `/work` (22%, +20–30%) để `/work` vẫn là nguồn chính.
- **Đặc Tính Phi Phàm** *(mới)*: boss khu vực có **3%** rơi 1 Đặc Tính của Con Đường hiện tại, chỉ cho Phi Phàm Nhân.
- **Giữ bí mật:** người chưa thức tỉnh không thấy gì. Trong log trận công khai, năng lực chỉ hiện là *"✦ Năng lực bí ẩn kích hoạt"*, tên thật chỉ hiện trong `/pathway profile` (riêng tư). Như vậy vẫn giữ tinh thần "Con Đường là bí mật" của `pathway_data.py`.

---

## 4. Pháp Bảo

### 4.1 Sáu vị trí
> Binh khí đã được thiết kế lại: thêm ô **Phụ Khí** (7 ô trang bị), **16 Chủ Khí + 8 Phụ Khí**, mỗi loại có Binh Khí Kỹ (Phụ lục v2.2 §3). Công của boss đã được chỉnh lại theo Phụ lục v2.2 §4.
| Vị trí | Chỉ số chính (iLv = L) | Ghi chú |
|---|---|---|
| ⚔️ **Binh Khí** | Công `5 + 1.5L` | 3 loại: Trọng Đao / Chủy Thủ / Pháp Trượng |
| 👑 **Đạo Quan** (mũ) | Sinh Lực `20 + 6L` | |
| 🥋 **Đạo Bào** (giáp) | Thủ `3 + 1.2L` và Sinh Lực `10 + 3L` | |
| 👟 **Vân Hài** (giày) | Tốc `4 + 0.2L` và Thủ `1 + 0.4L` | Nguồn Tốc chính |
| 💍 **Giới Chỉ** (nhẫn) | Công `2 + 0.5L` và Bạo Kích `2 + 0.06L` % | |
| 📿 **Ngọc Bội** | Sinh Lực `15 + 4L` và Bạo Thương `5 + 0.3L` % | |

**Chỉ số thực tế** = `Công thức vị trí × Hệ số phẩm màu × Hệ số Phẩm Chất × (1 + 4% × cấp Cường Hóa)`

| Binh khí | Công chính | Đặc tính ẩn | Hợp với |
|---|---|---|---|
| Trọng Đao | ×1.00 | Không có, cân bằng | Thể Tu |
| Chủy Thủ | ×0.90 | +4% Bạo Kích | Ảnh Tu |
| Pháp Trượng | ×0.95 | +8% sát thương chiêu thức | Pháp Tu |

### 4.2 Sáu phẩm màu (dùng chung bảng màu Khí Vận)
Hiển thị theo đúng định dạng `_fmt_destiny_line` hiện có: `🟪 **[Tím] Tên Pháp Bảo**`.
| Phẩm | Emoji / Màu | Hệ số chỉ số chính | Số dòng affix | Cường Hóa tối đa | Linh Trần khi Luyện Hóa |
|---|---|---|---|---|---|
| Phàm *(mới)* | ⬜ `#D1D5DB` | ×1.00 | 0 | +5 | 1 |
| Lục | 🟩 `#22C55E` | ×1.15 | 1 | +7 | 3 |
| Lam | 🟦 `#3B82F6` | ×1.30 | 2 | +10 | 8 |
| Tím | 🟪 `#A855F7` | ×1.50 | 3 | +12 | 20 |
| Cam | 🟧 `#F97316` | ×1.75 | 4 (Cam có tên: 3 + 1 Dòng Truyền Thuyết) | +15 | 60 |
| Đỏ | 🟥 `#EF4444` | ×2.00 | 4 + **Thiên Ấn** | +15 | 200 |

> **Vì sao không dùng màu Xám cho bậc thấp nhất:** trong bot, Xám có nghĩa là **Nghịch Cảnh** (hiệu ứng xấu). Dùng Xám cho Pháp Bảo thường sẽ gây hiểu nhầm, nên tôi thêm màu ⬜ **Phàm**. Các lý do về hệ số giữ nguyên GDD v1: hơn 1 bậc màu xấp xỉ ngang với iLv cao hơn khoảng 5.

**Phẩm Chất** 0–100% (phân phối đều): hệ số `0.9 + 0.2 × Phẩm Chất`, tức ±10%. Hiển thị kiểu "Phẩm Chất 87%".

### 4.3 Dòng chỉ số (affix) & hậu tố tên
| # | Dòng | 🟩 | 🟦 | 🟪 | 🟧 | 🟥 | Vị trí | Hậu tố |
|---|---|---|---|---|---|---|---|---|
| 1 | Công % | 2–4 | 3–6 | 4–8 | 6–10 | 8–12 | Binh Khí, Giới Chỉ | Cuồng Bạo |
| 2 | Sinh Lực % | 2–4 | 3–6 | 4–8 | 6–10 | 8–12 | Quan, Bào, Hài, Bội | Bất Diệt |
| 3 | Thủ % | 3–5 | 4–7 | 5–9 | 7–12 | 9–14 | Quan, Bào, Hài | Kim Cương |
| 4 | Tốc (cộng thẳng) | 2–4 | 3–6 | 4–8 | 6–10 | 8–12 | Hài, Giới Chỉ | Phong Hành |
| 5 | Bạo Kích % | 1–2 | 2–3 | 2–4 | 3–5 | 4–6 | Binh Khí, Quan, Giới Chỉ | Phá Phong |
| 6 | Bạo Thương % | 3–6 | 5–9 | 7–12 | 10–16 | 12–20 | Binh Khí, Giới Chỉ, Bội | Tàn Sát |
| 7 | Phá Giáp % | 2–4 | 3–6 | 4–8 | 6–10 | 8–12 | Binh Khí, Giới Chỉ | Phá Quân |
| 8 | Hấp Huyết % | 1–2 | 2–3 | 2–4 | 3–5 | 4–6 | Binh Khí, Bội | Huyết Ma |
| 9 | Trấn Yêu % | 3–5 | 4–7 | 5–9 | 7–12 | 9–15 | Binh Khí, Bội | Trấn Yêu |
| 10 | Hộ Thể % | 1–2 | 2–3 | 2–4 | 3–5 | 4–6 | Quan, Bào | Hộ Pháp |
| 11 | Định Thần % | 5–8 | 6–10 | 8–14 | 12–18 | 15–22 | Quan, Bào, Hài | Định Tâm |
| 12 | Hồi Nguyên (% Sinh Lực) | 0,5–1 | 0,8–1,5 | 1–2 | 1,5–2,5 | 2–3 | Bào, Bội | Sinh Sôi |
| 13 | Cơ Duyên % | 2–4 | 3–6 | 4–8 | 6–10 | 8–12 | Hài, Giới Chỉ | Phúc Duyên |
| 14 | +SC & Tu Vi % (trong PvE) | 3–5 | 4–7 | 5–9 | 7–12 | 9–15 | Giới Chỉ, Bội | Tụ Bảo |

- **Trọng số roll:** dòng 1–6 là **10**, dòng 7–12 là **6**, dòng 13–14 là **3**.
- **Dòng 14 chỉ có tác dụng với thưởng từ Trấn Yêu Tháp**, không áp dụng cho `/work` hay Chat. Nếu không giới hạn như vậy, nó sẽ cộng dồn với Khí Vận kinh tế và phá trần chống lạm phát của `compute_modifiers`.
- **Tên tự động:** `[Tên gốc] + [Hậu tố của dòng có % cao nhất so với trần]`. Ví dụ: *Băng Tinh Đao **Phá Quân***, *Vân Hài Lông Tuyết **Phong Hành***.

### 4.4 Cường Hóa (`/phapbao cuonghoa`)
Tốn **SC** (trừ từ Ví) và **Huyền Thiết**. Tỉ lệ thành công và cơ chế giữ nguyên GDD v1.
| Cấp | Tỉ lệ gốc | Thất bại | SC (iLv 48) | Huyền Thiết |
|---|---|---|---|---|
| +1 / +2 | 100% | — | 21 / 85 | 1 / 1 |
| +3 / +4 / +5 | 95 / 90 / 85% | Giữ cấp | 191 / 339 / 530 | 2 / 2 / 3 |
| +6 / +7 / +8 | 75 / 65 / 55% | Giữ cấp | 763 / 1.039 / 1.357 | 3 / 4 / 4 |
| +9 / +10 | 45 / 40% | Giữ cấp | 1.717 / 2.120 | 5 / 5 |
| +11 / +12 | 35 / 30% | Giữ cấp | 2.565 / 3.053 | 6 / 7 |
| +13 / +14 / +15 | 25 / 20 / 15% | **Tụt 1 cấp** | 3.583 / 4.155 / 4.770 | 8 / 9 / 10 |

- **Công thức SC:** `2 × n² × (1 + iLv/5)`. Bằng 1/4 bản vàng v1 để khớp thu nhập SC của bot (§7.7).
- **Huyền Thiết:** n ≤ 10 thì `⌈n/2⌉`, còn lại `n − 5`.
- **Mỗi cấp +4% chỉ số chính.** Không bao giờ vỡ đồ.
- **Thiên Công Tích Lũy** (bảo hiểm): mỗi lần thất bại cộng +50% tỉ lệ gốc cho lần thử sau ở cấp đó. Cùng tinh thần với bảo hiểm Cam/Đỏ của Tẩy Tủy Đan.
- **Hộ Phù** (shop Cống Hiến): chống tụt cấp 1 lần. **Thiên Công Phù** (`/shop`): +5% tỉ lệ 1 lần.

| Mục tiêu (mô phỏng 4.000 lần) | SC kỳ vọng | Huyền Thiết | Số ngày SC từ PvE |
|---|---|---|---|
| Lv30: +0 → +6 | ~1.400 | 14 | 0,6 |
| Lv40: +0 → +8 | ~4.660 | 25 | 1,6 |
| Lv50: +0 → +10 | ~12.800 | 43 | 3,6 |
| Lv50: +0 → +12 | ~24.900 | 71 | 7,1 |
| Lv50: +0 → +15 | ~244.000 | 561 | ~70 (mục tiêu hardcore) |

> **Vì sao Huyền Thiết là nút thắt thứ hai:** người thắng lớn ở Casino (cược tối đa 50.000 SC) có thể dư SC, nhưng Huyền Thiết **chỉ rơi khi chơi PvE**. Nhờ vậy sức mạnh không thể mua thuần bằng tiền chung, và kinh tế Casino không đè lên PvE.

### 4.5 Kế Thừa, Tẩy Luyện, Luyện Hóa, Kho
| Thao tác | Lệnh | Chi phí | Ghi chú |
|---|---|---|---|
| **Kế Thừa** | `/phapbao kethua` | 30% tổng SC danh nghĩa + `10 × cấp` Linh Trần | Chuyển toàn bộ cấp Cường Hóa sang Pháp Bảo cùng vị trí; món cũ bị Luyện Hóa |
| **Mài Giũa** | `/phapbao tayluyen kieu:mai_giua` | Linh Trần 3/5/12/30/75 (Lục → Đỏ) + `2 ×` SC-săn(iLv) | Roll lại *giá trị* 1 dòng |
| **Tẩy Luyện** | `/phapbao tayluyen kieu:tay_luyen` | Linh Trần 5/10/25/60/150 + `5 ×` SC-săn(iLv) | Roll lại *loại + giá trị* 1 dòng; ×1,5 chi phí mỗi lần (tối đa ×8) |
| **Luyện Hóa** | `/phapbao luyenhoa` | — | Nhận Linh Trần + hoàn 50% Huyền Thiết đã cường hóa |
| **Mở rộng kho** | `/phapbao morong` | 1.250 / 3.750 / 10.000 / 25.000 SC | Kho gốc 60 ô, mỗi lần +20 ô |
| **Khóa** | `/phapbao khoa` | — | Chống Luyện Hóa nhầm |
| **Tự động Luyện Hóa** | `/caidat_pve` | — | Theo phẩm màu (ví dụ Phàm + Lục) |

> "Tẩy Luyện" (Pháp Bảo) là tên khác với "Tẩy Tủy" (Khí Vận) hiện có, để không gây nhầm.

### 4.6 Năm Bộ Trang Phục (Set)
Mỗi bộ gồm 4 món: Đạo Quan, Đạo Bào, Vân Hài, Ngọc Bội. Set chỉ rơi từ boss khu vực, khung phẩm **Tím** với 2 dòng cố định và 1 dòng ngẫu nhiên. **35%** số lần ra Tím ở boss đó sẽ thành mảnh set.
| Bộ | Nguồn | 2 món | 4 món | Dòng cố định |
|---|---|---|---|---|
| 🌳 **Thụ Linh** | Thụ Yêu Ngàn Năm (Lv10) | +8% Sinh Lực | Hồi 3% Sinh Lực mỗi lượt | Sinh Lực %, Hồi Nguyên |
| 🪨 **Thạch Khôi** | Cổ Thạch Khôi Lỗi (Lv20) | +10% Thủ | Khi bị đánh: 20% tạo khiên 8% Sinh Lực (hồi 3 lượt) | Thủ %, Hộ Thể |
| 🐍 **Độc Giao** | Tam Đầu Độc Giao (Lv30) | +6% Bạo Kích | Chí mạng gây 1 tầng Độc (10% Công, 3 lượt, tối đa 3 tầng) | Bạo Kích, Bạo Thương |
| 🔥 **Viêm Ma** | Viêm Ma Vương (Lv40) | +10% Công | Chiêu thức gây Bỏng; +15% sát thương lên mục tiêu đang Bỏng | Công %, Trấn Yêu |
| ❄️ **Hàn Long** | Hàn Băng Long Vương (Lv50) | +12 Tốc | Đầu trận nhận khiên 15% Sinh Lực; đòn đánh 15% gây Làm Chậm | Tốc, Định Thần |

### 4.7 Danh mục 40 Pháp Bảo gốc
| Khu (iLv) | Trọng Đao | Chủy Thủ | Pháp Trượng | Đạo Quan | Đạo Bào | Vân Hài | Giới Chỉ | Ngọc Bội |
|---|---|---|---|---|---|---|---|---|
| 1. Vạn Thú Sơn Lâm (1–10) | Thiết Đao Rỉ Sét | Chủy Thủ Nanh Sói | Trượng Gỗ Đào | Quan Da Thú | Bào Vải Thô | Hài Cỏ Bện | Giới Chỉ Đồng Đen | Bội Răng Sói |
| 2. Hắc Thạch Quặng Động (11–20) | Hắc Thiết Đao | Chủy Thủ Hỏa Thạch | Trượng Thạch Anh | Quan Thợ Mỏ | Bào Lưới Thép | Hài Đinh Sắt | Giới Chỉ Bạc | Bội Ngọc Thô |
| 3. Độc Chướng Đầm Lầy (21–30) | Đao Răng Cưa | Chủy Thủ Xà Nha | Trượng Rễ Độc | Quan Vảy Thằn Lằn | Bào Vảy Giao | Hài Da Cóc | Giới Chỉ Phỉ Thúy | Bội Nanh Nhện |
| 4. Hỏa Diễm Sơn (31–40) | Hắc Diệu Thạch Đao | Chủy Thủ Than Hồng | Trượng Dung Nham | Quan Sừng Quỷ | Bào Hỏa Luyện | Hài Tro Than | Giới Chỉ Hồng Ngọc | Bội Địa Hỏa |
| 5. Vạn Niên Băng Uyên (41–50) | Băng Tinh Đao | Chủy Thủ Sương Giá | Trượng Hàn Băng | Quan Sừng Tuyết Viên | Bào Vạn Niên Băng | Hài Lông Tuyết | Giới Chỉ Lam Ngọc | Bội Hàn Tâm |

**Ví dụ một món:** 🟪 **[Tím] Băng Tinh Đao Phá Quân** (iLv 46, Phẩm Chất 80%)
- Công = `(5 + 1.5×46) × 1.5 × 1.06` = **118**
- Dòng: Phá Giáp 7% · Bạo Kích 3% · Trấn Yêu 6%
- Cường Hóa +8: `117,7 × 1.32` = **155**

### 4.8 Mười hai Pháp Bảo Cam có tên
Khi roll ra 🟧 từ nguồn có bảng riêng: **40%** ra món có tên (chia đều nếu nguồn có nhiều món), 60% ra Cam thường.
| # | Tên | Vị trí | Nguồn | Dòng Truyền Thuyết |
|---|---|---|---|---|
| 1 | 🟧 **Truy Phong Hài** | Vân Hài | Thụ Yêu Ngàn Năm | Hành động đầu tiên mỗi trận luôn đi trước |
| 2 | 🟧 **Kinh Cức Quan** | Đạo Quan | Cổ Thạch Khôi Lỗi | Phản 15% sát thương nhận được |
| 3 | 🟧 **Thạch Tâm Đạo Bào** | Đạo Bào | Cổ Thạch Khôi Lỗi | 1 lần/trận: Sinh Lực về 0 thì sống lại với 1 Sinh Lực |
| 4 | 🟧 **Ám Dạ Chủy** | Chủy Thủ | Vạn Độc Chu Hậu | Mỗi đòn chí mạng giảm 1 lượt hồi mọi chiêu |
| 5 | 🟧 **Huyết Ma Đao** | Trọng Đao | Tam Đầu Độc Giao | Sinh Lực < 50% thì +25% Công, +10% Hấp Huyết |
| 6 | 🟧 **Liệp Sát Quan** | Đạo Quan | Tam Đầu Độc Giao | +20% sát thương lên mục tiêu dưới 30% Sinh Lực |
| 7 | 🟧 **Phần Thiên Trượng** | Pháp Trượng | Viêm Ma Vương | Bỏng cộng dồn 3 tầng, mỗi tầng +10% sát thương Bỏng |
| 8 | 🟧 **Hỗn Độn Hỏa Giới** | Giới Chỉ | Viêm Ma Vương | Cứ 4 lượt, đòn kế tiếp chắc chắn chí mạng |
| 9 | 🟧 **Sương Hoa Đạo Bào** | Đạo Bào | Hàn Băng Long Vương | 2 lượt đầu trận: −50% sát thương nhận |
| 10 | 🟧 **Lăng Ba Băng Hài** | Vân Hài | Hàn Băng Long Vương | Bị khống chế giảm 1 lượt; mỗi lần bị khống chế +15 Tốc (trong trận) |
| 11 | 🟧 **Huyết Nguyệt Ngọc Bội** | Ngọc Bội | Hàn Băng Long Vương | Hấp Huyết từ đòn chí mạng ×2 |
| 12 | 🟧 **Tụ Bảo Giới Chỉ** | Giới Chỉ | Bảo Rương Hung Thú | +25% SC (từ PvE), +10% Cơ Duyên; −10% Công. Gợi nhớ Khí Vận "Tụ Bảo Bồn" |

### 4.9 Năm Pháp Bảo Đỏ
Chỉ có từ **khu 5 trở lên**: rơi từ Băng Hồn Kiếm Khách, Hàn Băng Long Vương, Bảo Rương Hung Thú cấp cao, hoặc **Luyện Chế từ 15 Mảnh Thiên Đạo** (`/luyenche`, được chọn món). Mỗi món có 4 dòng khoảng Đỏ và **Thiên Ấn**.
| # | Tên | Vị trí | Thiên Ấn |
|---|---|---|---|
| 1 | 🟥 **Khai Thiên Đao** | Trọng Đao | **Khai Thiên Nhất Kích**: cứ 5 lượt chém 400% Công, bỏ qua 100% Thủ |
| 2 | 🟥 **Hư Vô Song Chủy** | Chủy Thủ | **Hư Ảnh**: đòn thường đánh 2 lần (lần 2 = 50%, roll chí mạng riêng) |
| 3 | 🟥 **Tinh Hà Pháp Trượng** | Pháp Trượng | **Lưu Tinh**: mọi chiêu −1 lượt hồi; Thiên Hỏa Lưu Tinh gây thêm 15% Sinh Lực hiện tại của mục tiêu (với boss tối đa 3× Công) |
| 4 | 🟥 **Thời Không Giới Chỉ** | Giới Chỉ | **Thời Gian Gia Tốc**: +30 Tốc; 1 lần/trận, khi Sinh Lực < 30% nhận ngay 1 lượt thêm |
| 5 | 🟥 **Niết Bàn Ngọc Bội** | Ngọc Bội | **Niết Bàn Trùng Sinh**: 1 lần/trận, Sinh Lực về 0 thì hồi 40% |

> Mỗi trận chỉ kích hoạt **tối đa 1 hiệu ứng hồi sinh** (Thạch Tâm Đạo Bào *hoặc* Niết Bàn Ngọc Bội).

---

## 5. Chiến đấu

### 5.1 Thứ tự lượt & công thức (giữ nguyên v1)
- **Thanh Hành Động:** mỗi tick cộng **Tốc**; đạt ≥ 1000 thì hành động rồi trừ 1000. Nếu cùng đủ trong một tick, thanh cao hơn đi trước; bằng nhau thì người chơi đi trước.
- **Sát thương:**
```
Thủ_hiệu_lực = Thủ_mục_tiêu × (1 − Phá_Giáp)
Tỉ_lệ_giảm   = Thủ_hiệu_lực / (Thủ_hiệu_lực + 100 + 10 × Cấp_kẻ_tấn_công)
Sát_thương   = Công × Hệ_số_chiêu × (1 − Tỉ_lệ_giảm) × (Bạo_Thương nếu chí mạng)
             × Ngẫu_nhiên(0.95 → 1.05) × (1 + Trấn_Yêu nếu đánh boss) × (1 − Hộ_Thể_mục_tiêu)
```
- Lý do chọn dạng tỉ lệ `Thủ/(Thủ+K)`: không có "tường sát thương 0", hiệu quả giảm dần, Thủ phải tăng theo cấp đối thủ.

### 5.2 Hiệu ứng trạng thái
| Hiệu ứng | Tác dụng | Cộng dồn |
|---|---|---|
| ☠️ **Độc** | X% Công/lượt, bỏ qua Thủ | Tối đa 3 tầng |
| 🔥 **Bỏng** | X% Công/lượt + giảm 50% hồi phục (kể cả Hồi Huyết Đan) | Làm mới thời gian |
| 💫 **Choáng** / 🧊 **Đóng Băng** | Mất 1 lượt (Đóng Băng nhận thêm +20% sát thương). Boss miễn khống chế 2 lượt sau đó | Không |
| 🐌 **Làm Chậm** | −20 đến −30 Tốc | Không |
| 🛡️ **Khiên** / 🧱 **Giảm sát thương** / ⬆️ **Tăng Công** | Có lợi | Lấy giá trị lớn hơn |

**Định Thần** kháng khống chế và Làm Chậm, không kháng Độc/Bỏng.

### 5.3 Hai chế độ
| | `/sanyeu` (tự động) | `/khieuchien` (theo lượt) |
|---|---|---|
| Điều khiển | AI tự đánh | **Button**: Đánh · Chiêu 1/2/3 · Hồi Huyết Đan · Tự động · Rút lui |
| Hồi máu | Không | **3 viên Hồi Huyết Đan miễn phí mỗi trận**, mỗi viên hồi 30% Sinh Lực, tốn lượt |
| Giới hạn | — | 30 lượt; từ lượt 20 boss **Cuồng Nộ** +50% Công |
| Thua | Không mất gì, hoàn 50% Linh Lực | Không mất Tu Vi/SC, hoàn 50% Linh Lực |
| Treo máy | — | 60 giây không bấm thì AI đánh lượt đó; 3 phút thì AI đánh hết trận |

Mọi boss có cơ chế **⚠️ Tụ Lực**: cứ hành động thứ 4, boss đánh 200% Công. Embed cảnh báo trước 1 lượt.
> **Vì sao Hồi Huyết Đan miễn phí:** mô phỏng cho thấy không dùng đan thì winrate chỉ 0–30%, tức đan là một phần của độ khó. Nếu bắt mua bằng SC, mỗi trận sẽ thành "thuế" phiền phức. Vật phẩm mua thêm bằng SC là **Đại Hoàn Đan** (hồi 50%, tối đa 1/trận), một lựa chọn tùy ý.

### 5.4 Ví dụ tính tay
**Thể Tu Cấp 10** (Luyện Khí, đồ Lục +2) **vs Hoang Lang Cấp 10** (yêu thú Nhanh, khu 1)
| | Sinh Lực | Công | Thủ | Tốc | Bạo Kích | Bạo Thương |
|---|---|---|---|---|---|---|
| Thể Tu | 516 | 59 | 36 | 101 | 7,8% | 158% |
| Hoang Lang | 180 | 38 | 26 | 110 | 5% | 150% |

- Thể Tu đánh Sói: Tỉ lệ giảm = 26 / (26 + 100 + 100) = **11,5%**. Đánh thường = `59 × 0.885` = **52**; Bá Đao Trảm = `59 × 1.8 × 0.885` = **94**.
- Sói đánh Thể Tu: Tỉ lệ giảm = 36 / 236 = **15,3%**. Cắn = `38 × 0.847` = **32**.

| Tick | Thanh Sói | Thanh Thể Tu | Ai đi | Hành động | Sinh Lực Thể Tu | Sinh Lực Sói |
|---|---|---|---|---|---|---|
| 10 | 1100 | 1010 | Sói | Cắn: 32 | 484 | 180 |
| 10 | 100 | 1010 | Thể Tu | **Bá Đao Trảm**: 94 | 484 | 86 |
| 19 | 1090 | 919 | Sói | Cắn: 32 | 452 | 86 |
| 20 | 200 | 1020 | Thể Tu | Đánh thường: 52 | 452 | 34 |
| 28 | 1080 | 828 | Sói | Cắn: 32 | 420 | 34 |
| 30 | 300 | 1030 | Thể Tu | Đánh thường: 52 → **Sói gục** | 420 | 0 |

**Kết quả:** thắng sau 3 lượt, mất 18,6% Sinh Lực. Nhận **40 Tu Vi** (`8 + 3,2×10`, sau đó nhân `exp_pct` của Khí Vận), **14 SC** (`5 + 0,9×10`), 25% cơ hội +1 Huyền Thiết, 12% cơ hội rơi Pháp Bảo, 1% cơ hội Kỳ Ngộ.

---

## 6. Thế giới: Trấn Yêu Tháp & Hung Thú

### 6.1 Năm khu × 10 tầng
| Khu | Tên | Cấp quái | Cảnh Giới gợi ý | Tầng 5: Tiểu Yêu Vương | Tầng 10: Yêu Vương |
|---|---|---|---|---|---|
| 1 | 🌲 **Vạn Thú Sơn Lâm** | 1–10 | Phàm Nhân → Luyện Khí | Phong Lang Vương | **Thụ Yêu Ngàn Năm** |
| 2 | ⛏️ **Hắc Thạch Quặng Động** | 11–20 | Trúc Cơ → Kết Tinh | Địa Tinh Đầu Lĩnh | **Cổ Thạch Khôi Lỗi** |
| 3 | 🐸 **Độc Chướng Đầm Lầy** | 21–30 | Kết Tinh → Kim Đan | Vạn Độc Chu Hậu | **Tam Đầu Độc Giao** |
| 4 | 🌋 **Hỏa Diễm Sơn** | 31–40 | Nguyên Anh → Hóa Thần | Dung Nham Tích Vương | **Viêm Ma Vương** |
| 5 | ❄️ **Vạn Niên Băng Uyên** | 41–50 | Hóa Thần → Đăng Tiên | Băng Hồn Kiếm Khách | **Hàn Băng Long Vương** |

- **Cấp quái** ở tầng *f* của khu *z* là `10×(z−1) + f`.
- Thắng **3 lần Săn Yêu** để mở tầng tiếp theo. Tầng 5 và 10 phải hạ boss.
- **Không chặn cứng theo Cảnh Giới**, nhưng trần cấp (§3.1) khiến người chưa đột phá yếu hơn đáng kể so với boss.

### 6.2 Yêu thú
**Công thức gốc** (giữ nguyên v1): Sinh Lực `0.6L² + 6L + 60` · Công `0.07L² + 1.8L + 10` · Thủ `3L + 3`.
| Kiểu | Sinh Lực | Công | Thủ | Tốc | Đặc biệt |
|---|---|---|---|---|---|
| 🐢 Trâu | ×1.4 | ×0.8 | ×1.2 | 85 | — |
| 🐺 Nhanh | ×1.0 | ×1.1 | ×0.8 | 110 | — |
| ☠️ Dị Năng | ×1.0 | ×0.9 | ×1.0 | 100 | 30% gây Độc / Bỏng / Làm Chậm theo khu |
| ⚖️ Cân bằng | ×1.0 | ×1.0 | ×1.0 | 100 | — |
| ⭐ **Tinh Anh** (5% mỗi lần săn) | ×2.0 | ×1.3 | ×1.0 | — | Thưởng ×3, 40% rơi Pháp Bảo |

| Khu | 🐢 Trâu | 🐺 Nhanh | ☠️ Dị Năng | ⚖️ Cân bằng |
|---|---|---|---|---|
| 1 | Thanh Đài Nhuyễn Quái | Hoang Lang | Độc Khuẩn Yêu (Độc) | Sơn Tiêu Trinh Sát |
| 2 | Thạch Khôi Nhỏ | Huyết Bức | Thạch Hạt (Độc) | Địa Tinh Đào Mỏ |
| 3 | Thi Quỷ Bùn | Đầm Tích Dịch | Độc Chu (Độc) | Cự Thiềm Độc |
| 4 | Dung Nham Khôi Lỗi | Địa Ngục Khuyển | Hỏa Tiểu Quỷ (Bỏng) | Viêm Tích Dịch |
| 5 | Tuyết Viên | Tuyết Lang | Băng Linh (Làm Chậm) | Vong Linh Kỵ Sĩ |

### 6.3 Mười Yêu Vương (boss solo)
> **Cập nhật v2.2:** cột **Công** của boss đã được chỉnh lại (tăng 3–32%) sau khi mô phỏng chiến đấu bằng trang bị. Xem [Phụ lục v2.2 §4](file:///C:/Users/LOQ/.gemini/antigravity/brain/d4ea339f-4f39-4349-ba86-f418a89bd48d/gdd_phu_luc_v22_trang_bi.md). Sinh Lực, Thủ, Tốc và cơ chế riêng của boss giữ nguyên.
Chỉ số nền giữ nguyên bản mô phỏng v1: winrate trung bình khoảng **90%** với Tiểu Yêu Vương và **75%** với Yêu Vương khi có Pháp Bảo kỳ vọng.
| Boss | Cấp | Sinh Lực | Công | Thủ | Tốc | Cơ chế riêng | Dạy người chơi |
|---|---|---|---|---|---|---|---|
| 🐺 **Phong Lang Vương** | 5 | 420 | 41 | 15 | 105 | **Lang Hống**: cứ 3 hành động +10% Công (tối đa 3 tầng) | Đánh nhanh |
| 🌳 **Thụ Yêu Ngàn Năm** | 10 | 800 | 87 | 33 | 80 | **Hút Linh Mộc**: hồi 3% Sinh Lực mỗi lượt, bị Bỏng thì không hồi. Dưới 50%: **Rễ Trói** cứ 4 lượt Choáng 1 lượt | Hiệu ứng có giá trị, Định Thần |
| 👺 **Địa Tinh Đầu Lĩnh** | 15 | 1.020 | 124 | 47 | 100 | **Thuốc Nổ Hẹn Giờ**: nổ 35% Sinh Lực sau 3 lượt nếu không gây đủ 15% Sinh Lực boss | Bài kiểm tra sát thương |
| 🗿 **Cổ Thạch Khôi Lỗi** | 20 | 1.470 | 214 | 138 | 70 | Thủ ×2. Dưới 40%: **Vỡ Giáp**, Thủ −50%, Công +30% | Phá Giáp, Độc |
| 🕷️ **Vạn Độc Chu Hậu** | 25 | 2.410 | 239 | 96 | 110 | Đòn đánh gây Độc 5% Sinh Lực (3 tầng); cứ 5 lượt **Tơ Trói** −30 Tốc | Hấp Huyết, Hồi Nguyên |
| 🐍 **Tam Đầu Độc Giao** | 30 | 3.640 | 320 | 115 | 90 | **Miễn Độc**. Mất 1/3 và 2/3 Sinh Lực thì mọc thêm đầu (+1 đòn 60%). **Đang Bỏng thì không mọc** | Ảnh Tu dựa vào chí mạng; Pháp Tu được lợi |
| 🦎 **Dung Nham Tích Vương** | 35 | 3.880 | 414 | 146 | 105 | Đòn đánh gây Bỏng. **Da Dung Nham**: mỗi lần bị chí mạng +5% Thủ (5 tầng) | Đừng dồn hết vào chí mạng |
| 🔥 **Viêm Ma Vương** | 40 | 5.600 | 436 | 167 | 100 | Dưới 50%: **Viêm Thuẫn** 15% Sinh Lực trong 3 lượt; không phá kịp thì nổ 60% Sinh Lực người chơi. Cuồng Nộ từ lượt 15 | Bài kiểm tra sát thương + giữ chiêu mạnh |
| ⚔️ **Băng Hồn Kiếm Khách** | 45 | 5.340 | 671 | 274 | 95 | Cứ 5 lượt bật **Băng Phách Giáp** 2 lượt, phản 30% sát thương (có cảnh báo) | Đọc trận |
| 🐲 **Hàn Băng Long Vương** | 50 | 8.550 | 665 | 280 | 100 | **P1**: Tụ Lực kèm Làm Chậm. **P2** (< 60%): cứ 5 lượt Đóng Băng. **P3** (< 25%): Công +40%, Tốc +20, nhận thêm 20% sát thương | Tổng hợp mọi kỹ năng |

Bảng winrate theo từng Tu Pháp và khi dùng đồ kém 1 bậc giữ nguyên v1. Tóm tắt: đồ kém 1 bậc thì từ khu 2 trở đi winrate dưới 10%, nên Pháp Bảo là bài kiểm tra bắt buộc. Cơ chế riêng sẽ được cân lại bằng test tự động ở Giai đoạn 3.

### 6.4 Hung Thú Giáng Thế (World Boss theo từng server)
| Mục | Quy định |
|---|---|
| Thiết lập | Admin chọn kênh bằng `/config` → `PVE_CONFIG.raid_channel_id` *(mới)*, hoặc qua Admin Web (đã hỗ trợ sửa config có validate) |
| Xuất hiện | **12:00 giờ VN** (`VN_TZ` có sẵn trong `economy_db.py`), tồn tại 22 giờ |
| Xoay vòng | T2/T5 **Bắc Minh Côn** · T3/T6 **Cổ Thạch Cự Thần** · T4/T7 **Hắc Diệm Ma Long** · CN ngẫu nhiên, thưởng ×1,5 |
| Cấp Hung Thú | Trung vị Cấp của người chơi hoạt động 7 ngày gần nhất (tối thiểu 10) |
| Vé | 3 vé mỗi lần xuất hiện; mua thêm tối đa 2 vé với giá `10 ×` rồi `25 ×` SC-săn |
| Một lượt đánh | Tự động 10 lượt; bị hạ sớm thì kết thúc sớm. Sát thương ghi nhận không vượt quá Sinh Lực còn lại của Hung Thú |
| Sinh Lực | `Số người hoạt động × sát thương kỳ vọng mỗi lượt × 3 × 0,6`, sau đó tự điều chỉnh ×1,2 / ×1,05 / ×0,85 (giới hạn 0,5× → 3×) |

| Hung Thú | Phase | Hiệu ứng | Build được lợi |
|---|---|---|---|
| 🐋 **Bắc Minh Côn** *(cá Côn biển Bắc)* | 100–70% | Bình thường | — |
| | 70–40% **Mặc Hải** | Bạo Kích người đánh giảm một nửa | Công %, Trấn Yêu |
| | < 40% **Hóa Bằng** *(Côn hóa chim Bằng)* | Công Hung Thú +60% | Sinh Lực, Hộ Thể, Hấp Huyết |
| 🗿 **Cổ Thạch Cự Thần** | 100–50% | Thủ ×3 | Phá Giáp, Độc/Bỏng, Khai Thiên Đao |
| | < 50% **Lõi Lộ Ra** | Thủ ×1, phản 10% sát thương | Hấp Huyết, Sinh Lực |
| 🐉 **Hắc Diệm Ma Long** | 100–60% **Hắc Diệm** | Người đánh bị Bỏng suốt lượt | Hồi Nguyên, Định Thần |
| | 60–25% **Phi Thiên** | Đòn thường chỉ gây 50% | Pháp Tu, giảm hồi chiêu |
| | < 25% **Diệt Thế** | Lượt đánh chỉ 6 lượt nhưng +30% sát thương | Bùng nổ sát thương sớm |

**Điều kiện nhận thưởng:** ≥1 lượt đánh, **Cảnh Giới Luyện Khí trở lên và Cấp ≥ 10**, tài khoản Discord ≥ 14 ngày tuổi.
| Hạng (% sát thương trong số người tham gia) | Thưởng |
|---|---|
| Top 1 | **Thiên Đạo Bảo Rương** + 60 Cống Hiến *(cần ≥ 10 người tham gia, nếu không thì nhận Kim Rương ×2)* |
| Top 2–3 | Kim Rương ×2 + 45 Cống Hiến |
| Top 4 → 10% | Kim Rương + 35 Cống Hiến |
| Top 10% → 50% | Ngân Rương + 20 Cống Hiến |
| Còn lại | Đồng Rương + 10 Cống Hiến |
| Theo đóng góp | `+⌊100 × %sát thương⌋` Cống Hiến (tối đa +30) |
| Kết liễu (đòn cuối) | +1 Ngân Rương + danh hiệu "Trảm Yêu Giả" 24h |
| Thất bại | Mọi rương tụt 1 bậc, Cống Hiến ×0,5 |

Khi hạ Hung Thú, bot gọi `emit_log(category="economy", action="pve_raid_kill")` để ghi vào log server hiện có.

---

## 7. Kinh tế (khớp với economy hiện có)

### 7.1 Tiền tệ & tài nguyên
| Loại | Nguồn | Dùng cho | Lưu ở |
|---|---|---|---|
| **Shiina Coin (SC)** *(hiện có)* | Thưởng PvE (vào **Ví**), `/work`, `/daily`, Chat/Voice… | Cường Hóa, Tẩy Luyện, Kế Thừa, phí `/dotpha`, vé Hung Thú, `/shop` | `wallets.balance` + bảng `transactions` (tx_type `pve_*`) |
| **Tu Vi** *(hiện có)* | Chat/Voice + **PvE** | Cấp chiến đấu + Cảnh Giới | `user_cultivation.exp` |
| **Linh Lực** *(mới)* | Hồi 1 điểm / 6 phút, tối đa 120 | Săn Yêu 5, Khiêu Chiến 20 | `pve_characters` |
| **Huyền Thiết** *(mới)* | **Chỉ từ PvE** | Cường Hóa | `pve_characters` |
| **Linh Trần** *(mới)* | Luyện Hóa | Tẩy Luyện, Kế Thừa | `pve_characters` |
| **Điểm Cống Hiến** *(mới)* | Hung Thú | `/conghien` | `pve_characters` |
| **Mảnh Thiên Đạo** *(mới)* | Băng Hồn Kiếm Khách, Long Vương, Thiên Đạo Bảo Rương, shop Cống Hiến | Luyện Chế Pháp Bảo Đỏ (15 mảnh) | `pve_characters` |

> **Vì sao tài nguyên PvE không đưa vào `user_inventory`:** bảng `user_inventory` hiện tham chiếu `shop_items(id)` và dùng cho vật phẩm mua ở shop. Huyền Thiết, Linh Trần… là số lượng lớn và thay đổi liên tục, nên lưu thành **cột số** trong `pve_characters` sẽ đơn giản và nhanh hơn. Vật phẩm **tiêu hao mua bằng SC** thì vẫn đi qua `/shop` → `/inventory` → `/use` như cũ (§7.6).

### 7.2 Phần thưởng theo hoạt động (L = cấp quái/boss)
| Hoạt động | Linh Lực | Tu Vi | SC | Huyền Thiết | Pháp Bảo |
|---|---|---|---|---|---|
| Săn Yêu | 5 | `8 + 3,2L` | `5 + 0,9L` | 25%: 1 | 12% |
| Gặp Tinh Anh | 5 | ×3 | ×3 | 1 | 40% |
| Tiểu Yêu Vương | 20 | 4× | 4× | 2 | 1 món |
| Yêu Vương | 20 | 6× | 6× | 4 | 2 món |
| Hạ lần đầu (thêm) | — | +5× | +10× | +5 | +1 món **Lam trở lên** |
| Nhiệm Vụ Tông Môn (đủ 3/3) | — | 10× | 10× | 2 | + 1 Hồi Linh Đan (+50 Linh Lực) |

> **Lý do hai công thức:**
> - **Tu Vi `8 + 3,2L`** bằng 80% EXP của v1, vì người chơi còn nhận Tu Vi từ Chat/Voice (khoảng 1.000–3.000/ngày). Với khoảng 1.500 Tu Vi/ngày từ Chat, đường lên cấp gần như trùng v1 (Cấp 50 khoảng ngày 53).
> - **SC `5 + 0,9L`** xấp xỉ 1/3 "vàng" của v1. Một ngày PvE đầy đủ cho **980 SC (Cấp 10) → 3.500 SC (Cấp 50)**, tương đương 7–25 lần `/work` (trung bình 130 SC). PvE là một "nghề" có giá trị nhưng không đè bẹp `/work`.
> - Tất cả Tu Vi PvE đi qua `add_cultivation_exp()`, nên được nhân `exp_pct` (trần 80%) và `exp_multiplier`.

### 7.3 Bảng rơi Pháp Bảo (trọng số %)
| Nguồn | ⬜ Phàm | 🟩 Lục | 🟦 Lam | 🟪 Tím | 🟧 Cam | 🟥 Đỏ |
|---|---|---|---|---|---|---|
| Săn Yêu (khi rơi) | 62 | 28 | 9 | 0,95 | 0,05 | — |
| Tiểu Yêu Vương | 15 | 45 | 30 | 9,2 | 0,8 | — *(Băng Hồn Kiếm Khách: 🟧 0,75 · 🟥 0,05)* |
| Yêu Vương | — | 30 | 45 | 23 | 2 | — *(Long Vương: 🟧 1,9 · 🟥 0,1)* |
| Đồng Rương | — | 40 | 45 | 14 | 1 | — |
| Ngân Rương | — | — | 60 | 36 | 4 | — |
| Kim Rương (2 món) | — | — | 30 | 60 | 9,5 | 0,5 *(chỉ khi Cấp ≥ 41)* |
| Thiên Đạo Bảo Rương | 1 🟧 chắc chắn + 1 Mảnh Thiên Đạo + 1 lần roll Kim Rương | | | | | |

**SC & Huyền Thiết trong rương:** Đồng `5×` SC-săn + 2 · Ngân `10×` + 4 · Kim `20×` + 8 · Thiên Đạo `40×` + 15.
**Cơ Duyên** nhân trọng số 🟦🟪🟧🟥 với `(1 + Cơ Duyên)` rồi chuẩn hóa lại (trần 50%).

### 7.4 Bảo hiểm
- **Bảo hiểm Cam:** 80 lần roll từ boss/rương mà không ra Cam thì lần sau chắc chắn ra Cam. Bộ đếm hiển thị kiểu `Bảo hiểm Cam: 37/80`, cùng phong cách với `Bảo hiểm Cam/Đỏ: x/10` của Tẩy Tủy Đan.
- **Pháp Bảo Đỏ:** 15 Mảnh Thiên Đạo → Luyện Chế, mất khoảng **2 tháng** ở khu 5 (~0,26 mảnh/ngày).

### 7.5 Shop Cống Hiến (`/conghien`) *(mới)*
| Món | Giá | Giới hạn |
|---|---|---|
| Hộ Phù (chống tụt cấp Cường Hóa) | 40 | 5/tuần |
| Cam Bảo Rương **chọn vị trí** | 300 | 1/tuần |
| Mảnh Thiên Đạo | 150 | 1/tuần |
| Hồi Linh Đan | 25 | 3/tuần |
| Danh hiệu **"Đồ Long Giả"** trên Public Dashboard | 500 | Dùng lại cơ chế `dashboard_badge` hiện có |

### 7.6 Vật phẩm PvE mới trong `/shop` (mua bằng SC)
Thêm vào `DEFAULT_SHOP_CATALOG` trong `economy_db.py` (admin dùng `/shop seed` để nạp):
| `effect_code` | Tên | Giá | `max_per_user` | Cách dùng |
|---|---|---|---|---|
| `pve_dai_hoan_dan` | Đại Hoàn Đan | 120 | 10 | Tự dùng trong `/khieuchien` (nút riêng, hồi 50%, tối đa 1/trận) |
| `pve_thien_cong_phu` | Thiên Công Phù | 900 | 10 | Chọn khi Cường Hóa: +5% tỉ lệ 1 lần |
| `pve_hoi_linh_dan` | Hồi Linh Đan | 1.500 | 3 | `/use`: +50 Linh Lực, **tối đa 1 lần/ngày** từ shop |
| `pve_chuyen_tu_dan` | Chuyển Tu Đan | 5.000 | 3 | `/use`: đổi Tu Pháp |

Mở rộng kho Pháp Bảo **không** đi qua shop: lệnh `/phapbao morong` trừ SC trực tiếp và ghi `transactions` (tx_type `pve_inventory`).

> **Lý do giá:**
> - Thiên Công Phù 900 SC xấp xỉ 20× SC-săn ở iLv48: đáng mua khi đẩy +13 → +15 (mỗi lần thử ~3.600–4.800 SC), lãng phí ở cấp thấp.
> - Hồi Linh Đan 1.500 SC có tiền lệ là *Cà Phê Tăng Ca* (250 SC reset `/work`, 3 lần/ngày). Giới hạn 1 lần/ngày để SC không đổi thành Tu Vi vô hạn.
> - Chuyển Tu Đan 5.000 SC ngang *Thuốc Chuyển Đổi Con Đường*.

### 7.7 Ngân sách SC của một người chơi PvE (đối chiếu kinh tế bot)
**Giả định:** ngoài PvE, người chơi kiếm thêm khoảng **2.000 SC/ngày** (`/daily` + ~8 lần `/work` + Chat), Chat cho 1.500 Tu Vi/ngày.
| Mốc | Ngày | SC từ PvE (lũy kế) | SC khác (lũy kế) | **Tổng thu** | Phí `/dotpha` lũy kế | Cường Hóa lũy kế (ước tính) | **Tổng chi** | Chi/Thu |
|---|---|---|---|---|---|---|---|---|
| Cấp 10 | 1,9 | 1.400 | 3.800 | 5.200 | 1.000 | ~200 | ~1.200 | 23% |
| Cấp 20 | 8 | 9.400 | 16.100 | 25.500 | 11.000 | ~2.000 | ~13.000 | 51% |
| Cấp 30 | 18,6 | 29.600 | 37.200 | 66.800 | 25.000 | ~10.400 | ~35.400 | 53% |
| Cấp 40 | 33,6 | 67.700 | 67.200 | 134.900 | 89.000 | ~30.000 | ~119.000 | 88% |
| Cấp 50 | 53 | 129.100 | 106.000 | 235.100 | 159.000 | ~86.000 | ~245.000 | **104%** |

**Kết luận:**
- **Đầu game (Cấp < 30)** người chơi dư khoảng 30.000 SC. Phần này có thể chảy vào Casino/Shop, gây lạm phát nhẹ nhưng giúp người mới thấy PvE "đáng chơi".
- **Từ Cấp 30 trở đi**, PvE trở thành **nơi tiêu SC lớn hơn nơi phát SC**: phí đột phá Nguyên Anh, Hóa Thần, Đăng Tiên cùng Cường Hóa +8 → +10 hút gần hết thu nhập. Tính cả quá trình, ảnh hưởng tới kinh tế chung gần như **trung tính**.
- **Lượng SC PvE phát ra mỗi ngày có trần cứng** nhờ Linh Lực (tối đa ~3.500 SC/ngày ở Cấp 50), nên không thể "cày PvE vô hạn lấy SC đi cược".
- **Cần có công cụ chỉnh:** `PVE_CONFIG.coin_multiplier`, `PVE_CONFIG.exp_multiplier` và theo dõi `transactions` với tx_type `pve_reward` / `pve_enhance` / `pve_fee` trong Admin Web → Economy Overview.

### 7.8 Danh sách sink SC & cách chống lạm phát
| Sink | Mức độ |
|---|---|
| Phí `/dotpha` (hiện có, 159.000 SC tổng) | ⭐⭐⭐⭐⭐ |
| Cường Hóa (+13 → +15 là sink không đáy) | ⭐⭐⭐⭐⭐ |
| Tẩy Luyện (×1,5 mỗi lần) | ⭐⭐⭐⭐ |
| Kế Thừa 30% | ⭐⭐⭐ |
| Vé Hung Thú, Thiên Công Phù, Đại Hoàn Đan, Hồi Linh Đan | ⭐⭐ |
| Mở rộng kho, Chuyển Tu Đan | ⭐ |

**Các nguyên tắc:**
1. Chi phí tăng theo iLv.
2. Pháp Bảo **không giao dịch được** trong MVP, chống acc clone và nhân bản đồ. `/pay` SC vẫn hoạt động như cũ.
3. Huyền Thiết chỉ rơi trong PvE.
4. Mọi số liệu nằm trong `game_data/pve/*.json` và `PVE_CONFIG`.

---

## 8. Balance

### 8.1 Chỉ số theo Cấp (Pháp Bảo kỳ vọng, giữ nguyên v1)
| Cấp | 🗿 Thể Tu (SL / Công / Thủ / Tốc) | 🌑 Ảnh Tu (SL / Công / Thủ / Tốc / BK) | 🔥 Pháp Tu (SL / Công / Thủ / Tốc) |
|---|---|---|---|
| 10 | 516 / 59 / 36 / 101 | 427 / 62 / 33 / 116 / 18% | 404 / 70 / 31 / 106 |
| 20 | 1.029 / 121 / 75 / 105 | 850 / 127 / 68 / 120 / 21% | 805 / 144 / 64 / 110 |
| 30 | 1.694 / 205 / 124 / 110 | 1.400 / 214 / 113 / 125 / 25% | 1.326 / 244 / 107 / 115 |
| 40 | 2.481 / 305 / 180 / 116 | 2.050 / 320 / 164 / 131 / 29% | 1.942 / 363 / 156 / 121 |
| 50 | 3.494 / 439 / 252 / 125 | 2.886 / 460 / 229 / 140 / 34% | 2.734 / 522 / 218 / 130 |

### 8.2 Thời gian lên cấp (theo lượng Tu Vi từ Chat)
| Tu Vi từ Chat/Voice mỗi ngày | Cấp 10 | Cấp 20 | Cấp 30 | Cấp 40 | Cấp 50 |
|---|---|---|---|---|---|
| 0 (chỉ chơi PvE) | 3,4 ngày | 11,9 | 25,1 | 42,8 | 65 |
| 1.500 (chat vừa phải) | 1,9 | 8,0 | 18,6 | 33,5 | **53** |
| 3.000 (rất tích cực) | 1,3 | 6,1 | 14,9 | 27,9 | 45 |
| *Chỉ chat, không PvE (hiện tại)* | — | — | — | — | *Đăng Tiên ≈ 290 ngày* |

> PvE giúp người chơi tiến bộ nhanh hơn khoảng **5 lần** so với chỉ chat, nhưng người chat nhiều vẫn được lợi. Hai nhóm người chơi bổ trợ cho nhau thay vì cạnh tranh.

### 8.3 Ước tính thời gian các mục tiêu
| Mục tiêu | Thời gian |
|---|---|
| Pháp Bảo Cam đầu tiên (bất kỳ) | ~10 ngày từ khi đánh boss (tối đa ~14 ngày nhờ bảo hiểm) |
| Cam đúng vị trí mong muốn | ~10–12 ngày (rơi ngẫu nhiên + Cam Bảo Rương chọn vị trí) |
| Cam có tên cụ thể | ~2 tháng farm boss tương ứng |
| Đủ 4 món 1 bộ Set | ~3–4 tuần |
| 1 món +10 (Cấp 50) | ~3,6 ngày SC từ PvE (~2,3 ngày nếu tính cả thu nhập khác) |
| 1 món +15 | ~70 ngày SC từ PvE (hardcore) |
| Pháp Bảo Đỏ đầu tiên | ~2 tháng ở khu 5 |

---

## 9. Chống abuse

| Lớp | Cơ chế | Dựa trên phần nào của bot |
|---|---|---|
| Tài nguyên | Linh Lực (120, 1 điểm/6 phút) + vé Hung Thú | — |
| Hành động đồng thời | `asyncio.Lock` theo `(guild_id, user_id)` trong cog, cộng thêm `BEGIN IMMEDIATE` + `threading.Lock` sẵn có của `EconomyDB` | Mẫu ACID của `economy_db.py` |
| Button | `interaction_check` chỉ cho chủ bảng bấm (giống `InnateInitView`). `custom_id` chứa `session_id:turn`; nút của lượt cũ bị bỏ qua | Mẫu View hiện có |
| Nhận thưởng | Khóa idempotency `boss:<session_id>`, `raid:<raid_id>:<user_id>`; trạng thái session lưu DB, bot restart vẫn khôi phục được | Mẫu `resolve_tay_tuy_reroll(expected_codes=…)` |
| Kênh | `config.check_economy_channel_access()` + `PVE_CONFIG.allowed_channel_ids` | Có sẵn |
| Bật/tắt | `config.is_feature_enabled("pve_tower")` | Có sẵn |
| Log | `emit_log(category="economy", action="pve_*")` cho rơi Đỏ, +13 trở lên, hạ Hung Thú, bị Tẩu Hỏa Nhập Ma | `utils/audit_logger.py` |

### 9.1 Tâm Ma Khảo Nghiệm (captcha)
**Kích hoạt khi:** hơn 60 hành động PvE trong 1 giờ, **hoặc** 20 lệnh liên tiếp có khoảng cách quá đều (độ lệch chuẩn < 0,3 giây), **hoặc** ngẫu nhiên 1/150 lần săn.

**Hiển thị:** *"Tâm ma hiện hình! Hãy chỉ ra đâu là **Trọng Đao**"*, kèm 5 nút xáo trộn vị trí, trong 60 giây.
| Kết quả | Hậu quả |
|---|---|
| Đúng | Tiếp tục, thưởng **1 Huyền Thiết** |
| Sai 3 lần / hết giờ | **Tẩu Hỏa Nhập Ma**: khóa lệnh PvE 15 phút. Tái phạm trong 24h: 1 giờ → 24 giờ → gửi log cho admin |

### 9.2 Chống acc clone
- Pháp Bảo và tài nguyên PvE **không chuyển nhượng được**.
- Thưởng Hung Thú yêu cầu Luyện Khí, Cấp ≥ 10 và tài khoản Discord ≥ 14 ngày (đọc từ snowflake).
- Thiên Đạo Bảo Rương cần ≥ 10 người tham gia.
- `/pay` SC vẫn hoạt động như cũ, nhưng clone không có cách nào nhanh để kiếm SC từ PvE vì Linh Lực giới hạn mỗi ngày.

---

## 10. Lệnh & mock giao diện

### 10.1 Danh sách lệnh
Tên lệnh viết không dấu và có alias ngắn, theo kiểu `/khivan`/`/kv` và `/dotpha`/`/dp`.
| Lệnh | Mô tả |
|---|---|
| `/nhanvat` (`/nv`) `[member]` | Hồ sơ Tu Sĩ: Cấp, Cảnh Giới, Tu Pháp, chỉ số, Pháp Bảo đang mặc, Linh Lực. Lần đầu hiện bảng chọn Tu Pháp |
| `/phapbao kho` `[vi_tri] [pham] [trang]` | Kho Pháp Bảo, phân trang bằng Button (`chunk_items`) |
| `/phapbao xem\|mac\|thao\|sosanh\|khoa` | Xem chi tiết / mặc / tháo / so sánh / khóa (có autocomplete ID) |
| `/phapbao cuonghoa` `<id> [thien_cong_phu]` | Cường Hóa |
| `/phapbao tayluyen` `<id> <dong> <kieu>` | Mài Giũa / Tẩy Luyện |
| `/phapbao kethua` `<tu_id> <den_id>` | Kế Thừa cường hóa |
| `/phapbao luyenhoa` `<id \| pham>` | Luyện Hóa (có xác nhận) |
| `/phapbao morong` | Mở rộng kho |
| `/sanyeu` (`/sy`) `[tang] [so_lan 1–5]` | Săn Yêu tự động |
| `/thap` | Bản đồ Trấn Yêu Tháp |
| `/khieuchien` (`/kc`) `[tang]` | Đánh Yêu Vương theo lượt |
| `/hungthu` (`/ht`) | Xem và tấn công Hung Thú |
| `/conghien` | Shop Cống Hiến |
| `/luyenche` `<phap_bao_do>` | Đổi 15 Mảnh Thiên Đạo lấy Pháp Bảo Đỏ |
| `/nhiemvu` | Nhiệm Vụ Tông Môn hằng ngày |
| `/chienluc_top` | Bảng xếp hạng Chiến Lực (giống `/tuvi_top`) |
| `/caidat_pve` | Kiểu hiển thị trận, tự động Luyện Hóa |
| `/pve_admin` | Admin: xem/chỉnh dữ liệu PvE của thành viên (giống `/eco_admin`) |
| **Mở rộng lệnh cũ** | `/cooldowns` hiện thêm Linh Lực và vé Hung Thú · `/shop` bán vật phẩm PvE · `/use` dùng Hồi Linh Đan, Chuyển Tu Đan · `/help` thêm mục Trấn Yêu Tháp |

### 10.2 Mock embed (theo phong cách `utils/ui.py`)
*Màu viền dùng `Theme` hoặc màu Cảnh Giới/phẩm. Emoji chỉ dùng cho phẩm màu và huy hiệu Cảnh Giới.*

**`/nhanvat`** (màu = màu Cảnh Giới, như `/khivan`)
```text
Hồ Sơ Tu Sĩ — Hắc Phong
Cảnh giới: 🔮 Kim Đan • Tu Pháp: Thể Tu
Cấp 27 / 30 (trần Kim Đan)
`██████████░░░░` 71.4% → Cấp 28
Linh Lực: 87/120 (đầy sau 1h18m)

1. Chỉ số
Sinh Lực 1.540 • Công 188 • Thủ 117 • Tốc 109
Bạo Kích 14% • Bạo Thương 180% • Chiến Lực 1.204

2. Pháp Bảo
Binh Khí  🟦 [Lam] Đao Răng Cưa Phá Quân +6
Đạo Quan  🟪 [Tím] Quan Vảy Thằn Lằn Bất Diệt +6
Đạo Bào   🟪 [Tím] Bào Thạch Khôi (Set 2/4) +5
Vân Hài   🟧 [Cam] Truy Phong Hài +5
Giới Chỉ  🟦 [Lam] Giới Chỉ Phỉ Thúy Phá Phong +6
Ngọc Bội  🟪 [Tím] Bội Thạch Khôi (Set 2/4) +5

3. Trấn Yêu Tháp
Khu 3 — Tầng 7 • Huyền Thiết 41 • Linh Trần 230
Footer: Bảo hiểm Cam: 37/80 • Dùng /dotpha khi chạm trần cấp
[Kho Pháp Bảo] [Chỉ số chi tiết] [Trấn Yêu Tháp]
```

**`/sanyeu so_lan:5`** (`Theme.GAME`)
```text
Săn Yêu — Độc Chướng Đầm Lầy, Tầng 7 (x5)
Thắng 5/5 • Sinh Lực còn 71% • Linh Lực −25

Cự Thiềm Độc — 3 lượt
Đầm Tích Dịch — 2 lượt
Độc Chu [Tinh Anh] — 5 lượt (thưởng x3)
Thi Quỷ Bùn — 4 lượt
Đầm Tích Dịch — 3 lượt

Nhận: +823 Tu Vi (Khí Vận +25%) • +205 SC • +3 Huyền Thiết
🟦 [Lam] Hài Da Cóc Phong Hành (iLv 27) — tốt hơn món đang mặc
⬜ [Phàm] Quan Vảy Thằn Lằn → tự Luyện Hóa (+1 Linh Trần)
Footer: Ví: 12,430 SC • Kỳ Ngộ có thể xuất hiện khi săn
[Săn tiếp x5] [Xem Pháp Bảo mới]
```
*(Cách tính ở Cấp 27: 5 lần săn và Tinh Anh thưởng ×3, tổng bằng 7 suất. Tu Vi `(8 + 3,2×27) × 7 = 658`, nhân `exp_pct` +25% = **823**. SC `(5 + 0,9×27) × 7` = **205**.)*

**`/khieuchien`** (một message, được edit sau mỗi lượt)
```text
Khiêu Chiến — Tam Đầu Độc Giao (Cấp 30)          Lượt 7/30
Yêu Vương  `██████████░░░░` 2,210 / 3,640 • 2 đầu
Bỏng (1 lượt) — sẽ không mọc đầu khi đang bị Bỏng
⚠️ Độc Giao đang Tụ Lực! Đòn kế tiếp gây 200% sát thương.

Hắc Phong — Thể Tu Cấp 30
Sinh Lực `███████░░░░░░░` 1,012 / 1,694 • Khiên 0
Hồi Huyết Đan 2/3 • Đại Hoàn Đan 1

Lượt 6: Bá Đao Trảm → 356 (Bạo Kích!)
Lượt 6: Đầu #1 cắn → 214 • Đầu #2 cắn → 131
[Đánh] [Bá Đao Trảm (2)] [Kim Cương Hộ Thể] [Cuồng Đao Loạn Vũ]
[Hồi Huyết Đan] [Tự động] [Rút lui]
```

**`/phapbao cuonghoa`** (`Theme.GOLD`)
```text
Cường Hóa — 🟪 [Tím] Băng Tinh Đao Phá Quân +8 → +9
Tỉ lệ: 45% + Thiên Công Tích Lũy 22% = 67%
Chi phí: 1,717 SC • 5 Huyền Thiết • Ví còn: 18,430 SC
Thất bại: giữ nguyên +8
[Cường Hóa] [Dùng Thiên Công Phù (+5%)] [Hủy]
```

**`/hungthu`** (embed công khai trong kênh raid, cập nhật tối đa mỗi 10 giây)
```text
Hung Thú Giáng Thế — Hắc Diệm Ma Long (Cấp 34)
`████████░░░░░░` 55% • Phase 2: Phi Thiên — đòn thường chỉ gây 50%
Còn 14h22m • 47 tu sĩ tham chiến

Bảng Cống Hiến
#01 Hắc Phong — 182,400 (9.1%)
#02 Mèo Ú — 160,950 (8.0%)
#03 Shiina — 141,200 (7.1%)
[Tấn công (còn 3 vé)] [Đóng góp của tôi] [Cơ chế]
```
Kết quả từng lượt đánh gửi **ephemeral** để kênh không bị ngập.

---

## 11. Kiến trúc tích hợp (xem trước Giai đoạn 3)

```text
MahihiShiina-2.0/
├── cogs/PvE/                    # main.py tự load (rglob *.py + setup(bot))
│   ├── character.py             # /nhanvat /nv /chienluc_top /caidat_pve
│   ├── phapbao.py               # nhóm /phapbao
│   ├── hunt.py                  # /sanyeu /sy /thap
│   ├── boss.py                  # /khieuchien /kc (BossBattleView, khôi phục session)
│   ├── raid.py                  # /hungthu /ht + tasks.loop tạo/chốt Hung Thú
│   └── sect.py                  # /conghien /luyenche /nhiemvu /pve_admin
├── pve/                         # LOGIC THUẦN, không import disnake, unit test được
│   ├── engine/{stats,combat,effects,ai}.py
│   ├── itemgen.py  loot.py  enhance.py  captcha.py
│   └── data_loader.py           # đọc + validate game_data/pve/*.json, cache trong RAM
├── utils/pve_db.py              # Repository: dùng chung _connect()/_lock của EconomyDB → cùng transaction với wallets
├── game_data/pve/               # COMMIT lên git (data/ bị gitignore)
│   ├── classes.json  skills.json  zones.json  monsters.json  bosses.json  raids.json
│   ├── items_base.json  affixes.json  uniques.json  sets.json
│   └── drop_tables.json  enhance.json  economy.json
└── tests/test_pve_{engine,itemgen,loot,enhance,db,raid}.py
```

| Hạng mục | Thiết kế |
|---|---|
| **Bảng mới trong `economy.db`** | `pve_characters` (Tu Pháp, Linh Lực, tài nguyên, tiến độ tháp, bảo hiểm, cài đặt, Tẩu Hỏa) · `pve_items` (UUID, base, vị trí, phẩm, iLv, Phẩm Chất, cường hóa, affix JSON, đang mặc, khóa) · `pve_boss_sessions` (state JSON + seed để phát lại) · `pve_raids` · `pve_raid_hits` · `pve_daily` · `pve_weekly_limits` |
| **Migration** | `CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info` / `ALTER TABLE`, theo đúng mẫu `_init_schema` hiện có |
| **Trừ Sinh Lực Hung Thú** | Một transaction: `UPDATE pve_raids SET hp = MAX(hp − ?, 0) WHERE id = ? AND hp > 0 RETURNING hp` → sát thương ghi nhận = `min(dmg, hp_trước)` → upsert `pve_raid_hits` → nếu hp = 0 thì đánh dấu người kết liễu. Bot chạy 1 process và có lock toàn cục nên không bị lệch Sinh Lực |
| **Hiệu năng** | Mô phỏng 1 trận bằng Python thuần chỉ tốn vài ms. Truy vấn DB qua `asyncio.to_thread`. Embed Hung Thú edit tối đa 1 lần/10 giây (chống rate-limit) |
| **Cấu hình** | `FEATURE_FLAGS.pve_tower` + `PVE_CONFIG{coin_multiplier, exp_multiplier, stamina_max, stamina_regen_sec, hunt_cost, boss_cost, raid_channel_id, raid_spawn_hour, raid_duration_hours, raid_tickets, raid_min_account_age_days, captcha_*, allowed_channel_ids}`, tất cả có trong `CONFIG_VALIDATION_RULES` để chỉnh qua `/config` và Admin Web |
| **Sửa nhỏ code cũ** | `economy_db.py`: thêm 4 vật phẩm vào `DEFAULT_SHOP_CATALOG` · `cooldowns.py`: hiện Linh Lực · `cultivation.py`: thêm nguồn Kỳ Ngộ `hunt` · `destiny_data.py`: *(tùy chọn)* Nghịch Thiên PvE + trần mới · `help.py` · tài liệu `CONTEXT.md`, `ARCHITECTURE.md`, `CHANGELOG.md` |
| **Test** | Tái hiện ví dụ §5.4; mô phỏng winrate nằm trong khoảng mục tiêu; thống kê 100k lần roll khớp bảng rơi ±1%; bảo hiểm; chi phí Cường Hóa; 100 lượt đánh Hung Thú song song mà tổng đóng góp bằng đúng Sinh Lực đã mất; trần cấp theo Cảnh Giới |

---

## 12. Cần bạn chốt trước khi code

1. **Nghịch Thiên PvE (§3.4):** thêm vào **pool chung** của `/dotpha`, tách **pool riêng**, hay **bỏ** trong MVP?
2. **Con Đường Phi Phàm (§3.5):** giữ năng lực chiến đấu, Diễn pháp và Đặc Tính trong MVP, hay để bản sau?
3. **Phạm vi MVP:** đầy đủ như tài liệu, hay bản gọn (chưa có Set, Pháp Bảo Đỏ, Tẩy Luyện)?
4. **Thưởng SC trả vào Ví** (có thể bị `/rob`, giống `/work`) hay vào **Ngân hàng**?
5. **Hồi Linh Đan bán bằng SC** (1 lần/ngày): đồng ý không? Có thể chỉ để ở shop Cống Hiến.
6. **Giờ Hung Thú 12:00** và kênh raid: dùng kênh nào trên server của bạn?
7. **Mức hiệu chỉnh kinh tế:** giữ hệ số SC `5 + 0,9L`, hay muốn PvE "rộng tay" hơn hoặc "chặt" hơn (chỉnh bằng `coin_multiplier`)?
