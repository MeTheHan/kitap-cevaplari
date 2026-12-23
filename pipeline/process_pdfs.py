"""
PDF -> Kısa & Öz Cevap Anahtarı Üretim Motoru (Turbo Batch + %100 Gemini Kalitesi + SHA-256 Önbellek)

Özellikler:
- Tek Gemini isteğinde 5 sayfayı birden (batch) işler -> aynı ücretsiz kotayla 5x daha fazla sayfa!
- Sıkıştırılmış net JPEG (dpi=115, quality=82) kullanır -> ~5x daha küçük payload, daha hızlı yanıt.
- Her PDF'in SHA-256 hash'ini hesaplar. PDF değişmediyse 0 API çağrısı ile atlar.
- Sayfa bazında ilerlemeyi anında kaydeder; kota dolsa veya durdurulsa kaldığı sayfadan devam eder.
- Batch başarısız olursa otomatik olarak tekil sayfa moduna düşer; hiçbir sayfa kaybolmaz.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import fitz  # PyMuPDF
from dotenv import load_dotenv
from google import genai
from google.genai import types

from config import (
    ANSWERS_DIR,
    BOOKS_INDEX_PATH,
    MANIFEST_PATH,
    PDF_DIR,
    SOURCES_PATH,
    SYSTEM_PROMPT,
    BatchPageAnswerResult,
    get_gemini_model,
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
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def render_page_jpeg(doc: fitz.Document, page_index: int, dpi: int = 115, quality: int = 82) -> bytes:
    page = doc.load_page(page_index)
    pix = page.get_pixmap(dpi=dpi)
    return pix.tobytes("jpeg", jpg_quality=quality)


def should_preskip_page(doc: fitz.Document, page_index: int) -> bool:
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


def call_gemini_batch(
    client: genai.Client,
    model: str,
    target_pages: list[tuple[int, bytes]],
    context_img: bytes | None,
    book_title: str,
) -> BatchPageAnswerResult:
    contents = []
    if context_img is not None:
        contents.append("BAĞLAM SAYFASI (Sadece okuma metni/bağlam için, bunu cevaplama ve listeye ekleme):")
        contents.append(types.Part.from_bytes(data=context_img, mime_type="image/jpeg"))

    page_nums = [p for p, _ in target_pages]
    contents.append(
        f"Kitap: {book_title}. Aşağıdaki {len(target_pages)} HEDEF SAYFAYI (PDF sayfa numaraları: {page_nums}) "
        "sırayla incele ve her biri için pdf_page alanını tam eşleştirerek kısa, öz, %100 doğru JSON cevap döndür:"
    )
    for pdf_page_num, img_bytes in target_pages:
        contents.append(f"--- HEDEF SAYFA (pdf_page={pdf_page_num}) ---")
        contents.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))

    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=BatchPageAnswerResult,
            temperature=0.1,
        ),
    )
    return BatchPageAnswerResult.model_validate_json(response.text)


def process_all_pdfs(
    max_requests: int,
    batch_size: int,
    delay: float,
    dry_run: bool = False,
) -> None:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not dry_run and (not api_key or api_key == "your_free_gemini_api_key_here"):
        print("HATA: GEMINI_API_KEY tanımlı değil. .env dosyasını veya ortam değişkenini ayarlayın.")
        sys.exit(1)

    model = get_gemini_model()
    client = None if dry_run else genai.Client(api_key=api_key)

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

        # İşlenecek sayfaları topla, kapak/boş sayfaları 0 API çağrısıyla ele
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

        # Sayfaları batch_size'lık gruplar halinde işle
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
            target_payload = [(i + 1, render_page_jpeg(doc, i)) for i in batch_indices]

            retries = 0
            batch_ok = False
            while retries < 3:
                try:
                    batch_res = call_gemini_batch(client, model, target_payload, context_img, meta["title"])
                    requests_used += 1
                    batch_ok = True

                    by_pdf_page = {p.pdf_page: p for p in batch_res.pages}
                    answered_in_batch = 0

                    for pdf_page_num in batch_nums:
                        res = by_pdf_page.get(pdf_page_num)
                        if res is None:
                            # Model bu sayfayı atladıysa işlenmiş sayma, sonraki turda tekil/tekrar denenir
                            continue
                        if res.has_questions and res.activities:
                            display_page = res.book_page_number or pdf_page_num
                            book_data["pages"][str(display_page)] = {
                                "page": display_page,
                                "pdf_page": pdf_page_num,
                                "activities": [a.model_dump() for a in res.activities],
                            }
                            answered_in_batch += 1
                        processed_set.add(pdf_page_num)
                        pages_processed += 1

                    now_iso = datetime.now(timezone.utc).isoformat()
                    if answered_in_batch > 0:
                        book_data["updated_at"] = now_iso
                        save_json(book_file, book_data)

                    entry["processed_pdf_pages"] = sorted(processed_set)
                    entry["updated_at"] = now_iso
                    save_json(MANIFEST_PATH, manifest)
                    print(
                        f"  [BATCH OK] PDF {batch_nums[0]}–{batch_nums[-1]} -> "
                        f"{answered_in_batch}/{len(batch_nums)} sayfada cevap bulundu "
                        f"(istek #{requests_used})"
                    )
                    time.sleep(delay)
                    break

                except Exception as exc:
                    msg = str(exc)
                    if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                        retries += 1
                        if retries >= 3:
                            print("  [GÜNLÜK KOTA DOLDU] Güvenli durduruluyor; ilerleme kaydedildi.")
                            quota_exhausted = True
                            break
                        wait_s = 20 * retries
                        print(f"  [HIZ LİMİTİ] {wait_s}sn bekleniyor...")
                        time.sleep(wait_s)
                    elif "404" in msg or "401" in msg or "403" in msg or "API_KEY_INVALID" in msg:
                        print(f"  [KRİTİK API HATASI] Durduruluyor: {exc}")
                        quota_exhausted = True
                        break
                    else:
                        print(f"  [BATCH HATA] PDF {batch_nums}: {exc}")
                        break

            # Batch JSON/şema hatası verdiyse tek tek sayfa kurtarma denemesi (kalite & kayıpsızlık için)
            if not batch_ok and not quota_exhausted and len(batch_indices) > 1:
                print(f"  [KURTARMA] PDF {batch_nums} tekil sayfa olarak deneniyor...")
                for single_idx in batch_indices:
                    if quota_exhausted or requests_used >= max_requests:
                        break
                    p_num = single_idx + 1
                    try:
                        c_img = render_page_jpeg(doc, single_idx - 1) if single_idx > 0 else None
                        s_res = call_gemini_batch(
                            client, model, [(p_num, render_page_jpeg(doc, single_idx))], c_img, meta["title"]
                        )
                        requests_used += 1
                        if s_res.pages:
                            res = s_res.pages[0]
                            if res.has_questions and res.activities:
                                d_page = res.book_page_number or p_num
                                book_data["pages"][str(d_page)] = {
                                    "page": d_page,
                                    "pdf_page": p_num,
                                    "activities": [a.model_dump() for a in res.activities],
                                }
                                book_data["updated_at"] = datetime.now(timezone.utc).isoformat()
                                save_json(book_file, book_data)
                            processed_set.add(p_num)
                            pages_processed += 1
                            entry["processed_pdf_pages"] = sorted(processed_set)
                            save_json(MANIFEST_PATH, manifest)
                        time.sleep(delay)
                    except Exception as single_exc:
                        print(f"    [TEKİL HATA] Sayfa {p_num}: {single_exc}")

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
    parser = argparse.ArgumentParser(description="MEB/Ders Kitabı PDF -> Cevap Motoru (Turbo Batch)")
    parser.add_argument(
        "--max-requests",
        "--max-pages",
        dest="max_requests",
        type=int,
        default=int(os.getenv("MAX_REQUESTS_PER_RUN", os.getenv("MAX_PAGES_PER_RUN", "180"))),
        help="Tek çalıştırmada yapılacak maksimum API isteği sayısı (batch=5 ile 180 istek = ~900 sayfa)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=int(os.getenv("BATCH_SIZE", "5")),
        help="Tek API isteğinde gönderilecek sayfa sayısı (varsayılan: 5)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=float(os.getenv("REQUEST_DELAY_SECONDS", "4.2")),
        help="İstekler arası bekleme süresi (saniye)",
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
