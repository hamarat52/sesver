"""1.4.5 uygulama içinden güncelleme ("Şimdi güncelle", yalnız Windows kurulum programıyla kurulmuş SesVer).

Ağ, Windows kayıt defteri, kurulum programı ve süreç başlatma taklit edilir; indirme ve yönlendirme
denetimi bir testte gerçek bir yerel HTTP sunucusuyla (127.0.0.1) sınanır.
"""
import hashlib
import html
import http.server
import io
import json
import os
import re
import socket
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import guncelleme as g
import guncelleme_kur as gk
import guncelleme_yardimci as gy

REPO_KOK = Path(__file__).resolve().parent.parent
VERI = b"MZ" + b"sesver-kurulum-taklidi " * 4000  # ~92 KB (KURULUM_EN_KUCUK 64 KB'tan büyük)
OZET = hashlib.sha256(VERI).hexdigest()
ADRES = "https://github.com/hamarat52/sesver/releases/download/v1.4.5/SesVer-Kurulum-1.4.5.exe"


def _yanit(**alanlar):
    veri = {"tag_name": "v1.4.5", "draft": False, "prerelease": False,
            "html_url": "https://github.com/hamarat52/sesver/releases/tag/v1.4.5",
            "assets": [_asset(), _asset(name="SesVer-Kurulum-Windows.exe",
                                        url=ADRES.replace("SesVer-Kurulum-1.4.5.exe", "SesVer-Kurulum-Windows.exe")),
                       _asset(name="SesVer-macOS.dmg", url=ADRES.replace("SesVer-Kurulum-1.4.5.exe", "SesVer-macOS.dmg"))],
            "body": f"### SHA256\n\n```\n{OZET}  SesVer-Kurulum-1.4.5.exe\n{OZET}  SesVer-Kurulum-Windows.exe\n```\n"}
    veri.update(alanlar)
    return veri


def _asset(name="SesVer-Kurulum-1.4.5.exe", url=ADRES, size=len(VERI), digest=f"sha256:{OZET}", **ek):
    a = {"name": name, "browser_download_url": url, "size": size, "digest": digest, "state": "uploaded"}
    a.update(ek)
    return a


def _kurulum(**degisen):
    k = g.Kurulum("1.4.5", "SesVer-Kurulum-1.4.5.exe", ADRES, len(VERI), OZET)
    return k if not degisen else g.Kurulum(**{**k.__dict__, **degisen})


class _Sahte(io.BytesIO):
    def __init__(self, veri, uzunluk=None):
        super().__init__(veri)
        self.headers = {"Content-Length": str(len(veri) if uzunluk is None else uzunluk)}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
        return False


def _acici(veri=VERI, hata=None, cagri=None, **kw):
    def ac(adres, zaman_asimi):
        if cagri is not None:
            cagri.append(adres)
        if hata is not None:
            raise hata
        return _Sahte(veri, **kw)
    return ac


class KurulumBilgisiTests(unittest.TestCase):
    def test_gecerli_asset_digest_ile(self):
        k = g.kurulum_bilgisi(_yanit(), "1.4.5", ortam={})
        self.assertEqual(k, g.Kurulum("1.4.5", "SesVer-Kurulum-1.4.5.exe", ADRES, len(VERI), OZET))

    def test_digest_yoksa_release_notundaki_sha(self):
        v = _yanit(assets=[_asset(digest=None)])
        self.assertEqual(g.kurulum_bilgisi(v, "1.4.5", ortam={}).sha256, OZET)

    def test_ozet_yoksa_ya_da_iki_kaynak_celisirse_yok(self):
        self.assertIsNone(g.kurulum_bilgisi(_yanit(assets=[_asset(digest=None)], body=""), "1.4.5", ortam={}))
        celiski = _yanit(assets=[_asset(digest="sha256:" + "0" * 64)])
        self.assertIsNone(g.kurulum_bilgisi(celiski, "1.4.5", ortam={}))
        self.assertIsNone(g.kurulum_bilgisi(_yanit(assets=[_asset(digest="md5:abc")], body=""), "1.4.5", ortam={}))

    def test_baska_adres_ya_da_dosya_reddedilir(self):
        kotu_adresler = (
            "https://github.com/baskasi/sesver/releases/download/v1.4.5/SesVer-Kurulum-1.4.5.exe",
            "http://github.com/hamarat52/sesver/releases/download/v1.4.5/SesVer-Kurulum-1.4.5.exe",
            "https://evil.example/hamarat52/sesver/releases/download/v1.4.5/SesVer-Kurulum-1.4.5.exe",
            "https://github.com/hamarat52/sesver/releases/download/v1.4.4/SesVer-Kurulum-1.4.5.exe",
            ADRES + "?x=1", ADRES.replace("github.com", "github.com.evil.example"), None)
        for kotu in kotu_adresler:
            with self.subTest(adres=kotu):
                self.assertIsNone(g.kurulum_bilgisi(_yanit(assets=[_asset(url=kotu)]), "1.4.5", ortam={}))
        for v in (_yanit(assets=[_asset(name="SesVer-Kurulum-1.4.5.msi")]), _yanit(assets=[]), _yanit(assets=None),
                  _yanit(tag_name="v1.4.6"), _yanit(assets=[_asset(state="starter")]),
                  _yanit(assets=[_asset(size=10)]), _yanit(assets=[_asset(size=g.KURULUM_EN_BUYUK + 1)]),
                  _yanit(assets=[_asset(size=True)]), "liste"):
            with self.subTest(v=str(v)[:60]):
                self.assertIsNone(g.kurulum_bilgisi(v, "1.4.5", ortam={}))

    def test_acilis_ve_elle_denetim_kurulum_bilgisini_tasir(self):
        acilis = g.kontrol_et(yerel="1.4.4", istek=lambda u, z: _yanit(), kayit=lambda *a: None)
        self.assertEqual(acilis.kurulum.adres, ADRES)
        elle = g.elle_denetle(yerel="1.4.4", istek=lambda u, z: _yanit())
        self.assertEqual((elle.durum, elle.kurulum.sha256), ("yeni", OZET))

    def test_deneme_sunucusu_yalniz_yerel_adres(self):
        D = g.DENEME_DEGISKENI
        self.assertEqual(g.deneme_sunucusu({D: "http://127.0.0.1:8765"}), "http://127.0.0.1:8765")
        for kotu in ("https://127.0.0.1:8765", "http://localhost:8765", "http://10.0.0.1:80", "http://127.0.0.1",
                     "http://127.0.0.1:8765/x", "http://127.0.0.1:8765@evil.example", "http://evil.example:80", ""):
            with self.subTest(kotu=kotu):
                self.assertEqual(g.deneme_sunucusu({D: kotu}), "")
                self.assertEqual(g.api_adresi({D: kotu}), g.API_URL)
        self.assertEqual(g.api_adresi({D: "http://127.0.0.1:8765"}),
                         "http://127.0.0.1:8765/repos/hamarat52/sesver/releases/latest")
        self.assertEqual(g.kurulum_adresi("1.4.5", {}), ADRES)


class IndirmeTests(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.hedef = Path(self.dizin.name) / "SesVer-Kurulum-1.4.5.exe"
        self.addCleanup(self.dizin.cleanup)
        patcher = patch.dict(os.environ, {g.DENEME_DEGISKENI: ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _kalan(self):
        return sorted(p.name for p in Path(self.dizin.name).iterdir())

    def test_basari_ilerleme_ve_dogrulama(self):
        ilerleme, cagri = [], []
        yol = gk.indir(_kurulum(), self.hedef, ilerleme=lambda a, t_: ilerleme.append((a, t_)),
                       ac=_acici(cagri=cagri))
        self.assertEqual(yol.read_bytes(), VERI)
        self.assertEqual(cagri, [ADRES])
        self.assertEqual(ilerleme[-1], (len(VERI), len(VERI)))
        self.assertGreater(len(ilerleme), 1)
        self.assertEqual(self._kalan(), ["SesVer-Kurulum-1.4.5.exe"])

    def test_sha_tutmazsa_dosya_silinir_calistirilmaz(self):
        bozuk = VERI[:-1] + b"X"
        with self.assertRaises(gk.IndirmeHatasi) as c:
            gk.indir(_kurulum(), self.hedef, ac=_acici(veri=bozuk))
        self.assertEqual(c.exception.neden, "dogrulama")
        self.assertEqual(self._kalan(), [])

    def test_eksik_ya_da_fazla_veri(self):
        for veri, uzunluk in ((VERI[:-10], None), (VERI + b"x", None), (VERI, len(VERI) + 1)):
            with self.subTest(n=len(veri), uzunluk=uzunluk):
                with self.assertRaises(gk.IndirmeHatasi) as c:
                    gk.indir(_kurulum(), self.hedef, ac=_acici(veri=veri, uzunluk=uzunluk))
                self.assertEqual(c.exception.neden, "eksik")
                self.assertEqual(self._kalan(), [])

    def test_ag_hatalari(self):
        durumlar = {
            "internet": urllib.error.URLError(OSError("Name or service not known")),
            "zaman_asimi": socket.timeout("timed out"),
            "sinir": urllib.error.HTTPError(ADRES, 429, "too many", {}, None),
            "yanit": urllib.error.HTTPError(ADRES, 404, "not found", {}, None),
        }
        for neden, exc in durumlar.items():
            with self.subTest(neden=neden):
                with self.assertRaises(gk.IndirmeHatasi) as c:
                    gk.indir(_kurulum(), self.hedef, ac=_acici(hata=exc))
                self.assertEqual(c.exception.neden, neden)
                self.assertEqual(self._kalan(), [])

    def test_baska_adresten_indirme_baslamaz(self):
        cagri = []
        for kotu in (ADRES.replace("hamarat52", "baskasi"), "https://evil.example/SesVer-Kurulum-1.4.5.exe",
                     ADRES.replace("https:", "http:")):
            with self.subTest(kotu=kotu):
                with self.assertRaises(gk.IndirmeHatasi) as c:
                    gk.indir(_kurulum(adres=kotu), self.hedef, ac=_acici(cagri=cagri))
                self.assertEqual(c.exception.neden, "adres")
        self.assertEqual(cagri, [])

    def test_iptal(self):
        olay = threading.Event()
        olay.set()
        with self.assertRaises(gk.IndirmeHatasi) as c:
            gk.indir(_kurulum(), self.hedef, iptal=olay, ac=_acici())
        self.assertEqual(c.exception.neden, "iptal")
        self.assertEqual(self._kalan(), [])

    def test_yonlendirme_yalniz_github_indirme_sunuculari(self):
        izinli = ("https://release-assets.githubusercontent.com/github-production-release-asset/1/abc?sig=1",
                  "https://objects.githubusercontent.com/x", ADRES)
        reddedilen = ("http://release-assets.githubusercontent.com/x", "https://evil.example/x",
                      "https://release-assets.githubusercontent.com.evil.example/x",
                      "https://user:pw@release-assets.githubusercontent.com/x",
                      "https://release-assets.githubusercontent.com:8443/x", "ftp://github.com/x", "", None)
        for a in izinli:
            self.assertTrue(gk.yonlendirme_izinli(a, deneme=""), a)
        for a in reddedilen:
            self.assertFalse(gk.yonlendirme_izinli(a, deneme=""), a)
        self.assertTrue(gk.yonlendirme_izinli("http://127.0.0.1:9/indir/x", deneme="http://127.0.0.1:9"))
        self.assertFalse(gk.yonlendirme_izinli("http://localhost:9/indir/x", deneme="http://127.0.0.1:9"))


class _Sunucu(http.server.BaseHTTPRequestHandler):
    """Gerçek yerel sunucu: release adresi 302 ile /indir'e ya da başka bir köke yönlendirir."""
    yonlendir = "/indir"
    veri = VERI

    def do_GET(self):
        if self.path.startswith("/hamarat52/sesver/releases/download/"):
            hedef = self.yonlendir if self.yonlendir.startswith("http") else self.yonlendir
            self.send_response(302)
            self.send_header("Location", hedef)
            self.end_headers()
            return
        if self.path == "/indir":
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.veri)))
            self.end_headers()
            self.wfile.write(self.veri)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        pass


class GercekHttpIndirmeTests(unittest.TestCase):
    def setUp(self):
        self.sunucu = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Sunucu)
        threading.Thread(target=self.sunucu.serve_forever, daemon=True).start()
        self.addCleanup(self.sunucu.server_close)
        self.addCleanup(self.sunucu.shutdown)
        self.kok = f"http://127.0.0.1:{self.sunucu.server_address[1]}"
        p = patch.dict(os.environ, {g.DENEME_DEGISKENI: self.kok})
        p.start()
        self.addCleanup(p.stop)
        self.dizin = tempfile.TemporaryDirectory()
        self.addCleanup(self.dizin.cleanup)

    def _kurulum(self):
        return g.Kurulum("1.4.5", "SesVer-Kurulum-1.4.5.exe", g.kurulum_adresi("1.4.5"), len(VERI), OZET)

    def test_yonlendirmeli_gercek_indirme_dogrulanir(self):
        _Sunucu.yonlendir = "/indir"
        yol = gk.indir(self._kurulum(), Path(self.dizin.name) / "k.exe")
        self.assertEqual(hashlib.sha256(yol.read_bytes()).hexdigest(), OZET)

    def test_baska_koke_yonlendirme_reddedilir(self):
        _Sunucu.yonlendir = f"http://localhost:{self.sunucu.server_address[1]}/indir"
        try:
            with self.assertRaises(gk.IndirmeHatasi) as c:
                gk.indir(self._kurulum(), Path(self.dizin.name) / "k.exe")
        finally:
            _Sunucu.yonlendir = "/indir"
        self.assertEqual(c.exception.neden, "adres")
        self.assertEqual(list(Path(self.dizin.name).iterdir()), [])


class UygunlukTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.app = Path(self.d.name) / "SesVer"
        (self.app / "python-embed").mkdir(parents=True)
        (self.app / "unins000.exe").write_bytes(b"x")
        self.pyw = self.app / "python-embed" / "pythonw.exe"
        self.pyw.write_bytes(b"x")
        self.py = str(self.app / "python-embed" / "python.exe")

    def _u(self, platform="win32", kayit=None):
        return gk.uygunluk(platform=platform, dizin=self.app, kayit=kayit or (lambda: str(self.app) + "\\"),
                           calistirici=self.py)

    def test_mac_linux_ve_diger_platformlarda_kapali(self):
        for p in ("darwin", "linux", "cygwin_degil"):
            self.assertEqual(self._u(platform=p), "platform")

    def test_windows_kurulum_programi(self):
        self.assertEqual(self._u(), "")

    def test_gelistirici_kipi_zip_ve_kayitsiz(self):
        self.assertEqual(self._u(kayit=lambda: None), "kayit")
        self.assertEqual(self._u(kayit=lambda: str(Path(self.d.name) / "BaskaKlasor")), "kayit")
        (self.app / "unins000.exe").unlink()
        self.assertEqual(self._u(), "kurulum_yok")
        (self.app / "unins000.exe").write_bytes(b"x")
        (self.app / ".git").mkdir()
        self.assertEqual(self._u(), "gelistirici")
        (self.app / ".git").rmdir()
        self.pyw.unlink()
        self.assertEqual(self._u(), "python")

    def test_bu_makinede_kapali(self):
        # Testler Mac/Linux'ta ya da kaynak koddan (git deposu) koşar: düğme hiçbir zaman çıkmaz.
        self.assertNotEqual(gk.uygunluk(), "")


class GuncelleyiciTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.klasor = Path(self.d.name)

    def _bekle(self, gu, sure=3):
        bitis = time.monotonic() + sure
        while gu.suruyor() and time.monotonic() < bitis:
            time.sleep(0.02)
        return gu.anlik()

    def _indir(self, veri=VERI):
        return lambda k, hedef, iptal, ilerle: gk.indir(k, hedef, iptal, ilerle, ac=_acici(veri=veri))

    def test_indir_dogrula_kur_kapat(self):
        gu = gk.Guncelleyici(indir_fn=self._indir(), klasor_fn=lambda: self.klasor)
        self.assertTrue(gu.baslat(_kurulum()))
        self.assertEqual(self._bekle(gu)["asama"], "hazir")
        cagri = []
        gu.kur(baslatici=lambda k, yol: cagri.append(("baslat", k.surum, Path(yol).name)),
               kapatici=lambda: cagri.append(("kapat",)))
        self.assertEqual(cagri, [("baslat", "1.4.5", "SesVer-Kurulum-1.4.5.exe"), ("kapat",)])
        self.assertEqual(gu.anlik()["asama"], "kuruluyor")

    def test_hazir_dosya_yeniden_inmez(self):
        n = []
        indir = self._indir()
        gu = gk.Guncelleyici(indir_fn=lambda *a: n.append(1) or indir(*a), klasor_fn=lambda: self.klasor)
        gu.baslat(_kurulum())
        self._bekle(gu)
        gu.baslat(_kurulum())
        self.assertEqual(gu.anlik()["asama"], "hazir")
        self.assertEqual(len(n), 1)

    def test_sha_hatasi_kurulum_yok(self):
        gu = gk.Guncelleyici(indir_fn=self._indir(VERI[::-1]), klasor_fn=lambda: self.klasor)
        gu.baslat(_kurulum())
        d = self._bekle(gu)
        self.assertEqual((d["asama"], d["neden"]), ("hata", "dogrulama"))
        with self.assertRaises(gk.IndirmeHatasi):
            gu.kur(baslatici=lambda *a: self.fail("çalıştırıldı"), kapatici=lambda: self.fail("kapandı"))
        self.assertEqual(list(self.klasor.iterdir()), [])

    def test_kurulumdan_once_dosya_degistiyse_calistirilmaz(self):
        gu = gk.Guncelleyici(indir_fn=self._indir(), klasor_fn=lambda: self.klasor)
        gu.baslat(_kurulum())
        self._bekle(gu)
        (self.klasor / "SesVer-Kurulum-1.4.5.exe").write_bytes(b"MZ degistirildi" + VERI)
        with self.assertRaises(gk.IndirmeHatasi) as c:
            gu.kur(baslatici=lambda *a: self.fail("çalıştırıldı"), kapatici=lambda: self.fail("kapandı"))
        self.assertEqual(c.exception.neden, "dogrulama")
        self.assertFalse((self.klasor / "SesVer-Kurulum-1.4.5.exe").exists())
        self.assertIsNone(gu.hazir())

    def test_yardimci_baslatilamazsa_sesver_acik_kalir(self):
        gu = gk.Guncelleyici(indir_fn=self._indir(), klasor_fn=lambda: self.klasor)
        gu.baslat(_kurulum())
        self._bekle(gu)

        def bozuk(*a):
            raise OSError("CreateProcess başarısız")
        with self.assertRaises(gk.IndirmeHatasi) as c:
            gu.kur(baslatici=bozuk, kapatici=lambda: self.fail("kapandı"))
        self.assertEqual(c.exception.neden, "baslatilamadi")

    def test_iptal_ve_ag_hatasi(self):
        kapi = threading.Event()

        def yavas(k, hedef, iptal, ilerle):
            kapi.wait(2)
            if iptal.is_set():
                raise gk.IndirmeHatasi("iptal")
            raise gk.IndirmeHatasi("internet")
        gu = gk.Guncelleyici(indir_fn=yavas, klasor_fn=lambda: self.klasor)
        gu.baslat(_kurulum())
        self.assertFalse(gu.baslat(_kurulum()))  # ikinci indirme açılmaz
        self.assertTrue(gu.iptal())
        kapi.set()
        self.assertEqual(self._bekle(gu)["asama"], "iptal")
        kapi.clear()
        gu.baslat(_kurulum())
        kapi.set()
        d = self._bekle(gu)
        self.assertEqual((d["asama"], d["neden"]), ("hata", "internet"))


class YardimciBaslatmaTests(unittest.TestCase):
    def test_komut_ortam_ve_kopya(self):
        with tempfile.TemporaryDirectory() as d:
            k = Path(d) / "sesver-guncelleme"
            k.mkdir()
            exe = k / "SesVer-Kurulum-1.4.5.exe"
            exe.write_bytes(VERI)
            (k / gk.SONUC_DOSYASI).write_text("{}", encoding="utf-8")
            pe = Path(d) / "SesVer" / "python-embed"
            pe.mkdir(parents=True)
            (pe / "pythonw.exe").write_bytes(b"x")
            cagri = {}
            gk.yardimci_baslat(_kurulum(), exe, popen=lambda komut, **kw: cagri.update(komut=komut, **kw),
                               ortam={"PATH": "x", "GRADIO_TEMP_DIR": "y", "SESVER_DURUM_DOSYASI": "z"},
                               dizin=REPO_KOK, calistirici=str(pe / "python.exe"))
            self.assertTrue((k / gk.YARDIMCI).is_file())
            self.assertFalse((k / gk.SONUC_DOSYASI).exists())
        komut = cagri["komut"]
        self.assertEqual(komut[:4], [str(pe / "pythonw.exe"), "-E", "-s", str(k / gk.YARDIMCI)])
        self.assertEqual(komut[komut.index("--sha256") + 1], OZET)
        self.assertEqual(komut[komut.index("--kurulum") + 1], str(exe))
        self.assertEqual(komut[komut.index("--pid") + 1], str(os.getpid()))
        self.assertEqual(cagri["env"], {"PATH": "x"})
        self.assertEqual(cagri["cwd"], str(k))


class YardimciSurecTests(unittest.TestCase):
    """guncelleme_yardimci.py: SHA yeniden doğrulama, kurulum parametreleri, sonuç ve yeniden açılış."""

    def _calistir(self, kod=0, veri=VERI, kur_hatasi=None):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: [p.unlink() for p in Path(d).iterdir()] and None)
        exe = Path(d) / "SesVer-Kurulum-1.4.5.exe"
        exe.write_bytes(veri)
        a = gy.argumanlar(["--kurulum", str(exe), "--sha256", OZET, "--hedef", "1.4.5", "--pid", "1",
                           "--uygulama", "C:/SesVer", "--sonuc", str(Path(d) / "sonuc.json")])
        kurulan, acilan, satirlar = [], [], []

        def kur(komut, cwd):
            kurulan.append(komut)
            if kur_hatasi:
                raise kur_hatasi
            return types.SimpleNamespace(returncode=kod)
        cikis = gy.calistir(a, satirlar.append, bekle=lambda pid: "kapandi", kur=kur,
                            ac=lambda uyg, kayit: acilan.append(uyg) or "kisayol")
        sonuc = json.loads((Path(d) / "sonuc.json").read_text(encoding="utf-8"))
        return cikis, sonuc, kurulan, acilan, satirlar

    def test_basarili_kurulum(self):
        cikis, sonuc, kurulan, acilan, _ = self._calistir(0)
        self.assertEqual((cikis, sonuc["durum"], sonuc["kod"], sonuc["hedef"]), (0, "tamam", 0, "1.4.5"))
        komut = kurulan[0]
        for p in ("/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NORESTARTAPPLICATIONS", "/SP-", "/ORTAMKUR"):
            self.assertIn(p, komut)
        self.assertFalse(any(p.upper().startswith("/GUNCELLEMEDENETIMI") for p in komut))
        self.assertFalse(any(p.upper().startswith(("/TASKS", "/DIR", "/VERYSILENT")) for p in komut))
        self.assertTrue(komut[-1].startswith("/LOG=") and komut[-1].endswith("kurulum.log"))
        self.assertEqual(acilan, ["C:/SesVer"])

    def test_sha_tutmazsa_kurulum_calistirilmaz_sesver_acilir(self):
        cikis, sonuc, kurulan, acilan, satirlar = self._calistir(veri=VERI + b"!")
        self.assertEqual((cikis, sonuc["durum"], kurulan), (1, "dogrulama", []))
        self.assertEqual(acilan, ["C:/SesVer"])
        self.assertTrue(any("ÇALIŞTIRILMADI" in s for s in satirlar))

    def test_basarisiz_iptal_ve_ortam_kodlari(self):
        for kod, durum, cikis_ in ((4, "hata", 1), (5, "iptal", 1), (2, "iptal", 1), (30, "ortam", 0)):
            with self.subTest(kod=kod):
                cikis, sonuc, _, acilan, _ = self._calistir(kod)
                self.assertEqual((cikis, sonuc["durum"], sonuc["kod"]), (cikis_, durum, kod))
                self.assertEqual(len(acilan), 1)  # her durumda SesVer yeniden açılır

    def test_kurulum_baslatilamazsa_sonuc_ve_yeniden_acilis(self):
        cikis, sonuc, _, acilan, _ = self._calistir(kur_hatasi=OSError("740"))
        self.assertEqual((cikis, sonuc["durum"], sonuc["kod"]), (1, "baslatilamadi", None))
        self.assertEqual(len(acilan), 1)

    def test_yeniden_acma_sirasi(self):
        with tempfile.TemporaryDirectory() as d:
            uyg = Path(d) / "SesVer"
            (uyg / "python-embed").mkdir(parents=True)
            lnk = Path(d) / "SesVer.lnk"
            acilan, baslatilan = [], []
            lnk.write_bytes(b"x")
            self.assertEqual(gy.yeniden_ac(uyg, print, startfile=acilan.append, popen=baslatilan.append,
                                           kisayol=lnk), "kisayol")
            lnk.unlink()
            (uyg / "python-embed" / "pythonw.exe").write_bytes(b"x")
            (uyg / "python-embed" / "sesver_kurulum_tamam.txt").write_text("x")
            self.assertEqual(gy.yeniden_ac(uyg, print, startfile=acilan.append,
                                           popen=lambda k, **kw: baslatilan.append(k), kisayol=lnk), "pythonw")
            (uyg / "python-embed" / "sesver_kurulum_tamam.txt").unlink()
            self.assertEqual(gy.yeniden_ac(uyg, print, startfile=acilan.append, popen=baslatilan.append,
                                           kisayol=lnk), "bat")
        self.assertEqual(acilan, [str(lnk), str(uyg / "WINDOWS_BASLAT.bat")])
        self.assertEqual(baslatilan[0][1:], ["-E", "-s", str(uyg / "desktop.py")])

    def test_yardimci_sesver_modullerini_ice_aktarmaz(self):
        kaynak = (REPO_KOK / "guncelleme_yardimci.py").read_text(encoding="utf-8")
        ice = set(re.findall(r"^\s*(?:import|from)\s+([a-z_]+)", kaynak, re.M))
        self.assertEqual(ice - {"argparse", "hashlib", "json", "os", "subprocess", "sys", "time", "pathlib",
                                "ctypes"}, set())


class OncekiSonucTests(unittest.TestCase):
    def setUp(self):
        gk._ONCEKI.clear()
        self.addCleanup(gk._ONCEKI.clear)
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.k = Path(self.d.name)

    def _yaz(self, **v):
        (self.k / gk.SONUC_DOSYASI).write_text(json.dumps({"sema": 1, "hedef": "1.4.5", **v}), encoding="utf-8")
        (self.k / "SesVer-Kurulum-1.4.5.exe").write_bytes(b"x")

    def _oku(self, yerel="1.4.5", platform="win32", **kw):
        gk._ONCEKI.clear()
        return gk.onceki_sonuc(klasor_fn=lambda: self.k, platform=platform, yerel=yerel, **kw)

    def test_basari_bir_kez_ve_dosyalar_silinir(self):
        self._yaz(durum="tamam", kod=0)
        self.assertEqual(self._oku(), {"durum": "tamam", "kod": 0, "hedef": "1.4.5"})
        self.assertEqual(sorted(p.name for p in self.k.iterdir()), [])
        self.assertIsNone(gk.onceki_sonuc(klasor_fn=lambda: self.k, platform="win32"))  # ikinci çağrı

    def test_surum_tutmazsa_ya_da_kod_basarisizsa_hata(self):
        self._yaz(durum="tamam", kod=0)
        self.assertEqual(self._oku(yerel="1.4.4")["durum"], "hata")
        self._yaz(durum="ortam", kod=30)
        self.assertEqual(self._oku()["durum"], "tamam")
        for durum in ("iptal", "dogrulama"):
            self._yaz(durum=durum, kod=5)
            self.assertEqual(self._oku(yerel="1.4.4")["durum"], durum)
        self._yaz(durum="baslatilamadi", kod=None)
        self.assertEqual(self._oku(yerel="1.4.4")["durum"], "hata")

    def test_eski_bozuk_ve_mac(self):
        self._yaz(durum="tamam", kod=0)
        self.assertIsNone(self._oku(simdi=lambda: time.time() + 2 * gk.SONUC_EN_ESKI_SN))
        (self.k / gk.SONUC_DOSYASI).write_text("{bozuk", encoding="utf-8")
        self.assertIsNone(self._oku())
        self._yaz(durum="tamam", kod=0)
        self.assertIsNone(self._oku(platform="darwin"))
        self.assertTrue((self.k / gk.SONUC_DOSYASI).exists())  # Mac'te hiç dokunulmaz


class MetinTests(unittest.TestCase):
    def _bilgi(self):
        return g.YeniSurum("1.4.5", "https://github.com/hamarat52/sesver/releases/tag/v1.4.5", _kurulum())

    def test_windows_kurulumunda_dugme_ve_baglanti(self):
        h = g.bildirim_html(self._bilgi(), platform="win32", lang="tr", guncellenebilir=True, dugme=True)
        self.assertIn("data-sv-guncelle", h)
        self.assertIn("Şimdi güncelle", h)
        self.assertIn('href="https://github.com/hamarat52/sesver/releases/tag/v1.4.5"', h)
        self.assertIn("indirip doğrular", h)

    def test_mac_ve_kurulum_bilgisi_yoksa_bugunku_metin(self):
        mac = g.bildirim_html(self._bilgi(), platform="darwin", lang="tr", guncellenebilir=True, dugme=True)
        self.assertNotIn("data-sv-guncelle", mac)
        self.assertIn("Mac'te şimdilik", html.unescape(mac))
        yok = g.YeniSurum("1.4.5", g.RELEASES_URL)
        win = g.bildirim_html(yok, platform="win32", lang="tr", guncellenebilir=True, dugme=True)
        self.assertNotIn("data-sv-guncelle", win)
        self.assertIn("SesVer-Kurulum-Windows.exe", win)

    def test_hata_her_zaman_release_baglantisiyla(self):
        for neden in ("dogrulama", "eksik", "adres", "disk", "kurulum_yok", "baslatilamadi", "mesgul", "internet",
                      "zaman_asimi", "sinir", "yanit"):
            with self.subTest(neden=neden):
                h = g.kurulum_hata_html(neden, lang="tr")
                self.assertIn(f'data-sv-neden="{neden}"', h)
                self.assertEqual(re.findall(r'href="([^"]+)"', h), [g.RELEASES_URL])
                self.assertIn("SesVer-Kurulum-Windows.exe", h)
        self.assertIn("Dosya çalıştırılmadı ve silindi.", html.unescape(g.kurulum_hata_html("dogrulama", lang="tr")))
        self.assertIn("SHA-256", g.kurulum_hata_html("dogrulama", lang="ar"))

    def test_ilerleme(self):
        h = g.ilerleme_html({"asama": "indiriliyor", "surum": "1.4.5", "alinan": 3 * 1048576 // 2,
                             "toplam": 6 * 1048576}, lang="tr")
        self.assertIn("v1.4.5 indiriliyor…", h)
        self.assertIn("1,5 / 6,0 MB", h)
        self.assertIn('aria-valuenow="25"', h)
        self.assertIn("1.5 / 6.0 MB", g.ilerleme_html({"asama": "indiriliyor", "surum": "1.4.5",
                                                       "alinan": 3 * 1048576 // 2, "toplam": 6 * 1048576}, lang="en"))
        self.assertIn('data-sv-durum="dogrulaniyor"', g.ilerleme_html({"asama": "dogrulaniyor", "toplam": 1}, lang="tr"))

    def test_kapanma_uyarisi(self):
        m = g.kapanma_uyarisi(3, True, lang="tr")
        self.assertIn("Kuyrukta 3 üretim var.", m)
        self.assertIn("Kaldığı yerden devam et", m)
        self.assertIn("Şu anda bir ses üretiliyor", m)
        self.assertNotIn("Kuyrukta", g.kapanma_uyarisi(0, True, lang="tr"))

    def test_onceki_sonuc_metinleri(self):
        self.assertEqual(g.onceki_sonuc_html({"durum": "tamam", "kod": 0}, lang="tr"), "")
        self.assertIn("güncellendi", g.onceki_sonuc_iletisi({"durum": "tamam", "kod": 0}, lang="tr"))
        h = g.onceki_sonuc_html({"durum": "hata", "kod": 4}, lang="tr")
        self.assertIn("kodu 4", h)
        self.assertEqual(re.findall(r'href="([^"]+)"', h), [g.RELEASES_URL])
        self.assertIn("iptal edildi", g.onceki_sonuc_html({"durum": "iptal", "kod": 5}, lang="tr"))
        self.assertEqual(g.onceki_sonuc_iletisi(None), "")


class _SahteKuyruk:
    def __init__(self, bekliyor=0, uretiliyor=0, elle=0, calisiyor=False):
        self.calisiyor = calisiyor
        self._d = {"sayilar": {"bekliyor": bekliyor, "uretiliyor": uretiliyor, "bitti": 0, "hata": 0},
                   "elle_bekleyen": elle}

    def durum(self):
        return self._d


class ArayuzTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.klasor = Path(self.d.name)
        self.kurulan = []
        gu = gk.Guncelleyici(indir_fn=lambda k, h, i, il: gk.indir(k, h, i, il, ac=_acici()),
                             klasor_fn=lambda: self.klasor)
        gu.kur = lambda: self.kurulan.append("kur")
        yamalar = [patch.object(app, "_GUNCELLEYICI", gu), patch.object(app, "_GUNCELLEME_YOKLAMA_SN", 0.01),
                   patch.object(app, "_kuyruk", lambda: _SahteKuyruk()),
                   patch.object(app, "_bildir", lambda *a, **k: None),
                   patch.dict(os.environ, {g.DENEME_DEGISKENI: ""})]
        for y in yamalar:
            y.start()
            self.addCleanup(y.stop)
        self.gu = gu

    def _yeni(self, **kw):
        return g.Denetim("yeni", "1.4.4", "1.4.5", "https://github.com/hamarat52/sesver/releases/tag/v1.4.5",
                         kurulum=_kurulum(), **kw)

    def test_mac_linux_gelistiricide_dugme_yok(self):
        app = self.app
        bilgi = g.YeniSurum("1.4.5", g.RELEASES_URL, _kurulum())
        with patch.object(app.guncelleme, "sonuc", return_value=bilgi), \
                patch.object(gk, "_UYGUNLUK", ["platform"]):
            serit, kart, go = app._guncelleme_bildirimi("tr")()
        self.assertFalse(go["visible"])
        self.assertNotIn("data-sv-guncelle", serit["value"])
        self.assertIn("Release sayfası", serit["value"])
        with patch.object(app.guncelleme, "elle_denetle", return_value=self._yeni()), \
                patch.object(gk, "_UYGUNLUK", ["gelistirici"]):
            son = list(app._update_check_now_ui("tr")())[-1]
        self.assertFalse(son[2]["visible"])
        self.assertNotIn("Şimdi güncelle", son[1]["value"])
        with patch.object(gk, "_UYGUNLUK", ["platform"]):
            adimlar = list(app._guncelle_ui("tr")())
        self.assertEqual(len(adimlar), 1)
        self.assertFalse(adimlar[0][0]["visible"])
        self.assertEqual(self.kurulan, [])

    def test_windows_kurulumunda_dugme_gorunur(self):
        app = self.app
        bilgi = g.YeniSurum("1.4.5", g.RELEASES_URL, _kurulum())
        with patch.object(app.guncelleme, "sonuc", return_value=bilgi), patch.object(gk, "_UYGUNLUK", [""]), \
                patch.object(g.sys, "platform", "win32"):
            serit, kart, go = app._guncelleme_bildirimi("tr")()
        self.assertTrue(go["visible"])
        self.assertIn("data-sv-guncelle", serit["value"])
        self.assertNotIn("data-sv-guncelle", kart["value"])  # kartta asıl düğme var
        with patch.object(app.guncelleme, "sonuc", return_value=g.YeniSurum("1.4.5", g.RELEASES_URL)), \
                patch.object(gk, "_UYGUNLUK", [""]):
            self.assertFalse(app._guncelleme_bildirimi("tr")()[2]["visible"])  # kurulum bilgisi yok

    def test_tam_akis_indir_dogrula_kur(self):
        app = self.app
        with patch.object(gk, "_UYGUNLUK", [""]), patch.object(app.guncelleme, "elle_denetle",
                                                                return_value=self._yeni()):
            adimlar = list(app._guncelle_ui("tr")())
        ilerleme = [a[1]["value"] for a in adimlar if isinstance(a[1], dict) and a[1].get("value")]
        self.assertIn('data-sv-durum="denetleniyor"', ilerleme[0])
        self.assertTrue(any('data-sv-durum="kuruluyor"' in m for m in ilerleme))
        self.assertEqual(self.kurulan, ["kur"])
        self.assertEqual((self.klasor / "SesVer-Kurulum-1.4.5.exe").read_bytes(), VERI)

    def test_sha_tutmazsa_calistirilmaz_ve_hata_iletisi(self):
        app = self.app
        self.gu._indir = lambda k, h, i, il: gk.indir(k, h, i, il, ac=_acici(veri=VERI[::-1]))
        with patch.object(gk, "_UYGUNLUK", [""]), patch.object(app.guncelleme, "elle_denetle",
                                                                return_value=self._yeni()):
            son = list(app._guncelle_ui("tr")())[-1]
        self.assertEqual(self.kurulan, [])
        self.assertIn('data-sv-neden="dogrulama"', son[3]["value"])
        self.assertIn("Release sayfası", son[3]["value"])
        self.assertTrue(son[0]["visible"])  # yeniden denenebilir
        self.assertEqual(list(self.klasor.iterdir()), [])

    def test_ag_yoksa_ileti_ve_release_baglantisi(self):
        app = self.app
        with patch.object(gk, "_UYGUNLUK", [""]), patch.object(
                app.guncelleme, "elle_denetle", return_value=g.Denetim("hata", "1.4.4", neden="internet")):
            son = list(app._guncelle_ui("tr")())[-1]
        self.assertIn("İnternete bağlanılamadı.", son[3]["value"])
        self.assertIn(g.RELEASES_URL, son[3]["value"])
        self.assertEqual(self.kurulan, [])
        self.gu._indir = lambda k, h, i, il: gk.indir(
            k, h, i, il, ac=_acici(hata=urllib.error.URLError(OSError("ağ yok"))))
        with patch.object(gk, "_UYGUNLUK", [""]), patch.object(app.guncelleme, "elle_denetle",
                                                                return_value=self._yeni()):
            son = list(app._guncelle_ui("tr")())[-1]
        self.assertIn('data-sv-neden="internet"', son[3]["value"])
        self.assertEqual(self.kurulan, [])

    def test_kuyrukta_is_varken_once_sorulur(self):
        app = self.app
        for kuyruk_, beklenen in ((_SahteKuyruk(bekliyor=2), "Kuyrukta 2 üretim var."),
                                  (_SahteKuyruk(uretiliyor=1, calisiyor=True), "Kuyrukta 1 üretim var."),
                                  (_SahteKuyruk(elle=1, calisiyor=True), "Şu anda bir ses üretiliyor")):
            with self.subTest(beklenen=beklenen), patch.object(gk, "_UYGUNLUK", [""]), \
                    patch.object(app, "_kuyruk", lambda k=kuyruk_: k), \
                    patch.object(app.guncelleme, "elle_denetle", side_effect=AssertionError("ağ çağrıldı")):
                adimlar = list(app._guncelle_ui("tr")())
            self.assertEqual(len(adimlar), 1)
            self.assertTrue(adimlar[0][4]["visible"])        # açılır pencere
            self.assertIn(beklenen, adimlar[0][5])
            self.assertEqual(self.gu.anlik()["asama"], "bos")  # indirme başlamadı
        # Kullanıcı "Kapat ve güncelle" derse akış sürer.
        with patch.object(gk, "_UYGUNLUK", [""]), patch.object(app, "_kuyruk", lambda: _SahteKuyruk(bekliyor=2)), \
                patch.object(app.guncelleme, "elle_denetle", return_value=self._yeni()):
            list(app._guncelle_ui("tr", onayli=True)())
        self.assertEqual(self.kurulan, ["kur"])

    def test_elle_uretim_suruyorsa_model_kilidi(self):
        app = self.app
        with app._model_lock:
            self.assertEqual(app._guncelleme_engeli(), (0, True))
        self.assertEqual(app._guncelleme_engeli(), (0, False))

    def test_hizlandirma_kurulumu_surerken_guncellenmez(self):
        app = self.app
        with patch.object(gk, "_UYGUNLUK", [""]), patch.dict(app._accel, {"busy": True}):
            son = list(app._guncelle_ui("tr")())[-1]
        self.assertIn('data-sv-neden="mesgul"', son[3]["value"])

    def test_her_sayfada_dugme_gizli_baslar(self):
        app = self.app
        with patch.object(g.urllib.request, "urlopen", side_effect=AssertionError("ağ çağrıldı")):
            demo = app.build_app()
        comps = demo.config["components"]
        go = {c["id"]: c["props"] for c in comps if c["props"].get("elem_id") == "sv-update-go"}
        self.assertEqual(len(go), 11)
        self.assertTrue(all(p["visible"] is False for p in go.values()))
        self.assertIn("Şimdi güncelle", [p["value"] for p in go.values()])
        olaylar = [f for f in demo.fns.values() if any(t_[0] in go and t_[1] == "click" for t_ in f.targets)]
        self.assertEqual(len(olaylar), 11)
        for f in olaylar:
            self.assertEqual(f.trigger_mode, "once")
            self.assertEqual(f.concurrency_id, "sv-guncelleme-kur")


if __name__ == "__main__":
    unittest.main()
