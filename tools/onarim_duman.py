"""PyTorch onarımı duman testi (1.4.6): GERÇEK PyTorch bozulur, SesVer'in kendi koduyla tanınır ve onarılır.

    python-embed\\python.exe -E -s tools\\onarim_duman.py --ci [--bat]

DİKKAT: çalıştığı Python ortamındaki torch'u bilerek bozar; bu yüzden --ci şarttır. Kullanıcı
kurulumunda çalıştırmayın. Windows CI'da WINDOWS_BASLAT.bat /yalniz-kurulum ile kurulmuş ortamda
çalışır (.github/workflows/windows-installer.yml, onarim-duman job'u). Yalnız standart kütüphane +
SesVer modülleri; torch bu sürece hiç alınmaz (Windows'ta DLL'i kilitlerdi).

Adımlar (biri tutmazsa çıkış 1):
  1 sağlam kurulum: sınama geçer, "--onar" hiçbir şey indirmez, torch dosyaları aynı kalır
  2 az disk (boş alan 0,3 GB gösterilir): onarım başlamaz, dosyalara dokunulmaz, arayüz GB yazar
  3 DLL çıkarılır: SesVer tanır (şerit, teknik ad yok), düz pip DÜZELTMEZ, uygulama içi onarım
    düzeltir ve PyTorch yeni süreçte açılır
  4 torch\\lib'e sahipsiz, açılmayan DLL konur (yarım CUDA kalıntısı): komut satırı onarımı temizler
  5 (--bat) DLL çıkarılıp kurulum işareti silinir: başlatıcı "tamam" demeden önce kendisi onarır
  6 (--bat) az disk: eşiği yükseltilmiş bat kopyası hiçbir şey indirmeden gereken/olan GB ile durur
"""
import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import onarim  # noqa: E402

SITE = onarim.site_dizini()
LIB = SITE / "torch" / "lib"
TEKNIK = re.compile(r"OSError|WinError|DLL|PyTorch|Errno", re.I)


def yaz(*a):
    print("[onarim-duman]", *a, flush=True)


def bekle(kosul, ileti):
    if not kosul:
        raise SystemExit(f"[onarim-duman] BAŞARISIZ: {ileti}")
    yaz("tamam:", ileti)


def komut(*a, **k):
    r = subprocess.run([sys.executable, "-E", "-s", str(ROOT / "onarim.py"), *a], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", **k)
    yaz("onarim.py", *a, "->", r.returncode, "|", r.stdout.strip().replace("\n", " / ")[-700:], r.stderr.strip()[-500:])
    return r


def dosyalar():
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in LIB.iterdir()} | {
        "__init__": (SITE / "torch" / "__init__.py").stat().st_mtime_ns}


def cekirdek():
    """torch'un onsuz açılamadığı kütüphane (Windows c10.dll, macOS libc10.dylib, Linux libc10.so)."""
    return next(p for p in LIB.iterdir() if re.fullmatch(r"(?:lib)?c10\.(?:dll|dylib|so)", p.name))


def uygulama():
    """app.py'nin gerçek onarım durumu ve şeridi (arayüz sunucusu açılmadan)."""
    import app
    return app


def onarimi_izle(o, dakika=20):
    asamalar, sinir = [], time.monotonic() + dakika * 60
    while o.suruyor():
        a = o.anlik().get("asama")
        if a and (not asamalar or asamalar[-1] != a):
            asamalar.append(a)
        if time.monotonic() > sinir:
            raise SystemExit("[onarim-duman] BAŞARISIZ: onarım süresi doldu")
        time.sleep(0.2)
    return asamalar, o.anlik()


def bat(yol, dakika=30):
    """Başlatıcıyı sihirbazla aynı kipte çalıştırır: (çıkış kodu, son durum satırı, günlük)."""
    r = subprocess.run(["cmd.exe", "/d", "/c", "call", str(yol), "/yalniz-kurulum"], cwd=yol.parent,
                       timeout=dakika * 60, stdin=subprocess.DEVNULL, capture_output=True)
    durum = (yol.parent / "kurulum_durum.txt").read_text(encoding="utf-8", errors="replace").strip()
    gunluk = (yol.parent / "kurulum_log.txt").read_text(encoding="utf-8", errors="replace")
    yaz("bat ->", r.returncode, "|", durum)
    for s in gunluk.splitlines()[-25:]:
        yaz("  |", s)
    return r.returncode, durum, gunluk


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--ci", action="store_true", required=True, help="bu ortamdaki torch'un bozulacağını kabul eder")
    a.add_argument("--bat", action="store_true", help="Windows: başlatıcı adımlarını da çalıştır")
    secim = a.parse_args()
    for akis in (sys.stdout, sys.stderr):
        getattr(akis, "reconfigure")(encoding="utf-8", errors="replace")
    yaz("Python:", sys.executable, "| torch kaydı:", onarim.kayitli_surum())

    # 1) sağlam
    bekle(komut("--dogrula").returncode == 0, "1 sağlam kurulumda PyTorch açılıyor")
    once = dosyalar()
    r = komut("--onar")
    bekle(r.returncode == 0 and "onarim gerekmez" in r.stdout and dosyalar() == once,
          "1 sağlam kurulumda onarım hiçbir şeyi değiştirmiyor")
    t = time.perf_counter()
    bekle(onarim.denetle()[1] == "damga", f"1 sonraki açılışta süreç açılmıyor ({(time.perf_counter() - t) * 1000:.0f} ms)")

    app = uygulama()
    o = app.ONARICI
    bekle("torch" not in sys.modules, "app.py torch'u bu sürece almıyor")

    # 2) az disk (gerçek diski doldurmadan: boş alan okuması 0,3 GB döner)
    cekirdek_yol = cekirdek()
    saklanan = Path(tempfile.mkdtemp(prefix="sesver-onarim-")) / cekirdek_yol.name
    shutil.move(str(cekirdek_yol), str(saklanan))
    bekle(o.denetle_simdi(), "2 DLL yokken SesVer bozuk kurulumu tanıyor")
    seritte = app._onarim_gorunum("tr")
    yaz("şerit:", seritte[1])
    bekle(seritte[0] and seritte[2] and not TEKNIK.search(seritte[1]), "2 şeritte Onar var, teknik hata adı yok")
    bozuk = dosyalar()
    with mock.patch.object(o, "_bos_gb", lambda p=None: 0.3), mock.patch.object(onarim.hiz, "free_gb", lambda p=None: 0.3):
        bekle(o.onar(), "2 onarım isteği alındı")
        _asama, d = onarimi_izle(o)
        seritte = app._onarim_gorunum("tr")
    yaz("şerit:", seritte[1])
    gereken = onarim.BOYUT[d["etiket"]][1]
    bekle(d.get("hata") == "disk" and "0.3 GB" in seritte[1] and f"{gereken:g} GB" in seritte[1] and not d["islemci_sun"],
          "2 az diskte başlamıyor, gereken ve olan GB yazıyor")
    bekle(dosyalar() == bozuk and not (Path(sys.prefix) / onarim.GECICI_AD).exists(), "2 dosyalara dokunulmadı")

    # 3) düz pip düzeltmez, onarım düzeltir
    kilit = onarim.kilit_yolu(onarim.onarim_etiketi())
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--no-deps", "--require-hashes", "--only-binary=:all:",
                        "-r", str(kilit)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    yaz("düz pip:", [s for s in r.stdout.splitlines() if "torch" in s][:2])
    bekle(onarim.yokla()[0] == onarim.BOZUK, "3 düz pip kurulumu bozuk PyTorch'u düzeltmiyor (onarımın gerekçesi)")
    bekle(o.onar(), "3 onarım başladı")
    asamalar, d = onarimi_izle(o)
    yaz("aşamalar:", asamalar, "| sonuç:", d)
    bekle(d["durum"] == onarim.ONARILDI and not d["yeniden_baslat"], "3 uygulama içi onarım tamamlandı")
    bekle(cekirdek_yol.is_file() and komut("--dogrula").returncode == 0, "3 PyTorch yeni süreçte açılıyor")
    bekle(app._accel_block_reason() is None, "3 ses üretimi yeniden açık")

    # 4) sahipsiz DLL: yalnız Windows'ta torch klasördeki her DLL'i yükler
    if sys.platform == "win32":
        artik = LIB / "caffe2_nvrtc.dll"
        if not artik.exists():
            artik.write_bytes(b"MZ yarim kalmis dosya")
            r = komut("--dogrula")
            bekle(r.returncode == 4, "4 sahipsiz yarım DLL PyTorch'u açılmaz yapıyor ve tanınıyor")
            bekle(komut("--onar").returncode == 0 and not artik.exists(), "4 komut satırı onarımı kalıntıyı temizledi")
            bekle(komut("--dogrula").returncode == 0, "4 PyTorch açılıyor")

    if secim.bat:
        isaret = Path(sys.prefix) / "sesver_kurulum_tamam.txt"
        # 5) işaret yok + DLL yok: "tamam" yazılmadan önce onarılmalı
        isaret.unlink()
        cekirdek().unlink()
        kod, durum, gunluk = bat(ROOT / "WINDOWS_BASLAT.bat")
        bekle(kod == 0 and durum == "6/6|tamam" and isaret.is_file(), "5 başlatıcı kurulumu tamamladı")
        bekle("6/6|PyTorch onariliyor" in gunluk and komut("--dogrula").returncode == 0,
              "5 başlatıcı 'tamam' demeden önce PyTorch'u onardı")
        # 6) az disk: Python indirilmeden önceki denetim, eşiği yükseltilmiş kopyada
        with tempfile.TemporaryDirectory(prefix="sesver-azdisk-") as t:
            kopya = Path(t) / "WINDOWS_BASLAT.bat"
            ham = (ROOT / "WINDOWS_BASLAT.bat").read_bytes()
            eski = b'call :yer_yeter 2560 "2.5"'
            bekle(ham.count(eski) == 1, "6 bat'taki yer eşiği bulundu")
            kopya.write_bytes(ham.replace(eski, b'call :yer_yeter 2000000000 "2.5"'))
            kod, durum, gunluk = bat(kopya, 5)
            bekle(kod == 1 and re.search(r"hata:Disk alani yetersiz - en az 2\.5 GB gerekir, \d+\.\d GB bos$", durum),
                  "6 az diskte kurulum gereken ve olan GB ile duruyor")
            kalan = sorted(p.name for p in Path(t).iterdir())
            bekle(not any(ad.startswith(("python-embed", "pbs_", ".venv")) for ad in kalan), f"6 yarım kurulum yok: {kalan}")
    yaz("BAŞARILI")
    return 0


if __name__ == "__main__":
    sys.exit(main())
