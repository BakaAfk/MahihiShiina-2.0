## Tóm tắt thay đổi
<!-- Mô tả ngắn gọn bạn đã thêm/sửa/xóa gì và lý do -->

## Phân loại
- [ ] Tính năng mới (`feat`)
- [ ] Sửa lỗi (`fix`)
- [ ] Tái cấu trúc / Dọn code (`refactor`)
- [ ] Tài liệu / Cấu hình / Test (`docs`, `chore`, `test`)

## Checklist trước khi gửi review
- [ ] Đã chạy `py -3.13 -m unittest discover -s tests -v` và toàn bộ test đều pass
- [ ] Đã kiểm tra không commit nhầm `.env`, `data/*.db`, `server_config.json`, `private_ext/` hay token/ID bí mật
- [ ] Mọi truy vấn SQLite nặng hoặc HTTP đồng bộ mới đều chạy qua `await asyncio.to_thread(...)` (không block Discord Event Loop)
- [ ] Đã giải quyết toàn bộ comment review (nếu có) trước khi merge
