"""
PDF -> Kısa & Öz Cevap Anahtarı Üretim Motoru ($0 Gemini Free Tier + SHA-256 Önbellek)

Özellikler:
- Her PDF'in SHA-256 hash'ini hesaplar. PDF değişmediyse 0 API çağrısı ile atlar.
- Sayfa bazında ilerlemeyi anında kaydeder; kota dolsa veya durdurulsa kaldığı sayfadan devam eder.
- Önceki sayfayı bağlam (okuma metni vb.) olarak birlikte gönderir, sadece hedef sayfayı cevaplar.
- Çıktıları doğrudan web sitesinin okuyacağı data/answers/<book_id>.json ve data/books.json'a yazar.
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
    DATA_DIR,
    MANIFEST_PATH,
    PDF_DIR,
    SOURCES_PATH,
    SYSTEM_PROMPT,
    PageAnswerResult,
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


def render_page_png(doc: fitz.Document, page_index: int, dpi: int = 130) -> bytes:
    page = doc.load_page(page_index)
    pix = page.get_pixmap(dpi=dpi)
    return pix.tobytes("png")


def should_preskip_page(doc: fitz.Document, page_index: int) -> bool:
    """Kapak / boş sayfa gibi aşikar sayfaları API harcamadan ele."""
    if page_index == 0:
        return True  # Kapak sayfası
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


def call_gemini_page(
    client: genai.Client,
    model: str,
    target_png: bytes,
    prev_png: bytes | None,
    pdf_page_num: int,
    book_title: str,
) -> PageAnswerResult:
    contents = []
    if prev_png is not None:
        contents.append("ÖNCEKİ SAYFA (Sadece okuma metni/bağlam için, bunu cevaplama):")
        contents.append(types.Part.from_bytes(data=prev_png, mime_type="image/png"))

    contents.append(
        f"HEDEF SAYFA (Kitap: {book_title}, PDF Sayfa: {pdf_page_num}). "
        "Sadece bu sayfadaki soru/etkinlikleri kısa, öz ve doğru şekilde cevapla:"
    )
    contents.append(types.Part.from_bytes(data=target_png, mime_type="image/png"))

    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=PageAnswerResult,
            temperature=0.1,
        ),
    )
    return PageAnswerResult.model_validate_json(response.text)


def process_all_pdfs(max_pages: int, delay: float, dry_run: bool = False) -> None:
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

    pages_used_this_run = 0
    quota_exhausted = False

    for pdf_path in pdf_files:
        if quota_exhausted or pages_used_this_run >= max_pages:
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

        # Hash aynıysa ve kitap tamamen bittiyse 0 maliyetle atla!
        if entry and entry.get("pdf_hash") == current_hash and entry.get("completed") is True:
            print(f"[ÖNBELLEK - ATLANDI] {meta['title']} (PDF değişmemiş, zaten tamamlandı)")
            continue

        doc = fitz.open(pdf_path)
        total_pdf_pages = len(doc)

        # Yeni PDF yüklendiyse (hash değiştiyse) kaydı sıfırla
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

        for idx in range(total_pdf_pages):
            pdf_page_num = idx + 1
            if pdf_page_num in processed_set:
                continue

            if pages_used_this_run >= max_pages:
                print(f"[KOTA LİMİTİ] Bu çalıştırma için {max_pages} sayfa limitine ulaşıldı. Yarın kaldığı yerden devam edecek.")
                break

            if should_preskip_page(doc, idx):
                processed_set.add(pdf_page_num)
                entry["processed_pdf_pages"] = sorted(processed_set)
                continue

            if dry_run:
                print(f"  [DRY-RUN] {book_id} PDF sayfa {pdf_page_num} işlenecek.")
                pages_used_this_run += 1
                continue

            target_png = render_page_png(doc, idx)
            prev_png = render_page_png(doc, idx - 1) if idx > 0 else None

            retries = 0
            while retries < 3:
                try:
                    result = call_gemini_page(client, model, target_png, prev_png, pdf_page_num, meta["title"])
                    pages_used_this_run += 1

                    if result.has_questions and result.activities:
                        display_page = result.book_page_number or pdf_page_num
                        book_data["pages"][str(display_page)] = {
                            "page": display_page,
                            "pdf_page": pdf_page_num,
                            "activities": [a.model_dump() for a in result.activities],
                        }
                        book_data["updated_at"] = datetime.now(timezone.utc).isoformat()
                        save_json(book_file, book_data)
                        print(f"  [CEVAPLANDI] Sayfa {display_page} ({len(result.activities)} etkinlik)")
                    else:
                        print(f"  [SORU YOK] PDF sayfa {pdf_page_num}")

                    processed_set.add(pdf_page_num)
                    entry["processed_pdf_pages"] = sorted(processed_set)
                    entry["updated_at"] = datetime.now(timezone.utc).isoformat()
                    save_json(MANIFEST_PATH, manifest)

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
                        print(f"  [HATA] PDF sayfa {pdf_page_num}: {exc}")
                        break

            if quota_exhausted:
                break

        if not dry_run and len(processed_set) >= total_pdf_pages:
            entry["completed"] = True
            entry["updated_at"] = datetime.now(timezone.utc).isoformat()
            save_json(MANIFEST_PATH, manifest)
            print(f"[TAMAMLANDI] {meta['title']} tamamen bitti!")

        doc.close()

    if not dry_run:
        rebuild_books_index()
        print(f"\nÖzet: Bu çalıştırmada {pages_used_this_run} sayfa API ile işlendi. Katalog güncellendi.")


def main() -> None:
    parser = argparse.ArgumentParser(description="MEB/Ders Kitabı PDF -> Cevap Motoru")
    parser.add_argument(
        "--max-pages",
        type=int,
        default=int(os.getenv("MAX_PAGES_PER_RUN", "200")),
        help="Tek çalıştırmada işlenecek maksimum sayfa sayısı (varsayılan: 200)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=float(os.getenv("REQUEST_DELAY_SECONDS", "4.5")),
        help="İstekler arası bekleme süresi (saniye)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="API çağırmadan hangi sayfaların işleneceğini göster",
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

    process_all_pdfs(max_pages=args.max_pages, delay=args.delay, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
