# PVE IMPLEMENTATION SPEC — Trấn Yêu Tháp (nguồn sự thật duy nhất khi code)

Tài liệu thiết kế đầy đủ: `docs/pve/GDD_TranYeuThap.md` (gọi tắt **GDD**) và `docs/pve/GDD_PhuLuc_v22_TrangBi.md` (gọi tắt **V22**).
**Khi mâu thuẫn: SPEC này > V22 > GDD.** Phần GDD §3.3 (Tu Pháp cũ), phụ lục v2.1 (Công Pháp/gacha/trade) đã HỦY — không code.

---

## 0. Quyết định đã chốt
| # | Quyết định |
|---|---|
| D1 | Giữ ô **Phụ Khí** + luật **Song Thủ** (V22 §3.1) |
| D2 | Giữ **Thủ Thế** (hành động chung, không hồi chiêu) |
| D3 | **Hoán Hình** đổi sang mọi loại **cùng ô** (Chủ Khí↔Chủ Khí, Phụ Khí↔Phụ Khí). Pháp Bảo Cam/Đỏ **có tên** không Hoán Hình được |
| D4 | Biến thể Bản Mệnh Thần Thông: **chưa làm** (chỉ bản mặc định của V22 §2) |
| D5 | Không thêm Nghịch Thiên PvE vào pool Khí Vận (không sửa `destiny_data.py` pool) |
| D6 | Con Đường Phi Phàm: **chưa tích hợp** combat. Chỉ tích hợp **Kỳ Ngộ khi săn** (source `"hunt"`) |
| D7 | Phạm vi: đầy đủ — Set, Cam/Đỏ có tên, Tẩy Luyện, Kế Thừa, Hoán Hình, Luyện Chế, Hung Thú, Nhiệm Vụ, Cống Hiến, captcha |
| D8 | Thưởng SC vào **Ví** (`wallets.balance`), ghi `transactions` |
| D9 | `/shop` bán Hồi Linh Đan (dùng tối đa 1 lần/ngày qua `/use`) |
| D10 | Hung Thú: 12:00 giờ VN, sống 22h, chỉ spawn ở guild có `PVE_CONFIG.raid_channel_id` ≠ 0 |
| D11 | **Giới hạn 100 slash command của Discord**: bot đang có 76. PvE chỉ được thêm tối đa **10 lệnh top-level**: `/nhanvat` `/nv` `/phapbao` `/sanyeu` `/sy` `/khieuchien` `/kc` `/hungthu` `/ht` `/pve` (mọi thứ khác là sub-command) |

---

## 1. Kiến trúc & quy ước

```
pve/                         # LOGIC THUẦN — không import disnake, không I/O DB
  __init__.py
  data.py                    # load + validate game_data/pve/*.json, cache (functools.lru_cache)
  constants.py               # slot ids, rarity ids, caps
  progression.py             # Tu Vi -> Cấp, trần cấp theo Cảnh Giới, Linh Lực regen
  stats.py                   # tính chỉ số nhân vật từ cấp + Lưu Phái + trang bị (+ set), Chiến Lực
  items.py                   # sinh Pháp Bảo, tên, chỉ số chính, affix, set, unique; serialize dict
  loot.py                    # bảng rơi, Cơ Duyên, bảo hiểm Cam, rương, Mảnh Thiên Đạo
  forge.py                   # Cường Hóa, Kế Thừa, Tẩy Luyện, Luyện Hóa, Hoán Hình, Luyện Chế, mở kho
  combat/
    __init__.py
    model.py                 # dataclass Combatant, Effect, BattleState (to_dict/from_dict để lưu session)
    engine.py                # Battle: thanh hành động, damage, effects, actions, boss mechanics, log events
    ai.py                    # AI tự động (hunt, nút Tự động, raid)
    builders.py              # build combatant từ stats + weapon/offhand/school/set/unique; monster; boss; raid boss
  world.py                   # khu/tầng, quái theo tầng, boss theo tầng
  raid.py                    # Hung Thú: chọn boss theo thứ, cấp, HP, phase, xếp hạng thưởng
  quests.py                  # Nhiệm Vụ Tông Môn
  captcha.py                 # Tâm Ma Khảo Nghiệm (logic phát hiện + tạo câu hỏi)
game_data/pve/*.json         # DỮ LIỆU GAME (commit git; KHÔNG để trong data/ vì bị gitignore)
utils/pve_db.py              # Repository SQLite — dùng chung EconomyDB (cùng file, cùng lock, cùng transaction)
cogs/PvE/                    # disnake cogs (main.py tự load rglob)
  common.py                  # helper UI/embed/emoji phẩm, kiểm tra feature/channel, lock theo user, captcha gate
  character.py               # /nhanvat /nv
  phapbao.py                 # /phapbao ...
  hunt.py                    # /sanyeu /sy
  boss.py                    # /khieuchien /kc + BossBattleView (khôi phục session sau restart)
  raid.py                    # /hungthu /ht + tasks.loop spawn/chốt
  misc.py                    # /pve thap|top|nhiemvu|conghien|luyenche|caidat|admin ...
tests/test_pve_*.py          # unittest (CI chạy `python -m unittest discover -s tests`)
```

**Quy ước bắt buộc (theo CONTEXT.md):**
- Mọi truy vấn DB từ cog: `await asyncio.to_thread(...)`. Không block event loop.
- UI dùng `utils/ui.py` (`make_embed`, `success_embed`, `warning_embed`, `info_embed`, `send_error`, `Theme`, `disable_all_buttons`, `chunk_items`). Hạn chế emoji (chỉ emoji phẩm màu, huy hiệu Cảnh Giới).
- `interaction_check` chỉ cho chủ bảng bấm (theo mẫu `InnateInitView`).
- Kiểm tra `config.is_feature_enabled("economy")` và `config.is_feature_enabled("pve_tower")`, và `config.check_economy_channel_access(channel)` + `PVE_CONFIG.allowed_channel_ids` (rỗng = cho phép mọi kênh economy).
- Log sự kiện lớn bằng `utils.audit_logger.emit_log(bot, guild_id=..., category="economy", action="pve_*", ...)`.
- Comment tiếng Việt ở logic phức tạp. Type hints. Không thêm dependency mới (chỉ stdlib + disnake).
- RNG: `random.Random(seed)` truyền vào hàm logic (test được, phát lại được). Không dùng `random` global trong `pve/`.
- Múi giờ: `VN_TZ = timezone(timedelta(hours=7))` (đã có trong `utils/economy_db.py`).
- Format tiền: `fmt_coins()` từ `utils/economy_db.py`.

---

## 2. Config (`config.py`)
- `FEATURE_FLAGS["pve_tower"] = True` + rule validate `"FEATURE_FLAGS.pve_tower": {"type": "bool"}`.
- `CULTIVATION_CONFIG["hunt_event_chance"] = 1.0` + rule `{"type": "float", "min": 0.0, "max": 25.0}`; `cultivation.py::maybe_trigger_ky_ngo` map `"hunt": "hunt_event_chance"`.
- `PVE_CONFIG` mới (+ rule validate cho từng key):
```python
"PVE_CONFIG": {
    "coin_multiplier": 1.0,        # float 0.1–5.0
    "exp_multiplier": 1.0,         # float 0.1–5.0 (nhân thêm trên Tu Vi PvE, trước exp_pct)
    "stamina_max": 120,            # int 20–1000
    "stamina_regen_sec": 360,      # int 30–3600
    "hunt_cost": 5,                # int 1–100
    "boss_cost": 20,               # int 1–200
    "raid_channel_id": 0,          # id
    "raid_spawn_hour": 12,         # int 0–23 (giờ VN)
    "raid_duration_hours": 22,     # int 1–23
    "raid_tickets": 3,             # int 1–10
    "raid_min_account_age_days": 14,  # int 0–365
    "captcha_actions_per_hour": 60,   # int 10–1000
    "captcha_random_one_in": 150,     # int 0–10000 (0 = tắt)
    "allowed_channel_ids": [],        # id_list
}
```

---

## 3. Nhân vật
- **Cấp từ Tu Vi** (`user_cultivation.exp`): `exp_to_next(L) = 10L² + 80L`. Cấp = min(cấp tính từ tổng Tu Vi, trần theo `realm_idx`): `REALM_LEVEL_CAP = [7, 11, 17, 23, 30, 38, 47, 50]`. Cấp tối đa 50.
- **Chỉ số gốc:** SL `100 + 20(L−1)`, Công `10 + 2(L−1)`, Thủ `5 + (L−1)`, Tốc 100, Bạo Kích 5, Bạo Thương 150.
- **Lưu Phái** (V22 §2): `kiem_tu, vo_phu, phu_luc, nho_gia, binh_gia, mac_gia`. Chỉ số cộng:
  kiem_tu `crit +5, cdmg +10` · vo_phu `hp_pct +8` · phu_luc `atk_pct +6` · nho_gia — · binh_gia `def_pct +8, hp_pct +6` · mac_gia —.
  Chọn lần đầu ở `/nhanvat` (Select). Đổi bằng `/use pve_chuyen_tu_dan`.
- **Gộp chỉ số:** cộng phẳng (gốc + chỉ số chính trang bị + affix phẳng như Tốc) → nhân `(1 + tổng %)` cho Công/SL/Thủ (affix %, set, Lưu Phái). Binh khí: Song Thủ ×1.12 Công chính, sở trường (họ binh khí == Lưu Phái) ×1.08 Công chính.
- **Trần:** crit 75, pen 40, ls 20, dr 30, ten 60, regen 5, mf 50.
- **Chiến Lực** = `ATK × (1 + CRIT/100 × (CDMG/100 − 1)) × 2 + HP × 0.2 + DEF × 1.5 + (SPD − 100) × 5` (round).
- **Linh Lực:** tối đa `stamina_max`, hồi 1 điểm / `stamina_regen_sec`; tính lười từ `stamina` + `stamina_ts`.

---

## 4. Pháp Bảo

### 4.1 Ô & chỉ số chính (L = iLv)
| slot id | Tên | Chỉ số chính |
|---|---|---|
| `weapon` | Chủ Khí | atk `(5 + 1.5L) × type.mult` |
| `offhand` | Phụ Khí | def `2 + 0.6L` |
| `helmet` | Đạo Quan | hp `20 + 6L` |
| `armor` | Đạo Bào | def `3 + 1.2L`, hp `10 + 3L` |
| `boots` | Vân Hài | spd `4 + 0.2L`, def `1 + 0.4L` |
| `ring` | Giới Chỉ | atk `2 + 0.5L`, crit `2 + 0.06L` |
| `necklace` | Ngọc Bội | hp `15 + 4L`, cdmg `5 + 0.3L` |

Giá trị thực = `base × rarity.mult × (0.9 + 0.2 × quality) × (1 + 0.04 × enhance)`.

### 4.2 Phẩm
| id | Tên | emoji | mult | affix | max enh | dust |
|---|---|---|---|---|---|---|
| `pham` | Phàm | ⬜ | 1.00 | 0 | 5 | 1 |
| `luc` | Lục | 🟩 | 1.15 | 1 | 7 | 3 |
| `lam` | Lam | 🟦 | 1.30 | 2 | 10 | 8 |
| `tim` | Tím | 🟪 | 1.50 | 3 | 12 | 20 |
| `cam` | Cam | 🟧 | 1.75 | 4 (có tên: 3 + Dòng Truyền Thuyết) | 15 | 60 |
| `do` | Đỏ | 🟥 | 2.00 | 4 + Thiên Ấn | 15 | 200 |

Quality ∈ [0,1) uniform, hiển thị %.

### 4.3 Affix
Theo **GDD §4.3** (14 dòng, khoảng giá trị theo phẩm, trọng số 10/6/3, không trùng loại, hậu tố tên). Id đề xuất:
`atk_pct, hp_pct, def_pct, spd, crit, cdmg, pen, ls, boss_dmg, dr, ten, regen, mf, reward_pct`.
Pool theo ô: như GDD §4.3; đổi tên ô: Binh Khí→`weapon`, Quan→`helmet`, Bào→`armor`, Hài→`boots`, Giới Chỉ→`ring`, Bội→`necklace`. **Thêm `offhand`:** `def_pct, hp_pct, dr, ten, regen`.
`reward_pct` chỉ nhân thưởng SC & Tu Vi **của PvE**.

### 4.4 Loại binh khí
**16 Chủ Khí** và **8 Phụ Khí** đúng bảng **V22 §3.2 / §3.3** (hệ số, đặc tính, Binh Khí Kỹ, hồi chiêu, họ, cờ Song Thủ). Id đề xuất:
Chủ Khí: `truong_kiem, trong_kiem, song_kiem, quyen_sao, truong_con, song_chuy, truong_thuong, dai_dao, cuong_cung, phu_but, phat_tran, gioi_xich, chiet_phien, co_cam, co_quan_no, thiet_phi_trao`.
Phụ Khí: `ho_thuan, duong_kiem_ho_lo, phu_hap, phap_an, bat_quai_kinh, nhiep_hon_linh, khoi_loi_ti, nhu_y`.
Song Thủ: `trong_kiem, song_chuy, truong_thuong, cuong_cung, co_cam` → khi mặc tự tháo Phụ Khí.
Chất liệu tên theo khu: V22 §3.4 (loại "văn": phu_but, phat_tran, gioi_xich, chiet_phien, co_cam, phu_hap, phap_an, nhu_y, nhiep_hon_linh, bat_quai_kinh dùng chất liệu thứ 2).
Tên giáp/phụ kiện theo khu: GDD §4.7 (cột Đạo Quan…Ngọc Bội).
**Rơi Chủ Khí:** 35% thuộc họ Lưu Phái người nhận, 65% đều các loại còn lại. Ô rơi: đều 7 ô.

### 4.5 Set (GDD §4.6, ô set = helmet/armor/boots/necklace)
`thu_linh` (boss khu 1), `thach_khoi` (khu 2), `doc_giao` (khu 3), `viem_ma` (khu 4), `han_long` (khu 5). Mảnh set = khung Tím, 2 affix cố định (bỏ qua pool ô) + 1 affix ngẫu nhiên. 35% số lần Yêu Vương (tầng 10) roll ra Tím → thành mảnh set của boss đó.

### 4.6 Pháp Bảo có tên
- **Cam không phải binh khí:** GDD §4.8 các món #1 Truy Phong Hài, #2 Kinh Cức Quan, #3 Thạch Tâm Đạo Bào, #6 Liệp Sát Quan, #8 Hỗn Độn Hỏa Giới, #9 Sương Hoa Đạo Bào, #10 Lăng Ba Băng Hài, #11 Huyết Nguyệt Ngọc Bội, #12 Tụ Bảo Giới Chỉ (nguồn: rương Hung Thú).
- **Cam/Đỏ binh khí + Phụ Khí:** V22 §3.5.
- **Đỏ không phải binh khí:** Thời Không Giới Chỉ, Niết Bàn Ngọc Bội (GDD §4.9). Tổng 8 Đỏ.
- Nguồn theo boss (khi roll ra Cam từ nguồn đó: 40% ra món có tên, chia đều các món của nguồn):
  - boss tầng 10: Truy Phong Hài
  - boss tầng 20: Kinh Cức Quan, Thạch Tâm Đạo Bào, Lôi Âm Song Chùy, Xảo Thủ Khôi Ti
  - boss tầng 25: Ám Dạ Song Kiếm
  - boss tầng 30: Liệp Sát Quan, Huyết Ma Đao, Xuân Thu Giới Xích
  - boss tầng 40: Hỗn Độn Hỏa Giới, Bá Vương Thương, Phần Thiên Phù Hạp
  - boss tầng 45: Thiên Cơ Nỏ
  - boss tầng 50: Sương Hoa Đạo Bào, Lăng Ba Băng Hài, Huyết Nguyệt Ngọc Bội
  - rương Hung Thú: Tụ Bảo Giới Chỉ
- Đỏ rơi tự nhiên: ngẫu nhiên đều trong 8 món. Quy tắc: **tối đa 1 hiệu ứng hồi sinh/trận**.
- Mỗi hiệu ứng có `effect_code` trong JSON; engine cài hook tương ứng (xem §6.6).

---

## 5. Lò Rèn (forge)
- **Cường Hóa:** tỉ lệ `[100,100,95,90,85,75,65,55,45,40,35,30,25,20,15]` (+1..+15). Thất bại từ +13 trở lên tụt 1 cấp (trừ khi dùng **Hộ Phù**). SC `2 × n² × (1 + iLv/5)` (round), Huyền Thiết n≤10 `ceil(n/2)` còn lại `n−5`. **Thiên Công Tích Lũy:** mỗi lần thất bại ở cấp n cộng `+50% × tỉ lệ gốc` cho lần thử sau ở cấp n; reset khi thành công hoặc khi lên cấp khác (lưu trên item: `pity_level`, `pity_bonus`). **Thiên Công Phù** (`/shop`, effect `pve_thien_cong_phu`): +5% tuyệt đối 1 lần. Lưu `stones_spent`, `sc_spent` trên item.
- **Kế Thừa:** cùng ô; cấp đích ≤ max enh của phẩm đích; chi phí = `round(0.3 × Σ_{k=1..n} SC(k, iLv_đích))` + `10 × n` Linh Trần; món nguồn bị Luyện Hóa (vẫn nhận Linh Trần nhưng không hoàn Huyền Thiết của cấp đã chuyển).
- **Tẩy Luyện:** GDD §4.5 / §3.7. `mai_giua` (giá trị) / `tay_luyen` (loại + giá trị). Linh Trần (luc/lam/tim/cam/do): mài `3/5/12/30/75`, tẩy `5/10/25/60/150`; Phàm không có affix. SC `2×` / `5×` `sc_hunt(iLv)`. Hệ số `1.5 ** reroll_count` (tối đa ×8). Không tẩy Dòng Truyền Thuyết/Thiên Ấn/affix cố định của set.
- **Luyện Hóa:** Linh Trần theo phẩm + hoàn 50% `stones_spent`. Đồ đã khóa/đang mặc không luyện hóa. Hỗ trợ luyện hóa hàng loạt theo phẩm (có xác nhận).
- **Hoán Hình:** đổi loại trong cùng ô; giữ phẩm/iLv/quality/enh/affix hợp lệ, affix không hợp lệ roll lại theo pool mới. Chi phí `5 × sc_hunt(iLv)` SC + `30 × max(1, rarity_index)` Linh Trần (pham=0, luc=1, …, do=5).
- **Kho:** 60 ô, mở rộng +20 với giá `[1250, 3750, 10000, 25000]` SC. Đầy kho thì đồ rơi mới tự Luyện Hóa (báo trong embed).
- **Luyện Chế Đỏ:** 15 Mảnh Thiên Đạo → chọn 1 trong 8 Pháp Bảo Đỏ (iLv = min(cấp người chơi, 50), quality roll).
- `sc_hunt(L) = 5 + 0.9L`, `tuvi_hunt(L) = 8 + 3.2L`.

---

## 6. Chiến đấu

### 6.1 Lõi (GDD §5 + V22 §1)
- Thanh hành động: mỗi tick cộng Tốc, ≥1000 thì hành động (trừ 1000). Cùng tick: thanh cao hơn đi trước, bằng nhau thì người chơi trước.
- Damage: `Thủ_hl = Thủ × (1 − min(1, pen))`, `giảm = Thủ_hl / (Thủ_hl + 100 + 10 × Cấp_kẻ_đánh)`, `dmg = Công × hệ_số × (1 − giảm) × (Bạo Thương nếu chí mạng) × U(0.95,1.05) × (1 + boss_dmg nếu đánh boss/raid) × (1 − dr)`, floor ≥ 1.
- Hiệu ứng: Độc (bỏ qua Thủ, cộng dồn 3), Bỏng (−50% hồi phục, làm mới), Choáng/Đóng Băng (mất 1 lượt; Đóng Băng +20% dmg nhận; boss miễn khống chế 2 hành động sau đó), Làm Chậm, Khiên (lấy lớn hơn), Giảm sát thương, Tăng Công, Câm Lặng (hoãn Tụ Lực/hồi máu/khiên của boss). Định Thần = % kháng khống chế/Làm Chậm.
- Đầu lượt: hồi máu → Độc/Bỏng → giảm thời gian hiệu ứng → hành động.

### 6.2 Hành động người chơi (`/khieuchien`)
`basic`, `weapon_skill`, `offhand_skill` (không có nếu Song Thủ), `signature`, `guard` (Thủ Thế: −50% sát thương nhận đến lượt sau + hồi 5% SL), `potion` (3 Hồi Huyết Đan miễn phí, +30% SL, tốn lượt), `big_potion` (Đại Hoàn Đan từ `/shop`, +50% SL, 1/trận, tiêu 1 vật phẩm `pve_dai_hoan_dan`), `auto`, `flee`. Phù Lục Sư: `signature` cần tham số lá phù `loi | kim | cam`.
Giới hạn 30 lượt người chơi; từ lượt 20 boss Cuồng Nộ +50% Công (Viêm Ma Vương từ lượt 15).
**Tụ Lực:** mọi boss, hành động thứ 4, 8, 12… gây 200%; trạng thái battle có cờ `boss_charging` khi hành động kế tiếp là Tụ Lực.
Hunt (`/sanyeu`): tự động hoàn toàn, **không** có đan. Raid: tự động 10 lượt người chơi (Diệt Thế: 6 lượt, +30% dmg), không có đan.

### 6.3 Binh Khí Kỹ & Phụ Khí Kỹ
Đúng V22 §3.2 / §3.3 (đã mô phỏng trong `docs/pve/sim_v22.mjs` — dùng làm tham chiếu hành vi). Đặc tính ẩn (Tốc, Bạo Kích, Quyền Sáo đánh thêm 15%, …) đúng bảng.

### 6.4 Bản Mệnh Thần Thông
Đúng V22 §2.1–2.6 (số liệu đã khớp sim). Khôi lỗi = đơn vị phụ hành động ngay sau chủ, boss chỉ đánh chủ, phần "gánh" trừ vào SL khôi lỗi.

### 6.5 Boss
- Chỉ số: Sinh Lực/Thủ/Tốc theo GDD §6.3; **Công theo V22 §4** (54, 110, 163, 254, 248, 330, 429, 454, 739, 685).
- Cơ chế riêng mỗi boss: GDD §6.3 (bảng "Cơ chế riêng") — code đủ 10 boss.
- Quái thường/Tinh Anh: GDD §6.2 (công thức + 4 kiểu + tên theo khu, Tinh Anh 5%).
- Tầng: khu z tầng f → cấp quái `10(z−1)+f`; tầng 5 = Tiểu Yêu Vương, tầng 10 = Yêu Vương của khu; mở tầng thường cần 3 lần săn thắng ở tầng đó; tầng boss cần hạ boss.

### 6.6 Hook hiệu ứng (set/unique)
Engine cần các điểm hook: `on_battle_start`, `on_turn_start`, `before_action`, `on_hit_dealt(crit)`, `on_hit_taken`, `on_shield_break`, `on_low_hp(threshold)`, `on_lethal` (hồi sinh, tối đa 1/trận), `modify_damage_out/in`, `on_skill_used`. Mọi effect_code trong JSON phải có handler; test kiểm tra không có effect_code thiếu handler.

### 6.7 AI (hunt/auto/raid)
Thứ tự: (1) SL < 35% và còn đan → uống; (2) boss sắp Tụ Lực → Phụ Khí phòng thủ (shield/heal/reflect) nếu sẵn, hoặc Thần Thông phòng thủ (Kim Giáp Phù / Giáp Hoàn / Mặc Thủ), nếu không có khiên thì Thủ Thế; (3) Thần Thông tấn công sẵn; (4) Binh Khí Kỹ sẵn; (5) Phụ Khí tấn công/khống chế sẵn; (6) đánh thường. (Khớp `sim_v22.mjs`.)

---

## 7. Phần thưởng & kinh tế
- **Săn Yêu** (5 Linh Lực): Tu Vi `tuvi_hunt(L)`, SC `sc_hunt(L)`, 25% +1 Huyền Thiết, 12% rơi Pháp Bảo. Tinh Anh: ×3, 40% rơi. Thua: hoàn 50% Linh Lực, không thưởng. `so_lan` 1–5 lần/lệnh (dừng khi hết Linh Lực).
- **Tiểu Yêu Vương** (20): ×4, 2 Huyền Thiết, 1 món. **Yêu Vương** (20): ×6, 4 Huyền Thiết, 2 món. **Hạ lần đầu:** +5× Tu Vi, +10× SC, +5 Huyền Thiết, +1 món phẩm ≥ Lam. Thua: hoàn 50%.
- Tu Vi cộng **trong cùng transaction** bằng logic tương đương `EconomyDB.add_cultivation_exp` (nhân `CULTIVATION_CONFIG.exp_multiplier` × `PVE_CONFIG.exp_multiplier` × `(1 + exp_pct)`, với `exp_pct` từ `_compute_modifiers_locked`). **Không** gọi `add_cultivation_exp` bên trong lock (lock không re-entrant).
- SC nhân `PVE_CONFIG.coin_multiplier` × `(1 + reward_pct)`; affix `reward_pct` cũng nhân Tu Vi PvE. Ghi `transactions` với `tx_type` `pve_reward` / `pve_enhance` / `pve_reroll` / `pve_transfer` / `pve_hoanhinh` / `pve_inventory` / `pve_raid_ticket` / `pve_raid_reward`, `source` = tên hoạt động.
- **Bảng rơi phẩm:** GDD §7.3 (Săn / Tiểu / Yêu Vương / rương; Đỏ chỉ ở boss tầng 45, 50 và Kim Rương khi cấp ≥ 41). **Cơ Duyên** nhân trọng số Lam+ với `(1 + mf)`.
- **Bảo hiểm Cam:** đếm trên mỗi lần roll từ boss/rương (không tính săn); đạt 80 → lần sau chắc chắn Cam; reset khi ra Cam hoặc Đỏ.
- **Mảnh Thiên Đạo:** boss tầng 45: 2%/lần hạ, tầng 50: 5%, Thiên Đạo Bảo Rương: 1, shop Cống Hiến 150 (1/tuần).
- **Rương:** Đồng `5×` SC-săn + 2 HT · Ngân `10×` + 4 · Kim `20×` + 8 (2 món) · Thiên Đạo `40×` + 15 + 1 Cam chắc chắn + 1 Mảnh + 1 roll Kim. SC-săn tính theo cấp Hung Thú.
- **Shop Cống Hiến** (`/pve conghien`): GDD §7.5 — Hộ Phù 40 (5/tuần), Cam Bảo Rương chọn ô 300 (1/tuần), Mảnh Thiên Đạo 150 (1/tuần), Hồi Linh Đan 25 (3/tuần), Danh hiệu "Đồ Long Giả" 500 (lưu cờ danh hiệu trong `pve_characters.titles_json`; tuần tính theo ISO week giờ VN).
- **`/shop` mới** (thêm vào `DEFAULT_SHOP_CATALOG`, `item_type="powerup"`): `pve_dai_hoan_dan` 120 (max 10), `pve_thien_cong_phu` 900 (max 10), `pve_hoi_linh_dan` 1500 (max 3; `/use` +50 Linh Lực, tối đa 1 lần/ngày), `pve_chuyen_tu_dan` 5000 (max 3; `/use` mở Select đổi Lưu Phái). Thêm nhánh xử lý trong `/use` (`cogs/Economy/shop.py`).
- **Nhiệm Vụ Tông Môn** (`/pve nhiemvu`): mỗi ngày (0h VN) chọn 3 từ pool `hunt_wins:15, boss_wins:2, enhance:3, raid_attack:1, dismantle:10, reroll:1`. Đủ 3/3 nhận (nút "Nhận thưởng"): `10×` SC-săn, `10×` Tu Vi-săn (theo cấp người chơi), 2 Huyền Thiết, 1 Hồi Linh Đan (tài nguyên PvE `hoi_linh_dan`, dùng bằng nút trong `/nhanvat`; tách biệt với vật phẩm shop).

---

## 8. Hung Thú (GDD §6.4)
- Spawn: `tasks.loop(minutes=1)`. Với mỗi guild có `raid_channel_id`: nếu giờ VN ≥ `raid_spawn_hour` và chưa có raid ngày hôm nay → tạo raid, gửi embed công khai vào kênh. Hết hạn sau `raid_duration_hours` hoặc khi HP = 0 → chốt thưởng (idempotent, cờ `settled`).
- Xoay vòng theo thứ (giờ VN): T2/T5 `bac_minh_con`, T3/T6 `co_thach_cu_than`, T4/T7 `hac_diem_ma_long`, CN ngẫu nhiên + thưởng ×1.5.
- Cấp = trung vị Cấp của nhân vật PvE hoạt động 7 ngày (`last_action_ts`) và Cấp ≥ 10; tối thiểu 10.
- Chỉ số Hung Thú cấp L: Công `3 × (0.07L² + 1.8L + 10)`, Thủ `1.5 × (3L + 3)`, Tốc 100, Bạo Kích 5. Phase theo GDD §6.4.
- HP khởi đầu = `N_active × expected_damage(L) × 3 × 0.6` (`expected_damage` = mô phỏng 1 lượt đánh raid với trang bị kỳ vọng ở cấp L, seed cố định, cache). Nhân `hp_mult` của guild (bảng `pve_raid_state`): hạ < 8h ×1.2, 8–22h ×1.05, thất bại ×0.85, kẹp [0.5, 3.0]. N_active tối thiểu 1.
- Vé: `raid_tickets`/raid; mua thêm tối đa 2 vé với giá `10×` rồi `25×` SC-săn(cấp người chơi).
- Trừ HP: một transaction — `UPDATE pve_raids SET hp = MAX(hp − ?, 0) WHERE id = ? AND hp > 0 AND status='active'`, đọc lại hp trước/sau, sát thương ghi nhận = `min(dmg, hp_trước)`, upsert `pve_raid_hits`, nếu hp = 0 thì ghi `killer_id`, `killed_at`.
- Thưởng/điều kiện: GDD §6.4 (Luyện Khí + Cấp ≥ 10 + tài khoản ≥ `raid_min_account_age_days`; xếp hạng theo %; Thiên Đạo Rương cần ≥ 10 người; kết liễu; thất bại tụt bậc). Thưởng cộng thẳng vào tài khoản (SC, Huyền Thiết, Pháp Bảo, Cống Hiến, Mảnh) và gửi 1 embed tổng kết vào kênh raid.
- Embed công khai cập nhật tối đa 1 lần/10 giây; kết quả từng lượt đánh gửi ephemeral.

---

## 9. Chống abuse
- `asyncio.Lock` theo `(guild_id, user_id)` cho mọi lệnh PvE thay đổi dữ liệu (trong `cogs/PvE/common.py`).
- Session boss lưu DB (`pve_boss_sessions`: state JSON, seed, turn, status). `custom_id` nút = `pve:boss:{session_id}:{turn}:{action}`; sai lượt/sai chủ → bỏ qua. Nhận thưởng idempotent theo `session_id` (status `active → won/lost/fled` chỉ 1 lần). Bot restart: View persistent hoặc lệnh `/khieuchien` khôi phục session đang active.
- Treo máy: 60 giây không bấm → AI đánh lượt đó; 3 phút → AI đánh hết trận (dùng task/loop trong cog; nếu khó, chấp nhận chỉ áp dụng khi người chơi bấm lại hoặc khi session bị khôi phục).
- **Tâm Ma Khảo Nghiệm:** điều kiện: > `captcha_actions_per_hour` hành động PvE/giờ, HOẶC 20 khoảng cách liên tiếp có độ lệch chuẩn < 0.3s, HOẶC ngẫu nhiên 1/`captcha_random_one_in` lần săn. Câu hỏi: tên 1 loại binh khí + 5 nút emoji/nhãn xáo trộn, 60 giây. Đúng → +1 Huyền Thiết. Sai 3 lần/hết giờ → khóa PvE (`jail_until`) 15 phút; tái phạm trong 24h: 1h → 24h → `emit_log` cho admin.
- Thưởng Hung Thú yêu cầu tuổi tài khoản Discord (`member.created_at`).

---

## 10. Lệnh (tối đa 10 top-level — D11)
| Lệnh | Nội dung |
|---|---|
| `/nhanvat [member]`, `/nv` | Hồ sơ (Cấp/Cảnh Giới/Lưu Phái/chỉ số/7 ô/Linh Lực/tiến độ tháp/bảo hiểm Cam). Lần đầu: Select chọn Lưu Phái. Nút: Dùng Hồi Linh Đan (nếu có) |
| `/phapbao kho [o] [pham] [trang]` | Kho, phân trang |
| `/phapbao xem <id>` · `mac <id>` · `thao <o>` · `khoa <id>` | (autocomplete id ngắn 6 ký tự) |
| `/phapbao cuonghoa <id> [thien_cong_phu] [ho_phu]` | Cường Hóa (embed xác nhận + nút) |
| `/phapbao tayluyen <id> <dong> <kieu>` | Tẩy Luyện |
| `/phapbao kethua <tu_id> <den_id>` | Kế Thừa |
| `/phapbao luyenhoa [id] [pham]` | Luyện Hóa đơn/hàng loạt (xác nhận) |
| `/phapbao hoanhinh <id> <loai>` | Hoán Hình |
| `/phapbao morong` | Mở rộng kho |
| `/sanyeu [tang] [so_lan]`, `/sy` | Săn Yêu |
| `/khieuchien [tang]`, `/kc` | Boss theo lượt (View) |
| `/hungthu`, `/ht` | Xem + nút Tấn công / Mua vé |
| `/pve thap` | Bản đồ tháp |
| `/pve top` | BXH Chiến Lực |
| `/pve nhiemvu` | Nhiệm Vụ Tông Môn |
| `/pve conghien` | Shop Cống Hiến |
| `/pve luyenche <phap_bao_do>` | Luyện Chế Đỏ |
| `/pve caidat [hien_thi] [tu_luyen_hoa]` | Kiểu hiển thị (day_du/gon), tự Luyện Hóa phẩm ≤ X |
| `/pve admin ...` | (quyền administrator) `setchannel`, `spawnraid`, `give`, `resetchar`, `info` |
| *Sửa lệnh cũ* | `/cooldowns`: thêm dòng Linh Lực + vé Hung Thú · `/use`: 2 vật phẩm PvE · `/help`: mục Trấn Yêu Tháp |

---

## 11. Bảng DB (trong `data/economy.db`, tạo ở `PveDB._init_schema` bằng `CREATE TABLE IF NOT EXISTS`)
- `pve_characters(guild_id, user_id, school_id, stamina, stamina_ts, huyen_thiet, linh_tran, cong_hien, manh_thien_dao, hoi_linh_dan, tower_floor, floor_wins, cleared_json, cam_pity, inv_cap, inv_expansions, settings_json, titles_json, jail_until, jail_strikes, jail_strike_ts, daily_shop_date, daily_shop_hoi_linh, last_action_ts, created_at, updated_at, PK(guild_id,user_id))`
- `pve_items(id TEXT PK, guild_id, user_id, slot, base_type, rarity, ilv, quality REAL, enhance, pity_level, pity_bonus REAL, stones_spent, sc_spent, affixes_json, unique_id, set_id, locked, equipped, reroll_count, created_at)` + index `(guild_id,user_id,equipped)`
- `pve_boss_sessions(id TEXT PK, guild_id, user_id, floor, boss_id, state_json, seed, turn, status, message_id, channel_id, created_at, updated_at)`
- `pve_raids(id INTEGER PK, guild_id, raid_date, boss_id, level, max_hp, hp, phase, status, reward_mult, spawned_at, ends_at, killer_id, killed_at, message_id, channel_id, settled)` + UNIQUE `(guild_id, raid_date)`
- `pve_raid_hits(raid_id, guild_id, user_id, damage, hits, tickets_used, tickets_bought, PK(raid_id,user_id))`
- `pve_raid_state(guild_id PK, hp_mult REAL)`
- `pve_daily(guild_id, user_id, date, quests_json, claimed, PK(guild_id,user_id,date))`
- `pve_weekly(guild_id, user_id, week, purchases_json, PK(guild_id,user_id,week))`

---

## 12. Test (unittest, không cần Discord)
1. Cấp từ Tu Vi + trần theo Cảnh Giới (biên 3k/10k/28k/64k/130k/240k/440k → 7/11/17/23/30/38/47).
2. Công thức sát thương: với Công 59, Cấp 10 đánh Thủ 26 → đánh thường 52, hệ số 1.8 → 94; Công 38 Cấp 10 đánh Thủ 36 → 32 (tắt variance = 1.0, không chí mạng) — khớp GDD §5.4.
3. Sinh item: seed cố định → kết quả xác định; affix không trùng, đúng pool ô, đúng khoảng; set/unique đúng cấu trúc.
4. Thống kê 100k lần roll phẩm khớp bảng ±1%; bảo hiểm Cam kích hoạt đúng ở 80.
5. Cường Hóa: chi phí đúng công thức; mô phỏng kỳ vọng +0→+10 ở iLv48 ≈ 12.8k SC (±5%); tụt cấp từ +13; Hộ Phù chặn tụt.
6. Combat: Tụ Lực mỗi hành động thứ 4; Cuồng Nộ lượt 20; giới hạn 30; Thủ Thế giảm 50%; Song Thủ không có Phụ Khí Kỹ; mọi effect_code có handler; 12 build sim_v22 với Pháp Bảo kỳ vọng đạt winrate trung bình mỗi boss trong ±12% so với V22 §4 (ít nhất 300 trận/build).
7. DB: transaction săn (Linh Lực/SC/Tu Vi/item/transactions) nguyên tử; 100 lượt đánh Hung Thú song song (threads) → tổng đóng góp == max_hp − hp, không âm; chốt thưởng idempotent.
8. Import check: toàn bộ `cogs/PvE/*.py` import được (như CI).
