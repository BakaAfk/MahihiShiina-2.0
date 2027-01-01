# TOIR Patch 1.0 — Technical Implementation Specification

> Tài liệu đặc tả kỹ thuật đầy đủ cho **Update TOIR Patch 1.0** (MahihiShiina 2.0), tổng hợp từ bản thiết kế gốc (`Update TOIR Patch 1.0`, `Pool pet`, `Hệ thống con đường`) và các chốt thống nhất cuối cùng trong kênh `#⚙️・mechanics`.

---

> **Cập nhật 02/01/2027** — Theo [quyết định trong #mechanics](https://discord.com/channels/872692134845759508/1582833691426820176/1588602506663956733), boss tầng 50 có 11.250 HP. Các thông số còn lại do bên triển khai chọn. Giữ giá mỗi món qua `/phapbao chebo` ở mức 3 Linh Văn Thạch cho Sương Mai (Lv25), 10 cho Nhật Quang (Lv35), 25 cho Thiên Hà (Lv45). Mỗi trận Khiêu Chiến thắng nhận 1 Đá Phá Cảnh, kể cả khi đánh lại. Mỗi lần tăng một tiểu cảnh qua `/tieucanh` tiêu hao 1 đá. Giữ nguyên công thức Chiến Lực.

> **Cập nhật 01/01/2027** theo [phản hồi 11 mục của zyncxiiv](https://discord.com/channels/872692134845759508/1582833691426820176/1588528149606703156) và [đính chính thuật ngữ Story](https://discord.com/channels/872692134845759508/1582833691426820176/1588546876347777136). Các lựa chọn là **1A · 2A · 3B · 4B · 5A · 6B · 7A · 8B · 9B · 10A · 11A**. Mục §5.5 chỉ áp dụng sau đợt reset dữ liệu sau này, độc lập với việc xóa pet cũ trong §2.5.

> **Bổ sung ngày 01/01/2027** — [Đề xuất chi tiết](https://discord.com/channels/872692134845759508/1582833691426820176/1588552296822865931) và [phản hồi xác nhận của zyncxiiv](https://discord.com/channels/872692134845759508/1582833691426820176/1588553237290680392) về thưởng Săn yêu, cách cân boss tầng 50 (§4.2) và xét lại mốc Story sau reset (§5.5).

## 0. Ràng buộc kiến trúc & Bất biến bắt buộc (Đọc trước khi code)

Mọi thay đổi **bắt buộc** tuân thủ `AGENTS.md` và kiến trúc hiện tại của **MahihiShiina 2.0**:

1. **ACID & Concurrency:**
   - Giữ `utils/economy_db.py` làm lớp lắp ráp (`EconomyDB`); logic mới đặt đúng domain mixin trong `utils/economy_mixins/` (`casino.py`, `shop.py`, `cultivation.py`, `cccd.py`, `pathway.py`, `stories.py`, `pets.py`, `common.py`).
   - Mọi thao tác trừ/cộng coin, tách/đột phá pet, đổi path, bồi dưỡng linh thể, mua shop và trừ máu Hung Thú phải nằm trong cùng `self._lock` và transaction SQLite `BEGIN IMMEDIATE`.
   - `utils/pve_db.py` tiếp tục chia sẻ `self.eco_db._lock` và cùng file `data/economy.db`.
2. **Event Loop & Typing:**
   - Mọi thao tác SQLite trong Discord command/view handler chạy qua `await asyncio.to_thread(...)`.
   - Dùng `UserLike`, `InteractionLike` từ `utils/ui.py`; không dùng `disnake.Embed.Empty` (dùng `None`), không thêm `# type: ignore` hay `# noqa` trần.
   - Mọi cấu hình mới thêm vào `DEFAULT_SETTINGS` của `config.py` phải khai báo type trong khối `if TYPE_CHECKING:` ở đầu `config.py` và thêm validation rule nếu cần.
3. **Migration DB an toàn & idempotent:**
   - DB hiện có (`data/economy.db`) đang chạy thực tế trên server. Mọi thay đổi schema phải chạy migration idempotent (`CREATE TABLE IF NOT EXISTS`, `PRAGMA table_info` + `ALTER TABLE`, backfill an toàn trong transaction) — bảo toàn toàn bộ dữ liệu ví, tu vi, path, PvE, story hiện có; **riêng hệ thống 20 pet cũ (`user_pets`) được xóa sạch có chủ đích 1 lần** để triển khai mới hoàn toàn hệ thống Companion 65 loài (xem §2.5).
4. **Cổng chất lượng bắt buộc sau khi triển khai:**
   ```bash
   python scripts/check_quality.py --base origin/main
   python -m compileall -q cogs events utils pve dashboard tests scripts config.py main.py
   python -m unittest discover -s tests -v
   ```

---

## 1. Phần 0 — Cân bằng Casino & Chống lạm phát

### 1.1. Mục tiêu
Khóa triệt để vòng lặp in tiền không giới hạn từ `Bảo Hiểm Casino 24 Giờ` trên các game 50/50 (`/cf`, `/dice`).

### 1.2. Thay đổi thông số & logic
- **`DEFAULT_SHOP_CATALOG` (`utils/economy_mixins/common.py`):**
  - Tăng giá `Bảo Hiểm Casino 24 Giờ` (`effect_code = "casino_insurance_24h"`) từ `4,000` → **`20,000`** SC.
  - Cần cập nhật sync giá/mô tả cho DB hiện có nếu shop item vẫn đang ở giá cũ (hoặc qua migration helper).
- **Trần lãi Casino PvE theo ngày (`CASINO_CONFIG` trong `config.py` + `utils/economy_mixins/casino.py`):**
  - Thêm key config: `CASINO_CONFIG.daily_gross_profit_cap = 100000` (mặc định `100,000` SC/ngày, reset lúc `00:00` GMT+7 theo `VN_TZ`).
  - Định nghĩa: **Tổng lãi từng ván thắng cộng dồn trong ngày, KHÔNG trừ các ván thua** (`gross_win_profit = sum(max(0, payout - stake))`).
  - Khi người chơi thắng một ván Casino PvE:
    - Tính `remaining_cap = max(0, daily_gross_profit_cap - used_today)`.
    - Nếu `used_today >= daily_gross_profit_cap`: khóa đặt cược Casino PvE (trả về lỗi rõ ràng kèm thời gian reset 00:00 VN) hoặc chỉ trả tối đa `stake + remaining_cap` cho ván cuối rồi chặn các ván tiếp theo. Khuyến nghị: **kiểm tra `used_today >= cap` ngay trước khi cho cược PvE**, đồng thời **clamp phần lãi ròng của ván thắng cuối không vượt quá `remaining_cap`** để không lách trần bằng 1 cú all-in 50k.
  - Lưu cột theo dõi trên bảng `user_story_progress` hoặc bảng mới `user_casino_daily (guild_id, user_id, daily_date, gross_profit_used, updated_at)`.
  - Lưu ý: Không áp dụng trần này lên Casino PvP (vì PvP là zero-sum giữa người chơi).

---

## 2. Phần I — Đại tu Hệ thống Companion (Bạn đồng hành)

### 2.1. Pool & Gacha (`utils/story_pet_data.py`, `game_data/companions.json` mới, `config.py`)
- **Pool 65 Companion** (dữ liệu từ sheet `Pool pet`, ảnh từ thư mục Google Drive — lưu cấu hình tĩnh trong `game_data/companions.json` để dễ quản lý/chỉnh sửa mà không phình code Python):
  - **Common (25 con) — 58.9%** | **Rare (15 con) — 30.0%** | **Epic (12 con) — 10.0%** | **Legendary (8 con) — 1.0%** | **Mythic (5 con) — 0.1%**.
  - Rate trong cùng 1 tier chia đều cho tất cả Companion của tier đó.
  - 5 Mythic cố định kèm Unique Skill:
    1. `indescribable_distance` (**Indescribable Distance**): Khi vào trận PvE, mỗi lần chí mạng tăng **`+1.5%` TLBK (CRIT)** và **`+3%` STBK (CDMG)**, **giới hạn tối đa `12` stack** (trong khung chốt `10–15` stack; đề xuất mặc định `12` stack = tối đa `+18%` CRIT / `+36%` CDMG, có thể cấu hình qua `PET_CONFIG`).
    2. `acid` (**Acid**): Mỗi lượt roll Companion thứ 10 (đếm theo `total_rolls % 10 == 0`), nhân `x5` tỉ lệ ra Legendary và Mythic (**tuân thủ trần cứng tổng rate sau mọi buff: Legendary ≤ `5.0%`, Mythic ≤ `1.0%`**). *Lưu ý:* Hiệu ứng này chỉ kích hoạt khi `Acid` đang được trang bị trong 1 trong 3 slot (hoặc sở hữu — cần ghi rõ trong UI; khuyến nghị **đang trang bị** để có chiến thuật xoay đội hình).
    3. `final_dragon_apocalypse` (**Final Dragon of Apocalypse**): Lần kích hoạt đầu tiên của mỗi kỹ năng trong trận chắc chắn chí mạng và nhận thêm `STBK = 2 × TLBK` cho đòn đó (dùng TLBK hiệu lực tại thời điểm tung chiêu).
    4. `divine_skull_indulgence` (**Divine Skull of Indulgence**): Khi gây sát thương khiến mục tiêu còn dưới `5%` HP tối đa sẽ lập tức kết liễu. **CẤM kích hoạt lên Hung Thú (Raid Boss)** (`battle_mode != "raid"`).
    5. `perpetual_matrix` (**Ma trận điều hành vĩnh cửu**): Trong PvE, lần đầu tiên nhân vật chết trong trận sẽ hồi sinh ngay với `1 HP` (tối đa 1 lần/trận; nếu đeo nhiều bản sao vẫn chỉ kích hoạt 1 lần/trận để tránh bất tử vô hạn).
  - *Bỏ qua* 2 dòng joke ở cuối sheet (`ĐẠI TƯỚNG TÔ LÂM`, `Ộ i i`) không đưa vào pool chính thức.

### 2.2. Giá Roll, Pity & Trần tỉ lệ (`PET_CONFIG`)
- `roll_1_cost = 1500`, `roll_10_cost = 15000` (x10 chỉ để quay nhanh hơn, **không giảm 10%**).
- Pity độc lập: `pity_epic = 15`, `pity_legendary = 80`, `pity_mythic = 800`.
- **Trần cứng tỉ lệ sau mọi buff** (`Con đường Sai Lầm` + Story `Ngọn cờ quy tụ` + Unique `Acid` + `Oldest Dream`):
  - `effective_mythic_rate <= 1.0%`
  - `effective_legendary_rate <= 5.0%`
  - Phần tỉ lệ tăng thêm của Leg/Mythic/Epic được trừ vào `common` (nếu thiếu trừ tiếp vào `rare`).

### 2.3. Slot trang bị, Dòng chỉ số & Ngân sách sức mạnh (32.5% PvE)
- Người chơi được trang bị tối đa **3 Companion cùng lúc** (`equipped_slots = [inst_id_1, inst_id_2, inst_id_3]`, giảm xuống **2** nếu đang có Tiên thiên `Cặp đôi hoàn hảo`).
- **Được phép trang bị 2 hoặc 3 bản sao giống hệt nhau** (bắt buộc lưu theo từng instance, không gộp theo `pet_id`!).
- Phân bổ số dòng chỉ số cố định theo từng loài Companion:
  - **Common:** 1 dòng Farm
  - **Rare:** 2 dòng Farm hoặc 1 Farm + 1 PvE
  - **Epic:** 2 Farm + 1 PvE hoặc 1 Farm + 2 PvE
  - **Legendary:** 1 Farm + 3 PvE
  - **Mythic:** 1 Farm + 4 PvE (hoặc 4 PvE + Unique Skill) — các dòng và chỉ số gốc của mỗi loài là **cố định** trong `game_data/companions.json`.
- **Nhóm chỉ số Farm:** `% thưởng /work`, `% giảm CD /work`, `% EXP Companion`, `% Tu Vi`, `% Linh Trần`, `% Huyền Thiết`, `% Linh Văn Thạch`.
- **Nhóm chỉ số PvE (tuân thủ ngân sách 32.5% tổng lực chiến):**
  - Ưu tiên các chỉ số không dễ đụng `STAT_CAPS`: `hp`, `hp_pct`, `atk`, `atk_pct`, `def`, `def_pct`, `spd`, `cdmg`, `boss_dmg`, `skill_dmg_pct`.
  - Hạn chế/đặt giá trị nhỏ cho các stat có trần cứng (`crit ≤ 75%`, `pen ≤ 40%`, `dr ≤ 30%`, `ls ≤ 20%`).
  - **Bất biến cân bằng:** Tổng đóng góp chỉ số PvE của **3 Companion Mythic Lv 100** (đã tính Lv + Story + Tiên thiên) phải nằm xung quanh **32.5% tổng lực chiến nhân vật endgame** (so với 50% từ 7 Pháp Bảo + 17.5% từ Base Stats).
  - **Công thức gộp buff chỉ số Companion (Additive, KHÔNG nhân chồng):**
    ```text
    effective_stat = base_stat * (1 + level_bonus + story_muon_thu_pct + destiny_pet_pct)
    ```
    Trong đó `level_bonus = (level - 1) * 0.01 + ascension_stage * 0.0025` (mỗi cấp `+1%`, mỗi mốc đột phá 20/40/60/80 cộng `+0.25%` để Lv 1 = đúng `1.00x` và Lv 100 = đúng `2.00x`).

### 2.4. Level (1 → 100), Đột phá (mỗi 20 cấp) & EXP
- **Max level:** `100` (giữ tổng EXP từ 1→100 tương đương bản 1→50: tổng khoảng `25,000 EXP`, đường cong mượt `exp_to_next(lv) = round(40 + 4.2 * lv)` ⇒ tổng Lv 1→100 ≈ `25,000 EXP`).
- **Nguồn nhận EXP** (chia cho tất cả Companion đang trang bị):
  - Trò chuyện (chat activity có cooldown 60s): `+3 EXP`
  - `/work`: `+8 EXP`, `/daily`: `+15 EXP`
  - Đánh Tháp PvE (Săn yêu `+5`, Khiêu chiến `+15`), Đánh Vực (`+15`), Đánh Hung Thú (`+20`).
  - Tất cả nhân với hệ số Path `The Door` + dòng `% EXP Companion`.
- **Đột phá giới hạn cấp (Ascension Cap) mỗi 20 cấp:**
  - Mốc khóa: **Lv 20 → 40 → 60 → 80 → 100** (khi đạt cấp trần, EXP dư vẫn giữ lại nhưng không lên cấp tiếp cho tới khi đột phá).
  - Nguyên liệu đột phá:
    - **Mốc 20:** `Tinh Hoa Linh Thú` (scale theo tier: Common 15 / Rare 25 / Epic 40 / Leg 70 / Mythic 120).
    - **Mốc 40:** `Tinh Hoa Linh Thú` (x2 mốc 20).
    - **Mốc 60:** `Tinh Hoa Linh Thú` (x3 mốc 20) + **`Hạt Giống Ký Ức`** (1–3 hạt tùy tier).
    - **Mốc 80:** `Tinh Hoa Linh Thú` (x5 mốc 20) + **`Hạt Giống Ký Ức`** (2–5 hạt tùy tier).
- **Item tăng EXP Companion:**
  - *Thức Ăn Linh Thú (Nhỏ)* (`+100 EXP`): Shop thường **`400 mmb`** (max **5/ngày**); Shop Cống Hiến **`10 CH`** (max **10/tuần**).
  - *Linh Quả Tụ Hồn (Lớn)* (`+500 EXP`): Shop thường **`1,800 mmb`** (max **2/ngày**); Shop Cống Hiến **`40 CH`** (max **5/tuần**).

### 2.5. Tách Companion, Tinh Hoa Linh Thú & Xóa bỏ hoàn toàn hệ thống Pet cũ
- **Tách (Dismantle) Companion không dùng** (không cho tách Companion đang trang bị hoặc đang khóa):
  - Nhận **Tinh Hoa Linh Thú**: Common `5`, Rare `12`, Epic `30`, Legendary `100`, Mythic `350`.
  - Hoàn trả 50% Tinh Hoa đã dùng đột phá (nếu có).
- **Công dụng của Tinh Hoa Linh Thú:**
  1. Đột phá Companion (mốc Lv 20, 40, 60, 80).
  2. Đổi item EXP / vé roll đảm bảo Epic+ (tùy chọn trong Shop Tinh Hoa, vd `500 Tinh Hoa = 1 Vé Epic+`).
  3. **Thay thế `mmb` khi nâng cấp Bồi dưỡng Linh Thể (Base Stats PvE)** theo tỷ giá cố định: **`1 Tinh Hoa = 100 mmb`** (chỉ quy đổi trực tiếp lúc bấm nâng cấp Linh Thể, không đổi ngược thành tiền mặt).
- **Schema mới & Dọn sạch 20 Pet cũ (KHÔNG giữ legacy, KHÔNG migrate pet cũ):**
  - Bảng mới `user_companion_instances`:
    ```sql
    CREATE TABLE IF NOT EXISTS user_companion_instances (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        pet_id TEXT NOT NULL,
        tier TEXT NOT NULL,
        level INTEGER NOT NULL DEFAULT 1,
        exp INTEGER NOT NULL DEFAULT 0,
        ascension_stage INTEGER NOT NULL DEFAULT 0, -- 0..4 (cap 20,40,60,80,100)
        locked INTEGER NOT NULL DEFAULT 0,
        obtained_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    );
    ```
  - Bảng mới `user_companion_codex (guild_id, user_id, pet_id, first_obtained_at, PRIMARY KEY (guild_id, user_id, pet_id))`: lưu lịch sử các loài đã từng sở hữu để tính Story `Muôn thú hiệu triệu` (tách pet không làm mất tiến độ codex!).
  - Cột mới trên `user_pet_profile`: `equipped_slots_json TEXT NOT NULL DEFAULT '[]'` (tối đa 3 `instance_id`), `memory_seeds INTEGER NOT NULL DEFAULT 0` (hoặc lưu chung trong kho tài nguyên PvE `pve_characters` — khuyến nghị lưu ở `pve_characters.hat_giong_ky_uc` để giao dịch ACID cùng Hung Thú).
  - **Xóa sạch hoàn toàn hệ thống Pet cũ (bắt buộc):**
    - **Code:** Xóa bỏ toàn bộ định nghĩa 20 pet cũ, 4 archetype cũ (`work`/`protector`/`guard`/`mystic`), cơ chế nâng sao `1★→5★` trong `utils/story_pet_data.py` và mọi hook cũ liên quan trong `utils/economy_mixins/pets.py`, `cogs/Economy/pet.py`, `cogs/Economy/economy.py`, `utils/economy_mixins/cultivation.py`, `utils/economy_mixins/pathway.py`. Chỉ triển khai duy nhất hệ thống Companion mới 65 loài.
    - **Database — xóa một lần cho tất cả người chơi ở mọi server.** Bỏ lệnh tạo bảng `user_pets` khi khởi động. Trong cùng một transaction `BEGIN IMMEDIATE`, kiểm tra dấu phiên bản `companion_v2`. Nếu chưa áp dụng, xóa bảng `user_pets` và tạo lại `user_pet_profile` theo schema mới với dữ liệu rỗng, kể cả khi bảng pet cũ đã mất. Xóa toàn bộ pet, cấp, EXP, sao, trang bị, Tinh Hoa, pity, tổng lượt quay và tiến độ pet cũ. Không quy đổi, hoàn tài nguyên hay ghi nhận loài cũ vào codex. Giữ nguyên ví, lịch sử giao dịch, Tu Vi, Path, PvE và Story.
    - Tạo bảng instance và codex rồi ghi dấu phiên bản trong cùng transaction. Khi đã có dấu, tuyệt đối không reset dữ liệu Companion mới, kể cả khi phiên bản cũ tạo lại bảng `user_pets`. Kiểm thử DB tạm với nhiều người chơi và server, rollback giữa chừng, khởi động lại hai lần và bảo toàn tiến độ mới.

---

## 3. Phần II — Đại tu Hệ thống Con Đường (Pathway)

### 3.1. Danh sách 7 Con Đường & Hiệu ứng mới (`utils/pathway_data.py`)
Thay placeholder `work_bonus_pct` dùng chung bằng hiệu ứng chuyên biệt theo từng Con Đường:

| ID | Tên Con Đường | Hiệu ứng chính | DS9 → DS0 |
|---|---|---|---|
| `fool` | Con Đường Kẻ Khờ (The Fool) | `% tăng Tu Vi nhận được` | `10, 16, 24, 30, 40, 50, 60, 70, 80, 100%` |
| `door` | Con Đường Cánh Cửa (The Door) | `% tăng EXP Companion` | `10, 16, 24, 30, 40, 50, 60, 70, 80, 100%` |
| `error` | Con Đường Sai Lầm (Error) | `% nhân rate Epic/Leg/Mythic khi roll Companion` *(trần cứng Leg ≤ 5%, Mythic ≤ 1%)* | `10, 16, 24, 32, 42, 52, 64, 76, 88, 100%` *(x2 tại DS0)* |
| `sun` | Con Đường Thái Dương (Sun) | `% tăng thưởng /work` | `10, 20, 30, 50, 75, 100, 125, 150, 175, 200%` |
| `com_chuot` | Con Đường Thừa Kế Cơm Chuột | `% tăng tốc độ hồi Linh Lực PvE` *(chia `regen_sec` cho `1 + bonus`)* | `10, 16, 24, 30, 40, 50, 60, 70, 80, 100%` |
| `chung_mat` | Con Đường Chung Mạt | `% cơ hội hoàn toàn bộ CD `/work`, `/rob`, `/id steal` HOẶC hoàn 100% Linh Lực tiêu hao PvE` | `5, 6, 8, 9, 11, 13, 15, 18, 21, 25%` |
| `oldest_dream` | Con Đường ■■ (Oldest Dream) | `% cường hóa tương đối các chỉ số Câu Chuyện (Story)` | `3, 5, 7, 10, 13, 16, 20, 25, 30, 35%` |

- **10 tên Danh Sách chuẩn cho `error` (Con Đường Sai Lầm):**
  `DS9 Kẻ Trộm` → `DS8 Kẻ Lừa Đảo` → `DS7 Giải Mật Học Giả` → `DS6 Hỏa Đạo Sư` → `DS5 Đạo Mộng Giả` → `DS4 Ký Sinh Giả` → `DS3 Kẻ Khai Phá Vận Mệnh` → `DS2 Ngựa Thành Troy` → `DS1 Thời Chi Trùng` → `DS0 Sai Lầm (Error)`.
- **10 tên Danh Sách cho `chung_mat`:** Hạt giống sinh mệnh → Mầm non ký ức → Cánh hoa vạn sắc → Linh thể vô tức → Hành giả vận mệnh → Tiên phong điềm báo → Khách viếng tang lễ → Lệnh sứ tuyệt diệt → Ngụy thần chi chủ → Chung mạt quân vương.
- **10 tên Danh Sách cho `oldest_dream`:** Hóa thân → Người sống sót của kịch bản → Tinh tọa → Vua của thế giới không ngai → Thảm họa → Chòm sao thần thoại → Vua Dokkaebi → Kẻ hành hương ngày tận thế → Mưu lược gia thần bí → Oldest Dream.
- **Quy tắc áp dụng `Oldest Dream` (`% tương đối`):**
  - Áp dụng cho các hiệu ứng dạng `%` (`Cách Mạng Công Nghiệp`, `Tài lộc quá lớn`, `Muôn thú hiệu triệu`, `Hướng về những ngôi sao...`, `Diệt thế chấn động`, các Story Casino %), hiệu ứng giảm giá `Lời thề không phai` (`150 → 202`, `500 → 675`), và phần **bonus tăng thêm** của các hiệu ứng nhân (`x2` tỉ lệ rơi = `+100%` bonus → tại DS0 `+35%` trở thành `+135%` = **`x2.35`**; `Ngọn cờ quy tụ` `x1.5` = `+50%` → `+67.5%` = `x1.675`, vẫn tôn trọng trần cứng `Leg ≤ 5%`, `Mythic ≤ 1%`).
  - **KHÔNG áp dụng** cho `+1 cấp ảo trang bị` (`Thượng nhân chiến tranh`) và `Chân vương của vạn lối`.
- **Migration 2 Path cũ bị thay thế (`phong_phap`, `thong_tri_vn`):**
  - Ánh xạ tự động khi migrate DB: `phong_phap` → `chung_mat` (hoặc cấp chọn đổi miễn phí 1 lần), `thong_tri_vn` → `oldest_dream`, bảo toàn nguyên `sequence_num`, `digestion`, `materials`. Cập nhật lại `JOBS[*].affinity_pathway_id` trong `utils/pathway_data.py` khớp đủ 7 ID mới.

### 3.2. Tỉ lệ rơi & Pity mới (`PATHWAY_CONFIG` trong `config.py`)
**1A · Giữ tốc độ hiện tại và Story ×2 cho các Path sau.** Mốc 45–60 ngày cho mỗi Path không còn là tiêu chí nghiệm thu. Mô phỏng từ DS9, chờ đủ 100% tiêu hóa trước mỗi lần đột phá, cho trung vị 705 lượt `/work` ở Path đầu và 398 lượt khi đã có Story ×2. Đây là số tham khảo, chưa tính thời gian tìm Ma Dược.
- `lotm_drop_chance = 0.036` + `special_drop_chance = 0.024` (tổng **6.0%** cho Phàm nhân; `+0.005` affinity).
- `beyonder_lotm_drop_chance = 0.015` + `beyonder_special_drop_chance = 0.010` (tổng **2.5%** khi đã có Path; `+0.003` affinity).
- `potion_pity_works = 100`.
- `digestion_chance = 0.08` (**8%** mỗi `/work`, giữ `digestion_gain_min = 20`, `digestion_gain_max = 30`).
- `material_drop_chance = 0.035` (**3.5%** mỗi `/work`), **`material_pity_works = 38`** (nằm trong khung chốt `35–40`).

### 3.3. Lưu trữ cấp Danh Sách riêng từng Path, Đổi Path & Passive DS7
- **Bảng mới `user_pathway_progress`:**
  ```sql
  CREATE TABLE IF NOT EXISTS user_pathway_progress (
      guild_id TEXT NOT NULL,
      user_id TEXT NOT NULL,
      pathway_id TEXT NOT NULL,
      sequence_num INTEGER NOT NULL DEFAULT 9,
      digestion INTEGER NOT NULL DEFAULT 0,
      materials INTEGER NOT NULL DEFAULT 0,
      reached_ds4 INTEGER NOT NULL DEFAULT 0,
      reached_ds0 INTEGER NOT NULL DEFAULT 0,
      updated_at INTEGER NOT NULL,
      PRIMARY KEY (guild_id, user_id, pathway_id)
  );
  ```
- **Lưu tiến độ khi chuyển Path:**
  - Chuyển sang Path **chưa từng mở khóa**: bắt đầu ở `DS9`, cần có Ma Dược của Path đó trong kho + tiêu hao `Thuốc Chuyển Đổi Con Đường` giá **`15,000 mmb`**.
  - Chuyển quay lại Path **đã từng mở khóa** (có bản ghi trong `user_pathway_progress`): giữ nguyên `sequence_num`, `digestion`, `materials` cũ; chỉ tốn phí **`3,000 mmb`** (hoặc vật phẩm/nút chuyển nhanh trực tiếp trong `/pathway`; miễn phí 100% nếu đã mở Story `Chân vương của vạn lối`).
- **Thưởng đạt Danh Sách 4 (`reached_ds4 = 1`):**
  - Vĩnh viễn nhận hiệu ứng **DS7** của Path tương ứng kể cả khi đang dùng Path khác.
  - **Quy tắc chống cộng dồn:** Với Path `p` bất kỳ, cấp hiệu ứng đang áp dụng = **`min(active_seq_if_equipped, 7_if_reached_ds4, 3_if_has_chan_vuong)`** (số danh sách càng nhỏ càng mạnh; tuyệt đối **không** cộng DS7 + DS0 của cùng một Path, và khi mở `Chân vương của vạn lối`, DS3 **thay thế** DS7).

---

## 4. Phần III — Hệ thống PvE & Ngân sách lực chiến

### 4.1. Khung 3 thành phần sức mạnh (`pve/stats.py`)
Tái cấu trúc `aggregate_character_stats(...)` với tỷ trọng thiết kế mục tiêu ở endgame:
1. **Thành phần 1 — Chỉ số cơ bản (Base Stats — ~17.5%):**
   Gồm 3 nguồn đều có **hard cap độc lập** để giữ đúng trần ~17.5%:
   - **Cấp nhân vật / Tu Vi (Lv 1 → 50, ~10%):** Giữ nguyên `max_level = 50` ở Patch 1.0 + thêm **Tiểu cảnh giới** (Sơ / Trung / Hậu kỳ trong mỗi Đại cảnh giới, đột phá cần item rơi từ PvE — lưu cột `sub_realm` 0..2 trên `user_cultivation`).
   - **Tu luyện từ nhiệm vụ ngày (~3.5%):** Hoàn thành `/pve nhiemvu` (daily quests) thưởng điểm Tu Luyện tích lũy tăng nhẹ HP/ATK/DEF gốc (đường cong bão hòa, có hard cap).
   - **Bồi dưỡng Linh Thể (~4%, 7A)** — Mỗi chỉ số HP, ATK, DEF, SPD khởi đầu ở cấp 0, tối đa 50. Chi phí theo **cấp đích** `L = 1..50`, dùng `max(1, round(0.5 * L ** 2.5))` mmb. Hiệu quả biên giảm dần. Tổng chi phí theo cách làm tròn của Python là 522.904 mmb cho bốn chỉ số, khoảng 53 ngày với ngân sách 10.000 mmb/ngày, phù hợp mục tiêu 50–60 ngày. Có thể trả bằng Tinh Hoa theo §2.5.
   - Bảng mới `pve_spirit_body (guild_id, user_id, hp_lv, atk_lv, def_lv, spd_lv, daily_train_pts, updated_at)`.
2. **Thành phần 2 — 7 ô Pháp Bảo (~50%):**
   - Bổ sung thêm các Pháp Bảo & Bộ Set mới ở phẩm **Tím, Cam, Đỏ** (`game_data/pve/items_base.json`, `sets.json`, `uniques.json`) đặc biệt là Set Đỏ.
3. **Thành phần 3 — 3 ô Companion (~32.5%):**
   - Truyền danh sách Companion đang trang bị + modifier Story/Tiên Thiên vào `aggregate_character_stats(...)` và đưa Unique Skill (`indescribable_distance`, `final_dragon_apocalypse`, `divine_skull_indulgence`, `perpetual_matrix`) vào `pve/combat/`.

### 4.2. Hung Thú, Khiêu Chiến, Vực & Tinh chỉnh PvE
- **6B · Giới hạn Hung Thú** — Mỗi server mỗi ngày VN có tối đa **1 lần tự nhiên theo lịch** và **1 lần do người chơi kích hoạt**. Hai suất độc lập, không đổi cho nhau. Chỉ một Hung Thú được sống tại một thời điểm. Kiểm tra ngày, nguồn, boss còn sống và tạo boss trong cùng giao dịch. Hạ boss không trả lại suất.
- **Tỉ lệ kích hoạt từ người chơi** — Cả ba hoạt động dùng chung một suất. Chỉ xét khi còn suất và không có boss đang sống.
  - Săn yêu (5 LL): **`0.5%`** (giữ nguyên).
  - Khiêu chiến (20 LL): **`2.0%`**.
  - Đánh Vực (15 LL): **`1.5%`**.
- **Phần thưởng Hung Thú & Shop Cống Hiến (`game_data/pve/raids.json`, `economy.json`):**
  - **5A** — Đặt `min_participants_for_thien_dao = 4`. Lọc người có sát thương dương và đủ điều kiện nhận thưởng trước khi xếp hạng, tính top và đếm số người. Nếu chỉ 3 người hợp lệ thì dùng thưởng thay thế dù có thêm người không đủ điều kiện.
  - Rơi vật phẩm mới **`Hạt Giống Ký Ức`** ở **mọi mốc tham gia Hung Thú** (Top 1: 3–4 hạt, Top 2–3: 2–3 hạt, Top 50%: 1–2 hạt, phần còn lại: 1 hạt — đảm bảo người nhỏ vẫn đột phá được Companion Lv 60+).
  - Bổ sung vào `cong_hien_shop`: `Thức Ăn Linh Thú Nhỏ` (10 CH, 10/tuần), `Linh Quả Tụ Hồn Lớn` (40 CH, 5/tuần), `Hạt Giống Ký Ức` (60 CH, 2/tuần), `Linh Văn Thạch`.
- **Kinh tế & Hồi Linh Lực PvE:**
  - **Giữ nguyên tốc độ hồi Linh Lực 6 tiếng** (`stamina_max = 120`, `stamina_regen_sec = 180`).
  - **4B · Tiền Săn yêu** — Chỉ đếm **trận thắng** của từng người chơi trong từng server, chung cho mọi tầng. Đếm lại từ đầu lúc 00:00 VN. Mỗi trận thắng nhận tỷ lệ tiền theo số thứ tự của chính trận đó trong ngày. Trận thua không tăng bộ đếm. Giữ nguyên EXP và vật phẩm. Thử bảng này trước, không giảm thêm hệ số tiền toàn cục trong cùng đợt.

    | Trận thắng thứ | Tỷ lệ tiền nhận |
    |---|---:|
    | 1–96 | 100% |
    | 97–144 | 75% |
    | 145–192 | 50% |
    | Từ 193 | 25% |

    Tính từng trận trước khi cộng tiền cho cả lệnh. Sau 95 trận thắng, nếu săn thêm 5 trận đều thắng thì trận 96 hưởng 100%, bốn trận tiếp theo hưởng 75%. Tách lệnh và chạy gộp phải cho cùng tổng tiền với cùng chuỗi kết quả trong ngày. Cập nhật bộ đếm và ví trong cùng giao dịch. Kiểm thử cả ba ranh giới, trận thua xen kẽ, đổi ngày và hai lệnh đồng thời.
  - **2A · Boss tầng 50** — Áp dụng **11.250 HP** theo [quyết định trong #mechanics](https://discord.com/channels/872692134845759508/1582833691426820176/1588602506663956733). Mục tiêu khoảng **75% thắng** với đội hình phổ thông vừa tới tầng 50. Mô phỏng 300 trận × 12 build cho tỷ lệ thắng 73,1% (trước đây 99,1%), trung bình 20,52 lượt mỗi trận thắng. Các build đạt 53,0–89,7%. Xem [đội hình và kết quả từng build](TOIR_FLOOR50.md). Khi có dữ liệu người chơi vừa tới tầng 50, đối chiếu theo từng build. Dành thử thách cho đội hình tối đa ở Tâm Ma Vực sâu.
- **Ải farm tài nguyên (Linh Trần, Huyền Thiết, Linh Văn Thạch):**
  - Mở rộng trực tiếp từ module `pve/coop.py` + `game_data/pve/coop.json`: phân bậc độ khó theo cấp nhân vật (Diff I: Lv 1+, Diff II: Lv 15+, Diff III: Lv 25+, Diff IV: Lv 35+, Diff V: Lv 45+) và cho phép mời bạn bè vào hỗ trợ farm.
- **Item buff PvE trong cửa hàng (`DEFAULT_SHOP_CATALOG`):**
  - Giá cố định **`1,000 mmb`**, chỉ được kích hoạt **tối đa 1 loại buff/trận**, áp dụng cho **mọi chế độ PvE NGOẠI TRỪ Tâm Ma Vực** (ở Hung Thú tính theo **1 vé đánh**):
    - `pve_buff_spd`: `+10%` Tốc (SPD)
    - `pve_buff_atk`: `+10%` Công (ATK)
    - `pve_buff_def`: `+10%` Thủ (DEF)
    - `pve_buff_shield`: `+20%` hiệu quả Khiên
- **Dọn dẹp lệnh Slash (`cogs/PvE/`):**
  - Gỡ các subcommand cường hóa/mặc/tháo trùng lặp đã tích hợp vào UI kho đồ mới.
  - Bổ sung lệnh bảng xếp hạng Chiến Lực (`/pve top` tab Chiến Lực hoặc subcommand `/pve ranking`).

---

## 5. Phần IV — Tiên Thiên, Nghịch Thiên, Kỳ Ngộ & Câu Chuyện

### 5.1. Công thức `/work` chuẩn 3 bậc (`cogs/Economy/economy.py`)
```text
Work_chinh = Work_base
     * (1 + Buff_Tiên_Thiên + Buff_Nghịch_Thiên + Buff_Path + Buff_Companion)  -- Bậc 1 (Additive)
     * (1 + Buff_Story_CMCN)                                                   -- Bậc 2 (Story)
     * (1 + Buff_Story_Diet_The_Chan_Dong)                                     -- Bậc 3 (Tier ???)
Work = Work_chinh + Flat_Gia_Tri_Thang_Du * (1 + Buff_Story_CMCN)
```
- **Lưu ý quan trọng về Hard Cap (`utils/destiny_data.py:L844`):**
  Hiện tại `compute_modifiers()` đang kẹp cứng `work_reward_pct <= 45%`. Khi thêm `Công dân mẫu mực` (`+25%`) và `Chậm mà chắc` (`+110%` + chuyển đổi CDR), **bắt buộc tách phần cộng từ 2 lõi đặc biệt này ra khỏi cap 45%** (chỉ áp dụng cap 45% cho nhóm Tiên Thiên thường, sau đó cộng thêm bonus của `Công dân mẫu mực` và `Chậm mà chắc`) để có thể chạm ngưỡng `1,700 mmb` của Story `Diệt thế chấn động`.

### 5.2. Danh sách Tiên Thiên / Nghịch Thiên mới (phân bậc Lục → Đỏ, không đụng Casino, buff PvE không áp dụng cho Vực)

| Tên lõi | Loại / Bậc gợi ý | Hiệu ứng chính xác đã chốt |
|---|---|---|
| **Chỉ một con đường** | Nghịch Thiên (Cam/Đỏ) | Giảm `20%` CD `/rob` & `/id steal`; tăng **khung % cướp từ ví target** (`15–35%` → `25–45%` cho `/rob`, `+3%` tỷ lệ cầm cố `/id steal` — **zero-sum, không in tiền**); giá trị `/work` bị giảm **`-99%`**. |
| **Công dân mẫu mực** | Tiên Thiên (Tím/Cam) | Tăng **`+25%` thưởng `/work`** (tách khỏi cap 45%); khóa hoàn toàn quyền dùng `/rob` và `/id steal`. |
| **Kỳ quan thứ 8** | Nghịch Thiên (Cam/Đỏ) | Tiền gửi ngân hàng sinh lãi **`2%`** (tối đa **`5,000 mmb`/lần**), **chỉ kết toán & trả lãi khi người chơi chạy `/daily`** (mỗi ngày 1 lần, không cộng dồn nhiều ngày AFK). Deposit mới reset bộ đếm 24h; tiền gửi vượt trần hoàn về ví. |
| **Ngai vàng trời cao** | Nghịch Thiên (Cam) | Giảm **30%** tiền bị cướp khi bị `/rob`. Khi bị `/id steal`, giảm **30% cả tiền bên trộm nhận và khoản chủ CCCD phải thanh toán**. Tổng giảm phòng thủ tối đa **70%**. Tăng **30%** tiền phản kích khi `/rob` thất bại, trừ trực tiếp từ ví kẻ cướp. |
| **Chậm mà chắc** | Nghịch Thiên (Tím/Cam) | Chuyển đổi mỗi `1%` giảm CD `/work` thành `+1.2%` thưởng `/work`; tăng `+100%` CD `/work` và tăng **`+110%` thưởng `/work`** (tách khỏi cap 45%, được tính vào điều kiện Story `Diệt thế chấn động`). |
| **Chung tay góp sức** | Tiên Thiên (Tím) | Trang bị 3 Companion có **tier khác nhau** tăng tổng chỉ số Companion thêm **`+25%`** (additive). |
| **Cặp đôi hoàn hảo** | Nghịch Thiên (Cam) | Giới hạn chỉ được trang bị **2 Companion**; tăng **`+30%`** chỉ số Companion, tăng thành **`+50%`** nếu 2 Companion giống hệt loài nhau (additive). |
| **Chiến hữu tốt nhất** | Nghịch Thiên (Đỏ) | Trang bị **3 Companion giống hệt loài nhau** tăng tổng chỉ số của chúng thêm **`+25%`** (additive). |
| **Vũ công thiết hài** | Nghịch Thiên (Cam) | **Chỉ áp dụng cho `/work`** (không áp dụng `/rob`, `/id steal`): mỗi lần `/work` nhận `+1%` giảm CD stackable, reset lúc `00:00` VN; **sàn CD tối thiểu `10 phút` (`600s`)** (khuyến nghị thêm trần stack riêng `35%`). |
| **Xác nhập ma** | Tiên Thiên (Lam/Tím) | Tăng **`+5%` xác suất tương đối** (hoặc `+0.5%` tuyệt đối tùy cân bằng, ghi rõ trong config) rơi Đặc Tính đột phá Path. |
| **Quá tải động cơ** | Tiên Thiên (Tím) | Giảm **`30%` CD `/work`**, tuy nhiên mỗi lần `/work` có **`20%` xác suất làm CD lượt kế tiếp bị `×2`** (thay vì 3 tiếng). |
| **Giá trị thặng dư** | Tiên Thiên (Cam) | Mỗi lần `/work` nhận thêm tiền flat = `0.5%` tổng tiền mặt (ví), **cap `200 mmb`**, chỉ nhân bởi hệ số Story bậc 2 (được tính vào mốc `1,700 mmb` của `Diệt thế chấn động`). |
| **Nhắm mắt chọn bừa** | Tiên Thiên (Lục/Lam) | Bỏ qua bước đoán biệt danh khi `/id steal`: tự động **`55%` đoán đúng / `45%` đoán sai**, đồng thời tăng **`+5%` tỷ lệ tiền cầm cố CCCD** (trên lượng `pawn_pct`). |

**Quy tắc zero-sum của Ngai vàng trời cao khi bị `/id steal`** — Tính số tiền cầm cố gốc sau các buff của bên trộm, rồi áp dụng tổng giảm phòng thủ đúng một lần và làm tròn một lần. Dùng chung kết quả cho tiền cấp cho bên trộm trước khấu trừ nợ riêng và tổng nghĩa vụ thanh toán của chủ CCCD. Không nhân thêm hệ số chuộc 120% cho trường hợp này. Ví dụ khoản gốc 13.000 mmb với giảm 30% cho kết quả 9.100 mmb mỗi bên. Khi tất toán, tổng tiền thu bằng tổng tiền đã cấp. Lưu số tiền ngay khi tạo khoản nợ, không tính lại khi đổi lõi, trả từng phần hay chuộc. Không sửa các khoản nợ đã tồn tại hoặc khoản vay P2P.

- Bổ sung thêm các Tiên Thiên / Nghịch Thiên bậc Lục–Tím đa dạng hóa pool (không đụng Casino; buff PvE chỉ có hiệu lực ngoài Tâm Ma Vực) và rework lại chỉ số các lõi cũ để cân bằng với hệ thống Path mới.

### 5.3. Kỳ Ngộ mới (`utils/destiny_data.py`, `utils/economy_mixins/cultivation.py`)
1. **Thương nhân lang thang (10A)** — Trong 2 tiếng, mỗi loại vật phẩm chỉ được giảm 50% cho **một đơn vị đầu tiên**. Mua 10 món cùng loại thì 1 món được ưu đãi, 9 món còn lại tính theo giá thông thường sau các ưu đãi khác nếu có. Ghi `purchased_item_ids` trong `user_buffs.meta_json` cùng giao dịch mua thành công. Mua thất bại không mất lượt. Khuyến nghị lấy mức giảm cao nhất cho đơn vị đầu tiên.
2. **Giới hạn dưới:** Trong **6 tiếng**, mức cược tối thiểu Casino tăng lên **`1,000 mmb`**.
3. **Có phúc cùng hưởng** *(xếp vào loại Hậu Thiên bậc Xám / Kỳ ngộ xấu để có thể xóa bằng `Tịnh Tâm Đan`)*:
   - Random chọn **2 người chơi đang active trong ngày** cùng server, gán chung nhóm chia tiền trong **6 tiếng** (áp hiệu ứng cho cả 3 người).
   - Cả 3 người nhận buff `+30%` cho `/work`. Chia đều tiền của mỗi ca cho các thành viên hiện tại, gồm cả người làm. **9B** — Chỉ xét phần người trực tiếp dùng lệnh được chia khi kiểm tra mốc Story. Ví dụ ca 2.100 mmb chia ba cho 700 mmb/người, không mở `Diệt thế chấn động`.
   - Khi 1 thành viên dùng **`Tịnh Tâm Đan`**, chỉ **tách riêng bản thân người đó** ra khỏi nhóm (nhóm còn 2 người chia đôi; nếu chỉ còn 1 người thì tự hủy hiệu ứng).

### 5.4. Câu Chuyện (Story) mới (`utils/story_data.py`, `utils/economy_mixins/stories.py`)
Bổ sung bậc **Tier 5 (`tier_unknown` / `Tier ???`)** vào `STORY_TIERS` cho các Story cực hạn ngay trong Patch 1.0. Các bảng hiệu ứng chỉ có bốn bậc phải dùng bậc hợp lệ của từng hiệu ứng. Kiểm thử người có Story bậc 5 cùng các Story bậc thấp hơn.

| Câu chuyện | Điều kiện mở khóa | Hiệu ứng đã chốt |
|---|---|---|
| **Tài lộc quá lớn** | Lịch sử: 3 Tiên Thiên bậc Cam+ cùng lúc.<br>Huyền thoại: 3 Tiên Thiên bậc Đỏ+ cùng lúc. | Buff từ Tiên Thiên tăng **`+10%`** / **`+20%`** (tương đối). |
| **Muôn thú hiệu triệu** | Sở hữu `50 / 55 / 60 / 65` loài Companion khác biệt (tính theo bảng `user_companion_codex`). | Chỉ số Companion tăng **`+5% / +15% / +25% / +40%`** (additive với Lv & Tiên Thiên). |
| **Thời không của thần** *(Huyền thoại)* | Đạt DS0 của 1 Path bất kỳ. | Tỉ lệ rơi tiêu hóa Path và Đặc Tính đột phá Path **`×2`**. |
| **Lời thề không phai** | Huyền thoại: Sở hữu 1 Mythic.<br>Thần thoại: Sở hữu đủ 5 loài Mythic. | Giảm giá quay Companion **`-150 mmb`** / **`-500 mmb`** mỗi lượt (x10 giảm tương ứng `1,500` / `5,000`). |
| **Ngọn cờ quy tụ** *(Bán thần thoại)* | Trong 1 lần quay x10 ra ≥ 2 Companion bậc Legendary+. | Tỉ lệ ra Legendary và Mythic **`×1.5`** *(vẫn tuân thủ trần cứng Leg ≤ 5%, Mythic ≤ 1%)*. |
| **Hướng về những ngôi sao và vực sâu** | Lịch sử: Vượt Tầng 50 Tháp PvE.<br>Huyền thoại: Vượt Tầng 100 Tâm Ma Vực. | Tăng **`+10%`** / **`+20%`** hiệu quả hồi máu từ mọi nguồn (gồm Đan dược, Kỹ năng, Regen và Lifesteal). |
| **Thượng nhân chiến tranh** *(Huyền thoại)* | **3B** — Tất cả ô khả dụng đều có Pháp Bảo Cam trở lên. Cần 7 món với vũ khí một tay, 6 món với vũ khí hai tay. Bỏ qua ô phụ bị khóa. | Mỗi Pháp Bảo Cam/Đỏ ở ô đang hoạt động được **`+1` cấp cường hóa ảo** (`effective_enhance = enhance + 1`, tối đa `16`, cộng thêm `+4%` main stat; **không** thay đổi bảng đập `+1..+15`). |
| **Diệt thế chấn động** *(Tier ???)* | **8B, 9B** — Người làm nhận ít nhất **1.700 mmb** trong một lần `/work`, tính cả `Giá trị thặng dư` và xét sau chia nhóm. | Tăng 30% phần thưởng chính ở bậc 3. Khoản flat chỉ hưởng bậc 2. |
| **Chân vương của vạn lối** *(Tier ???)* | Đạt DS0 của **toàn bộ 7 Path**. | Kích hoạt vĩnh viễn hiệu ứng **DS3 của toàn bộ 7 Path** (thay thế passive DS7, không cộng dồn với Path đang đeo mà lấy `max`) + **miễn phí 100%** phí đổi Path. |

### 5.5. Sau đợt reset dữ liệu — Tư cách của ■■ (11A, ngoài Patch 1.0)

Bản 1.0 vẫn mở Story theo điều kiện hiện hành. Chỉ áp dụng các quy tắc dưới đây khi triển khai đợt Story sau reset.

- **Chưa có tư cách** — Kho Story hiển thị một dòng `???` cho mỗi Story chưa hé lộ, ẩn tên, hiệu ứng và điều kiện. Nếu đạt điều kiện trước khi có tư cách, chỉ báo câu chuyện đã ngừng kể vì thiếu tư cách. Chưa cấp Story hay hiệu ứng.
- **Nhiệm vụ ẩn** — Mỗi ngày khi nhận `/daily` thành công, có 20% cơ hội nhận một nhiệm vụ PvE độ khó vừa phải, ví dụ đánh thắng Vực thấp hơn kỷ lục cá nhân một tầng hoặc thắng ba cường địch ở ba tầng khác nhau. Hoàn thành nhận thưởng thấp hơn `/pve nhiemvu` và có 40% cơ hội nhận vật phẩm **Tư cách của ■■**.
- **Đã có tư cách** — Dùng vật phẩm để hé lộ ngẫu nhiên một Story chưa từng hé lộ và chưa sở hữu. Không trùng lặp. Hiện tên, điều kiện và hiệu ứng bậc thấp nhất. Nếu có nhiều bậc thì thêm dòng “Story này vẫn có thể thăng cấp cao hơn”.
- **Xét lại mốc đã đạt** — Lưu các mốc vĩnh viễn ngay khi người chơi đạt được, kể cả khi chưa có tư cách. Khi hé lộ Story, xét lại ngay các mốc đã lưu của Story đó. Nếu đủ điều kiện thì cấp Story một lần, không yêu cầu lặp lại thành tích. Ví dụ người đã đạt DS0 trước khi có tư cách được mở `Thời không của thần` ngay khi hé lộ Story này. Nếu chưa đạt, chỉ hiển thị thông tin và chờ người chơi hoàn thành điều kiện.
- **Đã sở hữu** — Khi đủ tư cách và đạt điều kiện, cấp Story. Các bậc tiếp theo mở miễn phí khi đạt điều kiện, không cần thêm vật phẩm.
- **Cần chốt trước đợt này** — Có giới hạn nhiệm vụ ở chế độ người chơi đã mở hay không, thời hạn nhiệm vụ ẩn và cách xử lý vật phẩm khi hết Story để hé lộ.

---

## 6. Lộ trình triển khai đề xuất (cho Coding Agent)

Triển khai theo 5 PR/Phase độc lập để dễ kiểm thử và tránh xung đột:
- **Phase 1 — Casino & Economy Guardrails:** Cập nhật giá `Bảo Hiểm 24h` = 20k, trần lãi cộng dồn Casino 100k/ngày, công thức `/work` 3 bậc + tách hard cap 45% cho lõi đặc biệt.
- **Phase 2 — Path System v2:** Bảng `user_pathway_progress`, migration `phong_phap`/`thong_tri_vn`, 7 hiệu ứng Path riêng, rate/pity mới (`6%/2.5%`, `8%`, `3.5%`, pity `38`), phí đổi `15k/3k`, passive DS4→DS7.
- **Phase 3 — Companion System v2 (Fresh Cutover):** Xóa toàn bộ code & bảng dữ liệu 20 pet cũ (`user_pets`, 4 archetype cũ, nâng sao 1★→5★), triển khai sạch `game_data/companions.json` (65 loài + 5 Unique Skill), bảng `user_companion_instances` & `user_companion_codex`, 3 slot trang bị, Lv 1–100 + đột phá mỗi 20 cấp, item EXP, `Hạt Giống Ký Ức` từ Hung Thú, quy đổi `1 Tinh Hoa = 100 mmb` cho Linh Thể.
- **Phase 4 — PvE Integration & Balance:** Bảng `pve_spirit_body`, tỷ trọng `17.5 / 50 / 32.5`, Tiểu cảnh giới, item buff 1,000 mmb (trừ Vực), mở rộng ải co-op farm tài nguyên, Pháp Bảo/Set Tím-Cam-Đỏ mới, tinh chỉnh HP quái & dọn lệnh trùng UI.
- **Phase 5 — Destinies, Kỳ Ngộ & Stories:** 12+ Tiên Thiên/Nghịch Thiên mới, 3 Kỳ Ngộ (kèm nhóm chia tiền `Có phúc cùng hưởng`), 9 Story mới + `Tier ???`, unit tests đầy đủ (kèm concurrency tests cho transaction mới) và chạy Clean-Code Gate.
