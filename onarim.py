"""PyTorch açılıyor mu, açılmıyorsa onar (1.4.6).

Neden ayrı bir onarım var? Yarıda kalan bir kurulumdan, dolan diskten ya da virüs tarayıcısının
sildiği bir dosyadan sonra PyTorch'un sürüm kaydı (``torch-*.dist-info``) yerinde kalabilir ama
PyTorch açılmaz. O zaman ``pip install torch==<aynı sürüm>`` "Requirement already satisfied" der
ve hiçbir şeyi düzeltmez. ``--force-reinstall`` da yetmeyebilir: pip yalnız kendi kaydındaki
(RECORD) dosyaları siler; yarım kalmış bir CUDA kurulumunun üstüne CPU sürümü kurulduysa
``torch/lib``'deki artık DLL'ler kalır ve torch Windows'ta o klasördeki BÜTÜN DLL'leri yükler
(torch/__init__.py ``_load_dll_libraries``). Bu yüzden onarım eski torch klasörünü tümüyle
kenara alır, yenisini boş yere kurar.

Onarım sırası (her adım bozulursa SesVer yine açılır; torch yalnız üretimde yüklenir):
  1. yer denetimi (yetmiyorsa hiçbir şey indirilmez, kurulu dosyalara dokunulmaz)
  2. indirme: ``pip download --require-hashes -r kilit/torch-<etiket>.txt`` (SHA-256 kilidi)
  3. eski torch/torchaudio aynı diskteki geçici klasöre taşınır
  4. kurulum: ağa çıkmadan (``--no-index``), indirilen dosyadan, yine ``--require-hashes`` ile
  5. sınama: torch YENİ bir süreçte açılır; açılmazsa "onarıldı" denmez
  Kurulum ya da sınama başarısız olursa eski dosyalar (ve sürüm kaydı) geri konur; ne indirileceği bilinsin.
  Süreç 3-4 arasında öldürülürse bunu bir sonraki açılış yapar (yarimi_geri_al).

Bu modül yalnız standart kütüphaneyi kullanır ve torch'u BU süreçte içe aktarmaz (Windows'ta DLL
kilitlenir; bkz. hizlandirma.py). Arayüz metinleri app.py'dedir. Komut satırı
WINDOWS_BASLAT.bat içindir (iletiler ASCII: konsol kod sayfası).
"""
import atexit
import contextlib
import hashlib
import importlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import threading
import time
from pathlib import Path

import hata_raporu
import hizlandirma as hiz

ROOT = Path(__file__).resolve().parent

# Tanı sonuçları
SAGLAM, BOZUK, VC_EKSIK, BELLEK, BILINMIYOR = "saglam", "bozuk", "vc_eksik", "bellek", "bilinmiyor"
# Onarici.anlik()["durum"] için ek durumlar
DENETLENIYOR, ONARILIYOR, ONARILDI = "denetleniyor", "onariliyor", "onarildi"

CPU = hiz.CPU  # kilit/torch-pypi.txt: Windows'ta yalnız işlemci, macOS'ta MPS'li derleme
# Etiket → (indirme GB, gereken boş disk GB). 2026-12-25'te kilitteki cp311 win_amd64 tekerleklerinin
# zip dizininden ölçüldü (indirme + açılmış): cu126 2,43 + 3,91; cu128 2,57 + 4,08; cu130 1,86 + 2,82;
# CPU 0,12 + 0,44. İndirilen dosya kurulum bitene kadar diskte durur; üstüne ~0,6 GB pay.
BOYUT = {"cu126": (2.5, 7.0), "cu128": (2.6, 7.5), "cu130": (1.9, 5.5), CPU: (0.2, 1.0)}

GECICI_AD = "sesver_onarim"  # sys.prefix altında; site-packages ile aynı disk (taşıma anında olur)
DAMGA_AD = "sesver_torch_saglam.txt"  # son açıldığı görülen torch'un dosya imzası
KILIT_AD = "sesver_onarim.kilit"  # tek onarım (ikinci pencere/başlatıcı süren onarıma dokunmasın)
GPU_ISARET_AD = "sesver_gpu_duzeltme_v2.txt"  # WINDOWS_BASLAT.bat GPU_FIX_MARK ile aynı ad
_PAKETLER = ("torch", "torchaudio", "torchgen", "functorch")
_KAYITLAR = ("torch", "torchaudio")

# Bilgisayardaki başka bir Python'un PYTHONPATH/kullanıcı paketleri sonucu değiştirmesin (kısayol da
# SesVer'i "-E -s" ile açar); -u: ilerleme satırları beklemeden gelsin.
_YALITIM = ("-E", "-s", "-u")

_YOKLAMA = r"""
import json
try:
    import torch
    torch.ones(2).sum().item()
    print(json.dumps({"surum": torch.__version__}))
except BaseException as e:
    print(json.dumps({"hata": f"{type(e).__name__}: {e}"}))
"""


class OnarimHatasi(Exception):
    """kod: kilitli, suruyor, disk, ag, dogrulama, kurulum, acilmiyor, sinanamadi, vc_eksik, kilit_yok."""

    def __init__(self, kod, ayrinti="", gereken=None, bos=None):
        super().__init__(f"{kod}: {ayrinti}" if ayrinti else kod)
        self.kod, self.gereken, self.bos = kod, gereken, bos


# --- Yerler -----------------------------------------------------------------------------


def site_dizini():
    return Path(sysconfig.get_paths()["platlib"])


def _onek():
    return Path(sys.prefix)


def kilit_yolu(etiket):
    return ROOT / "kilit" / ("torch-pypi.txt" if etiket == CPU else f"torch-{etiket}.txt")


@contextlib.contextmanager
def _tek_onarim(onek):
    """Süreçler arası kilit; süreç ölünce işletim sistemi bırakır. Alınamazsa OnarimHatasi("suruyor")."""
    try:
        f = open(Path(onek) / KILIT_AD, "a+b")
    except OSError as exc:
        raise OnarimHatasi("kurulum", f"{type(exc).__name__}: {exc}") from exc
    with f:
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                getattr(msvcrt, "locking")(f.fileno(), getattr(msvcrt, "LK_NBLCK"), 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise OnarimHatasi("suruyor") from exc
        yield


# --- Tanı -------------------------------------------------------------------------------


def yokla(python=None, zaman_asimi=180, calistir=subprocess.run):
    """torch'u YENİ bir süreçte açar. Döner: (sonuç, ayrıntı).

    Yalnız gerçekten görülen bir açılma hatası BOZUK sayılır: zaman aşımı ya da sürecin hiç
    başlatılamaması BILINMIYOR'dur, bellek yetersizliği (ör. WinError 1455: torch DLL'leri
    yüklenirken sayfalama dosyası doldu) BELLEK'tir; ikisinde de onarım önerilmez.
    """
    try:
        r = calistir([python or sys.executable, *_YALITIM, "-c", _YOKLAMA], capture_output=True, text=True,
                     timeout=zaman_asimi, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                     **hiz._no_window())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return BILINMIYOR, type(exc).__name__
    cikti = (r.stdout or "").strip()
    try:
        bilgi = json.loads(cikti.splitlines()[-1])
    except (ValueError, IndexError):
        bilgi = None
    if isinstance(bilgi, dict) and "surum" in bilgi:
        return SAGLAM, str(bilgi["surum"])
    if isinstance(bilgi, dict) and "hata" in bilgi:
        hata = str(bilgi["hata"])
        if hata_raporu.classify_error(hata)[0] == "ram":
            return BELLEK, hata
        # torch bu satırı, Visual C++ çalışma zamanı yoksa kendisi yazar; yeniden kurmak düzeltmez.
        if "Visual C++ Redistributable is not installed" in cikti:
            return VC_EKSIK, hata
        return BOZUK, hata
    if r.returncode != 0:  # içe aktarırken süreç çöktü (ör. yarım DLL)
        return BOZUK, f"exit code {r.returncode}"
    return BILINMIYOR, "no output"


def imza(site=None):
    """Kurulu torch'un ucuz dosya imzası (ad, boyut, zaman); torch klasörü yoksa None.

    Sağlam olduğu bir kez görülen kurulum sonraki açılışlarda yeniden sınanmaz (~50 dosya
    bilgisi, milisaniyeler); bir DLL silinir, değişir ya da eklenirse imza değişir."""
    site = Path(site or site_dizini())
    kok = site / "torch"
    try:
        yollar = [kok / "__init__.py", *kok.glob("_C*"), *(kok / "lib").iterdir()]
        satirlar = []
        for y in yollar:
            st = y.stat()
            satirlar.append(f"{y.relative_to(site).as_posix()}|{st.st_size}|{st.st_mtime_ns}")
    except OSError:
        return None
    satirlar += [d.name for d in site.glob("torch-*.dist-info")]
    return hashlib.sha256("\n".join(sorted(satirlar)).encode("utf-8")).hexdigest()


def _damga_oku(onek):
    try:
        return (Path(onek) / DAMGA_AD).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""


def _damga_yaz(onek, deger):
    try:
        if deger:
            (Path(onek) / DAMGA_AD).write_text(deger + "\n", encoding="ascii")
        else:
            (Path(onek) / DAMGA_AD).unlink(missing_ok=True)
    except OSError:
        pass  # yalnız hız içindir: yazılamazsa sonraki açılışta yeniden sınanır


def denetle(zorla=False, site=None, onek=None, yoklayici=yokla):
    """(sonuç, ayrıntı). Son sağlam imza aynıysa süreç açılmadan SAGLAM."""
    site, onek = Path(site or site_dizini()), Path(onek or _onek())
    if (onek / GECICI_AD).is_dir():
        try:
            with _tek_onarim(onek):
                bekleyen = yarimi_geri_al(site, onek, yoklayici=yoklayici)
                artiklari_temizle(site, onek)
            if bekleyen == "sinanamadi":  # az önce sınandı; aynı açılışta ikinci kez beklenmesin
                return BILINMIYOR, bekleyen
        except OnarimHatasi:
            pass  # başka bir pencerede onarım sürüyor ya da klasör yazılamıyor
    simdi = imza(site)
    if not zorla and simdi and simdi == _damga_oku(onek):
        return SAGLAM, "damga"
    sonuc, ayrinti = yoklayici()
    if sonuc == SAGLAM:
        _damga_yaz(onek, imza(site))  # yoklama .pyc yazmış olabilir; imza bunları saymaz
    elif sonuc in (BOZUK, VC_EKSIK):
        _damga_yaz(onek, None)
    return sonuc, ayrinti


# --- Hangi sürüm onarılacak ----------------------------------------------------------------


def kayitli_surum(site=None, onek=None):
    """torch'un sürüm kaydı ("2.14.1+cu126") ya da None. Yarıda kesilmiş bir onarımın kenara
    aldığı kayıt da okunur. Birden çok kayıt varsa RECORD'u olan en yenisi."""
    site, onek = Path(site or site_dizini()), Path(onek or _onek())
    for yer in (site, onek / GECICI_AD / "eski"):
        adaylar = []
        for d in yer.glob("torch-*.dist-info"):
            try:
                adaylar.append(((d / "RECORD").is_file(), d.stat().st_mtime, d.name))
            except OSError:
                continue
        if adaylar:
            return max(adaylar)[2][len("torch-"):-len(".dist-info")]
    return None


def onarim_etiketi(site=None, onek=None, onerilen=None):
    """Yeniden kurulacak derleme: kurulu olanın kendisi (kilidi varsa).

    Kayıt yoksa ya da o derlemenin kilidi yoksa (ör. eski cu124) karta önerilen, o da yoksa CPU.
    ``onerilen``: çağrılabilir; donanım taraması yavaş olduğu için yalnız gerekince çalışır."""
    surum = kayitli_surum(site, onek)
    if surum:
        yerel = surum.partition("+")[2]
        if yerel in ("", CPU):
            return CPU
        if yerel in BOYUT and kilit_yolu(yerel).is_file():
            return yerel
    etiket = (onerilen or (lambda: hiz.recommended_tag(hiz.detect(), None)))()
    return etiket if etiket in BOYUT and kilit_yolu(etiket).is_file() else CPU


# --- Onarım -------------------------------------------------------------------------------


def dll_kilitli(site=None, modul_ara=None):
    """Windows'ta torch'un DLL'lerinden biri BU süreçte yüklü mü?

    Başarısız bir ``import torch`` sys.modules'ta "torch" bırakmaz ama hataya kadar yüklediği
    DLL'ler (c10.dll …) süreç kapanana dek kilitli kalır; dosyalar o zaman değiştirilemez."""
    if hiz.windows_files_locked():
        return True
    if modul_ara is None:
        if os.name != "nt":
            return False
        import ctypes
        modul_ara = getattr(ctypes, "windll").kernel32.GetModuleHandleW
        modul_ara.argtypes, modul_ara.restype = [ctypes.c_wchar_p], ctypes.c_void_p
    return any(modul_ara(str(d)) for d in (Path(site or site_dizini()) / "torch" / "lib").glob("*.dll"))


def torch_denendi():
    """Bu süreçte torch içe aktarılmaya çalışıldı mı (yarım kalan alt modüller dahil)?"""
    return any(m == "torch" or m.startswith("torch.") for m in list(sys.modules))


_ARTIK = re.compile(r"^~[-~.=%0-9]*([a-z]{3,})(?:-[^/\\]*\.dist-info)?$")


def _sil(yol):
    try:
        if yol.is_dir() and not yol.is_symlink():
            shutil.rmtree(yol, ignore_errors=True)
        else:
            yol.unlink(missing_ok=True)
    except OSError:
        pass


def artiklari_temizle(site=None, onek=None):
    """Yarıda kesilen kurulumların bıraktığı gigabaytlar: pip'in kenara aldığı ``~orch`` klasörleri
    (yalnız torch paketlerininki) ve onarımın kendi geçici klasörü (geri konmayı bekleyen yedek hariç)."""
    site, onek = Path(site or site_dizini()), Path(onek or _onek())
    for yol in site.glob("~*"):
        m = _ARTIK.match(yol.name)
        if m and any(ad != m.group(1) and ad.endswith(m.group(1)) for ad in _PAKETLER):
            _sil(yol)
    gecici = onek / GECICI_AD
    if not _yedek(onek):
        _sil(gecici)
        return
    for yol in gecici.iterdir():
        if yol.name != "eski":
            _sil(yol)


def _tam_kurulu(site, ad):
    # pip RECORD'u en son yazar: kayıt + klasör varsa o paketin kurulumu bitmiştir.
    return (site / ad).is_dir() and any((d / "RECORD").is_file() for d in site.glob(f"{ad}-*.dist-info"))


def _kurulu_derleme(site=None):
    """Tam kurulmuş torch + torchaudio'nun etiketi ("cu126", CPU) ya da None."""
    site = Path(site or site_dizini())
    if not all(_tam_kurulu(site, ad) for ad in _KAYITLAR):
        return None
    return (kayitli_surum(site) or "").partition("+")[2] or CPU


def _yedek(onek):
    """Kenara alınmış eski torch'un parçaları; sürüm kayıtları en sonda (bkz. _geri_koy)."""
    eski = Path(onek) / GECICI_AD / "eski"
    return sorted(eski.iterdir(), key=lambda y: (y.name.endswith(".dist-info"), y.name)) if eski.is_dir() else []


def _geri_koy(site, onek, bekle):
    """Yedeği geri taşır; taşınamayan parça varsa False. İlk engelde durur ve kayıtlar en son gelir:
    yedekte parça kaldıkça kurulum "tam" görünmez (_tam_kurulu), sonraki açılış kaldığı yerden sürdürür."""
    for yol in _yedek(onek):
        _sil(site / yol.name)
        try:
            _tasi(yol, site / yol.name, bekle=bekle)
        except OSError:
            return False
    return True


def _yedegi_at(onek):
    """Yeni sürüm açıldı, eskisi gerekmiyor. Önce adı değişir: yarım silinen kopya yedek sanılmasın."""
    cop = Path(onek) / GECICI_AD / "cop"
    _sil(cop)
    try:
        os.rename(cop.with_name("eski"), cop)
    except OSError:
        return  # sonraki açılış yeniden dener
    _sil(cop)


def yarimi_geri_al(site, onek, bekle=1.0, yoklayici=yokla):
    """Yarıda kalmış ya da geri alınamamış onarımı toparlar. Çağıran ``_tek_onarim`` kilidini tutar.

    Yeni kopya tamsa ve açılıyorsa yedek atılır; yoksa eski torch (sürüm kaydıyla) geri konur. Yedek
    beklemede kaldıysa nedenini döner: "kilitli" (taşınamadı) ya da "sinanamadi" (yeni kopyanın
    açılıp açılmadığı belli olmadı). Bitmişse None."""
    site = Path(site)
    yedek = _yedek(onek)
    if not yedek:
        return None
    if all(_tam_kurulu(site, ad) for ad in _KAYITLAR):
        sonuc = yoklayici()[0]
        if sonuc == SAGLAM:
            _damga_yaz(onek, imza(site))
            _yedegi_at(onek)
            return None
        if sonuc not in (BOZUK, VC_EKSIK):
            return "sinanamadi"
        torch_kaldir(site)
    for ad in _KAYITLAR:
        kayitlar = [y for y in yedek if y.name.startswith(f"{ad}-")]
        for d in site.glob(f"{ad}-*.dist-info") if kayitlar else ():
            _sil(d)  # yarım yeni sürümün kaydı eskisiyle yan yana kalmasın
    return None if _geri_koy(site, onek, bekle) else "kilitli"


def _tasi(kaynak, hedef, deneme=5, bekle=1.0):
    """Klasörü taşır; virüs tarayıcısı dosyayı kısa süre tutabilir, birkaç kez denenir."""
    for i in range(deneme):
        try:
            os.rename(kaynak, hedef)
            return
        except OSError:
            if i + 1 == deneme:
                raise
            time.sleep(bekle)


def _torch_yollari(site):
    return [site / ad for ad in _PAKETLER if (site / ad).exists()] + \
        [d for ad in _KAYITLAR for d in site.glob(f"{ad}-*.dist-info")]


def torch_kaldir(site=None):
    """Açılmayan torch'u iz bırakmadan siler (RECORD'da olmayan artıklar dahil)."""
    for yol in _torch_yollari(Path(site or site_dizini())):
        _sil(yol)


_AG = re.compile(r"HTTPSConnection|HTTPConnection|NewConnectionError|ConnectionError|Max retries|getaddrinfo|"
                 r"ReadTimeout|ConnectTimeout|Connection (?:aborted|reset|refused|broken)|SSLError|ProxyError|"
                 r"IncompleteRead|IncompleteDownload|HTTP error 5\d\d|Name or service not known", re.I)
_OZET = re.compile(r"DO NOT MATCH THE HASHES|Hashes are required", re.I)


def _pip_hatasi(cikti):
    if _OZET.search(cikti):
        return "dogrulama"
    if hata_raporu.classify_error(cikti)[0] == "disk":
        return "disk"
    return "ag" if _AG.search(cikti) else "kurulum"


_surec = None  # çalışan pip; SesVer kapanırken durdurulur (yoksa pencere kapandıktan sonra yazmayı sürdürür)


def durdur():
    """SesVer kapanıyor: süren pip'i durdurur. Yarım kalan, bir sonraki açılışta geri alınır."""
    p = _surec
    if p is not None and p.poll() is None:
        try:
            p.kill()
            p.wait(5)
        except (OSError, subprocess.SubprocessError):
            pass


atexit.register(durdur)


def _pip(args, gecici, satir, python=None):
    """pip'i çalıştırır, her satırı ``satir(metin)`` ile verir. Hata kodu ya da None döner."""
    tmp = gecici / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = hiz.pip_env()
    # pip'in indirirken kullandığı geçici klasör de bizim klasörümüzde: ölçülen diskte kalır,
    # yarıda kesilirse sonraki onarım siler.
    env.update(TMP=str(tmp), TEMP=str(tmp), TMPDIR=str(tmp))
    cmd = [python or sys.executable, *_YALITIM, "-m", "pip", *args, "--require-hashes", "--no-deps", "--only-binary=:all:",
           "--no-cache-dir", "--disable-pip-version-check", "--no-input"]
    global _surec
    son = []
    try:
        proc = _surec = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                         bufsize=1, env=env, **hiz._no_window())
    except OSError as exc:
        raise OnarimHatasi("kurulum", f"{type(exc).__name__}: {exc}") from exc
    with proc:
        for ham in proc.stdout or ():
            if hiz.parse_progress(ham) is None and ham.strip():
                son = (son + [ham.rstrip()])[-40:]
            satir(ham)
    if proc.returncode != 0:
        metin = "\n".join(son)
        raise OnarimHatasi(_pip_hatasi(metin), metin[-3000:])


def _ilerleme_bayragi():
    try:
        surum = importlib.metadata.version("pip")
    except importlib.metadata.PackageNotFoundError:
        return []
    return ["--progress-bar", "raw"] if hiz._vkey(surum) >= (24, 1, 0) else []


def yer_denetle(etiket, site=None, bos_gb=None):
    """Yer yetmiyorsa OnarimHatasi("disk"). Boş alan okunamazsa engellemez."""
    gereken, bos = BOYUT[etiket][1], (bos_gb or hiz.free_gb)(site or site_dizini())
    if bos is not None and bos < gereken:
        raise OnarimHatasi("disk", gereken=gereken, bos=bos)


def onar(etiket, bildir=lambda **k: None, site=None, onek=None, yoklayici=yokla, bos_gb=None, bekle=1.0):
    """PyTorch'u ``etiket`` derlemesiyle baştan kurar ve yeni süreçte sınar. Başarıda sürüm döner.

    ``bildir(asama=..., bayt=..., toplam=...)``: indiriliyor, kuruluyor, sinaniyor.
    Hata: OnarimHatasi; SesVer her durumda açılmaya devam eder."""
    site, onek = Path(site or site_dizini()), Path(onek or _onek())
    kilit = kilit_yolu(etiket)
    if etiket not in BOYUT or not kilit.is_file():
        raise OnarimHatasi("kilit_yok", etiket)
    if dll_kilitli(site):
        raise OnarimHatasi("kilitli")
    with _tek_onarim(onek):
        bekleyen = yarimi_geri_al(site, onek, bekle, yoklayici)
        artiklari_temizle(site, onek)
        if bekleyen:  # yedeğin üstüne yeni onarım başlatılmaz
            raise OnarimHatasi(bekleyen, "eski")
        yer_denetle(etiket, site, bos_gb)
        return _onar(etiket, kilit, bildir, site, onek, yoklayici, bekle)


def _onar(etiket, kilit, bildir, site, onek, yoklayici, bekle):
    gecici = onek / GECICI_AD
    indir, eski = gecici / "indir", gecici / "eski"
    try:
        for d in (indir, eski):
            d.mkdir(parents=True, exist_ok=True)

        def ilerleme(ham):
            got = hiz.parse_progress(ham)
            if got:
                bildir(asama="indiriliyor", bayt=got[0], toplam=got[1])

        bildir(asama="indiriliyor", bayt=0, toplam=0)
        _pip(["download", "-r", str(kilit), "-d", str(indir), *_ilerleme_bayragi()], gecici, ilerleme)

        bildir(asama="kuruluyor")
        try:
            for yol in reversed(_torch_yollari(site)):  # önce sürüm kayıtları (bkz. _geri_koy)
                _tasi(yol, eski / yol.name, bekle=bekle)
        except OSError as exc:  # dosya tutuluyor: taşınanlar geri, taşınmayanlara dokunulmadı
            _geri_koy(site, onek, bekle)
            raise OnarimHatasi("kilitli", f"{type(exc).__name__}: {exc}") from exc
        try:
            _pip(["install", "--no-index", "--find-links", str(indir), "--force-reinstall",
                  "--no-warn-script-location", "-r", str(kilit)], gecici, lambda ham: None)
            bildir(asama="sinaniyor")
            importlib.invalidate_caches()
            sonuc, ayrinti = yoklayici()
            _damga_yaz(onek, imza(site) if sonuc == SAGLAM else None)
            if sonuc in (BOZUK, VC_EKSIK):
                raise OnarimHatasi("vc_eksik" if sonuc == VC_EKSIK else "acilmiyor", ayrinti)
        except OnarimHatasi:
            # Yeni kopya silinir, eskisi (sürüm kaydıyla) geri konur: çalışan bir CPU sürümünün üstüne
            # açılmayan bir ekran kartı sürümü bırakılmaz; bozuksa da ne indirileceği bilinir.
            if _yedek(onek):
                torch_kaldir(site)
                _geri_koy(site, onek, bekle)
            raise
        if sonuc != SAGLAM:  # bellek/zaman aşımı: kurulum tamam ama açıldığı görülmedi
            raise OnarimHatasi("sinanamadi", f"{sonuc}: {ayrinti}")
        _yedegi_at(onek)
        return ayrinti
    finally:
        # Eski torch geri konamadıysa (dosya tutuluyor) yedeği silinmez; sonraki açılış yeniden dener.
        artiklari_temizle(site, onek)


def islemciye_gecildi(onek=None):
    """Kullanıcı işlemci sürümüne geçti: başlatıcı bir sonraki açılışta ekran kartı sürümünü
    kendiliğinden yeniden indirmesin (Ayarlar'dan her zaman etkinleştirilebilir)."""
    try:
        (Path(onek or _onek()) / GPU_ISARET_AD).write_text("cpu\n", encoding="ascii")
    except OSError:
        pass


# --- Uygulama içi durum (arka plan iş parçacığı) -------------------------------------------


class Onarici:
    """Tek denetim/onarım. Arayüz ``anlik()``'ı yoklar: sayfa yenilense ya da kapansa da onarım sürer."""

    def __init__(self, denetleyici=denetle, onarici=onar, etiketci=onarim_etiketi, bos_gb=None,
                 denendi=torch_denendi, kilitli=dll_kilitli, gunluk=None):
        self._denetleyici, self._onarici, self._etiketci = denetleyici, onarici, etiketci
        self._bos_gb, self._denendi, self._kilitli = bos_gb or hiz.free_gb, denendi, kilitli
        self._gunluk = gunluk or (lambda msg: None)
        self._kilit = threading.Lock()
        self._is = None
        self._d = {"durum": BILINMIYOR}

    def anlik(self):
        with self._kilit:
            return dict(self._d)

    def _yaz(self, **yeni):
        with self._kilit:
            self._d = yeni

    def suruyor(self):
        return self.anlik()["durum"] == ONARILIYOR

    def bozuk(self):
        return self.anlik()["durum"] in (BOZUK, VC_EKSIK)

    def _basla(self, hedef, **durum):
        """Durum hemen yazılır (çağıran dönünce görünür); iş zaten sürüyorsa False."""
        with self._kilit:
            if self._is is not None and self._is.is_alive():
                return False
            self._d = durum
            self._is = threading.Thread(target=hedef, name="sesver-onarim", daemon=True)
            self._is.start()
            return True

    def baslat(self):
        """Açılışta, arka planda: arayüz beklemez. Sağlam kurulumda çoğu açılışta süreç bile açılmaz."""
        return self._basla(self._denetim, durum=DENETLENIYOR)

    def bekle(self, zaman_asimi=200):
        """Süren DENETİMİ bekler (onarımı değil): üretim, sonucu bilinmeden torch'u bu sürece yüklemesin."""
        is_ = self._is
        if is_ is not None and self.anlik()["durum"] == DENETLENIYOR:
            is_.join(zaman_asimi)

    def yeniden_denetle(self):
        """``denetle_simdi``'nin beklemeyen hâli (kuyruk işçisi kilit tutarken çağırır)."""
        return self._basla(lambda: self._denetim(zorla=True), durum=DENETLENIYOR)

    def denetle_simdi(self):
        """Üretim torch yüzünden düştü: yeni süreçte sınar, sonucu yazar. Bozuksa True."""
        self.bekle()
        if not self.suruyor():
            self._denetim(zorla=True)
        return self.bozuk()

    def _bozuk_yaz(self, durum=BOZUK, **ek):
        etiket = self._etiketci()
        self._yaz(durum=durum, etiket=etiket, indirme=BOYUT[etiket][0], yeniden_ac=self._kilitli(), **ek)

    def _denetim(self, zorla=False):
        try:
            sonuc, ayrinti = self._denetleyici(zorla=zorla)
            if sonuc in (BOZUK, VC_EKSIK):
                self._gunluk(f"PyTorch açılamıyor ({sonuc}): {ayrinti}")
                self._bozuk_yaz(sonuc)
                return
            self._yaz(durum=sonuc)
        except Exception as exc:  # noqa: BLE001: denetim hatası üretimi engellemesin
            self._gunluk(f"PyTorch denetlenemedi: {type(exc).__name__}: {exc}")
            self._yaz(durum=BILINMIYOR)

    def onar(self, islemci=False):
        """Onarımı arka planda başlatır; yalnız bozukken ve bu süreçte DLL kilidi yokken."""
        d = self.anlik()
        if d["durum"] != BOZUK or d.get("yeniden_ac"):
            return False
        etiket = CPU if islemci else d["etiket"]
        return self._basla(lambda: self._onarim(etiket, d["etiket"]), durum=ONARILIYOR, etiket=etiket,
                           asama="indiriliyor", bayt=0, toplam=0)

    def _onarim(self, etiket, onceki):
        def bildir(**k):
            self._yaz(durum=ONARILIYOR, etiket=etiket, **k)

        self._gunluk(f"Onarım başladı: {kilit_yolu(etiket).name}")
        try:
            surum = self._onarici(etiket, bildir)
        except Exception as exc:  # noqa: BLE001: her hata arayüzde bir iletiye dönüşür
            kod = getattr(exc, "kod", "kurulum")
            self._gunluk(f"Onarım başarısız ({kod}): {exc}")
            if kod == "vc_eksik":
                self._yaz(durum=VC_EKSIK, etiket=onceki)
                return
            try:
                bos = self._bos_gb(site_dizini())
            except OSError:
                bos = None
            # Ekran kartı sürümü olmadıysa ve yer yetiyorsa işlemci sürümü önerilir.
            sun = onceki != CPU and (bos is None or bos >= BOYUT[CPU][1])
            self._yaz(durum=BOZUK, etiket=onceki, indirme=BOYUT[onceki][0], hata=kod,
                      gereken=getattr(exc, "gereken", None), bos=getattr(exc, "bos", None),
                      islemci_sun=sun, yeniden_ac=kod == "kilitli")
            return
        self._gunluk(f"Onarım bitti: PyTorch {surum} yeni süreçte açıldı.")
        islemci = etiket == CPU and onceki != CPU
        if islemci:
            islemciye_gecildi()
        self._yaz(durum=ONARILDI, etiket=etiket, islemci=islemci, yeniden_baslat=self._denendi(),
                  zaman=time.monotonic())


# --- Komut satırı (WINDOWS_BASLAT.bat; CI) ----------------------------------------------------

# 1 = beklenmeyen Python hatası: başlatıcı onu "bilinmiyor" sayar, hiçbir şeyi engellemez.
CIKIS_YER_YOK, CIKIS_BOZUK, CIKIS_ESKISI_DURUYOR = 3, 4, 5


def _yaz(metin):
    print(metin.encode("ascii", "replace").decode("ascii"), flush=True)


def _yer_yok_yaz(etiket, exc):
    _yaz(f"[UYARI] Disk alani yetersiz: {etiket} surumu icin en az {exc.gereken:g} GB gerekir, {exc.bos:.1f} GB bos.")


def _cli_onar(etiketler):
    kod = CIKIS_BOZUK
    for etiket in etiketler:
        _yaz(f"PyTorch kuruluyor: {kilit_yolu(etiket).name} (yaklasik {BOYUT[etiket][0]:g} GB indirme)")
        son = {"satir": ""}

        def bildir(asama="", bayt=0, toplam=0, son=son):
            satir = f"  {asama}" + (f" %{bayt * 10 // toplam * 10}" if toplam else "")
            if satir != son["satir"]:
                son["satir"] = satir
                _yaz(satir)

        try:
            surum = onar(etiket, bildir)
        except OnarimHatasi as exc:
            if exc.kod == "disk" and exc.gereken:
                _yer_yok_yaz(etiket, exc)
            else:
                _yaz(f"[UYARI] PyTorch kurulamadi: {exc}")
            if denetle()[0] in (SAGLAM, BELLEK, BILINMIYOR):  # önceki kurulum geri kondu ve açılıyor
                _yaz("Onceki PyTorch yerinde.")
                return CIKIS_YER_YOK if exc.gereken else CIKIS_ESKISI_DURUYOR
            continue
        if etiket == CPU and etiketler[0] != CPU:
            islemciye_gecildi()
        _yaz(f"PyTorch acildi: {surum}")
        return 0
    return kod


def _cli(argv=None):
    """Çıkış kodları: 0 torch açılıyor (ya da bilinmiyor), 3 yer yok, indirme başlamadı (önceki kurulum yerinde),
    4 torch açılmıyor, 5 kurulamadı ama önceki kurulum yerinde.

    --dogrula: 0/4. --onar: açılmıyorsa onarır, ekran kartı sürümü olmazsa işlemci sürümü; 0/4.
    --onar <etiket>: o derlemeyi kurar; 0/3/4/5. --disk-yeter <etiket>: 0 (yer var ya da zaten kurulu)/3. --temizle: yarım
    kalmış torch dosyalarını (pip kaydında olmayanlar dahil) siler; 0."""
    argv = sys.argv[1:] if argv is None else argv
    komut, ek = (argv + ["", ""])[:2]
    if komut == "--dogrula":
        sonuc, ayrinti = denetle()
        _yaz(f"PyTorch: {sonuc} ({ayrinti})")
        return CIKIS_BOZUK if sonuc in (BOZUK, VC_EKSIK) else 0
    if komut == "--onar" and (not ek or ek in BOYUT):
        if not ek:
            sonuc, ayrinti = denetle()
            if sonuc == VC_EKSIK:  # yeniden indirmek düzeltmez
                _yaz("[UYARI] Microsoft Visual C++ Redistributable eksik: https://aka.ms/vs/17/release/vc_redist.x64.exe")
                return CIKIS_BOZUK
            if sonuc != BOZUK:
                _yaz("PyTorch aciliyor; onarim gerekmez.")
                return 0
        etiket = ek or onarim_etiketi()
        return _cli_onar([etiket] if etiket == CPU else [etiket, CPU])
    if komut == "--disk-yeter" and ek in BOYUT:
        # Bu derleme zaten kuruluysa indirilecek bir şey yok: yarıda kalan kurulum sürerken çalışan
        # ekran kartı sürümü "yer yok" diye işlemci sürümüyle değiştirilmesin.
        if _kurulu_derleme() == ek:
            return 0
        try:
            yer_denetle(ek)
        except OnarimHatasi as exc:
            _yer_yok_yaz(ek, exc)
            return CIKIS_YER_YOK
        return 0
    if komut == "--temizle":
        torch_kaldir()
        artiklari_temizle()
        return 0
    print("Kullanim: onarim.py --dogrula | --onar [etiket] | --disk-yeter <etiket> | --temizle", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_cli())
