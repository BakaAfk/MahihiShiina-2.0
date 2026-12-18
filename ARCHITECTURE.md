# ARCHITECTURE.md — Kiến trúc hệ thống MahihiShiina 2.0

Tài liệu mô tả kiến trúc tổng thể, luồng dữ liệu, hợp đồng API và mô hình triển khai của hệ thống.

---

## 1. Sơ đồ kiến trúc tổng thể

```mermaid
flowchart TB
    subgraph Wispbyte["Single Python Process (main.py trên Wispbyte)"]
        BOT["disnake Bot Gateway\n(Cogs + Events)"]
        TRACKER["ActivityTracker\n(Realtime + Throttled Backfill)"]
        MODMAIL["Threaded Modmail Engine\n(events/message_dm.py)"]
        WEB["Embedded aiohttp Web Server\n(dashboard/server.py :14640)"]
        MAI["maimai B50 Engine\n(Lazy-load + Thread Pool)"]

        BOT --> TRACKER
        BOT --> MODMAIL
        BOT --> WEB
        WEB -->|"/" & "/api/*"| ACTDB[("SQLite\ndata/dashboard_stats.db")]
        WEB -->|"/maimai" & "/maimai/api/*"| MAI
        TRACKER --> ACTDB
        MODMAIL --> MMDB[("SQLite\ndata/modmail.db")]
        MAI -->|"mmap_mode='r' float16"| ART[("Artifacts\ndata/maimai/*")]
    end

    DISCORD["Discord API / Users"] <--> BOT
    BROWSER["Trình duyệt người dùng"] <--> WEB
    MAI -.->|"Optional SEGA Sync\n(httpx trong worker thread)"| SEGA["SEGA maimai DX NET\n(INTL / JP)"]
```

---

## 2. Các phân hệ chính

### 2.1. Bot Core & Module Loader (`main.py`, `config.py`)
- Dùng `disnake.ext.commands.Bot` với `Intents.all()` và `CommandSyncFlags.default()`.
- `load_modules("cogs")` và `load_modules("events")` quét `rglob("*.py")`, nạp động qua `importlib.util` và gọi `setup(client)`.
- `config.py` nạp `DEFAULT_SETTINGS`, merge đè bằng `server_config.json` (nếu có) và đồng bộ ra biến toàn cục module.

### 2.2. Activity Telemetry & Historical Backfill (`events/activity_tracker.py`, `utils/activity_db.py`)
- **Realtime tracking**: ghi nhận tin nhắn, loại nội dung (ảnh/video/file/sticker/link/reply/mention/voice msg), tổng số từ/ký tự, emoji custom & Unicode, domain của link (chỉ lấy hostname), reaction, slash command, edit/delete, join/leave, và thời lượng voice + livestream theo từng phòng.
- **Throttled Backward Backfill**: quét lịch sử toàn bộ kênh text/forum/thread bằng cursor theo từng trang với độ trễ `BACKFILL_PAGE_DELAY` (mặc định `1.25s`) để an toàn trước Discord rate-limit, lưu tiến độ vào SQLite để có thể dừng và quét tiếp khi restart.
- **Chính sách riêng tư**: không lưu bất kỳ nội dung tin nhắn, đường dẫn URL chi tiết, hay file đính kèm nào.

### 2.3. Threaded Modmail (`events/message_dm.py`, `cogs/Moderation/modmail.py`, `utils/modmail_db.py`)
- Mỗi người dùng nhắn DM vào bot sẽ mở hoặc tái sử dụng 1 Thread riêng trong `DM_DUMP_CHANNEL_ID`.
- Staff nhắn trực tiếp trong Thread để trả lời DM; tin nhắn bắt đầu bằng `!` hoặc `//` được coi là ghi chú nội bộ không gửi cho user.
- Hỗ trợ nút điều khiển persistent (Đóng ticket, Bật/Tắt ẩn danh, Xuất transcript), chặn/gỡ chặn user (`/modmail block|unblock`), và mẫu câu trả lời nhanh (`/modmail snippet`).

### 2.4. Embedded Web Server (`dashboard/server.py`)
- Khởi chạy bởi `events/web_dashboard.py` khi bot sẵn sàng (`on_ready`), bind theo `SERVER_PORT` / `DASHBOARD_PORT` (mặc định `0.0.0.0:14640`).
- Có cache snapshot trong bộ nhớ (`TTL = 5s`) cho `/api/stats` để tránh truy vấn SQLite liên tục khi nhiều người cùng xem.
- `client_max_size` được đặt ở `6 MB` để hỗ trợ upload file B50 JSON (giới hạn thực tế `5 MB` trong handler).

### 2.5. maimai DX B50 Hub V2 (`dashboard/maimai/`)
- **Hybrid Inference Engine (`recommender.py`)**:
  - **PopReg-EASE^R** trên 6.057 chart lịch sử (từ 320k+ người chơi).
  - **TruncatedSVD + Ridge Projection** & **Bidirectional Skillset-Twin Cold-Start Bridge** cho 1.291 chart mới.
  - **Personalized Skill Curve**: dùng thuật toán PAV 1D bằng pure NumPy (`_fit_isotonic_decreasing`) thay cho `scikit-learn`.
  - **Tối ưu bộ nhớ**: `ease_B.npy` lưu ở dạng C-contiguous `float16` (73.37 MB trên đĩa), đọc bằng `mmap_mode="r"` và chỉ chuyển `float32` cho ~50 dòng B50 đang truy vấn → chỉ tốn ~67 MB RSS khi hoạt động thay vì >220 MB.
- **Các chế độ bổ sung**:
  - `roulette.py`: Random Roulette lọc theo server/level/BPM/tag/trạng thái chơi + Dan Simulator (1st Dan → Ura Kaiden & Custom Dan).
  - `tournament.py`: 1v1 Pool Generator (ABBA Snake Draft) + kiểm tra điểm chống grind (`first_after_pool`) trực tiếp từ SEGA `/record/`.
  - `trainer.py`: Chẩn đoán điểm yếu 19 tag kỹ năng + lộ trình 3 giai đoạn (Warm-up / Core / Push).
  - `sega_fetcher.py` & `sega_cache.py`: Hỗ trợ đăng nhập SEGA ID, Cookie, hoặc tái sử dụng session trong RAM (TTL 30 phút).

### 2.6. Hệ thống PvE RPG — Trấn Yêu Tháp (`pve/`, `cogs/PvE/`, `utils/pve_db.py`, `game_data/pve/`)
- **Tách biệt Pure Logic (`pve/`) & I/O (`utils/pve_db.py`, `cogs/PvE/`)**:
  - Toàn bộ công thức sát thương, thanh hành động 1000 điểm, 24 kỹ năng binh khí, 6 Bản Mệnh Thần Thông, 10 cơ chế Yêu Vương, 30 hook hiệu ứng Set/Unique và AI đều nằm trong `pve/` (chỉ dùng Python stdlib, truyền `random.Random` tường minh, không phụ thuộc `disnake` hay SQLite).
  - Dữ liệu tĩnh nằm trong `game_data/pve/*.json` (commit lên Git, nạp 1 lần qua `functools.lru_cache`, chiếm `< 200 KB` RAM trên Wispbyte).
- **Tính nguyên tử ACID & Concurrency (`utils/pve_db.py`)**:
  - Tạo 8 bảng `pve_*` ngay trong `data/economy.db`, chia sẻ trực tiếp `EconomyDB._lock` và transaction `BEGIN IMMEDIATE` để trừ/cộng Shiina Coin, ghi `transactions`, cộng Tu Vi (`user_cultivation.exp` có nhân `exp_pct` của Khí Vận mà không re-lock), phát Pháp Bảo và trừ Sinh Lực Hung Thú (`MAX(hp - dmg, 0)`) trong cùng 1 transaction.
- **Ngân sách Slash Command & Chống Abuse**:
  - Chỉ đăng ký 11 lệnh top-level (`/nhanvat`, `/nv`, `/phapbao`, `/sanyeu`, `/sy`, `/khieuchien`, `/kc`, `/hungthu`, `/ht`, `/pve`, `/camnang` → tổng toàn bot 87/100 giới hạn Discord).
  - Khóa `asyncio.Lock` theo `(guild_id, user_id)`, lưu phiên đánh Boss (`BattleState.to_dict()`) vào DB để khôi phục qua restart, throttle edit Embed Hung Thú 10s/lần và cổng chống macro **Tâm Ma Khảo Nghiệm**.

---

## 3. Danh sách HTTP Routes

### 3.1. Discord Server Dashboard (`/`)
| Method | Path | Mô tả |
|---|---|---|
| `GET` | `/` | Giao diện Server Telemetry Dashboard (`dashboard/static/index.html`) |
| `GET` | `/static/*` | Tài nguyên tĩnh của Dashboard (`style.css`, `app.js`) |
| `GET` | `/api/health` | Trạng thái bot & timestamp |
| `GET` | `/api/stats` | Snapshot thống kê server, thành viên, biểu đồ, leaderboards, voice live, backfill (cache 5s) |
| `GET` | `/api/recap?year=YYYY` | Thống kê tổng kết năm cho server và từng thành viên (cache 30s) |

### 3.2. maimai DX B50 Hub V2 (`/maimai`)
| Method | Path | Mô tả |
|---|---|---|
| `GET` | `/maimai`, `/maimai/` | Giao diện maimai B50 Hub (`dashboard/static/maimai/index.html`) |
| `GET` | `/maimai/static/*` | Tài nguyên tĩnh của maimai Hub (`styles.css`, `app.js`) |
| `GET` | `/maimai/api/health` | Kiểm tra model sẵn sàng & số lượng chart |
| `GET` | `/maimai/api/meta` | Metadata server, versions, categories, tags, Dan presets, model report |
| `GET` | `/maimai/api/demo` | Chạy gợi ý thử trên `data/maimai/demo_b50.json` |
| `POST` | `/maimai/api/recommend` | Gợi ý B50 từ payload JSON (DXRating `dsht_`, legacy `__dxrt__`, Diving-Fish, SEGA) |
| `POST` | `/maimai/api/recommend/upload` | Upload multipart file JSON B50 (tối đa 5 MB) |
| `GET` | `/maimai/api/chart/{sheet_id}` | Chi tiết chart, tags, scoreability, chart tương đồng |
| `POST` | `/maimai/api/roulette/spin` | Quay random 1–12 chart theo bộ lọc & khóa slot |
| `POST` | `/maimai/api/dan/generate` | Tạo bài thi Dan 4 bài & mô phỏng LIFE gauge |
| `POST` | `/maimai/api/tournament/pool` | Tạo pool 8–16 bài & lịch ABBA Snake Draft 1v1 |
| `POST` | `/maimai/api/tournament/check-scores` | Kiểm tra điểm trực tiếp từ SEGA `/record/` cho giải 1v1 |
| `POST` | `/maimai/api/trainer/plan` | Phân tích kỹ năng & tạo lộ trình luyện 3 giai đoạn |
| `POST` | `/maimai/api/sega/fetch` | Đồng bộ dữ liệu từ SEGA maimai DX NET (INTL / JP) |
| `GET` | `/maimai/api/sega/cache` | Danh sách cache server (trả rỗng khi `MAIMAI_SHARED_SEGA_CACHE` tắt) |
| `DELETE` | `/maimai/api/sega/cache/{cache_key}` | Xóa cache (trả `403` khi `MAIMAI_SHARED_SEGA_CACHE` tắt) |

### 3.3. Admin Portal (`/admin` — Yêu cầu xác thực Admin)
| Method | Path | Mô tả |
|---|---|---|
| `GET` | `/admin`, `/admin/` | Giao diện Admin Portal (`dashboard/static/admin/index.html`) |
| `GET` | `/admin/static/*` | Tài nguyên tĩnh Admin Portal (`admin.css`, `admin.js`) |
| `GET` | `/admin/magic` | Đăng nhập 1 lần qua Magic Link phát từ `/admin login` |
| `GET` | `/admin/auth/discord`, `/admin/auth/callback` | Luồng đăng nhập Discord OAuth2 (tự bật khi cấu hình Client ID/Secret) |
| `POST` | `/api/admin/auth/otp` | Đăng nhập bằng mã OTP 6 số (rate-limit 5 lần/5 phút) |
| `GET` | `/api/admin/me` | Kiểm tra phiên Admin & lấy `csrf_token` |
| `POST` | `/api/admin/logout` | Đăng xuất phiên Admin (yêu cầu `X-CSRF-Token`) |
| `GET` | `/api/admin/discord-meta` | Metadata kênh text/voice, roles, members trực tiếp từ Discord |
| `GET` / `PUT` | `/api/admin/config` | Đọc / cập nhật `server_config.json` (validate + ghi Audit Log) |
| `POST` | `/api/admin/config/reset` | Reset 1 nhóm hoặc toàn bộ cấu hình về mặc định |
| `GET` | `/api/admin/logs`, `/api/admin/logs/stats`, `/api/admin/logs/export` | Truy vấn, thống kê 24h & xuất JSON/CSV từ `data/logs.db` |
| `GET` | `/api/admin/economy/overview` | Thống kê Economy, Top giàu nhất, Shop & giao dịch gần nhất |
| `POST` | `/api/admin/economy/adjust` | Admin cộng/trừ/đặt/reset số dư thành viên (ghi Audit Log) |
| `POST` / `DELETE` | `/api/admin/economy/shop[/{item_id}]` | Thêm / xóa Role thưởng & vật phẩm Shop |

---

## 4. Lưu trữ dữ liệu (Persistence Map)

| Dữ liệu | Vị trí | Định dạng | Git |
|---|---|---|---|
| Telemetry server & backfill | `data/dashboard_stats.db` | SQLite | Ignored |
| Economy, Shop, Casino & PvE RPG (`pve_*`) | `data/economy.db` | SQLite (ACID, WAL) | Ignored |
| Cấu hình dữ liệu tĩnh PvE Trấn Yêu Tháp | `game_data/pve/*.json` | JSON (14 files) | Tracked |
| Admin Audit Logs & Sessions | `data/logs.db` | SQLite (Admin Only) | Ignored |
| Modmail tickets & snippets | `data/modmail.db` | SQLite | Ignored |
| maimai ML artifacts | `data/maimai/{catalog.json,ease_B.npy,model_arrays.npz,demo_b50.json}` | JSON / NPY / NPZ | Ignored |
| SEGA session cookies | RAM (`dashboard/maimai/sega_cache.py`, TTL 30m) | Ephemeral dict | Không lưu đĩa |
| Server runtime config | `server_config.json` | JSON | Ignored |
| AFK users | `cogs/AFK/afks.json` | JSON | Ignored |
| Karuta records | `KarutaRecord/{server,user}.json` | JSON | Ignored |
| Đếm từ khóa trường | `cogs/Some fun tracking cmd/chuitruong.txt` | Plain text | Ignored |
| Nhắc check-in Wispbyte | `events/wispbyte_reminder.json` | JSON | Ignored |

---

## 5. Bảo mật & Hạ tầng

- **HTTP Security Headers** (`dashboard/server.py`):
  - `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`.
  - `Content-Security-Policy`: `script-src 'self'`; `img-src` chỉ cho Discord CDN ở `/` và mở thêm `https://dp4p6x0xfi5o9.cloudfront.net` riêng cho `/maimai`.
- **Lưu ý HTTPS khi dùng SEGA ID Fetch**:
  - Nếu truy cập trực tiếp qua IP:port HTTP trần (`http://<ip>:14640/maimai`), trình duyệt sẽ gửi dữ liệu không mã hóa → nên dùng **Upload JSON / DXRating / Console Script** cho tới khi bọc HTTPS (Cloudflare Proxy / Tunnel / Reverse Proxy).
