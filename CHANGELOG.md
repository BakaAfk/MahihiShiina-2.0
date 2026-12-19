# CHANGELOG.md

Mọi thay đổi đáng chú ý của dự án **MahihiShiina 2.0** được ghi lại tại đây theo quy ước [Keep a Changelog](https://keepachangelog.com/vi/1.1.0/).

---

## [Unreleased]

### Added
- **Hệ thống PvE RPG "Trấn Yêu Tháp" (v2.2)** (`pve/`, `game_data/pve/`, `utils/pve_db.py`, `utils/pve_ui.py`, `utils/pve_guide.py`, `cogs/PvE/`):
  - 5 Khu vực × 10 Tầng (Cấp 1–50 tính trực tiếp từ Tu Vi `user_cultivation.exp` và kẹp trần theo Cảnh Giới `/dotpha`).
  - 6 Lưu Phái cảm hứng *Kiếm Lai* (*Kiếm Tu, Thuần Túy Võ Phu, Phù Lục Sư, Nho Gia, Binh Gia, Mặc Gia*), mỗi phái có 1 Bản Mệnh Thần Thông riêng; chiến đấu dựa trên trang bị với 7 ô Pháp Bảo, 16 Chủ Khí (5 vũ khí Song Thủ) và 8 Phụ Khí mang Binh Khí Kỹ riêng.
  - 6 phẩm màu (Phàm → Đỏ), 14 dòng Affix, Bảo hiểm Cam 80, 5 bộ Set 4 món, 25 Pháp Bảo Cam/Đỏ có tên và đầy đủ Lò Rèn (`/phapbao cuonghoa|tayluyen|kethua|luyenhoa|hoanhinh|morong`, `/pve luyenche`).
  - Săn Yêu tự động 1–5 lượt (`/sanyeu`, `/sy`, tích hợp Kỳ Ngộ `source="hunt"`), Khiêu Chiến 10 Yêu Vương theo lượt bằng Button/Select (`/khieuchien`, `/kc`, lưu session SQLite & watchdog AFK), Hung Thú Giáng Thế theo server lúc 12:00 giờ VN (`/hungthu`, `/ht`), Nhiệm Vụ Tông Môn (`/pve nhiemvu`), Shop Cống Hiến (`/pve conghien`), Cẩm Nang Tân Thủ 7 Tab (`/camnang`, `/pve huongdan`) và Tâm Ma Khảo Nghiệm chống macro.
  - Bổ sung `FEATURE_FLAGS.pve_tower`, `PVE_CONFIG` (hỗ trợ chỉnh qua `/config` & Web Admin), 4 vật phẩm `/shop` mới (`Đại Hoàn Đan`, `Thiên Công Phù`, `Hồi Linh Đan`, `Chuyển Tu Đan`) và tích hợp vào `/use`, `/cooldowns`, `/help`.
  - Bổ sung 20 bài unit test & mô phỏng cân bằng / concurrency 100 luồng (`tests/test_pve_*.py`).
- Bổ sung bộ tài liệu cấu trúc dự án: `CONTEXT.md`, `ARCHITECTURE.md`, `CHANGELOG.md`, `TODO.md` và mẫu cấu hình `.env.example`.
- Cập nhật `README.md` đồng bộ với kiến trúc hiện tại (Dashboard + maimai B50 Hub + Modmail + Wispbyte).

---

## [2.3.0] — 2026-12-12

### Added
- **maimai DX B50 Hub V2 (`/maimai`)** được port trực tiếp vào chung server `aiohttp` của Dashboard (`dashboard/maimai/` & `dashboard/static/maimai/`):
  - B50 Recommender V2 (Hybrid PopReg-EASE^R + TruncatedSVD + Cold-Start Bridge cho 7.348 charts).
  - Random Roulette & Dan Simulator (1st Dan → Ura Kaiden + Custom Dan).
  - 1v1 Tournament Mode (ABBA Snake Draft + kiểm tra điểm trực tiếp chống grind từ SEGA `/record/`).
  - Skillset Trainer (chẩn đoán 19 tag kỹ năng + lộ trình luyện 3 giai đoạn).
  - SEGA maimai DX NET Fetcher (hỗ trợ INTL/JP, cookie, session RAM TTL 30 phút).
- Nút điều hướng qua lại giữa Server Dashboard (`/`) và maimai B50 Hub (`/maimai`).

### Changed
- **Tối ưu RAM & dependencies cho Wispbyte**:
  - Chuyển `ease_B.npy` sang C-order `float16` và đọc bằng `mmap_mode="r"` kết hợp lazy-load (giảm ~150 MB RAM so với `float32` nạp sẵn).
  - Thay `sklearn.isotonic.IsotonicRegression` bằng thuật toán PAV 1D viết bằng pure NumPy (sai số `< 1e-11`), chỉ cần thêm `numpy`, `httpx`, `beautifulsoup4` vào `requirements.txt`.
  - Bọc toàn bộ hàm xử lý ML/SEGA trong `asyncio.to_thread(...)` để không làm lag Discord gateway.
- Nới `Content-Security-Policy` (`img-src`) thêm `https://dp4p6x0xfi5o9.cloudfront.net` riêng cho prefix `/maimai` và loại bỏ toàn bộ inline `onerror` trong frontend.

### Security
- Mặc định tắt danh sách cache SEGA dùng chung trên web public (`MAIMAI_SHARED_SEGA_CACHE=false`) để bảo vệ quyền riêng tư giữa các người chơi.

---

## [2.2.0] — 2026-12-11

### Added
- **Dashboard & Yearly Recap nâng cao** (`590f135`, `5dd8654`):
  - Thống kê số từ/ký tự, số reaction nhận & thả, cặp đôi tương tác nhiều nhất (reply + mention), top domain (chỉ hostname), top slash commands, top phòng voice và xu hướng theo tháng.
  - Theo dõi chuỗi ngày hoạt động (streak), phân tích theo ngày trong tuần, ngày bùng nổ nhất (best day), và top emoji custom/Unicode của server và từng thành viên.

---

## [2.1.0] — 2026-12-10

### Added
- **Public Server Telemetry Dashboard (`/`)** (`caa21df`, `f68e35f`, `e5dd6ea`, `c5d6dd6`, `74c73ff`):
  - Web dashboard giao diện Pastel Blue & Beige chạy nhúng qua `aiohttp` trên port Wispbyte (`14640`).
  - Lệnh `/dashboard` (alias `/dash`, `/stats`) xem nhanh snapshot và mở link web.
  - Hệ thống `ActivityTracker` + SQLite (`data/dashboard_stats.db`) hỗ trợ quét lịch sử ngược (throttled backward backfill) an toàn rate-limit trên mọi kênh kèm bảng tiến độ realtime.
  - API `/api/recap?year=YYYY`, phân tích khung giờ hoạt động & chronotype (Cú đêm / Dậy sớm / Ban ngày / Buổi tối), phân loại nội dung tin nhắn.
- **Advanced Threaded Modmail** (`cdbafac`, `5ce756a`):
  - Tự tạo Thread riêng cho mỗi user DM, hỗ trợ trả lời trực tiếp, ghi chú nội bộ (`!` / `//`), ẩn danh, nút điều khiển persistent, xuất transcript, block/unblock user và snippet trả lời nhanh (`/modmail`, alias `/mm`).
- **Wispbyte Check-in Reminder & FFmpeg fallback** (`746e203`):
  - Tự động nhắc chủ bot check-in Wispbyte trước mốc 14 ngày không hoạt động.
  - Tự tìm fallback binary `ffmpeg` qua `imageio-ffmpeg` cho tính năng TTS/Voice.

### Changed
- Thống nhất toàn bộ Embed UI qua `utils/ui.py`, loại bỏ emoji thừa, thêm alias cho hầu hết slash command (`4888150`).
- Gỡ tracking `cogs/AFK/afks.json` khỏi Git để deploy không làm mất dữ liệu AFK (`c341b72`).
- Cấu trúc lại layout footer của Dashboard (`7e9262c`).

### Fixed
- Đăng ký trước toàn bộ kênh có thể quét để tổng số kênh tiến độ backfill hiển thị chính xác (`d593108`).
- Sửa lỗi auto-leave kênh voice khi không còn người nghe (`cdbafac`) và nhiều lỗi nhỏ về hiệu năng (`38ab0de`).

---

## [2.0.0] — 2026-05-28 → 2026-06-28

### Added
- Hệ thống ghi nhận & hiển thị kỷ lục **Karuta** cấp server và người dùng kèm link tin nhắn và format mention (`aa9b698`, `a460485`, `7e3e2eb`, `8c1edb6`).
- Khởi tạo bot với `CommandSyncFlags` tường minh (`576eeb0`).

### Fixed
- Khắc phục lỗi vào kênh voice sau khi Discord chuyển sang giao thức **DAVE** bằng gói `dave.py` (`92e5faa`).
- Chỉ tính staff thật (bỏ qua bot) trong lệnh `/serverinfo` (`f6499c2`).
