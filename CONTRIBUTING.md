# Quy tắc đóng góp và duyệt Pull Request

**Không push trực tiếp lên `main`.** Mọi thay đổi phải đi qua Pull Request (PR). Thành viên đọc quy tắc này (và [AGENTS.md](./AGENTS.md) nếu dùng công cụ hỗ trợ AI) trước khi triển khai và điền đầy đủ checklist khi mở PR. Reviewer yêu cầu sửa nếu còn vi phạm, kể cả khi CI đã xanh.

## 1. Phạm vi thay đổi

- Mỗi PR giải quyết một mục tiêu. Tách các tính năng độc lập nếu có thể kiểm thử và triển khai riêng.
- Nêu rõ tác động đến người chơi. Thống nhất với maintainer trước khi bỏ lệnh, đổi điều kiện thành tựu, giảm quyền lợi đã nhận hoặc xóa dữ liệu.
- Khi thay đổi hành vi người dùng nhìn thấy, cập nhật `/help`, mô tả lệnh và tài liệu liên quan trong cùng PR.

## 2. Cấu hình qua Discord và Dashboard

**Mọi chỉ số vận hành và cân bằng gameplay phải chỉnh được qua cả slash command và Dashboard `/admin`.** Quy tắc này áp dụng cho giá, phần thưởng, tỉ lệ, hệ số buff, cooldown, ngưỡng mở khóa, bảo hiểm và giới hạn theo lượt hoặc theo ngày.

- Khai báo mặc định trong `DEFAULT_SETTINGS`, quy tắc kiểm tra trong `CONFIG_VALIDATION_RULES`, và **khai báo kiểu dữ liệu trong khối `if TYPE_CHECKING:`** tại [config.py](./config.py). Kiểm tra cả quan hệ giữa các giá trị, chẳng hạn mức tối thiểu không được vượt mức tối đa.
- Dùng chung luồng đọc, ghi và kiểm tra cấu hình. Hai giao diện phải thống nhất về đơn vị, khoảng giá trị, quyền chỉnh sửa và giá trị sau khi lưu. Hỗ trợ `/config reset` cho nhóm cấu hình mới.
- Logic xử lý, giá hiển thị và mô tả buff phải lấy từ cấu hình hiện hành. Không chép lại con số cố định trong cog, embed hoặc JavaScript. Nếu `0` hợp lệ, không dùng `value or default` để đọc giá trị.
- Kiểm tra cả hai chiều. Đổi bằng lệnh rồi kiểm tra Dashboard và hành vi thực tế. Đổi lại trên Dashboard rồi kiểm tra lệnh. Xác nhận giá trị vẫn đúng sau khi tải lại và khi reset.

## 3. Slash command và giao diện

- **Gộp các thao tác cùng chức năng dưới một lệnh gốc** theo mẫu `/id` và `/pathway`. Ví dụ, dùng `/pet roll`, `/pet bag`, `/pet equip`. Tránh tạo lệnh gốc riêng cho từng thao tác hoặc alias chỉ để viết tắt.
- Khi cần thêm lệnh gốc, giải thích vì sao nhóm hiện có không phù hợp và ghi số lệnh gốc trước, sau thay đổi trong PR.
- Dùng tiếng Việt rõ ràng, có dấu. Hạn chế tối đa emoji trong nội dung phản hồi, tiêu đề, nút, log và tài liệu. Chỉ giữ emoji có chức năng cụ thể, chẳng hạn reaction dùng để chọn vai trò. Không dùng emoji làm dấu hiệu duy nhất để phân biệt trạng thái.
- Dùng `Theme`, `make_embed`, `success_embed`, `warning_embed`, `send_error`, `UserLike`, `InteractionLike` trong [utils/ui.py](./utils/ui.py). **Không dùng `disnake.Embed.Empty`** (đã deprecated — dùng `None`). Thông báo lỗi cần cho người dùng biết cách xử lý tiếp theo.

## 4. Nhật ký sự kiện

Ghi các sự kiện quan trọng qua `emit_log()` trong [utils/audit_logger.py](./utils/audit_logger.py). Thông báo trên kênh Discord không thay thế nhật ký.

| Sự kiện | Thông tin cần tra cứu |
|---|---|
| Thay đổi hoặc reset cấu hình | Người thao tác, nguồn Discord/Dashboard, khóa, giá trị cũ và mới đã lọc dữ liệu nhạy cảm |
| Mở khóa hoặc nâng bậc thành tựu | Người nhận, mã thành tựu, bậc cũ và mới, nguồn kích hoạt |
| Cấp, thu hồi hoặc điều chỉnh tiền và vật phẩm | Người thao tác, người nhận, số lượng thay đổi, lý do và mã giao dịch nếu có |
| Thao tác quản trị, xử phạt hoặc lỗi cần can thiệp | Đối tượng, hành động, kết quả và ngữ cảnh cần để xử lý |

- Dùng `category` và `action` ổn định để lọc log. Với giao dịch kinh tế, giữ lịch sử trong sổ giao dịch của hệ thống. Tránh gửi từng giao dịch thường xuyên lên kênh log.
- Chỉ ghi thành công sau khi giao dịch hoàn tất. Nếu gửi log thất bại, ghi nhận lỗi riêng và không thực hiện lại giao dịch đã thành công.
- Không ghi token, mật khẩu, cookie, nội dung riêng tư không cần thiết hoặc toàn bộ payload chưa lọc.

## 5. An toàn dữ liệu, kiến trúc và vận hành

- Không commit `.env`, `server_config.json`, `data/*.db`, `KarutaRecord/`, `private_ext/` hoặc thông tin bí mật.
- Không đưa công cụ dev (`ruff`, `ty`, `pre-commit`, `pytest`, `coverage`) hoặc thư viện nặng (`scikit-learn`, `pandas`, `scipy`) vào `requirements.txt`.
- Kiểm tra quyền ở phía xử lý cho cả lệnh, nút tương tác và API. Với thao tác cá nhân, chỉ cho đúng người dùng xác nhận. Chặn nhận thưởng hoặc trừ tiền hai lần khi bấm lặp.
- Trong async handler, đưa SQLite và HTTP đồng bộ sang `await asyncio.to_thread(...)` để tránh chặn Discord event loop. Dùng `defer()` trước tác vụ lâu và kiểm tra cả nhánh lỗi, hết hạn tương tác.
- Đặt các cập nhật liên quan trong cùng transaction và `self._lock`. Nếu thêm phương thức cho `EconomyDB`, đặt đúng mixin miền nghiệp vụ trong [utils/economy_mixins/](./utils/economy_mixins/) thay vì dồn thêm vào [utils/economy_db.py](./utils/economy_db.py).
- Khi đổi schema, kiểm thử trên cả DB mới và DB dùng schema thật từ `main`. Kiểm tra dữ liệu cũ, thao tác ghi mới và chạy migration lần hai. Ghi rõ cách sao lưu và phục hồi trong PR.

## 6. Chuẩn mã sạch (Clean Code) bắt buộc

Repository áp dụng cơ chế **Clean-Code Ratchet** được ép cứng trên CI thông qua [pyproject.toml](./pyproject.toml), [.prettierrc.json](./.prettierrc.json) và [scripts/check_quality.py](./scripts/check_quality.py):

- **Format Python**: Mọi file thuộc danh sách bảo vệ và **mọi file `.py` được sửa/thêm trong PR** phải chuẩn theo `ruff format` (cấu hình trong [pyproject.toml](./pyproject.toml)).
- **Lint Python**: Phải đạt **0 lỗi** với `ruff check` theo bộ rule trong [pyproject.toml](./pyproject.toml).
- **Type checking (`ty`)**: Mọi module bảo vệ và mọi file `.py` tạo mới phải đạt **0 lỗi mới** trên `ty check` (`Python 3.13`).
- **Format Frontend**: Các file trong `dashboard/static/maimai/` và `docs/pve/sim_v22.mjs` phải khớp [.prettierrc.json](./.prettierrc.json).
- **Cấm lách luật**: Không thêm `# type: ignore`, không thêm `# noqa` trần, không dùng `disnake.Embed.Empty`, không sửa rule trong `pyproject.toml` hoặc `scripts/check_quality.py` để làm xanh CI.
- **Khuyến nghị cài pre-commit hook** để tự kiểm tra ngay khi commit:
  ```bash
  python -m pip install ruff==0.17.8 ty==1.5.0 pre-commit
  pre-commit install
  ```

## 7. Kiểm thử và mở PR

**Viết hoặc cập nhật test trước khi mở PR thay đổi hành vi.** Với bug fix, thêm test tái hiện lỗi trên bản cũ và chạy lại sau khi sửa. Đặt test trong `tests/`, dùng DB tạm và dữ liệu giả. Không dùng dữ liệu production và không chạy `python main.py` để test.

- Bao phủ luồng thành công, trường hợp lỗi, concurrency (nếu có giao dịch/tồn kho) và giá trị biên có liên quan. Với tính năng có xác suất, kiểm soát nguồn ngẫu nhiên để test có thể lặp lại.
- Nếu sửa lệnh hoặc giao diện, kiểm tra cả phản hồi, embed và callback liên quan. Nếu sửa cấu hình hoặc log, kiểm tra giá trị thực sự được áp dụng và sự kiện được ghi đúng một lần.
- Không xóa hoặc làm yếu test chỉ để CI xanh. Khi thay đổi yêu cầu, giải thích test nào được thay thế và cách kiểm tra hành vi mới.
- PR chỉ sửa tài liệu có thể ghi rõ không áp dụng test Python và nêu phần đã kiểm tra, chẳng hạn liên kết hoặc ví dụ lệnh.

### Quy trình Git
1. Cập nhật `main` mới nhất và tạo nhánh làm việc riêng:
   ```bash
   git checkout main
   git pull origin main
   git checkout -b feat/ten-tinh-nang
   ```
   *(Dùng tiền tố `feat/...`, `fix/...`, `refactor/...`, `test/...` hoặc `docs/...`)*
2. Chạy đầy đủ kiểm tra cục bộ bằng Python 3.13 trước khi mở PR có thay đổi mã nguồn:
   ```bash
   python -m compileall -q cogs events utils pve dashboard tests scripts config.py main.py
   python scripts/check_quality.py --base origin/main
   python -m unittest discover -s tests -v
   ```
   *(Nếu chỉnh sửa `dashboard/static/maimai/` hoặc `docs/pve/sim_v22.mjs`, chạy thêm `npx --yes prettier@3.7.4 --check dashboard/static/maimai/app.js dashboard/static/maimai/index.html dashboard/static/maimai/styles.css docs/pve/sim_v22.mjs`.)*
3. Push nhánh lên GitHub và mở **Pull Request** nhắm vào `main`:
   ```bash
   git push -u origin feat/ten-tinh-nang
   ```
4. Điền [mẫu PR](./.github/pull_request_template.md), nêu kết quả kiểm thử thực tế và giải thích những mục không áp dụng. Sau khi sửa theo review, chạy lại kiểm thử liên quan.

## 8. Điều kiện merge

- CI `test` phải xanh trên commit mới nhất. CI tự động kiểm tra: cú pháp (`compileall`), chất lượng mã sạch (`scripts/check_quality.py`: Ruff format, Ruff lint, `ty` type check, hygiene, Prettier), dynamic import module và toàn bộ unit tests. Reviewer kiểm tra thêm quy tắc thiết kế, giao diện, log và an toàn dữ liệu.
- Tác giả xử lý hết các yêu cầu sửa và giải quyết các thảo luận trước khi merge.
- PR của thành viên cần `@BakaAfk` duyệt theo [CODEOWNERS](./.github/CODEOWNERS). Tác giả không tự duyệt PR của mình. Với PR do chính chủ repo mở, cần người khác có quyền review và tuân theo quy tắc bảo vệ nhánh hiện hành.
