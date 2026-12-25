"""1.4.6 arayüzü: onarım şeridi, engel iletileri, ana ekrandan TXT/CSV, Ses Oluştur boş durumu."""
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import i18n  # noqa: E402
import onarim  # noqa: E402

TEKNIK = re.compile(r"OSError|WinError|DLL|PyTorch|Errno", re.I)
N = len(i18n.LANGUAGES)


def durum(**d):
    """app.ONARICI'yı verilen durumla değiştirir."""
    o = onarim.Onarici()
    o._yaz(**d)
    return patch.object(app, "ONARICI", o)


BOZUK = dict(durum=onarim.BOZUK, etiket="cu126", indirme=2.5, yeniden_ac=False)
HATALAR = ("disk", "ag", "dogrulama", "kurulum", "acilmiyor", "sinanamadi", "suruyor", "kilit_yok")


class SeritTests(unittest.TestCase):
    def gor(self, lang="tr", **d):
        with durum(**d):
            return app._onarim_gorunum(lang)

    def test_saglam_ve_bilinmeyen_kurulumda_hic_gorunmez(self):
        for d in (onarim.SAGLAM, onarim.BILINMIYOR, onarim.BELLEK, onarim.DENETLENIYOR):
            self.assertEqual(self.gor(durum=d), (False, "", False, False), d)
            with durum(durum=d):
                self.assertIsNone(app._accel_block_reason())

    def test_her_dilde_teknik_ad_yok_ve_tek_onar(self):
        """Ölçüt A1/A2: ana iletide teknik ad yok; bozukken tek eylem Onar."""
        for lang in i18n.LANGUAGES:
            gorunur, metin, onar, islemci = self.gor(lang, **BOZUK)
            self.assertEqual((gorunur, onar, islemci), (True, True, False))
            self.assertIn("2.5", metin)
            for d in (BOZUK, *({**BOZUK, "hata": h, "islemci_sun": True} for h in HATALAR),
                      {**BOZUK, "yeniden_ac": True}, dict(durum=onarim.ONARILIYOR, asama="indiriliyor"),
                      dict(durum=onarim.ONARILDI, zaman=onarim.time.monotonic(), islemci=True, yeniden_baslat=True)):
                self.assertNotRegex(self.gor(lang, **d)[1], TEKNIK, (lang, d))

    def test_virus_tarayicisi_ihtimali_soylenir(self):
        for d in (BOZUK, {**BOZUK, "hata": "acilmiyor"}, {**BOZUK, "hata": "kurulum"}):
            self.assertIn("irüs tarayıcı", self.gor(**d)[1])

    def test_az_disk_gereken_ve_olani_yazar_islemci_sunar(self):
        g = self.gor(**BOZUK, hata="disk", gereken=7.0, bos=3.7, islemci_sun=True)
        self.assertIn("3.7 GB boş, en az 7 GB gerekir", g[1])
        self.assertEqual(g[2:], (True, True))
        self.assertEqual(self.gor(**BOZUK, hata="disk", gereken=7.0, bos=0.4, islemci_sun=False)[2:], (True, False))

    def test_ise_yaramayan_dugme_gorunmez(self):
        self.assertEqual(self.gor(**{**BOZUK, "yeniden_ac": True})[2:], (False, False))
        self.assertEqual(self.gor(durum=onarim.VC_EKSIK, etiket="cpu")[2:], (False, False))
        self.assertIn(f'href="{app.VC_ADRESI}"', self.gor(durum=onarim.VC_EKSIK, etiket="cpu")[1])
        g = self.gor(durum=onarim.ONARILIYOR, asama="indiriliyor", bayt=512 * 2 ** 20, toplam=2048 * 2 ** 20)
        self.assertEqual(g[2:], (False, False))
        self.assertIn("512 / 2048 MB", g[1])
        self.assertIn("width:25%", g[1])

    def test_sonuc_dogru_yazilir_ve_basari_kendiliginden_kaybolur(self):
        simdi = onarim.time.monotonic()
        d = dict(durum=onarim.ONARILDI, etiket="cpu", islemci=False, yeniden_baslat=False, zaman=simdi)
        self.assertIn("Şimdi ses üretebilirsiniz", self.gor(**d)[1])
        self.assertFalse(self.gor(**{**d, "zaman": simdi - 500})[0])
        yeniden = self.gor(**{**d, "yeniden_baslat": True, "zaman": simdi - 500})
        self.assertIn("kapatıp yeniden açın", yeniden[1])  # yeniden başlatma gerekiyorsa şerit kalır
        self.assertIn("İşlemci sürümü kuruldu", self.gor(**{**d, "islemci": True})[1])


class EngelTests(unittest.TestCase):
    def ilk_iki(self, gen):
        out = []
        with self.assertRaises(app.gr.Error) as ctx:
            for o in gen:
                out.append(o)
        return out, getattr(ctx.exception, "message", str(ctx.exception))

    def test_uretim_yollari_modeli_yuklemeden_durur(self):
        with durum(**BOZUK), patch.object(app, "get_model", side_effect=AssertionError("model yüklendi")), \
                patch.object(app, "_fast_engine", side_effect=AssertionError("motor yüklendi")):
            for ad, gen in (("kütüphane", app.library_generate("Merhaba.", "Nötr")),
                            ("hızlı", app._fast_generate_ui("Merhaba.", 1.0, "", False, "tr")),
                            ("ingilizce", app._fast_generate_ui("Merhaba.", 1.0, "", False, "en"))):
                out, ileti = self.ilk_iki(gen)
                self.assertEqual(out[-1][-1], ileti, ad)  # durum satırında da yazar
                self.assertNotRegex(ileti, TEKNIK)
            self.assertIn("bar at the top", ileti)
            with self.assertRaises(app.KuyrukUretimHatasi) as ctx:
                app._kuyruk_parca_uret({"metin": "x"}, "yok.wav")
            self.assertEqual(ctx.exception.kod, "torch")

    def test_onarim_surerken_ve_yeniden_baslatma_beklerken_uretim_yok(self):
        with durum(durum=onarim.ONARILIYOR):
            self.assertIn("Onarım sürüyor", app._accel_block_reason())
        with durum(durum=onarim.ONARILDI, yeniden_baslat=True):
            self.assertIn("kapatıp yeniden açın", app._accel_block_reason())
        with durum(durum=onarim.ONARILDI, yeniden_baslat=False):
            self.assertIsNone(app._accel_block_reason())

    def test_ayarlarda_bozukken_kurulum_dugmesi_yok(self):
        with durum(**BOZUK), patch.object(app, "_accel_scan", side_effect=AssertionError("tarama")):
            ileti, *dugmeler = app._accel_refresh()
        self.assertNotRegex(ileti, TEKNIK)
        self.assertTrue(all(d["visible"] is False for d in dugmeler))

    def test_yeniden_tara_bozuk_durumu_yeniden_sinar(self):
        o = onarim.Onarici(denetleyici=lambda zorla=False: (onarim.SAGLAM, "2.0"))
        o._yaz(**BOZUK)
        tarama = ({"system": "Windows", "gpus": []}, {"version": "2.0"}, app.hiz.plan(
            {"system": "Windows", "machine": "amd64", "gpus": [], "nvidia_smi": False}, {"version": "2.0"}))
        with patch.object(app, "ONARICI", o), patch.object(app, "_accel_scan", return_value=tarama):
            self.assertIn("Kurulu PyTorch", app._accel_refresh(force=True)[0])
            self.assertFalse(app._onarim_gorunum("tr")[0])

    def test_calisirken_dusen_torch_yeniden_sinanir(self):
        """Açılıştaki denetim sağlam dedi ama üretim torch yüzünden düştü: şerit çıkar, ileti ona yönlendirir."""
        o = onarim.Onarici(denetleyici=lambda zorla=False: (onarim.BOZUK, "x"), etiketci=lambda: "cpu",
                           kilitli=lambda: True)
        with patch.object(app, "ONARICI", o):
            ileti = app._cozumlu_ileti({"code": "torch", "reason": "r"})
            self.assertIn("şeritte", ileti)
            self.assertIn("kapatıp yeniden açın", app._onarim_gorunum("tr")[1])

    def test_model_dosyasi_iletisi_cozum_soyler(self):
        ileti = app._cozumlu_ileti({"code": "model", "reason": "inmiş ses modeli dosyası okunamıyor"})
        self.assertIn("models--openbmb--VoxCPM2", ileti)
        self.assertNotIn("internet", ileti)
        self.assertIsNone(app._cozumlu_ileti({"code": "download", "reason": "x"}))
        # N14: huggingface_hub okunamasa da yalnız SesVer'in model klasörü gösterilir, ortak önbellek değil.
        with patch.dict(sys.modules, {"huggingface_hub.constants": None}):
            self.assertTrue(app._model_klasoru().endswith("models--openbmb--VoxCPM2"))


class SayfaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = app.build_app()
        cls.blocks = list(cls.demo.blocks.values())
        cls.fns = list(cls.demo.fns.values())

    def sinifli(self, sinif):
        return [b for b in self.blocks if sinif in (getattr(b, "elem_classes", None) or [])]

    def ustler(self, b):
        while (b := getattr(b, "parent", None)) is not None:
            yield b

    def test_her_sayfada_bir_serit_ve_sekmelerin_disinda(self):
        seritler = self.sinifli("sv-onarim")
        self.assertEqual(len(seritler), N)
        for s in seritler:
            self.assertFalse(s.visible)
            self.assertFalse([u for u in self.ustler(s) if type(u).__name__ == "Tab"])

    def test_csv_girisi_ana_ekranda_ve_tek_pencere(self):
        """Ölçüt E12: üst çubukta görünür; Kuyruk'takiyle aynı pencereyi açar; pencere sekmeye bağlı değil."""
        dugmeler, pencereler = self.sinifli("sv-top-csv"), self.sinifli("sv-import")
        self.assertEqual((len(dugmeler), len(pencereler)), (N, N))
        for d in dugmeler:
            self.assertTrue(d.visible)
            self.assertFalse([u for u in self.ustler(d) if type(u).__name__ == "Tab"])
        kaplar = {p.parent._id for p in pencereler}
        for p in pencereler:
            self.assertFalse([u for u in self.ustler(p) if type(u).__name__ == "Tab"])
        girisler = [b for b in self.sinifli("sv-ic-upload") if type(b).__name__ == "Button"]
        self.assertEqual(len(girisler), 2 * N)
        for g in girisler:
            hedef = {o._id for f in self.fns if (g._id, "click") in f.targets for o in f.outputs}
            self.assertEqual(len(hedef & kaplar), 1)

    def test_eklemeden_sonra_kuyruk_acilir(self):
        ekle = [f for f in self.fns if f.name == "ice_add"]
        self.assertEqual(len(ekle), N)
        for f in ekle:
            self.assertTrue([o for o in f.outputs if type(o).__name__ == "Tabs"])

    def test_ses_olustur_bos_durumu(self):
        """Ölçüt D11."""
        for sinif, kac in (("sv-cgrid", 1), ("sv-cand", 4)):
            b = self.sinifli(sinif)
            self.assertEqual(len(b), kac * N, sinif)
            self.assertFalse(any(x.visible for x in b), sinif)
        for satir in self.sinifli("sv-cand-actions"):
            self.assertEqual(len(satir.children), 3)
            self.assertFalse(any(c.visible for c in satir.children))

    def test_adaylar_hazir_oldukca_gorunur(self):
        dene = next(f for f in self.fns if f.name == "dene").fn
        sira = iter(["/a.wav", "/b.wav", None])

        def ses(tarif, text, quality, seed, progress, sar):
            yield sar("üretiliyor")
            yol = next(sira)
            return yol, 1.0, None if yol else "Üretim başarısız."
        with patch.object(app, "_aday_sesi", ses):
            bos = app._DMAP.get("bos_secenek")
            ciktilar = list(dene("a voice", "Merhaba.", "Dengeli", "11", "22", "33", "44", {},
                                 bos, bos, bos, 3, bos, [], 3, 3))
        gor = [None] * 9
        izler = []
        for c in ciktilar:
            gor = [u["visible"] if "visible" in u else g for u, g in zip(c[12:], gor)]
            izler.append(tuple(gor))
        # (ızgara, 4 kart, not, 4 aday daha, seçimleri değiştir, durdur)
        self.assertEqual(izler[0], (False, False, False, False, False, False, False, False, True))
        self.assertEqual(izler[-1], (True, True, True, False, False, True, False, False, True))
        for c, g in zip(ciktilar, izler):  # sesi olmayan kart (boş oynatıcı) hiç görünmez
            self.assertEqual([bool(a) for a in c[:4]], list(g[1:5]))


class AyarGuvenligiTests(unittest.TestCase):
    def test_onarim_surerken_guncelleme_baslamaz(self):
        with durum(durum=onarim.ONARILIYOR), \
                patch.object(app.guncelleme_kur, "guncellenebilir", return_value=True), \
                patch.object(app, "_GUNCELLEYICI", SimpleNamespace(baslat=lambda k: self.fail("indirme"))):
            son = list(app._guncelle_ui("tr")())[-1]
        self.assertTrue(son[3]["visible"])


if __name__ == "__main__":
    unittest.main()
