"""1.4.5: Ses Klonlama › Referans ses kartı ve Ses Kütüphanesi'ne ekle penceresi.

Kayıtla ilgili her şey (dosya, mikrofon, dinleme, kaydın metni, kütüphaneye ekleme) 1. adımdaki tek
kartta; ekleme bilgileri açılır pencerede. Ses Oluştur › Dosya yükle kalktı; onun kuralları burada:
çözme, mono 16-bit, sessizlik kırpma, seviye uyarıları, izin kutucuğu, boş olmayan metin, ad, 8–20 sn,
20 sn üstünde 8–20 sn'lik bölüm. Eklenen, klonun üretilmiş çıktısı değil referans kayıt ve metnidir.
Klonlama için referans 1–30 sn geçerli kalır. Model yüklenmez; ağ çağrılmaz (sahte WAV).
"""
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

import app
import audio_prep
import i18n
import voice_library as vl

ROOT = Path(__file__).resolve().parent.parent
SR = 24000
METIN = "Merhaba, bu benim sesim ve kütüphanede tekrar kullanmak istiyorum."
YENI_ANAHTARLAR = [
    "Referans ses", "Tek kişinin konuştuğu, müziksiz 3–15 sn en iyi sonucu verir.", "2 adım",
    "Dosya seç", "ya da buraya sürükleyin", "Mikrofonla kaydet", "Konuşun, durdurun, dinleyin", "1–30 sn",
    "Kayıt ve dosya yalnız bu bilgisayarda kalır.", "Kaynak", "Dosya", "Mikrofon", "Kaydı başlat", "Kaydediliyor",
    "Turuncu bant en iyi süre: 3–15 sn.", "Kayıt hazırlanıyor…", "Varsayılan mikrofon", "Mikrofon {n}",
    "Klona uygun", "Kütüphaneye uygun", "Kütüphane için bölüm seçin", "Kütüphane için kısa",
    "Klon için uzun (en fazla 30 sn)", "Klon için uygun değil", "Yeniden kaydet", "Başka dosya seç", "Kaldır",
    "Kaydı dinle", "Duraklat", "Kayıtta ne söyleniyor?", "İsteğe bağlı; ses çok daha benzer çıkar.",
    "Ses Kütüphanesi'ne ekle", "Bu kayıt ve metni Seslerim'e eklenir.", "Ses hazır olunca buradan eklersiniz.",
    "Kütüphaneye ekle", "Kütüphane için en az 8 sn gerekir; bu kayıt {sec} sn (sessizlik hariç). Klonlamak için "
    "yeterli.", "Seçilen bölüm", "Bölümü dinle", "Bölüm başı", "Bölüm sonu", "Kütüphane bölümü {a}–{b} sn",
    "{a}–{b} sn · {uzunluk} sn", "Seçilen bölümün metni (gerekli)", "Örn. Kendi sesim",
    "Kütüphaneye eklemek için izin kutucuğunu işaretleyin.",
    "Kütüphaneye eklemek için seçilen bölümün metni gerekli: yazın ya da Otomatik yazıya dök'e basın.",
    "Kütüphaneye eklemek için kaydın metni gerekli: kartta “Kayıtta ne söyleniyor?” alanına yazın ya da Otomatik "
    "yazıya dök'e basın.",
    "Kütüphaneye eklendi", "<b>{ad}</b> Seslerim'e eklendi. Ses Kütüphanesi'nde bu sesle istediğiniz metni "
    "seslendirebilirsiniz.", "Kapat", "Bu sesle seslendir",
    "Kayıt yüklenemedi. Tekrar deneyin ya da başka bir dosya seçin.",
]
# Ses Oluştur › Dosya yükle ve 1.4.4'teki klon kütüphane bölümüne özel metinler: kodla birlikte çevirileri de kalktı.
KALKAN_ANAHTARLAR = [
    "Dosya yükle", "Seçimlerle tarif et", "Kaydı yükleyin", "Kaydedin", "Kendi kaydınız",
    "Ses dosyası (WAV, MP3, M4A)", "Kaydın metni (gerekli)", "Bu referansı Ses Kütüphanesi'ne kaydet",
    "Hazırlanan kayıt (mono, 16-bit)", "Başlangıç (sn)", "Bitiş (sn)", "Mikrofonla kaydedin", "ya da",
    "Kaydetmek için izin kutucuğunu işaretleyin.", "Örnek sesi yükleyin ya da kaydedin", "3 adım",
    "<b>İzin kutucuğu zorunlu.</b><br>İşaretlenmeden kaydedilemez.",
]


def ref_wav(path, speech_s, lead_s=0.5, tail_s=0.5, sr=SR):
    """Referans kutusuna gelen kayıt: başta/sonda sessizlik, arada ``speech_s`` sn ses."""
    t = np.arange(int(speech_s * sr)) / sr
    speech = (0.3 * np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    mono = np.concatenate([np.zeros(int(lead_s * sr), np.float32), speech, np.zeros(int(tail_s * sr), np.float32)])
    sf.write(str(path), mono, sr, subtype="PCM_16")
    return str(path)


def _seslerim():
    return [v for v in vl.list_voices() if not v["hazir"]]


def _demo():
    with patch.object(app.guncelleme.urllib.request, "urlopen", side_effect=AssertionError("ağ çağrıldı")):
        return app.build_app()


class _Gecici(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.patches = [patch.object(app, "OUTPUT_DIR", self.tmp / "out"),
                        patch.object(vl, "VOICES_DIR", self.tmp / "voices")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _check(self, sn, ad="audio.wav", **kw):
        return app.ref_check_ui(ref_wav(self.tmp / ad, sn, **kw))

    @staticmethod
    def _save(chk, prompt=METIN, aralik="", range_text="", name="Klon Sesim", consent=True):
        return app.ref_lib_save_ui(chk[0], aralik, prompt, range_text, name, "", "", consent)


class ReferenceCardTests(_Gecici):
    """ref_check_ui: kart, rozetler, kütüphane satırı (Dosya yükle'nin hazırlığı, hata penceresi yok)."""

    def test_8_20_ready_for_clone_and_library(self):
        durum, kart, metin, bas, not_, ekle, bolum, _aralik, _ilk, _bm, _md = self._check(12)
        self.assertFalse(durum["long"])
        self.assertAlmostEqual(durum["dur"], 12, delta=0.2)  # sessizlik kırpıldı (13 sn → ~12)
        info = sf.info(durum["prepared"])
        self.assertEqual((info.channels, info.subtype), (1, "PCM_16"))  # mono 16-bit (Dosya yükle ile aynı)
        self.assertIn("Klona uygun", kart)
        self.assertIn("Kütüphaneye uygun", kart)
        self.assertIn('data-kaynak="dosya"', kart)
        self.assertEqual((metin["visible"], ekle["visible"], ekle["interactive"]), (True, True, True))
        self.assertEqual(not_, "")
        self.assertFalse(bolum["visible"])
        self.assertIn("Seslerim&#x27;e eklenir", bas)  # kütüphane satırı etkin (HTML kaçışlı)

    def test_shorter_than_8_seconds_explains_but_clone_still_works(self):
        durum, kart, _m, _b, not_, ekle, *_ = self._check(5)
        self.assertIn("Klona uygun", kart)  # klon için 1–30 sn geçerli
        self.assertIn("Kütüphane için kısa", kart)
        self.assertIn("en az 8 sn", not_)  # sarı satır: neden çalışmadığı
        self.assertIn("Klonlamak için yeterli", not_)
        self.assertEqual((ekle["visible"], ekle["interactive"]), (True, False))
        with self.assertRaisesRegex(app.gr.Error, "en az 8 sn"):
            app.ref_lib_open_ui(durum)
        with self.assertRaisesRegex(app.gr.Error, "en az 8 sn"):
            self._save((durum,))
        self.assertEqual(_seslerim(), [])

    def test_longer_than_20_seconds_offers_section_in_the_window(self):
        durum, kart, _m, _b, _n, ekle, bolum, aralik, ilk, *_ = self._check(26)
        self.assertTrue(durum["long"])
        self.assertIsNone(durum["prepared"])
        self.assertIn("Kütüphane için bölüm seçin", kart)
        self.assertTrue(ekle["interactive"])
        self.assertTrue(bolum["visible"])
        self.assertIn("sv-ref-aralik-kap", aralik)
        a, b = (float(x) for x in ilk.split("-"))
        self.assertAlmostEqual(b - a, audio_prep.MAX_SECONDS, places=1)  # varsayılan: ilk 20 sn
        self.assertAlmostEqual(a, durum["lead"], places=1)  # ham kayıt saniyesi (oynatıcıyla aynı eksen)

    def test_too_long_for_clone_and_unusable_files_do_not_raise(self):
        self.assertIn("Klon için uzun", self._check(31, lead_s=0.1, tail_s=0.1)[1])
        bozuk = self.tmp / "bozuk.wav"
        bozuk.write_bytes(b"RIFF bozuk")
        durum, kart, _m, _b, not_, ekle, *_ = app.ref_check_ui(str(bozuk))  # hata penceresi açılmaz
        self.assertIn("Klon için uygun değil", kart)
        self.assertNotIn("full", durum)
        self.assertTrue(not_)
        self.assertFalse(ekle["interactive"])
        # Yarım saniyelik konuşma: kırpılınca 1 sn altı (Dosya yükle'deki kuralın aynısı).
        kisa = app.ref_check_ui(ref_wav(self.tmp / "k.wav", 0.5, lead_s=1.5, tail_s=1.5))
        self.assertIn("konuşma bulunamadı", kisa[4])
        flac = self.tmp / "ref.flac"
        sf.write(str(flac), np.zeros(SR * 10, np.float32), SR)
        self.assertIn("WAV, MP3 ve M4A", app.ref_check_ui(str(flac))[4])

    def test_microphone_recording_is_named_and_prepared_like_a_file(self):
        mik = app.ref_check_ui(ref_wav(self.tmp / f"{app.REF_MIK_DOSYA}.wav", 10, sr=48000))
        dosya = app.ref_check_ui(ref_wav(self.tmp / "kendi kaydim.wav", 10, sr=48000))
        self.assertIn("Mikrofon kaydı", mik[1])
        self.assertIn('data-kaynak="mik"', mik[1])
        self.assertIn("kendi kaydim.wav", dosya[1])
        a, sr_a = sf.read(mik[0]["full"])
        b, sr_b = sf.read(dosya[0]["full"])
        self.assertEqual(sr_a, sr_b)
        np.testing.assert_array_equal(a, b)  # aynı hazırlık

    def test_level_warning_shown_on_card(self):
        sessiz = self.tmp / "sessiz.wav"
        t = np.arange(int(10 * SR)) / SR
        sf.write(str(sessiz), (0.003 * np.sin(2 * np.pi * 180 * t)).astype(np.float32), SR, subtype="PCM_16")
        self.assertIn("seviyesi çok düşük", app.ref_check_ui(str(sessiz))[1])

    def test_no_reference_and_clear(self):
        bos = app.ref_check_ui(None)
        self.assertEqual((bos[0], bos[1]), ({}, ""))
        self.assertFalse(bos[5]["visible"])
        kaldir = app.ref_clear_ui()
        self.assertIsNone(kaldir[0])  # referans boşalır (onay penceresi yok)
        self.assertEqual(kaldir[-1], "")  # Kaldır: kaydın metni de silinir
        self.assertEqual(app.ref_clear_ui("Eski metin")[-1], "Eski metin")  # yeniden kayıt: metin kalır

    def test_waveform_peaks(self):
        tepe = app._ref_tepeler(np.concatenate([np.zeros(1000), np.ones(1000) * 0.5]), n=4)
        self.assertEqual(tepe, [0.0, 0.0, 1.0, 1.0])
        self.assertEqual(app._ref_tepeler([], n=3), [0.0, 0.0, 0.0])


class LibraryWindowTests(_Gecici):
    """Kütüphaneye ekle penceresi: izin, metin, ad, 8–20 sn, bölüm; eklenen referanstır."""

    def test_adds_the_reference_not_the_clone_output(self):
        chk = self._check(12)
        uretilen = self.tmp / "out" / "ai-ile-uretildi.wav"
        uretilen.parent.mkdir(parents=True)
        sf.write(str(uretilen), np.zeros(SR * 3, np.float32), SR)
        voices, vid, form, tamam, eklendi, ad, aciklama, izin, son = self._save(chk)
        self.assertEqual(vid, son)
        ses = vl.get_voice(vid)
        self.assertEqual(ses["ref_text"], METIN)
        self.assertEqual(ses["kaynak"], "yüklendi")  # gerçek kişi sesi: hazır ses olamaz
        self.assertFalse(ses["hazir"])
        kayitli, _ = sf.read(ses["ref_wav"])
        referans, _ = sf.read(chk[0]["full"])
        np.testing.assert_array_equal(kayitli, referans)  # referansın hazırlanmış hâli, klon çıktısı değil
        self.assertEqual((form["visible"], tamam["visible"]), (False, True))  # pencere "eklendi" hâline geçer
        self.assertIn("Klon Sesim", eklendi)
        self.assertIn("Kütüphaneye eklendi", eklendi)
        self.assertEqual((ad, aciklama, izin), ("", "", False))  # sonraki ekleme için form boşalır
        self.assertIn(vid, [v["id"] for v in voices])
        self.assertTrue(Path(chk[0]["full"]).exists())  # ekrandaki referans silinmez (klonlama sürer)

    def test_consent_required(self):
        with self.assertRaisesRegex(app.gr.Error, "izin kutucuğunu"):
            self._save(self._check(12), consent=False)
        self.assertEqual(_seslerim(), [])

    def test_text_and_name_required(self):
        chk = self._check(12)
        for bos in ("", "   ", None):
            with self.assertRaisesRegex(app.gr.Error, "Kayıtta ne söyleniyor"):
                self._save(chk, prompt=bos)
        with self.assertRaises(app.gr.Error):
            self._save(chk, name="  ")
        self.assertEqual(_seslerim(), [])

    def test_section_cut_from_the_long_recording(self):
        chk = self._check(26)
        lead = chk[0]["lead"]
        secim = f"{lead + 3:.1f}-{lead + 15:.1f}"
        with self.assertRaisesRegex(app.gr.Error, "seçilen bölümün metni"):
            self._save(chk, aralik=secim, range_text="")  # bütün kaydın metni bölüme uymaz
        self.assertEqual(_seslerim(), [])
        out = self._save(chk, aralik=secim, range_text="Bölümün metni.", prompt="")
        ses = vl.get_voice(out[1])
        self.assertAlmostEqual(sf.info(ses["ref_wav"]).duration, 12, places=1)
        self.assertEqual(ses["ref_text"], "Bölümün metni.")
        tam, sr = sf.read(chk[0]["full"])
        kesit, _ = sf.read(ses["ref_wav"])
        bas = int(round(float(secim.split("-")[0]) - lead, 2) * sr)  # ham kayıt saniyesi → kırpılmış kayıt
        np.testing.assert_array_equal(kesit, tam[bas: bas + len(kesit)])

    def test_section_bounds_are_enforced(self):
        chk = self._check(26)
        lead = chk[0]["lead"]
        with self.assertRaisesRegex(app.gr.Error, "8–20 sn"):
            app._ref_bolum(chk[0], f"{lead:.1f}-{lead + 5:.1f}")
        with self.assertRaisesRegex(app.gr.Error, "8–20 sn"):
            app._ref_bolum(chk[0], f"{lead:.1f}-{lead + 24:.1f}")
        varsayilan = app._ref_bolum(chk[0], "bozuk")  # okunamayan seçim: ilk 20 sn
        self.assertAlmostEqual(sf.info(varsayilan).duration, 20, places=1)

    def test_section_transcribe_uses_the_section(self):
        chk = self._check(26)
        lead = chk[0]["lead"]
        with patch.object(app, "transcribe_with_info", return_value=("Bölüm.", 0.9)) as tw:
            text, note = app.ref_bolum_yazi_ui(chk[0], f"{lead + 2:.1f}-{lead + 12:.1f}")
        self.assertEqual(text, "Bölüm.")
        self.assertAlmostEqual(sf.info(tw.call_args.args[0]).duration, 10, places=1)
        self.assertIn("Konuşma oranı", note)

    def test_open_requires_a_reference(self):
        with self.assertRaisesRegex(app.gr.Error, "referans ses"):
            app.ref_lib_open_ui({})
        kap, form, tamam = app.ref_lib_open_ui(self._check(12)[0])
        self.assertEqual((kap["visible"], form["visible"], tamam["visible"]), (True, True, False))

    def test_messages_in_page_language(self):
        with i18n.use("en"):
            self.assertIn("Too short for the library", app.ref_check_ui(ref_wav(self.tmp / "a.wav", 5))[1])
            durum = app.ref_check_ui(ref_wav(self.tmp / "b.wav", 12))[0]
            with self.assertRaisesRegex(app.gr.Error, "consent"):
                app.ref_lib_save_ui(durum, "", METIN, "", "X", "", "", False)


class WiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = _demo()
        cls.comps = cls.demo.config["components"]

    def fns(self, fn):
        return [f for f in self.demo.fns.values() if getattr(f.fn, "__wrapped__", f.fn) is fn]

    def _tasiyicilar(self):
        return [c for c in self.comps if c["type"] == "audio"
                and "sv-ref-tasiyici" in (c["props"].get("elem_classes") or [])]

    def test_one_reference_card_per_language_and_no_upload_subtab(self):
        n = len(i18n.LANGUAGES)
        self.assertEqual(len(self._tasiyicilar()), n)
        for c in self._tasiyicilar():
            p = c["props"]
            self.assertEqual(p["sources"], ["upload"])  # kayıt da dosya olarak yüklenir (_REF_JS)
            self.assertEqual(p["type"], "filepath")
            self.assertNotIn("share", p.get("buttons") or [])
        etiketler = [c["props"].get("label") for c in self.comps if c["type"] == "tabitem"]
        self.assertNotIn("Dosya yükle", etiketler)
        self.assertNotIn("Upload file", etiketler)
        self.assertFalse([c for c in self.comps if c["type"] == "tabs" and c["props"].get("elem_id") == "sv-subtabs"])
        self.assertFalse([c for c in self.comps if c["type"] == "file"
                          and c["props"].get("file_types") == [".wav", ".mp3", ".m4a"]])
        htmls = [str(c["props"].get("value")) for c in self.comps if c["type"] == "html"]
        kayitci = [h for h in htmls if "sv-ref-kayitci" in h]
        self.assertEqual(len(kayitci), n)
        tr = next(h for h in kayitci if "Mikrofonla kaydet" in h)
        for anahtar in ("wait", "denied-mac", "denied-win", "denied-browser", "nodevice", "busy", "unsupported",
                        "error", "ok", "cshort", "cbrief", "clong", "cover", "varsayilan", "numarali", "steps",
                        "en-fazla", "cetvel"):
            self.assertRegex(tr, rf'data-{anahtar}="[^"]+"')

    def test_events(self):
        n = len(i18n.LANGUAGES)
        tas = {c["id"] for c in self._tasiyicilar()}
        for fn in (app.ref_check_ui, app.ref_lib_open_ui, app.ref_bolum_yazi_ui, app.ref_lib_save_ui):
            self.assertEqual(len(self.fns(fn)), n, fn.__name__)
        for f in self.fns(app.ref_check_ui):
            self.assertTrue(any(t[0] in tas and t[1] == "upload" for t in f.targets))
        self.assertEqual(len(self.fns(app.ref_clear_ui)), 2 * n)  # Kaldır + yeniden kayıt
        # Girdi oynatıcısına .change bağlanmaz (bkz. test_aday_oynatici).
        self.assertFalse([f for f in self.demo.fns.values() if any(t[0] in tas and t[1] == "change" for t in f.targets)])

    def test_clone_generate_queue_and_transcribe_use_the_same_reference(self):
        tas = {c["id"] for c in self._tasiyicilar()}
        n = len(i18n.LANGUAGES)
        uret = self.fns(app._clone_generate)
        self.assertEqual(len(uret), n)
        for f in uret:
            self.assertEqual([type(i).__name__ for i in f.inputs], ["Textbox", "Audio", "Radio", "Textbox"])
            self.assertIn(f.inputs[1]._id, tas)
        for f in self.fns(app.auto_transcribe):
            self.assertIn(f.inputs[0]._id, tas)
        kuyruk = self.fns(app.kuyruga_ekle_klon_ui)
        self.assertEqual(len(kuyruk), n)
        for f in kuyruk:
            self.assertIn(f.inputs[1]._id, tas)

    def test_seslendir_goes_to_library_with_the_new_voice_selected(self):
        tabs = next(b for b in self.demo.blocks.values() if type(b).__name__ == "Tabs"
                    and getattr(b, "elem_id", None) == "sv-tabs")
        gecis = [f for f in self.demo.fns.values() if tabs in f.outputs and len(f.outputs) == 3
                 and type(f.outputs[2]).__name__ == "State" and f.inputs and type(f.inputs[0]).__name__ == "State"]
        self.assertEqual(len(gecis), 1)
        kap, sekme, secili = gecis[0].fn("yeni-ses")
        self.assertEqual(kap, app.gr.update(visible=False))
        self.assertEqual(sekme.selected, "lib")
        self.assertEqual(secili, "yeni-ses")
        # Seçim değişince kartlar yeniden çizilir ve kip açıklaması güncellenir (select_voice_ui).
        sonra = [d for d in self.demo.fns.values() if getattr(d.fn, "__wrapped__", d.fn) is app.select_voice_ui]
        self.assertTrue(sonra)

    def test_new_keys_translated_and_old_keys_removed(self):
        kaynak = json.loads((ROOT / "locales" / "_kaynak.json").read_text(encoding="utf-8"))
        for k in YENI_ANAHTARLAR:
            self.assertIn(k, kaynak)
            self.assertNotIn("\u2014", k)
        for k in KALKAN_ANAHTARLAR:
            self.assertNotIn(k, kaynak)
        for lang in i18n.LANGUAGES:
            if lang == i18n.DEFAULT:
                continue
            d = json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in YENI_ANAHTARLAR:
                with self.subTest(dil=lang, anahtar=k[:30]):
                    self.assertTrue(d.get(k, "").strip())
                    self.assertNotIn("\u2014", d[k])
                    self.assertEqual(sorted(re.findall(r"\{[^{}]*\}", k)), sorted(re.findall(r"\{[^{}]*\}", d[k])))
            for k in KALKAN_ANAHTARLAR:
                self.assertNotIn(k, d)
        for lang in ("tr", "en", "ar"):
            with i18n.use(lang):
                self.assertNotIn("\u2014", app._ref_kaydedici_html())

    def test_library_action_is_never_called_kaydet(self):
        # Yusuf: "kaydı başlat" ile "kütüphaneye ekle" asla karışmaz; kütüphane eylemi için "Kaydet" sözcüğü yok.
        ekle = [b for b in self.demo.blocks.values() if type(b).__name__ == "Button"
                and "sv-ic-lib" in (b.elem_classes or [])]
        self.assertEqual(len(ekle), 2 * len(i18n.LANGUAGES))  # kartta + pencerede
        self.assertIn("Kütüphaneye ekle", {b.value for b in ekle})
        self.assertFalse([b for b in ekle if "Kaydet" in str(b.value) or "Save" in str(b.value)])


if __name__ == "__main__":
    unittest.main()
