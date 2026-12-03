# Team

LAB 19 · Dataset từ environment của bạn. Nhóm 1–3 người · 105 phút trong buổi · nộp 12:45–13:00.

Hai phần: **environment** (task + verifier) và **dataset** (sinh → chấm → lọc). Nộp ba thứ: code, dataset, README một trang. Cách chấm: [RUBRIC.md](RUBRIC.md).

## Thông tin nhóm

- Tên nhóm (`TenNhom`, không dấu, không khoảng trắng): `NguyenDuyManh`
- Lớp: `L3B`
- Nơi nộp (repo, notebook hoặc thư mục; hình thức tự do, miễn người khác mở ra và hiểu được): Repo hiện tại (`K5-L3B-Track3-DAY19-NguyenDuyManh-2A202603806-SyntheticDatasetLab`)
- Task nhóm chọn: `RetailSQL-Synth` — Synthetic Text-to-SQL trên SQLite 5 bảng với Multi-Snapshot Verifier (chống hardcode, sandbox chỉ đọc, giới hạn VM steps)

## Thành viên

| STT | Họ và tên | MSSV | Vai |
| --: | --------- | ---- | --- |
|   1 | Nguyễn Duy Mạnh | 2A202603806 | Toàn bộ (Environment, Verifier + Red-Team, Dataset + README) |
|   2 |           |      |     |
|   3 |           |      |     |

## Cá nhân

## NguyenDuyManh-2A202603806

### Phần việc phụ trách

Thực hiện toàn bộ Phần 1 (Environment + Verifier + Red-Team) và Phần 2 (Sinh pilot, hiệu chỉnh độ khó, sinh full dataset, chấm/lọc offline và viết README):
- `src/env.py`: Environment SQLite bán lẻ 5 bảng, 16 template SQL có `reference_sql` kiểm chứng, Shadow DB generator.
- `src/verifier.py`: Verifier `v1` (sơ khai) và `v2` (strict parser, `set_authorizer` chỉ đọc, `set_progress_handler` chống timeout, multi-snapshot 3 DB).
- `src/redteam.py`: Kiểm tra 48/48 `reference_sql` và ma trận 8 ca exploit `v1` vs `v2`.
- `src/generate.py` & `src/evaluate.py`: Pipeline sinh rollout qua OpenAI-compatible API và chấm/lọc/dedupe offline.

### Đóng góp cụ thể

- **Task & Verifier:** Xây dựng bài toán sinh truy vấn SQLite trên 5 bảng (`customers`, `products`, `orders`, `order_items`, `returns`) với các bẫy thực tế (`NULL`, `LEFT JOIN`, window function sau `WHERE`, double fan-out `shipping_fee` + `returns`, gaps-and-islands). Verifier `v2` chấm bằng thực thi chỉ đọc trên DB chính + 2 Shadow DB ẩn, kiểm tra số dòng/cột, dung sai số thực `1e-4` và thứ tự dòng (`ORDER BY`).
- **Red-Team Verifier:** Thử 8 ca lách (`E1`–`E8`). Verifier `v1` bị lọt 4/8 ca (hardcode `UNION ALL`, nhồi nhiều block SQL, stacked `DELETE`, đảo `ORDER BY`) và bị treo với CTE vô hạn. Sau khi vá sang `v2`, chặn được 8/8 ca (`0/8` lọt).
- **Dataset:** Chạy pilot 12 task × 3 lượt = 36 lượt trên `cx/gpt-6-luna` (`temp=0.8`), thấy PASS rate 86.1% (chỉ 3/12 task Mixed PASS+FAIL). Hiệu chỉnh sang 9 template `hard`/`trap`, chạy chính thức 36 task × 4 lượt = 144 lượt (`temp=0.9`): đạt **93/144 PASS (64.6%)**, **17/36 task (47.2%) Mixed PASS+FAIL**, giữ **83 mẫu SFT** sau dedupe, **20 cặp DPO**, và lưu **14 mẫu bị loại** kèm `reason_code` (`VALUE_MISMATCH`: 42, `SQL_EXEC_ERROR`: 5, `ROW_COUNT_MISMATCH`: 4).
- **AI coding assistant:** Có sử dụng AI coding assistant (Antigravity) hỗ trợ viết code, thiết kế template và tổng hợp báo cáo; toàn bộ code và số liệu đã tự chạy kiểm chứng thực tế.

### Bằng chứng

- Code: `src/env.py`, `src/verifier.py`, `src/redteam.py`, `src/generate.py`, `src/evaluate.py`
- Dữ liệu & báo cáo: `data/raw_rollouts.jsonl`, `data/dataset_sft.jsonl`, `data/dataset_dpo.jsonl`, `data/rejected_samples.jsonl`, `data/metrics_summary.json`, `data/redteam_results.json`, `data/pilot_rollouts.jsonl`
- Lệnh tái lập 100% offline (không cần API key):
  - `.\.venv\Scripts\python.exe src\redteam.py` (tái lập 48/48 reference PASS và ma trận 8 ca Red-Team)
  - `.\.venv\Scripts\python.exe src\evaluate.py` (tái lập toàn bộ số liệu: 144 sinh, 93 PASS, 83 SFT dedupe, 20 DPO, 51 FAIL)
- Phần chưa thực hiện: Chưa chạy vòng tự sửa multi-turn (`max_steps > 1`), chưa dedupe ở mức AST cho các câu SQL khác alias, và chưa fine-tune thử model (đã ghi rõ trong mục Giới hạn của `README.md`).
