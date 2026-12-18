# HızlıCevap — \$0 Maliyetli Ortaokul & Lise Ders Kitabı Cevap Platformu

Görsel paylaşmadan, telif riskini en aza indirerek **kısa, öz ve doğru** ders kitabı cevapları üreten ve **GitHub Pages** üzerinde tamamen ücretsiz (**\$0**) çalışan statik web sitesi + otomatik PDF işleme motoru.

## Özellikler
- **SHA-256 Hash Önbelleği:** Bir PDF işlenip bittiğinde parmak izi `data/manifest.json` içine kaydedilir. Yeni PDF yüklemediğiniz sürece **0 API çağrısı** ile atlanır.
- **Kaldığı Yerden Devam:** Günlük ücretsiz kota dolsa bile sayfa bazında ilerleme kaydedilir, ertesi gün tam kaldığı sayfadan devam eder.
- **Bağlamlı Okuma:** Önceki sayfayı okuma metni bağlamı olarak kullanır, sadece hedef sayfadaki soruları kısa ve net cevaplar.
- **\$0 Yayın (Özel Domain Gerektirmez):** GitHub Pages ile `https://<kullanici-adin>.github.io/<repo-adin>/` adresinde ücretsiz ve sınırsız hızda yayınlanır.

---

## 1. Hızlı Kurulum (Yerel Bilgisayar)

### A) Python PDF Motoru
```powershell
cd pipeline
pip install -r requirements.txt
```
Kök klasörde `.env.example` dosyasını `.env` olarak kopyalayıp [Google AI Studio](https://aistudio.google.com/apikey) üzerinden ücretsiz aldığınız `GEMINI_API_KEY` değerini yapıştırın.

PDF dosyasını `pdfs/` klasörüne şu isim formatıyla atın:
```
<sinif>-sinif_<ders>_<yayinevi>.pdf
```
Örnekler:
- `pdfs/7-sinif_turkce_meb.pdf`
- `pdfs/8-sinif_matematik_meb.pdf`
- `pdfs/10-sinif_fizik_meb.pdf`

Motoru çalıştırın:
```powershell
python pipeline/process_pdfs.py --max-pages 200
```

### B) Web Sitesini Yerelde Görme
```powershell
cd web
npm install
npm run dev
```

---

## 2. GitHub Pages ile \$0 Yayınlama (Özel Domain Olmadan)

1. GitHub'da yeni bir repo oluşturun (ör. `kitap-cevaplari`) ve bu projeyi `main` dalına pushlayın.
2. Repo ayarlarından **Settings → Pages → Build and deployment → Source** kısmını **GitHub Actions** seçin.
3. İlk push ile birlikte site otomatik derlenir ve `https://<kullanici-adin>.github.io/kitap-cevaplari/` adresinde yayına alınır.

### Günlük Otomatik Cevaplama İçin (Opsiyonel)
1. **Settings → Secrets and variables → Actions → New repository secret** kısmından `GEMINI_API_KEY` anahtarınızı ekleyin.
2. `data/sources.json` dosyasına MEB/EBA PDF linklerini ekleyip `"enabled": true` yapın.
3. Her gece otomatik olarak yeni PDF'ler kontrol edilir ve ücretsiz kota kadar sayfa cevaplanıp site güncellenir.
