from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).resolve().parent.parent
PDF_DIR = ROOT_DIR / "pdfs"
DATA_DIR = ROOT_DIR / "data"
ANSWERS_DIR = DATA_DIR / "answers"
MANIFEST_PATH = DATA_DIR / "manifest.json"
BOOKS_INDEX_PATH = DATA_DIR / "books.json"
SOURCES_PATH = DATA_DIR / "sources.json"

VALID_GRADES = [5, 6, 7, 8, 9, 10, 11, 12]

SUBJECT_LABELS = {
    "turkce": "Türkçe",
    "matematik": "Matematik",
    "fen-bilimleri": "Fen Bilimleri",
    "sosyal-bilgiler": "Sosyal Bilgiler",
    "ingilizce": "İngilizce",
    "din-kulturu": "Din Kültürü ve Ahlak Bilgisi",
    "inkilap-tarihi": "T.C. İnkılap Tarihi ve Atatürkçülük",
    "edebiyat": "Türk Dili ve Edebiyatı",
    "fizik": "Fizik",
    "kimya": "Kimya",
    "biyoloji": "Biyoloji",
    "tarih": "Tarih",
    "cografya": "Coğrafya",
    "felsefe": "Felsefe",
    "almanca": "Almanca",
}

PUBLISHER_LABELS = {
    "meb": "MEB Yayınları",
    "koza": "Koza Yayınları",
    "ata": "Ata Yayıncılık",
    "tuna": "Tuna Matbaacılık",
    "sdr-dikey": "SDR Dikey Yayıncılık",
    "ozgun": "Özgün Yayınları",
    "pasifik": "Pasifik Yayınları",
    "hedef": "Hedef Yayıncılık",
    "gizem": "Gizem Yayıncılık",
    "evren": "Evren Yayınları",
}


def slugify(text: str) -> str:
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    text = text.translate(tr_map).lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def parse_pdf_filename(filename: str) -> dict:
    """
    Beklenen dosya formatı:
      {sinif}-sinif_{ders}_{yayinevi}.pdf
    Örnekler:
      7-sinif_turkce_meb.pdf
      9-sinif_matematik_meb.pdf
      8-sinif_fen-bilimleri_sdr-dikey.pdf
    """
    stem = Path(filename).stem
    parts = stem.split("_")
    if len(parts) < 2:
        raise ValueError(
            f"Geçersiz PDF dosya adı: '{filename}'. "
            "Format: '<sinif>-sinif_<ders>_<yayinevi>.pdf' olmalı (ör: 7-sinif_turkce_meb.pdf)."
        )

    grade_match = re.match(r"^(\d+)", parts[0])
    if not grade_match:
        raise ValueError(f"Sınıf numarası okunamadı: '{filename}'")
    grade = int(grade_match.group(1))
    if grade not in VALID_GRADES:
        raise ValueError(f"Desteklenmeyen kademe ({grade}): yalnızca 5-12 arası desteklenir.")

    subject_slug = slugify(parts[1])
    publisher_slug = slugify(parts[2]) if len(parts) >= 3 else "meb"

    subject_name = SUBJECT_LABELS.get(subject_slug, parts[1].replace("-", " ").title())
    publisher_name = PUBLISHER_LABELS.get(publisher_slug, publisher_slug.replace("-", " ").title())

    book_slug = f"{subject_slug}-{publisher_slug}"
    grade_slug = f"{grade}-sinif"

    return {
        "grade": grade,
        "grade_slug": grade_slug,
        "grade_label": f"{grade}. Sınıf",
        "subject_slug": subject_slug,
        "subject": subject_name,
        "publisher_slug": publisher_slug,
        "publisher": publisher_name,
        "book_slug": book_slug,
        "book_id": f"{grade_slug}_{book_slug}",
        "title": f"{grade}. Sınıf {subject_name} Ders Kitabı ({publisher_name})",
    }


# Structured output schema for Gemini
class AnswerItem(BaseModel):
    label: str = Field(description="Soru/madde numarası veya kısa etiketi (ör: '1.', 'a)', 'Soru 3', '1. Boşluk').")
    answer: str = Field(description="Doğrudan kitaba geçirilecek kısa, öz ve kesin doğru cevap.")


class ActivityBlock(BaseModel):
    title: str = Field(description="Etkinlik veya bölüm başlığı (ör: '1. Etkinlik', 'Değerlendirme Soruları').")
    type: Literal["qa", "fill_blank", "table", "matching", "multiple_choice", "true_false"] = Field(
        description="Etkinlik türü."
    )
    items: list[AnswerItem] = Field(description="Maddeler halinde kısa ve net cevaplar.")
    table_headers: list[str] = Field(
        default_factory=list,
        description="Sadece type='table' ise sütun başlıkları. Diğer türlerde boş liste bırak.",
    )
    table_rows: list[list[str]] = Field(
        default_factory=list,
        description="Sadece type='table' ise satır verileri. Diğer türlerde boş liste bırak.",
    )
    note: str = Field(
        default="",
        description="Sadece çok gerekliyse 1 kısa not (ör: 'Örnek cevap'). Genelde boş bırak.",
    )


class PageAnswerResult(BaseModel):
    pdf_page: int = Field(
        description="Hedef sayfanın sana bildirilen PDF sayfa numarası (tam olarak eşleşmeli)."
    )
    has_questions: bool = Field(
        description="Bu sayfada cevaplanacak soru, etkinlik, boşluk doldurma veya alıştırma varsa true; sadece kapak, içindekiler, okuma metni veya konu anlatımıysa false."
    )
    book_page_number: int | None = Field(
        default=None,
        description="Sayfanın köşesinde basılı olan gerçek kitap sayfa numarası (okunabiliyorsa).",
    )
    activities: list[ActivityBlock] = Field(
        default_factory=list,
        description="Bu sayfadaki etkinlik ve soruların kısa, öz, doğru cevapları.",
    )


class BatchPageAnswerResult(BaseModel):
    pages: list[PageAnswerResult] = Field(
        description="İstenen her hedef PDF sayfası için bir kayıt içeren sonuç listesi."
    )


SYSTEM_PROMPT = """Sen Türkiye MEB ortaokul ve lise ders kitapları için HIZLI ve %100 DOĞRU cevap anahtarı hazırlayan uzmansın.

KESİN KURALLAR:
1. Sana bir BAĞLAM SAYFASI (isteğe bağlı, bunu cevaplama) ve ardından 1 veya daha fazla HEDEF SAYFA verilecek. SADECE "HEDEF SAYFA" olarak etiketlenen sayfaları cevapla ve her birini kendi pdf_page numarasıyla döndür.
2. TELİF KURALI: Kitaptaki uzun okuma metinlerini veya soru köklerini AYNEN KOPYALAMA. Yalnızca etkinlik/soru numarasını (ör: "1. Etkinlik", "Soru 2", "a)") yaz ve doğrudan kitaba geçirilecek KISA, ÖZ cevabı ver.
3. KISA VE ÖZ OL: Gereksiz uzatma, giriş cümlesi veya ders anlatımı yapma. Öğrenci cevabı 10 saniyede kitaba geçirebilmeli.
4. YÜKSEK DOĞRULUK: Matematik, Fizik, Kimya, Geometri ve Türkçe dil bilgisi sorularını dikkatle doğrula; emin olmadığın veya yarım okunan işlem yapma, kesin doğru sonucu (sayısalda gerekirse 1 satırlık kısa işlemle) yaz.
5. Sayfada cevaplanacak hiçbir soru/etkinlik yoksa (sadece konu anlatımı, okuma parçası, kapak vb. ise) has_questions=false ve activities=[] döndür.
6. Her sayfanın köşesinde basılı kitap sayfa numarasını okuyabiliyorsan book_page_number alanına yaz.
"""


def get_gemini_model() -> str:
    return os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
