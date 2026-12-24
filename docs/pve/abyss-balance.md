# Cân bằng độ khó Tâm Ma Vực sau tầng 50

## Bản áp dụng tháng 12/2026

Mục tiêu mới là dễ hơn bản gốc `7b1c3fd` một chút ở các tầng đầu. Tăng Công và Thủ 1,5% mỗi tầng, điều chỉnh máu riêng cho boss ba đợt và tăng sức mạnh bảy Thiên Kiếp. Băng Tâm vẫn giảm 30% sát thương Bỏng và Độc. Giữ nguyên chi phí và phần thưởng.

Tỷ lệ thắng Auto trung bình trên 12 bộ trang bị thuộc 6 phái, không dùng Đại Hoàn Đan, seed 20261223. Mỗi tầng thử đủ 28 cặp Kiếp hoặc 56 bộ ba từ tầng 70. Bộ iLv 48 +10 chạy 5 trận mỗi bộ và mỗi cặp (1.680 trận/tầng). Bộ Cam iLv 50 +12 có Linh Văn chạy 1 trận mỗi bộ và mỗi tổ hợp (336 hoặc 672 trận/tầng).

| Tầng | Mục tiêu +10 | Đo được +10 | Cam +12 |
| --- | ---: | ---: | ---: |
| 51 | 70% | 71,43% | — |
| 52 | 58% | 58,99% | — |
| 53 | 45% | 44,94% | — |
| 54 | 30% | 32,08% | — |
| 55 | 15% | 16,13% | 100% |
| 56 | 12,6% | 13,15% | — |
| 57 | 10,2% | 9,52% | — |
| 58 | 7,8% | 5,48% | — |
| 59 | 5,4% | 4,46% | — |
| 60 | 3% | 3,15% | 100% |
| 61 | 2,4% | 0,65% | — |
| 65 | 0% | 0/1.680 | 99,40% |
| 70 | 0% | — | 96,28% |
| 75 | 0% | — | 74,85% |
| 80 | 0% | — | 27,68% |
| 90 | 0% | — | 0/672 |
| 100 | 0% | — | 0/672 |

Dấu gạch ngang chỉ tầng chưa đo. Tỷ lệ thực tế phụ thuộc tuần và phái. Chẳng hạn ở tầng 51, cặp Tật Phong và Cuồng Bạo chỉ đạt 30% trên 60 trận +10. Không áp dụng sàn tỷ lệ thắng từng tuần của bản trước. Không khóa tầng theo trang bị.

Chạy từ gốc dự án với `PYTHONPATH=.` để đo lại.

```sh
python tests/sim_abyss.py --trials 5 51 52 53 54 55 56 57 58 59 60 61 65
python tests/sim_abyss.py --upgraded --trials 1 55 60 65 70 75 80 90 100
```

### Reset một lần

Khi khởi tạo PvE trong mùa 2026-12 (UTC+7), migration `abyss-rebalance-2026-12` sao lưu SQLite cạnh file gốc nếu có dữ liệu cần reset. Sau đó hệ thống hủy các trận Vực đang mở, hoàn đúng Linh Lực đã trừ và xóa tiến trình mùa 2026-12 trên mọi server. Người đã hạ boss 50 bắt đầu lại từ tầng 51, có thể nhận lại mốc sau khi vượt. Giữ lịch sử mùa trước, vật phẩm, bảo hiểm Cam và tiến trình Tháp. Bảng `pve_migrations` ghi nhận lần chạy trong cùng giao dịch. Cập nhật sau tháng 12 sẽ bỏ qua reset.

---

## Lưu trữ bản cân bằng cũ e0bc147

Các mục tiêu, ngưỡng và kết quả dưới đây chỉ dùng để đối chiếu lịch sử.

Người chơi vừa hạ boss tầng 50 cần có cơ hội vượt tầng 51 tương đương với cùng bộ trang bị. Tỷ lệ thắng Auto của các tầng thường giảm tuyến tính theo từng đoạn giữa các mốc đã chọn. Tầng hoặc phòng đặc biệt có thể khác nhịp này.

## Mục tiêu đã duyệt

Đo tỷ lệ thắng Auto trung bình **từng tầng** với cùng 12 bộ trang bị iLv 48 +10 ở cấp 50, không dùng Đại Hoàn Đan. Boss 50 là mốc đối chiếu. Các tỷ lệ dưới đây là mục tiêu mô phỏng cho Vực.

| Tầng | Mục tiêu thắng Auto | Mức giảm mỗi tầng từ mốc trước |
| --- | ---: | --- |
| 51 | ≈ 90% | Ngang boss 50, dùng 90% để nội suy |
| 60 | 65% | 25/9 ≈ 2,78 điểm phần trăm |
| 70 | 30% | 3,5 điểm phần trăm |
| 80 | 10% | 2 điểm phần trăm |
| 90 | 0% | 1 điểm phần trăm |
| 100 | 0% | 0 điểm phần trăm |

Với tầng thường nằm giữa hai mốc, lấy tỷ lệ ở mốc đầu trừ mức giảm mỗi tầng nhân với khoảng cách từ mốc đầu. Chỉ làm tròn khi hiển thị. Ví dụ, tầng 59 đạt khoảng 67,78%, tầng 61 đạt 61,5%. Tính trực tiếp từ mốc để sai lệch ở phòng đặc biệt không ảnh hưởng các tầng sau.

Giữ nguyên sáu mốc trong bảng, kể cả khi trùng tầng boss. Xem các tầng boss xen giữa như 55 và 65 là tầng đặc biệt, đánh giá riêng cùng các phòng có cơ chế đặc biệt.

Mục tiêu 0% từ tầng 90 đến 100 áp dụng cho bộ tham chiếu iLv 48 +10. Báo cáo số trận thắng trên tổng số trận mô phỏng. Không ép người chơi thua hay khóa tầng theo trang bị. Dùng thêm bộ đã nâng cấp để kiểm tra độ khó khi bộ tham chiếu không còn thắng được.

## Yêu cầu cân bằng

- **Ở tầng 51–60, tuần khó nhất được thấp hơn mục tiêu từng tầng tối đa 10 điểm phần trăm.** Tính trung bình trên 12 bộ trang bị cho từng tổ hợp Thiên Kiếp. Ở tầng 60, ngay cả cặp khó nhất cũng cần đạt ít nhất 55%.
- **Ở tầng 51–60, từng Lưu Phái được thấp hơn mục tiêu của tầng tối đa 20 điểm phần trăm.** Với mỗi cặp Thiên Kiếp, tính trung bình hai bộ trang bị đại diện cho từng phái. Cả 6 phái đều phải đạt ngưỡng, kể cả khi gặp cặp khắc chế mạnh nhất. Lấy mục tiêu của tầng làm gốc cho cả hai giới hạn. Ở tầng 51, mỗi phái cần đạt ít nhất 70%. Ở tầng 60, mục tiêu 65% tương ứng với mức tối thiểu 45% cho từng phái và 55% cho trung bình cả 6 phái trong cùng tuần.
- **Giảm hiệu lực Thiên Kiếp và giữ cố định trên toàn Vực.** Mỗi Kiếp có một mức hiệu lực riêng, áp dụng như nhau ở mọi tầng, kể cả khi được chọn làm Kiếp thứ ba. Độ khó tăng chủ yếu qua chỉ số quái.
- **Băng Tâm giảm 30% sát thương Bỏng và Độc mà địch nhận.** Người chơi vẫn gây được cả hai trạng thái, cộng dồn và kích hoạt hiệu ứng liên quan. Bỏng vẫn có thể chặn Hút Linh Mộc. Giữ nguyên miễn nhiễm riêng của từng boss và sát thương Bỏng, Độc mà người chơi nhận.

## Cơ chế trước khi cân bằng

[Boss 50](../../game_data/pve/bosses.json) có mục tiêu thắng 75% trong cấu hình. Đây chưa phải tỷ lệ thắng đo được.

[Cấu hình Vực](../../game_data/pve/abyss.json) tăng máu 6,4%, Công và Thủ mỗi chỉ số 3,8% theo từng tầng. [Cách tạo đợt quái](../../pve/abyss.py) áp dụng hệ số ngay từ tầng 51. Tầng 55 và các mốc cách nhau 5 tầng có ba đợt thay vì hai. Từ tầng 70 có thêm Thiên Kiếp thứ ba.

## Kết quả mô phỏng trước khi cân bằng

Tại phiên bản `7b1c3fd`, [12 bộ trang bị thuộc 6 phái](../../tests/test_pve_combat.py) có [chỉ số kỳ vọng cấp 50, iLv 48, cường hóa +10](../../pve/stats.py) thắng boss 50 trong 90,47% trận Auto. Giữ nguyên trang bị và không dùng Đại Hoàn Đan trong mọi phép so sánh.

| Tầng | Tuần 2026-W52 | Trung bình 28 cặp Thiên Kiếp | Tắt Thiên Kiếp |
| --- | ---: | ---: | ---: |
| 51 | 11,53% | 63,92% | 99,94% |
| 52 | 5,00% | 48,61% | 99,83% |
| 53 | 1,08% | 33,08% | 98,92% |
| 54 | 0,19% | 18,92% | 92,64% |
| 55 | 0% | 0,06% | 2,14% |
| 56 | — | — | 52,25% |

**Tầng 51 nhạy với tổ hợp Thiên Kiếp.** Khi chỉ có Tật Phong, tỷ lệ thắng là 85,14%. Khi chỉ có Huyết Khô, tỷ lệ thắng là 64,69%. Ghép cả hai trong tuần 2026-W52, cả 3.600 trận đều vào đợt hai nhưng chỉ 11,53% thắng. Nho Gia thắng 0% trong mẫu này, còn Binh Gia thắng 57,33%.

**Tầng 55 khó đột biến ngay cả khi tắt Thiên Kiếp.** Tổng máu địch từ khoảng 10.300–11.800 ở tầng 54 lên 17.300–20.400 ở tầng 55. Tỷ lệ thắng tăng trở lại khi sang tầng 56.

Đây là mô phỏng với seed bắt đầu từ 20261223, chưa có dữ liệu người chơi thật. Mỗi bộ trang bị chạy 300 trận cho boss 50 và mỗi tầng ở tuần W52, 25 trận cho từng cặp Thiên Kiếp với trọng số bằng nhau. Khi tắt Thiên Kiếp, mỗi bộ chạy 300 trận ở tầng 51, 54, 55 và 100 trận ở tầng 52, 53, 56.

## Cách kiểm chứng

Đo tỷ lệ thắng trung bình với trọng số bằng nhau cho 28 cặp Thiên Kiếp đến tầng 69 và 56 bộ ba từ tầng 70. Khi so sánh tầng 69 với 70, giữ nguyên hai Kiếp đầu của cùng tuần và lần lượt thử từng Kiếp thứ ba có thể xuất hiện. Báo cáo tỷ lệ thắng từng tầng từ 51 đến 100 và chênh lệch với tầng trước. Kiểm tra hai phía của mỗi tầng boss, đặc biệt 54–55–56, 59–60–61 và 69–70–71. Với tầng trên 100, kiểm tra nhịp tăng tiếp nối tại 101 và các mốc boss kế tiếp. Chưa đặt mục tiêu tỷ lệ thắng cụ thể sau tầng 100.

Đối chiếu từng tầng thường với đường nội suy, báo cáo riêng các tầng và phòng đặc biệt. Ở mỗi tầng 51–60, kiểm tra riêng cặp Thiên Kiếp khó nhất trên toàn bộ 12 bộ trang bị và cặp khó nhất của từng phái vì chúng có thể khác nhau. Chạy thêm trận với các seed độc lập cho những tổ hợp sát một trong hai ngưỡng. So sánh chênh lệch giữa phái mạnh nhất và yếu nhất ở từng tổ hợp trước và sau khi cân bằng.

Đối chiếu thêm với trang bị [iLv 50 và cường hóa +12 có Linh Văn](../../game_data/pve/endgame_forge.json) để đo lợi ích của việc nâng đồ. Dùng `aggregate_character_stats` trong [phần tính chỉ số](../../pve/stats.py) với các món đồ hợp lệ. Hàm `build_expected_player_stats` chỉ cho bộ iLv 48 +10 ở cấp 50 và chưa tính Linh Văn.

## Thiết kế

Giữ cách chọn hai Thiên Kiếp tuần ở tầng 51–69 và thêm Kiếp thứ ba từ tầng 70. Đặt mức hiệu lực của từng Kiếp trong [cấu hình Vực](../../game_data/pve/abyss.json). Khi gặp Tật Phong và Huyết Khô, [xử lý chiến đấu](../../pve/combat/engine.py), [Auto](../../pve/combat/ai.py) và [giao diện](../../cogs/PvE/abyss.py) dùng chung mức cộng Tốc và giảm hồi máu ở mọi tầng. Kiểm tra các trận đang lưu để tránh áp dụng hiệu ứng hai lần khi tiếp tục hoặc chuyển đợt.

Với Băng Tâm, bỏ điều kiện chặn khi gây Bỏng và Độc. Giữ nguyên sát thương gốc trong từng hiệu ứng. Khi tính sát thương mỗi lượt lên địch, cộng sát thương Bỏng và Độc sau các hiệu ứng tăng sát thương rồi nhân 0,70 một lần. Ví dụ, 60 sát thương Bỏng và 40 sát thương Độc khiến địch mất 70 HP. Kiểm tra cả khi cộng dồn, làm mới và tiếp tục trận đã lưu. Auto cần tính cả sát thương sau giảm và lợi ích của việc gây Bỏng để chặn hồi máu.

Nội suy hệ số HP giữa các mốc hiệu chỉnh của tầng thường. Tầng boss dùng hệ số riêng. Công tăng 0,2% và Thủ tăng 0,1% mỗi tầng. Sau tầng 100, HP tăng 1,2% mỗi tầng. Ở tầng boss, giảm tải hai đợt tinh anh để giữ cơ chế riêng của boss. Từ tầng 70, tính thêm tác động của Kiếp thứ ba vào chỉ số cơ sở của quái. Kiểm tra cả 69–70–71 để tránh dời bước nhảy sang tầng 71.

Tật Phong cộng 1 Tốc. Thiết Giáp tăng 5% Thủ. Huyết Khô giảm 3% hồi máu. Phản Chấn phản 2% sát thương đánh thường. Cuồng Bạo cộng 1% Công và 1 điểm phần trăm Bạo Kích. Lôi Kiếp gây sát thương bằng 0,5% Sinh Lực tối đa sau mỗi 3 lượt. Hư Vô Giáp cho khiên bằng 2% Sinh Lực tối đa mỗi đợt. Các tỷ lệ thắng là mục tiêu kiểm chứng, không dùng để quyết định kết quả trận đấu.

Riêng trong Vực, khi chuyển đợt, Bản Mệnh Khôi Lỗi của Mặc Gia hồi 65% Sinh Lực tối đa của chính nó, kể cả khi đã vỡ. Điều chỉnh này giúp Mặc Gia đỡ hụt sức ở đợt sau. Khôi Lỗi tạm thời và Khôi Lỗi Thiên Cơ không được sửa.

## Mô phỏng sau cân bằng

Chạy [công cụ mô phỏng](../../tests/sim_abyss.py) từ thư mục gốc trong PowerShell. Thêm `--upgraded` để dùng trang bị Cam iLv 50 +12 có Linh Văn. Có thể tăng `--trials` và đổi `--seed` khi cần kiểm tra lại.

```powershell
$env:PYTHONPATH = "."
py -3.13 -B tests/sim_abyss.py --trials 2 --seed 20261223
```

Bảng dùng 12 bộ tham chiếu và 2 trận cho mỗi bộ trên từng tổ hợp Kiếp, tổng cộng 672 trận mỗi tầng trước tầng 70 và 1.344 trận mỗi tầng từ 70. Đây là mẫu để xem xu hướng chung. Mỗi phái chỉ có 4 trận trên từng tổ hợp trong lượt này nên cần chạy lại các trường hợp có cờ `CHECK` với mẫu lớn hơn. Mức 0% chỉ có nghĩa là không ghi nhận trận thắng trong mẫu.

| Tầng | Mục tiêu (%) | Thắng Auto (%) | So với tầng trước (điểm %) |
| ---: | ---: | ---: | ---: |
| 51 | 90,00 | 90,03 | — |
| 52 | 87,22 | 86,90 | -3,13 |
| 53 | 84,44 | 84,97 | -1,93 |
| 54 | 81,67 | 84,38 | -0,59 |
| 55 | 78,89 | 81,99 | -2,39 |
| 56 | 76,11 | 80,06 | -1,93 |
| 57 | 73,33 | 77,08 | -2,98 |
| 58 | 70,56 | 75,15 | -1,93 |
| 59 | 67,78 | 72,77 | -2,38 |
| 60 | 65,00 | 66,37 | -6,40 |
| 61 | 61,50 | 63,69 | -2,68 |
| 62 | 58,00 | 58,63 | -5,06 |
| 63 | 54,50 | 57,29 | -1,34 |
| 64 | 51,00 | 51,19 | -6,10 |
| 65 | 47,50 | 49,85 | -1,34 |
| 66 | 44,00 | 44,64 | -5,21 |
| 67 | 40,50 | 42,86 | -1,78 |
| 68 | 37,00 | 39,73 | -3,13 |
| 69 | 33,50 | 38,99 | -0,74 |
| 70 | 30,00 | 33,56 | -5,43 |
| 71 | 28,00 | 29,84 | -3,72 |
| 72 | 26,00 | 27,38 | -2,46 |
| 73 | 24,00 | 26,19 | -1,19 |
| 74 | 22,00 | 23,81 | -2,38 |
| 75 | 20,00 | 20,61 | -3,20 |
| 76 | 18,00 | 18,68 | -1,93 |
| 77 | 16,00 | 17,63 | -1,05 |
| 78 | 14,00 | 15,85 | -1,78 |
| 79 | 12,00 | 13,91 | -1,94 |
| 80 | 10,00 | 10,34 | -3,57 |
| 81 | 9,00 | 12,20 | +1,86 |
| 82 | 8,00 | 9,45 | -2,75 |
| 83 | 7,00 | 7,44 | -2,01 |
| 84 | 6,00 | 6,10 | -1,34 |
| 85 | 5,00 | 6,03 | -0,07 |
| 86 | 4,00 | 4,09 | -1,94 |
| 87 | 3,00 | 3,65 | -0,44 |
| 88 | 2,00 | 1,79 | -1,86 |
| 89 | 1,00 | 1,64 | -0,15 |
| 90 | 0,00 | 0,00 | -1,64 |
| 91 | 0,00 | 0,00 | +0,00 |
| 92 | 0,00 | 0,00 | +0,00 |
| 93 | 0,00 | 0,00 | +0,00 |
| 94 | 0,00 | 0,00 | +0,00 |
| 95 | 0,00 | 0,00 | +0,00 |
| 96 | 0,00 | 0,00 | +0,00 |
| 97 | 0,00 | 0,00 | +0,00 |
| 98 | 0,00 | 0,00 | +0,00 |
| 99 | 0,00 | 0,00 | +0,00 |
| 100 | 0,00 | 0,00 | +0,00 |

### Kiểm tra các cặp bất lợi

Với hai bộ Mặc Gia, chạy 500 trận mỗi bộ và mỗi cặp, dùng cùng dãy seed 1478000–1478499 cho từng bộ. Tính tỷ lệ trên 1.000 trận mỗi ô. Mức sàn bằng mục tiêu tầng trừ 20 điểm phần trăm.

| Tầng | Sàn từng phái | Phản Chấn + Lôi Kiếp | Cuồng Bạo + Lôi Kiếp |
| --- | ---: | ---: | ---: |
| 57 | 53,33% | 62,3% | 59,1% |
| 58 | 50,56% | 57,9% | 56,0% |
| 59 | 47,78% | 54,2% | 50,6% |

Các cặp được chọn để kiểm tra sâu sau khi Mặc Gia có tỷ lệ thắng thấp ở cuối đoạn 51–60. Kết quả chưa đủ để khẳng định mọi phái đều đạt sàn trong mọi tuần. Các tầng đặc biệt và biến động ngẫu nhiên có thể làm tỷ lệ thực đo lệch khỏi đường mục tiêu.

Ở từng tầng 51–60, chọn cặp Kiếp có trung bình thấp nhất và cặp Kiếp có một phái yếu nhất từ lượt quét ban đầu. Chạy lại riêng 420 trận cho cặp đầu (35 trận mỗi bộ, seed từ 887121) và 300 trận cho phái ở cặp sau (150 trận mỗi bộ, seed từ 183701). Cả 20 trường hợp kiểm tra lại đạt ngưỡng. Ở tầng 60, Băng Tâm + Hư Vô Giáp đạt 63,33% trên 12 bộ so với sàn 55%. Kiếm Tu gặp Huyết Khô + Lôi Kiếp đạt 56% so với sàn 45%.

Với `--upgraded --trials 1 90 100`, 12 bộ Cam +12 có Linh Văn đạt 100% ở tầng 90 và 94,64% ở tầng 100 (672 trận mỗi tầng). Đây là các bộ đồ sinh theo seed cố định.
