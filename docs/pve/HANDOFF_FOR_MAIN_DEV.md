# Handoff & Review Guide — Hệ thống PvE "Trấn Yêu Tháp" (v2.2)

Tài liệu tóm tắt dành cho Main Developer khi review nhánh `feature/pve-tran-yeu-thap`.

---

## 1. Tóm tắt kiến trúc & Cam kết không ảnh hưởng hệ thống cũ

1. **Zero new dependencies & Wispbyte Free Tier safe**:
   - Không thêm bất kỳ thư viện nào vào `requirements.txt` (chỉ dùng Python stdlib + `disnake` sẵn có).
   - Toàn bộ dữ liệu cấu hình game nằm trong `game_data/pve/*.json` (14 file, commit Git vì `data/` bị gitignore), nạp bằng `functools.lru_cache(maxsize=1)` chỉ chiếm `< 200 KB` RAM.
2. **Không block Discord Event Loop**:
   - Mọi thao tác đọc/ghi SQLite và tính toán trận đấu trong `cogs/PvE/*` đều bọc qua `await asyncio.to_thread(...)`.
   - Cập nhật Embed công khai của Hung Thú có throttle **tối đa 1 lần / 10 giây** để an toàn tuyệt đối trước Discord Rate Limit.
3. **ACID & Không Deadlock với `EconomyDB` (`utils/pve_db.py`)**:
   - 8 bảng `pve_*` nằm chung trong `data/economy.db` (tự tạo bằng `CREATE TABLE IF NOT EXISTS` khi khởi động).
   - `PveDB` dùng chung `self.eco_db._lock` (non-reentrant `threading.Lock`) và `self.eco_db._connect(write=True)` (`BEGIN IMMEDIATE`).
   - Cộng/trừ Shiina Coin (`wallets.balance` + bảng `transactions` với `tx_type = pve_*`) và cộng Tu Vi (`user_cultivation.exp` có hưởng `exp_pct` từ `_compute_modifiers_locked`) chạy bằng helper nội bộ ngay trong cùng transaction, **không bao giờ gọi chồng hàm public có lock của `EconomyDB`**.
   - Hung Thú trừ HP bằng câu lệnh nguyên tử `UPDATE pve_raids SET hp = MAX(hp - ?, 0) WHERE id = ? AND hp > 0 AND status = 'active'`, đã kiểm chứng bằng test 100 luồng song song (`tests/test_pve_raid.py`).
4. **Ngân sách Global Slash Commands (Discord giới hạn 100 lệnh)**:
   - Hệ thống cũ: **76** lệnh top-level.
   - Hệ thống PvE thêm đúng **11** lệnh top-level (`/nhanvat`, `/nv`, `/phapbao`, `/sanyeu`, `/sy`, `/khieuchien`, `/kc`, `/hungthu`, `/ht`, `/pve`, `/camnang`) → Tổng **87 / 100** (được kiểm tra tự động trong `tests/test_pve_cogs_and_budget.py`).

---

## 2. Danh sách file thay đổi

### File mới (tách biệt độc lập)
- `game_data/pve/*.json` (14 file dữ liệu Lưu Phái, Binh Khí, Pháp Bảo, Affix, Set, Unique, Khu/Quái/Boss/Hung Thú, Lò Rèn, Bảng rơi, Nhiệm Vụ).
- `pve/` (`constants.py`, `data.py`, `progression.py`, `stats.py`, `items.py`, `loot.py`, `forge.py`, `world.py`, `raid.py`, `quests.py`, `captcha.py` và `pve/combat/{model,engine,ai,builders}.py`).
- `utils/pve_db.py`, `utils/pve_ui.py`, `utils/pve_guide.py`.
- `cogs/PvE/` (`common.py`, `character.py`, `phapbao.py`, `hunt.py`, `boss.py`, `raid.py`, `misc.py`).
- `tests/test_pve_{engine,items,combat,db,raid,cogs_and_budget}.py`.
- `docs/pve/` (`PVE_IMPLEMENTATION_SPEC.md`, `GDD_TranYeuThap.md`, `GDD_PhuLuc_v22_TrangBi.md`, `sim_v22.mjs`).

### File cũ có chỉnh sửa nhỏ (surgical hooks)
- `config.py`: Thêm `FEATURE_FLAGS.pve_tower`, `CULTIVATION_CONFIG.hunt_event_chance`, `PVE_CONFIG` + `CONFIG_VALIDATION_RULES` tương ứng (tương thích sẵn với `/config` và Web Admin Portal).
- `utils/economy_db.py` & `tests/test_economy_and_casino.py`: Thêm 4 vật phẩm vào `DEFAULT_SHOP_CATALOG` (`pve_dai_hoan_dan`, `pve_thien_cong_phu`, `pve_hoi_linh_dan`, `pve_chuyen_tu_dan`).
- `cogs/Economy/shop.py`: Hỗ trợ `/use` cho `Hồi Linh Đan` (+50 Linh Lực, 1 lần/ngày) và `Chuyển Tu Đan` (Select Menu đổi Lưu Phái).
- `cogs/Economy/cultivation.py`: Thêm nhánh `"hunt": "hunt_event_chance"` trong `maybe_trigger_ky_ngo`.
- `cogs/Economy/cooldowns.py`: Hiển thị thêm dòng Linh Lực & vé Hung Thú khi người chơi đã nhập môn PvE.
- `utils/ui.py` & `cogs/Utils/help.py`: Khai báo alias PvE (`nv`, `sy`, `kc`, `ht`) và gom nhóm `"Trấn Yêu Tháp (PvE)"` trong `/help`.
- `.github/workflows/ci.yml`: Thêm thư mục `pve` vào bước `compileall`.

---

## 3. Kiểm thử & Khởi chạy sau khi Merge

```bash
# 1. Kiểm tra cú pháp & toàn bộ 82 unit tests
python -m compileall -q cogs events utils pve dashboard tests config.py main.py
python -m unittest discover -s tests -v
```

Sau khi deploy bot lên server chính:
1. Admin chạy `/shop seed` để bổ sung 4 vật phẩm PvE vào Shop hiện tại (idempotent, không đè giá vật phẩm cũ).
2. Admin chạy `/pve admin setchannel channel:#kenh-hung-thu` để bật World Boss tự động lúc 12:00 giờ VN.
3. Có thể bật/tắt nóng toàn bộ phân hệ bất cứ lúc nào qua `FEATURE_FLAGS.pve_tower` trong `/config` hoặc Web Admin (`/admin`).
