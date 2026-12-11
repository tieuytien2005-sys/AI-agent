# PROMPT FIX 4D-2: chốt mã, đo chính thức, holdout v3 niêm phong (phần ĐO)

> Giao **agent backend** **sau khi Claude đã duyệt `BACKEND_FIX_REPORT_4D1.md`**.
> Prompt này **không sửa code** (trừ khi Claude ghi rõ ở mục 0 bên dưới).
> **DB thật `procurement`:** không ghi. **`backup/` chỉ chứa `.dump`.**
> **Bằng chứng:** `docs/evidence/CHOT_SO_LIEU_2/`.

---

## 0. Claude duyệt 4D-1 (10/12/2026, 22:00): **ĐẠT, cho phép đo chính thức**
**Đã kiểm:**
- báo cáo `BACKEND_FIX_REPORT_4D1.md`;
- 4 file `docs/evidence/FIX_4D/eval_*_4d1.json`;
- trong `backend/` và `docs/evidence/FIX_4D/` không có dấu vết bộ câu niêm phong.

**Kết quả 4D-1:**
- **K5 sửa bằng quy tắc chung:**
  - từ không có trong kho điều khoản (DF = 0) thì chặn;
  - từ cốt lõi (22 khái niệm cố định) thì bắt buộc phải phủ;
  - từ phổ thông thì không chặn;
  - câu không dấu so với bản bỏ dấu, từ mơ hồ được tính từ kho;
  - bảng đồng nghĩa có 20 mục.
  - Không thêm từ nào vào `TOPIC_COMMON_WORDS` hay `UNACCENTED_TOPIC_ACCENT_MAP`.
- **Lấy lại V03, V07, V14, V17.**
- **An toàn:** bộ an toàn 12/12; cả 15 câu từ chối cũ vẫn từ chối; bịa số = 0.

**Giữ nguyên, không sửa trong 4D-2:**
1. **D02, D04:** nguyên nhân nằm ở tầng tìm kiếm. Tìm theo từ khóa (`tsquery`) với câu không dấu không khớp văn bản có dấu, nên khoản đích chỉ đứng hạng 15–16 và K5 chặn đúng. Ghi vào bảng "Giới hạn đã biết" (mục 10 bên dưới).
2. **V02 (bỏ ý trần 5%) và H10 (viết "vẫn được giao tiếp" thay vì "tiếp tục"):** do câu chữ của mô hình dao động, không phải lỗi K5. Ghi nhận như đo được.

**Mã nguồn đo chính thức:** commit chứa `3ebfa46` (4D-1) cộng các file bằng chứng. **Không sửa code** trong 4D-2.

**Bổ sung cho D5 (mục 10):** dưới bảng số liệu chính thức thêm mục **"Giới hạn đã biết"**, gồm:
- **Tìm kiếm với câu không dấu:** phần từ khóa không khớp, chỉ còn tìm theo vector (D02, D04).
- **K5 chỉ kiểm từ chủ đề có mặt hay không**, không kiểm quan hệ giữa các từ. Một câu hỏi ghép từ toàn khái niệm có trong hợp đồng nhưng hỏi về quan hệ không tồn tại vẫn có thể lọt qua K5; khi đó chỉ còn các validator khác bảo vệ.
- **Câu chữ mô hình dao động giữa các lần chạy** (V02, H10).

---

## D0. Holdout v3: niêm phong, **không được mở trước bước D5.3**
- Claude đã viết **20 câu mới (W01–W20)** từ văn bản hợp đồng **trước** khi có prompt này. Các câu mới không trùng câu nào trong bộ 40 câu, holdout v1 hay holdout v2.
- **Vị trí file** (nằm ngoài kho mã): `C:\Users\Nhat Thanh\OneDrive\Documents\Prompt\Prompt\contract_qa_holdout_v3.json`
- **SHA-256:** `156382e66e438c62ce57d811b3042521e6c662ae8b27a047803299685c59b594`
- **Trước D5.3:**
  - không mở, không đọc, không `grep`, không copy file này;
  - không chạy bất kỳ script nào lên file này.
- Chỉ ở **D5.3** mới copy file vào `backend/eval/`, kiểm tra SHA-256 khớp, rồi chạy **đúng 1 lần**.
- Báo cáo phải ghi rõ: "Không mở `contract_qa_holdout_v3.json` trước D5.3".

---

## D5. Chốt mã và đo chính thức một lượt
Làm lại **đúng B0–B6** của `PROMPT_KIEM_CHUNG_CUOI_B_BACKEND.md` (bỏ B00), với các thay đổi dưới đây.

**1. Thư mục bằng chứng:** `docs/evidence/CHOT_SO_LIEU_2/`. Sao lưu DB thật vào `backup/truoc_chot_so_lieu_2.dump`.

**2. Commit mới**, `git_dirty = false`, checksum mới.

**3. Bước 10b, holdout v3** (sau bước 10):
- copy file niêm phong vào `backend/eval/contract_qa_holdout_v3.json`;
- **kiểm tra SHA-256 = `156382e6…c59b594`**; sai thì **dừng lại và báo cáo**;
- chạy **1 lần** trên DB tạm;
- copy file vào kho rồi **không commit** (để `git_dirty` không đổi), hoặc commit riêng sau khi đo xong; ghi rõ đã chọn cách nào.

**4. Bước 10c, bộ an toàn D1:** chạy 1 lần trên DB tạm.

**5. Các bước 8, 9, 10, 10b, 10c** đều chạy trên DB tạm khôi phục từ file sao lưu ở mục 1, qua `--database-url`.

**6. Sửa nhãn trong bảng chính thức:**

| Mục | Nhãn mới |
|---|---|
| Holdout v1 | Holdout đã xem |
| Holdout v2 | **Holdout đã xem** (ghi chú: đã đo ngày 02/12, 17/20) |
| Holdout v3 | **Số đo độc lập** (niêm phong, đo 1 lần) |
| Bộ an toàn D1 | Tập phát triển |
| Nhóm 7 (dữ liệu hệ thống) | **Thống kê dữ liệu** |
| Kỳ kiểm tra dự báo 25/04–22/05/2016 | **Tập kiểm tra dùng khi chọn mô hình** (FIX_14) |
| Kỳ dự báo 23/05–19/06/2016 | Giữ "Số đo độc lập" |

- Thêm định nghĩa **`strict_pass`** dưới bảng: câu trả lời do mô hình viết (`MODEL_SLOTS`) và đạt mọi tiêu chí. Đồng thời ghi rõ "đạt" có tính cả câu trả lời dựng bằng mẫu từ máy chủ.

**7. Phụ lục B, so sánh 3 cột:** FIX_15 (02/12) → Chốt 1 (10/12, `786b493`) → Chốt 2 (lần này), cho từng bộ. Với holdout v2, liệt kê **từng câu** thay đổi kết quả giữa 3 lần.

**8. Phụ lục C, toàn văn 20 câu trả lời holdout v3:** cả câu đạt lẫn câu trượt. Mỗi câu ghi: câu hỏi, đáp án mong đợi, nguồn câu trả lời, các từ chủ đề K5 tính ra, kết quả.

**9. Quy tắc giữ nguyên như B:**
- câu trượt ghi đúng như đo được, **không sửa rồi chạy lại**;
- chỉ chạy lại khi lỗi hạ tầng, tối đa 1 lần;
- DB thật trước và sau phải khớp;
- mọi số chép tự động bằng script.

---

## Báo cáo `BACKEND_REPORT_CHOT_SO_LIEU_2.md`
1. Commit và checksum.
2. Bảng các bước kèm giờ (gồm 10b holdout v3 và 10c bộ an toàn).
3. Toàn văn `BANG_SO_LIEU_CHINH_THUC.md` mới, gồm Phụ lục A (câu trượt), B (so sánh 3 mốc), C (toàn văn 20 câu v3).
4. So sánh DB thật trước và sau.
5. Câu "Không mở `contract_qa_holdout_v3.json` trước D5.3" kèm SHA-256 đã kiểm.
6. Những gì chưa đạt hoặc làm khác prompt.
