"""Açılışta "yeni sürüm var" kontrolü. Kendiliğinden indirme ya da kurma YOK.

Aşama 1 (bildirim) bu dosyadadır. Aşama 2 (1.4.5, yalnız Windows kurulum programıyla kurulmuş
SesVer): kullanıcı "Şimdi güncelle"ye basınca kurulum dosyası indirilir, SHA-256 ile doğrulanır ve
kurulur; indirme/kurma guncelleme_kur.py ve guncelleme_yardimci.py'dedir. Bu dosya o akış için
yalnız GitHub yanıtından kurulum dosyasının bilgisini (``Kurulum``) süzer ve arayüz metinlerini üretir.

Akış: başlatıcı (desktop.py / app.py) açılışta `baslat()` çağırır; GitHub'ın
"latest release" uç noktası arka plan thread'inde tek bir GET ile sorgulanır.
Arayüz yüklenince `sonuc()` en fazla toplam süre sınırına (ZAMAN_ASIMI_SN,
başlangıçtan itibaren) kadar bekler; yeni sürüm yoksa ya da herhangi bir hata
olursa None döner ve arayüzde hiçbir şey gösterilmez.

Gizlilik: istek yalnız GET'tir; gövdesi yoktur. Başlıklarda yalnız User-Agent
(SesVer/<sürüm>) ve Accept vardır. Kullanıcının sesleri, metinleri ve dosya
yolları hiçbir şekilde gönderilmez.

Kapatmak için: Ayarlar → "Açılışta güncellemeleri denetle" (ayarlar.json:
"guncelleme_kontrolu": false), Windows kurulum sihirbazındaki aynı kutu (sessiz kurulumda
/GUNCELLEMEDENETIMI=0; windows/SesVer.iss ayarlar.json'a yazar) ya da SESVER_GUNCELLEME_KONTROLU=0 (ayrıca
false/hayir/no/off; ortam değişkeni ayardan önce gelir).
Yalnız standart kütüphane kullanır.
"""
import html
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Optional

import i18n
import surum
from i18n import t

log = logging.getLogger("sesver")

REPO = "hamarat52/sesver"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{REPO}/releases/latest"
_GUVENLI_SAYFA_ONEKI = f"https://github.com/{REPO}/releases/"
# Bağlantı için önek yetmez: ".../releases/../../../evil/x" önekten geçer ama tarayıcı onu başka bir
# GitHub sayfasına çözer (siberguvenlik 1.4.1 N1). Yalnız bu iki biçim, harfi harfine ve tam eşleşmeyle
# kabul edilir; nokta bölümü, %-kodlama, "//", "@", port, sorgu, parça, boşluk ve büyük harf kalmaz.
_GUVENLI_SAYFA_RE = re.compile(re.escape(_GUVENLI_SAYFA_ONEKI) + r"(?:latest|tag/v?\d{1,4}\.\d{1,4}\.\d{1,4})")
ORTAM_DEGISKENI = "SESVER_GUNCELLEME_KONTROLU"
AYAR_ANAHTARI = "guncelleme_kontrolu"  # ayarlar.json; yoksa açık
ZAMAN_ASIMI_SN = 3.0  # ağ isteği + bekleme için TOPLAM üst sınır
_KAPALI = {"0", "false", "hayir", "hayır", "no", "off"}
_SURUM_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)$")


# --- Aşama 2: kurulum dosyası bilgisi (yalnız aynı yanıttan; ek istek yok) -----------------
# Windows kurulum dosyası yalnız bu reponun o sürüm release'inden gelir. Adres GitHub'ın verdiği
# yanıttan alınmaz, sürümden kurulur ve yanıttaki browser_download_url harfi harfine bununla aynı
# olmalıdır; değilse kurulum bilgisi yok sayılır (düğme çıkmaz, bugünkü bağlantı kalır).
GITHUB = "https://github.com"
KURULUM_EN_BUYUK = 200 * 1024 * 1024   # bugün ~5,9 MB; sınır bozuk/yanıltıcı yanıta karşı
KURULUM_EN_KUCUK = 64 * 1024
_ETIKET_RE = re.compile(r"v(\d{1,4})\.(\d{1,4})\.(\d{1,4})")
_OZET_RE = re.compile(r"[0-9a-f]{64}")
# CI ve yerel deneme için GitHub yerine bu makinedeki sahte sunucu (tools/guncelleme_deneme_sunucusu.py).
# Yalnız http://127.0.0.1:<port> biçimi kabul edilir; başka her değer yok sayılır (bkz. README Privacy policy).
DENEME_DEGISKENI = "SESVER_GUNCELLEME_DENEME_SUNUCUSU"
_DENEME_RE = re.compile(r"http://" + re.escape("127.0.0.1") + r":\d{2,5}")


def deneme_sunucusu(ortam=None):
    """Geçerli bir yerel deneme sunucusu verilmişse adresi ("http://127.0.0.1:8765"), yoksa ""."""
    deger = (os.environ if ortam is None else ortam).get(DENEME_DEGISKENI, "").strip()
    return deger if _DENEME_RE.fullmatch(deger) else ""


def api_adresi(ortam=None):
    """GitHub latest release API adresi (deneme sunucusu verilmişse onun aynı yolu)."""
    deneme = deneme_sunucusu(ortam)
    return f"{deneme}/repos/{REPO}/releases/latest" if deneme else API_URL


def kurulum_adresi(surum_, ortam=None):
    """Bir sürümün Windows kurulum dosyasının TEK kabul edilen adresi."""
    kok = deneme_sunucusu(ortam) or GITHUB
    return f"{kok}/{REPO}/releases/download/v{surum_}/SesVer-Kurulum-{surum_}.exe"


@dataclass(frozen=True)
class Kurulum:
    surum: str      # "1.4.5"
    ad: str         # "SesVer-Kurulum-1.4.5.exe"
    adres: str      # kurulum_adresi(surum)
    boyut: int      # bayt (GitHub asset size)
    sha256: str     # 64 küçük onaltılık karakter (asset digest; yoksa release notundaki SHA256 bloğu)


def _digest_ozeti(digest):
    if isinstance(digest, str) and digest.startswith("sha256:"):
        ozet = digest[len("sha256:"):].strip().lower()
        if _OZET_RE.fullmatch(ozet):
            return ozet
    return ""


def _not_ozeti(govde, ad):
    """Release notundaki "<64 hex>  <dosya adı>" satırı (CI'ın yazdığı SHA256 bloğu)."""
    if not isinstance(govde, str):
        return ""
    m = re.search(rf"^\s*([0-9a-fA-F]{{64}})\s+\*?{re.escape(ad)}\s*$", govde, re.M)
    return m.group(1).lower() if m else ""


def kurulum_bilgisi(veri, surum_, ortam=None):
    """GitHub yanıtından ``surum_`` sürümünün Windows kurulum dosyası (Kurulum) ya da None.

    Kurallar (biri tutmazsa None): etiket tam ``v<surum_>``; asset adı tam ``SesVer-Kurulum-<surum_>.exe``;
    browser_download_url tam ``kurulum_adresi(surum_)``; durum ``uploaded``; boyut makul; SHA-256 özeti var
    (asset ``digest`` alanı, yoksa release notundaki SHA256 satırı) ve iki kaynak varsa birbirini tutar.
    """
    if not isinstance(veri, dict) or veri.get("tag_name") != f"v{surum_}" or not _ETIKET_RE.fullmatch(f"v{surum_}"):
        return None
    ad = f"SesVer-Kurulum-{surum_}.exe"
    asset = next((a for a in (veri.get("assets") or []) if isinstance(a, dict) and a.get("name") == ad), None)
    if asset is None:
        return None
    adres = kurulum_adresi(surum_, ortam)
    if asset.get("browser_download_url") != adres or asset.get("state", "uploaded") != "uploaded":
        return None
    boyut = asset.get("size")
    if isinstance(boyut, bool) or not isinstance(boyut, int) or not KURULUM_EN_KUCUK <= boyut <= KURULUM_EN_BUYUK:
        return None
    ozet, notta = _digest_ozeti(asset.get("digest")), _not_ozeti(veri.get("body"), ad)
    if ozet and notta and ozet != notta:
        return None  # iki kaynak çelişiyor: hiçbirine güvenilmez
    ozet = ozet or notta
    if not ozet:
        return None
    return Kurulum(surum_, ad, adres, boyut, ozet)


@dataclass(frozen=True)
class YeniSurum:
    surum: str      # "1.2.3" (v öneki temizlenmiş)
    sayfa: str      # release sayfası (guvenli_sayfa(): yalnız bu reponun releases/latest ya da releases/tag/vX.Y.Z adresi)
    kurulum: Optional[Kurulum] = None  # Windows kurulum dosyası (kurulum_bilgisi); yoksa None


def surum_parcala(metin):
    """'v1.10.0' / '1.10.0' -> (1, 10, 0). Biçim tutmazsa None."""
    if not isinstance(metin, str):
        return None
    m = _SURUM_RE.match(metin.strip())
    return tuple(int(p) for p in m.groups()) if m else None


def daha_yeni_mi(uzak, yerel):
    """Sayısal karşılaştırma (1.10.0 > 1.9.0). Ayrıştırılamayan sürüm -> False."""
    u, y = surum_parcala(uzak), surum_parcala(yerel)
    return bool(u and y and u > y)


def guvenli_sayfa(adres):
    """GitHub yanıtındaki release adresi yalnız bu reponun gerçek bir release yoluysa (``releases/latest``
    ya da ``releases/tag/v1.2.3``) olduğu gibi döner; başka her şey yerine sabit ``RELEASES_URL``.
    Açılış bildirimi, elle denetim ve HTML'e yazım hepsi buradan geçer."""
    if isinstance(adres, str) and _GUVENLI_SAYFA_RE.fullmatch(adres):
        return adres
    return RELEASES_URL


def ayar_acik_mi():
    """Ayarlar'daki "Açılışta güncellemeleri denetle" (varsayılan: açık)."""
    return i18n.get_setting(AYAR_ANAHTARI, True) is not False


def ayar_degistir(acik):
    """Ayarı ayarlar.json'a yazar; bir sonraki açılıştan itibaren geçerlidir."""
    acik = bool(acik)
    i18n.set_setting(AYAR_ANAHTARI, acik)
    log.info("Güncelleme kontrolü ayarı: %s.", "açık" if acik else "kapalı")
    return acik


def kontrol_acik_mi(ortam=None, ayar=None):
    """Ortam değişkeni kapalıysa hayır; değilse Ayarlar'daki seçim (ayar=None → ayarlar.json)."""
    deger = (os.environ if ortam is None else ortam).get(ORTAM_DEGISKENI, "")
    if deger.strip().lower() in _KAPALI:
        return False
    return ayar_acik_mi() if ayar is None else bool(ayar)


def _istek_yap(url, zaman_asimi):
    istek = urllib.request.Request(url, method="GET", headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"SesVer/{surum.__version__}",
    })
    with urllib.request.urlopen(istek, timeout=zaman_asimi) as yanit:  # noqa: S310 — sabit https adresi
        return json.loads(yanit.read(256 * 1024).decode("utf-8"))


class _Yanit(Exception):
    """Yanıt geldi ama kullanılamadı (beklenmeyen biçim, taslak/ön sürüm, tanınmayan etiket)."""


def _son_surum(istek, zaman_asimi):
    """GitHub'daki son kararlı sürüm: (uzak_surum, guvenli_sayfa, Kurulum|None). Kullanılamazsa _Yanit."""
    veri = istek(api_adresi(), zaman_asimi)
    if not isinstance(veri, dict):
        raise _Yanit("beklenmeyen yanıt")
    if veri.get("draft") or veri.get("prerelease"):
        raise _Yanit("son release taslak/ön sürüm")
    etiket = veri.get("tag_name")
    parcalar = surum_parcala(etiket)
    if parcalar is None:
        raise _Yanit(f"tanınmayan sürüm etiketi {etiket!r}")
    # Bağlantı yalnız bu reponun gerçek bir release yolu olabilir; başka her adres yerine sabit adres.
    sayfa = guvenli_sayfa(veri.get("html_url"))
    uzak = ".".join(str(p) for p in parcalar)
    return uzak, sayfa, kurulum_bilgisi(veri, uzak)


def kontrol_et(yerel=None, zaman_asimi=ZAMAN_ASIMI_SN, istek=_istek_yap, kayit=None):
    """Yeni sürüm varsa YeniSurum, yoksa/hata olursa None. Asla istisna fırlatmaz.

    Her çağrı log'a en fazla bir satır yazar (kayit, varsayılan log.info).
    """
    yerel = surum.__version__ if yerel is None else yerel
    kayit = log.info if kayit is None else kayit
    try:
        veri = istek(api_adresi(), zaman_asimi)
        if not isinstance(veri, dict):
            kayit("Güncelleme kontrolü: beklenmeyen yanıt, atlandı.")
            return None
        if veri.get("draft") or veri.get("prerelease"):
            kayit("Güncelleme kontrolü: son release taslak/ön sürüm, yok sayıldı.")
            return None
        etiket = veri.get("tag_name")
        parcalar = surum_parcala(etiket)
        if parcalar is None:
            kayit("Güncelleme kontrolü: tanınmayan sürüm etiketi %r, atlandı.", etiket)
            return None
        uzak = ".".join(str(p) for p in parcalar)
        if not daha_yeni_mi(uzak, yerel):
            kayit("Güncelleme kontrolü: güncel (yerel %s, son %s).", yerel, uzak)
            return None
        sayfa = guvenli_sayfa(veri.get("html_url"))
        kayit("Güncelleme kontrolü: yeni sürüm var v%s (yerel %s).", uzak, yerel)
        return YeniSurum(uzak, sayfa, kurulum_bilgisi(veri, uzak))
    except Exception as exc:  # noqa: BLE001 — internet yok/rate limit/bozuk yanıt: sessiz kal
        kayit("Güncelleme kontrolü yapılamadı (%s: %s); bildirim gösterilmeyecek.",
                 type(exc).__name__, str(exc)[:120])
        return None


# --- Elle denetim: Ayarlar → "Güncellemeleri şimdi denetle" ------------------------------
# Kullanıcı bastığı için "Açılışta güncellemeleri denetle" kapalıyken (ve ortam değişkeni
# kapalıyken) de çalışır. Aynı istek: tek GET, gövdesiz, yalnız User-Agent/Accept.
ELLE_ZAMAN_ASIMI_SN = 10.0


@dataclass(frozen=True)
class Denetim:
    durum: str          # "guncel" | "yeni" | "hata"
    yerel: str
    uzak: str = ""      # GitHub'daki son sürüm (guncel/yeni)
    sayfa: str = ""     # yalnız guvenli_sayfa() süzgecinden geçmiş adres (yeni)
    neden: str = ""     # hata: "internet" | "zaman_asimi" | "sinir" | "yanit"
    kurulum: Optional[Kurulum] = None  # yeni: Windows kurulum dosyası (kurulum_bilgisi), yoksa None


def _hata_nedeni(exc):
    import socket
    import urllib.error
    if isinstance(exc, _Yanit):
        return "yanit"
    if isinstance(exc, urllib.error.HTTPError):
        return "sinir" if exc.code in (403, 429) else "yanit"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "zaman_asimi"
    if isinstance(exc, urllib.error.URLError):
        return "zaman_asimi" if isinstance(exc.reason, (TimeoutError, socket.timeout)) else "internet"
    if isinstance(exc, OSError):
        return "internet"
    return "yanit"


class _ElleDenetleyici:
    """Aynı anda yalnız bir istek: süren bir denetim varken gelen çağrı yeni istek atmaz,
    sürenin sonucunu bekleyip onu döndürür (art arda basma, iki sekme)."""

    def __init__(self):
        self._kilit = threading.Lock()
        self._suren = None  # (Event, [sonuc])

    def __call__(self, yerel=None, zaman_asimi=ELLE_ZAMAN_ASIMI_SN, istek=_istek_yap):
        with self._kilit:
            suren = self._suren
            if suren is None:
                suren = self._suren = (threading.Event(), [None])
                sahibi = True
            else:
                sahibi = False
        olay, kutu = suren
        if not sahibi:
            olay.wait(zaman_asimi + 1.0)
            return kutu[0] or Denetim("hata", surum.__version__ if yerel is None else yerel, neden="zaman_asimi")
        try:
            kutu[0] = self._denetle(yerel, zaman_asimi, istek)
            return kutu[0]
        finally:
            with self._kilit:
                self._suren = None
            olay.set()

    @staticmethod
    def _denetle(yerel, zaman_asimi, istek):
        yerel = surum.__version__ if yerel is None else yerel
        try:
            uzak, sayfa, kurulum = _son_surum(istek, zaman_asimi)
        except Exception as exc:  # noqa: BLE001 — her hata kullanıcıya kısa nedenle gösterilir
            neden = _hata_nedeni(exc)
            log.info("Elle güncelleme denetimi yapılamadı (%s: %s).", type(exc).__name__, str(exc)[:120])
            return Denetim("hata", yerel, neden=neden)
        if daha_yeni_mi(uzak, yerel):
            log.info("Elle güncelleme denetimi: yeni sürüm var v%s (yerel %s).", uzak, yerel)
            return Denetim("yeni", yerel, uzak, sayfa, kurulum=kurulum)
        log.info("Elle güncelleme denetimi: güncel (yerel %s, son %s).", yerel, uzak)
        return Denetim("guncel", yerel, uzak)


elle_denetle = _ElleDenetleyici()

def _neden_metni(neden, lang=None):
    # Her metin t("...") ile sabit yazılır: tools/i18n_anahtarlar.py yalnız literal çağrıları toplar.
    if neden == "internet":
        return t("İnternete bağlanılamadı.", lang)
    if neden == "zaman_asimi":
        return t("GitHub zamanında yanıt vermedi.", lang)
    if neden == "sinir":
        return t("GitHub istek sınırına ulaşıldı; biraz sonra yeniden deneyin.", lang)
    return t("GitHub'dan beklenmeyen bir yanıt geldi.", lang)


def denetim_html(sonuc, platform=None, lang=None, guncellenebilir=False):
    """Elle denetimin sonucu (``lang`` dilinde). Yeni sürümde açılıştaki bildirimin aynısı."""
    if sonuc.durum == "yeni":
        return bildirim_html(YeniSurum(sonuc.uzak, sonuc.sayfa, sonuc.kurulum), platform=platform, lang=lang,
                             guncellenebilir=guncellenebilir)
    if sonuc.durum == "guncel":
        metin = t("SesVer güncel: v{surum} (GitHub'daki son sürüm: v{uzak}).", lang, surum=sonuc.yerel,
                  uzak=sonuc.uzak)
        return f'<div class="sv-update sv-update-ok" role="status"><b>{html.escape(metin)}</b></div>'
    neden = _neden_metni(sonuc.neden, lang)
    baslik = t("Güncelleme denetlenemedi.", lang)
    return (f'<div class="sv-update sv-update-err" role="status"><b>{html.escape(baslik)}</b> '
            f'<span class="sv-update-note">{html.escape(neden)}</span></div>')


def _release_baglantisi(sayfa, lang):
    sayfa = html.escape(guvenli_sayfa(sayfa), quote=True)
    return (f'<a href="{sayfa}" target="_blank" rel="noopener noreferrer">'
            f'{html.escape(t("Release sayfası", lang))}</a>')


def _windows_talimati(lang):
    return t("Güncellemek için release sayfasındaki yeni kurulum programını "
             "(SesVer-Kurulum-Windows.exe) indirip çalıştırın; ayarlarınız ve sesleriniz korunur.", lang)


def bildirim_html(bilgi, platform=None, lang=None, guncellenebilir=False, dugme=False):
    """Arayüzde gösterilecek küçük bildirim (``lang`` dilinde). bilgi None ise boş metin.

    ``guncellenebilir`` (yalnız Windows kurulum programıyla kurulmuş SesVer ve yanıtta doğrulanabilir bir
    kurulum dosyası varsa, bkz. guncelleme_kur.guncellenebilir): talimat "Şimdi güncelle" akışını anlatır;
    ``dugme`` ise şeride Ayarlar'daki "Şimdi güncelle" düğmesini açan bir düğme de konur (açılış şeridi).
    Release sayfası bağlantısı her durumda kalır."""
    if bilgi is None:
        return ""
    platform = sys.platform if platform is None else platform
    guncellenebilir = bool(guncellenebilir and platform.startswith("win") and bilgi.kurulum is not None)
    if guncellenebilir:
        talimat = t("SesVer yeni sürümü indirip doğrular, kurar ve yeniden açılır; "
                    "ayarlarınız ve sesleriniz korunur.", lang)
    elif platform.startswith("win"):
        talimat = _windows_talimati(lang)
    else:
        talimat = t("Mac'te şimdilik yeni sürümü release sayfasından indirin; "
                    "ayrıntı README'deki “Güncelleme” bölümünde.", lang)
    # Savunma derinliği: YeniSurum başka yoldan kurulmuş olsa da HTML'e yalnız güvenli adres yazılır.
    baslik = html.escape(t("Yeni sürüm var: v{surum}", lang, surum=bilgi.surum))
    git = ""
    if guncellenebilir and dugme:
        git = (f'<button type="button" class="sv-update-go-link" data-sv-guncelle="1">'
               f'{html.escape(t("Şimdi güncelle", lang))}</button>')
    return (
        f'<div class="sv-update" role="status"><b>{baslik}</b> {git}'
        f'{_release_baglantisi(bilgi.sayfa, lang)}'
        f'<span class="sv-update-note">{html.escape(talimat)}</span></div>'
    )


# --- Aşama 2 arayüz metinleri: indirme ilerlemesi, hata, kuyruk uyarısı, önceki sonuç ----------
_ONDALIK_VIRGUL = {"tr", "de", "es", "fr", "pt", "ru"}


def _mb(bayt, lang):
    metin = f"{bayt / (1024 * 1024):.1f}"
    return metin.replace(".", ",") if (lang or i18n.get_lang()) in _ONDALIK_VIRGUL else metin


def ilerleme_html(durum, lang=None):
    """guncelleme_kur.Guncelleyici.anlik() görüntüsünden ilerleme şeridi (indiriliyor/dogrulaniyor/kuruluyor)."""
    asama = durum.get("asama")
    surum_ = durum.get("surum", "")
    if asama == "denetleniyor":
        return (f'<div class="sv-update sv-update-prog" role="status" aria-live="polite" data-sv-durum="denetleniyor">'
                f'<b>{html.escape(t("Denetleniyor…", lang))}</b></div>')
    if asama == "kuruluyor":
        baslik = t("Kurulum başlıyor. SesVer birazdan kapanıp v{surum} ile yeniden açılacak.", lang, surum=surum_)
        return (f'<div class="sv-update sv-update-prog" role="status" aria-live="polite" data-sv-durum="kuruluyor">'
                f'<b>{html.escape(baslik)}</b></div>')
    alinan, toplam = int(durum.get("alinan") or 0), int(durum.get("toplam") or 0)
    yuzde = min(100, int(alinan * 100 / toplam)) if toplam else 0
    if asama == "dogrulaniyor":
        baslik, yuzde = t("Dosya doğrulanıyor (SHA-256)…", lang), 100
    else:
        baslik = t("v{surum} indiriliyor…", lang, surum=surum_)
    sayi = t("{alinan} / {toplam} MB", lang, alinan=_mb(alinan, lang), toplam=_mb(toplam, lang))
    oran = t("%{yuzde}", lang, yuzde=yuzde)
    not_ = t("İndirme bitince dosya doğrulanır; sonra SesVer kapanır ve kurulum başlar.", lang)
    return (f'<div class="sv-update sv-update-prog" role="status" aria-live="polite" data-sv-durum="{asama}">'
            f'<b>{html.escape(baslik)}</b> <span class="sv-update-num">{html.escape(sayi)} · {html.escape(oran)}</span>'
            f'<span class="sv-update-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" '
            f'aria-valuenow="{yuzde}"><i style="width:{yuzde}%"></i></span>'
            f'<span class="sv-update-note">{html.escape(not_)}</span></div>')


def _kurulum_neden_metni(neden, lang=None):
    # Her metin t("...") ile sabit yazılır (tools/i18n_anahtarlar.py yalnız literal çağrıları toplar).
    if neden == "dogrulama":
        return t("İndirilen dosya doğrulanamadı: SHA-256 özeti GitHub'daki değerle tutmuyor. "
                 "Dosya çalıştırılmadı ve silindi.", lang)
    if neden == "eksik":
        return t("Dosya eksik ya da beklenenden farklı indi; çalıştırılmadı.", lang)
    if neden == "adres":
        return t("Kurulum dosyası beklenmeyen bir adresten geldi; çalıştırılmadı.", lang)
    if neden == "disk":
        return t("İndirilen dosya diske yazılamadı; boş alanı kontrol edin.", lang)
    if neden == "kurulum_yok":
        return t("Bu sürümün doğrulanabilir kurulum dosyası bulunamadı.", lang)
    if neden == "baslatilamadi":
        return t("Kurulum başlatılamadı.", lang)
    if neden == "mesgul":
        return t("Ekran kartı hızlandırma kurulumu sürerken güncellenemez; bitince yeniden deneyin.", lang)
    return _neden_metni(neden, lang)


def kurulum_hata_html(neden, sayfa=None, lang=None):
    """Güncelleme yapılamadı: kısa neden + bugünkü yol (Release sayfası ve Windows talimatı)."""
    baslik = t("Güncelleme yapılamadı.", lang)
    return (f'<div class="sv-update sv-update-err" role="alert" data-sv-durum="hata" data-sv-neden="{html.escape(neden)}">'
            f'<b>{html.escape(baslik)}</b> <span>{html.escape(_kurulum_neden_metni(neden, lang))}</span> '
            f'{_release_baglantisi(sayfa or RELEASES_URL, lang)}'
            f'<span class="sv-update-note">{html.escape(_windows_talimati(lang))}</span></div>')


def kapanma_uyarisi(kuyruktaki, elle, lang=None):
    """Kuyrukta iş ya da süren bir elle üretim varken "Şimdi güncelle": açılır pencere metni (Markdown)."""
    satirlar = [f'**{t("SesVer kapanıp güncellensin mi?", lang)}**']
    if kuyruktaki:
        satirlar.append(t("Kuyrukta {n} üretim var. SesVer kapanınca süren parça yarıda kalır; işler silinmez, "
                          "yeniden açılınca **Kaldığı yerden devam et** ile sürer.", lang, n=kuyruktaki))
    if elle:
        satirlar.append(t("Şu anda bir ses üretiliyor; SesVer kapanınca bu üretim yarıda kalır.", lang))
    return "\n\n".join(satirlar)


def onceki_sonuc_html(sonuc, lang=None):
    """Bir önceki güncellemenin sonucu (guncelleme_kur.onceki_sonuc): başarıda "" (köşe bildirimi yeter),
    başarısızlıkta Release sayfası bağlantılı şerit."""
    if not sonuc or sonuc.get("durum") == "tamam":
        return ""
    durum = sonuc.get("durum")
    if durum == "iptal":
        metin = t("Güncelleme iptal edildi; SesVer önceki sürümle (v{surum}) açıldı.", lang,
                  surum=surum.__version__)
    elif durum == "dogrulama":
        metin = t("Kurulum dosyası doğrulanamadı ve çalıştırılmadı; SesVer önceki sürümle (v{surum}) açıldı.", lang,
                  surum=surum.__version__)
    else:
        metin = t("Güncelleme kurulamadı (kurulum programı kodu {kod}); SesVer önceki sürümle (v{surum}) açıldı.",
                  lang, kod=sonuc.get("kod", "?"), surum=surum.__version__)
    return (f'<div class="sv-update sv-update-err" role="alert" data-sv-durum="onceki-{html.escape(str(durum))}">'
            f'<b>{html.escape(metin)}</b> {_release_baglantisi(RELEASES_URL, lang)}'
            f'<span class="sv-update-note">{html.escape(_windows_talimati(lang))}</span></div>')


def onceki_sonuc_iletisi(sonuc, lang=None):
    """Başarılı güncellemeden sonraki ilk açılışta köşe bildirimi; yoksa ""."""
    if sonuc and sonuc.get("durum") == "tamam":
        return t("SesVer v{surum} sürümüne güncellendi.", lang, surum=surum.__version__)
    return ""


class ArkaPlanKontrol:
    """Kontrolü bir kez, arka planda başlatır; sonucu toplam süre sınırıyla verir."""

    def __init__(self, kontrol=kontrol_et, zaman_asimi=ZAMAN_ASIMI_SN):
        self._kontrol = kontrol
        self._zaman_asimi = zaman_asimi
        self._bitti = threading.Event()
        self._sonuc = None
        self._baslangic = None
        self._kilit = threading.Lock()
        self._gec_kaldi_yazildi = False

    def baslat(self, ortam=None, ayar=None):
        """Thread'i başlatır (idempotent). Kapalıysa (ortam değişkeni ya da Ayarlar) hiçbir
        istek yapılmaz. ayar=None → ayarlar.json'daki seçim."""
        with self._kilit:
            if self._baslangic is not None:
                return
            self._baslangic = time.monotonic()
            if not kontrol_acik_mi(ortam, ayar):
                log.info("Güncelleme kontrolü kapalı (Ayarlar ya da %s=0).", ORTAM_DEGISKENI)
                self._bitti.set()
                return
            threading.Thread(target=self._calis, name="sesver-guncelleme", daemon=True).start()

    def _calis(self):
        try:
            self._sonuc = self._kontrol(zaman_asimi=self._zaman_asimi, kayit=self._kaydet)
        finally:
            self._bitti.set()

    def _kaydet(self, *args):
        # Bekleyen taraf "bitmedi" satırını zaten yazdıysa geç gelen sonuç
        # ikinci bir satır eklemez (log'a tek satır).
        with self._kilit:
            if self._gec_kaldi_yazildi:
                return
        log.info(*args)

    def sonuc(self):
        """Başlatılmadıysa hemen None. Aksi hâlde başlangıçtan en geç ZAMAN_ASIMI_SN sonra döner."""
        if self._baslangic is None:
            return None
        kalan = self._zaman_asimi - (time.monotonic() - self._baslangic)
        if not self._bitti.wait(max(0.0, kalan)):
            with self._kilit:
                ilk = not self._gec_kaldi_yazildi
                self._gec_kaldi_yazildi = True
            if ilk:
                log.info("Güncelleme kontrolü %.0f sn içinde bitmedi; bildirim gösterilmeyecek.",
                         self._zaman_asimi)
            return None
        return self._sonuc


_VARSAYILAN = ArkaPlanKontrol()
baslat = _VARSAYILAN.baslat
sonuc = _VARSAYILAN.sonuc
