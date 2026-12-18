"""
MEB / OGM Materyal PDF Otomatik Eşitleme Scripti

data/sources.json içindeki kitap PDF URL'lerini kontrol eder:
- ETag / Last-Modified değişmediyse indirmez (bant genişliği ve süre tasarrufu).
- Yeni veya güncellenmiş PDF varsa pdfs/<sinif>-sinif_<ders>_<yayinevi>.pdf olarak indirir.
- Ardından process_pdfs.py çalıştırıldığında sadece yeni/değişen PDF'ler cevaplanır.
"""

from __future__ import annotations

import json
from pathlib import Path
import requests

from config import PDF_DIR, SOURCES_PATH

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; KitapCevaplariBot/1.0; +https://github.com)"
}


def sync_pdfs() -> int:
    if not SOURCES_PATH.exists():
        print(f"Bilgi: '{SOURCES_PATH}' bulunamadı. PDF'leri manuel olarak pdfs/ klasörüne atabilirsiniz.")
        return 0

    data = json.loads(SOURCES_PATH.read_text(encoding="utf-8"))
    sources = data.get("sources", [])
    if not sources:
        print("Bilgi: sources.json içinde tanımlı PDF bağlantısı yok.")
        return 0

    PDF_DIR.mkdir(parents=True, exist_ok=True)
    downloaded = 0

    for item in sources:
        if not item.get("enabled", True):
            continue

        filename = item["filename"]
        url = item["url"]
        target = PDF_DIR / filename

        req_headers = dict(HEADERS)
        if target.exists() and item.get("etag"):
            req_headers["If-None-Match"] = item["etag"]
        if target.exists() and item.get("last_modified"):
            req_headers["If-Modified-Since"] = item["last_modified"]

        try:
            resp = requests.get(url, headers=req_headers, timeout=60, stream=True)
            if resp.status_code == 304:
                print(f"[GÜNCEL] {filename} değişmemiş.")
                continue
            resp.raise_for_status()

            tmp = target.with_suffix(".pdf.part")
            with tmp.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
            tmp.replace(target)

            if resp.headers.get("ETag"):
                item["etag"] = resp.headers["ETag"]
            if resp.headers.get("Last-Modified"):
                item["last_modified"] = resp.headers["Last-Modified"]

            downloaded += 1
            print(f"[İNDİRİLDİ] {filename}")
        except Exception as exc:
            print(f"[HATA] {filename} indirilemedi ({url}): {exc}")

    SOURCES_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"MEB eşitleme tamamlandı. İndirilen/güncellenen PDF: {downloaded}")
    return downloaded


if __name__ == "__main__":
    sync_pdfs()
