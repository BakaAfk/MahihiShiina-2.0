# CONTEXT.md — MahihiShiina 2.0

Tài liệu ngữ cảnh chuẩn (Single Source of Truth) cho lập trình viên và AI assistant khi đọc, sửa hoặc mở rộng dự án **MahihiShiina 2.0**.

---

## 1. Tổng quan dự án

**MahihiShiina 2.0** là một hệ thống chạy trong **một process Python duy nhất** (thiết kế cho host Wispbyte / Pterodactyl Free Tier), kết hợp 3 thành phần chính:

1. **Discord Bot (`disnake`)**: quản trị server, Modmail dạng Thread, voice/TTS (hỗ trợ giao thức DAVE), minigame, Karuta record tracking, AFK, và nhắc check-in Wispbyte.
2. **Public Server Telemetry Dashboard (`/`)**: web dashboard `aiohttp` nhúng chung trong bot, đọc dữ liệu tổng hợp từ SQLite (`data/dashboard_stats.db`) kết hợp trạng thái realtime của server Discord (online, voice live, backfill progress, yearly recap).
3. **maimai DX B50 Hub V2 (`/maimai`)**: hệ thống gợi ý chart maimai DX (Hybrid PopReg-EASE^R + Cold-Start Bridge), Roulette/Dan Simulator, Tournament 1v1, Skillset Trainer và SEGA DX NET Fetcher, được nhúng chung vào cùng server `aiohttp` và tối ưu RAM cho Wispbyte.

---

## 2. Cấu trúc thư mục

```text
bot sech ver 2.0/
├── main.py                      # Entry point: khởi tạo Bot, tự động load cogs/ & events/
├── config.py                    # Cấu hình mặc định + load/save server_config.json
├── requirements.txt             # Dependencies runtime tối giản (không cài sklearn/pandas)
├── .env                         # Biến môi trường bí mật (gitignored — xem .env.example)
├── .env.example                 # Mẫu biến môi trường hỗ trợ
├── README.md                    # Giới thiệu, cài đặt nhanh & hướng dẫn deploy
├── AGENTS.md                    # Quy ước bắt buộc cho collaborator & AI coding agents
├── CONTRIBUTING.md              # Quy tắc đóng góp, chuẩn code sạch & duyệt PR
├── CONTEXT.md                   # (File này) Ngữ cảnh dự án, quy ước & ràng buộc vận hành
├── ARCHITECTURE.md              # Kiến trúc hệ thống, API routes, DB & bảo mật
├── CHANGELOG.md                 # Lịch sử thay đổi theo mốc thời gian / git history
├── TODO.md                      # Danh sách việc cần làm, ý tưởng & nợ kỹ thuật
├── pyproject.toml               # Cấu hình chuẩn Ruff (format/lint) & ty (type check)
├── .prettierrc.json             # Cấu hình Prettier cho frontend maimai & sim_v22.mjs
├── .editorconfig                # Quy ước encoding/indent thống nhất cho mọi IDE
├── .pre-commit-config.yaml      # Git hook kiểm tra tự động trước khi commit
├── scripts/
│   └── check_quality.py         # Cổng kiểm tra chất lượng mã sạch (local & CI)
│
├── cogs/                        # Slash commands nhóm theo chức năng (tự load qua setup(bot))
│   ├── AFK/                     # /afk, /afklist, /removeafk (/unafk)
│   ├── Casino/                  # PvE (/blackjack, /slots, /taixiu, /coinflip, /dice, /mines) & PvP (/duel, /rr, /taixiu_pvp)
│   ├── Economy/                 # /balance, /daily, /work, /deposit, /withdraw, /pay, /rob, /richest, /history, /eco_admin, /shop, /inventory, /khivan, /dotpha, /pathway, /story, /pet, /id
│   ├── PvE/                     # Trấn Yêu Tháp RPG: /pve (nhanvat|sanyeu|khieuchien|thap|top|nhiemvu|conghien|luyenche|huongdan|caidat|admin), /phapbao, /hungthu
│   ├── Minigame/                # /tok (tích hợp cược Economy), /forceend (/endtok) — Tower of Karma
│   ├── Moderation/              # /ban, /unban, /banlist, /kick, /mute, /unmute, /clear, /comm, /modmail (/mm)
│   ├── Some fun tracking cmd/   # /count, /top (/lb), /record (/rec) — Chửi trường & Karuta
│   ├── Utils/                   # /help, /ping, /load, /info, /serverinfo, /userinfo, /dashboard, /config, /admin, /setnick, /convert, /random
│   └── Voicechat/               # /voicejoin (/join), /voiceleave (/leave, /dc), /tts (/say)
│
├── events/                      # Event listeners & background tasks (tự load qua setup(bot))
│   ├── activity_tracker.py      # Ghi nhận telemetry realtime + backward backfill an toàn rate-limit
│   ├── economy_activity.py      # Thưởng coin realtime theo Chat, Voice (chống AFK), Reaction
│   ├── server_logger.py         # Log đầy đủ sự kiện server (join/leave/ban/voice/channel/role/bulk/error) + dọn log định kỳ
│   ├── web_dashboard.py         # Khởi chạy / dọn dẹp DashboardServer cùng vòng đời bot
│   ├── message_dm.py            # Engine Threaded Modmail (DM <-> Staff Thread + nút bấm persistent)
│   ├── karuta_filter.py         # Tự động lọc kỷ lục Karuta từ tin nhắn bot Karuta
│   ├── member_count.py          # Tự động cập nhật kênh đếm online/idle/dnd/offline
│   ├── message_filter.py        # Đếm từ khóa "chửi trường"
│   ├── message_hex.py           # Tự động giải mã chuỗi hex trong HEX_CHANNEL_ID
│   ├── message_poketwo.py       # Tự động ping role khi Poketwo spawn
│   ├── message_delete.py        # Log tin nhắn bị xóa
│   ├── on_message_edit.py       # Log tin nhắn bị sửa
│   ├── on_user_update.py        # Log đổi role/nickname/avatar
│   ├── on_voice_state_update.py # Tự rời voice khi không còn người nghe
│   └── wispbyte_reminder.py     # Nhắc chủ bot check-in Wispbyte trước mốc 14 ngày
│
├── pve/                         # Pure Game & Combat Engine của Trấn Yêu Tháp (không phụ thuộc disnake/SQLite)
│   ├── constants.py, data.py    # Hằng số, nạp & validate dữ liệu tĩnh từ game_data/pve/*.json (lru_cache)
│   ├── progression.py, stats.py # Tu Vi -> Cấp (trần theo Cảnh Giới), hồi Linh Lực, gộp chỉ số 7 ô & Chiến Lực
│   ├── items.py, loot.py, forge.py # Sinh Pháp Bảo, bảng rơi, Bảo hiểm Cam 80, Cường Hóa +15, Kế Thừa, Tẩy Luyện, Hoán Hình
│   ├── world.py, raid.py, quests.py, captcha.py # Mở tầng tháp, co giãn HP Hung Thú, Nhiệm Vụ Tông Môn, Tâm Ma Khảo Nghiệm
│   └── combat/                  # Combat Engine 1000-gauge, 16 Chủ Khí + 8 Phụ Khí, 6 Thần Thông, 10 Boss, 30 hook Set/Unique, AI
│
├── game_data/pve/               # 14 file cấu hình JSON dữ liệu game tĩnh (commit lên Git, không bị gitignore như data/)
│
├── utils/                       # Module dùng chung
│   ├── activity_db.py           # SQLite store cho Dashboard & Yearly Recap (chỉ lưu số liệu tổng hợp)
│   ├── economy_db.py            # SQLite store ACID lõi (EconomyDB) lắp ráp các mixin nghiệp vụ (data/economy.db)
│   ├── economy_mixins/          # Các domain mixin của EconomyDB: common, casino, shop, cultivation, cccd, pathway, stories, pets
│   ├── story_data.py            # Pure Python definitions & math cho 5 Câu Chuyện ẩn ORV (/story)
│   ├── story_pet_data.py        # Pure Python definitions & math cho 20 Linh Thú Đồng Hành (/pet)
│   ├── pve_db.py                # SQLite repository ACID cho Trấn Yêu Tháp (dùng chung lock & transaction với EconomyDB)
│   ├── pve_ui.py, pve_guide.py  # Helper Embed/View, khóa asyncio theo user, Tâm Ma Khảo Nghiệm & Cẩm Nang 7 Tab
│   ├── log_db.py                # SQLite store Admin-only cho Audit Logs & Admin Sessions (data/logs.db)
│   ├── audit_logger.py          # Dịch vụ logging tập trung (tôn trọng LOG_EXEMPT_CHANNEL_IDS & LOG_EXEMPT_USER_IDS)
│   ├── modmail_db.py            # SQLite store cho Modmail tickets, blocks, snippets, transcripts
│   └── ui.py                    # Bộ helper Embed & View đồng nhất (không emoji thừa)
│
├── dashboard/                   # Web server nhúng (aiohttp.web)
│   ├── server.py                # DashboardServer: route /, /api/*, CSP middleware, mount /maimai & /admin
│   ├── admin_auth.py            # Hybrid Admin Auth (Discord OAuth2 + Discord OTP/Magic Link + CSRF + Rate Limit)
│   ├── admin_routes.py          # API quản trị /admin & /api/admin/* (Config, Logs, Economy, Shop)
│   ├── maimai/                  # Backend maimai DX B50 Hub V2 (aiohttp + pure NumPy)
│   │   ├── routes.py            # 14 handler /maimai/api/* + lazy-load + asyncio.to_thread
│   │   ├── recommender.py       # MaimaiRecommenderV2 (mmap float16 ease_B + pure-NumPy PAV)
│   │   ├── roulette.py          # Random Roulette & Dan Simulator
│   │   ├── tournament.py        # Tournament 1v1 (ABBA Snake Draft + live SEGA verify)
│   │   ├── trainer.py           # Skillset Trainer (3-stage progression ladder)
│   │   ├── sega_fetcher.py      # Fetcher SEGA maimai DX NET (INTL / JP)
│   │   └── sega_cache.py        # Watermark cache & ephemeral RAM session (TTL 30m)
│   └── static/                  # Frontend tĩnh (vanilla HTML/CSS/JS, không bước build)
│       ├── index.html, style.css, app.js    # Server Dashboard UI (/)
│       └── maimai/                          # maimai B50 Hub UI (/maimai)
│           └── index.html, styles.css, app.js
│
├── data/                        # Dữ liệu runtime (GITIGNORED — upload/tự sinh trên host)
│   ├── dashboard_stats.db       # SQLite telemetry & backfill state
│   ├── modmail.db               # SQLite Modmail
│   └── maimai/                  # Artifacts runtime cho /maimai (~83.6 MB)
│       ├── catalog.json         # Metadata 7.348 charts (8.56 MB)
│       ├── ease_B.npy           # Ma trận EASE^R 6057x6057 C-order float16 (73.37 MB)
│       ├── model_arrays.npz     # Embeddings SVD/skillset/twins (1.72 MB)
│       ├── demo_b50.json        # Dữ liệu B50 mẫu (3 KB)
│       └── sega_cache/          # Cache SEGA cục bộ (nếu bật)
│
└── KarutaRecord/                # Dữ liệu kỷ lục Karuta dạng JSON (gitignored)
```

---

## 3. Ràng buộc kỹ thuật & Quy ước bắt buộc

Khi sửa đổi hoặc thêm tính năng, **phải giữ vững các nguyên tắc sau**:

1. **Không block Discord Event Loop**:
   - Mọi truy vấn SQLite nặng (`activity_db.py`), suy luận ML (`dashboard/maimai/*`), và gọi HTTP đồng bộ (`httpx.Client` trong `sega_fetcher.py`) **bắt buộc** chạy qua `await asyncio.to_thread(...)`.
2. **Tiết kiệm RAM tuyệt đối (Wispbyte Free Tier)**:
   - Không nạp `ease_B.npy` thành `float32` toàn phần trong RAM; luôn giữ định dạng **C-contiguous `float16`** + `np.load(..., mmap_mode="r")` và chỉ cast ~50 dòng active mỗi request.
   - Không đưa `scikit-learn`, `scipy`, `pandas`, `pyarrow`, `fastapi`, `uvicorn` vào `requirements.txt`. Thuật toán isotonic regression đã được cài bằng pure NumPy PAV (`_fit_isotonic_decreasing`).
   - Giữ cơ chế **lazy-load** trong `dashboard/maimai/routes.py` để bot khởi động nhanh và không crash nếu server chưa có `data/maimai/`.
3. **Bảo mật & Quyền riêng tư**:
   - `utils/activity_db.py` **tuyệt đối không lưu nội dung tin nhắn, full URL, file đính kèm, hay nội dung DM** — chỉ lưu bộ đếm tổng hợp an toàn công khai.
   - `dashboard/server.py` giữ `Content-Security-Policy` chặt (`script-src 'self'`, không inline event handler); chỉ mở thêm `https://dp4p6x0xfi5o9.cloudfront.net` trong `img-src` cho prefix `/maimai`.
   - `MAIMAI_SHARED_SEGA_CACHE` mặc định **tắt** trên web public để người dùng không thấy/xóa cache SEGA của nhau. Mật khẩu và cookie SEGA **không bao giờ** ghi xuống đĩa hay log.
4. **Cơ chế tự động load module**:
   - `main.py` duyệt đệ quy mọi file `*.py` trong `cogs/` và `events/` và gọi hàm `setup(client)`. Không cần đăng ký thủ công ở `main.py`.
5. **Dữ liệu runtime không commit lên Git**:
   - `data/`, `KarutaRecord/`, `server_config.json`, `cogs/AFK/afks.json`, `events/wispbyte_reminder.json`, `cogs/**/chuitruong.txt` đều nằm trong `.gitignore` để thao tác `git pull` / deploy từ GitHub không ghi đè dữ liệu đang chạy trên Wispbyte.
6. **Đồng bộ UI Discord**:
   - Sử dụng `utils/ui.py` (`Theme`, `make_embed`, `success_embed`, `warning_embed`, `send_error`, `UserLike`, `InteractionLike`) cho mọi slash command mới để giữ phong cách embed thống nhất, sạch, không lạm dụng emoji và không dùng `disnake.Embed.Empty`.
7. **Bảo toàn chuẩn mã sạch (Clean-Code Gate)**:
   - Mọi PR phải vượt qua `python scripts/check_quality.py --base origin/main` (Ruff format, Ruff lint theo `pyproject.toml`, `ty` type check, hygiene và Prettier). Không thêm `# type: ignore` hoặc `# noqa` trần; xem chi tiết tại `CONTRIBUTING.md` và `AGENTS.md`.

---

## 4. Biến môi trường & Cấu hình

- **Bí mật / Hạ tầng** (đặt trong `.env` hoặc tab Startup/Env của Wispbyte — xem `.env.example`):
  - `DISCORD_TOKEN` *(bắt buộc)*: Token bot Discord.
  - `SERVER_PORT` / `DASHBOARD_PORT`: Port HTTP web server (Wispbyte tự cấp qua `SERVER_PORT`, mặc định `14640`).
  - `DASHBOARD_HOST`: Địa chỉ bind (mặc định `0.0.0.0`).
  - `MAIMAI_ARTIFACTS_DIR`: Đường dẫn chứa artifacts maimai (mặc định `data/maimai`).
  - `MAIMAI_SHARED_SEGA_CACHE`: Đặt `1`/`true` chỉ khi chạy local cá nhân và muốn hiện danh sách cache SEGA dùng chung.
- **Cấu hình theo Server** (`config.py` + `server_config.json`):
  - Có thể xem/chỉnh trực tiếp trong Discord bằng `/config show`, `/config channel`, `/config role`, `/config reset`.
  - Các ID bảo mật cố định hoặc nạp từ `.env` / `private_ext/` (`OWNER_ID`, `LOG_EXEMPT_CHANNEL_IDS`, `LOG_EXEMPT_USER_IDS`) không cho sửa qua lệnh hay Dashboard.
