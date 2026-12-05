"""SesVer güncelleme yardımcısı (Windows): SesVer'in "Şimdi güncelle"de başlattığı kısa ömürlü ayrı süreç.

SesVer bu dosyayı kapanmadan hemen önce indirme klasörüne (<sistem geçici>\\sesver-guncelleme\\) kopyalar
ve oradan kendi python-embed\\pythonw.exe'siyle (konsolsuz, -E -s) başlatır: kurulum programı SesVer
klasöründeki dosyaları değiştirirken bu süreç onların hiçbirini kullanmaz. Yalnız standart kütüphane;
SesVer modüllerini içe aktarmaz (kurulum sırasında değişebilirler).

Adımlar:
1. SesVer süreci (--pid) kapanana kadar bekler (en fazla PID_BEKLEME_SN; kapanmazsa o süreci sonlandırır).
2. Kurulum dosyasının SHA-256 özetini yeniden hesaplar; --sha256 ile tutmazsa ÇALIŞTIRMAZ.
3. Kurulumu çalıştırır ve bitmesini bekler:
     <kurulum.exe> /SILENT /SUPPRESSMSGBOXES /NORESTART /NORESTARTAPPLICATIONS /SP- /ORTAMKUR /LOG=<klasör>\\kurulum.log
   /SILENT: sihirbaz sayfası yok, yalnız ilerleme penceresi (iptal edilebilir). /ORTAMKUR: paket listesi
   değiştiyse paketler aynı adımda eşitlenir (değişmediyse ~2 sn, indirme yok). /GUNCELLEMEDENETIMI
   verilmez: kullanıcının seçimi korunur. Seslerim, outputs ve ayarlar.json'a kurulum dokunmaz.
   Inno Setup başarısız ya da iptal edilen kurulumu geri alır (eski sürüm yerinde kalır).
4. Sonucu sonuc.json'a yazar: {"sema": 1, "durum": tamam|ortam|iptal|hata|dogrulama|baslatilamadi,
   "kod": <çıkış kodu>, "hedef": "<sürüm>", "zaman": <unix>}. Çıkış kodları: 0 tamam, 30 dosyalar kuruldu
   ama paket hazırlığı bitmedi (başlatıcı kaldığı yerden sürdürür), 2/5 kullanıcı iptal etti, diğerleri hata.
5. SesVer'i yeniden açar (her durumda): Başlat menüsündeki SesVer kısayolu (kurulum programı onu doğru
   hedefe ayarlar); yoksa python-embed\\pythonw.exe -E -s desktop.py; o da yoksa WINDOWS_BASLAT.bat.

Günlük: aynı klasörde yardimci.log.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

SEMA = 1
PID_BEKLEME_SN = 120
KURULUM_PARAMETRELERI = ("/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NORESTARTAPPLICATIONS", "/SP-",
                         "/ORTAMKUR")
ORTAM_HATA_KODU = 30  # windows/SesVer.iss OrtamHataCikisKodu
IPTAL_KODLARI = (2, 5)  # Inno Setup: kurulumdan önce / kurulum sırasında kullanıcı iptal etti


def durum_adi(kod):
    if kod == 0:
        return "tamam"
    if kod == ORTAM_HATA_KODU:
        return "ortam"
    if kod in IPTAL_KODLARI:
        return "iptal"
    return "hata"


def sha256_dosya(yol):
    h = hashlib.sha256()
    with open(yol, "rb") as f:
        for parca in iter(lambda: f.read(1024 * 1024), b""):
            h.update(parca)
    return h.hexdigest()


def surec_bekle(pid, sure=PID_BEKLEME_SN):
    """pid kapanana kadar bekler; süre dolarsa süreci sonlandırır. Döner: "kapandi" | "sonlandirildi" | "yok"."""
    if os.name != "nt":
        bitis = time.monotonic() + sure
        while time.monotonic() < bitis:
            try:
                os.kill(pid, 0)
            except OSError:
                return "kapandi"
            time.sleep(0.2)
        try:
            os.kill(pid, 15)
        except OSError:
            return "kapandi"
        return "sonlandirildi"
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    synchronize, terminate = 0x00100000, 0x0001
    h = k32.OpenProcess(synchronize | terminate, False, pid)
    if not h:
        return "yok"
    try:
        if k32.WaitForSingleObject(h, int(sure * 1000)) == 0:
            return "kapandi"
        k32.TerminateProcess(h, 1)
        k32.WaitForSingleObject(h, 10000)
        return "sonlandirildi"
    finally:
        k32.CloseHandle(h)


def sonucu_yaz(yol, durum, kod, hedef):
    yol = Path(yol)
    gecici = yol.with_name(yol.name + ".tmp")
    gecici.write_text(json.dumps({"sema": SEMA, "durum": durum, "kod": kod, "hedef": hedef,
                                  "zaman": int(time.time())}), encoding="utf-8")
    os.replace(gecici, yol)


def baslat_menusu_kisayolu():
    appdata = os.environ.get("APPDATA")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "SesVer.lnk" if appdata else None


def yeniden_ac(uygulama, kayit, startfile=None, popen=subprocess.Popen, kisayol=None):
    """SesVer'i kullanıcının her gün açtığı yoldan açar. Döner: kullanılan yol ("kisayol" | "pythonw" | "bat")."""
    uygulama = Path(uygulama)
    startfile = getattr(os, "startfile", None) if startfile is None else startfile
    kisayol = baslat_menusu_kisayolu() if kisayol is None else kisayol
    if startfile and kisayol and Path(kisayol).is_file():
        try:
            startfile(str(kisayol))
            return "kisayol"
        except OSError as exc:
            kayit(f"kısayol açılamadı: {exc}")
    pyw = uygulama / "python-embed" / "pythonw.exe"
    if pyw.is_file() and (uygulama / "python-embed" / "sesver_kurulum_tamam.txt").is_file():
        popen([str(pyw), "-E", "-s", str(uygulama / "desktop.py")], cwd=str(uygulama), close_fds=True)
        return "pythonw"
    if startfile:
        startfile(str(uygulama / "WINDOWS_BASLAT.bat"))
        return "bat"
    raise OSError("SesVer açılamadı: kısayol, pythonw ve başlatıcı yok")


def calistir(a, kayit, bekle=surec_bekle, kur=subprocess.run, ac=yeniden_ac, ozet=sha256_dosya):
    """Ana akış; çıkış kodu: 0 = kurulum başarılı, 1 = değil (SesVer her durumda yeniden açılır)."""
    durum, kod = "baslatilamadi", None
    try:
        kayit(f"SesVer (pid {a.pid}) kapanması bekleniyor")
        kayit(f"SesVer süreci: {bekle(a.pid)}")
        hesaplanan = ozet(a.kurulum)
        if hesaplanan != a.sha256.lower():
            durum = "dogrulama"
            kayit(f"SHA-256 tutmuyor ({hesaplanan} != {a.sha256}); kurulum ÇALIŞTIRILMADI")
        else:
            komut = [a.kurulum, *KURULUM_PARAMETRELERI, f"/LOG={Path(a.sonuc).with_name('kurulum.log')}"]
            kayit("kurulum başlıyor: " + " ".join(komut[1:]))
            kod = kur(komut, cwd=str(Path(a.kurulum).parent)).returncode
            durum = durum_adi(kod)
            kayit(f"kurulum bitti: çıkış kodu {kod} ({durum})")
    except Exception as exc:  # noqa: BLE001 — her durumda sonuç yazılır ve SesVer açılır
        kayit(f"hata: {type(exc).__name__}: {exc}")
    try:
        sonucu_yaz(a.sonuc, durum, kod, a.hedef)
    except OSError as exc:
        kayit(f"sonuç yazılamadı: {exc}")
    try:
        kayit(f"SesVer yeniden açıldı ({ac(a.uygulama, kayit)})")
    except Exception as exc:  # noqa: BLE001
        kayit(f"SesVer yeniden açılamadı: {type(exc).__name__}: {exc}")
    return 0 if durum in ("tamam", "ortam") else 1


def argumanlar(argv=None):
    p = argparse.ArgumentParser(description="SesVer güncelleme yardımcısı")
    p.add_argument("--kurulum", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--hedef", required=True)
    p.add_argument("--pid", type=int, required=True)
    p.add_argument("--uygulama", required=True)
    p.add_argument("--sonuc", required=True)
    return p.parse_args(argv)


def main(argv=None):
    a = argumanlar(argv)
    gunluk = Path(a.sonuc).with_name("yardimci.log")

    def kayit(satir):
        try:
            with open(gunluk, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + satir + "\n")
        except OSError:
            pass

    kayit(f"--- güncelleme yardımcısı: hedef v{a.hedef}")
    return calistir(a, kayit)


if __name__ == "__main__":
    sys.exit(main())
