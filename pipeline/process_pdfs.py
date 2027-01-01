"""
PDF -> Eksiksiz & Doğru Cevap Anahtarı Üretim Motoru
(Paralel KeyWorker Mimarisi + Gemini 3 Flash + Görsel/Metin Çift Okuma + Birebir Tablo + SVG + SHA-256)

Mühendislik Özellikleri:
- Her API anahtarına 1 bağımsız paralel işçi (ThreadPoolExecutor, 4 anahtar = 4 eşzamanlı kanal).
- Anahtar bazlı akıllı hız kontrolü (adaptive pacing): Gemini yanıtı zaten delay'den uzun sürdüyse 0 sn boş bekleme.
- Sarsıntısız başlangıç (staggered start): İşçiler 0.8 sn aralıkla devreye girer.
- Thread-safe PyMuPDF erişimi (doc_lock sadece ~30ms render sırasında tutulur, ağ I/O %100 paralel akar).
- Thread-safe atomik JSON kayıt (state_lock + tmp -> replace, veri kaybı/bozulma imkânsız).
- Kayıpsız kota devri: Bir anahtarın kotası dolarsa elindeki batch'i kuyruğa geri bırakır, sağlıklı işçiler devralır.
- Tablo doğrulama & tekil kurtarma + SVG sanitizasyon + SHA-256 önbellek.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import queue
import re
import sys
import threading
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
    s = re.sub(r"^```(?:svg|xml|html)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    match = re.search(r"<svg\b[\s\S]*?</svg>", s, flags=re.I)
    if not match:
        return ""
    svg = match.group(0)
    svg = re.sub(
        r"<\s*(script|foreignObject|iframe|object|embed|style|link)[^>]*>[\s\S]*?<\s*/\s*\1\s*>",
        "",
        svg,
        flags=re.I,
    )
    svg = re.sub(
        r"<\s*(script|foreignObject|iframe|object|embed|link)[^>]*/?\s*>",
        "",
        svg,
        flags=re.I,
    )
    svg = re.sub(r"\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", svg, flags=re.I)
    svg = re.sub(r"javascript\s*:", "", svg, flags=re.I)
    return svg.strip()


FOREIGN_SCRIPT_RE = re.compile(
    r"[\u0400-\u04ff\u0590-\u06ff\u0900-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]"
)


def validate_page_result(res: PageAnswerResult, allow_arabic: bool = False) -> list[str]:
    """Eksik/bozuk tablo, boş etkinlik veya yabancı alfabe (Tayca/Farsça/Çince vb.) kaymasını yakalar."""
    issues: list[str] = []
    if not res.has_questions:
        return issues

    raw_dump = json.dumps(res.model_dump(), ensure_ascii=False)
    check_re = (
        re.compile(r"[\u0400-\u04ff\u0900-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")
        if allow_arabic
        else FOREIGN_SCRIPT_RE
    )
    if check_re.search(raw_dump):
        issues.append("Yanıtta yabancı alfabe (Tayca/Farsça/Kiril/Çince vb.) karakter kayması tespit edildi; tamamını temiz Türkçe yaz.")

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
            has_svg = bool(act.svg_diagram and "<svg" in act.svg_diagram.lower())
            if act.chart is not None:
                if len(act.chart.labels) < 2 or len(act.chart.labels) != len(act.chart.values):
                    issues.append(f"'{act.title}' grafiğinde labels/values uzunlukları uyuşmuyor.")
            elif not has_svg and not act.items and not act.table_rows:
                issues.append(f"'{act.title}' grafik/şema etkinliği ama chart, svg_diagram ve items boş.")
        else:
            has_svg = bool(act.svg_diagram and "<svg" in act.svg_diagram.lower())
            if not act.items and act.chart is None and not has_svg and not act.table_rows:
                issues.append(f"'{act.title}' etkinliğinin içeriği tamamen boş.")
    return issues


def normalize_activities(res: PageAnswerResult) -> list[dict]:
    cleaned = []
    for act in res.activities:
        d = act.model_dump()
        if d.get("chart") is not None:
            # Sayısal chart varsa gereksiz ham SVG'yi temizle
            d["svg_diagram"] = ""
        elif d.get("svg_diagram"):
            d["svg_diagram"] = sanitize_svg(d["svg_diagram"])
        if d.get("table_headers"):
            d["table_headers"] = [re.sub(r"\s*\n+\s*", " / ", str(h).strip()) for h in d["table_headers"]]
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
    sources_data = load_json(SOURCES_PATH, {"sources": []})
    active_ids = {s["book_id"] for s in sources_data.get("sources", []) if "book_id" in s}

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
                "archived": bool(active_ids and data["book_id"] not in active_ids),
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
        "sayısal sütun/çizgi/pasta grafiği isteniyorsa chart alanını, geometrik şekil/vektör/devre/tanecik modeli/x-t grafiği/şema çizimi isteniyorsa şeffaf arka planlı temiz svg_diagram alanını mutlaka doldur:"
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


class KeyChannel:
    """Her API anahtarı için izole model durumu, akıllı hız kontrolü ve hata yönetimi."""

    def __init__(self, key_num: int, api_key: str, models: list[str], delay: float, client):
        self.key_num = key_num
        self.api_key = api_key
        self.models = list(models)
        self.model_idx = 0
        self.delay = delay
        self.client = client
        self.exhausted = False
        self.last_call_ts = 0.0

    @property
    def current_model(self) -> str | None:
        if self.exhausted or self.model_idx >= len(self.models):
            return None
        return self.models[self.model_idx]

    @property
    def tag(self) -> str:
        return f"{self.current_model or 'done'}#Key{self.key_num}"

    def pace(self) -> None:
        """Yalnızca bu anahtarın son isteğinden bu yana delay geçmediyse kalan süre kadar bekler."""
        if self.last_call_ts > 0:
            elapsed = time.monotonic() - self.last_call_ts
            remaining = self.delay - elapsed
            if remaining > 0:
                time.sleep(remaining)

    def invoke(self, call_fn) -> tuple[BatchPageAnswerResult | None, str, bool]:
        """
        Dönüş: (result, tag, requeue_needed)
        requeue_needed=True ise bu anahtar tükendi ve batch başka sağlıklı bir anahtara devredilmeli.
        """
        while not self.exhausted and self.model_idx < len(self.models):
            model = self.models[self.model_idx]
            tag = f"{model}#Key{self.key_num}"
            self.pace()
            self.last_call_ts = time.monotonic()
            try:
                res = call_fn(self.client, model)
                return res, tag, False
            except Exception as exc:
                msg = str(exc)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    print(f"  [429 - {tag}] 10sn beklenip tekrar deneniyor...")
                    time.sleep(10)
                    self.last_call_ts = time.monotonic()
                    try:
                        res = call_fn(self.client, model)
                        return res, tag, False
                    except Exception as exc2:
                        if "429" in str(exc2) or "RESOURCE_EXHAUSTED" in str(exc2):
                            self.model_idx += 1
                            if self.model_idx < len(self.models):
                                print(f"  [MODEL GEÇİŞİ] Key{self.key_num}: {model} bitti -> {self.models[self.model_idx]}")
                                continue
                            print(f"  [ANAHTAR TÜKENDİ] Key{self.key_num} tüm modellerin kotasını doldurdu.")
                            self.exhausted = True
                            return None, tag, True
                        print(f"  [API HATA - {tag}] {exc2}")
                        return None, tag, False
                elif "404" in msg or "NOT_FOUND" in msg:
                    print(f"  [MODEL YOK - {tag}] sonraki modele geçiliyor...")
                    self.model_idx += 1
                    if self.model_idx >= len(self.models):
                        self.exhausted = True
                        return None, tag, True
                    continue
                elif "401" in msg or "403" in msg or "API_KEY_INVALID" in msg:
                    print(f"  [GEÇERSİZ ANAHTAR] Key{self.key_num} devre dışı bırakıldı.")
                    self.exhausted = True
                    return None, tag, True
                else:
                    print(f"  [API HATA - {tag}] {exc}")
                    return None, tag, False

        self.exhausted = True
        return None, f"done#Key{self.key_num}", True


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
    channels = (
        [
            KeyChannel(idx, k, models, delay, genai.Client(api_key=k))
            for idx, k in enumerate(api_keys, start=1)
        ]
        if not dry_run
        else []
    )
    print(
        f"Paralel Motor: {len(api_keys)} eşzamanlı KeyWorker | Modeller: {models} | "
        f"batch_size={batch_size} | dpi=140 | anahtar başı min aralık: {delay}sn"
    )

    PDF_DIR.mkdir(parents=True, exist_ok=True)
    ANSWERS_DIR.mkdir(parents=True, exist_ok=True)
    manifest: dict = load_json(MANIFEST_PATH, {"books": {}})
    sources_data = load_json(SOURCES_PATH, {"sources": []})
    sources_list = sources_data.get("sources", [])
    sources_by_file = {
        s["filename"]: s for s in sources_list if "filename" in s
    }
    priority_by_file = {
        s["filename"]: idx for idx, s in enumerate(sources_list) if "filename" in s
    }

    # Önceliğe göre sırala (temel lise dersleri: Edebiyat, Matematik, Fizik, Kimya, Biyoloji önce gelsin)
    pdf_files = sorted(
        PDF_DIR.glob("*.pdf"),
        key=lambda p: (priority_by_file.get(p.name, 99999), p.name),
    )
    if not pdf_files:
        print(f"Bilgi: '{PDF_DIR}' klasöründe işlenecek PDF bulunamadı.")
        rebuild_books_index()
        return

    state_lock = threading.Lock()
    requests_used = 0
    pages_processed = 0

    def reserve_request_slot() -> int | None:
        nonlocal requests_used
        with state_lock:
            if requests_used >= max_requests:
                return None
            requests_used += 1
            return requests_used

    def all_channels_exhausted() -> bool:
        return bool(channels) and all(c.exhausted for c in channels)

    for pdf_path in pdf_files:
        if all_channels_exhausted() or requests_used >= max_requests:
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

        if dry_run:
            for b_start in range(0, len(pending_indices), batch_size):
                if requests_used >= max_requests:
                    break
                b_nums = [i + 1 for i in pending_indices[b_start : b_start + batch_size]]
                print(f"  [DRY-RUN] {book_id} batch PDF {b_nums}")
                requests_used += 1
                pages_processed += len(b_nums)
            doc.close()
            continue

        # İş kuyruğunu doldur (her öğe: (batch_indices, requeue_count))
        work_q: queue.Queue[tuple[list[int], int]] = queue.Queue()
        for b_start in range(0, len(pending_indices), batch_size):
            work_q.put((pending_indices[b_start : b_start + batch_size], 0))

        doc_lock = threading.Lock()
        live_channels = [c for c in channels if not c.exhausted]
        in_flight = 0
        in_flight_lock = threading.Lock()

        def render_batch_safe(indices: list[int]) -> tuple[bytes | None, list[tuple[int, bytes, str]]]:
            with doc_lock:
                ctx_idx = indices[0] - 1
                ctx = render_page_jpeg(doc, ctx_idx) if ctx_idx >= 0 else None
                payload = [(i + 1, render_page_jpeg(doc, i), extract_page_text(doc, i)) for i in indices]
            return ctx, payload

        def commit_pages_safe(results_to_save: list[tuple[int, PageAnswerResult]]) -> int:
            nonlocal pages_processed
            answered = 0
            with state_lock:
                now_iso = datetime.now(timezone.utc).isoformat()
                for p_num, res in results_to_save:
                    if res.has_questions and res.activities:
                        d_page = res.book_page_number or p_num
                        book_data["pages"][str(d_page)] = {
                            "page": d_page,
                            "pdf_page": p_num,
                            "activities": normalize_activities(res),
                        }
                        answered += 1
                    processed_set.add(p_num)
                    pages_processed += 1
                if answered > 0:
                    book_data["updated_at"] = now_iso
                    save_json(book_file, book_data)
                entry["processed_pdf_pages"] = sorted(processed_set)
                entry["updated_at"] = now_iso
                save_json(MANIFEST_PATH, manifest)
            return answered

        def worker_loop(channel: KeyChannel) -> None:
            nonlocal in_flight
            # Sarsıntısız başlangıç: 4 işçi aynı milisaniyede vurmasın
            time.sleep(0.8 * (channel.key_num - 1))

            while not channel.exhausted:
                try:
                    batch_indices, requeues = work_q.get(timeout=0.3)
                except queue.Empty:
                    with in_flight_lock:
                        if in_flight == 0 and work_q.empty():
                            break
                    continue

                with in_flight_lock:
                    in_flight += 1

                try:
                    slot = reserve_request_slot()
                    if slot is None:
                        break

                    batch_nums = [i + 1 for i in batch_indices]
                    context_img, target_payload = render_batch_safe(batch_indices)

                    batch_res, used_tag, need_requeue = channel.invoke(
                        lambda cli, mod: call_gemini_batch(cli, types, mod, target_payload, context_img, meta["title"])
                    )

                    if need_requeue:
                        # Bu anahtar tükendi; işi kaybetmeden diğer sağlıklı işçilere geri bırak
                        if requeues < len(channels):
                            work_q.put((batch_indices, requeues + 1))
                        break

                    retry_items: list[tuple[int, str]] = []
                    ready_saves: list[tuple[int, PageAnswerResult]] = []

                    if batch_res is not None:
                        by_pdf_page = {p.pdf_page: p for p in batch_res.pages}
                        for single_idx in batch_indices:
                            p_num = single_idx + 1
                            res = by_pdf_page.get(p_num)
                            if res is None:
                                retry_items.append((single_idx, "Bu sayfa toplu yanıtta atlandı, tüm soruları eksiksiz cevapla."))
                                continue
                            issues = validate_page_result(res, allow_arabic=("arapca" in book_id))
                            if issues:
                                retry_items.append((single_idx, " ".join(issues)))
                                continue
                            ready_saves.append((p_num, res))

                        answered_n = commit_pages_safe(ready_saves) if ready_saves else 0
                        print(
                            f"  [OK - {used_tag}] PDF {batch_nums[0]}–{batch_nums[-1]} -> "
                            f"{answered_n} cevaplı, {len(retry_items)} tekil doğrulama (istek #{slot})"
                        )
                    else:
                        retry_items = [
                            (i, "Önceki toplu istek başarısız oldu; bu sayfayı tekil olarak eksiksiz cevapla.")
                            for i in batch_indices
                        ]

                    # Eksik tablo / atlanan sayfa tekil kurtarma
                    for single_idx, reason in retry_items:
                        if channel.exhausted:
                            if requeues < len(channels):
                                work_q.put(([single_idx], requeues + 1))
                            continue
                        r_slot = reserve_request_slot()
                        if r_slot is None:
                            break
                        p_num = single_idx + 1
                        print(f"  [TEKİL DOĞRULAMA - Key{channel.key_num}] PDF {p_num}: {reason}")
                        c_img, s_payload = render_batch_safe([single_idx])
                        s_res, s_tag, s_req = channel.invoke(
                            lambda cli, mod: call_gemini_batch(
                                cli, types, mod, s_payload, c_img, meta["title"], extra_instruction=reason
                            )
                        )
                        if s_req and requeues < len(channels):
                            work_q.put(([single_idx], requeues + 1))
                            break
                        if s_res and s_res.pages:
                            commit_pages_safe([(p_num, s_res.pages[0])])
                            print(f"    ✓ [DÜZELTİLDİ - {s_tag}] PDF {p_num}")
                finally:
                    with in_flight_lock:
                        in_flight -= 1
                    work_q.task_done()

        if live_channels and not work_q.empty():
            with ThreadPoolExecutor(max_workers=len(live_channels)) as pool:
                futs = [pool.submit(worker_loop, ch) for ch in live_channels]
                for f in futs:
                    f.result()

        if len(processed_set) >= total_pdf_pages:
            entry["completed"] = True
            entry["updated_at"] = datetime.now(timezone.utc).isoformat()
            save_json(MANIFEST_PATH, manifest)
            print(f"[TAMAMLANDI] {meta['title']} tamamen bitti!")

        doc.close()

    if not dry_run:
        rebuild_books_index()
        print(
            f"\nÖzet: {requests_used} API isteği ile {pages_processed} sayfa işlendi "
            f"({len(channels)} paralel kanal, batch={batch_size}). Katalog güncellendi."
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="MEB/Ders Kitabı PDF -> Paralel Eksiksiz Cevap Motoru")
    parser.add_argument(
        "--max-requests",
        "--max-pages",
        dest="max_requests",
        type=int,
        default=int(os.getenv("MAX_REQUESTS_PER_RUN", os.getenv("MAX_PAGES_PER_RUN", "700"))),
        help="Tek çalıştırmada yapılacak maksimum API isteği sayısı (varsayılan: 700)",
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
        help="Aynı anahtarın art arda 2 isteği arasındaki minimum süre (saniye)",
    )
    parser.add_argument(
        "--reprocess",
        type=str,
        default="",
        help="Belirli bir book_id'yi sıfırlayıp yeni motorla baştan işler",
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
