# MahihiShiina 2.0

Discord Bot đa năng viết bằng Python & `disnake`, chạy nhúng chung **Public Server Telemetry Dashboard (`/`)** và **maimai DX B50 Hub V2 (`/maimai`)** trên cùng một process Python (tối ưu cho host Wispbyte / Pterodactyl).

---

## Tài liệu dự án

| Tài liệu | Mục đích |
|---|---|
| [`CONTRIBUTING.md`](./CONTRIBUTING.md) | Quy tắc bắt buộc khi đóng góp, chuẩn code sạch, kiểm thử và duyệt PR |
| [`AGENTS.md`](./AGENTS.md) | Quy ước bắt buộc cho collaborator & AI coding agents (Clean-Code Gate) |
| [`CONTEXT.md`](./CONTEXT.md) | Ngữ cảnh tổng thể, cây thư mục, quy ước code & ràng buộc vận hành |
| [`ARCHITECTURE.md`](./ARCHITECTURE.md) | Kiến trúc chi tiết, sơ đồ hệ thống, danh sách HTTP API & lưu trữ |
| [`CHANGELOG.md`](./CHANGELOG.md) | Lịch sử các phiên bản & thay đổi |
| [`TODO.md`](./TODO.md) | Danh sách công việc ưu tiên (P0 / P1 / P2) & nợ kỹ thuật |
| [`.env.example`](./.env.example) | Danh sách biến môi trường hỗ trợ |

---

## Tính năng chính

### 1. Discord Bot (`cogs/` & `events/`)
- **Moderation & Modmail**: `/ban`, `/unban`, `/banlist`, `/kick`, `/mute`, `/unmute`, `/clear`, `/comm`, hệ thống **Threaded Modmail** (`/modmail` / `/mm`) có ghi chú nội bộ, ẩn danh, snippet, block/unblock và xuất transcript.
- **Tiện ích & Cấu hình**: `/dashboard` (`/dash`, `/stats`), `/help`, `/ping`, `/load`, `/info`, `/serverinfo`, `/userinfo`, `/setnick`, `/hex2text`, `/random`, `/config`.
- **Voice & TTS**: `/voicejoin`, `/voiceleave`, `/tts` (hỗ trợ giao thức DAVE và fallback `imageio-ffmpeg`), tự rời kênh khi không còn người nghe.
- **Tracking & Minigame**: Hệ thống AFK (`/afk`, `/afklist`, `/removeafk`), minigame Tower of Karma (`/tok`), thống kê Karuta (`/record`), bộ đếm vui (`/count`, `/top`).
- **Economy, Tu Luyện & Trấn Yêu Tháp (PvE RPG)**:
  - Kinh tế Shiina Coin (`/daily`, `/work`, `/rob`, `/shop`, `/use`, `/inventory`, `/cooldowns`), Khí Vận & Cảnh Giới (`/khivan`, `/dotpha`), Con Đường Phi Phàm (`/pathway`), **Câu Chuyện ẩn ORV (`/story`)** (5 Câu Chuyện 4 bậc Lịch Sử → Thần Thoại mở khóa từ kỳ tích Mines/Blackjack/Casino PvE/`/work`), **Linh Thú Đồng Hành (`/pet`)** (20 loài 5 bậc × 4 hệ, Gacha có bảo hiểm `15/80/400`, tự ghép `1★–5★` và Tinh Hoa nâng cấp).
  - **Trấn Yêu Tháp (`pve/` + `cogs/PvE/` + `game_data/pve/*.json`)**: 50 tầng × 5 khu vực, 6 Lưu Phái cảm hứng *Kiếm Lai* (mỗi phái có 1 Bản Mệnh Thần Thông), hệ thống chiến đấu dựa trên trang bị (7 ô Pháp Bảo, 16 Chủ Khí bao gồm 5 vũ khí Song Thủ + 8 Phụ Khí mang Binh Khí Kỹ riêng, 6 phẩm màu Phàm → Đỏ, 14 Affix, 5 bộ Set, 25 Pháp Bảo Cam/Đỏ có tên), Lò Rèn (`/phapbao cuonghoa|tayluyen|kethua|luyenhoa|hoanhinh|morong`, `/pve luyenche`), Săn Yêu tự động (`/pve sanyeu`), Khiêu Chiến Yêu Vương theo lượt bằng Button (`/pve khieuchien`), Hung Thú Giáng Thế toàn server (`/hungthu xem|tancong|muave|thongke`), Nhiệm Vụ Tông Môn (`/pve nhiemvu`), Shop Cống Hiến (`/pve conghien`), Cẩm Nang Tân Thủ 7 Tab (`/pve huongdan`) và Tâm Ma Khảo Nghiệm chống macro.
- **Tự động hóa**: Backfill lịch sử tin nhắn an toàn rate-limit, đếm trạng thái thành viên, log sửa/xóa tin nhắn & cập nhật thành viên, giải mã hex, ping Poketwo spawn, nhắc check-in Wispbyte trước 14 ngày.

### 2. Public Server Telemetry Dashboard (`/`)
- Xem thống kê công khai thời gian thực của server: online/voice live, tổng tin nhắn & voice, streak, chronotype, biểu đồ ngày/tháng/giờ, top kênh, top emoji, cặp tương tác, tiến độ đồng bộ lịch sử và **Yearly Recap** (`/api/recap`).
- **Không lưu nội dung tin nhắn hay full URL** — chỉ lưu số liệu đếm tổng hợp trong SQLite (`data/dashboard_stats.db`).

### 3. maimai DX B50 Hub V2 (`/maimai`)
- **B50 Recommender V2**: gợi ý chart chuẩn B35/B15 bằng Hybrid PopReg-EASE^R + Cold-Start Bridge cho 7.348 charts (hỗ trợ DXRating `dsht_...`, legacy `__dxrt__`, JSON/Diving-Fish, SEGA DX NET).
- **Roulette & Dan Simulator**: quay random theo bộ lọc + mô phỏng thi Dan có LIFE gauge.
- **Tournament 1v1**: tạo pool ABBA Snake Draft + kiểm tra điểm trực tiếp chống grind từ SEGA.
- **Skillset Trainer**: phân tích điểm yếu 19 tag kỹ năng + lộ trình luyện 3 giai đoạn.
- Tối ưu RAM cho Wispbyte Free Tier: `ease_B.npy` đọc `mmap_mode="r"` (`float16`), không cần `scikit-learn`/`pandas`/`scipy`.

---

## Cài đặt & Chạy local

```bash
# 1. Tạo môi trường ảo (khuyến nghị Python 3.11+)
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux / macOS

# 2. Cài dependencies
python -m pip install -r requirements.txt

# 3. Tạo file .env từ mẫu và điền DISCORD_TOKEN
copy .env.example .env          # Windows
# cp .env.example .env          # Linux / macOS

# 4. Chạy bộ kiểm thử đơn vị (bao gồm Combat Engine, Lò Rèn & Concurrency Hung Thú)
python -m unittest discover -s tests -v

# 5. Chạy bot (tự động mở cả web server ở http://localhost:14640)
python main.py
```

> **Thiết lập nhanh Trấn Yêu Tháp (PvE) sau khi bot lên sóng:**
> 1. Dùng `/shop seed` (Admin) để cập nhật 4 vật phẩm PvE mới (`Đại Hoàn Đan`, `Thiên Công Phù`, `Hồi Linh Đan`, `Chuyển Tu Đan`) vào cửa hàng server.
> 2. Dùng `/pve admin setchannel #kenh-hung-thu` (Admin) để bật Hung Thú Giáng Thế tự động lúc 12:00 giờ VN hằng ngày (hoặc `/pve admin spawnraid` để triệu hồi thử ngay).
> 3. Người chơi gõ `/pve nhanvat` để chọn Lưu Phái nhập môn và nhận Chủ Khí khởi đầu.

Sau khi chạy:
- Server Dashboard: `http://localhost:14640/`
- maimai DX B50 Hub: `http://localhost:14640/maimai`

---

## Triển khai lên Wispbyte

1. Push code lên GitHub / deploy như bình thường (dữ liệu trong `data/` và các file runtime đều nằm trong `.gitignore` nên không bị ghi đè).
2. Cài đủ gói trong `requirements.txt` (lần đầu có `/maimai` sẽ cần `numpy`, `httpx`, `beautifulsoup4`).
3. Upload 1 lần 4 file runtime của maimai vào thư mục `data/maimai/` trên host (tổng ~83.6 MB):
   - `data/maimai/catalog.json`
   - `data/maimai/ease_B.npy` *(nên dùng bản C-order `float16`)*
   - `data/maimai/model_arrays.npz`
   - `data/maimai/demo_b50.json` *(tùy chọn, dùng cho nút B50 mẫu)*
4. Cấu hình `DISCORD_TOKEN` trong biến môi trường của Wispbyte (`SERVER_PORT` được Wispbyte tự cung cấp).
