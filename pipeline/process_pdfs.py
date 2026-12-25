"""
PDF -> Eksiksiz & Doğru Cevap Anahtarı Üretim Motoru
(Gemini 3 Flash + Otomatik Fallback + Birebir Tablo Doğrulama + SVG Çizim + SHA-256 Önbellek)

Özellikler:
- Ana model: gemini-3-flash-preview (kota dolarsa otomatik gemini-3.5-flash-lite yedeğine geçer).
- 2 sayfalık (kitap açılımı) yüksek çözünürlüklü (dpi=140) batch işleme -> soru atlamadan 2x hız.
- Tablo doğrulama: table_rows boş gelen bozuk tabloları otomatik algılayıp düzeltme uyarısıyla tekrar sorar.
- SVG temizleme: Çizim/grafik/şema SVG'lerini güvenli hale getirip kaydeder.
- SHA-256 hash önbelleği: Tamamlanan ve değişmeyen PDF'leri 0 API çağrısı ile atlar.
- --reprocess <book_id>: Belirli bir kitabı sıfırlayıp yeni motorla baştan işler.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from config import (
    ANSWERS_DIR,
    BOOKS_INDEX_PATH,
    MANIFEST_PATH,
    PDF_DIR,
    SOURCES_PATH,
    SYSTEM_PROMPT,
    BatchPageAnswerResult,
    PageAnswerResult,
    get_gemini_models,
    parse_pdf_filename,
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def sanitize_svg(raw_svg: str) -> str:
    """Yalnızca güvenli vektör SVG etiketlerine izin verir; script/event riskini sıfırlar."""
    if not raw_svg:
        return ""
    s = raw_svg.strip()
    # Markdown kod bloğu içine sardıysa çıkar
    s = re.sub(r"^```(?:svg|xml|html)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    match = re.search(r"<svg\b[\s\S]*?</svg>", s, flags=re.I)
    if not match:
        return ""
    svg = match.group(0)
    # Tehlikeli etiketleri ve event handler'ları temizle
    svg = re.sub(r"<\s*(script|foreignObject|iframe|object|embed|style|link)[^>]*>[\s\S]*?<\s*/\s*\1\s*>", "", svg, flags=re.I)
    svg = re.sub(r"<\s*(script|foreignObject|iframe|object|embed|link)[^>]*/?\s*>", "", svg, flags=re.I)
    svg = re.sub(r"\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", svg, flags=re.I)
    svg = re.sub(r"javascript\s*:", "", svg, flags=re.I)
    return svg.strip()


def validate_page_result(res: PageAnswerResult) -> list[str]:
    """Eksik/bozuk tablo veya boş etkinlikleri yakalar."""
    issues: list[str] = []
    if not res.has_questions:
        return issues
    for act in res.activities:
        if act.type == "table":
            if not act.table_headers or not act.table_rows:
                issues.append(f"'{act.title}' tablo olarak işaretlendi ama table_headers veya table_rows boş.")
            else:
                expected_cols = len(act.table_headers)
                for r in act.table_rows:
                    if len(r) != expected_cols:
                        issues.append(f"'{act.title}' tablosunda sütun sayısı uyuşmuyor.")
                        break
        elif act.type == "diagram":
            if not sanitize_svg(act.svg_diagram) and not act.items:
                issues.append(f"'{act.title}' çizim olarak işaretlendi ama svg_diagram boş.")
        else:
            if not act.items and not sanitize_svg(act.svg_diagram) and not act.table_rows:
                issues.append(f"'{act.title}' etkinliğinin içeriği tamamen boş.")
    return issues


def normalize_activities(res: PageAnswerResult) -> list[dict]:
    cleaned = []
    for act in res.activities:
        d = act.model_dump()
        d["svg_diagram"] = sanitize_svg(d.get("svg_diagram", ""))
        # Tablo satır uzunluklarını başlığa uydur (güvenli hizalama)
        if d.get("table_headers") and d.get("table_rows"):
            col_n = len(d["table_headers"])
            fixed_rows = []
            for row in d["table_rows"]:
                if len(row) < col_n:
                    row = row + [""] * (col_n - len(row))
                elif len(row) > col_n:
                    row = row[:col_n]
                fixed_rows.append(row)
            d["table_rows"] = fixed_rows
        cleaned.append(d)
    return cleaned


def render_page_jpeg(doc, page_index: int, dpi: int = 140, quality: int = 86) -> bytes:
    page = doc.load_page(page_index)
    pix = page.get_pixmap(dpi=dpi)
    return pix.tobytes("jpeg", jpg_quality=quality)


def extract_page_text(doc, page_index: int, max_chars: int = 3500) -> str:
    """Sayfadaki ham metni çıkarır; modelin hiçbir soru numarasını veya alt şıkkı atlamamasını sağlar."""
    page = doc.load_page(page_index)
    txt = page.get_text("text").strip()
    return txt[:max_chars]


def should_preskip_page(doc, page_index: int) -> bool:
    """Kapak / boş sayfa gibi aşikar sayfaları API harcamadan ele."""
    if page_index == 0:
        return True
    page = doc.load_page(page_index)
    text = page.get_text("text").strip()
    images = page.get_images()
    if len(text) < 15 and len(images) == 0:
        return True
    lower = text.lower()
    if page_index < 6 and any(k in lower for k in ["içindekiler", "istiklal marşı", "gençliğe hitabe", "isbn"]):
        return True
    return False


def rebuild_books_index() -> None:
    """data/answers/*.json dosyalarından web sitesi için data/books.json kataloğunu üretir."""
    ANSWERS_DIR.mkdir(parents=True, exist_ok=True)
    books = []
    for ans_file in sorted(ANSWERS_DIR.glob("*.json")):
        data = load_json(ans_file, {})
        if not data or "book_id" not in data:
            continue
        pages = sorted(int(p) for p in data.get("pages", {}).keys())
        if not pages:
            continue
        books.append(
            {
                "book_id": data["book_id"],
                "grade": data["grade"],
                "grade_slug": data["grade_slug"],
                "grade_label": data["grade_label"],
                "subject_slug": data["subject_slug"],
                "subject": data["subject"],
                "publisher_slug": data["publisher_slug"],
                "publisher": data["publisher"],
                "book_slug": data["book_slug"],
                "title": data["title"],
                "answer_page_count": len(pages),
                "pages": pages,
                "updated_at": data.get("updated_at"),
            }
        )

    books.sort(key=lambda b: (b["grade"], b["subject"], b["publisher"]))
    save_json(
        BOOKS_INDEX_PATH,
        {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_books": len(books),
            "books": books,
        },
    )


def reset_book_for_reprocess(book_id: str) -> None:
    """Belirli bir kitabın manifest ve cevap kaydını sıfırlar ki yeni motorla baştan işlensin."""
    manifest = load_json(MANIFEST_PATH, {"books": {}})
    if book_id in manifest.get("books", {}):
        del manifest["books"][book_id]
        save_json(MANIFEST_PATH, manifest)
        print(f"[SIFIRLANDI] manifest.json içinden '{book_id}' kaldırıldı.")
    ans_file = ANSWERS_DIR / f"{book_id}.json"
    if ans_file.exists():
        ans_file.unlink()
        print(f"[SIFIRLANDI] '{ans_file.name}' silindi.")
    rebuild_books_index()


def call_gemini_batch(
    client,
    types_mod,
    model: str,
    target_pages: list[tuple[int, bytes, str]],
    context_img: bytes | None,
    book_title: str,
    extra_instruction: str = "",
) -> BatchPageAnswerResult:
    contents = []
    if context_img is not None:
        contents.append("BAĞLAM SAYFASI (Sadece okuma metni/bağlam için, bunu cevaplama ve listeye ekleme):")
        contents.append(types_mod.Part.from_bytes(data=context_img, mime_type="image/jpeg"))

    page_nums = [p for p, _, _ in target_pages]
    prompt_line = (
        f"Kitap: {book_title}. Aşağıdaki {len(target_pages)} HEDEF SAYFAYI (PDF sayfa numaraları: {page_nums}) "
        "hem GÖRSEL hem HAM METİN üzerinden eksiksiz tara. Metinde veya görselde geçen HİÇBİR soru numarasını "
        "(1., 2., 3. ...) veya a, b, c, ç alt şıkkını atlama; tablo varsa TÜM sütun ve satırları birebir doldur; "
        "çizim/grafik/şema isteniyorsa svg_diagram alanına temiz vektör SVG çiz:"
    )
    if extra_instruction:
        prompt_line += f"\nDİKKAT (DÜZELTME): {extra_instruction}"

    contents.append(prompt_line)
    for pdf_page_num, img_bytes, raw_text in target_pages:
        header = f"--- HEDEF SAYFA (pdf_page={pdf_page_num}) ---"
        if raw_text:
            header += f"\n[SAYFA METİN REFERANSI — soru atlamamak için kontrol et]:\n{raw_text}"
        contents.append(header)
        contents.append(types_mod.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))

    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types_mod.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=BatchPageAnswerResult,
            temperature=0.1,
        ),
    )
    return BatchPageAnswerResult.model_validate_json(response.text)


def load_api_keys() -> list[str]:
    """GEMINI_API_KEYS (virgül/satırla ayrılmış) ve GEMINI_API_KEY / _2.._5 değişkenlerinden benzersiz anahtarları toplar."""
    keys: list[str] = []
    multi = os.getenv("GEMINI_API_KEYS", "").strip()
    if multi:
        for part in re.split(r"[\s,;]+", multi):
            k = part.strip()
            if k and k != "your_free_gemini_api_key_here" and k not in keys:
                keys.append(k)
    for var_name in ["GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3", "GEMINI_API_KEY_4", "GEMINI_API_KEY_5"]:
        val = os.getenv(var_name, "").strip()
        if val and val != "your_free_gemini_api_key_here" and val not in keys:
            keys.append(val)
    return keys


def process_all_pdfs(
    max_requests: int,
    batch_size: int,
    delay: float,
    dry_run: bool = False,
) -> None:
    import fitz  # PyMuPDF
    from google import genai
    from google.genai import types

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

    api_keys = load_api_keys()
    if not dry_run and not api_keys:
        print("HATA: GEMINI_API_KEY veya GEMINI_API_KEYS tanımlı değil.")
        sys.exit(1)

    models = get_gemini_models()
    model_idx = 0
    valid_keys = list(enumerate(api_keys, start=1))  # [(1, key1), (2, key2), ...]
    active_keys = list(valid_keys)
    rr_cursor = 0
    clients_by_key = {k: genai.Client(api_key=k) for k in api_keys} if not dry_run else {}
    effective_delay_init = max(1.0, delay / max(1, len(active_keys)))
    print(
        f"Aktif modeller: {models} | API anahtar sayısı: {len(api_keys)} (Round-Robin) | "
        f"batch_size={batch_size} | dpi=140 | istek arası ~{effective_delay_init:.2f}sn"
    )

    PDF_DIR.mkdir(parents=True, exist_ok=True)
    ANSWERS_DIR.mkdir(parents=True, exist_ok=True)
    manifest: dict = load_json(MANIFEST_PATH, {"books": {}})
    sources_data = load_json(SOURCES_PATH, {"sources": []})
    sources_by_file = {
        s["filename"]: s for s in sources_data.get("sources", []) if "filename" in s
    }

    pdf_files = sorted(PDF_DIR.glob("*.pdf"))
    if not pdf_files:
        print(f"Bilgi: '{PDF_DIR}' klasöründe işlenecek PDF bulunamadı.")
        rebuild_books_index()
        return

    requests_used = 0
    pages_processed = 0
    quota_exhausted = False

    def current_sleep() -> float:
        return max(1.0, delay / max(1, len(active_keys)))

    def invoke_with_fallback(target_payload, context_img, book_title, extra_instruction=""):
        nonlocal model_idx, active_keys, valid_keys, rr_cursor, requests_used, quota_exhausted
        while model_idx < len(models):
            current_model = models[model_idx]
            if not active_keys:
                model_idx += 1
                if model_idx >= len(models) or not valid_keys:
                    print("  [GÜNLÜK KOTA DOLDU] Tüm anahtar ve modellerin kotası doldu; ilerleme kaydedildi.")
                    quota_exhausted = True
                    return None, "none"
                active_keys = list(valid_keys)
                rr_cursor = 0
                print(f"  [MODEL GEÇİŞİ] Tüm anahtarların {current_model} kotası bitti -> {models[model_idx]} ({len(active_keys)} anahtar) geçiliyor...")
                continue

            rr_cursor = rr_cursor % len(active_keys)
            key_num, current_key = active_keys[rr_cursor]
            client = clients_by_key[current_key]
            tag = f"{current_model}#Key{key_num}"

            try:
                res = call_gemini_batch(
                    client, types, current_model, target_payload, context_img, book_title, extra_instruction
                )
                requests_used += 1
                rr_cursor = (rr_cursor + 1) % len(active_keys)
                return res, tag
            except Exception as exc:
                msg = str(exc)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    # Bir kez kısa bekleyip tekrar dene; yine 429 ise bu anahtarı mevcut model havuzundan çıkar
                    print(f"  [429 - {tag}] 8sn beklenip tekrar deneniyor...")
                    time.sleep(8)
                    try:
                        res = call_gemini_batch(
                            client, types, current_model, target_payload, context_img, book_title, extra_instruction
                        )
                        requests_used += 1
                        rr_cursor = (rr_cursor + 1) % len(active_keys)
                        return res, tag
                    except Exception as exc2:
                        if "429" in str(exc2) or "RESOURCE_EXHAUSTED" in str(exc2):
                            print(f"  [KOTA BİTTİ - {tag}] Bu anahtar {current_model} havuzundan çıkarıldı.")
                            active_keys.pop(rr_cursor)
                            continue
                        print(f"  [API HATA - {tag}] {exc2}")
                        rr_cursor = (rr_cursor + 1) % max(1, len(active_keys))
                        return None, tag
                elif "404" in msg or "NOT_FOUND" in msg:
                    print(f"  [MODEL YOK] {current_model} bulunamadı -> sonraki modele geçiliyor...")
                    active_keys = []
                    continue
                elif "401" in msg or "403" in msg or "API_KEY_INVALID" in msg:
                    print(f"  [GEÇERSİZ ANAHTAR - Key{key_num}] Kalıcı olarak devre dışı bırakıldı.")
                    active_keys.pop(rr_cursor)
                    valid_keys = [(n, k) for n, k in valid_keys if n != key_num]
                    continue
                else:
                    print(f"  [API HATA - {tag}] {exc}")
                    rr_cursor = (rr_cursor + 1) % max(1, len(active_keys))
                    return None, tag

        quota_exhausted = True
        return None, "none"

    for pdf_path in pdf_files:
        if quota_exhausted or requests_used >= max_requests:
            break

        source_meta = sources_by_file.get(pdf_path.name)
        if source_meta:
            meta = {
                "grade": source_meta["grade"],
                "grade_slug": source_meta["grade_slug"],
                "grade_label": source_meta["grade_label"],
                "subject_slug": source_meta["subject_slug"],
                "subject": source_meta["subject"],
                "publisher_slug": source_meta.get("publisher_slug", "meb"),
                "publisher": source_meta.get("publisher", "MEB Yayınları"),
                "book_slug": source_meta["book_slug"],
                "book_id": source_meta["book_id"],
                "title": source_meta["title"],
                "pdf_url": source_meta.get("pdf_url", ""),
            }
        else:
            try:
                meta = parse_pdf_filename(pdf_path.name)
                meta["pdf_url"] = ""
            except ValueError as err:
                print(f"[ATLANDI] {err}")
                continue

        book_id = meta["book_id"]
        current_hash = sha256_file(pdf_path)
        entry = manifest["books"].get(book_id)

        if entry and entry.get("pdf_hash") == current_hash and entry.get("completed") is True:
            print(f"[ÖNBELLEK - ATLANDI] {meta['title']} (PDF değişmemiş, zaten tamamlandı)")
            continue

        doc = fitz.open(pdf_path)
        total_pdf_pages = len(doc)

        if not entry or entry.get("pdf_hash") != current_hash:
            print(f"[YENİ / GÜNCELLENMİŞ PDF] {meta['title']} ({total_pdf_pages} sayfa)")
            entry = {
                "filename": pdf_path.name,
                "pdf_hash": current_hash,
                "pdf_url": meta.get("pdf_url", ""),
                "total_pdf_pages": total_pdf_pages,
                "processed_pdf_pages": [],
                "completed": False,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            manifest["books"][book_id] = entry
            book_data = {
                **meta,
                "pdf_hash": current_hash,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "pages": {},
            }
        else:
            print(f"[DEVAM EDİLİYOR] {meta['title']} ({len(entry['processed_pdf_pages'])}/{total_pdf_pages} sayfa bitti)")
            book_data = load_json(
                ANSWERS_DIR / f"{book_id}.json",
                {**meta, "pdf_hash": current_hash, "pages": {}},
            )

        processed_set = set(entry["processed_pdf_pages"])
        book_file = ANSWERS_DIR / f"{book_id}.json"

        pending_indices: list[int] = []
        for idx in range(total_pdf_pages):
            pdf_page_num = idx + 1
            if pdf_page_num in processed_set:
                continue
            if should_preskip_page(doc, idx):
                processed_set.add(pdf_page_num)
                continue
            pending_indices.append(idx)

        entry["processed_pdf_pages"] = sorted(processed_set)
        if not dry_run:
            save_json(MANIFEST_PATH, manifest)

        def save_single_page_result(res: PageAnswerResult, pdf_page_num: int) -> bool:
            nonlocal pages_processed
            has_ans = False
            if res.has_questions and res.activities:
                display_page = res.book_page_number or pdf_page_num
                book_data["pages"][str(display_page)] = {
                    "page": display_page,
                    "pdf_page": pdf_page_num,
                    "activities": normalize_activities(res),
                }
                has_ans = True
            processed_set.add(pdf_page_num)
            pages_processed += 1
            return has_ans

        for b_start in range(0, len(pending_indices), batch_size):
            if quota_exhausted or requests_used >= max_requests:
                if requests_used >= max_requests:
                    print(f"[KOTA LİMİTİ] Bu çalıştırma için {max_requests} API isteği limitine ulaşıldı.")
                break

            batch_indices = pending_indices[b_start : b_start + batch_size]
            batch_nums = [i + 1 for i in batch_indices]

            if dry_run:
                print(f"  [DRY-RUN] {book_id} batch PDF sayfaları {batch_nums} işlenecek.")
                requests_used += 1
                pages_processed += len(batch_indices)
                continue

            context_idx = batch_indices[0] - 1
            context_img = render_page_jpeg(doc, context_idx) if context_idx >= 0 else None
            target_payload = [(i + 1, render_page_jpeg(doc, i), extract_page_text(doc, i)) for i in batch_indices]

            batch_res, used_model = invoke_with_fallback(target_payload, context_img, meta["title"])
            if quota_exhausted:
                break

            retry_indices: list[tuple[int, str]] = []
            answered_in_batch = 0

            if batch_res is not None:
                by_pdf_page = {p.pdf_page: p for p in batch_res.pages}
                for single_idx in batch_indices:
                    p_num = single_idx + 1
                    res = by_pdf_page.get(p_num)
                    if res is None:
                        retry_indices.append((single_idx, "Bu sayfa önceki toplu yanıtta atlandı, tüm soruları eksiksiz cevapla."))
                        continue
                    issues = validate_page_result(res)
                    if issues:
                        retry_indices.append((single_idx, " ".join(issues)))
                        continue
                    if save_single_page_result(res, p_num):
                        answered_in_batch += 1

                now_iso = datetime.now(timezone.utc).isoformat()
                if answered_in_batch > 0:
                    book_data["updated_at"] = now_iso
                    save_json(book_file, book_data)
                entry["processed_pdf_pages"] = sorted(processed_set)
                entry["updated_at"] = now_iso
                save_json(MANIFEST_PATH, manifest)
                print(
                    f"  [OK - {used_model}] PDF {batch_nums[0]}–{batch_nums[-1]} -> "
                    f"{answered_in_batch} cevaplı, {len(retry_indices)} tekrar kontrol (istek #{requests_used})"
                )
                time.sleep(current_sleep())
            else:
                retry_indices = [(i, "Önceki toplu istek başarısız oldu; bu sayfayı tekil olarak eksiksiz cevapla.") for i in batch_indices]

            # Eksik tablo / atlanan sayfa varsa tekil sayfa düzeltme denemesi
            for single_idx, reason in retry_indices:
                if quota_exhausted or requests_used >= max_requests:
                    break
                p_num = single_idx + 1
                print(f"  [TEKİL DOĞRULAMA] PDF {p_num}: {reason}")
                c_img = render_page_jpeg(doc, single_idx - 1) if single_idx > 0 else None
                s_res, s_model = invoke_with_fallback(
                    [(p_num, render_page_jpeg(doc, single_idx), extract_page_text(doc, single_idx))],
                    c_img,
                    meta["title"],
                    extra_instruction=reason,
                )
                if quota_exhausted:
                    break
                if s_res and s_res.pages:
                    res = s_res.pages[0]
                    if save_single_page_result(res, p_num):
                        book_data["updated_at"] = datetime.now(timezone.utc).isoformat()
                        save_json(book_file, book_data)
                    entry["processed_pdf_pages"] = sorted(processed_set)
                    entry["updated_at"] = datetime.now(timezone.utc).isoformat()
                    save_json(MANIFEST_PATH, manifest)
                    print(f"    ✓ [DÜZELTİLDİ - {s_model}] PDF {p_num}")
                time.sleep(current_sleep())

        if not dry_run and len(processed_set) >= total_pdf_pages:
            entry["completed"] = True
            entry["updated_at"] = datetime.now(timezone.utc).isoformat()
            save_json(MANIFEST_PATH, manifest)
            print(f"[TAMAMLANDI] {meta['title']} tamamen bitti!")

        doc.close()

    if not dry_run:
        rebuild_books_index()
        print(
            f"\nÖzet: {requests_used} API isteği ile {pages_processed} sayfa işlendi "
            f"(batch={batch_size}). Katalog güncellendi."
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="MEB/Ders Kitabı PDF -> Eksiksiz Cevap Motoru")
    parser.add_argument(
        "--max-requests",
        "--max-pages",
        dest="max_requests",
        type=int,
        default=int(os.getenv("MAX_REQUESTS_PER_RUN", os.getenv("MAX_PAGES_PER_RUN", "180"))),
        help="Tek çalıştırmada yapılacak maksimum API isteği sayısı (varsayılan: 180)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=int(os.getenv("BATCH_SIZE", "2")),
        help="Tek API isteğinde gönderilecek sayfa sayısı (kalite için önerilen: 2)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=float(os.getenv("REQUEST_DELAY_SECONDS", "4.2")),
        help="İstekler arası bekleme süresi (saniye)",
    )
    parser.add_argument(
        "--reprocess",
        type=str,
        default="",
        help="Belirli bir book_id'yi sıfırlayıp yeni motorla baştan işler (ör: 10-sinif_cografya-meb-72)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="API çağırmadan hangi batch'lerin işleneceğini göster",
    )
    parser.add_argument(
        "--rebuild-index",
        action="store_true",
        help="Sadece data/books.json kataloğunu yeniden oluştur",
    )
    args = parser.parse_args()

    if args.reprocess.strip():
        reset_book_for_reprocess(args.reprocess.strip())

    if args.rebuild_index:
        rebuild_books_index()
        print("data/books.json yeniden oluşturuldu.")
        return

    process_all_pdfs(
        max_requests=args.max_requests,
        batch_size=max(1, args.batch_size),
        delay=args.delay,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
