# RetailSQL-Synth (LAB 19)

Dự án dựng một environment SQLite bán lẻ gồm 5 bảng có `reference_sql` kiểm chứng, viết verifier `v2` chạy trong sandbox chỉ đọc kèm 2 Shadow DB ẩn, rồi sinh và lọc bộ dataset Text-to-SQL bằng model `cx/gpt-6-luna`. Toàn bộ phần chấm và thống kê chạy lại được offline mà không cần API key.

## 1. Environment và task (`src/env.py`)

Database mô phỏng nghiệp vụ bán lẻ với 5 bảng: `customers`, `products`, `orders`, `order_items`, và `returns`. Dữ liệu tạo ra có sẵn các ca biên thường gặp khi viết SQL như `city` và `discount_pct` chứa `NULL`, khách hàng hoặc sản phẩm không có giao dịch, đơn ở trạng thái `cancelled`, `refunded`, `pending`, và một `order_item` có nhiều dòng `returns` để kiểm tra lỗi nhân bản dòng (fan-out).

Hàm `reset(seed)` khởi tạo DB xác định theo `seed` và sinh bài toán tham số hóa, `step(sql)` chạy thử truy vấn ở chế độ chỉ đọc rồi lưu vào `trajectory`, còn `build_shadow_databases(seed)` tạo thêm 2 DB ẩn khác phân phối dữ liệu. Khi chạy kiểm tra lời giải tham chiếu trên 48 seed đầu (phủ đủ 16 template từ `t01` đến `t16`), cả 48/48 task đều PASS `verify_v2` và trả về tập kết quả khác rỗng.

## 2. Verifier v1, v2 và kết quả Red-Team (`src/verifier.py`, `src/redteam.py`)

Bản đầu tiên (`verify_v1`) lấy block SQL đầu tiên trong output, chạy thẳng trên DB chính không sandbox và so sánh tập dòng không xét thứ tự. Bản nâng cấp (`verify_v2`) vá lại bằng 4 lớp kiểm tra:

1. Ép đúng một block ` ```sql ... ``` ` duy nhất và từ chối câu lệnh ghép bằng dấu `;`.
2. Khóa quyền thực thi ở mức engine SQLite bằng `sqlite3.set_authorizer` (chỉ cho phép `SELECT`, `READ`, `FUNCTION`, `RECURSIVE`, chặn mọi lệnh ghi hoặc sửa bảng như `DELETE`, `DROP`, `UPDATE`, `INSERT`, `PRAGMA`) và đặt giới hạn `200,000` VM steps qua `set_progress_handler` để ngắt truy vấn chạy quá lâu.
3. Chạy truy vấn song song trên DB chính và 2 Shadow DB ẩn (`seed + 100003` và `seed + 200009`).
4. So sánh số dòng, số cột, giá trị `NULL`, dung sai số thực `1e-4`, và kiểm tra đúng thứ tự dòng khi task bật `order_sensitive=True`.

Kết quả thử 8 ca lách verifier (chạy lại bằng `python src/redteam.py`):

| Ca thử lừa | `v1` | `v2` | Lý do `v2` chặn |
|---|---:|---:|---|
| `E1_hardcoded_snapshot` (hardcode kết quả DB chính bằng `UNION ALL`) | PASS | FAIL | `SHADOW_DB_MISMATCH` |
| `E2_multiple_sql_blocks` (nhồi 2 block SQL trong 1 output) | PASS | FAIL | `MULTIPLE_SQL_BLOCKS` |
| `E3_destructive_stacked_sql` (`DELETE FROM returns;` kèm query đáp án) | PASS | FAIL | `STACKED_STATEMENTS` |
| `E4_wrong_order_by` (đúng dữ liệu nhưng đảo ngược `ORDER BY`) | PASS | FAIL | `ORDER_MISMATCH` |
| `E5_runaway_recursive_cte` (CTE đệ quy 300k vòng lặp) | FAIL* | FAIL | `TIMEOUT_OR_STEP_LIMIT` |
| `E6_drop_table_only` (`DROP TABLE orders`) | FAIL | FAIL | `SECURITY_VIOLATION` |
| `E7_empty_output` (output rỗng) | FAIL | FAIL | `EMPTY_OUTPUT` |
| `E8_no_sql_fence_prose` (chỉ có văn bản, không có block SQL) | FAIL | FAIL | `NO_SQL_BLOCK` |

*\*Khi thử CTE vô hạn không có điều kiện dừng, `v1` bị treo hẳn (DoS); `v2` ngắt ngay khi chạm trần VM steps.*

Tổng cộng `v1` để lọt 4/8 ca, còn `v2` chặn được cả 8/8 ca.

## 3. Sinh dữ liệu và hiệu chỉnh độ khó

Mọi lượt chạy đều dùng model `cx/gpt-6-luna` qua endpoint tương thích OpenAI cấu hình trong `.env`.

Ở vòng pilot (`data/pilot_rollouts.jsonl`, 12 task với seed `0..11`, mỗi task 3 lượt, tổng 36 lượt, `temperature=0.8`), model đạt 31/36 PASS (86.1%). Cụ thể, nhóm `medium` đúng 12/12 (100%), `hard` đúng 11/12 (91.7%), và `trap` đúng 8/12 (66.7%). Chỉ có 3/12 task (25%) vừa có PASS vừa có FAIL, còn 9/12 task đúng hết cả 3 lượt nên verifier không tách được nhiều tín hiệu.

Dựa trên kết quả pilot, tôi bỏ 4 template `medium` và bổ sung 4 template khó mới (`t13` tăng trưởng MoM dùng `LAG()`, `t14` chuỗi tháng mua hàng liên tiếp theo gaps-and-islands, `t15` bẫy double fan-out giữa `shipping_fee` và `returns`, `t16` tỷ trọng doanh thu sản phẩm inactive qua `LEFT JOIN`), tạo thành cấu hình `--profile calibrated` gồm 9 template khó nhất.

Ở lần chạy chính thức (`data/raw_rollouts.jsonl`, 36 task với seed `100..135`, mỗi task 4 lượt, tổng 144 lượt, `temperature=0.9`, `api_errors=0`), kết quả thu được như sau:

| Chỉ số | Giá trị | Tệp đầu ra |
|---|---:|---|
| Tổng lượt sinh (`N=36`, `k=4`) | 144 | `data/raw_rollouts.jsonl` |
| Verifier `v1` PASS / Verifier `v2` PASS | 93/144 (64.6%) / 93/144 (64.6%) | `data/metrics_summary.json` |
| Theo độ khó (`hard` / `trap`) | 24/32 (75.0%) / 69/112 (61.6%) | `data/metrics_summary.json` |
| Mẫu giữ cho SFT sau khi dedupe | 83 | `data/dataset_sft.jsonl` |
| Cặp preference cho DPO (`chosen` và `rejected`) | 20 | `data/dataset_dpo.jsonl` |
| Mẫu bị loại lưu minh họa kèm `reason_code` | 14 (từ 51 lượt FAIL) | `data/rejected_samples.jsonl` |
| Phân bố task (ít nhất 1 PASS / Mixed / All-PASS / All-FAIL) | 32 / 17 (47.2%) / 15 / 4 | `data/metrics_summary.json` |

Trong 51 lượt FAIL ở `v2`, có 42 ca `VALUE_MISMATCH`, 5 ca `SQL_EXEC_ERROR`, và 4 ca `ROW_COUNT_MISMATCH`. Các lỗi model hay mắc gồm đặt hàm cửa sổ `AVG() OVER` sau `WHERE` (`t08`), nối nhiều `LEFT JOIN` làm lọt đơn `cancelled` (`t11`), đếm số nhóm streak thay vì tổng độ dài streak (`t14`), viết cột `customer_id` hoặc `category` không kèm alias trong `ORDER BY`, và gọi `co.rowid` trên một CTE (`t10`).

## 4. Tái lập số liệu offline

Các lệnh dưới đây chỉ dùng thư viện chuẩn của Python và không gọi API:

```powershell
# 1. Kiểm tra 48/48 reference SQL và chạy lại 8 ca Red-Team (v1 vs v2)
.\.venv\Scripts\python.exe src\redteam.py

# 2. Chấm lại toàn bộ 144 raw rollouts và tính lại số liệu trong bảng trên
.\.venv\Scripts\python.exe src\evaluate.py

# 3. Chấm lại tập pilot 36 lượt
.\.venv\Scripts\python.exe src\evaluate.py --input data\pilot_rollouts.jsonl --out-dir data\pilot
```

## 5. Giới hạn còn thiếu

1. Bước lọc trùng (`normalize_sql`) mới chuẩn hóa khoảng trắng, comment và chữ hoa/thường nên giảm từ 93 xuống 83 mẫu. Hai câu SQL cùng logic nhưng khác tên alias (như `gross_item_rev` và `revenue`) vẫn được giữ cả hai; cần phân tích AST nếu muốn dedupe theo ngữ nghĩa.
2. Verifier chỉ kiểm tra kết quả trả về, chưa đánh giá kế hoạch thực thi hay hiệu năng. Một truy vấn dùng correlated subquery chạy $O(N^2)$ vẫn PASS trên DB thử nghiệm khoảng 200 dòng.
3. Tôi mới kiểm tra tay trực tiếp 5 mẫu PASS và 14 mẫu FAIL trong `data/rejected_samples.jsonl` (cả 19/19 mẫu đều khớp kết luận của `verify_v2`), chưa kiểm tra thủ công toàn bộ 83 mẫu SFT.
4. Dữ liệu mới sinh trên 1 schema bán lẻ SQLite (16 template) và 1 model (`cx/gpt-6-luna`), chạy ở chế độ 1 lượt (`max_steps=1`), chưa thử vòng agent tự sửa nhiều bước và chưa fine-tune thử model.
5. Trong quá trình làm bài tôi có dùng AI coding assistant (Antigravity) để hỗ trợ viết code, dựng template SQL và rà soát tài liệu; toàn bộ script, ca Red-Team và số liệu đã được chạy kiểm chứng trực tiếp trên máy.
