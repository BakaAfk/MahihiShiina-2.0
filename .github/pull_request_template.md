## Mục tiêu và tác động

<!-- Nêu vấn đề, thay đổi người dùng sẽ thấy và ảnh hưởng đến tính năng hoặc dữ liệu cũ. -->

## Bằng chứng kiểm thử

<!-- Ghi tên test mới hoặc cập nhật, lệnh đã chạy và kết quả. Nêu các bước để reviewer kiểm tra lại. -->

## Checklist của tác giả

<!-- Đọc CONTRIBUTING.md và AGENTS.md. Chỉ đánh dấu mục đã kiểm tra. Với mục không áp dụng, thay ô chọn bằng “Không áp dụng” và nêu lý do ngắn gọn. -->

- [ ] Đã chạy `python scripts/check_quality.py --base origin/main` (Ruff format/lint, `ty` type check, hygiene) và Prettier (nếu sửa frontend maimai / JS) — **0 lỗi**.
- [ ] Không thêm `# type: ignore`, không thêm `# noqa` trần, không dùng `disnake.Embed.Empty`, không tắt hoặc nới lỏng rule CI.
- [ ] Đã viết hoặc cập nhật test trước khi mở PR, chạy `compileall` và toàn bộ `unittest` trên Python 3.13 (tất cả pass, không xóa/làm yếu test cũ).
- [ ] Mọi chỉ số mới chỉnh được qua lệnh và Dashboard. Đã kiểm tra đồng bộ hai chiều, giá trị biên và reset.
- [ ] Đã gộp các lệnh cùng nhóm. Nếu thêm lệnh gốc, đã ghi lý do và số lượng trước/sau.
- [ ] Đã cập nhật hướng dẫn liên quan, dùng UI chung (`utils/ui.py`) và bỏ emoji trang trí.
- [ ] Đã kiểm tra log sự kiện quan trọng, gồm người thao tác, đối tượng và kết quả. Không lộ dữ liệu nhạy cảm.
- [ ] Đã kiểm tra quyền, thao tác lặp và xử lý lỗi. SQLite và HTTP đồng bộ không chặn event loop; nếu thêm logic EconomyDB, đặt đúng mixin trong `utils/economy_mixins/`.
- [ ] Nếu đổi schema, đã thử DB mới, nâng cấp từ `main`, ghi dữ liệu sau nâng cấp và chạy lại migration. Đã nêu cách phục hồi.
- [ ] Diff không chứa bí mật, dữ liệu runtime hoặc thay đổi ngoài phạm vi.

## Rủi ro và triển khai

<!-- Nêu cấu hình cần đổi, cách sao lưu, phục hồi hoặc phần chưa kiểm thử nếu có. -->
