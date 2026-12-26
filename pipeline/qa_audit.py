"""
2 Katmanlı Otomatik Cevap Kalite Kontrolü (QA Auditor & Auto-Fixer)

Katman 1 (0 API maliyeti, <1 sn):
  - Atlanan soru numaraları (ör: 1 olmadan 2'den başlama, 1-2-4 atlaması)
  - Atlanan alt şıklar (ör: a, c -> b eksik)
  - Kaçamak/tembel cevaplar ("grafik çizilir", "tablo doldurulur", "öğrenci yapar")
  - Eksik/bozuk tablolar (boş satır, eksik sütun, çoğunluğu boş hücre)
  - Çizim istenip svg_diagram üretilmemiş sayfalar
  - Geçersiz çoktan seçmeli / doğru-yanlış yanıtları

Katman 2 (--fix, 4 anahtar Round-Robin + Gemini 3 Flash Denetmen Öğretmen):
  - Yalnızca Katman 1'de şüpheli işaretlenen (veya henüz denetlenmemiş sayısal) sayfaları
    orijinal PDF görseli + ham metin + mevcut JSON + hata listesiyle birlikte denetleyip
    eksikleri/hataları doğrudan onarır ve qa_verified=True olarak işaretler.
"""

from __future__ import annotations

import argparse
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
    DATA_DIR,
    PDF_DIR,
    SYSTEM_PROMPT,
    PageAnswerResult,
    get_gemini_models,
)
from process_pdfs import (
    extract_page_text,
    load_api_keys,
    load_json,
    normalize_activities,
    rebuild_books_index,
    render_page_jpeg,
    sanitize_svg,
    save_json,
)

QA_REPORT_PATH = DATA_DIR / "qa_report.json"

LAZY_PATTERNS = [
    r"\bgrafi[ğg]i?\s+çizilir\b",
    r"\bgrafik\s+oluşturulur\b",
    r"\btablo\s+doldurulur\b",
    r"\bşema\s+doldurulur\b",
    r"\böğrenci\s+tarafından\s+(?:doldurulur|yapılır|çizilir|yazılır)\b",
    r"\bkendiniz\s+(?:yapınız|çiziniz|doldurunuz)\b",
    r"\bkendi\s+(?:hatırlama|görüşüne|seçtiği)\b",
    r"\bişaretleyeceği\s+alandır\b",
    r"\byazacaktır\b",
]

QA_REVIEWER_PROMPT = (
    SYSTEM_PROMPT
    + """

EK DENETMEN ÖĞRETMEN GÖREVİ (KALİTE KONTROL):
Sana bir ders kitabı sayfasının görüntüsü, ham metni, daha önce üretilmiş MEVCUT CEVAP JSON'u ve tespit edilen OLASI HATALAR listesi verilecek.
1. Sayfadaki TÜM soruları (1., 2., 3. ... ve a, b, c, ç alt şıkları) tek tek kontrol et; atlanmış tek bir soru bile varsa EKLE.
2. Matematik, Fizik, Kimya, Biyoloji ve Türkçe cevaplarının bilimsel/işlemsel doğruluğunu kontrol et; hata varsa DÜZELT.
3. Eksik veya boş tablo varsa kitaptaki tablonun TÜM sütun ve satırlarını birebir doldur.
4. Sayısal grafik (sütun/çizgi/pasta) sorusu varsa `chart` alanını doldur; geometrik şekil, fizik x-t/v-t grafiği, kuvvet vektörü, elektrik devresi, kimya modeli, besin piramidi, kavram haritası veya Venn şeması gerekiyorsa "çizilir" yazmak yerine şeffaf arka planlı temiz `svg_diagram` çiz.
5. Çıktı olarak bu sayfanın DÜZELTİLMİŞ, EKSİKSİZ tam PageAnswerResult JSON'unu döndür.
"""
)


def extract_leading_int(label: str) -> int | None:
    m = re.match(r"^\s*(?:soru\s*)?(\d+)(?:\s*[.)\-]|$)", label.strip(), flags=re.I)
    if m:
        return int(m.group(1))
    return None


def extract_leading_letter(label: str) -> str | None:
    m = re.match(r"^\s*([a-eç])\s*[.)]", label.strip(), flags=re.I)
    if m:
        return m.group(1).lower()
    return None


FOREIGN_SCRIPT_RE = re.compile(
    r"[\u0400-\u04ff\u0590-\u06ff\u0900-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]"
)
FOREIGN_SCRIPT_NO_ARABIC_RE = re.compile(
    r"[\u0400-\u04ff\u0900-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]"
)


def audit_page_deterministic(page_obj: dict, book_id: str = "") -> list[str]:
    """Tek bir cevap sayfası üzerinde 0 API maliyetli kalite kontrol kurallarını çalıştırır."""
    issues: list[str] = []
    activities = page_obj.get("activities") or []
    if not activities:
        return ["Sayfada hiç etkinlik yok."]

    raw_dump = json.dumps(activities, ensure_ascii=False)
    check_re = FOREIGN_SCRIPT_NO_ARABIC_RE if "arapca" in book_id else FOREIGN_SCRIPT_RE
    if check_re.search(raw_dump):
        issues.append("Yabancı alfabe (Tayca/Farsça/Kiril/Çince vb.) karakter kayması tespit edildi.")

    for act in activities:
        title = act.get("title") or "Adsız Etkinlik"
        atype = act.get("type") or "qa"
        items = act.get("items") or []
        headers = act.get("table_headers") or []
        rows = act.get("table_rows") or []
        chart = act.get("chart")
        has_chart = isinstance(chart, dict) and len(chart.get("labels") or []) >= 2 and len(chart.get("labels") or []) == len(chart.get("values") or [])
        has_svg = bool((act.get("svg_diagram") or "").strip() and "<svg" in (act.get("svg_diagram") or "").lower())
        has_visual = has_chart or has_svg

        # 1) Tablo bütünlüğü
        if atype == "table":
            if not headers or not rows:
                issues.append(f"[{title}] Tablo başlık veya satırları eksik.")
            else:
                empty_cells = sum(1 for r in rows for c in r if not str(c).strip())
                total_cells = sum(len(r) for r in rows)
                if total_cells > 0 and (empty_cells / total_cells) > 0.65:
                    issues.append(f"[{title}] Tablo hücrelerinin çoğu boş bırakılmış.")

        # 2) Grafik/çizim bütünlüğü
        if atype == "diagram" and not has_visual and not items and not rows:
            issues.append(f"[{title}] Grafik/şema etkinliği ama içerik boş.")

        # 3) Boş içerik
        if not items and not rows and not has_visual:
            issues.append(f"[{title}] Etkinlik içeriği tamamen boş.")

        # 4) Kaçamak / tembel cevap tespiti
        for it in items:
            ans = (it.get("answer") or "").strip()
            if not ans or ans in {"-", "...", "?"}:
                issues.append(f"[{title}] '{it.get('label')}' cevabı boş.")
                continue
            low = ans.lower()
            for pat in LAZY_PATTERNS:
                if re.search(pat, low) and not has_visual and not rows:
                    issues.append(f"[{title}] '{it.get('label')}' için kaçamak cevap ('{ans[:55]}...').")
                    break

        # 5) Çoktan seçmeli / Doğru-Yanlış format kontrolü
        if atype == "multiple_choice":
            for it in items:
                ans = (it.get("answer") or "").strip()
                if not re.match(r"^[A-E]\b", ans, flags=re.I):
                    issues.append(f"[{title}] '{it.get('label')}' test şıkkı belirsiz: '{ans[:30]}'.")
                    break

        # 6) Atlanan soru numarası kontrolü (ör: 1 olmadan 2'den başlama, veya 1,2,4 -> 3 eksik)
        nums = [extract_leading_int(it.get("label", "")) for it in items]
        nums = [n for n in nums if n is not None]
        if len(nums) >= 2:
            # Aynı numara tekrar ediyorsa benzersiz sırala (ör: "2. Soru (1)", "2. Soru (2)")
            uniq = sorted(set(nums))
            if uniq[0] in (2, 3) and not any(k in title.lower() for k in ["devam", "2.", "3."]):
                issues.append(f"[{title}] Soru numaraları {uniq[0]}'den başlıyor (1. soru atlanmış olabilir).")
            for a, b in zip(uniq, uniq[1:]):
                if b - a > 1 and b - a <= 4:
                    issues.append(f"[{title}] {a} ile {b} arasındaki soru(lar) atlanmış olabilir.")
                    break
        elif len(nums) == 1 and nums[0] in (2, 3) and not re.search(rf"\b{nums[0]}\.\s*(soru|etkinlik)", title.lower()):
            issues.append(f"[{title}] Yalnızca {nums[0]}. soru yanıtlanmış (1. soru atlanmış olabilir).")

        # 7) Atlanan alt şık kontrolü (a, b, c, ç, d)
        letters = [extract_leading_letter(it.get("label", "")) for it in items]
        letters = [ch for ch in letters if ch is not None]
        if len(letters) >= 2:
            tr_order = ["a", "b", "c", "ç", "d", "e"]
            idxs = [tr_order.index(ch) for ch in letters if ch in tr_order]
            if idxs and min(idxs) == 1:
                issues.append(f"[{title}] Alt şıklar 'b)' ile başlıyor ('a)' atlanmış olabilir).")

    return issues


def scan_all_books() -> dict:
    """Tüm cevap dosyalarını 0 maliyetle tarar ve rapor çıkarır."""
    ANSWERS_DIR.mkdir(parents=True, exist_ok=True)
    total_pages = 0
    verified_pages = 0
    flagged: list[dict] = []

    for ans_file in sorted(ANSWERS_DIR.glob("*.json")):
        data = load_json(ans_file, {})
        book_id = data.get("book_id")
        if not book_id:
            continue
        for page_key, page_obj in sorted(data.get("pages", {}).items(), key=lambda kv: int(kv[0])):
            total_pages += 1
            if page_obj.get("qa_verified"):
                verified_pages += 1
            issues = audit_page_deterministic(page_obj, book_id=book_id)
            if issues:
                flagged.append(
                    {
                        "book_id": book_id,
                        "title": data.get("title", book_id),
                        "page_key": page_key,
                        "pdf_page": page_obj.get("pdf_page") or int(page_key),
                        "issues": issues,
                    }
                )

    clean_pages = total_pages - len(flagged)
    score = round((clean_pages / total_pages) * 100, 1) if total_pages > 0 else 100.0
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_pages": total_pages,
        "clean_pages": clean_pages,
        "flagged_pages_count": len(flagged),
        "qa_verified_pages": verified_pages,
        "quality_score_pct": score,
        "flagged": flagged[:200],
    }
    save_json(QA_REPORT_PATH, report)
    return report


def fix_flagged_pages(max_fixes: int, delay: float) -> int:
    """Katman 1'de işaretlenen sayfaları orijinal PDF varsa Gemini 3 Flash Denetmen ile onarır."""
    import fitz
    from google import genai
    from google.genai import types

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    report = scan_all_books()
    flagged = report.get("flagged", [])

    if not flagged:
        print(f"[QA TEMİZ] Tüm {report['total_pages']} sayfa kalite kontrolünden geçti (Skor: %{report['quality_score_pct']}).")
        return 0

    print(
        f"[QA TARAMA] {report['total_pages']} sayfadan {len(flagged)} şüpheli sayfa bulundu "
        f"(Skor: %{report['quality_score_pct']}). Onarım başlıyor..."
    )

    api_keys = load_api_keys()
    if not api_keys:
        print("[QA UYARI] API anahtarı bulunamadı; yalnızca rapor oluşturuldu.")
        return 0

    models = get_gemini_models()
    model_idx = 0
    valid_keys = list(enumerate(api_keys, start=1))
    active_keys = list(valid_keys)
    rr_cursor = 0
    clients_by_key = {k: genai.Client(api_key=k) for k in api_keys}

    sources_data = load_json(DATA_DIR / "sources.json", {"sources": []})
    filename_by_book = {s["book_id"]: s["filename"] for s in sources_data.get("sources", []) if "book_id" in s}

    # Kitap bazlı grupla ki aynı PDF tekrar tekrar açılmasın
    by_book: dict[str, list[dict]] = {}
    for item in flagged:
        by_book.setdefault(item["book_id"], []).append(item)

    fixes_done = 0
    quota_exhausted = False

    for book_id, items in by_book.items():
        if quota_exhausted or fixes_done >= max_fixes:
            break

        pdf_name = filename_by_book.get(book_id)
        pdf_path = (PDF_DIR / pdf_name) if pdf_name else None
        if not pdf_path or not pdf_path.exists():
            # PDF diskte/önbellekte yoksa sessizce geç (bir sonraki turda inince onarılır)
            continue

        book_file = ANSWERS_DIR / f"{book_id}.json"
        book_data = load_json(book_file, {})
        if not book_data:
            continue

        doc = fitz.open(pdf_path)
        changed = False

        for item in items:
            if quota_exhausted or fixes_done >= max_fixes:
                break

            page_key = item["page_key"]
            pdf_page = int(item["pdf_page"])
            page_idx = pdf_page - 1
            if page_idx < 0 or page_idx >= len(doc):
                continue

            current_page_obj = book_data.get("pages", {}).get(page_key)
            if not current_page_obj:
                continue

            img_bytes = render_page_jpeg(doc, page_idx, dpi=145, quality=88)
            ctx_bytes = render_page_jpeg(doc, page_idx - 1, dpi=130, quality=84) if page_idx > 0 else None
            raw_text = extract_page_text(doc, page_idx)

            contents = []
            if ctx_bytes is not None:
                contents.append("BAĞLAM SAYFASI (Sadece metin/bağlam için):")
                contents.append(types.Part.from_bytes(data=ctx_bytes, mime_type="image/jpeg"))

            contents.append(
                f"DENETLENECEK HEDEF SAYFA (Kitap: {book_data.get('title')}, pdf_page={pdf_page}):\n"
                f"TESPİT EDİLEN OLASI HATALAR: {'; '.join(item['issues'])}\n"
                f"MEVCUT CEVAP JSON:\n{json.dumps(current_page_obj, ensure_ascii=False)}\n"
                f"[SAYFA HAM METNİ]:\n{raw_text}\n"
                "Lütfen sayfadaki TÜM soruları, tabloları ve çizimleri kontrol edip EKSİKSİZ ve DOĞRU düzeltilmiş JSON'u döndür:"
            )
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))

            fixed_res = None
            used_tag = ""
            while model_idx < len(models):
                current_model = models[model_idx]
                if not active_keys:
                    model_idx += 1
                    if model_idx >= len(models) or not valid_keys:
                        quota_exhausted = True
                        break
                    active_keys = list(valid_keys)
                    rr_cursor = 0
                    continue

                rr_cursor = rr_cursor % len(active_keys)
                key_num, current_key = active_keys[rr_cursor]
                client = clients_by_key[current_key]
                used_tag = f"{current_model}#Key{key_num}"

                try:
                    resp = client.models.generate_content(
                        model=current_model,
                        contents=contents,
                        config=types.GenerateContentConfig(
                            system_instruction=QA_REVIEWER_PROMPT,
                            response_mime_type="application/json",
                            response_schema=PageAnswerResult,
                            temperature=0.1,
                        ),
                    )
                    fixed_res = PageAnswerResult.model_validate_json(resp.text)
                    rr_cursor = (rr_cursor + 1) % len(active_keys)
                    break
                except Exception as exc:
                    msg = str(exc)
                    if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                        active_keys.pop(rr_cursor)
                        continue
                    elif "401" in msg or "403" in msg or "API_KEY_INVALID" in msg:
                        active_keys.pop(rr_cursor)
                        valid_keys = [(n, k) for n, k in valid_keys if n != key_num]
                        continue
                    else:
                        print(f"  [QA HATA - {used_tag}] {book_id} s.{page_key}: {exc}")
                        rr_cursor = (rr_cursor + 1) % max(1, len(active_keys))
                        break

            if quota_exhausted:
                break

            if fixed_res and fixed_res.has_questions and fixed_res.activities:
                book_data["pages"][page_key] = {
                    "page": int(page_key),
                    "pdf_page": pdf_page,
                    "qa_verified": True,
                    "activities": normalize_activities(fixed_res),
                }
                changed = True
                fixes_done += 1
                print(f"  ✓ [QA ONARILDI - {used_tag}] {book_id} Sayfa {page_key}")
                time.sleep(max(1.0, delay / max(1, len(active_keys))))

        if changed:
            book_data["updated_at"] = datetime.now(timezone.utc).isoformat()
            save_json(book_file, book_data)
        doc.close()

    if fixes_done > 0:
        rebuild_books_index()
    final_report = scan_all_books()
    print(
        f"[QA ÖZET] {fixes_done} sayfa onarıldı. Güncel kalite skoru: "
        f"%{final_report['quality_score_pct']} ({final_report['clean_pages']}/{final_report['total_pages']} temiz)"
    )
    return fixes_done


def main() -> None:
    parser = argparse.ArgumentParser(description="HızlıCevap 2 Katmanlı Kalite Kontrol Motoru")
    parser.add_argument(
        "--fix",
        action="store_true",
        help="Şüpheli bulunan sayfaları Gemini Denetmen ile otomatik onar.",
    )
    parser.add_argument(
        "--max-fixes",
        type=int,
        default=int(os.getenv("QA_MAX_FIXES", "40")),
        help="Tek çalıştırmada onarılacak maksimum şüpheli sayfa sayısı (varsayılan: 40).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=float(os.getenv("REQUEST_DELAY_SECONDS", "4.2")),
        help="İstekler arası temel bekleme süresi.",
    )
    args = parser.parse_args()

    if args.fix:
        fix_flagged_pages(max_fixes=args.max_fixes, delay=args.delay)
    else:
        rep = scan_all_books()
        print(
            f"QA Raporu: {rep['total_pages']} sayfa tarandı | "
            f"{rep['clean_pages']} temiz | {rep['flagged_pages_count']} şüpheli | "
            f"Skor: %{rep['quality_score_pct']}"
        )


if __name__ == "__main__":
    main()
