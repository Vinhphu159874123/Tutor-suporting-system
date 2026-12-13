# Đo lại FastAPI và HPA sau tối ưu SQLAlchemy

13/12/2026 · RKE2 trên AWS Sydney · PostgreSQL qua Supavisor Singapore

## Backend được đo

Bản sao dùng image `061d7ca` gắn ba file từ cùng thay đổi trong Git gồm `backend/app/core/database.py`, `backend/app/main.py` và `backend/app/api/websocket_api.py`. Đặt AUTOCOMMIT tại engine asyncpg, giữ kiểm tra kết nối trước khi dùng, pool 4 + 1 mỗi tiến trình. WebSocket trả kết nối về pool sau từng thao tác DB. Một worker mỗi pod, request CPU 100m, RAM 192 MiB. Không đổi loại EC2.

Trong container thử, 5 test WebSocket/Redis đạt. Kiểm tra trên bảng tạm xác nhận lệnh ghi tự lưu vẫn còn sau rollback ở mức SQLAlchemy, transaction SQL mở bằng BEGIN được hoàn tác bằng ROLLBACK và kết nối mới hoạt động sau invalidate. AUTOCOMMIT không bảo đảm tính nguyên tử cho chuỗi lệnh ghi riêng lẻ. Chưa kiểm tra toàn bộ API ghi hoặc sự cố mạng thực.

Dùng [cùng ba API GET, vai trò và cách tính](benchmark-scaling.md#cách-đo-api) như đợt trước. Redis riêng, database dùng chung. HTTP nội bộ qua ClusterIP, mỗi client đợi phản hồi rồi gửi tiếp. Một lượt mỗi cấu hình. RPS tính theo HTTP 200 trên thời gian thực kể cả chờ phản hồi cuối. Loại login và pha khởi động. Các số dưới đây chỉ so sánh trong từng bảng.

## Replica cố định

Làm nóng 12 client trong 12 giây rồi chạy 24 client trong 45 giây, theo thứ tự 2 → 4 → 6.

| Pod | HTTP 200 | Giây thực | RPS | p50 ms | p95 ms | p99 ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 749 | 47,28 | 15,84 | 1.413,8 | 2.625,6 | 2.921,1 |
| 4 | 1.377 | 46,39 | 29,68 | 764,1 | 1.278,0 | 1.475,2 |
| 6 | 1.646 | 45,68 | 36,03 | 586,4 | 1.093,7 | 1.441,8 |

3.772/3.772 HTTP 200. Từ 2 lên 4 pod tăng khoảng 87% RPS. Từ 4 lên 6 tăng thêm 21,4% trong khi số pod tăng 50%. 4 pod hiệu quả hơn tính theo RPS mỗi pod, 6 pod có p95 thấp nhất.

## HPA

Mỗi lượt bắt đầu với 2 pod, 6 client trong 15 giây rồi 24 client trong 100 giây. Thống kê pha 24 client gồm cả thời gian chờ scale. HPA 2–6 pod, ổn định tăng 30 giây, giảm 180 giây, tối đa +2 hoặc −1 pod mỗi 60 giây. Mức CPU là phần trăm của request 100m. Mỗi lượt tạo HPA mới khi cần, theo thứ tự trong bảng.

| HPA | Pod Ready | HTTP 200 | Giây thực | RPS | p50 ms | p95 ms | p99 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Tắt | 2 | 1.713 | 101,80 | 16,83 | 1.391 | 2.324,1 | 2.571,1 |
| 70% | 2 | 1.734 | 102,04 | 16,99 | 1.371 | 2.324,8 | 2.571,3 |
| 40% | 2 → 3 | 2.010 | 101,43 | 19,82 | 1.083,4 | 2.182,4 | 2.464,1 |
| 25% | 2 → 3 → 5 | 1.858 | 100,96 | 18,40 | 1.073,5 | 2.602 | 3.023 |

7.315/7.315 HTTP 200. Chọn 40% cho backend vì đạt RPS cao nhất và p95 thấp nhất trong bảng. So với tắt HPA, throughput tăng 17,8% và p95 giảm 6,1%. Event tăng lên 3 pod lúc 13:06:09 UTC, khoảng 55 giây sau khi tăng tải. Với 25%, HPA yêu cầu 3 rồi 5 pod sau khoảng 25 và 85 giây. Chỉ quan sát thấy 5 pod Ready gần cuối bài nên không thể kết luận 5 pod chạy ổn định sẽ chậm hơn 3 pod. Chưa đo lại scale-down hoặc ASG trong đợt này.

## Gợi ý CV

Benchmarked FastAPI on RKE2 at 24 concurrent clients, increasing throughput from 15.84 to 36.03 requests/s and reducing p95 latency from 2.63 s to 1.09 s by scaling from 2 to 6 pods.

Đây là kết quả thử tải nội bộ, chưa đo công suất tối đa. Không cộng mức tăng của hai bảng.
