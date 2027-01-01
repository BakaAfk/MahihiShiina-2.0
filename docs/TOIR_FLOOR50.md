# TOIR 1.0 — Thử nghiệm boss tầng 50

Mỗi build đánh 300 trận bằng AI với cùng dãy seed 20270101–20270400, không dùng Đại Hoàn Đan. Lượt hạ boss là số lượt người chơi trung bình trong các trận thắng.

Mẫu giả lập khi chưa có thống kê người chơi vừa tới tầng 50. Cấp 50, trang bị tham chiếu V22 iLv48 +10, hệ số phẩm 1,55. Warden, Yuumi và Ghidorah Lv40 đã đột phá một lần. Chỉ số Companion tạm lấy từ JSON, cộng xấp xỉ vào hồ sơ V22 theo hệ số HP và ATK 1,2. Chưa tính Linh Thể, huấn luyện, Story hay lõi.

Đã áp dụng **11.250 HP** theo [quyết định trong #mechanics](https://discord.com/channels/872692134845759508/1582833691426820176/1588602506663956733). Tỷ lệ thắng chung thấp hơn mục tiêu 75% khoảng 1,9 điểm phần trăm. Cổ Cầm (53,0%) và Trọng Kiếm (89,7%) chênh nhau 36,7 điểm. Cần theo dõi riêng hai build này khi có dữ liệu thực tế.

## 8.550 HP trước điều chỉnh

`py -3.13 -c "from scripts.toir_floor50 import simulate; simulate(300, 8550)"`

| Phái | Vũ khí | Phụ khí | Tỉ lệ thắng | Lượt hạ boss trung bình |
|---|---|---|---:|---:|
| kiem_tu | truong_kiem | duong_kiem_ho_lo | 99.7% | 14.44 |
| kiem_tu | trong_kiem | - | 99.7% | 11.31 |
| vo_phu | quyen_sao | duong_kiem_ho_lo | 100.0% | 17.06 |
| vo_phu | song_chuy | - | 97.3% | 14.28 |
| phu_luc | phu_but | phap_an | 100.0% | 13.70 |
| phu_luc | phat_tran | ho_thuan | 100.0% | 16.27 |
| nho_gia | gioi_xich | nhiep_hon_linh | 99.0% | 19.25 |
| nho_gia | co_cam | - | 98.7% | 18.10 |
| binh_gia | truong_thuong | - | 99.0% | 15.51 |
| binh_gia | dai_dao | ho_thuan | 95.7% | 18.72 |
| mac_gia | co_quan_no | khoi_loi_ti | 100.0% | 17.36 |
| mac_gia | thiet_phi_trao | bat_quai_kinh | 100.0% | 15.21 |
| Chung | | | 99.1% | 15.92 |

## 11.250 HP hiện hành

`py -3.13 -m scripts.toir_floor50`

| Phái | Vũ khí | Phụ khí | Tỉ lệ thắng | Lượt hạ boss trung bình |
|---|---|---|---:|---:|
| kiem_tu | truong_kiem | duong_kiem_ho_lo | 82.0% | 19.49 |
| kiem_tu | trong_kiem | - | 89.7% | 15.54 |
| vo_phu | quyen_sao | duong_kiem_ho_lo | 74.7% | 20.44 |
| vo_phu | song_chuy | - | 55.0% | 17.78 |
| phu_luc | phu_but | phap_an | 87.3% | 17.99 |
| phu_luc | phat_tran | ho_thuan | 75.7% | 20.85 |
| nho_gia | gioi_xich | nhiep_hon_linh | 57.7% | 23.95 |
| nho_gia | co_cam | - | 53.0% | 22.97 |
| binh_gia | truong_thuong | - | 72.7% | 20.34 |
| binh_gia | dai_dao | ho_thuan | 84.3% | 25.54 |
| mac_gia | co_quan_no | khoi_loi_ti | 63.0% | 22.54 |
| mac_gia | thiet_phi_trao | bat_quai_kinh | 81.7% | 20.79 |
| Chung | | | 73.1% | 20.52 |

## Tỷ trọng Chiến Lực cuối game

Chạy `py -3.13 -c "from scripts.toir_floor50 import power_report; power_report()"` để tái hiện. Mẫu riêng này gồm 50 bộ trang bị Đỏ iLv50 +15 mỗi phái, cùng seed 0–49, nhân vật Lv50, Linh Thể tối đa, 60 điểm tu luyện và ba Ma trận điều hành vĩnh cửu Lv100. Giả định +40% từ Muôn thú hiệu triệu và +25% từ Chiến hữu tốt nhất. Đo lần lượt khi chưa có đồ, sau khi mặc và sau khi thêm Companion. Các hệ số tương tác được tính cho thành phần thêm sau.

| Phái | Cấp, tu luyện và Linh Thể | Trang bị | Companion |
|---|---:|---:|---:|
| Mục tiêu | 17,5% | 50% | 32,5% |
| kiem_tu | 14.40% | 53.08% | 32.53% |
| vo_phu | 14.86% | 52.45% | 32.70% |
| phu_luc | 14.69% | 52.70% | 32.61% |
| nho_gia | 14.66% | 52.67% | 32.67% |
| binh_gia | 14.84% | 52.47% | 32.68% |
| mac_gia | 14.67% | 52.62% | 32.71% |

Ở cả sáu phái, Companion sát mục tiêu. Trang bị cao hơn 2,45–3,08 điểm phần trăm và phần cơ bản thấp hơn 2,64–3,10 điểm. Giữ nguyên công thức đến khi có mẫu đội hình thực tế. Chiến Lực chưa phản ánh lợi ích của hồi sinh và kết liễu.
