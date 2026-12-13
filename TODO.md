# TODO.md — Kế hoạch & Danh sách công việc

Danh sách theo dõi các đầu việc cần làm, được phân nhóm theo mức độ ưu tiên.

---

## P0 — Ưu tiên cao (Vận hành & Bảo mật)

- [ ] **Upload bộ artifacts `data/maimai/` lên server Wispbyte**:
  - Upload 4 file (`catalog.json`, `ease_B.npy`, `model_arrays.npz`, `demo_b50.json`) vào `data/maimai/` trên host (vì `data/` nằm trong `.gitignore`).
  - Cập nhật cài đặt `requirements.txt` trên Wispbyte (`numpy`, `httpx`, `beautifulsoup4`).
  - Kiểm tra thực tế mức RAM RSS trên panel Wispbyte sau khi gọi `/maimai/api/demo` và `/maimai/api/recommend`.
- [ ] **Bọc HTTPS cho domain Dashboard (Cloudflare Tunnel / Reverse Proxy)**:
  - Hiện tại `DASHBOARD_PUBLIC_URL` mặc định trong `config.py` vẫn là HTTP trần (`http://78.154.103.37:14640`).
  - Cần trỏ domain qua HTTPS trước khi khuyến khích người dùng nhập trực tiếp SEGA ID/Password tại `/maimai` (hoặc hiển thị cảnh báo nếu `location.protocol !== "https:"`).

---

## P1 — Tính năng & Trải nghiệm người dùng

- [ ] **Gắn lối tắt `/maimai` trong Discord**:
  - Thêm nút link `Mở maimai B50 Hub` bên cạnh nút `Mở Server Dashboard` trong lệnh `/dashboard` (`cogs/Utils/dashboard.py`), hoặc thêm slash command `/maimai` riêng.
- [ ] **Hiển thị cảnh báo HTTPS & lỗi artifacts thân thiện trên UI `/maimai`**:
  - Nếu truy cập `/maimai` qua HTTP (không phải `localhost`), hiện banner nhắc người dùng ưu tiên **Upload JSON / Console Script** thay vì nhập mật khẩu SEGA.
  - Khi server trả `503` (chưa upload artifacts), hiện thông báo rõ ràng trên thanh trạng thái model thay vì chỉ log lỗi console.
- [ ] **Cập nhật định kỳ dữ liệu `catalog.json` / `dxdata`**:
  - Tạo quy trình hoặc script nhỏ để cập nhật bài hát mới (CiRCLE PLUS / phiên bản mới) mà không cần chỉnh code server.
- [ ] **Cache kết quả B50 ở phía trình duyệt (`localStorage`)**:
  - Tự lưu lần nạp B50 gần nhất ở trình duyệt của riêng từng người dùng (có nút Xóa) để mở lại `/maimai` không phải upload lại file JSON mỗi lần F5.

---

## P2 — Nợ kỹ thuật (Tech Debt) & Kiểm thử

- [ ] **Thêm bộ test tự động (`tests/` với `pytest`)**:
  - Test hồi quy cho `dashboard/server.py` (CSP header theo route `/`, `/maimai`, `/api/health`).
  - Test cho `dashboard/maimai/` (độ chính xác `_fit_isotonic_decreasing`, tất cả 14 API endpoints, chế độ tắt `MAIMAI_SHARED_SEGA_CACHE`, xử lý graceful `503` khi thiếu artifacts).
- [ ] **Chuẩn hóa lưu trữ các file dữ liệu cũ sang SQLite (`data/`)**:
  - Di chuyển dữ liệu dạng text/JSON rời rạc (`cogs/Some fun tracking cmd/chuitruong.txt`, `cogs/AFK/afks.json`, `KarutaRecord/*.json`, `events/wispbyte_reminder.json`) vào SQLite hoặc thống nhất trong thư mục `data/` để dễ backup một lần.
- [ ] **Chuẩn hóa tên thư mục chứa dấu cách**:
  - Đổi `cogs/Some fun tracking cmd/` thành `cogs/Tracking/` (nhớ cập nhật đường dẫn `TRUONG_COUNTER_FILE` trong `config.py` và di chuyển file `chuitruong.txt` trên Wispbyte trước khi đổi).
- [ ] **Dọn encoding comment/docstring**:
  - Kiểm tra và lưu chuẩn UTF-8 cho các file cũ có comment tiếng Việt bị lệch mã hóa (ví dụ `events/on_voice_state_update.py`, `events/wispbyte_reminder.py`).

---

## Đã hoàn thành gần đây

- [x] Port toàn bộ maimai DX B50 Hub V2 vào `/maimai` chung server `aiohttp` với Dashboard (`2026-12-12`).
- [x] Loại bỏ dependency `scikit-learn` bằng pure-NumPy PAV và chuyển `ease_B.npy` sang C-order `float16` `mmap` tiết kiệm ~150 MB RAM (`2026-12-12`).
- [x] Tắt danh sách cache SEGA server dùng chung mặc định trên web public (`2026-12-12`).
- [x] Xây dựng cấu trúc tài liệu dự án (`CONTEXT.md`, `ARCHITECTURE.md`, `CHANGELOG.md`, `TODO.md`, `.env.example`, `README.md`) (`2026-12-13`).
