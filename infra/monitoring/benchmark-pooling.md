# Benchmark 0 — Tái sử dụng kết nối PostgreSQL

Ngày 13/12/2026, đo FastAPI từ cùng một pod ở Sydney tới Supavisor session mode ở Singapore (cổng 5432). So sánh code trong image `061d7ca` với bản dùng SQLAlchemy async pool. Mỗi bản chạy trong tiến trình Python riêng, gọi app qua HTTPX ASGITransport. Phép đo bao gồm việc xử lý request và đóng session, bỏ qua trình duyệt, NLB, Traefik và Gunicorn.

## Kết quả sau khi làm nóng

| Client đồng thời | Cấu hình | HTTP 200 | Kết nối DB mở mới | Request thành công/s | p50 (ms) | p95 (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | NullPool | 12/12 | 12 | 0,74 | 1.254,3 | 1.543,3 |
| 1 | Có pool | 12/12 | 0 | 1,31 | 668,6 | 955,6 |
| 4 | NullPool | 48/48 | 48 | 2,95 | 1.264,0 | 1.559,6 |
| 4 | Có pool | 48/48 | 0 | 5,25 | 667,5 | 954,1 |

Với 4 client, p50 giảm 47,2%, p95 giảm 38,8% và throughput tăng khoảng 78%. Đây là một lượt đo nhỏ trên một pod, chưa đo công suất tối đa hoặc độ trễ qua NLB.

## Cách đo

- Đăng nhập một lần bằng tài khoản mẫu sinh viên. Luân phiên ba GET dưới `/api/v1` gồm `auth/me`, `notifications/unread-count`, `courses/my-courses`.
- Với mỗi mức đồng thời, làm nóng 3 request/client, sau đó đo 12 request/client. Mỗi client chờ phản hồi rồi gửi ngay request kế tiếp. Các client dùng chung tài khoản nên cache có thể ảnh hưởng kết quả.
- Đếm sự kiện SQLAlchemy `connect` trong khoảng đo. Số 0 nghĩa là tận dụng lại kết nối từ bước làm nóng. Đo thời gian bằng đồng hồ monotonic, lấy p50 theo trung vị và p95 theo nearest rank.
- Bản có pool giữ tối đa 4 kết nối thường trực sau khi có tải, cho phép thêm 1 khi cần, đợi tối đa 5 giây để lấy kết nối và kiểm tra kết nối trước khi dùng. Mỗi tiến trình có pool riêng. Với 6 pod và 1 worker/pod, ngân sách tối đa là 30 phiên cho backend khi chạy ổn định.
