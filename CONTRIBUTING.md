# Hướng dẫn đóng góp & Quy trình Merge

Nhánh `main` được bảo vệ nghiêm ngặt: **không push trực tiếp lên `main`**. Mọi thay đổi phải đi qua **Pull Request**, vượt qua **CI (`test`)** và được **`@BakaAfk` duyệt (`Approve`)** trước khi merge.

## 1. Quy trình làm việc chuẩn
1. Cập nhật `main` mới nhất và tạo nhánh làm việc riêng:
   ```bash
   git checkout main
   git pull origin main
   git checkout -b feat/ten-tinh-nang
   ```
   *(Dùng tiền tố `feat/...`, `fix/...`, `refactor/...`, `test/...` hoặc `docs/...`)*
2. Viết code và chạy kiểm tra cục bộ trước khi commit:
   ```bash
   python -m compileall -q cogs events utils dashboard tests config.py main.py
   python -m unittest discover -s tests -v
   ```
3. Push nhánh lên GitHub và mở **Pull Request** nhắm vào `main`:
   ```bash
   git push -u origin feat/ten-tinh-nang
   ```
4. Đợi GitHub Actions CI (`test`) chạy xanh và chờ `@BakaAfk` review + resolve hết các comment trước khi merge.

## 2. Quy tắc bắt buộc
- **Không commit file runtime/bí mật:** `.env`, `server_config.json`, `data/*.db`, `KarutaRecord/`, `private_ext/`.
- **Không block Discord Event Loop:** Mọi thao tác SQLite (`economy_db`, `activity_db`, `log_db`, `modmail_db`) hoặc HTTP đồng bộ trong async handler phải bọc qua `await asyncio.to_thread(...)`.
- **Giữ chuẩn UI Discord:** Sử dụng `Theme`, `make_embed`, `success_embed`, `warning_embed`, `send_error` từ `utils/ui.py`.
