"""
TYMM / MEB Otomatik Ders Kitabı Keşif ve İndirme Motoru (Ortaokul 5-8 & Lise 9-12)

Kaynak: https://tymm.meb.gov.tr/ders-kitaplari/temel-egitim ve /ortaogretim
Özellikler:
- Ortaokul (5, 6, 7, 8) ve Lise (9, 10, 11, 12) tüm dersleri ve öğrenci kitaplarını otomatik tarar.
- Öğretmen kılavuz kitaplarını otomatik eler.
- Bulunan kitapları data/sources.json dosyasına yazar.
- data/manifest.json kontrolü yapar: Daha önce aynı PDF URL'si ile tamamlanmış kitapları ASLA tekrar indirmez.
- GitHub Actions disk/süre tasarrufu için --max-download parametresiyle yalnızca sıradaki N tamamlanmamış kitabı indirir.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests

from config import MANIFEST_PATH, PDF_DIR, SOURCES_PATH, slugify

BASE_URL = "https://tymm.meb.gov.tr"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
}

# tymm.meb.gov.tr kademe ve sinifId eşleştirmeleri
GRADE_TARGETS = [
    # Ortaokul (kademe=2 -> temel-egitim)
    {"grade": 5, "kademe": 2, "sinif_id": 6},
    {"grade": 6, "kademe": 2, "sinif_id": 7},
    {"grade": 7, "kademe": 2, "sinif_id": 8},
    {"grade": 8, "kademe": 2, "sinif_id": 9},
    # Lise (kademe=3 -> ortaogretim)
    {"grade": 9, "kademe": 3, "sinif_id": 11},
    {"grade": 10, "kademe": 3, "sinif_id": 12},
    {"grade": 11, "kademe": 3, "sinif_id": 13},
    {"grade": 12, "kademe": 3, "sinif_id": 14},
]

# Öncelikli (en çok aranan) dersler kuyrukta en öne alınır
PRIORITY_SUBJECTS = [
    "edebiyat",
    "matematik",
    "fizik",
    "kimya",
    "biyoloji",
    "tarih",
    "cografya",
    "ingilizce",
    "felsefe",
    "din-kulturu",
    "turkce",
    "fen-bilimleri",
    "sosyal-bilgiler",
    "inkilap",
]

SKIP_KEYWORDS = [
    "öğretmen kılavuz",
    "ogretmen kilavuz",
    "kılavuz kitabı",
    "kilavuz kitabi",
    "öğretmen kitabı",
]


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def clean_subject_name(ders_adi: str) -> str:
    # "Matematik Dersi (Temel Eğitim)" -> "Matematik"
    cleaned = re.sub(r"\s*\([^)]*\)", "", ders_adi).strip()
    cleaned = re.sub(r"\s+Dersi$", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned or ders_adi.strip()


def is_teacher_guide(title: str) -> bool:
    low = title.lower()
    return any(k in low for k in SKIP_KEYWORDS)


def extract_pdf_url(session: requests.Session, detail_path: str) -> str | None:
    url = urljoin(BASE_URL, detail_path)
    resp = session.get(url, timeout=20)
    resp.raise_for_status()
    matches = re.findall(r'["\']((?:https?://[^"\']+)?/assets/pdf/[^"\']+\.pdf)["\']', resp.text, re.I)
    if not matches:
        return None
    return urljoin(BASE_URL, matches[0])


def priority_key(item: dict) -> tuple[int, int, int, str]:
    # Lise (9-12) öncelikli (0), Ortaokul (5-8) ikinci sırada (1)
    level_prio = 0 if item["grade"] >= 9 else 1
    sub = item["subject_slug"]
    sub_prio = len(PRIORITY_SUBJECTS)
    for i, key in enumerate(PRIORITY_SUBJECTS):
        if key in sub:
            sub_prio = i
            break
    return (level_prio, sub_prio, item["grade"], item["title"])


def discover_tymm_books() -> list[dict]:
    session = requests.Session()
    session.headers.update(HEADERS)

    existing_data = load_json(SOURCES_PATH, {"sources": []})
    existing_by_id = {
        s["tymm_id"]: s for s in existing_data.get("sources", []) if "tymm_id" in s
    }

    discovered: dict[int, dict] = {}
    print("TYMM (tymm.meb.gov.tr) ortaokul ve lise kitapları taranıyor...")

    for target in GRADE_TARGETS:
        grade = target["grade"]
        kademe = target["kademe"]
        sinif_id = target["sinif_id"]

        try:
            r = session.get(
                f"{BASE_URL}/Ders/GetDerslerBySinif",
                params={"sinifId": sinif_id, "kademe": kademe},
                timeout=20,
            )
            r.raise_for_status()
            dersler = r.json()
        except Exception as exc:
            print(f"  [HATA] {grade}. Sınıf dersleri alınamadı: {exc}")
            continue

        grade_count = 0
        for ders in dersler:
            ders_id = ders["id"]
            subject_name = clean_subject_name(ders.get("dersAdi", ""))
            subject_slug = slugify(subject_name)

            try:
                kr = session.get(
                    f"{BASE_URL}/Kitap/GetDersKitaplariBySinifDers",
                    params={"sinifId": sinif_id, "dersId": ders_id, "kademe": kademe},
                    timeout=20,
                )
                kr.raise_for_status()
                kitaplar = kr.json()
            except Exception as exc:
                print(f"  [HATA] {grade}. Sınıf {subject_name} kitapları alınamadı: {exc}")
                continue

            for k in kitaplar:
                tymm_id = k.get("id")
                title = (k.get("title") or "").strip()
                detail_path = (k.get("detailPath") or "").strip()
                if not tymm_id or not detail_path or is_teacher_guide(title):
                    continue
                if tymm_id in discovered:
                    continue

                # Detay sayfasından PDF linkini çek (varsa önceki kayıttan da yenileyebiliriz)
                prev = existing_by_id.get(tymm_id)
                pdf_url = None
                try:
                    pdf_url = extract_pdf_url(session, detail_path)
                except Exception as exc:
                    print(f"  [UYARI] PDF linki alınamadı ({title}): {exc}")
                    if prev:
                        pdf_url = prev.get("pdf_url")

                if not pdf_url:
                    continue

                grade_slug = f"{grade}-sinif"
                # Aynı dersten 1. Kitap / 2. Kitap varsa çakışmasın diye tymm_id ile benzersiz slug
                title_slug = slugify(title)
                # Kısa ve SEO dostu book_slug
                book_slug = f"{subject_slug}-meb-{tymm_id}"
                book_id = f"{grade_slug}_{book_slug}"
                filename = f"{grade_slug}_{subject_slug}_meb-{tymm_id}.pdf"

                discovered[tymm_id] = {
                    "enabled": True,
                    "tymm_id": tymm_id,
                    "book_id": book_id,
                    "grade": grade,
                    "grade_slug": grade_slug,
                    "grade_label": f"{grade}. Sınıf",
                    "subject_slug": subject_slug,
                    "subject": subject_name,
                    "publisher_slug": "meb",
                    "publisher": "MEB Yayınları",
                    "book_slug": book_slug,
                    "title": title,
                    "filename": filename,
                    "detail_url": urljoin(BASE_URL, detail_path),
                    "pdf_url": pdf_url,
                    "title_slug": title_slug,
                }
                grade_count += 1

        print(f"  ✓ {grade}. Sınıf: {grade_count} öğrenci kitabı bulundu.")

    ordered = sorted(discovered.values(), key=priority_key)
    if len(ordered) < 20:
        print(
            f"[UYARI] TYMM'den beklenenden az kitap döndü ({len(ordered)}). "
            "Mevcut data/sources.json korundu (MEB geçici kesintisine karşı güvenlik kilidi)."
        )
        return existing_data.get("sources", [])

    save_json(
        SOURCES_PATH,
        {
            "source_site": "https://tymm.meb.gov.tr/ders-kitaplari",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "total_books": len(ordered),
            "sources": ordered,
        },
    )
    print(f"\nToplam {len(ordered)} ortaokul & lise öğrenci kitabı data/sources.json dosyasına kaydedildi.")
    return ordered


def _download_one_pdf(item: dict) -> bool:
    pdf_url = item["pdf_url"]
    filename = item["filename"]
    target = PDF_DIR / filename

    session = requests.Session()
    session.headers.update(HEADERS)

    for attempt in range(1, 3):
        try:
            print(f"[İNDİRİLİYOR] {item['title']} -> {filename}")
            resp = session.get(pdf_url, timeout=120, stream=True)
            resp.raise_for_status()
            tmp = target.with_suffix(f".pdf.part.{attempt}")
            with tmp.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
            tmp.replace(target)
            print(f"  ✓ İndirildi: {filename} ({target.stat().st_size // 1024} KB)")
            return True
        except Exception as exc:
            print(f"  [UYARI - deneme {attempt}/2] {filename} indirilemedi: {exc}")
            if attempt < 2:
                time.sleep(3)
    return False


def download_pending_pdfs(
    max_download: int = 3,
    grades: list[int] | None = None,
    workers: int = 3,
) -> int:
    data = load_json(SOURCES_PATH, {"sources": []})
    sources = data.get("sources", [])
    manifest = load_json(MANIFEST_PATH, {"books": {}})

    PDF_DIR.mkdir(parents=True, exist_ok=True)
    to_download: list[dict] = []

    for item in sources:
        if len(to_download) >= max_download:
            break
        if not item.get("enabled", True):
            continue
        if grades and item.get("grade") not in grades:
            continue

        book_id = item["book_id"]
        pdf_url = item["pdf_url"]
        filename = item["filename"]
        target = PDF_DIR / filename

        # Zaten aynı URL ile tamamen cevaplandıysa ASLA tekrar indirme!
        m_entry = manifest.get("books", {}).get(book_id)
        url_changed = bool(m_entry and m_entry.get("pdf_url") and m_entry.get("pdf_url") != pdf_url)
        if m_entry and m_entry.get("completed") is True and not url_changed:
            continue

        # Yerelde zaten indirilmişse (ve MEB PDF linkini değiştirmediyse) tekrar indirme
        if target.exists() and target.stat().st_size > 10_000 and not url_changed:
            continue

        to_download.append(item)

    if not to_download:
        print("İndirilecek yeni PDF yok (tüm hedefler zaten önbellekte veya tamamlandı).")
        return 0

    max_w = max(1, min(workers, len(to_download), 3))
    print(f"{len(to_download)} PDF, {max_w} paralel kanaldan indiriliyor...")
    downloaded = 0

    with ThreadPoolExecutor(max_workers=max_w) as pool:
        futures = [pool.submit(_download_one_pdf, item) for item in to_download]
        for fut in as_completed(futures):
            if fut.result():
                downloaded += 1

    print(f"İndirme tamamlandı. Yeni indirilen PDF: {downloaded}/{len(to_download)}")
    return downloaded


def main() -> None:
    parser = argparse.ArgumentParser(description="TYMM MEB Ortaokul & Lise PDF Otomatik Senkronizasyon")
    parser.add_argument(
        "--discover-only",
        action="store_true",
        help="Sadece tymm.meb.gov.tr üzerinden kitap listesini güncelleyip sources.json'a yazar, PDF indirmez.",
    )
    parser.add_argument(
        "--skip-discover",
        action="store_true",
        help="Siteyi yeniden taramadan mevcut sources.json içinden sıradaki PDF'leri indirir.",
    )
    parser.add_argument(
        "--max-download",
        type=int,
        default=3,
        help="Tek seferde indirilecek maksimum tamamlanmamış PDF sayısı (varsayılan: 3).",
    )
    parser.add_argument(
        "--grades",
        type=int,
        nargs="*",
        help="Sadece belirli sınıfları indir (ör: --grades 7 8 9).",
    )
    args = parser.parse_args()

    if not args.skip_discover:
        discover_tymm_books()

    if not args.discover_only:
        download_pending_pdfs(max_download=args.max_download, grades=args.grades)


if __name__ == "__main__":
    main()
