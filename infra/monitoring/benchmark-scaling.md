# Benchmark scaling của Tutor trên AWS

Xem [đợt đo mới sau tối ưu SQLAlchemy](benchmark-optimized.md) cho kết quả 2/4/6 pod và quyết định chọn HPA 40%. Các số liệu dưới đây thuộc đợt trước.

Ngày 13/12/2026 · RKE2 v1.37.3+rke2r1 · AWS Sydney · tất cả mốc giờ bên dưới dùng UTC.

## Cách đo API

- Chạy bản sao `bench-api` trong namespace `tutor`, dùng Service ClusterIP và Redis riêng. Chỉ xếp backend và Redis thử trên hai worker ban đầu. Pod gửi tải nằm trên control plane. Không thay HPA hoặc chuyển traffic website sang bản thử.
- Image `vinhphu113/tutor-backend:061d7ca` có gắn ba file local `app/core/database.py`, `app/api/websocket_api.py`, `app/main.py` qua ConfigMap. Có [pool kết nối](benchmark-pooling.md) SQLAlchemy async 4 + 1 mỗi tiến trình, một worker/pod. Database dùng chung qua Supavisor ở Singapore. Một pod backend request 100m CPU và 192 MiB RAM, giới hạn RAM 384 MiB.
- HTTPX đăng nhập ba tài khoản mẫu sinh viên, gia sư, điều phối viên. Mỗi client giữ một vai trò và luân phiên GET `/api/v1/auth/me`, `/api/v1/notifications/unread-count`, `/api/v1/courses/my-courses`. Không tái sử dụng kết nối HTTP để Service có thể phân phối từng request. Không tính login.
- Mỗi client đợi phản hồi rồi gửi tiếp. Cố định số client đồng thời nên cấu hình nhanh hơn sẽ nhận nhiều request hơn. RPS = số HTTP 200 chia thời gian thực, gồm cả lúc đợi các request cuối hoàn tất. p50 là trung vị, p95 và p99 lấy theo thứ hạng làm tròn lên của các phản hồi 200. Ví dụ p95 1.600 ms nghĩa là 95% phản hồi thành công mất tối đa khoảng 1,6 giây.
- Đây là kết quả API nội bộ, bỏ qua NLB, Traefik, trình duyệt và mạng người dùng. Ba tài khoản dùng chung, cache, tải DB và độ trễ liên vùng có thể ảnh hưởng số đo. Không suy ra số người dùng tối đa hoặc cam kết SLA.

## 1. Horizontal scaling với số pod cố định

Tắt HPA trên bản thử. Chạy 2 → 4 → 6 rồi 6 → 4 → 2 để kiểm tra ảnh hưởng thứ tự. Mỗi lượt làm nóng 12 client trong 12 giây rồi phát tải 24 client trong 60 giây. Bảng loại phần làm nóng.

| Lượt | Pod | Giây thực | HTTP 200 | RPS | p50 ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 2 | 61,77 | 730 | 11,82 | 1.907,6 | 3.528,3 | 3.891,0 |
| A | 4 | 61,28 | 1.445 | 23,58 | 954,5 | 1.599,7 | 1.901,7 |
| A | 6 | 62,20 | 818 | 13,15 | 1.720,75 | 3.497,7 | 4.357,2 |
| B | 6 | 61,09 | 1.398 | 22,88 | 950,1 | 2.114,6 | 2.864,0 |
| B | 4 | 61,43 | 1.247 | 20,30 | 976,7 | 2.237,2 | 2.830,8 |
| B | 2 | 62,75 | 699 | 11,14 | 2.087,2 | 3.377,4 | 3.828,1 |

**Gộp hai lượt** bằng tổng số phản hồi 200 chia tổng thời gian của từng cấu hình. Có 6.337/6.337 HTTP 200 trong sáu khoảng đo.

| Pod | HTTP 200 / giây thực | RPS gộp | p95 từng lượt |
| ---: | ---: | ---: | --- |
| 2 | 1.429 / 124,52 | 11,48 | 3,53 s và 3,38 s |
| 4 | 2.692 / 122,71 | 21,94 | 1,60 s và 2,24 s |
| 6 | 2.216 / 123,29 | 17,97 | 3,50 s và 2,11 s |

**Kết luận** — Từ 2 lên 4 pod tăng 91,2% RPS gộp và giảm p95 ở cả hai lượt. Đây là phương án tốt nhất theo throughput gộp trong ba cấu hình đã thử. 6 pod chỉ thắng 4 pod ở lượt B. Hai mẫu mỗi cấu hình chưa đủ để khẳng định 4 pod tối ưu cho mọi mức tải. Phân bố pod giữa hai máy không cố định (lượt B từng có 3 + 1 ở mức 4 pod). Chưa đo thời gian chờ pool và SQL theo từng request nên chưa xác định được nguyên nhân dao động.

### Đọc kết quả

Nếu tăng tuyến tính từ 2 lên 4 pod, throughput kỳ vọng là 2 × 11,48 = 22,96 RPS. Hiệu suất mở rộng đạt khoảng **95,6%** (21,94 / 22,96). Chỉ số này đo mức tận dụng khi nhân đôi số pod ở 24 client. Nó không phản ánh phần trăm CPU sử dụng hay tỷ lệ người dùng hài lòng.

Ở 4 pod, p95 vẫn là 1,60–2,24 giây. HTTP 200 chỉ chứng minh request thành công ở mức giao thức. Cần đối chiếu với mục tiêu độ trễ của sản phẩm để đánh giá trải nghiệm. Ở 6 pod, RPS gộp thấp hơn 4 pod khoảng 18%, nhưng thứ tự đảo ngược giữa hai lượt. Cần đo riêng thời gian chờ kết nối, thời gian thực thi SQL và lượng request từng pod nhận trước khi quy nguyên nhân cho database.

## 2. HPA bật và tắt

Mỗi lượt bắt đầu với 2 pod, chạy 6 client trong 20 giây rồi 24 client trong 120 giây. Tính cả thời gian HPA phản ứng trong pha 24 client. Mỗi cấu hình chạy một lượt, theo thứ tự trong bảng. Không so trực tiếp với bài 1 vì thời lượng và tải ban đầu khác nhau.

HPA sao chép cấu hình `backend-hpa` với min 2, max 6, cửa sổ ổn định khi tăng 30 giây và khi giảm 180 giây, tăng tối đa 2 pod và giảm tối đa 1 pod mỗi 60 giây. Mục tiêu 70% tính trên CPU request 100m, tức trung bình 70m mỗi pod. Mức 25% tương ứng 25m, chỉ dùng để thử phản ứng của HPA trên bản sao. HPA đọc CPU từ Metrics API. RPS và thời gian phản hồi không trực tiếp kích hoạt chính sách này.


| HPA | HTTP 200 pha 6 client | HTTP 200 pha 24 client | Giây thực pha 24 | RPS | p50 ms | p95 ms | p99 ms | Pod Ready khi đo |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Tắt | 131 | 1.273 | 122,12 | 10,42 | 2.244,2 | 3.587,1 | 3.991,8 | 2 |
| 70% | 130 | 1.351 | 122,74 | 11,01 | 2.209,8 | 3.553,9 | 3.970,1 | 2 |
| 25% thử nghiệm | 157 | 1.954 | 121,34 | 16,10 | 1.383,0 | 2.595,0 | 3.274,1 | 2 → 3 → 4 |

Các cột RPS và độ trễ chỉ tính pha 24 client. Cả 4.578 request ở pha này trả HTTP 200. Thời điểm bắt đầu pha 24 client lần lượt là 12:20:40, 12:23:42 và 12:26:46 UTC.

- **Ngưỡng gốc 70%** — CPU trung bình cao nhất quan sát được từ trạng thái HPA là 35%. Không có event tăng pod. Chênh lệch nhỏ so với tắt HPA có thể do dao động giữa các lượt.
- **Ngưỡng thử 25%** — So với tắt HPA, RPS tăng 54,5% và p95 giảm 27,7%. So với ngưỡng 70%, RPS tăng 46,3% và p95 giảm 27,0%. Tính từ số liệu trước khi làm tròn. Đổi lại, backend dùng tới 4 pod thay vì 2. Chưa có cơ sở chọn 25% làm mặc định vì chỉ đo một lượt mỗi cấu hình.
- **Bằng chứng tăng pod** — HPA phát event `SuccessfulRescale` lúc 12:27:06 và 12:28:21, lần lượt khoảng 19 và 94 giây sau khi lên 24 client. Lần đầu quan sát thấy 3 và 4 pod Ready là 12:27:17 và 12:28:30. Pha đo kết thúc khoảng 12:28:48. Mốc Ready lấy theo mẫu cách nhau khoảng 10 giây.
- **Bằng chứng giảm pod** — CPU giảm về 2%. HPA báo `ScaleDownStabilized` trong lúc giữ 4 pod, sau đó phát event giảm về 3 lúc 12:32:07 và 2 lúc 12:33:07. Từ lúc hết tải tới khi trở về 2 pod mất khoảng 4 phút 19 giây. Đây là hành vi tự động trước khi xóa tài nguyên thử nghiệm.

## 3. Cluster Autoscaler và EC2 Auto Scaling Group

**Câu hỏi** — Khi không node nào còn đủ CPU theo yêu cầu của pod, cluster có tự bổ sung EC2 ở Sydney không?

Với request 100m cho backend và 20m cho frontend, 6 backend và 4 frontend chỉ yêu cầu tổng cộng 680m CPU. Hai worker hiện tại còn đủ CPU cho các replica này. HPA chạm trần 6 pod cũng không tự tạo thêm pod Pending. Vì vậy bài này dùng pod riêng `bench-asg-1213` chạy `pause:3.10`, yêu cầu 1.700m CPU và 16 MiB RAM. Pod đặt chỗ CPU để kiểm tra scheduler, không đốt 1,7 core thực tế. Mỗi worker ban đầu đã có 470m/2.000m CPU được yêu cầu, chỉ còn 1.530m trên từng máy. Một pod không thể chia CPU request sang hai máy.

| UTC | Từ lúc tạo pod | Quan sát |
| --- | ---: | --- |
| 12:10:04 | 0 s | Scheduler báo `0/3 nodes are available: 3 Insufficient cpu` trên 1 control plane và 2 worker |
| 12:10:15 | 11 s | Event `TriggeredScaleUp` cho `tss-rke2-workers-asg 2->3 (max: 4)` |
| 12:10:22 | 18 s | AWS ghi nhận hoạt động khởi tạo EC2 |
| 12:10:59 | 55 s | Worker mới đăng ký với Kubernetes |
| 12:11:29 | 85 s | Worker mới Ready |
| 12:11:30 | 86 s | Scheduler xếp pod lên worker mới |
| 12:11:41 | 97 s | Pod Ready, sau đó xóa pod thử để theo dõi thu hồi EC2 |
| 12:11:55 | 111 s | Cluster Autoscaler đánh dấu worker mới không còn cần thiết |
| 12:22:02 | 718 s | Event `ScaleDownEmpty`, AWS bắt đầu thu hồi đúng EC2 vừa tạo và chờ ELB connection draining |
| 12:27:44 | 1.060 s | AWS báo `Successful`, EC2 đã terminated. ASG sau đó xác nhận 2/2 InService |

**Kết luận** — Đo được từ lúc tạo pod thiếu chỗ đến lúc pod Ready là 97 giây. ASG tự thu hồi EC2 khoảng 16 phút 03 giây sau khi xóa pod. Trong đó khoảng 5 phút 42 giây tính từ lúc AWS bắt đầu thu hồi đến lúc hoàn tất, bao gồm thời gian chờ load balancer. Đối chiếu event Kubernetes, log Cluster Autoscaler, lịch sử hoạt động ASG và trạng thái EC2 theo cùng instance ID. Bài này kiểm chứng cấp thêm máy khi thiếu chỗ. Không có bằng chứng HTTP traffic trong bài 2 đã kích hoạt EC2.

**Lưu ý vận hành** — Sau hơn 3 phút kể từ khi AWS thu hồi máy, đối tượng Node vẫn ở trạng thái `NotReady,SchedulingDisabled`. Đã đối chiếu `spec.providerID` với EC2 đã `terminated` và xóa thủ công bản ghi Node còn sót. ASG tự giảm số máy. Chưa xác minh cơ chế tự dọn bản ghi Node của RKE2.

## Điều tra bổ sung về 4 và 6 pod

Đo lại cùng ngày, tách riêng khỏi số liệu CV ở trên. Mỗi lượt làm nóng 12 client trong 12 giây rồi chạy 24 client trong 45 giây. Cùng ba API, tài khoản, Service và bản sao có pool như bài 1. Đã thêm bộ đo trên bản thử và tổng hợp theo request ở client. Không bật các bộ đo này trên ứng dụng chính.

| Cấu hình | Pod | HTTP 200 | Giây | RPS | p95 ms | Lấy từ pool ms | Pre-ping ms | SQL ms | Số request/pod |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Gốc A | 4 | 993 | 46,82 | 21,21 | 2.099 | 300 | 493 | 299 | 234–256 |
| Gốc A | 6 | 1.139 | 46,09 | 24,71 | 1.578 | 134 | 505 | 311 | 168–219 |
| Gốc B | 6 | 1.155 | 46,17 | 25,02 | 1.490 | 118 | 507 | 312 | 181–203 |
| Gốc B | 4 | 888 | 46,84 | 18,96 | 2.239 | 350 | 545 | 330 | 201–240 |
| AUTOCOMMIT tại engine | 4 | 1.321 | 46,05 | 28,69 | 1.508 | 223 | 295 | 298 | 308–359 |
| AUTOCOMMIT tại engine | 6 | 1.510 | 45,95 | 32,86 | 1.222 | 104 | 300 | 308 | 235–267 |

Ba cột thời gian thành phần là trung bình trên mỗi request. Đo `_do_get` của SQLAlchemy (gồm cả tạo kết nối mới nếu có), `do_ping` để kiểm tra kết nối trước khi cấp lại và các cặp event `before_cursor_execute` / `after_cursor_execute` cho tổng thời gian chạy SQL nhìn từ app. SQL gồm cả thời gian mạng và driver. Không cộng các trung bình này để suy ra p95.

**Vì sao thêm pod có lợi ít dần?** Với 24 client cố định, bình quân có khoảng 6 request đồng thời/pod ở 4 pod và 4 request/pod ở 6 pod. Mỗi pod có 4 kết nối thường trực và 1 dự phòng. Việc thêm pod làm giảm tranh chấp kết nối trong từng tiến trình. Nhưng mỗi request vẫn phải kiểm tra kết nối và gọi database ở Singapore. Hai phần này cộng lại mất khoảng 0,8 giây/request ngay cả ở 6 pod. Lúc này thêm pod khó giảm phần thời gian đó. Số request đồng thời không tương đương số phiên DB đang chạy SQL.

**Kiểm tra trên hai worker** — Từ mỗi máy chọn một pod thử, chạy một tiến trình Python riêng với một kết nối tái sử dụng. Sau lần đầu, ở cấu hình gốc, lấy kết nối mất khoảng 471–474 ms và chạy `SELECT 1` mất khoảng 189–190 ms. Đổi từ `execution_options={"isolation_level": "AUTOCOMMIT"}` sang `isolation_level="AUTOCOMMIT"` ngay khi tạo engine, vẫn giữ `pool_pre_ping=True`, đưa thời gian lấy kết nối xuống khoảng 283–289 ms. Trong phiên bản driver trên pod, hàm `_async_ping` của dialect asyncpg có nhánh mở rồi rollback transaction khi kết nối chưa ở chế độ autocommit. Việc đặt chế độ sớm hơn có thể tránh các lượt trao đổi này. Phép đo nhỏ trên hai worker diễn ra trong lượt Gốc A 6 pod, mỗi worker dùng thêm tối đa một kết nối ngắn hạn.

**Giới hạn kết luận** — Gộp hai lượt gốc mới theo thời gian thực cho 20,08 RPS ở 4 pod và 24,86 RPS ở 6 pod (+23,8%). Cả sáu pod đều nhận request. Không tái hiện được lượt 13,15 RPS trong bài 1. Đợt đầu thiếu số đo chi tiết từng request, vì vậy không thể truy nguyên chính xác lần tụt tốc ấy. Chưa có bằng chứng Supavisor cạn kết nối, CPU bão hòa hay riêng một worker bị chậm. Thời gian đo ngắn hơn bài 1 và có thêm bộ đo nên không gộp hai đợt với nhau.

**Thử nghiệm thay đổi cấu hình** — Đặt AUTOCOMMIT tại engine giúp pre-ping giảm từ khoảng 493–545 ms xuống 295–300 ms trong các lượt API này. 4 pod đạt 28,69 RPS, cao hơn cả hai lượt gốc 6 pod trong đợt điều tra. Tăng từ 4 lên 6 pod với cùng cấu hình mới đạt 32,86 RPS (+14,5%). Cả 7.006 request đo chính trong bảng đều trả HTTP 200. Mỗi mức pod chỉ chạy một lượt với cấu hình mới. Chỉ thử trên bản sao, chưa áp dụng vào backend chính. Nên kiểm tra thêm các luồng ghi, rollback, mất kết nối và chạy lặp xen kẽ hai cấu hình trước khi triển khai.

## Chọn số liệu cho CV DevOps

Ưu tiên bài 3 nếu muốn nhấn mạnh hạ tầng AWS và bài 2 nếu muốn nói về điều chỉnh HPA. Bài 1 cho thấy tại sao nên đo trước khi tăng số replica. Nếu CV chỉ có hai dòng, chọn hai dòng đầu.

1. **AWS / Kubernetes** — Validated Cluster Autoscaler on AWS by scaling an EC2 Auto Scaling Group from 2 to 3 workers and back to 2. A CPU-constrained test pod became Ready in 97 seconds.
2. **HPA** — Benchmarked CPU-based HPA on RKE2 with 24 concurrent API clients. A 25% CPU request target scaled the backend from 2 to 4 pods, increasing throughput by 54.5% and reducing p95 latency by 27.7% versus 2 fixed pods.
3. **Hiệu năng API** — Benchmarked 2, 4 and 6 FastAPI replicas across 6,337 authenticated requests. Scaling from 2 to 4 pods increased aggregate throughput by 91% at 24 concurrent clients.

Khi phỏng vấn, nêu rõ mốc so sánh. Mức tăng 91% và 54,5% thuộc hai kịch bản độc lập nên không cộng dồn. 97 giây bao gồm chờ scheduler, khởi tạo EC2, worker gia nhập RKE2 và pod sẵn sàng. Thời gian khởi động image thật của ứng dụng có thể khác pod pause.
