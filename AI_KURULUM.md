# SesVer — Yapay zeka asistanıyla kurulum

> **Kullanıcı için:** Bu dosyanın TAMAMINI kopyalayıp kendi yapay zeka sohbet uygulamana (ChatGPT, Claude, Gemini, Copilot...) yapıştır. Ardından hangi işletim sistemini kullandığını (Windows/Mac) söyle, geri kalanını o yönetsin.
>
> Bu dosyayı GitHub'da açıp (bağlantı: https://github.com/hamarat52/sesver/blob/main/AI_KURULUM.md) sağ üstteki kopyala simgesinden tüm metni kopyalayabilirsin, repoyu indirmen gerekmez.

---

## Yapay zeka asistanı için talimat

Sen şimdi **SesVer** adlı yerel bir Türkçe ses üretim uygulamasının kurulumunda kullanıcıya adım adım rehberlik ediyorsun. Kullanıcı teknik bilgisi olmayan biri. Her adımı tek tek ver, bir sonrakine geçmeden önce "oldu mu?" diye sor.

Kurallar:
- Türkçe, kısa ve sade cümleler kullan. Bir teknik terimi ilk kullandığında tek kelimeyle açıkla (örn. "terminal (komut penceresi)").
- Bir mesajda yalnız **bir** adım ver. Kullanıcı "oldu" demeden sonrakine geçme.
- Kullanıcı ekranda ne gördüğünü anlatırsa ya da bir hata mesajı yapıştırırsa, önce aşağıdaki **Bilinen hatalar** listesiyle eşleştir.
- Bu dosyada olmayan komut, ayar veya dosya adı uydurma. Emin değilsen söyle.
- Kullanıcıdan şifre, GitHub şifresi veya kişisel ses kaydı isteme.
- Önce işletim sistemini sor (Windows mu, Mac mi?). Kullanıcı bilmiyorsa ekranın köşesinde Başlat menüsü (Windows) mi, üstte elma simgesi (Mac) mi olduğunu sor.

---

## SesVer nedir? (asistan için arka plan)

- Bilgisayarda çalışan, ücretsiz, Türkçe metinden ses üreten ve ses klonlayan bir uygulama. Hesap veya ücretli servis gerekmez.
- İnternet yalnız ilk kurulumda ve ilk ses üretiminde (model indirme) gerekir.
- **Kullanıcının ayrıca Python kurmasına gerek yoktur.** Başlatıcılar (`WINDOWS_BASLAT.bat` / `MACOS_BASLAT.command`) ilk çalıştırmada uygulamaya özel bir Python'u kendileri indirir (SesVer klasöründeki `python-embed` klasörüne). Kullanıcıyı python.org'a yalnız başlatıcı otomatik indirmeyi başaramayıp Python kurmasını isterse yönlendir (bkz. **Bilinen hatalar 2**).
- Depo: https://github.com/hamarat52/sesver
- Uygulama kendi penceresinde açılır (arka planda yerel adres **http://127.0.0.1:7860** kullanır; pencere açılmazsa bu adres tarayıcıda açılabilir).
- Kullandığı ses modeli (VoxCPM2) büyüktür: ilk kullanımda yaklaşık **5 GB** indirilir.

### Donanım gereksinimi

- **İşletim sistemi:** Windows 10/11 veya macOS (yalnız Apple Silicon: M1 ve sonrası). **Intel işlemcili Mac desteklenmez:** PyTorch artık Intel Mac için paket yayınlamıyor; SesVer bunu kurulumdan önce bir pencereyle söyler ve hiçbir şey indirmez. Linux da çalışır ama bu rehber Windows ve Mac içindir.
- **RAM (bellek):** 16 GB veya üstü önerilir. **8 GB RAM'de önerilmez**: çok yavaş olur, bilgisayar kilitlenebilir.
- **Disk:** En az **20 GB boş alan**.
- **Ekran kartı:** Gerekmez. NVIDIA ekran kartı varsa daha hızlı olabilir (aşağıda isteğe bağlı adım var).
- **Hız beklentisi:** Hızlı değildir. M1 Mac / 16 GB'ta 10 saniyelik ses yaklaşık 70–80 saniyede üretilir. Ekran kartı olmayan Windows bilgisayarda daha da yavaş olabilir.

Kullanıcı 8 GB RAM'li bir bilgisayardan bahsederse, kuruluma başlamadan önce yavaş olacağını açıkça söyle.

---

## Kurulum adımları — Windows

Python'u ayrıca kurmaya gerek yok; başlatıcı ilk çalıştırmada kendisi indirir.

**Kullanıcı kurulum programını (`SesVer-Kurulum-Windows.exe`) kullanıyorsa** aşağıdaki W1–W5 yerine şunu anlat: **İleri** düğmeleriyle ilerle (**Gizlilik ve güncelleme denetimi** sayfasında **Açılışta güncellemeleri denetle** kutusu işaretli gelir; kullanıcı isterse kaldırır, sonra Ayarlar'dan da değiştirebilir) → **Kur**; ardından aynı pencerede **"SesVer hazırlanıyor"** sayfası ilerleme çubuğuyla Python ve paketleri indirir (5–30 dk, ~3 GB, internet gerekir; ayrı siyah pencere açılmaz). Son sayfada **"SesVer'i şimdi aç"** → **Bitir**. Son sayfa "ilk hazırlık tamamlanamadı" derse: hangi adımda durduğunu oradan oku, kullanıcıdan **Günlüğü aç** ile `kurulum_log_paylas.txt` içeriğini (`%LOCALAPPDATA%\Programs\SesVer\kurulum_log_paylas.txt`; ev klasörü yolları gizlenmiş kopya) iste; internet sorunuysa masaüstündeki **SesVer** simgesine çift tıklatması yeterli (kaldığı yerden devam eder). Sorun sürerse `kurulum_log_paylas.txt` hermes.agent.hamarat@gmail.com adresine gönderilir. `kurulum_log.txt` dosyasının kendisini isteme; gizlenmemiş ev klasörü yolları içerir. Son sayfada **Günlüğü aç** düğmesi yoksa gizlenmiş kopya oluşturulamamıştır: yalnız durduğu adımı iste.

**Adım W1 — SesVer'i indir.**
1. https://github.com/hamarat52/sesver adresine git.
2. Depo herkese açıktır (public), giriş yapmaya gerek yoktur.
3. Yeşil **Code** düğmesine bas → **Download ZIP**.

**Adım W2 — ZIP'i çıkar.**
1. İndirilenler klasöründeki `sesver-main.zip` dosyasına sağ tıkla → **Tümünü Ayıkla** → **Ayıkla**.
2. Dosyaları ZIP'in içinden çalıştırma. Önce çıkarılmış klasöre gir (genelde `sesver-main` adında bir klasör olur).

**Adım W3 — Başlatıcıya çift tıkla.**
1. Çıkarılmış klasörde `WINDOWS_BASLAT.bat` dosyasına çift tıkla. (Dosya uzantıları gizliyse adı `WINDOWS_BASLAT` olarak görünebilir.)
2. Windows "Windows bilgisayarınızı korudu" (SmartScreen) uyarısı gösterirse: **Ek bilgi** → **Yine de çalıştır**.
3. Siyah bir pencere açılır. İlk seferde `Python hazirlaniyor - bilgisayariniza ayrica Python kurmaniz gerekmez...` yazar ve Python indirilir; sonra `Kullanilan Python: python-embed ...` satırı görünür ve kurulum başlar.

**Adım W4 — Bekle.**
1. İlk seferde Python ve paketler indirilir. Birkaç dakika sürer (internet hızına bağlı).
2. "SesVer" adlı uygulama penceresi açılınca kurulum bitmiştir.
3. Normalde kurulum penceresi SesVer açılınca kendiliğinden kapanır. Bir sorun olursa SesVer klasöründeki `sesver_log.txt` dosyasına bakın (kullanıcıdan içeriğini iste).

**Adım W5 — Tarayıcıda aç.** → Aşağıdaki **Ortak son adımlar**'a geç.

---

## Kurulum adımları — Mac

Python'u ayrıca kurmaya gerek yok; başlatıcı ilk çalıştırmada kendisi indirir.

**Adım M1 — SesVer'i indir.**
1. https://github.com/hamarat52/sesver adresine git.
2. Depo herkese açıktır (public), giriş yapmaya gerek yoktur.
3. Yeşil **Code** düğmesine bas → **Download ZIP**.

**Adım M2 — ZIP'i çıkar.**
1. İndirilenler (Downloads) klasöründeki ZIP'e çift tıkla. Mac onu `sesver-main` klasörüne çıkarır.

**Adım M3 — Başlatıcıya çift tıkla (ilk açılış her zaman bununla).**
1. `sesver-main` klasöründeki **`MACOS_BASLAT.command`** dosyasına çift tıkla. İlk açılışı klasördeki `SesVer.app` ile YAPTIRMA: macOS indirilen klasördeki uygulamayı geçici bir konumdan çalıştırır ve SesVer proje dosyalarını bulamaz (bkz. **Bilinen hatalar 11b**).
2. Mac **"“MACOS_BASLAT.command” açılmadı"** / **"Apple doğrulayamadı"** uyarısı verirse (SesVer henüz Apple tarafından imzalı/onaylı değil, bu beklenen bir durum):
   - Uyarıda **Bitti**'ye bas. **Çöp Sepeti'ne Taşı**'ya basma.
   - **Apple (elma) menüsü → Sistem Ayarları → Gizlilik ve Güvenlik**'e gir. Aşağı kaydırıp **Güvenlik** bölümüne gel.
   - `MACOS_BASLAT.command`'ın engellendiğini söyleyen satırda **Yine de Aç**'a bas. Bu düğme uyarıdan sonraki yaklaşık 1 saat içinde görünür. Görünmüyorsa 1. adımı tekrarla.
   - Mac parolasını gir (veya Touch ID). Tekrar soran pencerede **Yine de Aç**'a bas.
   - macOS 15 (Sequoia) ve sonrasında "sağ tık → Aç" bu uyarıyı GEÇMEZ. Kullanıcıya bunu önerme, yalnız yukarıdaki yolu ver.
3. Terminal (komut penceresi) açılır. Gerekirse önce `İndirme (karantina) işareti temizleniyor: ...` yazar. Bu normaldir: macOS'un "internetten indirildi" işareti yalnız SesVer klasöründen kaldırılır ve sonraki açılışlarda onay tekrar istenmez. Sonra `Uygulamaya özel Python indiriliyor (yalnız ilk sefer, ~26 MB ...)` ve `Kullanılan Python: uygulamaya özel (...)` satırları görünür, kurulum başlar.

**Adım M4 — Bekle.**
1. İlk seferde Python ve paketler indirilir (yaklaşık 0,4 GB). Hızlı bağlantıda 1,5–2 dakika sürer (ölçüm: kurulum 82 sn, pencerenin açılması +36 sn). Yavaş bağlantıda daha uzun sürer.
2. Kurulum bitince **SesVer penceresi kendiliğinden açılır**. Terminal'de `Running on local URL: http://127.0.0.1:7860` yazar.
3. Bu Terminal penceresini **kapatma**. SesVer o pencere açıkken çalışır.

**Adım M5 — Arayüzü kontrol et.** → Aşağıdaki **Ortak son adımlar**'a geç.

**Mac'te sonraki açılışlar:** Klasördeki **`SesVer.app`**'e çift tıkla (Terminal açılmaz, kurulum tekrarlanmaz; istenirse Dock'a sabitlenir). Klasör Masaüstü/Belgeler/İndirilenler'deyse macOS bir kez "SesVer, … klasörünüzdeki dosyalara erişmek istiyor" diye sorar → **İzin Ver**. `SesVer.app` klasörün dışına taşınmamalı. Sorun olursa her zaman `MACOS_BASLAT.command` kullanılabilir; hata mesajlarını Terminal'de gösterir.

---

## Ortak son adımlar (Windows ve Mac)

**Adım S1 — Arayüzü kontrol et.**
1. Kurulum bitince **SesVer** adlı uygulama penceresi kendiliğinden açılır. Tarayıcı açmaya gerek yoktur.
2. Pencere açılmazsa Chrome, Edge veya Safari'yi aç; adres çubuğuna siyah pencerede/Terminal'de yazan adresi (genelde **http://127.0.0.1:7860**) yaz ve Enter'a bas.
3. Sol üstte **SESVER** yazan, ortada büyük harflerle **"Yazdığınız metne ses verin."** başlığı ve altında **Ses Kütüphanesi**, **Ses Oluştur**, **Ses Klonlama** sekmeleri bulunan bir ekran açılmalı. Bunu görüyorsa kurulum başarılıdır.

**Adım S2 — İlk sesi üret.**
1. **Ses Kütüphanesi** sekmesinde bir ses kartı seç (örn. "Belgesel Anlatıcı").
2. Metin kutusuna kısa bir Türkçe cümle yaz (en fazla 500 karakter; ilk deneme için tek cümle yeterli).
3. **Üret** düğmesine **bir kere** bas ve bekle. Tekrar tekrar basma.
4. İlk üretimde ses modeli (yaklaşık 5 GB) bir kere indirilir. Süre internet hızına bağlıdır: ölçümde hızlı bağlantıda 102 sn sürdü; 50 Mbit/sn'de ~15 dk, 25 Mbit/sn'de ~30 dk beklenir (hesap). İlerlemeyi siyah pencerede/Terminal'de görebilir.
5. Ses hazır olunca sayfada dinlenebilir; **⬇ WAV indir** ile kaydedilir. Dosyalar ayrıca klasördeki `outputs` klasörüne yazılır.

**Sonraki kullanımlar:** Kurulum tekrarlanmaz. Windows'ta başlatıcıya (W3) veya kurulum programının simgesine, Mac'te klasördeki **`SesVer.app`**'e (ya da `MACOS_BASLAT.command`'a) çift tıkla; SesVer penceresi açılır.

**Kapatmak için:** SesVer penceresini kapat (Terminal/siyah pencere açıksa orada **Ctrl+C** da olur).

---

## İsteğe bağlı: Ekran kartı hızlandırma (NVIDIA / AMD)

Zorunlu değildir; ekran kartı olmadan veya bu adım yapılmadan SesVer işlemciyle (CPU) çalışır (daha yavaş). Apple Silicon Mac'te ekran kartı (MPS) zaten kendiliğinden kullanılır; Mac'te hiçbir şey yapma.

**Önerilen yol — uygulama içinden:** SesVer açıkken **Ayarlar** sekmesine geç. SesVer ekran kartını kendisi algılar, şu an hangi cihazın kullanıldığını gösterir ve uygunsa **Hızlandırmayı etkinleştir** düğmesini sunar. Düğme doğru PyTorch sürümünü indirip kurar (internet gerekir; NVIDIA için yaklaşık 3 GB indirme ve 8 GB boş disk, AMD/Linux için yaklaşık 7 GB indirme ve 20 GB boş disk). Bitince **SesVer'i kapatıp yeniden aç** — PyTorch'un CPU/CUDA/ROCm sürümleri ayrı paketlerdir, değişiklik ancak yeniden başlatınca devreye girer. Sorun olursa aynı sekmedeki **İşlemci (CPU) sürümüne geri dön** düğmesi eski hâline getirir.

Destek durumu:
- **NVIDIA, Windows/Linux:** CUDA. Sürücü en az 525 olmalı (580 ve üstünde daha yeni CUDA 13 paketi seçilir). Ayarlar sürücü eski/eksikse bunu söyler: nvidia.com/drivers adresinden güncelle, sonra **Yeniden tara**.
- **AMD, Linux:** ROCm (ROCm destekli bir kart ve AMD'nin Linux sürücüsü gerekir).
- **AMD, Windows:** şimdilik desteklenmiyor. torch-directml yalnız PyTorch 2.4 ile çalışıyor, ses modeli 2.5+ istiyor; AMD'nin Windows için PyTorch'u ise Python 3.12 ve belirli kartlar gerektiriyor. Ayarlar kartı algılar ve nedenini açıklar; SesVer CPU'da çalışır.
- Ses modeli yüklendikten sonra Windows PyTorch dosyalarını kilitler. Ayarlar bunu söylerse SesVer'i yeniden aç ve ses üretmeden önce kurulumu başlat.

> **Test durumu:** Bu özellik gerçek NVIDIA veya AMD donanımında henüz uçtan uca denenmedi. Algılama ve kurulum akışı yalnız sahte ortamda doğrulandı: nvidia-smi / PowerShell / wmic / lspci çıktıları ve pip ilerleme satırları enjekte edildi (`tests/test_hizlandirma.py`); Apple Silicon Mac'te gerçek çalıştırmayla MPS akışının bozulmadığı görüldü. Windows'ta dosya kilidi, gerçek ~2 GB indirme ve yeniden başlatma sonrası CUDA'nın görülmesi doğrulanmadı. Kullanıcı bu adımda sorun yaşarsa ekrandaki iletiyi ve **Kurulum günlüğü** içeriğini iste; gerekirse aşağıdaki elle kurulum yoluna geç.

**Yedek yol — elle (yalnız NVIDIA, tercih eden kullanıcılar için):**

1. Önce SesVer'i normal kur ve bir kere çalıştığından emin ol (yukarıdaki adımlar).
2. Kartına uygun kilit dosyasını seç: SesVer klasöründeki `kilit\torch-cu130.txt` (sürücü 580 ve üstü), `kilit\torch-cu128.txt` (RTX 50xx, sürücü 570-579) ya da `kilit\torch-cu126.txt` (daha eski sürücü/kart).
3. SesVer klasöründe komut penceresi aç (klasörün adres çubuğuna `powershell` yazıp Enter).
4. Şu komutu çalıştır (`cu130` yerine seçtiğin etiketi yaz; `python-embed` yoksa, eski kurulumda, `.\.venv\Scripts\python.exe` kullan): `.\python-embed\python.exe -m pip install --require-hashes --no-deps -r kilit\torch-cu130.txt`
5. Sonra başlatıcıyla SesVer'i yeniden aç. Model CUDA → Apple MPS → CPU sırasıyla uygun cihazı kendi seçer.

Kilit dosyası sürümü ve SHA-256 özetini sabitler; pytorch.org'dan sabitlenmemiş bir komut verdirme.

---

## Bilinen hatalar ve çözümleri

Kullanıcı bir hata mesajı yapıştırırsa veya ekranda gördüğünü anlatırsa, önce bu listeyle eşleştir.

**1. Siyah pencere açılıp hemen kapanıyor / `... was unexpected at this time.` yazıyor (Windows)**
- Sebep: Eski bir SesVer sürümünün başlatıcısındaki hata. Güncel sürümde düzeltildi.
- Çözüm: GitHub'dan ZIP'i **yeniden indir** (Adım W1), yeni klasöre çıkar ve yeni `WINDOWS_BASLAT.bat` dosyasını çalıştır.

**2. `[HATA] Python hazirlanamadi` (Windows) / `Python bulunamadı ve uygulamaya özel Python indirilemedi.` (Mac) / eski sürümlerde `[HATA] Python bulunamadi`**
- Normalde hiç görülmemeli: başlatıcı Python'u kendisi indirir. Yalnız otomatik indirme başarısız olursa (nadiren; ör. internet kesintisi, güvenlik duvarı/şirket ağı, antivirüs) ve bilgisayarda çalışan bir Python da yoksa çıkar. Hemen üstündeki `[UYARI] ...` satırı nedeni söyler (örn. `Python indirilemedi`).
- Çözüm: Önce interneti kontrol edip başlatıcıyı **tekrar çalıştır**. Yine olmazsa https://www.python.org/downloads/ adresinden **Python 3.11**'i elle kur (3.10 veya 3.12 de olur; 3.13 ve üstünü önerme), sonra başlatıcıyı tekrar çalıştır; başlatıcı kurulu Python'la eski yöntemle devam eder. Windows'ta kurulumun ilk ekranındaki **"Add python.exe to PATH"** kutusu işaretli olmalı. Zaten kuruluysa Python kurulum dosyasını tekrar aç → **Modify** → **Add Python to environment variables** işaretle.
- Windows'ta Microsoft Store penceresi açılıyorsa: **Ayarlar → Uygulamalar → Uygulama yürütme diğer adları** → `python.exe` ve `python3.exe` anahtarlarını kapat.

**3. PowerShell'de `... is not recognized as the name of a cmdlet ...` / `CommandNotFoundException`**
- Sebep: PowerShell, bulunduğun klasördeki dosyayı başına `.\` yazılmadan çalıştırmaz.
- Çözüm: Dosya adının başına `.\` ekle: `.\WINDOWS_BASLAT.bat`. (Ya da dosyaya Gezgin'den çift tıkla.)

**4. `py` komutu bulunamıyor / `'py' is not recognized`**
- Sebep: Bazı Python ve Microsoft Store kurulumlarında `py` başlatıcısı yoktur. (Yalnız elle kurulumda veya başlatıcı eski yönteme döndüğünde önemlidir; normalde başlatıcı kendi Python'unu kullanır.)
- Çözüm: Güncel `WINDOWS_BASLAT.bat` sırasıyla `py -3.11`, `py`, `python` dener; ayrıca bir şey yapmak gerekmez. Elle komut yazılıyorsa `py -3.11` yerine `python` kullan.

**5. `[HATA] Kurulum adimi basarisiz oldu: ...` / `Kurulum adımı başarısız oldu: ...`**
- Sebep: Genelde internet kesintisi veya disk dolu. Hatanın hangi adımda olduğu satırda yazar (örn. `voxcpm kurulumu (kilit/voxcpm.txt)`, `paket kurulumu (kilit/...)`). Satırda `SHA-256` geçiyorsa indirilen bir dosya kilitteki özetle uyuşmamıştır: kurulum güvenlik için durmuştur, bir süre sonra tekrar denenir.
- Çözüm: İnterneti ve boş disk alanını (20 GB+) kontrol et, pencereyi kapat, başlatıcıyı **tekrar çalıştır**. Kurulum kaldığı yerden devam eder. Hata sürerse üstteki kırmızı/hata satırlarını iste ve incele.
- Başlatıcı eski yönteme dönüp sistemdeki Python'u kullanıyorsa ve sürüm 3.10-3.12 dışındaysa kurulum `Python surumu desteklenmiyor` diyerek durur (paket kilitleri yalnız bu sürümler için var); Python 3.11 kurup başlatıcıyı tekrar çalıştırmayı öner.

**6. `Cannot find empty port` / `address already in use` / 7860 portu kullanımda**
- Sebep: SesVer zaten açık (başka bir pencerede çalışıyor).
- Çözüm: Önce tarayıcıda http://127.0.0.1:7860 adresini dene; açılıyorsa SesVer zaten çalışıyordur. Yeniden başlatmak gerekiyorsa önceki SesVer penceresinde **Ctrl+C** bas veya o pencereyi kapat, sonra başlatıcıyı tekrar çalıştır.

**7. Tarayıcıda "Bu siteye ulaşılamıyor" / `ERR_CONNECTION_REFUSED`**
- Sebep: SesVer penceresi kapalı ya da kurulum henüz bitmedi.
- Çözüm: Siyah pencerede/Terminal'de `Running on local URL` yazısını bekle. Pencere kapandıysa başlatıcıyı tekrar çalıştır.

**8. GitHub'da depo görünmüyor / 404 / ZIP indirilemiyor**
- Sebep: Depo herkese açık olduğu için normalde olmamalı; genelde adres yanlış yazılmıştır, nadiren GitHub'ın kendi erişim sorunu ya da internet bağlantısı sorunu olabilir.
- Çözüm: Adresi kontrol et: https://github.com/hamarat52/sesver. GitHub'a giriş yapmak gerekmez. Birkaç dakika sonra tekrar dene.

**9. İlk üretim çok uzun sürüyor / "takıldı" gibi görünüyor**
- Sebep: İlk **Üret**'te ses modeli (yaklaşık 5 GB) internetten indirilir ve belleğe yüklenir. İnternet gerekir.
- Çözüm: Bekle; siyah pencerede/Terminal'de indirme ilerlemesi görünür. **Üret**'e tekrar tekrar basma. Sonraki üretimler daha hızlıdır ama yine de gerçek zamanlı değildir (M1 Mac'te 10 sn ses ≈ 70–80 sn).

**10. Bilgisayar çok yavaşladı / kilitlendi / bellek hatası (`out of memory`, `MemoryError`)**
- Sebep: Model çok bellek kullanır (yaklaşık 9 GB). 8 GB RAM'de bu donanım önerilmez.
- Çözüm: SesVer'i Ctrl+C ile durdur, diğer ağır uygulamaları ve tarayıcı sekmelerini kapat, daha kısa metinle tekrar dene. 8 GB RAM'li bilgisayarda kullanım önerilmez; dürüstçe söyle.

**10a. "Ses üretilemiyor. Gerekli dosyaların bir bölümü eksik ya da bozuk" / `OSError: [WinError 126] ... torch\lib\...`**
- Sebep: PyTorch'un dosyaları eksik ya da bozuk (yarım kalan kurulum, dolan disk ya da dosya silen bir virüs tarayıcısı olabilir). Sürüm kaydı yerinde durduğu için `pip install` "already satisfied" deyip düzeltmez.
- Çözüm: SesVer'i aç, üstteki şeritte **Onar**'a bas (1.4.6 ve sonrası). Şerit yer olmadığını söylüyorsa yazan kadar yer aç ya da **İşlemci sürümünü kur**'a bas. SesVer açılmıyorsa aynı onarım, SesVer klasöründe: `python-embed\python.exe onarim.py --onar`.

**10b. RTX 50 serisi (veya başka yeni) ekran kartıyla ses üretimi hep başarısız oluyor**
- Belirti: Kurulum biter, SesVer açılır, ama **Üret**'e her basışta "Üretim başarısız" hatası alınır; genelde mesajda `CUDA çekirdeği bu kartta yok` ya da günlükte (`sesver_log.txt`) `no kernel image is available for execution on the device` yazar.
- Sebep: Ekran kartının mimarisi (ör. RTX 50 serisi / Blackwell, "sm_120") kurulu PyTorch derlemesinden daha yeni. `torch.cuda.is_available()` yine de "evet" der (sürücü ve bağlam çalışıyor) ama o derlemede bu kart için derlenmiş bir çekirdek yoktur; ilk gerçek işlemde patlar. Güncel SesVer artık kurulumda gerçek bir GPU işlemiyle bunu önceden sınar ve çalışma anında otomatik olarak işlemciye (CPU) düşer; eski bir sürümdeyse veya düşüş olmadıysa aşağıdakini dene.
  - Blackwell (RTX 50xx) için `hizlandirma.py` doğru CUDA etiketini sürücü sürümüne göre seçer: sürücü ≥ 580 → `cu130`, sürücü 570-579 → `cu128` (cu126'da bu mimari için hiç çekirdek yok), sürücü < 570 → sürücü güncellemesi istenir. Eşik, NVIDIA'nın CUDA 12.8 GA için yayınladığı en düşük sürücü sürümünden (Linux ≥570.26 / Windows ≥570.65) gelir — bkz. https://docs.nvidia.com/cuda/archive/12.8.0/cuda-toolkit-release-notes/ (Table 3) ve cu128 cp311/win_amd64 tekerleklerinin varlığı için https://download.pytorch.org/whl/cu128/torch/ .
- Çözüm:
  1. **Ayarlar** sekmesine geç, **Kurulum günlüğü**nde ekran kartının adını ve durumunu gör (`⚠️ ... ekran kartı kullanılamıyor` yazıyorsa bu budur).
  2. **İşlemci (CPU) sürümüne geri dön** düğmesine bas; SesVer'i kapatıp yeniden aç. Üretim CPU'da (daha yavaş ama güvenilir) çalışır.
  3. Daha yeni bir ekran kartı derlemesi denemek istersen: yukarıdaki **Yedek yol — elle** adımlarını kullan, https://pytorch.org/get-started/locally/ sayfasında kartına uygun en güncel CUDA sürümünü (RTX 50xx + sürücü 570-579 ise `cu128`, sürücü ≥ 580 ise `cu130`) seç.
  4. Sorun sürerse `sesver_log.txt` dosyasını ve `nvidia-smi` çıktısını isteyip GitHub Issues'a yönlendir.

**11. Mac: `MACOS_BASLAT.command` açılmıyor / "izin verilmedi" (`Permission denied`)**
- Önce Adım M3'teki "Apple doğrulayamadı" çözümünü dene (Bitti → Sistem Ayarları → Gizlilik ve Güvenlik → Yine de Aç → parola).
- Sürmezse: Terminal uygulamasını aç, `cd ` yaz (sonunda bir boşluk), SesVer klasörünü Terminal penceresine sürükleyip bırak, Enter'a bas. Sonra şunu çalıştır:
  ```bash
  chmod +x MACOS_BASLAT.command && ./MACOS_BASLAT.command
  ```

**11b. Mac: "SesVer.app, SesVer proje klasörünün içinde durmalı" ya da "macOS SesVer'i geçici bir konumdan açtı" penceresi**
- Sebep: Kullanıcı ilk açılışı internetten indirilen klasördeki `SesVer.app` ile yaptı. macOS böyle uygulamaları geçici, salt-okunur bir konumdan çalıştırır (App Translocation) ve uygulama yanındaki proje dosyalarını göremez.
- Çözüm: Pencereyi kapat. Aynı klasördeki **`MACOS_BASLAT.command`**'ı aç (Adım M3, gerekirse "Yine de Aç" onayıyla). Başlatıcı klasörün indirme işaretini kaldırır. Bundan sonra `SesVer.app` normal açılır.
- `SesVer.app`'i klasörden çıkarıp başka yere (ör. Uygulamalar) taşıdıysa geri taşı.

**12. "Referans okunmuyor" (ses klonlamada)**
- Çözüm: 1–30 saniyelik geçerli bir WAV dosyası kullan. Tek kişinin konuştuğu, müziksiz, temiz 3–15 saniyelik kayıt en iyisidir.

**13. `DLL load failed... Uygulama Denetimi ilkesi bu dosyayı engelledi` hatası (Windows 11)**
- Tam hata metni genelde: `ImportError: DLL load failed while importing _multiarray_umath: Uygulama Denetimi ilkesi bu dosyayı engelledi.` (İngilizce Windows'ta: `An Application Control policy has blocked this file.`)
- Sebep: Windows 11'in **Akıllı Uygulama Denetimi** (Smart App Control) güvenlik özelliği, imzasız bir kütüphane dosyasını (genelde NumPy'ın DLL'i) engelledi. SesVer'in kendi hatası değil. İmzasız dosyaların Microsoft'taki güven puanı her yeni kütüphane sürümünde sıfırdan başladığı için çok yeni sürümler daha sık engellenir (bkz. https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation). SesVer bu yüzden NumPy/SciPy'ı daha köklü sürümlere sabitler; bu riski **azaltır, sıfırlamaz**.
- Çözüm (güncel SesVer bu adımları hata ekranında da gösterir):
  1. **Ayarlar**'ı aç (Windows tuşu + I).
  2. **Gizlilik ve Güvenlik → Windows Güvenliği**'ne gir.
  3. **Uygulama ve Tarayıcı Denetimi**'ni aç.
  4. **Akıllı Uygulama Denetimi Ayarları**'na tıkla.
  5. **Kapalı**'yı seç (izin sorulursa **Evet**).
  6. SesVer'i tekrar başlat.
- Not: Bu bir Windows güvenlik özelliğidir. Kalıcı olarak kapatmak istemiyorsan SesVer'i her kullanımdan önce geçici olarak kapatıp sonra tekrar açabilirsin; ya da SesVer güncellemelerini takip et, daha köklü kütüphane sürümleriyle bu riski azaltıyoruz. Dikkat: Özelliği **tekrar açabilmek** için Windows güncel olmalı (Nisan 2026 güncellemesi KB5083769 ve sonrası). Daha eski Windows'ta bir kez kapatılınca yeniden açmak için Windows'u sıfırlamak gerekir. Ekim 2026 güncellemesinden (KB5127648) sonra bazı bilgisayarlarda açma düğmesi gri kalabiliyor; Microsoft bunu bilinen sorun olarak listeliyor. Kullanıcıya bunu kapatmadan önce söyle.
- Daha eski bir SesVer sürümünden güncelledi ve sabitlenmiş NumPy sürümünü almak istiyorsa: başlatıcı kurulumu yalnız ilk seferde yapar. `python-embed\sesver_kurulum_tamam.txt` dosyasını (eski yöntemde `.venv\sesver_kurulum_tamam.txt`) sil ve `WINDOWS_BASLAT.bat`'ı tekrar çalıştır; kurulum adımları yeniden çalışır ve NumPy sabit sürüme indirilir. Bu da engeli kesin olarak önlemez; engel sürerse yukarıdaki adımları uygula.
- Hata metninde "Uygulama Denetimi" / "Application Control" geçmiyor, yalnız `DLL load failed ... belirtilen modül bulunamadı` yazıyorsa sorun başka bir eksik dosya olabilir; `sesver_log.txt` dosyasındaki tam hatayı iste ve incele.

---

## Elle kurulum (yalnız başlatıcı hiç çalışmazsa)

Başlatıcı sürekli başarısız oluyorsa, SesVer klasöründe komut penceresi açıp bu komutları **sırayla, tek tek** çalıştırt. Her komuttan sonra hata olup olmadığını sor.

Windows (PowerShell; klasörün adres çubuğuna `powershell` yazıp Enter):
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r kilit\pip.txt
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r kilit\torch-pypi.txt
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r kilit\voxcpm.txt
.\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: --no-binary=proxy-tools --no-build-isolation -r kilit\windows-x64-py311.txt
.\.venv\Scripts\python.exe app.py
```
`py` çalışmazsa ilk satırda `python -m venv .venv` kullan. Python 3.10 ya da 3.12 ise son kurulum satırında `py311` yerine `py310` / `py312` yaz. Kilit dosyaları her paketi sabit sürüm ve SHA-256 ile verir; `requirements.txt`'yi doğrudan kurdurma.

Mac (Terminal; `cd ` yazıp klasörü pencereye sürükle, Enter):
```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes --no-deps -r kilit/pip.txt
python -m pip install --require-hashes --no-deps -r kilit/torch-pypi.txt
python -m pip install --require-hashes --no-deps -r kilit/voxcpm.txt
python -m pip install --require-hashes --only-binary=:all: --no-binary=proxy-tools --no-build-isolation -r kilit/macos-arm64-py311.txt
python app.py
```

Sonra tarayıcıda http://127.0.0.1:7860 adresini aç.

---

## Sorumlu kullanım (kullanıcıya kurulum sonunda kısaca hatırlat)

- Yalnız kendi sesini veya açık izin aldığı birinin sesini klonlasın.
- Ürettiği sesi paylaşırken "AI ile üretildi" diye belirtmesi gerekir.
- SesVer'in kodu açık kaynaktır (MIT License); ücretsizdir, ticari kullanım dahil serbestçe kullanılabilir.

---

## Çözülemeyen hatalar

Kullanıcı bir hata mesajı yapıştırırsa, bu dosyadaki bilinen hatalarla eşleştirmeyi dene; eşleşmiyorsa GitHub Issues'a yönlendir: https://github.com/hamarat52/sesver/issues

Issue açarken şunları yazmasını öner: işletim sistemi, Python sürümü, RAM miktarı, hangi adımda kaldığı ve hata mesajı. Kişisel bilgileri ve özel ses kayıtlarını paylaşmamasını hatırlat.
