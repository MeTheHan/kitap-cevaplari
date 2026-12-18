<div align="center">

![HızlıCevap Banner](docs/banner.svg)

<br />

[![Canlı Site](https://img.shields.io/badge/Canlı_Site-methehan.github.io/kitap--cevaplari-2563eb?style=for-the-badge&logo=githubpages&logoColor=white)](https://methehan.github.io/kitap-cevaplari/)
[![Deploy to GitHub Pages](https://github.com/MeTheHan/kitap-cevaplari/actions/workflows/deploy-pages.yml/badge.svg)](https://github.com/MeTheHan/kitap-cevaplari/actions/workflows/deploy-pages.yml)
[![Daily PDF Queue](https://github.com/MeTheHan/kitap-cevaplari/actions/workflows/daily-process.yml/badge.svg)](https://github.com/MeTheHan/kitap-cevaplari/actions/workflows/daily-process.yml)

![Maliyet](https://img.shields.io/badge/Maliyet-$0_Ücretsiz-16a34a?style=flat-square)
![Astro](https://img.shields.io/badge/Astro-5.x-FF5D01?style=flat-square&logo=astro&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini-3.5_Flash_Lite-4285F4?style=flat-square&logo=google&logoColor=white)
![License](https://img.shields.io/badge/Lisans-MIT-0f172a?style=flat-square)

**Ortaokul (5–8) ve Lise (9–12) MEB ders kitapları için görsel paylaşmadan, telife duyarlı, kısa ve doğru cevap anahtarları üreten %100 otomatik ve `$0` maliyetli statik platform.**

[Canlı Siteye Git](https://methehan.github.io/kitap-cevaplari/) · [Hatalı Cevap Bildir](https://github.com/MeTheHan/kitap-cevaplari/issues/new?template=hatali-cevap.yml) · [Kitap İste](https://github.com/MeTheHan/kitap-cevaplari/issues/new?template=kitap-istegi.yml)

</div>

---

## Öne Çıkan Özellikler

| Özellik | Açıklama |
| :--- | :--- |
| **Görselsiz & Telife Duyarlı** | Kitap sayfası görselleri veya uzun okuma metinleri siteye yüklenmez; yalnızca etkinlik/soru numarası ve doğrudan kitaba geçirilecek özgün cevaplar paylaşılır. |
| **Tam Otomatik TYMM Keşfi** | `tymm.meb.gov.tr` üzerinden 5–12. sınıf öğrenci kitaplarını otomatik tarar (öğretmen kılavuzlarını eler) ve sıraya alır. |
| **SHA-256 Hash Önbelleği** | Her PDF parmak iziyle (`data/manifest.json`) takip edilir. MEB yeni PDF yüklemediği sürece tamamlanan kitap **bir daha asla indirilmez veya cevaplanmaz**. |
| **Kaldığı Yerden Devam** | Sayfa bazında ilerleme kaydedilir; günlük ücretsiz API kotası dolsa bile ertesi gün tam kaldığı sayfadan devam eder. |
| **Bağlamlı Çözümleme** | Her sayfa, bir önceki sayfa bağlamıyla (okuma metni, tablo vb.) birlikte okunur; sadece hedef sayfadaki sorular yanıtlanır. |
| **`$0` Maliyet & Ultra Hız** | Cevaplar statik HTML'e (Astro SSG) derlenir ve **GitHub Pages** üzerinde özel domain gerektirmeden ücretsiz yayınlanır. |

---

## Sistem Mimarisi

```mermaid
flowchart LR
    A["tymm.meb.gov.tr<br/>(5–12. Sınıf MEB)"] -->|meb_sync.py| B["data/sources.json<br/>(74+ Kitap Kuyruğu)"]
    B -->|Sıradaki 1 PDF| C["process_pdfs.py<br/>(SHA-256 & Ön Filtre)"]
    C -->|Bağlamlı Sayfa| D["Gemini Free Tier<br/>(Structured JSON)"]
    D --> E["data/answers/*.json<br/>+ manifest.json"]
    E -->|GitHub Actions| F["Astro Static Build<br/>(+ Sitemap & SEO)"]
    F --> G["GitHub Pages<br/>(Canlı Site — $0)"]
```

---

## Proje Yapısı

```text
kitap-cevaplari/
├── .github/
│   ├── ISSUE_TEMPLATE/        # Hatalı cevap & yeni kitap bildirim formları
│   └── workflows/
│       ├── daily-process.yml  # Her gece 04:00'te ücretsiz kota kadar sayfa işler
│       └── deploy-pages.yml   # Otomatik Astro derlemesi ve GitHub Pages yayını
├── data/
│   ├── answers/               # Kitap bazlı yapılandırılmış JSON cevap dosyaları
│   ├── books.json             # Web sitesinin okuduğu otomatik kitap kataloğu
│   ├── manifest.json          # SHA-256 hash & işlenen sayfa kayıt defteri
│   └── sources.json           # TYMM üzerinden otomatik keşfedilen MEB PDF listesi
├── pipeline/
│   ├── config.py              # Kademe ayarları, telif kurallı prompt ve JSON şeması
│   ├── meb_sync.py            # TYMM/MEB otomatik kitap keşif & indirme motoru
│   ├── process_pdfs.py        # PDF -> Kısa & Öz Cevap üretim motoru
│   └── requirements.txt
└── web/                       # Astro statik web uygulaması (mobil uyumlu, 0 gereksiz JS)
```

---

## Kurulum ve Kullanım

### 1. GitHub Actions ile Tam Otomatik Çalıştırma (Önerilen)

1. **Settings → Secrets and variables → Actions** altına [Google AI Studio](https://aistudio.google.com/apikey) üzerinden ücretsiz aldığınız `GEMINI_API_KEY` sırrını ekleyin.
2. **Settings → Pages → Source** seçeneğini **GitHub Actions** yapın.
3. Her gece `04:00` (TSİ) itibarıyla sistem otomatik olarak yeni sayfaları cevaplayıp siteyi günceller.
4. Beklemeden çalıştırmak için **Actions → Daily Free PDF Answer Queue → Run workflow** butonunu kullanabilirsiniz.

### 2. Yerel Bilgisayarda Çalıştırma

```powershell
# 1) Python bağımlılıkları
pip install -r pipeline/requirements.txt

# 2) .env dosyasını oluşturup GEMINI_API_KEY ekleyin
copy .env.example .env

# 3) TYMM/MEB kitap listesini güncelle ve sıradaki 1 PDF'i indir
python pipeline/meb_sync.py --max-download 1

# 4) Ücretsiz kota kadar sayfayı cevapla
python pipeline/process_pdfs.py --max-pages 200

# 5) Web sitesini yerelde başlat
cd web
npm install
npm run dev
```

---

## Katkıda Bulunma ve Hata Bildirimi

Herhangi bir sayfada yanlış veya eksik bir cevap görürseniz doğrudan cevap sayfasındaki **"Hatalı Cevap Bildir"** butonunu kullanabilir veya [Yeni Issue](https://github.com/MeTheHan/kitap-cevaplari/issues/new?template=hatali-cevap.yml) açabilirsiniz.

## Lisans

Bu proje [MIT Lisansı](LICENSE) altında açık kaynak olarak sunulmaktadır.
