"""PyTorch tanı ve onarım (onarim.py, 1.4.6). Gerçek pip çalışır; torch yerine birkaç KB'lık sahte
tekerlekler, internet yerine yerel klasör kullanılır. Windows DLL davranışı burada sınanamaz: gerçek
PyTorch ile bozma/onarma .github/workflows/windows-installer.yml'dedir.
"""
import base64
import contextlib
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import onarim  # noqa: E402

INIT = """import os
_lib = os.path.join(os.path.dirname(__file__), "lib")
for _ad in sorted(os.listdir(_lib)):  # Windows'taki _load_dll_libraries gibi: klasördeki HER dosya yüklenir
    if open(os.path.join(_lib, _ad)).read() != __BUILD__ + _ad:
        raise OSError(f'[WinError 126] Error loading "{os.path.join(_lib, _ad)}" or one of its dependencies.')
if not os.path.exists(os.path.join(_lib, "c10.dll")):
    raise OSError('[WinError 126] Error loading "c10.dll" or one of its dependencies.')
__version__ = __VERSION__
class _T:
    def sum(self): return self
    def item(self): return 2.0
def ones(n): return _T()
"""


def tekerlek(klasor, ad, surum, dosyalar):
    di = f"{ad}-{surum}.dist-info"
    icerik = dict(dosyalar)
    icerik[f"{di}/METADATA"] = f"Metadata-Version: 2.1\nName: {ad}\nVersion: {surum}\n"
    icerik[f"{di}/WHEEL"] = "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    kayit = io.StringIO()
    w = csv.writer(kayit, lineterminator="\n")
    for yol, v in icerik.items():
        oz = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
        w.writerow([yol, f"sha256={oz}", len(v.encode())])
    w.writerow([f"{di}/RECORD", "", ""])
    dosya = Path(klasor) / f"{ad}-{surum}-py3-none-any.whl"
    with zipfile.ZipFile(dosya, "w") as z:
        for yol, v in icerik.items():
            z.writestr(yol, v)
        z.writestr(f"{di}/RECORD", kayit.getvalue())
    return dosya


def torch_tekerlegi(klasor, surum, dllar, bozuk=False):
    derleme = "x" if bozuk else surum
    init = INIT.replace("__BUILD__", repr(surum)).replace("__VERSION__", repr(surum))
    return tekerlek(klasor, "torch", surum, {
        "torch/__init__.py": init, **{f"torch/lib/{d}": derleme + d for d in dllar}})


class YoklaTests(unittest.TestCase):
    def sonuc(self, stdout="", kod=0, hata=None):
        def calistir(*a, **k):
            if hata:
                raise hata
            return SimpleNamespace(stdout=stdout, returncode=kod)
        return onarim.yokla(calistir=calistir)[0]

    def test_yalniz_gorulen_acilma_hatasi_bozuk_sayilir(self):
        j = json.dumps
        self.assertEqual(self.sonuc(j({"surum": "2.14.1+cu126"})), onarim.SAGLAM)
        self.assertEqual(self.sonuc(j({"hata": 'OSError: [WinError 126] Error loading "x\\torch\\lib\\caffe2_nvrtc.dll"'})),
                         onarim.BOZUK)
        self.assertEqual(self.sonuc(j({"hata": "ModuleNotFoundError: No module named 'torch'"})), onarim.BOZUK)
        self.assertEqual(self.sonuc("", kod=-1073741819), onarim.BOZUK)  # erişim ihlali: yarım DLL
        # Bellek, zaman aşımı, başlatılamayan süreç: gigabaytlarca indirme önerilmez.
        self.assertEqual(self.sonuc(j({"hata": "OSError: [WinError 1455] The paging file is too small"})), onarim.BELLEK)
        self.assertEqual(self.sonuc(hata=subprocess.TimeoutExpired("x", 1)), onarim.BILINMIYOR)
        self.assertEqual(self.sonuc(hata=PermissionError()), onarim.BILINMIYOR)
        self.assertEqual(self.sonuc(""), onarim.BILINMIYOR)

    def test_vc_eksikligi_ayri(self):
        cikti = "Microsoft Visual C++ Redistributable is not installed, this may lead to the DLL load failure.\n"
        self.assertEqual(self.sonuc(cikti + json.dumps({"hata": "OSError: [WinError 126] x"})), onarim.VC_EKSIK)


class _Ortam(unittest.TestCase):
    """site-packages + kilit klasörü geçici; pip gerçek, indeks yerel klasör."""

    @classmethod
    def setUpClass(cls):
        cls._t = tempfile.TemporaryDirectory()
        cls.kok = Path(cls._t.name).resolve()
        subprocess.run([sys.executable, "-m", "venv", str(cls.kok / "v")], check=True)
        cls.py = str(cls.kok / "v" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        cls.site = Path(subprocess.run([cls.py, "-c", "import sysconfig;print(sysconfig.get_paths()['platlib'])"],
                                       capture_output=True, text=True, check=True).stdout.strip())
        # Gerçekteki gibi iki ayrı "indeks": torch==2.0, 2.0+cu126'yı da karşılar.
        pypi, cu126 = cls.kok / "pypi", cls.kok / "cu126"
        pypi.mkdir()
        cu126.mkdir()
        cls.cpu = torch_tekerlegi(pypi, "2.0", ["c10.dll"])
        cls.cuda = torch_tekerlegi(cu126, "2.0+cu126", ["c10.dll", "caffe2_nvrtc.dll"])
        cls.audio = tekerlek(pypi, "torchaudio", "1.0", {"torchaudio/__init__.py": ""})
        cls.audio_cuda = tekerlek(cu126, "torchaudio", "1.0+cu126", {"torchaudio/__init__.py": ""})

    @classmethod
    def tearDownClass(cls):
        cls._t.cleanup()

    def setUp(self):
        self.onek = self.kok / "v"
        onarim.torch_kaldir(self.site)
        onarim.artiklari_temizle(self.site, self.onek)
        for ad in (onarim.DAMGA_AD, onarim.GPU_ISARET_AD):
            (self.onek / ad).unlink(missing_ok=True)
        self.kilit = self.kok / "kilit"
        self.kilit.mkdir(exist_ok=True)
        self.kilit_yaz("torch-pypi.txt", ("torch==2.0", self.cpu), ("torchaudio==1.0", self.audio))
        self.kilit_yaz("torch-cu126.txt", ("torch==2.0+cu126", self.cuda), ("torchaudio==1.0+cu126", self.audio_cuda))
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PIP_")}
        env.update(PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull)
        yamalar = (mock.patch.object(onarim, "ROOT", self.kok), mock.patch.dict(os.environ, env, clear=True),
                   mock.patch.object(onarim.sys, "executable", self.py),
                   # Denemelik venv'in pip'i eski olabilir; uygulamada sürüm ve pip aynı Python'dandır.
                   mock.patch.object(onarim, "_ilerleme_bayragi", return_value=[]))
        for y in yamalar:
            y.start()
            self.addCleanup(y.stop)

    def kilit_yaz(self, ad, *satirlar):
        depo = self.cuda.parent if "cu126" in ad else self.cpu.parent
        (self.kilit / ad).write_text(f"--find-links {depo}\n" + "".join(
            f"{g} \\\n    --hash=sha256:{oz if isinstance(oz, str) else hashlib.sha256(oz.read_bytes()).hexdigest()}\n"
            for g, oz in satirlar), encoding="utf-8")

    def pip(self, *a):
        return subprocess.run([self.py, "-m", "pip", "--disable-pip-version-check", *map(str, a)], capture_output=True,
                              text=True)

    def kur(self, *tekerlekler):
        r = self.pip("install", "--no-deps", "--force-reinstall", *tekerlekler)
        self.assertEqual(r.returncode, 0, r.stderr)

    def yokla(self):
        return onarim.yokla(self.py)

    def onar(self, etiket, **k):
        return onarim.onar(etiket, site=self.site, onek=self.onek, yoklayici=k.pop("yoklayici", self.yokla), bekle=0,
                           bos_gb=k.pop("bos_gb", lambda p: 100.0), **k)

    def agac(self):
        return {p.relative_to(self.site).as_posix(): p.read_bytes() for p in sorted(self.site.rglob("*"))
                if p.is_file() and "torch" in p.relative_to(self.site).parts[0] and "__pycache__" not in p.parts}


class OnarTests(_Ortam):
    def test_kaydi_duran_dosyasi_eksik_torch_onarilir(self):
        """Ölçüt A2: sürüm kaydı yerinde, DLL silinmiş. Düz pip kurulumu düzeltmez, onarım düzeltir."""
        self.kur(self.cuda, self.audio_cuda)
        (self.site / "torch/lib/c10.dll").unlink()
        self.assertEqual(self.yokla()[0], onarim.BOZUK)
        r = self.pip("install", "--no-deps", "--require-hashes", "-r", self.kilit / "torch-cu126.txt")
        self.assertIn("already satisfied", r.stdout)
        self.assertEqual(self.yokla()[0], onarim.BOZUK)

        self.assertEqual(onarim.onarim_etiketi(self.site, self.onek), "cu126")
        asamalar = []
        self.assertEqual(self.onar("cu126", bildir=lambda **k: asamalar.append(k["asama"])), "2.0+cu126")
        self.assertEqual(self.yokla(), (onarim.SAGLAM, "2.0+cu126"))
        self.assertEqual(list(dict.fromkeys(asamalar)), ["indiriliyor", "kuruluyor", "sinaniyor"])
        self.assertFalse((self.onek / onarim.GECICI_AD).exists(), "indirilen dosya geride kalmamalı")

    def test_sahipsiz_cuda_dllleri_de_temizlenir(self):
        """Yarım CUDA + üstüne CPU: pip'in --force-reinstall'ı bile artık DLL'yi bırakır (rapordaki belirti)."""
        self.kur(self.cpu, self.audio)
        (self.site / "torch/lib/caffe2_nvrtc.dll").write_text("yarim")
        self.kur(self.cpu)
        self.assertEqual(self.yokla()[0], onarim.BOZUK)
        self.assertIn("caffe2_nvrtc.dll", self.yokla()[1])
        self.assertEqual(self.onar(onarim.CPU), "2.0")
        self.assertFalse((self.site / "torch/lib/caffe2_nvrtc.dll").exists())

    def test_yer_yoksa_hicbir_sey_indirilmez_ve_dokunulmaz(self):
        self.kur(self.cuda, self.audio_cuda)
        (self.site / "torch/lib/c10.dll").unlink()
        once = self.agac()
        with mock.patch.object(onarim, "_pip", side_effect=AssertionError("indirme başladı")), \
                self.assertRaises(onarim.OnarimHatasi) as ctx:
            self.onar("cu126", bos_gb=lambda p: 3.7)
        self.assertEqual((ctx.exception.kod, ctx.exception.gereken, ctx.exception.bos), ("disk", 7.0, 3.7))
        self.assertEqual(self.agac(), once)

    def test_ozet_tutmazsa_kurulmaz(self):
        """Ölçüt A6."""
        self.kur(self.cpu, self.audio)
        once = self.agac()
        self.kilit_yaz("torch-cu126.txt", ("torch==2.0+cu126", "0" * 64), ("torchaudio==1.0+cu126", self.audio_cuda))
        with self.assertRaises(onarim.OnarimHatasi) as ctx:
            self.onar("cu126")
        self.assertEqual(ctx.exception.kod, "dogrulama")
        self.assertEqual(self.agac(), once)

    def test_kilitsiz_satir_ve_kilitsiz_etiket_kurulmaz(self):
        (self.kilit / "torch-cu126.txt").write_text(
            f"--find-links {self.cuda.parent}\ntorch==2.0+cu126\ntorchaudio==1.0+cu126\n", encoding="utf-8")
        with self.assertRaises(onarim.OnarimHatasi) as ctx:
            self.onar("cu126")
        self.assertEqual(ctx.exception.kod, "dogrulama")
        with self.assertRaises(onarim.OnarimHatasi) as ctx:
            self.onar("rocm7.2")
        self.assertEqual(ctx.exception.kod, "kilit_yok")

    def test_kurulum_patlarsa_eski_torch_geri_gelir(self):
        self.kur(self.cpu, self.audio)
        once = self.agac()
        asil = onarim._pip

        def pip(args, *a, **k):
            if args[0] == "install":
                (self.site / "torch").mkdir()
                (self.site / "torch/yarim").write_text("x")
                raise onarim.OnarimHatasi("disk", "No space left on device")
            return asil(args, *a, **k)
        with mock.patch.object(onarim, "_pip", side_effect=pip), self.assertRaises(onarim.OnarimHatasi):
            self.onar("cu126")
        self.assertEqual(self.agac(), once)
        self.assertEqual(self.yokla()[0], onarim.SAGLAM)

    def test_yeni_surum_acilmazsa_calisan_eski_surum_kalir(self):
        self.kur(self.cpu, self.audio)
        with self.assertRaises(onarim.OnarimHatasi) as ctx:
            self.onar("cu126", yoklayici=lambda: (onarim.BOZUK, "OSError: x"))
        self.assertEqual(ctx.exception.kod, "acilmiyor")
        self.assertEqual(self.yokla(), (onarim.SAGLAM, "2.0"))

    def test_tasima_yarida_kalirsa_tasinmayanlara_dokunulmaz(self):
        self.kur(self.cpu, self.audio)
        once = self.agac()
        asil = os.rename

        def rename(a, b):
            if Path(a).name.startswith("torchaudio") and onarim.GECICI_AD in str(b):
                raise PermissionError(13, "in use")
            asil(a, b)
        with mock.patch.object(onarim.os, "rename", rename), self.assertRaises(onarim.OnarimHatasi) as ctx:
            self.onar(onarim.CPU)
        self.assertEqual(ctx.exception.kod, "kilitli")
        self.assertEqual(self.agac(), once)

    def test_surec_olurse_sonraki_acilis_geri_alir(self):
        """Ölçüt A5: taşıma/kurulum arasında kapanan SesVer; sonraki açılış eski torch'u geri koyar."""
        self.kur(self.cpu, self.audio)
        once = self.agac()
        eski = self.onek / onarim.GECICI_AD / "eski"
        eski.mkdir(parents=True)
        for yol in onarim._torch_yollari(self.site):
            os.rename(yol, eski / yol.name)
        (self.site / "torch/lib").mkdir(parents=True)
        (self.site / "torch/lib/caffe2_nvrtc.dll").write_text("yarim")
        self.assertEqual(onarim.kayitli_surum(self.site, self.onek), "2.0")
        sonuc, _ = onarim.denetle(site=self.site, onek=self.onek, yoklayici=self.yokla)
        self.assertEqual(sonuc, onarim.SAGLAM)
        self.assertEqual(self.agac(), once)
        self.assertFalse((self.onek / onarim.GECICI_AD).exists())

    def yedek(self):
        return sorted(p.name for p in (self.onek / onarim.GECICI_AD / "eski").glob("*"))

    @contextlib.contextmanager
    def geri_konamaz(self, *adlar):
        """Virüs tarayıcısı: yedekteki parça (ad verilmezse hiçbiri) geri taşınamıyor."""
        asil = os.rename

        def rename(a, b):
            if Path(a).parent.name == "eski" and Path(b).parent == self.site and (not adlar or Path(a).name in adlar):
                raise PermissionError(13, "in use")
            asil(a, b)
        with mock.patch.object(onarim.os, "rename", rename), mock.patch.object(onarim.time, "sleep"):
            yield

    def acilis(self, yoklayici=None):
        return onarim.denetle(site=self.site, onek=self.onek, yoklayici=yoklayici or self.yokla)[0]

    def eski_geri_geldi(self, once):
        self.assertEqual(self.acilis(), onarim.SAGLAM)
        self.assertEqual(self.agac(), once)
        self.assertFalse((self.onek / onarim.GECICI_AD).exists())

    def test_torch_geri_tasinamazsa_yedek_silinmez(self):
        """N10a: kart sürümü açılmadı, yalnız `torch` klasörü geri taşınamıyor."""
        self.kur(self.cpu, self.audio)
        once = self.agac()
        with self.geri_konamaz("torch"):
            with self.assertRaises(onarim.OnarimHatasi) as ctx:
                self.onar("cu126", yoklayici=lambda: (onarim.BOZUK, "OSError: x"))
            self.assertEqual(ctx.exception.kod, "acilmiyor")
            self.assertIn("torch", self.yedek())
            self.assertEqual(onarim.kayitli_surum(self.site, self.onek), "2.0")
            # Engel sürerken yeni onarım: indirme başlamaz, yedeğe dokunulmaz.
            with mock.patch.object(onarim, "_pip", side_effect=AssertionError("indirme başladı")), \
                    self.assertRaises(onarim.OnarimHatasi) as ctx:
                self.onar("cu126")
            self.assertEqual(ctx.exception.kod, "kilitli")
            self.assertEqual(self.acilis(), onarim.BOZUK)
            self.assertIn("torch", self.yedek())
        self.eski_geri_geldi(once)

    def test_acilista_hicbir_sey_tasinamazsa_yedek_silinmez(self):
        """N10b: onarım ortasında kapanan SesVer; sonraki açılışta bütün taşımalar engelli."""
        self.kur(self.cpu, self.audio)
        once = self.agac()
        eski = self.onek / onarim.GECICI_AD / "eski"
        eski.mkdir(parents=True)
        for yol in onarim._torch_yollari(self.site):
            os.rename(yol, eski / yol.name)
        hepsi = self.yedek()
        with self.geri_konamaz():
            self.assertEqual(self.acilis(), onarim.BOZUK)
            self.assertEqual(self.yedek(), hepsi)
            self.assertEqual(onarim.kayitli_surum(self.site, self.onek), "2.0")
        self.eski_geri_geldi(once)

    def test_hangi_parca_takilirsa_takilsin_sonra_geri_gelir(self):
        """N10: klasörlerin ve sürüm kayıtlarının her biri; kurulum hatasında ve yarım kalan taşımada."""
        def pip(args, *a, **k):
            if args[0] == "install":  # tamamlanmış ama açılmayan yeni kopya
                for ad in ("torch", "torchaudio"):
                    (self.site / ad).mkdir()
                    kayit = self.site / f"{ad}-9.0.dist-info"
                    kayit.mkdir()
                    (kayit / "RECORD").write_text("")
        self.kur(self.cpu, self.audio)
        for ad in ("torchgen", "functorch"):
            (self.site / ad).mkdir()
            (self.site / ad / "__init__.py").write_text("")
        once = self.agac()
        adlar = [y.name for y in onarim._torch_yollari(self.site)]
        self.assertEqual(len(adlar), 6)
        asil = onarim._tasi
        for takilan in adlar:
            for alinamayan in (None, *adlar):  # None: hepsi kenara alındı, kurulum olmadı
                def tasi(a, b, **k):
                    if Path(b).parent.name == "eski" and Path(a).name == alinamayan:
                        raise PermissionError(13, "in use")
                    asil(a, b, **k)
                with self.subTest(takilan=takilan, alinamayan=alinamayan):
                    with self.geri_konamaz(takilan), mock.patch.object(onarim, "_pip", side_effect=pip), \
                            mock.patch.object(onarim, "_tasi", tasi), self.assertRaises(onarim.OnarimHatasi):
                        self.onar("cu126", yoklayici=lambda: (onarim.BOZUK, "OSError: x"))
                    self.acilis(lambda: (onarim.SAGLAM, "2.0"))
                    self.assertEqual(self.agac(), once)
                    self.assertFalse((self.onek / onarim.GECICI_AD).exists())

    def test_acilmayan_yeni_kopya_silinemezse_de_yedek_durur(self):
        self.kur(self.cpu, self.audio)
        once = self.agac()
        asil = onarim._sil
        with mock.patch.object(onarim, "_sil", lambda y: None if y.parent == self.site else asil(y)), \
                mock.patch.object(onarim.time, "sleep"), self.assertRaises(onarim.OnarimHatasi):
            self.onar("cu126", yoklayici=lambda: (onarim.BOZUK, "OSError: x"))
        self.assertIn("torch", self.yedek())
        self.assertEqual(self.acilis(lambda: (onarim.BOZUK, "x")), onarim.BOZUK)
        self.eski_geri_geldi(once)

    def test_acildigi_gorulmeyen_yeni_surumde_yedek_sonuc_belli_olana_dek_durur(self):
        for sonuc in (onarim.SAGLAM, onarim.BOZUK):
            with self.subTest(sonuc):
                onarim.torch_kaldir(self.site)
                self.kur(self.cpu, self.audio)
                once = self.agac()
                with self.assertRaises(onarim.OnarimHatasi) as ctx:
                    self.onar("cu126", yoklayici=lambda: (onarim.BILINMIYOR, "x"))
                self.assertEqual(ctx.exception.kod, "sinanamadi")
                self.assertFalse((self.onek / onarim.GECICI_AD / "indir").exists())
                self.assertEqual(self.acilis(lambda: (onarim.BILINMIYOR, "x")), onarim.BILINMIYOR)
                self.assertIn("torch", self.yedek())
                if sonuc == onarim.BOZUK:
                    (self.site / "torch/lib/c10.dll").unlink()
                    self.eski_geri_geldi(once)
                else:
                    self.assertEqual(self.acilis(), onarim.SAGLAM)
                    self.assertEqual(onarim.kayitli_surum(self.site, self.onek), "2.0+cu126")
                    self.assertFalse((self.onek / onarim.GECICI_AD).exists(), "yedek diskte kalmamalı")

    def test_ikinci_pencere_suren_onarima_dokunmaz(self):
        self.kur(self.cpu, self.audio)
        gecici = self.onek / onarim.GECICI_AD / "indir"
        gecici.mkdir(parents=True)
        with onarim._tek_onarim(self.onek):
            onarim.denetle(site=self.site, onek=self.onek, yoklayici=self.yokla)
            self.assertTrue(gecici.is_dir())
            with self.assertRaises(onarim.OnarimHatasi) as ctx:
                self.onar(onarim.CPU)
        self.assertEqual(ctx.exception.kod, "suruyor")

    def test_saglam_kurulum_bir_kez_sinanir_dosya_degisince_yeniden(self):
        """Ölçüt B8/B15: sağlam kurulumda gereksiz iş yok."""
        self.kur(self.cpu, self.audio)
        cagri = []

        def yoklayici():
            cagri.append(1)
            return self.yokla()

        def denetle():
            return onarim.denetle(site=self.site, onek=self.onek, yoklayici=yoklayici)[0]
        self.assertEqual([denetle(), denetle(), len(cagri)], [onarim.SAGLAM, onarim.SAGLAM, 1])
        (self.site / "torch/lib/c10.dll").unlink()
        self.assertEqual([denetle(), len(cagri)], [onarim.BOZUK, 2])

    def test_etiket_kurulu_derlemeden_yoksa_karttan(self):
        e = onarim.onarim_etiketi
        self.assertEqual(e(self.site, self.onek, lambda: "cu126"), "cu126")  # kayıt yok
        self.assertEqual(e(self.site, self.onek, lambda: None), onarim.CPU)
        self.assertEqual(e(self.site, self.onek, lambda: "rocm7.2"), onarim.CPU)  # kilidi yok
        self.kur(self.cpu)
        self.assertEqual(e(self.site, self.onek, lambda: self.fail("donanım taraması gereksiz")), onarim.CPU)

    def test_yalniz_torch_artiklari_silinir(self):
        for ad in ("~orch", "~-rch", "~umpy", "numpy"):
            (self.site / ad).mkdir()
        onarim.artiklari_temizle(self.site, self.onek)
        kalan = sorted(p.name for p in self.site.glob("*") if p.name in ("~orch", "~umpy", "numpy"))
        self.assertEqual(kalan, ["numpy", "~umpy"])


class CliTests(_Ortam):
    def cli(self, *a, sonuc=None, bos=100.0):
        ek = [mock.patch.object(onarim, "denetle", return_value=(sonuc, "x"))] if sonuc else []
        cikti = io.StringIO()
        with contextlib.ExitStack() as st, contextlib.redirect_stdout(cikti):
            for y in (mock.patch.object(onarim, "site_dizini", return_value=self.site),
                      mock.patch.object(onarim, "_onek", return_value=self.onek),
                      mock.patch.object(onarim.hiz, "free_gb", return_value=bos), *ek):
                st.enter_context(y)
            return onarim._cli(list(a)), cikti.getvalue()

    def test_dogrula_cikis_kodlari(self):
        for sonuc, kod in ((onarim.SAGLAM, 0), (onarim.BILINMIYOR, 0), (onarim.BELLEK, 0), (onarim.BOZUK, 4),
                           (onarim.VC_EKSIK, 4)):
            self.assertEqual(self.cli("--dogrula", sonuc=sonuc)[0], kod, sonuc)

    def test_saglamken_onar_bir_sey_indirmez(self):
        with mock.patch.object(onarim, "onar", side_effect=AssertionError("indirme")):
            self.assertEqual(self.cli("--onar", sonuc=onarim.SAGLAM)[0], 0)
            self.assertEqual(self.cli("--onar", sonuc=onarim.VC_EKSIK)[0], 4)

    def test_disk_yeter(self):
        self.assertEqual(self.cli("--disk-yeter", "cu126")[0], 0)
        kod, metin = self.cli("--disk-yeter", "cu126", bos=3.7)
        self.assertEqual(kod, 3)
        self.assertIn("en az 7 GB gerekir, 3.7 GB bos", metin)
        metin.encode("ascii")

    def test_zaten_kurulu_derleme_icin_yer_aranmaz(self):
        """Yarıda kalan kurulum az yerle sürerken çalışan ekran kartı sürümü işlemciye düşürülmez."""
        self.kur(self.cuda, self.audio_cuda)
        self.assertEqual(self.cli("--disk-yeter", "cu126", bos=3.7)[0], 0)
        self.assertEqual(self.cli("--disk-yeter", "cu128", bos=3.7)[0], 3)
        next(self.site.glob("torch-*.dist-info/RECORD")).unlink()  # kurulumu bitmemiş
        self.assertEqual(self.cli("--disk-yeter", "cu126", bos=3.7)[0], 3)

    def test_onar_ekran_karti_olmazsa_islemciye_gecer(self):
        """Ölçüt A4 (başlatıcı): ekran kartı sürümü kurulamaz, işlemci sürümü kurulur."""
        cagrilar = []

        def onar(etiket, bildir):
            cagrilar.append(etiket)
            if etiket != onarim.CPU:
                raise onarim.OnarimHatasi("acilmiyor")
            return "2.0"
        with mock.patch.object(onarim, "onar", side_effect=onar), \
                mock.patch.object(onarim, "onarim_etiketi", return_value="cu126"):
            self.assertEqual(self.cli("--onar", sonuc=onarim.BOZUK)[0], 0)
        self.assertEqual(cagrilar, ["cu126", onarim.CPU])
        self.assertTrue((self.onek / onarim.GPU_ISARET_AD).is_file())

    def test_kart_duzeltmesi_calisan_surumu_bozmaz(self):
        # N11: 3 yalnız indirme hiç başlamadıysa; disk indirirken dolduysa başarısız denemedir.
        for hata, cikis in ((onarim.OnarimHatasi("disk", gereken=7.0, bos=3.0), 3),
                            (onarim.OnarimHatasi("disk", "No space left on device"), 5), (onarim.OnarimHatasi("ag"), 5)):
            with mock.patch.object(onarim, "onar", side_effect=hata) as m:
                self.assertEqual(self.cli("--onar", "cu126", sonuc=onarim.SAGLAM)[0], cikis)
            self.assertEqual(m.call_count, 1)  # çalışan CPU sürümü varken yeniden indirilmez

    def test_bilinmeyen_komut(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.cli("--onar", "cu999")[0], 2)
            self.assertEqual(self.cli()[0], 2)


class OnariciTests(unittest.TestCase):
    def onarici(self, sonuc=(onarim.BOZUK, "x"), onar=None, etiket="cu126", bos=100.0, **k):
        return onarim.Onarici(denetleyici=lambda zorla=False: sonuc, onarici=onar or (lambda e, b: "2.0"),
                              etiketci=lambda: etiket, bos_gb=lambda p: bos, denendi=k.pop("denendi", lambda: False),
                              kilitli=k.pop("kilitli", lambda: False))

    def bitir(self, o):
        o._is.join(10)
        return o.anlik()

    def test_basarili_onarim_ve_yeniden_baslatma(self):
        for denendi in (False, True):
            o = self.onarici(denendi=lambda d=denendi: d)
            o.baslat()
            self.assertEqual(self.bitir(o)["durum"], onarim.BOZUK)
            self.assertTrue(o.onar())
            d = self.bitir(o)
            self.assertEqual((d["durum"], d["yeniden_baslat"], d["islemci"]), (onarim.ONARILDI, denendi, False))

    def test_basarisizlikta_islemci_onerilir_ve_gecilir(self):
        def onar(etiket, bildir):
            if etiket != onarim.CPU:
                raise onarim.OnarimHatasi("disk", gereken=7.0, bos=3.7)
            return "2.0"
        o = self.onarici(onar=onar, bos=3.7)
        o.denetle_simdi()
        o.onar()
        d = self.bitir(o)
        self.assertEqual((d["durum"], d["hata"], d["gereken"], d["bos"], d["islemci_sun"]),
                         (onarim.BOZUK, "disk", 7.0, 3.7, True))
        with mock.patch.object(onarim, "islemciye_gecildi") as isaret:
            o.onar(islemci=True)
            d = self.bitir(o)
        self.assertEqual((d["durum"], d["islemci"]), (onarim.ONARILDI, True))
        isaret.assert_called_once()

    def test_islemciye_de_yer_yoksa_onerilmez(self):
        def onar(e, b):
            raise onarim.OnarimHatasi("disk", gereken=7.0, bos=0.4)
        o = self.onarici(onar=onar, bos=0.4)
        o.denetle_simdi()
        o.onar()
        self.assertFalse(self.bitir(o)["islemci_sun"])

    def test_dosyalar_kilitliyse_ve_saglamken_onarim_baslamaz(self):
        o = self.onarici(kilitli=lambda: True)
        self.assertTrue(o.denetle_simdi())
        self.assertFalse(o.onar())
        o = self.onarici(sonuc=(onarim.SAGLAM, "2.0"))
        self.assertFalse(o.denetle_simdi())
        self.assertFalse(o.onar())

    def test_iki_tiklama_tek_onarim_ve_beklenmeyen_hata(self):
        devam, sayi = threading.Event(), []

        def onar(e, b):
            sayi.append(e)
            devam.wait(10)
            raise RuntimeError("beklenmeyen")
        o = self.onarici(onar=onar)
        o.denetle_simdi()
        self.assertTrue(o.onar())
        self.assertFalse(o.onar())
        self.assertTrue(o.suruyor())
        devam.set()
        d = self.bitir(o)
        self.assertEqual((d["durum"], d["hata"], len(sayi)), (onarim.BOZUK, "kurulum", 1))

    def test_denetim_patlarsa_uretim_engellenmez(self):
        o = onarim.Onarici(denetleyici=mock.Mock(side_effect=RuntimeError("x")))
        self.assertFalse(o.denetle_simdi())
        self.assertEqual(o.anlik()["durum"], onarim.BILINMIYOR)


class ModulTests(unittest.TestCase):
    def test_torch_ice_aktarilmaz_ve_boyutlar_kilitlerle_ayni(self):
        r = subprocess.run([sys.executable, "-c", "import sys, onarim; print('torch' in sys.modules)"], cwd=ROOT,
                           capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "False", r.stderr)
        for etiket in onarim.BOYUT:
            self.assertTrue(onarim.kilit_yolu(etiket).is_file(), etiket)

    def test_pip_hata_siniflari(self):
        for metin, kod in (("THESE PACKAGES DO NOT MATCH THE HASHES", "dogrulama"),
                           ("OSError: [Errno 28] No space left on device", "disk"),
                           ("HTTPSConnectionPool(host='x'): Max retries exceeded", "ag"), ("bilinmeyen", "kurulum")):
            self.assertEqual(onarim._pip_hatasi(metin), kod)


if __name__ == "__main__":
    unittest.main()
