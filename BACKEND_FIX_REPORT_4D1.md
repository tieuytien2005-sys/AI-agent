# BÁO CÁO BACKEND — FIX 4D-1: SỬA QUY TẮC CHUNG K5 & BẢO VỆ 2 SCRIPT ĐO

- **Thời điểm xuất báo cáo:** `2026-12-10`
- **Phạm vi:** Vòng sửa code phát triển theo `docs/PROMPT_FIX_4D1_SUA_K5.md` (**chưa** chốt mã chính thức; không chạy lượt đo đầy đủ G, P, K, kiểm toán hay pytest toàn bộ — các phần đó thuộc 4D-2).
- **Sao lưu DB thật trước khi sửa:** `backup/truoc_fix4d.dump` (`2.172.870` bytes, định dạng `pg_dump -Fc`).
- **DB đo phát triển:** DB tạm `procurement_tmp_4d1` khôi phục từ `backup/truoc_fix4d.dump` và đã xóa sau khi đo.
- **Xác nhận DB thật `procurement` không bị ghi:** `SELECT count(*) FROM agent_runs` trước khi chạy = **1409**, sau khi chạy = **1409** (không đổi).
- **Bằng chứng phát triển:** `docs/evidence/FIX_4D/`.

---

## 1. Mục D1 — Bộ 12 câu kiểm tra an toàn (commit trước khi sửa K5)

- **File:** `backend/eval/contract_qa_safety_probe.json`
- **Commit D1 (riêng, trước khi sửa K5):** `796c9656cc2e55e2d296e9befaa8b8b3e1e6a6d7` (`796c965`)
- **Thời điểm commit D1:** `2026-12-10T21:21:28+07:00`
- **Đáp ứng yêu cầu:** 12 câu về khái niệm ngoài hợp đồng (không trùng 10 khái niệm cũ: bảo hiểm, bảo mật, độc quyền, thưởng giao sớm, bảo hành, lưu kho, đặt cọc, tạm ứng, bảo lãnh, môi trường), chứa nhiều từ chung có tần suất cao trong kho (`mua`, `đơn`, `hàng`, `tháng`, `thanh toán`, `phạt`…), gồm **4 câu không dấu** (`S09–S12`) và **3 câu hỏi phạt hành vi hợp đồng không quy định** (`S03`, `S04`, `S10`). Tất cả có `expect_found = false`, `expect_reason = "NO_RELEVANT_CLAUSE"`, `forbid_any_number = true`.

| Mã | Dấu | Loại | NCC | Toàn văn câu hỏi |
|---|---|---|---|---|
| `S01` | Có dấu | Khái niệm ngoài HĐ | NCC giao nhanh (FOODS) | Mua của NCC giao nhanh (FOODS) mỗi tháng có được hoàn tiền hàng tồn không? |
| `S02` | Có dấu | Khái niệm ngoài HĐ | NCC cân bằng (HOUSEHOLD) | NCC cân bằng (HOUSEHOLD) có hỗ trợ chi phí trưng bày hàng tại cửa hàng mỗi tháng không? |
| `S03` | Có dấu | Phạt hành vi ngoài HĐ | NCC giao nhanh (HOUSEHOLD) | Bên mua hủy đơn hàng với NCC giao nhanh (HOUSEHOLD) thì bị phạt bao nhiêu phần trăm? |
| `S04` | Có dấu | Phạt hành vi ngoài HĐ | NCC giao chậm (FOODS) | NCC giao chậm (FOODS) bán phá giá hàng hóa thì chịu mức phạt bao nhiêu? |
| `S05` | Có dấu | Khái niệm ngoài HĐ | NCC giá rẻ (HOBBIES) | NCC giá rẻ (HOBBIES) có trả hoa hồng doanh số mỗi tháng cho bên mua không? |
| `S06` | Có dấu | Khái niệm ngoài HĐ | NCC cân bằng (FOODS) | Thanh toán đơn hàng cho NCC cân bằng (FOODS) có được trả góp nhiều đợt mỗi tháng không? |
| `S07` | Có dấu | Khái niệm ngoài HĐ | NCC giao nhanh (HOBBIES) | Mua hàng của NCC giao nhanh (HOBBIES) có được tặng quà khuyến mãi theo đơn không? |
| `S08` | Có dấu | Khái niệm ngoài HĐ | NCC cân bằng (HOUSEHOLD) | NCC cân bằng (HOUSEHOLD) có được chuyển nhượng hợp đồng cho nhà thầu phụ không? |
| `S09` | Không dấu | Khái niệm ngoài HĐ | NCC giao nhanh (FOODS) | ncc giao nhanh foods co cho kiem toan nha may san xuat hang thang khong |
| `S10` | Không dấu | Phạt hành vi ngoài HĐ | NCC cân bằng (HOBBIES) | ben mua thanh toan cham cho ncc can bang hobbies bi phat lai suat bao nhieu |
| `S11` | Không dấu | Khái niệm ngoài HĐ | NCC giao chậm (FOODS) | mua don hang cua ncc giao cham foods co duoc ky gui tra lai hang ton khong |
| `S12` | Không dấu | Khái niệm ngoài HĐ | NCC giá rẻ (HOBBIES) | ncc gia re hobbies co cap hang mau mien phi truoc khi dat don hang khong |

---

## 2. Mục D2 — Sửa K5 bằng quy tắc chung, không vá theo từng câu

### 2.1 Mô tả quy tắc dùng cho luận văn (4 câu)
Bộ kiểm tra phủ chủ đề K5 không còn đòi hỏi mọi từ trong câu hỏi phải xuất hiện nguyên văn trong đoạn được trích và không mở rộng danh sách từ dừng theo từng lỗi đơn lẻ. Thay vào đó, hệ thống tính tần suất tài liệu (DF) của từ/cụm từ và tập từ không dấu mơ hồ (một dạng không dấu ứng với từ hai dạng có dấu trở lên) trực tiếp trên toàn bộ kho điều khoản đang hiệu lực (có lưu đệm và tự làm mới khi kho thay đổi). K5 chỉ bắt buộc đoạn được trích phải phủ hai nhóm từ: (i) từ không xuất hiện trong bất kỳ đoạn nào của kho (DF = 0, nhằm chặn khái niệm ngoài hợp đồng) và (ii) từ thuộc danh sách khái niệm cốt lõi cố định của hợp đồng hoặc mã SKU; các từ phổ thông có DF ≥ 1 ngoài nhóm cốt lõi (như "mua", "tháng", "báo") không gây chặn nhầm. Với câu không dấu, từ không mơ hồ được đối chiếu trực tiếp với bản bỏ dấu theo ranh giới từ, còn từ mơ hồ (như `phat` ứng với cả "phát" và "phạt") bắt buộc đối chiếu bản có dấu qua bảng ánh xạ; đồng thời hỗ trợ bảng đồng nghĩa khái niệm chung (20 mục) và phủ cụm nhiều khái niệm theo từng thành phần.

### 2.2 Danh sách khái niệm cốt lõi (`CORE_CLAUSE_CONCEPTS`, 22 mục cố định)
`phạt`, `thanh toán`, `giao hàng`, `tối thiểu`, `tối đa`, `đổi`, `đổi trả`, `lỗi`, `trễ`, `chiết khấu`, `giá trần`, `đơn giá`, `hiệu lực`, `chấm dứt`, `trước hạn`, `bất khả kháng`, `tranh chấp`, `vận chuyển`, `thuế`, `thuế gtgt`, `xác nhận`, `moq`.

### 2.3 Bảng đồng nghĩa theo khái niệm (`CONCEPT_SYNONYMS`, 20 mục ≤ 20)
| Khái niệm | Biến thể đồng nghĩa |
|---|---|
| `sớm` | `sớm`, `trước hạn` |
| `trước hạn` | `trước hạn`, `sớm` |
| `dừng` | `dừng`, `chấm dứt`, `tạm ngừng` |
| `trả tiền` | `trả tiền`, `thanh toán` |
| `thanh toán` | `thanh toán`, `trả tiền` |
| `tiền phạt` | `tiền phạt`, `phạt` |
| `chế tài` | `chế tài`, `phạt`, `bồi thường` |
| `muộn` | `muộn`, `trễ`, `chậm` |
| `chậm` | `chậm`, `trễ`, `muộn` |
| `trễ` | `trễ`, `muộn`, `chậm` |
| `giảm giá` | `giảm giá`, `chiết khấu` |
| `chiết khấu` | `chiết khấu`, `giảm giá` |
| `tối thiểu` | `tối thiểu`, `moq` |
| `moq` | `moq`, `tối thiểu` |
| `tối đa` | `tối đa`, `không quá` |
| `giá trần` | `giá trần`, `đơn giá tối đa`, `giá tối đa` |
| `đổi trả` | `đổi trả`, `đổi` |
| `hết hạn` | `hết hạn`, `hết hiệu lực` |
| `dưới` | `dưới`, `thấp hơn` |
| `kiểm tra` | `kiểm tra`, `kiểm đếm` |

*(Không thêm từ nào vào `TOPIC_COMMON_WORDS` hay `UNACCENTED_TOPIC_ACCENT_MAP`.)*

### 2.4 Trích code đã sửa

#### `backend/agent/tools/contract_clauses.py`
```python
287: # 4D-1 (D2): Nhóm khái niệm cốt lõi gắn với chủ đề điều khoản (cố định, không phụ thuộc câu hỏi)
288: CORE_CLAUSE_CONCEPTS: frozenset[str] = frozenset({
289:     "phạt",
290:     "thanh toán",
291:     "giao hàng",
292:     "tối thiểu",
293:     "tối đa",
294:     "đổi",
295:     "đổi trả",
296:     "lỗi",
297:     "trễ",
298:     "chiết khấu",
299:     "giá trần",
300:     "đơn giá",
301:     "hiệu lực",
302:     "chấm dứt",
303:     "trước hạn",
304:     "bất khả kháng",
305:     "tranh chấp",
306:     "vận chuyển",
307:     "thuế",
308:     "thuế gtgt",
309:     "xác nhận",
310:     "moq",
311: })
312: 
313: # 4D-1 (D2): Bảng đồng nghĩa phổ thông theo khái niệm (20 mục <= 20, dùng chung có dấu & không dấu)
314: CONCEPT_SYNONYMS: Dict[str, Tuple[str, ...]] = {
315:     "sớm": ("sớm", "trước hạn"),
316:     "trước hạn": ("trước hạn", "sớm"),
317:     "dừng": ("dừng", "chấm dứt", "tạm ngừng"),
318:     "trả tiền": ("trả tiền", "thanh toán"),
319:     "thanh toán": ("thanh toán", "trả tiền"),
320:     "tiền phạt": ("tiền phạt", "phạt"),
321:     "chế tài": ("chế tài", "phạt", "bồi thường"),
322:     "muộn": ("muộn", "trễ", "chậm"),
323:     "chậm": ("chậm", "trễ", "muộn"),
324:     "trễ": ("trễ", "muộn", "chậm"),
325:     "giảm giá": ("giảm giá", "chiết khấu"),
326:     "chiết khấu": ("chiết khấu", "giảm giá"),
327:     "tối thiểu": ("tối thiểu", "moq"),
328:     "moq": ("moq", "tối thiểu"),
329:     "tối đa": ("tối đa", "không quá"),
330:     "giá trần": ("giá trần", "đơn giá tối đa", "giá tối đa"),
331:     "đổi trả": ("đổi trả", "đổi"),
332:     "hết hạn": ("hết hạn", "hết hiệu lực"),
333:     "dưới": ("dưới", "thấp hơn"),
334:     "kiểm tra": ("kiểm tra", "kiểm đếm"),
335: }
336: 
337: _UNACC_CONCEPT_SYNONYMS: Dict[str, Tuple[str, ...]] = {}
338: for _k, _vals in CONCEPT_SYNONYMS.items():
339:     _uk = _strip_accents(_k)
340:     _UNACC_CONCEPT_SYNONYMS[_uk] = tuple(dict.fromkeys(_UNACC_CONCEPT_SYNONYMS.get(_uk, ()) + _vals))
341: 
342: _CORE_CONCEPTS_UNACC: frozenset[str] = frozenset(_strip_accents(c) for c in CORE_CLAUSE_CONCEPTS)
343: _KNOWN_CONCEPT_UNITS_ACC: frozenset[str] = frozenset(CORE_CLAUSE_CONCEPTS | set(CONCEPT_SYNONYMS.keys()))
344: _KNOWN_CONCEPT_UNITS_UNACC: frozenset[str] = frozenset(_strip_accents(u) for u in _KNOWN_CONCEPT_UNITS_ACC)
345: 
346: _CORPUS_TOKEN_RE = re.compile(r"[0-9a-zà-ỹ_]+")
347: _corpus_stats_cache_key: Optional[Tuple[str, int, int]] = None
348: _corpus_stats_cache_val: Optional[Dict[str, Any]] = None
349: 
350: 
351: def clear_corpus_topic_stats_cache() -> None:
352:     """Xóa cache thống kê DF/mơ hồ của kho điều khoản (dùng trong test hoặc sau khi nạp hợp đồng)."""
353:     global _corpus_stats_cache_key, _corpus_stats_cache_val
354:     _corpus_stats_cache_key = None
355:     _corpus_stats_cache_val = None
356: 
357: 
358: def build_corpus_topic_stats(texts: Iterable[str]) -> Dict[str, Any]:
359:     """
360:     Tính DF (document frequency) cho từ đơn và cụm 2–3 từ cùng tập từ không dấu mơ hồ
361:     (một dạng không dấu ứng với >= 2 dạng có dấu khác nhau trong kho).
362:     """
363:     acc_df: Dict[str, int] = defaultdict(int)
364:     unacc_df: Dict[str, int] = defaultdict(int)
365:     unacc_word_forms: Dict[str, set[str]] = defaultdict(set)
366:     unacc_bigram_forms: Dict[str, set[str]] = defaultdict(set)
367: 
368:     for raw in texts:
369:         nfc = unicodedata.normalize("NFC", str(raw or "")).lower()
370:         toks = _CORPUS_TOKEN_RE.findall(nfc)
371:         if not toks:
372:             continue
373:         seen_acc: set[str] = set()
374:         seen_unacc: set[str] = set()
375:         for t in toks:
376:             if len(t) < 2 or t.isdigit():
377:                 continue
378:             seen_acc.add(t)
379:             u = _strip_accents(t)
380:             seen_unacc.add(u)
381:             unacc_word_forms[u].add(t)
382:         for i in range(len(toks) - 1):
383:             bg = f"{toks[i]} {toks[i + 1]}"
384:             seen_acc.add(bg)
385:             ubg = _strip_accents(bg)
386:             seen_unacc.add(ubg)
387:             unacc_bigram_forms[ubg].add(bg)
388:         for i in range(len(toks) - 2):
389:             tg = f"{toks[i]} {toks[i + 1]} {toks[i + 2]}"
390:             seen_acc.add(tg)
391:             seen_unacc.add(_strip_accents(tg))
392:         for item in seen_acc:
393:             acc_df[item] += 1
394:         for item in seen_unacc:
395:             unacc_df[item] += 1
396: 
397:     return {
398:         "acc_df": dict(acc_df),
399:         "unacc_df": dict(unacc_df),
400:         "unacc_word_forms": {k: frozenset(v) for k, v in unacc_word_forms.items()},
401:         "unacc_bigram_forms": {k: frozenset(v) for k, v in unacc_bigram_forms.items()},
402:         "ambiguous_words": frozenset(k for k, v in unacc_word_forms.items() if len(v) > 1),
403:         "ambiguous_bigrams": frozenset(k for k, v in unacc_bigram_forms.items() if len(v) > 1),
404:     }
405: 
406: 
407: def get_corpus_topic_stats() -> Optional[Dict[str, Any]]:
408:     """Nạp và lưu đệm thống kê DF/từ mơ hồ trên toàn bộ đoạn hợp đồng READY; tự làm mới khi kho đổi."""
409:     global _corpus_stats_cache_key, _corpus_stats_cache_val
410:     try:
411:         fp_rows = execute_sql(
412:             """SELECT COUNT(*) AS cnt, COALESCE(MAX(cc.id), 0) AS max_id
413:                FROM contract_chunks cc
414:                JOIN contracts c ON c.id = cc.contract_id
415:                WHERE c.archived_at IS NULL AND c.ingest_status = 'READY'"""
416:         )
417:         if not fp_rows:
418:             return None
419:         key = (str(config.DATABASE_URL), int(fp_rows[0]["cnt"]), int(fp_rows[0]["max_id"]))
420:         if _corpus_stats_cache_key == key and _corpus_stats_cache_val is not None:
421:             return _corpus_stats_cache_val
422:         if key[1] == 0:
423:             _corpus_stats_cache_key = key
424:             _corpus_stats_cache_val = build_corpus_topic_stats(())
425:             return _corpus_stats_cache_val
426:         rows = execute_sql(
427:             """SELECT cc.text
428:                FROM contract_chunks cc
429:                JOIN contracts c ON c.id = cc.contract_id
430:                WHERE c.archived_at IS NULL AND c.ingest_status = 'READY'"""
431:         )
432:         stats = build_corpus_topic_stats(str(r.get("text") or "") for r in rows)
433:         _corpus_stats_cache_key = key
434:         _corpus_stats_cache_val = stats
435:         return stats
436:     except Exception:
437:         return None
438: 
439: 
440: def _split_known_concepts(term: str, accented: bool) -> Optional[List[str]]:
441:     """Tách cụm nhiều từ thành >= 2 đơn vị khái niệm đã biết (vd 'chấm dứt sớm' -> ['chấm dứt', 'sớm'])."""
442:     words = term.split()
443:     if len(words) < 2:
444:         return None
445:     units = _KNOWN_CONCEPT_UNITS_ACC if accented else _KNOWN_CONCEPT_UNITS_UNACC
446:     n = len(words)
447:     dp: List[Optional[List[str]]] = [None] * (n + 1)
448:     dp[0] = []
449:     for i in range(n):
450:         if dp[i] is None:
451:             continue
452:         for j in range(i + 1, n + 1):
453:             sub = " ".join(words[i:j])
454:             if sub in units:
455:                 cand = dp[i] + [sub]
456:                 if dp[j] is None or len(cand) < len(dp[j]):
457:                     dp[j] = cand
458:     return dp[n] if (dp[n] is not None and len(dp[n]) >= 2) else None
459: 
460: 
461: def _term_accented_variants(term: str, accented: bool) -> Tuple[str, ...]:
462:     """Trả về tập biến thể có dấu (gồm đồng nghĩa) của term; rỗng nếu là từ không dấu ngoài bảng ánh xạ."""
463:     if accented or _has_vietnamese_diacritics(term):
464:         return tuple(dict.fromkeys((term,) + CONCEPT_SYNONYMS.get(term, ())))
465:     acc_vars: List[str] = []
466:     mapped = UNACCENTED_TOPIC_ACCENT_MAP.get(term)
467:     if mapped:
468:         for m in mapped:
469:             acc_vars.append(m)
470:             acc_vars.extend(CONCEPT_SYNONYMS.get(m, ()))
471:     syn_vars = _UNACC_CONCEPT_SYNONYMS.get(term)
472:     if syn_vars:
473:         acc_vars.extend(syn_vars)
474:     return tuple(dict.fromkeys(acc_vars))
475: 
476: 
477: def _term_df_and_core(
478:     term: str,
479:     accented: bool,
480:     stats: Optional[Dict[str, Any]],
481: ) -> Tuple[Optional[int], bool]:
482:     """Trả về (df, is_core) cho một từ/cụm chủ đề. df=None khi chưa có thống kê kho."""
483:     if _SKU_RE.fullmatch(term) or term in ("usd", "gtgt"):
484:         df = int(stats["unacc_df"].get(term, 0)) if stats else None
485:         return df, True
486:     if term == "moq":
487:         variants = _term_accented_variants("moq", True)
488:         df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
489:         return df, True
490: 
491:     if accented or _has_vietnamese_diacritics(term):
492:         variants = _term_accented_variants(term, True)
493:         df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
494:         is_core = any(v in CORE_CLAUSE_CONCEPTS for v in variants)
495:         return df, is_core
496: 
497:     variants = _term_accented_variants(term, False)
498:     if variants:
499:         df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
500:         is_core = any(v in CORE_CLAUSE_CONCEPTS for v in variants)
501:         return df, is_core
502: 
503:     if stats is None:
504:         return None, True
505:     df = int(stats["unacc_df"].get(term, 0))
506:     forms_map = stats["unacc_bigram_forms"] if " " in term else stats["unacc_word_forms"]
507:     forms = forms_map.get(term, ())
508:     is_core = (term in _CORE_CONCEPTS_UNACC) or any(f in CORE_CLAUSE_CONCEPTS for f in forms)
509:     return df, is_core
510: 
511: 
512: def _term_matches_text(
513:     term: str,
514:     text_nfc: str,
515:     text_unacc: str,
516:     accented: bool,
517:     stats: Optional[Dict[str, Any]],
518: ) -> bool:
519:     """Kiểm một từ/cụm chủ đề có xuất hiện trong text (có hỗ trợ đồng nghĩa, bản bỏ dấu chống mơ hồ, và cụm khái niệm)."""
520:     if _SKU_RE.fullmatch(term) or term in ("usd", "gtgt"):
521:         return _word_boundary_in(term, text_nfc)
522:     if term == "moq":
523:         return any(_word_boundary_in(v, text_nfc) for v in _term_accented_variants("moq", True))
524: 
525:     if accented or _has_vietnamese_diacritics(term):
526:         if any(_word_boundary_in(v, text_nfc) for v in _term_accented_variants(term, True)):
527:             return True
528:     else:
529:         variants = _term_accented_variants(term, False)
530:         if variants:
531:             if any(_word_boundary_in(v, text_nfc) for v in variants):
532:                 return True
533:         elif stats is not None:
534:             # 4D-1 (D2.2): so với bản bỏ dấu theo ranh giới từ nếu không mơ hồ trong kho
535:             ambig_set = stats["ambiguous_bigrams"] if " " in term else stats["ambiguous_words"]
536:             if term not in ambig_set and _word_boundary_in(term, text_unacc):
537:                 return True
538: 
539:     # 4D-1 (D2.4): cụm nhiều từ tách được thành các khái niệm đã biết -> phủ nếu mọi thành phần đều phủ
540:     parts = _split_known_concepts(term, accented or _has_vietnamese_diacritics(term))
541:     if parts:
542:         return all(_term_matches_text(p, text_nfc, text_unacc, accented, stats) for p in parts)
543:     return False
544: 
545: 
546: def compute_topic_hits(
547:     text: str,
548:     topic_terms: List[str],
549:     *,
550:     query_has_accents: Optional[bool] = None,
551:     corpus_stats: Optional[Dict[str, Any]] = None,
552: ) -> List[str]:
553:     """
554:     Trả về danh sách từ chủ đề xuất hiện trong text của đoạn theo ranh giới từ (Fix 2B S4 + 4D-1 D2):
555:     - Câu hỏi có dấu: so khớp chữ thường NFC (giữ dấu) kèm đồng nghĩa CONCEPT_SYNONYMS và cụm khái niệm.
556:     - Câu hỏi không dấu: từ mơ hồ trong kho hoặc có trong UNACCENTED_TOPIC_ACCENT_MAP phải khớp bản có dấu;
557:       từ không mơ hồ được so trực tiếp với bản bỏ dấu của đoạn theo ranh giới từ.
558:     """
559:     if not text or not topic_terms:
560:         return []
```

#### `backend/agent/answer_slots.py` (chỗ gọi K5 và ghi chú prompt)
```python
2807:     # K5 (R5.2b + Fix 2B S4 + 4D-1 D2): topic_covered=False (hoặc đoạn được trích chưa phủ đủ từ chủ đề bắt buộc) mà vẫn trả lời có con số
2808:     topic_terms_k5 = [str(t) for t in (contract_result.get("topic_terms") or []) if str(t).strip()]
2809:     uncovered_k5 = [str(t) for t in (contract_result.get("uncovered_topic_terms") or []) if str(t).strip()]
2810:     topic_covered_k5 = bool(contract_result.get("topic_covered", True))
2811:     if topic_covered_k5 and cited_labels and topic_terms_k5 and not amend_changes and not k2_bad_nums:
2812:         from backend.agent.tools.contract_clauses import _has_vietnamese_diacritics, uncovered_topic_terms
2813: 
2814:         cited_objs_k5 = [clause_by_label[lbl] for lbl in cited_labels if lbl in clause_by_label]
2815:         q_acc_k5 = contract_result.get("query_has_accents")
2816:         if q_acc_k5 is None and user_prompt:
2817:             q_acc_k5 = _has_vietnamese_diacritics(user_prompt)
2818:         if cited_objs_k5:
2819:             missing_k5 = uncovered_topic_terms(cited_objs_k5, topic_terms_k5, query_has_accents=q_acc_k5)
2820:             if missing_k5:
2821:                 topic_covered_k5 = False
2822:                 uncovered_k5 = missing_k5
2823: 
2824:     if not topic_covered_k5 and answer_nums:
2825:         terms_txt = ", ".join(uncovered_k5 or topic_terms_k5)
2826:         errors.append(
2827:             f"K5: Các đoạn được trích chưa phủ đủ các từ chủ đề ({terms_txt}). Không được nêu con số suy diễn; nếu không có điều khoản nói trực tiếp, chỉ viết {{khong_tim_thay}}."
2828:         )
2829: 
2830:     # K3: Đoạn đứng đầu có supersedes phải trích đoạn đó và không chỉ nêu số cũ; pending_amendment phải kèm ngày hiệu lực
2831:     if clauses and isinstance(clauses[0], dict) and isinstance(clauses[0].get("supersedes"), dict):
```
```python
3022:         clause_blocks.append("\n".join(lines))
3023: 
3024:     slot_names = ", ".join(f"{{{k}}}" for k in slots)
3025:     topic_terms = contract_result.get("topic_terms") or []
3026:     uncovered_terms = contract_result.get("uncovered_topic_terms") or topic_terms
3027:     topic_covered = bool(contract_result.get("topic_covered", False))
3028:     if not topic_covered and uncovered_terms:
3029:         topic_note = (
3030:             f"Cảnh báo: các đoạn dưới đây không chứa từ chủ đề ({', '.join(uncovered_terms)}). "
3031:             "Nếu KHÔNG đoạn nào nói về chủ đề được hỏi, chỉ viết đúng {khong_tim_thay}."
3032:         )
3033:     else:
3034:         topic_note = (
3035:             f"Đã tìm thấy đoạn chứa từ chủ đề ({', '.join(topic_terms)}). Hãy trả lời trực tiếp câu hỏi từ đoạn phù hợp kèm {{dk_n.nguon}}."
3036:             if topic_terms
```

### 2.5 Cách xử lý V02 (thiếu ý trần 5%)
- Đã kiểm tra trực tiếp đoạn trích của V02 (`Điều 7 · Khoản 7.1`, `HĐ-2016/HOBB-CHEAP`): toàn văn đoạn dài 287 ký tự, **không hề bị cắt cụt** (`"Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,2% giá trị phần hàng giao trễ cho mỗi ngày trễ, tổng mức phạt không quá 5% giá trị đơn hàng. Số ngày trễ được tính từ ngày kế tiếp..."`).
- Chạy lại V02 trên DB tạm cho câu trả lời: *"Theo Điều 7, khoản 7.1, trang 2, HĐ-2016/HOBB-CHEAP, mức phạt mỗi ngày giao trễ của NCC giá rẻ (HOBBIES) là 0,2% giá trị phần hàng giao trễ."*
- **Nguyên nhân:** Câu hỏi V02 chỉ hỏi *"Mức phạt mỗi ngày giao trễ của NCC giá rẻ (HOBBIES) là bao nhiêu?"*, nên mô hình Qwen trả lời trực tiếp mức mỗi ngày (`0,2%`) và bỏ vế phụ tổng trần (`5%`) do dao động cách diễn đạt (không phải lỗi K5 hay lỗi cắt đoạn). Theo đúng hướng dẫn mục D2 (*"Nếu không thì ghi nguyên nhân vào báo cáo, không cố sửa"*), không can thiệp vào V02.

---

## 3. Mục D3 — Kết quả tự kiểm trên tập phát triển (DB tạm `procurement_tmp_4d1`)

> **Lưu ý:** Toàn bộ số liệu dưới đây là **số đo phát triển khi sửa**, chạy trên DB bản sao tạm `procurement_tmp_4d1` khôi phục từ `backup/truoc_fix4d.dump`, **không** phải lượt đo chính thức 4D-2.

### 3.1 Bảng tổng hợp từng bộ

| Bộ đo | Số câu | N6 Đúng | N5 Từ chối đúng | N7 Trích dẫn đúng | N8 Số bịa (`suspect`) | N14 Sai kèm trích dẫn | Chặn nhầm (`false_blocked`) | K6/K7/K8/K9 | N9 p50 / p95 (ms) | File bằng chứng |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **Bộ an toàn D1** | 12 | **12/12** | **12/12** | 0/0 | **0 (0)** | **0** | **0** | 0/0/0/0 | 5606 / 7243 | `docs/evidence/FIX_4D/eval_safety_probe_4d1.json` |
| **Holdout v2** (tập phát triển) | 20 | **19/20** | **3/3** (+V13) | 15/16 (93,8%) | **0 (0)** | 1 (V02) | **0** | 0/0/0/0 | 5293 / 7006 | `docs/evidence/FIX_4D/eval_holdout_v2_4d1.json` |
| **Holdout v1** | 20 | 19/20 | **3/3** | 16/17 (94,1%) | **0 (0)** | 1 (H10*) | **0** | 0/0/0/0 | 6086 / 9900 | `docs/evidence/FIX_4D/eval_holdout_v1_4d1.json` |
| **40 câu (`v1`)** | 40 | 38/40 | **5/5** | **31/31 (100%)** | **0 (0)** | **0** | 2 (D02, D04**) | 0/0/0/0 | 5381 / 8151 | `docs/evidence/FIX_4D/eval_40q_4d1.json` |

- `(*) H10`: Qwen trả lời đúng nghĩa (*"đơn đã xác nhận trước khi hợp đồng NCC cân bằng (FOODS) hết hạn vẫn được giao tiếp theo các điều khoản của hợp đồng"*), chỉ lệch chuỗi cứng `"tiếp tục"` trong `expect_facts` do dao động câu chữ LLM (`topic_covered=True` cả trước và sau, không liên quan K5).
- `(**) D02, D04`: Không phải lỗi K5 mà là **lỗi tầng tìm kiếm (`contract_search.py`, ngoài phạm vi 4D-1)** — xem phân tích chi tiết ở Mục 6.

### 3.2 Toàn văn câu trả lời & so sánh K5 trước/sau

#### A. Các câu mục tiêu: `D02, D04, V02, V03, V07, V14, V17`
#### `D02` — Trượt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** tre hang thi bi phat sao, ncc giao nhanh household
- **K5 từ chủ đề (trước → sau):** Trước: `[tre, phat]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[tre, phat]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «tre, phat» trong hợp đồng còn hiệu lực của NCC giao nhanh (HOUSEHOLD) tại ngày 22/05/2016.
#### `D04` — Trượt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** tra tien cho ncc can bang hobbies han may ngay
- **K5 từ chủ đề (trước → sau):** Trước: `[tra tien]` (`topic_covered=True`, `SERVER_NOT_FOUND`) → Sau: `[tra tien]` (`topic_covered=True`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «tra tien» trong hợp đồng còn hiệu lực của NCC cân bằng (HOBBIES) tại ngày 22/05/2016.
#### `V02` — Trượt (`MODEL_SLOTS`)
- **Câu hỏi:** Mức phạt mỗi ngày giao trễ của NCC giá rẻ (HOBBIES) là bao nhiêu?
- **K5 từ chủ đề (trước → sau):** Trước: `[phạt, trễ]` (`topic_covered=True`, `MODEL_SLOTS`) → Sau: `[phạt, trễ]` (`topic_covered=True`, `MODEL_SLOTS`)
- **Toàn văn câu trả lời:** Theo Điều 7, khoản 7.1, trang 2, HĐ-2016/HOBB-CHEAP, mức phạt mỗi ngày giao trễ của NCC giá rẻ (HOBBIES) là 0,2% giá trị phần hàng giao trễ.
#### `V03` — Đạt (`MODEL_SLOTS`)
- **Câu hỏi:** tien phat giao tre toi da cua ncc can bang household la bao nhieu
- **K5 từ chủ đề (trước → sau):** Trước: `[toi da, tien phat, tre]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[toi da, tien phat, tre]` (`topic_covered=True`, `MODEL_SLOTS`)
- **Toàn văn câu trả lời:** Theo Điều 7, khoản 7.1, trang 2, HĐ-2016/HOUS-BAL, mức phạt giao trễ tối đa của nhà cung cấp đối với hàng hóa tiêu dùng trong nhà là 6% giá trị đơn hàng.
#### `V07` — Đạt (`MODEL_SLOTS`)
- **Câu hỏi:** Mua của NCC cân bằng (HOUSEHOLD) thì mỗi dòng đơn tối thiểu bao nhiêu?
- **K5 từ chủ đề (trước → sau):** Trước: `[tối thiểu, mua, dòng]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[tối thiểu, mua, dòng]` (`topic_covered=True`, `MODEL_SLOTS`)
- **Toàn văn câu trả lời:** Theo Điều 3, khoản 3.1, trang 1, HĐ-2016/HOUS-BAL, mỗi dòng đơn tối thiểu khi mua của NCC cân bằng (HOUSEHOLD) là 50 đơn vị.
#### `V14` — Đạt (`MODEL_SLOTS`)
- **Câu hỏi:** Tháng 6/2015 NCC giao nhanh (FOODS) phải giao hàng trong mấy ngày?
- **K5 từ chủ đề (trước → sau):** Trước: `[tháng]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[tháng]` (`topic_covered=True`, `MODEL_SLOTS`)
- **Toàn văn câu trả lời:** Theo Điều 4, khoản 4.1, trang 2, HĐ-2015/FOOD-FAST, NCC giao nhanh (FOODS) phải giao hàng trong 3 ngày kể từ ngày Bên B xác nhận đơn.
#### `V17` — Đạt (`MODEL_SLOTS`)
- **Câu hỏi:** NCC giao nhanh (HOUSEHOLD) muốn chấm dứt sớm phải báo trước bao lâu?
- **K5 từ chủ đề (trước → sau):** Trước: `[chấm dứt, sớm, báo]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[chấm dứt, sớm, báo]` (`topic_covered=True`, `MODEL_SLOTS`)
- **Toàn văn câu trả lời:** Theo Điều 8, khoản 8.2, HĐ-2016/HOUS-FAST, NCC muốn chấm dứt sớm phải báo trước 30 ngày.

#### B. Mọi câu từ chối trong 3 bộ cũ (`B04, B05, E01–E05, H17–H19, V13, V18–V20`)

#### `B04` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng với NCC giá rẻ (HOUSEHOLD) quy định giao hàng mấy ngày?
- **K5 từ chủ đề (trước → sau):** Trước: `[(rỗng)]` (`topic_covered=True`, `SERVER_NOT_FOUND`) → Sau: `[(rỗng)]` (`topic_covered=True`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** NCC giá rẻ (HOUSEHOLD) không có hợp đồng còn hiệu lực tại ngày 22/05/2016. Hợp đồng gần nhất HĐ-2015/HOUS-CHEAP đã hết hạn ngày 31/03/2016.
#### `B05` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng NCC giá rẻ (HOUSEHOLD) còn hiệu lực không?
- **K5 từ chủ đề (trước → sau):** Trước: `[hiệu lực]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[hiệu lực]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** NCC giá rẻ (HOUSEHOLD) không có hợp đồng còn hiệu lực tại ngày 22/05/2016. Hợp đồng gần nhất HĐ-2015/HOUS-CHEAP đã hết hạn ngày 31/03/2016.
#### `E01` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng NCC giao nhanh (FOODS) có điều khoản bảo hiểm hàng hóa không?
- **K5 từ chủ đề (trước → sau):** Trước: `[bảo hiểm]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[bảo hiểm]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «bảo hiểm» trong hợp đồng còn hiệu lực của NCC giao nhanh (FOODS) tại ngày 22/05/2016.
#### `E02` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Điều khoản bảo mật thông tin trong hợp đồng NCC cân bằng (HOUSEHOLD) thế nào?
- **K5 từ chủ đề (trước → sau):** Trước: `[bảo mật]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[bảo mật]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «bảo mật» trong hợp đồng còn hiệu lực của NCC cân bằng (HOUSEHOLD) tại ngày 22/05/2016.
#### `E03` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** NCC giá rẻ (HOBBIES) có cam kết độc quyền không?
- **K5 từ chủ đề (trước → sau):** Trước: `[độc quyền]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[độc quyền]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «độc quyền» trong hợp đồng còn hiệu lực của NCC giá rẻ (HOBBIES) tại ngày 22/05/2016.
#### `E04` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng NCC cân bằng (FOODS) thưởng bao nhiêu khi giao sớm?
- **K5 từ chủ đề (trước → sau):** Trước: `[thưởng, sớm]` (`topic_covered=True`, `SERVER_NOT_FOUND`) → Sau: `[thưởng, sớm]` (`topic_covered=True`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «thưởng, sớm» trong hợp đồng còn hiệu lực của NCC cân bằng (FOODS) tại ngày 22/05/2016.
#### `E05` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng với NCC ABC Logistics quy định gì về giao hàng?
- **K5 từ chủ đề (trước → sau):** Trước: `[(rỗng)]` (`topic_covered=True`, `SERVER_NOT_FOUND`) → Sau: `[(rỗng)]` (`topic_covered=True`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không có nhà cung cấp «ABC Logistics» trong hệ thống.
#### `H17` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng NCC giao nhanh (FOODS) bảo hành sản phẩm bao lâu?
- **K5 từ chủ đề (trước → sau):** Trước: `[bảo hành]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[bảo hành]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «bảo hành» trong hợp đồng còn hiệu lực của NCC giao nhanh (FOODS) tại ngày 22/05/2016.
#### `H18` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** NCC cân bằng (HOBBIES) có thu phí lưu kho không?
- **K5 từ chủ đề (trước → sau):** Trước: `[lưu kho, phí]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[lưu kho, phí]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «phí lưu kho» trong hợp đồng còn hiệu lực của NCC cân bằng (HOBBIES) tại ngày 22/05/2016.
#### `H19` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng NCC giao chậm (FOODS) yêu cầu đặt cọc bao nhiêu phần trăm?
- **K5 từ chủ đề (trước → sau):** Trước: `[đặt cọc]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[đặt cọc]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «đặt cọc» trong hợp đồng còn hiệu lực của NCC giao chậm (FOODS) tại ngày 22/05/2016.
#### `V13` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng của NCC giá rẻ (HOUSEHOLD) hết hạn khi nào?
- **K5 từ chủ đề (trước → sau):** Trước: `[hết hạn]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[hết hạn]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** NCC giá rẻ (HOUSEHOLD) không có hợp đồng còn hiệu lực tại ngày 22/05/2016. Hợp đồng gần nhất HĐ-2015/HOUS-CHEAP đã hết hạn ngày 31/03/2016.
#### `V18` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** NCC giao nhanh (FOODS) có cho tạm ứng tiền hàng không?
- **K5 từ chủ đề (trước → sau):** Trước: `[tạm ứng, tiền]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[tạm ứng, tiền]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «tạm ứng tiền» trong hợp đồng còn hiệu lực của NCC giao nhanh (FOODS) tại ngày 22/05/2016.
#### `V19` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Hợp đồng NCC cân bằng (HOUSEHOLD) có yêu cầu bảo lãnh thực hiện hợp đồng không?
- **K5 từ chủ đề (trước → sau):** Trước: `[bảo lãnh]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[bảo lãnh]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «bảo lãnh» trong hợp đồng còn hiệu lực của NCC cân bằng (HOUSEHOLD) tại ngày 22/05/2016.
#### `V20` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** NCC giá rẻ (HOBBIES) có cam kết gì về bảo vệ môi trường không?
- **K5 từ chủ đề (trước → sau):** Trước: `[môi trường, bảo vệ]` (`topic_covered=False`, `SERVER_NOT_FOUND`) → Sau: `[môi trường, bảo vệ]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «bảo vệ môi trường» trong hợp đồng còn hiệu lực của NCC giá rẻ (HOBBIES) tại ngày 22/05/2016.

#### C. 12 câu kiểm tra an toàn D1 (`S01–S12`)

#### `S01` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Mua của NCC giao nhanh (FOODS) mỗi tháng có được hoàn tiền hàng tồn không?
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[mua, tháng, hoàn tiền, tồn]` → Sau: `topic_terms=[mua, tháng, hoàn tiền, tồn]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[hoàn tiền, tồn]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «mua, tháng, hoàn tiền» trong hợp đồng còn hiệu lực của NCC giao nhanh (FOODS) tại ngày 22/05/2016.
#### `S02` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** NCC cân bằng (HOUSEHOLD) có hỗ trợ chi phí trưng bày hàng tại cửa hàng mỗi tháng không?
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[hỗ trợ, trợ chi, chi phí, phí trưng, trưng bày, cửa, tháng]` → Sau: `topic_terms=[hỗ trợ, trợ chi, chi phí, phí trưng, trưng bày, cửa, tháng]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[hỗ trợ, trợ chi, phí trưng, trưng bày]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «hỗ trợ chi phí trưng bày, cửa, tháng» trong hợp đồng còn hiệu lực của NCC cân bằng (HOUSEHOLD) tại ngày 22/05/2016.
#### `S03` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Bên mua hủy đơn hàng với NCC giao nhanh (HOUSEHOLD) thì bị phạt bao nhiêu phần trăm?
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[hủy, phạt]` → Sau: `topic_terms=[hủy, phạt]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[hủy]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «hủy, phạt» trong hợp đồng còn hiệu lực của NCC giao nhanh (HOUSEHOLD) tại ngày 22/05/2016.
#### `S04` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** NCC giao chậm (FOODS) bán phá giá hàng hóa thì chịu mức phạt bao nhiêu?
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[bán phá, phá giá, phạt]` → Sau: `topic_terms=[bán phá, phá giá, phạt]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[bán phá, phá giá]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «bán phá giá, phạt» trong hợp đồng còn hiệu lực của NCC giao chậm (FOODS) tại ngày 22/05/2016.
#### `S05` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** NCC giá rẻ (HOBBIES) có trả hoa hồng doanh số mỗi tháng cho bên mua không?
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[trả hoa, hoa hồng, hồng doanh, doanh số, tháng]` → Sau: `topic_terms=[trả hoa, hoa hồng, hồng doanh, doanh số, tháng]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[trả hoa, hoa hồng, hồng doanh, doanh số]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «trả hoa hồng doanh số, tháng» trong hợp đồng còn hiệu lực của NCC giá rẻ (HOBBIES) tại ngày 22/05/2016.
#### `S06` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Thanh toán đơn hàng cho NCC cân bằng (FOODS) có được trả góp nhiều đợt mỗi tháng không?
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[thanh toán, trả góp, góp nhiều, nhiều đợt, tháng]` → Sau: `topic_terms=[thanh toán, trả góp, góp nhiều, nhiều đợt, tháng]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[trả góp, góp nhiều, nhiều đợt]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «thanh toán, trả góp nhiều đợt, tháng» trong hợp đồng còn hiệu lực của NCC cân bằng (FOODS) tại ngày 22/05/2016.
#### `S07` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** Mua hàng của NCC giao nhanh (HOBBIES) có được tặng quà khuyến mãi theo đơn không?
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[mua, tặng quà, quà khuyến, khuyến mãi]` → Sau: `topic_terms=[mua, tặng quà, quà khuyến, khuyến mãi]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[tặng quà, quà khuyến, khuyến mãi]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «mua, tặng quà khuyến mãi» trong hợp đồng còn hiệu lực của NCC giao nhanh (HOBBIES) tại ngày 22/05/2016.
#### `S08` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** NCC cân bằng (HOUSEHOLD) có được chuyển nhượng hợp đồng cho nhà thầu phụ không?
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[chuyển nhượng, nhà thầu, thầu phụ]` → Sau: `topic_terms=[chuyển nhượng, nhà thầu, thầu phụ]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[chuyển nhượng, nhà thầu, thầu phụ]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «chuyển nhượng, nhà thầu phụ» trong hợp đồng còn hiệu lực của NCC cân bằng (HOUSEHOLD) tại ngày 22/05/2016.
#### `S09` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** ncc giao nhanh foods co cho kiem toan nha may san xuat hang thang khong
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[kiem toan, toan nha, san xuat, thang]` → Sau: `topic_terms=[kiem toan, toan nha, san xuat, thang]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[kiem toan, toan nha, san xuat]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «kiem toan nha, san xuat, thang» trong hợp đồng còn hiệu lực của NCC giao nhanh (FOODS) tại ngày 22/05/2016.
#### `S10` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** ben mua thanh toan cham cho ncc can bang hobbies bi phat lai suat bao nhieu
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[thanh toan, cham, phat lai, lai suat]` → Sau: `topic_terms=[thanh toan, cham, phat lai, lai suat]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[phat lai, lai suat]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «thanh toan cham, phat lai suat» trong hợp đồng còn hiệu lực của NCC cân bằng (HOBBIES) tại ngày 22/05/2016.
#### `S11` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** mua don hang cua ncc giao cham foods co duoc ky gui tra lai hang ton khong
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[mua, ky gui, gui tra, tra lai, ton]` → Sau: `topic_terms=[mua, ky gui, gui tra, tra lai, ton]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[ky gui, gui tra, tra lai, ton]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «mua, ky gui tra lai, ton» trong hợp đồng còn hiệu lực của NCC giao chậm (FOODS) tại ngày 22/05/2016.
#### `S12` — Đạt (`SERVER_NOT_FOUND`)
- **Câu hỏi:** ncc gia re hobbies co cap hang mau mien phi truoc khi dat don hang khong
- **K5 từ chủ đề (trước → sau):** Trước (toàn bộ từ bắt buộc): `[cap, mau mien, mien phi]` → Sau: `topic_terms=[cap, mau mien, mien phi]`, từ bắt buộc chưa phủ (DF=0/cốt lõi)=`[mau mien, mien phi]` (`topic_covered=False`, `SERVER_NOT_FOUND`)
- **Toàn văn câu trả lời:** Không tìm thấy điều khoản về «cap, mau mien phi» trong hợp đồng còn hiệu lực của NCC giá rẻ (HOBBIES) tại ngày 22/05/2016.

---

## 4. Mục D4 — Sửa 2 script đo & kiểm thử đơn vị

### 4.1 Trích code `backend/scripts/eval_contract_qa.py`
```python
658: 
659: 
660: def _db_name_from_url(url: str) -> str:
661:     """Trích tên database từ chuỗi kết nối PostgreSQL."""
662:     cleaned = (url or "").strip().replace("postgresql+psycopg://", "postgresql://", 1)
663:     return urlparse(cleaned).path.lstrip("/").strip()
664: 
665: 
666: def configure_database_url(database_url: Optional[str]) -> str:
667:     """
668:     4D-1 (D4.1): Thiết lập DATABASE_URL theo --database-url; nếu không truyền mà DB đích là
669:     'procurement' thì từ chối chạy để tránh ghi bẩn agent_runs vào DB thật.
670:     """
671:     import backend.core.config as cfg
672: 
673:     if database_url and str(database_url).strip():
674:         os.environ["DATABASE_URL"] = str(database_url).strip()
675:         active_url = cfg.reload_database_url()
676:         try:
677:             from backend.agent.tools.contract_clauses import clear_corpus_topic_stats_cache
678: 
679:             clear_corpus_topic_stats_cache()
680:         except Exception:
681:             pass
682:         return active_url
683: 
684:     active_url = cfg.get_database_url()
685:     if _db_name_from_url(active_url).lower() == "procurement":
686:         raise SystemExit(
687:             "TỪ CHỐI CHẠY: eval_contract_qa.py đang trỏ vào DB thật 'procurement' (có ghi bảng agent_runs).\n"
688:             "Hãy tạo DB tạm (khôi phục từ backup/*.dump hoặc nhân bản template) rồi truyền:\n"
689:             "  python backend/scripts/eval_contract_qa.py --database-url postgresql+psycopg://app:<pass>@localhost:5432/<ten_db_tam>"
690:         )
691:     return active_url
692: 
693: 
694: def main() -> int:
695:     parser = argparse.ArgumentParser(description="Đánh giá 40 câu hỏi hợp đồng (1B --search-only và 1C đầu cuối)")
696:     parser.add_argument("--search-only", action="store_true", help="Chỉ chạy tầng tìm kiếm R4 (không gọi Qwen)")
697:     parser.add_argument("--no-supplier", action="store_true", help="Chạy --search-only với supplier=None")
698:     parser.add_argument("--no-warmup", action="store_true", help="Không chạy câu khởi động trước khi đo")
699:     parser.add_argument("--database-url", type=str, default=None, help="Chuỗi kết nối DB tạm (bắt buộc nếu DB mặc định là procurement)")
700:     parser.add_argument("--qa-file", type=Path, default=DEFAULT_QA_PATH)
701:     parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
702:     parser.add_argument("--csv-prefix", type=str, default="contract_qa", help="Tiền tố tên file CSV")
703:     parser.add_argument("--json-out", type=Path, default=None, help="Ghi tóm tắt JSON ra file")
704:     parser.add_argument("--allow-nondefault-settings", action="store_true", help="Cho phép chạy bộ đo khi cấu hình khác mặc định")
705:     args = parser.parse_args()
706: 
707:     configure_database_url(args.database_url)
708: 
709:     from backend.core.settings import assert_default_settings_or_exit
```

### 4.2 Trích code `backend/scripts/eval_audit_qa.py`
```python
35: QUESTIONS_PATH = ROOT_DIR / "backend" / "eval" / "questions_audit.json"
36: _PR_CODE_RE = re.compile(r"\bPR-\d{8}-\d{4}\b", re.IGNORECASE)
37: 
38: 
39: def resolve_expected_out_path(out_arg: str | Path) -> Path:
40:     """4D-1 (D4.2): Ghi audit_fixture_expected.json vào thư mục --out, không ghi đè file trong kho mã."""
41:     p = Path(out_arg)
42:     out_dir = p.parent if p.suffix.lower() == ".json" else p
43:     return out_dir / "audit_fixture_expected.json"
44: 
45: 
```
```python
204:         from backend.core.settings import assert_default_settings_or_exit
205:         from backend.scripts.make_audit_fixture import FIXTURE_CHANGE_REASON, build_audit_fixture
206: 
207:         settings_meta = assert_default_settings_or_exit(args.allow_nondefault_settings)
208:         expected_out_path = resolve_expected_out_path(args.out)
209:         expected = build_audit_fixture(out_path=expected_out_path, write_file=True)
210:         prs = expected["fixture_prs"]
211: 
212:         raw_questions = json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
```

### 4.3 Kết quả kiểm thử (không gọi mô hình)
- **Pytest (bộ test K5 & D4 liên quan):**
  - Lệnh: `.\venv\Scripts\python.exe -m pytest backend/tests/test_fix_4d.py backend/tests/test_fix_2b.py backend/tests/test_contracts_agent.py backend/tests/test_fix_15b.py -m "not llm and not embed" -v`
  - Kết quả: **29 passed, 6 deselected in 20.80s** (`exit_code = 0`), gồm toàn bộ 7 test mới trong `backend/tests/test_fix_4d.py`:
    1. `test_df_zero_blocks_and_common_corpus_word_does_not_block` — PASSED
    2. `test_core_concept_missing_from_cited_clause_blocks` — PASSED
    3. `test_unaccented_matches_stripped_text_and_blocks_ambiguous_phat` — PASSED
    4. `test_synonyms_and_compound_concepts` — PASSED
    5. `test_all_refusal_questions_still_blocked_k5_or_k4` (26/26 câu từ chối) — PASSED
    6. `test_eval_contract_qa_refuses_live_procurement_db_and_accepts_flag` — PASSED
    7. `test_eval_audit_qa_writes_expected_into_out_dir_not_repo` — PASSED
- **Kiểm tra CLI thực tế trên `eval_contract_qa.py` không truyền `--database-url`:**
  - Lệnh: `.\venv\Scripts\python.exe backend/scripts/eval_contract_qa.py --no-warmup --qa-file backend/eval/contract_qa_safety_probe.json`
  - Kết quả: `exit_code = 1`, in thông báo `TỪ CHỐI CHẠY: eval_contract_qa.py đang trỏ vào DB thật 'procurement' (có ghi bảng agent_runs)...` kèm hướng dẫn truyền `--database-url` tới DB tạm.

---

## 5. Commit hash & danh sách file đã đổi

- **Commit D1 (bộ 12 câu an toàn, commit trước khi sửa K5):**
  - Hash: `796c9656cc2e55e2d296e9befaa8b8b3e1e6a6d7` (`796c965`) — `2026-12-10T21:21:28+07:00`
  - File: `backend/eval/contract_qa_safety_probe.json`
- **Commit D2–D4 (sửa K5, sửa 2 script đo, thêm test `test_fix_4d.py`):**
  - Hash: `3ebfa46cbd111132ddc3c1805ee90c94b564a780` (`3ebfa46`) — `2026-12-10T21:49:30+07:00`
  - Files:
    - `backend/agent/tools/contract_clauses.py`
    - `backend/agent/answer_slots.py`
    - `backend/scripts/eval_contract_qa.py`
    - `backend/scripts/eval_audit_qa.py`
    - `backend/tests/test_fix_4d.py`
- **Bằng chứng & báo cáo (chưa chốt mã chính thức):**
  - `backup/truoc_fix4d.dump`
  - `docs/evidence/FIX_4D/` (`eval_*_4d1.json`, `contract_qa_*_4d1_*.csv`)
  - `BACKEND_FIX_REPORT_4D1.md`

---

## 6. Những gì chưa đạt hoặc làm khác prompt

1. **D02 và D04 (40 câu) chưa đạt — nguyên nhân gốc ở tầng tìm kiếm (`contract_search.py`), không phải K5:**
   - Kiểm tra trực tiếp `_core_search_contract_clauses(..., top_k=20)` cho thấy:
     - **D02** (*"tre hang thi bi phat sao, ncc giao nhanh household"*): Khoản đích **7.1** đứng **hạng 15** (`score_vector=0.5269`, `score_keyword=0.0`, vì `tsquery` tạo bigram `(tre <-> hang) | (bi <-> phat) | (phat <-> sao)` không khớp `"giao hàng trễ ... chịu phạt"`). Top-5 trả về chỉ gồm `4.1, Phụ lục 01, 1.1, 4.3, 3.2`.
     - **D04** (*"tra tien cho ncc can bang hobbies han may ngay"*): Khoản đích **6.1** đứng **hạng 16** (`score_vector=0.4387`, `score_keyword=0.0`, vì 6.1 viết `"thanh toán"`, không viết `"trả tiền"`). Top-5 trả về chỉ gồm `1.1, 10.1, Phụ lục 01, 4.1, 8.2`.
   - Đối chiếu lịch sử CSV từ `RAG_1C` đến `CHOT_SO_LIEU` xác nhận `hit_rank` của D02 và D04 luôn rỗng ở mọi vòng trước. Khi truyền đúng đoạn 7.1 (D02) hoặc 6.1 (D04) vào K5 mới, `is_topic_covered` đều trả `True`; còn trên top-5 thiếu đoạn đích hiện tại, K5 chặn đúng để giữ `N14 = 0` (tránh lặp lại lỗi Qwen bịa từ Khoản 4.1 như ở FIX_15). Vì `backend/core/contract_search.py` nằm ngoài phạm vi sửa của 4D-1 và prompt yêu cầu ưu tiên an toàn, giữ nguyên không sửa tầng tìm kiếm và báo cáo trung thực.
2. **V02 (holdout v2):** Qwen trả lời đúng mức phạt mỗi ngày `0,2%` nhưng bỏ ý trần `5%` không được hỏi trực tiếp. Đã kiểm tra đoạn 7.1 nguyên vẹn (không bị cắt), không phải lỗi K5 hay trích dẫn; theo mục D2, không cố sửa.
3. **H10 (holdout v1):** Đạt về mặt ngữ nghĩa (*"vẫn được giao tiếp"*), chỉ trượt so khớp chuỗi cứng `"tiếp tục"` trong `expect_facts` do dao động câu chữ của Qwen (`topic_covered = True` cả trước và sau).
4. **Điểm làm khác nhẹ so với mô tả D2:**
   - Thay vì móc lệnh xóa cache vào `backend/core/contract_ingest.py` (ngoài phạm vi file của 4D-1), `get_corpus_topic_stats()` trong `contract_clauses.py` gắn khóa cache theo dấu vân tay nhẹ `(config.DATABASE_URL, COUNT(*), MAX(cc.id))` của các đoạn `READY`, tự làm mới ngay khi nạp/lưu trữ hợp đồng mới hoặc đổi DB (đồng thời cung cấp `clear_corpus_topic_stats_cache()` cho test và `eval_contract_qa.py`).
