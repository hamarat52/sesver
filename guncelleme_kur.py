"""Uygulama içinden güncelleme, Aşama 2 (1.4.5): yalnız Windows'ta, kurulum programıyla kurulmuş SesVer.

Hiçbir şey kendiliğinden olmaz; akış yalnız kullanıcı Ayarlar → Güncellemeler'de (ya da açılış
şeridinde) "Şimdi güncelle"ye basınca başlar (app.py):

1. GitHub'daki son release yeniden okunur (guncelleme.elle_denetle: aynı tek GET). Kurulum dosyasının
   bilgisi (guncelleme.Kurulum: ad, adres, boyut, SHA-256) aynı yanıttan süzülür.
2. ``indir``: dosya yalnız ``guncelleme.kurulum_adresi(sürüm)`` adresinden indirilir
   (https://github.com/hamarat52/sesver/releases/download/v<X.Y.Z>/SesVer-Kurulum-<X.Y.Z>.exe).
   Yönlendirme yalnız https ve GitHub'ın indirme sunucularına (GITHUB_INDIRME_SUNUCULARI) izinlidir.
   Boyut GitHub'ın bildirdiğiyle aynı olmalı; SHA-256 özeti tutmazsa dosya silinir, çalıştırılmaz.
   İstek gövdesizdir; başlıklarda yalnız User-Agent (SesVer/<sürüm>) ve Accept vardır.
3. Kuyrukta iş varsa arayüz önce sorar (app.py, açılır pencere).
4. ``yardimci_baslat``: guncelleme_yardimci.py indirme klasörüne kopyalanır ve SesVer'in kendi
   python-embed\\pythonw.exe'siyle ayrı süreç olarak başlatılır; ardından SesVer kapanır (``kapat``).
   Yardımcı SesVer'in kapanmasını bekler, özeti yeniden doğrular, kurulumu sessiz çalıştırır, sonucu
   sonuc.json'a yazar ve SesVer'i yeniden açar (başarıda yeni sürüm, başarısızlıkta Inno Setup'ın geri
   aldığı eski sürüm). Ayrıntı: guncelleme_yardimci.py.
5. Yeniden açılışta ``onceki_sonuc`` sonuc.json'u bir kez okur (arayüz sonucu gösterir) ve indirilen
   kurulum dosyasını siler.

Dosyalar: <sistem geçici klasörü>\\sesver-guncelleme\\ (KLASOR_ADI): SesVer-Kurulum-<sürüm>.exe(.part),
guncelleme_yardimci.py kopyası, yardimci.log, kurulum.log (Inno Setup günlüğü), sonuc.json.

Mac, Linux, kaynak koddan (git deposu) çalıştırma ya da kurulum programı olmadan (ZIP) kurulum:
``guncellenebilir()`` False; düğme çıkmaz, bugünkü bağlantı kalır. Yalnız standart kütüphane.
"""
import hashlib
import hmac
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import guncelleme
import surum

log = logging.getLogger("sesver")

UYGULAMA_DIZINI = Path(__file__).resolve().parent
# windows/SesVer.iss AppId (DEĞİŞTİRMEYİN); Inno Setup kullanıcı başına kurulumda HKCU'ya yazar.
APP_ID = "{12D750B7-D7C7-400A-A81A-2A083B04A266}"
KALDIRMA_ANAHTARI = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}_is1"
KLASOR_ADI = "sesver-guncelleme"
YARDIMCI = "guncelleme_yardimci.py"
SONUC_DOSYASI = "sonuc.json"
PARCA = 64 * 1024
OKUMA_ZAMAN_ASIMI_SN = 20.0
EN_FAZLA_YONLENDIRME = 5
GITHUB_INDIRME_SUNUCULARI = frozenset({"github.com", "objects.githubusercontent.com",
                                       "release-assets.githubusercontent.com"})
KAPANMA_GECIKMESI_SN = 2.0   # son "Kurulum başlıyor" iletisi ekrana ulaşsın
SONUC_EN_ESKI_SN = 24 * 3600
# Yardımcıya geçmeyecek ortam değişkenleri: bu oturumun geçici klasörü (kapanınca silinir) ve
# başlatıcının açılış durumu dosyası; yeniden açılan SesVer kendininkini kurar.
_AKTARILMAYAN = ("GRADIO_TEMP_DIR", "SESVER_DURUM_DOSYASI")


class IndirmeHatasi(Exception):
    """neden: internet | zaman_asimi | sinir | yanit | eksik | adres | dogrulama | disk | iptal"""

    def __init__(self, neden, ayrinti=""):
        super().__init__(f"{neden}: {ayrinti}" if ayrinti else neden)
        self.neden = neden


def klasor():
    return Path(tempfile.gettempdir()) / KLASOR_ADI


# --- Kimde düğme var? -----------------------------------------------------------------------
def _kayitli_konum():
    """Inno Setup'ın HKCU kaldırma kaydındaki kurulum klasörü (yoksa None)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KALDIRMA_ANAHTARI) as anahtar:
            return str(winreg.QueryValueEx(anahtar, "InstallLocation")[0])
    except (ImportError, OSError):
        return None


def _ayni_klasor(a, b):
    def norm(p):
        return os.path.normcase(os.path.normpath(os.path.abspath(str(p).rstrip("\\/"))))
    return norm(a) == norm(b)


def _pythonw(calistirici=None):
    """Bu SesVer'i çalıştıran Python'un yanındaki pythonw.exe (konsolsuz); yoksa None."""
    aday = Path(calistirici or sys.executable).with_name("pythonw.exe")
    return aday if aday.is_file() else None


def uygunluk(platform=None, dizin=None, kayit=_kayitli_konum, calistirici=None):
    """"" ise "Şimdi güncelle" sunulabilir; değilse nedeni (log ve testler için):
    platform (Windows değil) | gelistirici (git deposu) | kurulum_yok (unins000.exe yok: ZIP/elle kurulum) |
    kayit (kaldırma kaydı yok ya da başka klasörü gösteriyor) | python (pythonw.exe yok)."""
    platform = sys.platform if platform is None else platform
    if not platform.startswith("win"):
        return "platform"
    dizin = Path(dizin or UYGULAMA_DIZINI)
    if (dizin / ".git").exists():
        return "gelistirici"
    if not (dizin / "unins000.exe").is_file():
        return "kurulum_yok"
    konum = kayit()
    if not konum or not _ayni_klasor(konum, dizin):
        return "kayit"
    if _pythonw(calistirici) is None:
        return "python"
    return ""


_UYGUNLUK = []


def guncellenebilir():
    """Bu süreçte "Şimdi güncelle" sunulur mu (bir kez hesaplanır, nedeni log'a bir satır)."""
    if not _UYGUNLUK:
        neden = uygunluk()
        _UYGUNLUK.append(neden)
        if sys.platform.startswith("win"):
            log.info("Uygulama içinden güncelleme: %s.", "açık" if not neden else f"kapalı ({neden})")
    return _UYGUNLUK[0] == ""


# --- İndirme ve doğrulama -------------------------------------------------------------------
def yonlendirme_izinli(adres, deneme=None):
    """Kurulum indirmesinde izinli yönlendirme hedefi: https + GitHub indirme sunucusu (deneme
    sunucusunda yalnız aynı yerel köke)."""
    deneme = guncelleme.deneme_sunucusu() if deneme is None else deneme
    if deneme:
        return isinstance(adres, str) and adres.startswith(deneme + "/")
    try:
        u = urllib.parse.urlsplit(adres)
        port = u.port
    except (ValueError, TypeError, AttributeError):
        return False
    return (u.scheme == "https" and u.hostname in GITHUB_INDIRME_SUNUCULARI and port in (None, 443)
            and not u.username and not u.password)


class _Yonlendirme(urllib.request.HTTPRedirectHandler):
    max_redirections = EN_FAZLA_YONLENDIRME

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not yonlendirme_izinli(newurl):
            raise IndirmeHatasi("adres", f"izinsiz yönlendirme {str(newurl)[:80]}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _ac(adres, zaman_asimi):
    istek = urllib.request.Request(adres, method="GET", headers={
        "Accept": "application/octet-stream",
        "User-Agent": f"SesVer/{surum.__version__}",
    })
    return urllib.request.build_opener(_Yonlendirme).open(istek, timeout=zaman_asimi)  # noqa: S310


def _sil(yol):
    try:
        Path(yol).unlink()
    except OSError:
        pass


def sha256_dosya(yol):
    h = hashlib.sha256()
    with open(yol, "rb") as f:
        for parca in iter(lambda: f.read(1024 * 1024), b""):
            h.update(parca)
    return h.hexdigest()


def indir(kurulum, hedef, iptal=None, ilerleme=None, ac=_ac):
    """``kurulum``ı ``hedef``e indirir; boyut ve SHA-256 tutarsa hedef yolu döner. Her hatada yarım ya da
    tutmayan dosya silinir ve IndirmeHatasi fırlar (dosya hiçbir durumda çalıştırılmaz)."""
    if kurulum.adres != guncelleme.kurulum_adresi(kurulum.surum) or not kurulum.ad.endswith(".exe"):
        raise IndirmeHatasi("adres", str(kurulum.adres)[:80])
    hedef = Path(hedef)
    gecici = hedef.with_name(hedef.name + ".part")
    try:
        hedef.parent.mkdir(parents=True, exist_ok=True)
        f = open(gecici, "wb")
    except OSError as exc:
        raise IndirmeHatasi("disk", str(exc)[:120]) from exc
    h, alinan = hashlib.sha256(), 0
    try:
        with f:
            try:
                yanit = ac(kurulum.adres, OKUMA_ZAMAN_ASIMI_SN)
            except IndirmeHatasi:
                raise
            except Exception as exc:  # noqa: BLE001
                raise IndirmeHatasi(guncelleme._hata_nedeni(exc), str(exc)[:120]) from exc
            with yanit:
                uzunluk = (getattr(yanit, "headers", None) or {}).get("Content-Length")
                if uzunluk and str(uzunluk).isdigit() and int(uzunluk) != kurulum.boyut:
                    raise IndirmeHatasi("eksik", f"Content-Length {uzunluk} != {kurulum.boyut}")
                while True:
                    if iptal is not None and iptal.is_set():
                        raise IndirmeHatasi("iptal")
                    try:
                        parca = yanit.read(PARCA)
                    except Exception as exc:  # noqa: BLE001
                        raise IndirmeHatasi(guncelleme._hata_nedeni(exc), str(exc)[:120]) from exc
                    if not parca:
                        break
                    alinan += len(parca)
                    if alinan > kurulum.boyut:
                        raise IndirmeHatasi("eksik", f"beklenenden büyük (> {kurulum.boyut})")
                    h.update(parca)
                    try:
                        f.write(parca)
                    except OSError as exc:
                        raise IndirmeHatasi("disk", str(exc)[:120]) from exc
                    if ilerleme is not None:
                        ilerleme(alinan, kurulum.boyut)
        if alinan != kurulum.boyut:
            raise IndirmeHatasi("eksik", f"{alinan} / {kurulum.boyut} bayt")
        if iptal is not None and iptal.is_set():
            raise IndirmeHatasi("iptal")
        if not hmac.compare_digest(h.hexdigest(), kurulum.sha256):
            raise IndirmeHatasi("dogrulama", f"sha256 {h.hexdigest()[:12]}… != {kurulum.sha256[:12]}…")
        try:
            os.replace(gecici, hedef)
        except OSError as exc:
            raise IndirmeHatasi("disk", str(exc)[:120]) from exc
        return hedef
    except BaseException:
        _sil(gecici)
        raise


class Guncelleyici:
    """Tek indirme: arka plan thread'i indirir, arayüz ``anlik()`` ile ilerlemeyi okur, ``iptal()`` durdurur.
    asama: bos | indiriliyor | dogrulaniyor | hazir | hata | iptal | kuruluyor"""

    def __init__(self, indir_fn=indir, klasor_fn=klasor):
        self._indir = indir_fn
        self._klasor = klasor_fn
        self._kilit = threading.Lock()
        self._durum = {"asama": "bos"}
        self._iptal = None
        self._hazir = None  # (Kurulum, Path): doğrulanmış, çalıştırılmayı bekleyen dosya

    def anlik(self):
        with self._kilit:
            return dict(self._durum)

    def suruyor(self):
        return self.anlik()["asama"] in ("indiriliyor", "dogrulaniyor", "kuruluyor")

    def baslat(self, kurulum):
        """İndirmeyi başlatır; bu sürümün doğrulanmış dosyası zaten hazırsa yeniden indirmez.
        Başka bir indirme sürüyorsa False."""
        with self._kilit:
            if self._durum["asama"] in ("indiriliyor", "dogrulaniyor", "kuruluyor"):
                return False
            if self._hazir and self._hazir[0] == kurulum and self._hazir[1].is_file():
                self._durum = {"asama": "hazir", "surum": kurulum.surum}
                return True
            self._hazir = None
            self._iptal = iptal = threading.Event()
            self._durum = {"asama": "indiriliyor", "surum": kurulum.surum, "alinan": 0, "toplam": kurulum.boyut}
        threading.Thread(target=self._calis, args=(kurulum, iptal), name="sesver-guncelleme-indir",
                         daemon=True).start()
        log.info("Güncelleme indiriliyor: v%s (%d bayt).", kurulum.surum, kurulum.boyut)
        return True

    def _ilerle(self, alinan, toplam):
        with self._kilit:
            if self._durum.get("asama") == "indiriliyor":
                self._durum.update(alinan=alinan, toplam=toplam)
                if alinan >= toplam:
                    self._durum["asama"] = "dogrulaniyor"

    def _calis(self, kurulum, iptal):
        try:
            yol = self._indir(kurulum, self._klasor() / kurulum.ad, iptal, self._ilerle)
        except IndirmeHatasi as exc:
            log.info("Güncelleme indirilemedi (%s).", str(exc)[:160])
            with self._kilit:
                self._durum = {"asama": "iptal" if exc.neden == "iptal" else "hata", "neden": exc.neden,
                               "surum": kurulum.surum}
            return
        except Exception as exc:  # noqa: BLE001 — beklenmeyen hata da kullanıcıya gösterilir
            log.info("Güncelleme indirilemedi (%s: %s).", type(exc).__name__, str(exc)[:160])
            with self._kilit:
                self._durum = {"asama": "hata", "neden": "yanit", "surum": kurulum.surum}
            return
        log.info("Güncelleme indirildi ve SHA-256 doğrulandı: %s.", kurulum.ad)
        with self._kilit:
            self._hazir = (kurulum, Path(yol))
            self._durum = {"asama": "hazir", "surum": kurulum.surum}

    def iptal(self):
        with self._kilit:
            if self._iptal is not None and self._durum["asama"] in ("indiriliyor", "dogrulaniyor"):
                self._iptal.set()
                return True
        return False

    def hazir(self):
        with self._kilit:
            return self._hazir

    def kur(self, baslatici=None, kapatici=None):
        """Doğrulanmış dosyayı yardımcıyla kurar ve SesVer'i kapatır. Hata olursa IndirmeHatasi
        (dosya çalıştırılmaz, SesVer açık kalır)."""
        baslatici = yardimci_baslat if baslatici is None else baslatici
        kapatici = kapat if kapatici is None else kapatici
        with self._kilit:
            hazir = self._hazir
            if hazir is None or self._durum["asama"] != "hazir":
                raise IndirmeHatasi("baslatilamadi", "hazır dosya yok")
            self._durum = {"asama": "kuruluyor", "surum": hazir[0].surum}
        kurulum, yol = hazir
        try:
            # Çalıştırmadan hemen önce bir kez daha (yardımcı da kurmadan önce yeniden doğrular).
            if not yol.is_file() or not hmac.compare_digest(sha256_dosya(yol), kurulum.sha256):
                _sil(yol)
                raise IndirmeHatasi("dogrulama", "kurulumdan önce yeniden doğrulama")
            baslatici(kurulum, yol)
        except Exception as exc:
            neden = exc.neden if isinstance(exc, IndirmeHatasi) else "baslatilamadi"
            log.info("Güncelleme kurulumu başlatılamadı (%s: %s).", type(exc).__name__, str(exc)[:160])
            with self._kilit:
                self._hazir = None if neden == "dogrulama" else self._hazir
                self._durum = {"asama": "hata", "neden": neden, "surum": kurulum.surum}
            raise IndirmeHatasi(neden, str(exc)[:120]) from exc
        log.info("Güncelleme yardımcısı başlatıldı; SesVer kapanıyor (v%s kurulacak).", kurulum.surum)
        kapatici()


# --- Yardımcı süreç ve kapanış ---------------------------------------------------------------
_PENCERE_KAPAT = []


def kapatici_kaydet(islev):
    """desktop.py: pencereyi kapatan işlev (window.destroy). Kayıt yoksa süreç doğrudan biter."""
    _PENCERE_KAPAT[:] = [islev]


def kapat(gecikme=KAPANMA_GECIKMESI_SN):
    """SesVer'i kapatır (pencereyi kapatmakla aynı yol): biraz bekler ki son ileti ekrana ulaşsın."""
    def calis():
        time.sleep(gecikme)
        if _PENCERE_KAPAT:
            try:
                _PENCERE_KAPAT[0]()
                return
            except Exception as exc:  # noqa: BLE001
                log.info("Pencere kapatılamadı (%s); süreç sonlandırılıyor.", exc)
        try:
            import gecici
            gecici.kapat()
        except Exception:  # noqa: BLE001
            pass
        sys.stdout.flush()
        os._exit(0)
    threading.Thread(target=calis, name="sesver-guncelleme-kapanis", daemon=True).start()


def yardimci_komutu(kurulum, dosya, pid=None, dizin=None, calistirici=None):
    k = Path(dosya).parent
    pythonw = _pythonw(calistirici)
    if pythonw is None:
        raise IndirmeHatasi("baslatilamadi", "pythonw.exe yok")
    return [str(pythonw), "-E", "-s", str(k / YARDIMCI),
            "--kurulum", str(dosya), "--sha256", kurulum.sha256, "--hedef", kurulum.surum,
            "--pid", str(os.getpid() if pid is None else pid), "--uygulama", str(dizin or UYGULAMA_DIZINI),
            "--sonuc", str(k / SONUC_DOSYASI)]


def yardimci_baslat(kurulum, dosya, popen=subprocess.Popen, ortam=None, dizin=None, calistirici=None):
    """Yardımcıyı indirme klasörüne kopyalar ve SesVer'den bağımsız (ayrık) süreç olarak başlatır."""
    dizin = Path(dizin or UYGULAMA_DIZINI)
    k = Path(dosya).parent
    shutil.copyfile(dizin / YARDIMCI, k / YARDIMCI)
    _sil(k / SONUC_DOSYASI)  # eski bir sonuç yeni denemenin sonucu sanılmasın
    komut = yardimci_komutu(kurulum, dosya, dizin=dizin, calistirici=calistirici)
    env = {a: d for a, d in (os.environ if ortam is None else ortam).items() if a not in _AKTARILMAYAN}
    ortak = dict(cwd=str(k), env=env, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL)
    if os.name == "nt":
        bayrak = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:  # SesVer bir iş nesnesindeyse (ör. başlatıcı) onunla birlikte sonlanmasın
            return popen(komut, creationflags=bayrak | subprocess.CREATE_BREAKAWAY_FROM_JOB, **ortak)
        except OSError:
            return popen(komut, creationflags=bayrak, **ortak)
    return popen(komut, start_new_session=True, **ortak)


# --- Önceki güncellemenin sonucu (yeniden açılışta bir kez) -----------------------------------
_ONCEKI = {}


def onceki_sonuc(klasor_fn=klasor, platform=None, simdi=time.time, yerel=None):
    """Yardımcının yazdığı sonuc.json'u bir kez okur ve siler; indirilen kurulum dosyalarını da siler.

    Döner: {"durum": tamam|iptal|hata|dogrulama, "kod": int|None, "hedef": "1.4.5"} ya da None.
    Başarılı sayılmak için kurulum kodu 0 (ya da 30: dosyalar kuruldu, paket hazırlığını başlatıcı
    sürdürdü) ve şu anki sürüm hedefle aynı olmalıdır."""
    platform = sys.platform if platform is None else platform
    if "sonuc" in _ONCEKI:
        return None
    _ONCEKI["sonuc"] = None
    if not platform.startswith("win"):
        return None
    k = klasor_fn()
    yol = k / SONUC_DOSYASI
    try:
        veri = json.loads(yol.read_text(encoding="utf-8"))
        zaman = os.path.getmtime(yol)
    except (OSError, ValueError):
        veri, zaman = None, 0
    for eski in list(k.glob("SesVer-Kurulum-*.exe")) + list(k.glob("SesVer-Kurulum-*.exe.part")) + [yol]:
        _sil(eski)
    if not isinstance(veri, dict) or simdi() - zaman > SONUC_EN_ESKI_SN:
        return None
    yerel = surum.__version__ if yerel is None else yerel
    kod = veri.get("kod") if isinstance(veri.get("kod"), int) else None
    hedef = str(veri.get("hedef", ""))
    durum = str(veri.get("durum", "hata"))
    if durum in ("tamam", "ortam"):
        durum = "tamam" if hedef == yerel else "hata"
    elif durum not in ("iptal", "dogrulama"):
        durum = "hata"
    sonuc = {"durum": durum, "kod": kod, "hedef": hedef}
    _ONCEKI["sonuc"] = sonuc
    log.info("Önceki güncellemenin sonucu: %s (kurulum kodu %s, hedef v%s, şimdiki v%s).", durum, kod, hedef, yerel)
    return sonuc
