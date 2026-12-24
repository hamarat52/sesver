# Değişiklikler

## 1.4.6 (2026-12-25)

- Bozuk kurulum artık SesVer'in içinden düzelir: ses üretimi için gereken bileşen (PyTorch) açılamıyorsa her sekmenin üstünde bunu düz dille söyleyen bir şerit ve **Onar** düğmesi çıkar. Onar bileşeni yeniden indirir, SHA-256 kilidiyle doğrular, baştan kurar ve yeni bir süreçte gerçekten açıldığını sınar. Eskiden yalnız "OSError" görünüyordu.
- Onarımdan önce boş disk ölçülür; yetmiyorsa gereken ve olan miktar yazılır, hiçbir şey indirilmez. Ekran kartı sürümü kurulamazsa işlemci sürümüne geçiş önerilir. Onarım yarıda kesilirse SesVer yine açılır ve önceki dosyalar geri konur.
- Windows kurulumu: indirmeden önce boş disk ölçülür, yer yoksa yarım kurulum bırakılmaz. Ekran kartı sürümüne yer yetmiyorsa işlemci sürümü kurulur. Yarım kalan ekran kartı kurulumunun kalıntıları işlemci sürümünden önce temizlenir. PyTorch gerçekten açılmadan kurulum "tamam" sayılmaz. Sağlam kurulumda ek indirme yoktur.
- Doğru hata iletileri: Windows'un "sayfalama dosyası çok küçük" ve "sistem kaynağı yetersiz" hataları bellek yetersizliği olarak söylenir. İnmiş ama okunamayan model dosyası için artık internet suçlanmaz; ne yapılacağı ve model klasörünün yeri yazılır.
- **TXT / CSV yükle** sağ üstte, her ekranda: tek tıkla kuyruğa toplu ekleme penceresi açılır. Ekledikten sonra Kuyruk ve **Başlat** görünür. Kuyruk ekranındaki giriş de duruyor.
- Ses Oluştur ilk açıldığında boş aday kartları, oynatıcılar ve işe yaramayan düğmeler görünmez; her aday hazır olunca kartı gelir.

## 1.4.5 (2026-12-05)

- Windows'ta uygulama içinden güncelleme: SesVer'i kurulum programıyla kurduysanız yeni sürüm çıkınca **Ayarlar → Güncellemeler**'de (ve sayfanın üstündeki "Yeni sürüm var" bildiriminde) **Şimdi güncelle** düğmesi çıkar. Bastığınızda SesVer yeni kurulum dosyasını yalnız bu projenin GitHub release'inden indirir; indirme ilerlemesi görünür, **İndirmeyi durdur** ile vazgeçebilirsiniz.
- İndirilen dosya çalıştırılmadan önce SHA-256 özetiyle GitHub'ın yayımladığı değere karşı doğrulanır; tutmazsa dosya silinir, çalıştırılmaz ve release sayfası bağlantısıyla açık bir ileti çıkar. Başka bir adresten gelen dosya da reddedilir.
- Kuyrukta bekleyen ya da süren bir üretim (ya da o an süren bir ses üretimi) varsa SesVer kapanmadan önce açılır pencereyle sorar (Esc = Vazgeç); işler silinmez, yeniden açılınca "Kaldığı yerden devam et" ile sürer.
- Kurulum sessiz yapılır (yalnız ilerleme penceresi), bitince SesVer yeni sürümle kendiliğinden açılır ve köşede "SesVer v1.4.5 sürümüne güncellendi" der. Seslerim, outputs ve ayarlar aynen kalır; "Açılışta güncellemeleri denetle" seçiminiz değişmez. Kurulum başarısız olur ya da iptal edilirse eski sürüm yerinde kalır, SesVer onunla açılıp ne olduğunu ve release sayfasını gösterir.
- İnternet yoksa ya da GitHub yanıt vermezse ne olduğu yazılır; release sayfası bağlantısı her durumda yerinde.
- Mac, Linux ve kaynak koddan (git/ZIP) çalıştırmada düğme yok; davranış 1.4.4 ile aynı. Hiçbir şey kendiliğinden indirilmez ya da kurulmaz.
- Gizlilik politikası (README) ve kurulumdaki gizlilik sayfası yeni indirme isteğini anlatır: yalnız siz bastığınızda, yalnız GitHub'dan, kişisel veri gönderilmeden.
- Ses Klonlama › Referans ses tek kart oldu: dosyayı seçin ya da sürükleyin, ya da **Mikrofonla kaydet** ile mikrofonunuzu seçip kaydedin. Kayıt sürerken süre ve ne kadar uygun olduğu yazar; bitince kaydı dinler, metnini yazar ya da **Otomatik yazıya dök**'e basarsınız. Adım sayısı 3'ten 2'ye indi.
- **Kütüphaneye ekle** artık açılır pencere: ad, kategori, kısa açıklama ve izin kutucuğu burada. Kayıt 20 sn'den uzunsa kullanılacak 8–20 sn'lik bölümü pencerede seçip o bölümün metnini yazarsınız. Kayıt 8 sn'den kısaysa kart nedenini söyler; klonlamak için yine kullanılabilir. Eklendikten sonra **Bu sesle seslendir** sizi Ses Kütüphanesi'ne yeni ses seçili olarak götürür.
- Ses Oluştur → Dosya yükle kalktı; kendi kaydınızı Ses Klonlama'dan kütüphaneye eklersiniz. Ses Oluştur yalnız seçimlerle ses tarif eder. Daha önce eklediğiniz sesler Seslerim'de aynen durur.

## 1.4.4 (2026-12-04)

- Ses Klonlama'dan kütüphaneye kaydetme: klonladığınız referans kaydı ad verip doğrudan Ses Kütüphanesi'ne (Seslerim) kaydedebilirsiniz; üretilen sesi indirip Ses Oluştur → Dosya yükle'ye yeniden yüklemeniz gerekmez. "Klonla ve Üret"in altındaki **Bu referansı Ses Kütüphanesi'ne kaydet** bölümünü kullanın. Kaydedilen, klonun ürettiği ses değil referans kayıt ve metnidir (klondan klon kaliteyi düşürür).
- Dosya yükle ile aynı kurallar geçerli: izin kutucuğu, boş olmayan referans metni (2. adım), ses adı ve 8–20 sn. Referans 8 sn'den kısaysa bölüm nedenini ve ne yapacağınızı söyler; klonlamak için aynı kayıt yine kullanılabilir. 20 sn'den uzunsa kullanılacak 8–20 sn'lik aralığı seçip o aralığın metnini yazarsınız (Otomatik yazıya dök burada da çalışır).
- Kaydedince sekmedeki metin, referans ve üretilen ses yerinde kalır; yeni ses Seslerim'de seçili olur, **Ses Kütüphanesi'ne git** ile geçebilirsiniz.
- Ses kartları: kartın herhangi bir yerine tıklayınca (ya da Tab ile gelip Enter/Boşluk) ses seçilir; "Seç" düğmesi kalktı, seçili kart koyu çerçeve ve onay işaretiyle belli olur. Örnek ses kartın sağ üstündeki oynat simgesiyle çalar (çalarken durdur simgesi); aynı anda tek ses kuralı geçerli. Kendi seslerinizde silme simgesi de sağ üstte.
- Hazır seslerdeki "Kopyala" düğmesi kalktı: efekt ön ayarını hazır sese de doğrudan kaydedebilirsiniz (hazır ses dosyaları değişmez; ayar Seslerim klasöründe saklanır).
- Efektler: açıklama tek satır; aç/kapa kutucukları ve "Efekt ayarları" kutusu kalktı, ayarlar hep görünür. Her efekt fiziksel cihazlardaki gibi döner bir düğme: sürükleyin, fare tekerleğini ya da ok tuşlarını kullanın (Home = 0, End = 100, çift tıklama = 0). Her efekt 0'dan başlar; 0 = uygulanmaz. Değer 0'dan büyükken ses işleme eskisiyle aynı.
- Ses Kütüphanesi başlığındaki dil etiketi artık **Okuma dili** seçicisi (modelin desteklediği 30 dil). Model dili metinden kendisi anlar; seçim metin kutusundaki örneği ve ipucunu o dile çevirir, Arapça ve İbranice'de kutu sağdan başlar. Türkçe dışında bir dil seçilince Hızlı Mod'un yalnız Türkçe okuduğu yazılır.
- Üst sekmeler arasında geçerken koyu seçim kutusu yeni sekmeye kayar (hareket azaltma açıksa anında).
- Duygu seçince çıkan "sesin benzerliğini biraz azaltır" uyarısı kırmızı (Ses Klonlama'daki aynı ipucu da).
- "Kuyruğa eklendi", "Ses silindi.", "Kaydedildi" gibi iletiler birkaç saniyelik bildirim olarak çıkıp kaybolur; artık Sonuç kartında üretilen sesin üstünde kalmıyor.
- Onaylar (ses silme, kuyruğu boşaltma, Hızlı Mod'u kaldırma) ve dosyadan içe aktarma önizlemesi açılır pencerede. Esc ya da Vazgeç kapatır, silme düğmesi kırmızı.
- Sol üstteki "SESVER by HamaratLabs" tıklanınca hamaratlabs.com varsayılan tarayıcınızda açılır.
- Seed alanları (Ses Oluştur adayları ve Hızlı Mod) yalnız rakam kabul eder; 0'ın altı ve üst sınırın (4294967295) üstü yazılamaz, sınır alanın etiketinde görünür. Hızlı Mod'da boş bırakmak yine her seferinde farklı okuma demek.
- Hızlı Mod altyazı (SRT) indirme alanı: dosya adı tam okunur, yanında açık bir **İndir** düğmesi var.
- Ses Klonlama'daki "Bu referansı Ses Kütüphanesi'ne kaydet" bölümü artık kapalı kutu değil, hep görünür; Kaydet düğmesinde kaydetme simgesi var.
- Ayarlar simgesi dişli çark oldu.

## 1.4.3 (2026-11-30)

- Aynı anda tek ses çalar: bir ses çalarken başka bir oynatıcıda oynata basınca önceki ses duraklar. Ses Oluştur'daki 4 aday, Ses Kütüphanesi'ndeki örnekler, üretilen ve efektli ses, Ses Klonlama, Hızlı Mod ve kuyruk oynatıcıları için geçerli.
- Yeni ses baştan çalar: bir adayı yarıya kadar dinleyip adayları yeniden ürettiğinizde yeni ses artık eski yerden değil, baştan başlıyor. Ses Kütüphanesi ve Ses Klonlama'da yeniden üretilen ses için de aynı.
- Küçük pencerede düzen: 900-1100 px genişliğindeki pencerede sayfa artık pencereyi kullanıyor (önce iki yanda boşluk kalıp sütunlar daralıyordu). "Üret" ve "Kuyruğa ekle" yanındaki açıklama yazısı sıkışıp düğmenin altına girmiyor; dar pencerede düğmelerin üstüne geçer. Ses Klonlama ve Dosya yükle'de kaydın metni kutusu daralmıyor, "Otomatik yazıya dök" gerekirse altına geçer. Kapalı "Efekt ayarları" ve "Gelişmiş" kutularındaki ok simgesi kenardan taşmıyor (Windows'ta yatay kaydırma çubuğu açabiliyordu).
- Ses kartlarındaki kategori etiketleri ve "by HamaratLabs" imzası biraz büyüdü (en az 12 px), daha kolay okunuyor.
- Ayarlar: donanım taranırken artık "processing | 2.1s" gibi ham bir satır görünmüyor; yerine arayüz dilinde kısa "Donanım taranıyor…" iletisi çıkıyor ("Yeniden tara" dahil).

## 1.4.2 (2026-11-12)

- Ses Oluştur → Dosya yükle'de artık mikrofonla doğrudan kayıt alabilirsiniz: dosya kutusunun altındaki **Mikrofonla kaydedin** bölümünde **Kaydet**'e basıp konuşun, **Durdur**'a basın. Kayıt sürerken süre 8–20 sn kuralına göre gösterilir (kısa / uygun / 20 sn'yi geçti); kaydı dinleyip beğenmezseniz silip yeniden alabilirsiniz.
- Mikrofon kaydı dosya yüklemeyle aynı işlemlerden geçer: mono 16-bit WAV'a çevrilir, sessizlik kırpılır, aynı uyarılar ve 8–20 sn kuralı, uzunsa aralık seçimi, yerel Whisper ile yazıya dökme ve izin kutucuğu işaretlenmeden kaydetmeme. Kayıt yalnız bu bilgisayarda kalır.
- Mikrofon izni verilmezse, mikrofon bulunamazsa ya da başka bir uygulama kullanıyorsa kısa bir ileti ne yapacağınızı söyler; dosya yükleme her zaman çalışır.
- Mac: SesVer ilk kayıtta mikrofon izni ister (Sistem Ayarları → Gizlilik ve Güvenlik → Mikrofon'da SesVer olarak görünür). Bunun için uygulamaya mikrofon kullanım açıklaması ve mikrofon yetkisi eklendi.
- Ses Klonlama'da referans sesi de mikrofonla kaydedebilirsiniz: referans kutusunun altındaki mikrofon simgesine, sonra **Kaydet**'e basın. Süre 1–30 sn kuralına göre gösterilir (3–15 sn önerilir); kayıt yüklenen dosyayla aynı denetimden geçer ve **Otomatik yazıya dök** kayıtla da çalışır. Aynı izin ve cihaz iletileri burada da gösterilir.
- README: özellik satırı, sorun giderme ve gizlilik politikası (mikrofon kaydı yalnız bilgisayarınızda kalır) güncellendi.
- Mikrofon kayıtları ve yüklenen ses dosyaları artık birikmiyor: SesVer bunları ve hazırlık kopyalarını kendi geçici klasöründe tutar; kayıt ses olarak kaydedilince, 2 saat kullanılmayınca (30 dakikada bir bakılır) ve her durumda SesVer kapanınca siler. Hazırlık kopyaları artık `outputs/`'a yazılmaz. Başka uygulamaların dosyalarına, kayıtlı seslere ve `outputs/`'a dokunulmaz.
- Eski sürümlerin `outputs/` içine bıraktığı `yukleme-*.wav` hazırlık kopyaları otomatik silinmez; isterseniz kendiniz silebilirsiniz (README'de not var).
- Windows: kurulum sihirbazında **Kurulumu durdur**'a basınca arkada çalışan bir Python süreci kalmıyor. Önceden nadiren, durdurmaya tam yeni bir adım başlarken basılırsa paket kurulumu arkada sürüp SesVer klasörünü meşgul edebiliyordu.

## 1.4.1 (2026-11-12)

- İlk üretim mesajı artık doğru: ses modeli bilgisayarınızda kayıtlıysa yalnız "belleğe yükleniyor, indirme yapılmaz" yazar. Model gerçekten ilk kez inecekse bunu boyutuyla (yaklaşık 5 GB) bir kez söyler ve indirme sürerken "Ses modeli indiriliyor: 1.49 / 4.96 GB (%30)" gibi anlaşılır bir ilerleme gösterir. Normal üretim, klon, ses tarifi ve kuyrukta aynı.
- "0/0 B | 0/0 B | 6.4s" gibi ham ilerleme satırları arayüzde görünmüyor; durum mesajı ilerleme göstergesinin altında soluklaşmıyor, okunuyor.
- Adaylar: her aday kartında seed ve üretim süresi yazıyor ("Aday 2 · seed 22 · 41.3 saniye"), bitince toplam süre görünüyor.
- Adaylar: seed değiştirilebiliyor. Bir adayın seed'ini yazıp "Yeniden üret"e basınca yalnız o aday yeniden üretilir, diğerleri değişmez. Geçerli seed 0 ile 4294967295 arası bir tam sayı; aynı tarif, aynı cümle ve aynı seed aynı sesi verir. Kaydedilen ses, seçilen adayın gerçek seed'ini saklar.
- Aday kartları sadeleşti: oynatıcı kartın içine sığıyor, düğmeler taşmıyor, kaydırma çubuğu çıkmıyor (dar pencere ve Arapça dahil).
- Windows: kaldırırken indirilen Python ortamını ve paketleri (yaklaşık 3 GB) saklamayı seçebilirsiniz ("Sakla" varsayılan). Aynı klasöre yeniden kurunca bunlar yeniden inmez. Sessiz kaldırma eskisi gibi siler; `/BILESENLERISAKLA` ile saklar.
- Windows kurulum testleri, üstüne yeniden kurulumda ve "Sakla" ile kaldırıp yeniden kurulumda paketlerin yeniden inmediğini ölçüyor.
- Ayarlar → Güncellemeler'de **Güncellemeleri şimdi denetle** düğmesi: basınca o an GitHub'daki son sürüme bakar ve sonucu hemen gösterir (güncel, yeni sürüm var ya da denetlenemedi ve kısa nedeni). "Açılışta güncellemeleri denetle" kapalıyken de çalışır; istek sürerken düğme "Denetleniyor…" yazar ve ikinci kez basılamaz. SesVer güncellemeyi kendisi indirmez.
- Sağ üstteki dil seçicinin üstündeki "Arayüz dili" yazısı kaldırıldı; seçici seçili dilin adını gösterir.
- Ses Kütüphanesi ve Ses Klonlama'da metin kutusunun altında tek satır: "Hangi dilde yazarsanız o dilde okur."
- Efektler daha kolay bulunuyor: ses hazır olunca Sonuç kartında **Efekt ekle** düğmesi çıkar, efekt ayarlarını açar ve oraya götürür. Efektler kartı efektleri adıyla sayar.
- Sayfanın altındaki model kutucuğu, model bilgisayarınızdaysa artık "~5 GB indirilir" demiyor: "Ses modeli bilgisayarınızda. Yeniden indirilmez."
- Arayüzdeki bütün metinlerden ve çevirilerden uzun tire kaldırıldı.

## 1.4.0 (2026-11-09)

- Büyük "Yazdığınız metne ses verin." karşılaması artık panelde sürekli yer kaplamıyor: SesVer açılırken ekranın ortasında kısa bir açılış ekranı olarak belirip kayboluyor, çalışma alanı sayfanın üstünden başlıyor. Tıklama ya da bir tuşla hemen geçilebilir; dil değiştirince ya da sayfayı yenileyince tekrar oynamaz. Hareket azaltma açıksa animasyonsuz gösterilir.
- Sol üstte küçük SesVer markası kalıcı olarak duruyor; uyarılar ve "AI ile üretildi" bilgisi yerinde.
- Mac: SesVer oturum kapatılırken, sistem kapanırken ya da Etkinlik Monitörü'nden kapatıldığında yanlışlıkla çıkan "SesVer beklenmedik şekilde kapandı (çıkış kodu 143)" penceresi artık gösterilmiyor. Gerçek bir hata olursa pencere yine çıkar.
- Mac: SesVer.app süreci kapatılınca (ör. Etkinlik Monitörü'nden) SesVer penceresi de kapanıyor; arkada sahipsiz açık kalmıyor.

## 1.3.1 (2026-11-08)

- Mac kurulumu README'de baştan yazıldı: SesVer artık Apple onaylı bir DMG olarak iniyor. İndirip Uygulamalar'a sürüklemeniz ve açmanız yeterli; "Yine de Aç" adımı yok.
- İlk kurulumda inen her şey sabit sürümle ve bilinen bir SHA-256 özetiyle iniyor: Python, PyTorch ve tüm paketler. Bir dosyanın özeti tutmazsa kurulum durur, hiçbir şey çalıştırılmaz ve SesVer bunu açıkça söyler.
- Uygulamaya özel Python 3.11.18'e güncellendi; artık "en yeni sürüm" sorgusu yapılmıyor, tek bir doğrulanmış sürüm iniyor.
- Ses modeli ve yazıya dökme modeli belirli bir sürüme sabitlendi. Modeli zaten indirdiyseniz yeniden inmez.
- Hızlı Mod paketleri de SHA-256 özetiyle kuruluyor.
- Mac'te macOS 14 (Sonoma) ya da daha yenisi gerekir; daha eski macOS'ta kurulum başlamadan açık bir mesaj çıkar. Eski bir kurulum varsa SesVer onunla açılmaya devam eder.
