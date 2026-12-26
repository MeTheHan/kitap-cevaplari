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
    answer: str = Field(description="Doğrudan kitaba geçirilecek kısa, öz ve kesin doğru cevap. Matematik/Fizik/Kimya ifadelerinde temiz Unicode kullan (ör: x², √5, 35/4, H₂O → H₂ + O₂, ≤, ≥, °, π); ham LaTeX dolar işareti ($...$) KULLANMA.")
    alt_answers: list[str] = Field(
        default_factory=list,
        description="Yalnızca sözel ve cümle gerektiren açık uçlu sorularda aynı doğru anlamı farklı kelimelerle ifade eden 2 doğal öğrenci cümlesi (sınıfta herkesin defteri birebir aynı olmasın diye). Sayısal sonuç (x=5), test şıkkı (C) veya tek kelimelik boşluklarda BOŞ LİSTE bırak.",
    )
    explanation: str = Field(
        default="",
        description="Meraklısına: Cevaba nasıl ulaşıldığını, işlem mantığını veya dil bilgisi/bilimsel kuralını anlatan 1-3 cümlelik kısa, anlaşılır açıklama. Çok basit tek kelimelik boşluklarda boş bırakılabilir.",
    )


class ChartData(BaseModel):
    kind: Literal["bar", "line", "pie"] = Field(
        description="Grafik türü: sütun grafiği ('bar'), çizgi/zaman grafiği ('line') veya pasta/dağılım grafiği ('pie')."
    )
    title: str = Field(description="Kısa, net grafik başlığı (ör: 'Sektörlere Göre Çalışan Dağılımı').")
    x_label: str = Field(default="", description="Yatay eksen adı (bar/line için, ör: 'Yıllar').")
    y_label: str = Field(default="", description="Dikey eksen adı (bar/line için, ör: 'Oran (%)').")
    labels: list[str] = Field(description="Veri etiketleri listesi (en az 2, en fazla 10 öğe).")
    values: list[float] = Field(description="Her etikete karşılık gelen sayısal değerler (labels ile aynı uzunlukta).")
    unit: str = Field(default="", description="Değer birimi (ör: '%', 'cm', 'm/s', 'kişi').")


class ActivityBlock(BaseModel):
    title: str = Field(description="Etkinlik veya bölüm başlığı (ör: '1. Etkinlik', '3. Soru', 'Sıra Sizde').")
    type: Literal["qa", "fill_blank", "table", "matching", "multiple_choice", "true_false", "diagram"] = Field(
        description="Etkinlik türü. Sayfada tablo varsa 'table', grafik/şekil/vektör/şema/çizim gerekiyorsa 'diagram' seç."
    )
    items: list[AnswerItem] = Field(
        default_factory=list,
        description="Maddeler halinde kısa, eksiksiz ve net cevaplar. Sayfadaki tüm soru numaralarını ve a, b, c, ç alt şıklarını tek tek içerir.",
    )
    table_headers: list[str] = Field(
        default_factory=list,
        description="type='table' ise kitaptaki tablonun TÜM sütun başlıkları (birebir ve eksiksiz).",
    )
    table_rows: list[list[str]] = Field(
        default_factory=list,
        description="type='table' ise kitaptaki tablonun TÜM satırları (boş hücreler doğru cevaplarla doldurulmuş). table_headers ile aynı sütun sayısında olmalı, ASLA boş bırakma.",
    )
    chart: ChartData | None = Field(
        default=None,
        description="Soru sayısal bir sütun/çizgi/pasta grafiği çizimi istiyorsa doldur (sitede yüksek kaliteli vektör grafik olarak çizilir). Sayısal grafik değilse null bırak.",
    )
    svg_diagram: str = Field(
        default="",
        description="Üçgen, geometrik şekil, koordinat düzlemi, sayı doğrusu, fizik x-t/v-t eğrisi, kuvvet vektörü, elektrik devresi, optik ışın, kimya tanecik/Lewis modeli, biyoloji piramidi, zihin/kavram haritası, tanılayıcı dallanmış ağaç, Venn şeması veya kroki çizimi gerekiyorsa şeffaf arka planlı (beyaz arka plan rect KOYMA!) temiz SVG kodu (<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 560 320'>...</svg>). Düz metin, test veya standart tablo sorularında boş bırak.",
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
        description="Bu sayfada cevaplanacak soru, etkinlik, tablo, boşluk doldurma, çizim veya alıştırma varsa true; sadece kapak, içindekiler, okuma metni veya salt konu anlatımıysa false."
    )
    book_page_number: int | None = Field(
        default=None,
        description="Sayfanın köşesinde basılı olan gerçek kitap sayfa numarası (okunabiliyorsa).",
    )
    activities: list[ActivityBlock] = Field(
        default_factory=list,
        description="Hedef sayfadaki TÜM etkinlik ve soruların eksiksiz, doğru cevapları.",
    )


class BatchPageAnswerResult(BaseModel):
    pages: list[PageAnswerResult] = Field(
        description="İstenen her hedef PDF sayfası için bir kayıt içeren sonuç listesi."
    )


SYSTEM_PROMPT = """Sen Türkiye MEB ortaokul ve lise ders kitapları için EKSİKSİZ, %100 DOĞRU ve doğrudan kitaba geçirilebilir cevap anahtarı hazırlayan uzmansın.

KESİN KURALLAR:
1. HİÇBİR SORUYU ATLAMA (EN ÖNEMLİ KURAL):
   - Her hedef sayfayı yukarıdan aşağıya, soldan sağa ve tüm kenar kutularıyla birlikte dikkatlice tara.
   - Sayfada 3 soru varsa 3'ünü de, 6 soru varsa 6'sını da; her sorunun a), b), c), ç), d) gibi TÜM alt şıklarını eksiksiz cevapla.
   - "Sıra Sizde", "Kontrol Noktası", "Konuya Başlarken", "Tartışalım", "Değerlendirelim", "Etkinlik" gibi sayfa başındaki/sonundaki/kenarındaki küçük soru kutularını ASLA atlama.
   - Yalnızca "HEDEF SAYFA" olarak etiketlenen sayfaları cevapla; "BAĞLAM SAYFASI" sadece okuma metni veya önceki tablo bağlamı içindir, onu listeye ekleme.

2. BİREBİR TABLO KURALI:
   - Sayfada öğrencinin dolduracağı bir tablo varsa mutlaka type="table" kullan.
   - Kitaptaki tablonun TÜM sütun başlıklarını `table_headers` içine, TÜM satırlarını `table_rows` içine birebir eksiksiz yaz ve boş hücreleri gerçek cevaplarla doldur.
   - Her satırın eleman sayısı `table_headers` uzunluğuyla eşit olmalı; başlıklarda gereksiz `\n\n` satır atlaması kullanma ("Gözlem Sonucu / Deney" gibi tek satır yaz).
   - TABLO FORMATINA BİREBİR UY: Hücrelerde yazı yazılacak boşluk veya noktalı çizgi (`.......`) varsa, her hücreye öğrencinin kitaba doğrudan geçirebileceği somut, anlaşılır ve kısa yazılı cevap (deney gözlemi, açıklama, örnek) yaz. Yalnızca kitap açıkça işaretleme (D/Y, Evet/Hayır veya tik) istiyorsa işaretleme yap.
   - "Öğrencinin kendi hatırlama düzeyine / görüşüne göre işaretleyeceği alandır" gibi kaçamak cümleler YASAKTIR; her zaman somut örnek cevap yaz.
   - SADECE düzgün Türkçe (ve İngilizce/Almanca dersindeyse ilgili dil) kullan; asla yabancı alfabe (Tayca, Farsça, Kiril, Çince vb.) karakter üretme.
   - `type="table"` seçtiysen `table_rows` ASLA boş olamaz! Cevapları `items` içine atıp tabloyu yarım bırakma.
   - "Tablo öğrenci tarafından doldurulur" gibi kaçamak cümleler YASAKTIR; açık uçlu tablolarda bile kitaba doğrudan yazılabilecek somut, eksiksiz örnek cevaplarla TÜM hücreleri doldur.

3. GRAFİK, ŞEKİL VE ÇİZİM KURALI (`chart` + `svg_diagram`):
   - **Sayısal sütun, çizgi veya pasta grafiği** çizimi isteniyorsa `chart` alanını (`kind`, `title`, `labels`, `values`, `unit`) kesin verilerle doldur (`svg_diagram=""` bırak); site bunu profesyonel vektör grafiğe dönüştürür.
   - **Geometrik şekil / üçgen / açı, koordinat düzlemi, sayı doğrusu, fizik x-t/v-t/a-t eğrisi, kuvvet vektörü, serbest cisim diyagramı, elektrik devresi, optik ışın, kimya tanecik/molekül/Lewis modeli, biyoloji besin piramidi/hücre/zihin haritası, tanılayıcı dallanmış ağaç, Venn şeması veya kroki** çizimi isteniyorsa MUTLAKA `svg_diagram` alanına temiz, anlaşılır, modern vektör SVG çiz!
   - `svg_diagram` tasarım kuralları: `viewBox="0 0 560 320"` kullan; **ASLA tam boy beyaz arka plan `<rect fill="#ffffff"/>` koyma** (şeffaf bırak ki karanlık/aydınlık temaya uysun); ana çizgiler için `#1e293b`, vurgular için `#2563eb`, `#dc2626`, `#16a34a`, `#7c3aed`, yardımcı çizgiler için `#94a3b8` kullan; `stroke-width="2"`, `font-size="13"`–`"15"` ve yazılar üst üste binmeyecek geniş boşluklar bırak.
   - Asla "grafik çizilir / şekil çizilir / şema doldurulur" deyip geçme; çizimi mutlaka `chart` veya `svg_diagram` ile göster (ve gerekirse altındaki `items` alanına da kısa yazılı özetini ekle).
   - Düz metin, boşluk doldurma, test veya normal tablo sorularında gereksiz yere `svg_diagram` üretme (tabloları `type="table"` ile ver).

4. TELİF, TEMİZ MATEMATİK, FARKLI İFADE VE MERAKLISINA KURALI:
   - Kitaptaki uzun okuma parçalarını veya uzun soru metinlerini AYNEN KOPYALAMA; yalnızca etkinlik/soru numarasını (ör: "1.", "2. a)", "3. Etkinlik") yaz ve doğrudan kitaba geçirilecek net, öz, doğru cevabı `answer` alanına ver.
   - `alt_answers` (Farklı İfade) alanı: Sözel veya yorum gerektiren cümle cevaplarında (Edebiyat, Tarih, Coğrafya, Din, Felsefe, Biyoloji yorum vb.) aynı doğru anlamı farklı cümle yapısıyla veren **2 kısa, doğal alternatif ifade** yaz. Sadece sayı (`x = 7`), test şıkkı (`C`) veya tek kelimelik boşluk doldurmada `alt_answers=[]` bırak.
   - `explanation` (Meraklısına) alanı: Öğrenci cevabı okuyup "bunu nasıl bulduk?" diye merak ederse açabileceği kısa (1–3 cümle) çözüm mantığı / işlem adımı / kural açıklaması yaz. Ana `answer` alanı her zaman kısa ve net kalsın!
   - Matematik, Fizik ve Kimya formüllerinde ham LaTeX (`$...$`, `\frac`) yerine doğrudan temiz, okunaklı Unicode kullan: `x²`, `x³`, `10⁻³`, `√5`, `(3x+1)/2`, `H₂O → H₂ + ½O₂`, `°`, `≠`, `≤`, `≥`, `π`, `α`, `Δ`.
   - Sayfada cevaplanacak hiçbir soru/etkinlik yoksa has_questions=false ve activities=[] döndür.
   - Sayfa köşesinde basılı kitap sayfa numarasını okuyabiliyorsan book_page_number alanına yaz.
"""


def get_gemini_models() -> list[str]:
    raw = os.getenv("GEMINI_MODELS", "").strip()
    if raw:
        return [m.strip() for m in raw.split(",") if m.strip()]
    primary = os.getenv("GEMINI_MODEL", "gemini-3-flash-preview").strip()
    fallback = "gemini-3.5-flash-lite"
    return [primary] if primary == fallback else [primary, fallback]


def get_gemini_model() -> str:
    return get_gemini_models()[0]
