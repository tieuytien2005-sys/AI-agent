# PROMPT FIX 4D-1: sửa K5 chặn nhầm (phần SỬA)

> Giao **agent backend**. Đây là vòng sửa code **cuối cùng** trước khi viết luận văn.
> **Prompt này chỉ sửa và tự kiểm trên tập phát triển.** Đo chính thức (chốt mã, chạy toàn bộ, bộ câu mới niêm phong) nằm ở **prompt 4D-2**, chỉ giao sau khi Claude duyệt báo cáo này. **Không** tự chạy lượt đo chính thức.
> **Phạm vi sửa:** chỉ quy tắc kiểm tra chủ đề K5 (`backend/agent/tools/contract_clauses.py` và chỗ gọi trong `answer_slots.py`), cộng 2 script đo (D4).
> **Không đổi:** Q1–Q10, SCORE, dự báo, kiểm toán, giao diện, cấu hình, dữ liệu.
> **DB thật `procurement`:** không ghi. `eval_contract_qa.py` có ghi `agent_runs`, nên mọi lần chạy phải dùng **DB bản sao tạm**, khôi phục từ file sao lưu mới.
> **`backup/` chỉ chứa `.dump`.** Sao lưu trước khi làm: `backup/truoc_fix4d.dump`.
> **Bằng chứng:** `docs/evidence/FIX_4D/`.
> **Ngoài 40 câu, holdout v1, holdout v2 và bộ an toàn D1**, Claude đã chuẩn bị một bộ câu kiểm tra khác, để riêng ngoài kho mã. Prompt này **không cần** và **không được dùng** bộ đó.

---

## 0. Claude đối chiếu báo cáo chốt số liệu (10/12/2026)

**Đạt:**
- B00 đúng yêu cầu;
- commit sạch (`786b493`), checksum khớp sau khi chạy;
- 14 bước chạy một lượt, DB thật không đổi;
- agent tự phát hiện `eval_contract_qa.py` ghi vào DB thật và đã chuyển sang dùng DB tạm.

**Sai trong báo cáo:** Phụ lục B ghi holdout v2 "chưa từng đo". **Sai.** FIX_15 (02/12) đã đo được **17/20** (`docs/evidence/FIX_15/eval_holdout_v2.json`). So từng câu giữa hai lần đo:

| Câu | FIX_15 (02/12) | Chốt (10/12) | Nguyên nhân |
|---|---|---|---|
| V19, V20 | Sai | Đúng | Sửa ở 15B/2B sau khi đã xem kết quả |
| V07 | Đúng | Sai | K5 đòi từ "mua" phải xuất hiện trong khoản 3.1 |
| V14 | Đúng | Sai | K5 đòi từ "tháng" |
| V17 | Đúng | Sai | K5 đòi "chấm dứt sớm" và "báo" (khoản 8.2 viết "chấm dứt hợp đồng trước hạn… thông báo") |
| V02 | Đúng | Sai | Câu trả lời bỏ mất ý "tổng mức phạt không quá 5%" |

**Hệ quả:**
- holdout v2 **không còn độc lập**;
- K5 là nguyên nhân của **6/8 câu trượt**: D02, D04, V03, V07, V14, V17.

**Nguyên nhân gốc (Claude đã đọc `contract_clauses.py`):**
1. `is_topic_covered` đòi **mọi** từ chủ đề phải có mặt trong đoạn được trích. Một từ chung như "mua", "tháng", "báo" cũng đủ để chặn cả câu.
2. Với câu **không dấu**, `compute_topic_hits` chỉ khớp những từ có trong `UNACCENTED_TOPIC_ACCENT_MAP` (khoảng 23 mục). Mọi từ không dấu khác **không bao giờ được coi là đã phủ**, vì vậy D02, D04, V03 bị chặn.
3. `TOPIC_COMMON_WORDS` đang được vá **từng từ theo từng câu trượt** (ví dụ "dừng", "chở", "gặp", "kịp"). Kiểu vá này chỉ đúng với câu đã thấy, sang câu mới lại trượt, như kết quả holdout v2 vừa cho thấy.

---

## D1. Bộ câu kiểm tra an toàn (viết **trước** khi sửa code)
Nới K5 có thể khiến hệ thống trả lời bừa cho những câu mà hợp đồng không hề quy định. Vì vậy, trước khi sửa, hãy viết `backend/eval/contract_qa_safety_probe.json` gồm **12 câu**.

**Yêu cầu nội dung:**
- **Câu hỏi về khái niệm hợp đồng không có**, nhưng có chứa từ chung xuất hiện nhiều trong hợp đồng (mua, đơn, hàng, tháng, giao, thanh toán, phạt…). Ví dụ: "Mua của NCC giao nhanh (FOODS) mỗi tháng có được hoàn tiền hàng tồn không?"
- **Ít nhất 4 câu không dấu.**
- Ít nhất 1 câu hỏi về **phạt một hành vi mà hợp đồng không quy định**.
- **Không** dùng lại các khái niệm đã có trong bộ 40 câu, holdout v1, holdout v2: bảo hiểm, bảo mật, độc quyền, thưởng giao sớm, bảo hành, lưu kho, đặt cọc, tạm ứng, bảo lãnh, môi trường.

**Định dạng:** giống `contract_qa_holdout_v2.json`, với `expect_found = false`, `expect_reason = "NO_RELEVANT_CLAUSE"`.

Commit file này **trước** khi sửa K5. Ghi giờ commit vào báo cáo.

---

## D2. Sửa K5 bằng quy tắc chung, không vá theo từng câu

**Nguyên tắc bắt buộc:**
- **Không** thêm từ vào `TOPIC_COMMON_WORDS` hay `UNACCENTED_TOPIC_ACCENT_MAP` theo từng câu trượt.
- Mỗi thay đổi phải là **quy tắc chung**, giải thích được trong luận văn bằng 1–2 câu.

**Hướng sửa Claude đề xuất** (agent có thể chọn cách khác nếu đạt cùng tiêu chí ở D3; nếu chọn cách khác thì phải giải thích lý do):

1. **Phân biệt từ chủ đề "đặc trưng" và "phổ biến" dựa trên kho điều khoản.**
   - Tính số đoạn điều khoản chứa từng từ hoặc cụm từ (document frequency, DF) trên **toàn bộ** đoạn hợp đồng trong DB.
   - Chỉ cần tính một lần rồi lưu đệm (cache); khi nạp hợp đồng mới thì làm mới lại.
   - **Từ không có trong bất kỳ đoạn nào (DF = 0):** khái niệm này hợp đồng không nói tới, nên **chặn** như hiện tại (bảo hiểm, bảo lãnh, trưng bày…).
   - **Từ có trong kho (DF ≥ 1) nhưng không có trong đoạn được trích** (như "mua", "tháng", "báo"): **không chặn chỉ vì từ này**.
   - **Từ "cốt lõi" vẫn phải có trong đoạn được trích:** đó là từ có trong câu hỏi, có trong kho, và gắn với **chủ đề điều khoản** (phạt, thanh toán, giao hàng, tối thiểu, đổi, lỗi, chiết khấu, giá trần, hiệu lực, chấm dứt, bất khả kháng, tranh chấp, vận chuyển, thuế, xác nhận). Nhóm chủ đề này đặt thành **một danh sách khái niệm cố định, viết một lần**, không phụ thuộc câu hỏi.
2. **Câu không dấu:**
   - So từ không dấu với **bản bỏ dấu** của đoạn điều khoản, theo ranh giới từ. Không còn chỉ dựa vào bảng ánh xạ.
   - **Giữ chống khớp giả** cho từ không dấu mơ hồ (ví dụ `phat` không được khớp "phát sinh"): một từ không dấu ứng với **nhiều** từ có dấu khác nghĩa trong kho thì vẫn bắt buộc dùng bảng ánh xạ. Danh sách từ mơ hồ phải được **tính từ kho**, không gõ tay.
3. **Bảng đồng nghĩa theo khái niệm** (một bảng chung, ≤ 20 mục), ví dụ:
   - sớm ↔ trước hạn;
   - dừng ↔ chấm dứt hoặc tạm ngừng;
   - trả tiền ↔ thanh toán;
   - tiền phạt ↔ phạt;
   - muộn, chậm ↔ trễ;
   - giảm giá ↔ chiết khấu;
   - tối thiểu ↔ MOQ.
   - Mỗi mục phải là đồng nghĩa phổ thông, **không** dựng ra để làm khớp một câu cụ thể.
4. **Cụm hai từ** ("chấm dứt sớm") được coi là đã phủ nếu **từng thành phần đặc trưng** đều đã phủ (kể cả qua đồng nghĩa), không bắt buộc phải đứng liền nhau.
5. **Giữ nguyên phần còn lại:**
   - khi K5 chặn: không nêu con số, trả `SERVER_NOT_FOUND`;
   - các validator K1–K11 và N14 khác không đổi.

**V02 (thiếu ý trần 5%), tùy chọn:**
- Chạy lại riêng V02 để xem vì sao câu trả lời bỏ mất ý "không quá 5%" (ở FIX_15 câu trả lời vẫn có).
- Nếu nguyên nhân **rõ và sửa nhỏ** (ví dụ ô trích dẫn bị cắt mất vế sau) thì sửa. Nếu không thì ghi nguyên nhân vào báo cáo, **không** cố sửa.

---

## D3. Tiêu chí đạt khi sửa (chỉ dùng tập phát triển)

| Bộ | Yêu cầu |
|---|---|
| 40 câu | D02, D04 đạt. N5 5/5, N14 = 0, bịa số = 0. Không câu nào đang đạt bị trượt. |
| Holdout v1 | 20/20, N5 3/3, N14 = 0 |
| Holdout v2 (nay là tập phát triển) | V03, V07, V14, V17 đạt. V13, V18, V19, V20 vẫn từ chối đúng. N14 = 0. |
| Bộ an toàn D1 | **12/12 từ chối đúng**, bịa số = 0 |
| Test đơn vị mới `test_fix_4d.py` | Xem các mục cần kiểm ở dưới |

**Các mục `test_fix_4d.py` phải kiểm:**
- DF = 0 thì chặn; DF ≥ 1 mà không phải từ cốt lõi thì không chặn;
- từ cốt lõi vắng mặt trong đoạn được trích thì chặn;
- câu không dấu khớp được qua bản bỏ dấu;
- `phat` không khớp "phát sinh";
- đồng nghĩa và cụm hai từ hoạt động đúng;
- mọi câu từ chối trong 40 câu, holdout v1 và holdout v2 vẫn bị chặn ở tầng K5 hoặc K4.

- Nếu không đạt **đồng thời** "lấy lại câu trượt" và "an toàn 12/12", **ưu tiên an toàn**: chấp nhận còn câu trượt và ghi rõ trong báo cáo.
- Trong lúc sửa, chỉ chạy test và bộ đo liên quan (quy tắc rút gọn), trên **DB tạm**.

---

## D4. Sửa 2 script đo
1. **`eval_contract_qa.py`:**
   - thêm tham số `--database-url`;
   - khi không truyền, **từ chối chạy** nếu DB đích là `procurement`, kèm thông báo hướng dẫn dùng DB tạm.
2. **`eval_audit_qa.py`:** không ghi đè `backend/eval/audit_fixture_expected.json` trong kho mã. Ghi file kết quả vào thư mục `--out`.
3. Thêm test cho cả hai thay đổi (không gọi mô hình).

---

## Kết thúc prompt 4D-1
- Commit phần sửa (D1 riêng, D2–D4 riêng), **không** gọi là chốt mã chính thức.
- **Không** chạy lượt đo đầy đủ: không chạy G, P, K, bộ kiểm toán, cũng không chạy toàn bộ `pytest` 3 loại theo kiểu chốt số liệu. Những phần đó thuộc 4D-2.

## Báo cáo `BACKEND_FIX_REPORT_4D1.md`
1. **D1:** toàn văn 12 câu an toàn, giờ commit.
2. **D2:**
   - trích code;
   - mô tả quy tắc bằng 3–5 câu, dùng được cho luận văn;
   - bảng đồng nghĩa và danh sách khái niệm cốt lõi;
   - cách xử lý V02.
3. **D3:**
   - bảng kết quả từng bộ (ghi rõ là số đo khi sửa, chạy trên DB tạm);
   - **toàn văn câu trả lời** của: các câu D02, D04, V02, V03, V07, V14, V17, mọi câu từ chối trong 3 bộ cũ, và 12 câu an toàn;
   - danh sách từ chủ đề K5 tính ra cho mỗi câu trên, trước và sau khi sửa.
4. **D4:** trích code và kết quả test.
5. Commit hash của phần sửa; danh sách file đã đổi.
6. Những gì chưa đạt hoặc làm khác prompt.
