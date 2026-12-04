"""1.4.4: Ses Klonlama'daki referans kaydı Ses Kütüphanesi'ne (Seslerim) kaydetme.

Kaydedilen, klonun üretilmiş çıktısı değil referans kayıt ve metnidir. Kurallar Dosya yükle ile aynı:
izin kutucuğu, boş olmayan metin, ad ve 8–20 sn. Kütüphane sınırı dışındaki referans klon için kullanılmaya
devam eder; ileti nedenini ve ne yapılacağını söyler, 20 sn üstünde aralık seçilir.
Model yüklenmez; ağ çağrılmaz (sahte WAV).
"""
import json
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
    "Bu referansı Ses Kütüphanesi'ne kaydet",
    "Referans kayıt ve metni Seslerim'e kaydedilir; sonra Ses Kütüphanesi'nden seçip tekrar kullanırsınız. "
    "Üretilen ses değil, referans kayıt saklanır. Kütüphane için kayıt 8–20 saniye olmalı.",
    "Seçilen aralığın metni (gerekli)",
    "Ses Kütüphanesi'ne git",
    "Referans kayıt {sec} sn (sessizlik kırpıldı). Kütüphane için en az 8 sn gerekir. Klonlamak için bu kayıt "
    "yine kullanılabilir; kaydetmek için 1. adımda 8–20 saniyelik bir kayıt yükleyin ya da kaydedin.",
    "Referans kayıt {sec} sn (sessizlik kırpıldı). Kütüphanede en fazla 20 sn kullanılır: aşağıdan 8–20 "
    "saniyelik aralığı seçin ve o aralığın metnini yazın.",
    "Referans kayıt {sec} sn (sessizlik kırpıldı): kütüphaneye kaydedilebilir.",
    "Kütüphaneye kaydetmek için seçilen aralığın metni gerekli: yazın ya da Otomatik yazıya dök'e basın. "
    "Devam kipi bu metinle çalışır.",
    "Kütüphaneye kaydetmek için referans sesin metni gerekli: 2. adımda yazın ya da Otomatik yazıya dök'e "
    "basın. Devam kipi bu metinle çalışır.",
    "Kaydedildi: **{ad}**. Ses artık Ses Kütüphanesi'nde, Seslerim'de seçili. Bu sekmedeki metin, referans ve "
    "üretilen ses yerinde duruyor.",
]


def ref_wav(path, speech_s, lead_s=0.5, tail_s=0.5):
    """Referans kutusuna gelen kayıt: başta/sonda sessizlik, arada ``speech_s`` sn ses."""
    t = np.arange(int(speech_s * SR)) / SR
    speech = (0.3 * np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    mono = np.concatenate([np.zeros(int(lead_s * SR), np.float32), speech, np.zeros(int(tail_s * SR), np.float32)])
    sf.write(str(path), mono, SR, subtype="PCM_16")
    return str(path)


def _seslerim():
    return [v for v in vl.list_voices() if not v["hazir"]]


class CloneLibraryTests(unittest.TestCase):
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

    def _check(self, sn, ad="audio.wav"):
        return app.clone_lib_check_ui(ref_wav(self.tmp / ad, sn))

    def _save(self, chk, prompt=METIN, range_text="", name="Klon Sesim", consent=True):
        full, prepared, *_rest, long_, _text, _go = chk
        return app.save_clone_ref_ui(prepared, prompt, range_text, long_, name, "", "", consent)

    def test_8_20_saves_reference_to_seslerim(self):
        ref = ref_wav(self.tmp / "audio.wav", 12)
        chk = app.clone_lib_check_ui(ref)
        self.assertIn("kaydedilebilir", chk[3])
        self.assertFalse(chk[4]["visible"])  # aralık seçimi gizli
        self.assertFalse(chk[8])
        voices, vid, msg, go = self._save(chk)
        ses = vl.get_voice(vid)
        self.assertEqual(ses["ad"], "Klon Sesim")
        self.assertEqual(ses["ref_text"], METIN)       # ref_text dolu (devam kipi)
        self.assertEqual(ses["kaynak"], "yüklendi")    # gerçek kişi sesi: hazır ses olamaz
        self.assertFalse(ses["hazir"])
        self.assertEqual([v["id"] for v in _seslerim()], [vid])
        self.assertIn(vid, [v["id"] for v in voices])  # kütüphane listesi (kartlar) güncellenir
        self.assertAlmostEqual(sf.info(ses["ref_wav"]).duration, 12, delta=0.3)
        self.assertIn("Klon Sesim", msg)
        self.assertTrue(go["visible"])
        self.assertTrue(Path(ref).exists())             # ekrandaki referans silinmez

    def test_consent_required(self):
        chk = self._check(12)
        with self.assertRaisesRegex(app.gr.Error, "izin"):
            self._save(chk, consent=False)
        self.assertEqual(_seslerim(), [])

    def test_empty_text_rejected(self):
        chk = self._check(12)
        for bos in ("", "   ", None):
            with self.assertRaisesRegex(app.gr.Error, "referans sesin metni gerekli"):
                self._save(chk, prompt=bos)
        self.assertEqual(_seslerim(), [])

    def test_shorter_than_8_seconds_explains_and_refuses(self):
        chk = self._check(7)  # Yusuf'un durumu: kısa kayıt
        self.assertIn("en az 8 sn", chk[3])
        self.assertIn("Klonlamak için bu kayıt yine kullanılabilir", chk[3])
        self.assertFalse(chk[4]["visible"])
        with self.assertRaisesRegex(app.gr.Error, "en az 8 sn"):
            self._save(chk)
        self.assertEqual(_seslerim(), [])

    def test_longer_than_20_seconds_needs_a_range_and_its_text(self):
        chk = self._check(26)
        self.assertIn("en fazla 20 sn", chk[3])
        self.assertTrue(chk[4]["visible"])               # aralık kaydırıcıları açılır
        self.assertTrue(chk[8])
        self.assertAlmostEqual(sf.info(chk[1]).duration, audio_prep.MAX_SECONDS, places=2)
        self.assertEqual(chk[2], chk[1])                 # önizleme hazırlanan aralık
        # Tüm kaydın metni (2. adım) seçilen aralığa uymaz: aralığın metni ayrıca istenir.
        with self.assertRaisesRegex(app.gr.Error, "seçilen aralığın metni gerekli"):
            self._save(chk, prompt=METIN, range_text="")
        self.assertEqual(_seslerim(), [])
        # 8 sn altı aralık reddedilir (Dosya yükle ile aynı kesme işlevi).
        with self.assertRaisesRegex(app.gr.Error, "8–20 sn"):
            app.upload_cut_ui(chk[0], 3, 9)
        kesit, _onizleme, _md = app.upload_cut_ui(chk[0], 3, 15)
        _v, vid, _m, _g = app.save_clone_ref_ui(kesit, METIN, "Aralığın metni.", True, "Uzun", "", "", True)
        ses = vl.get_voice(vid)
        self.assertEqual(ses["ref_text"], "Aralığın metni.")
        self.assertAlmostEqual(sf.info(ses["ref_wav"]).duration, 12, places=1)

    def test_no_reference_or_unusable_reference_does_not_raise(self):
        bos = app.clone_lib_check_ui(None)
        self.assertEqual(bos[:3], (None, None, None))
        self.assertIn("referans ses", bos[3])
        with self.assertRaisesRegex(app.gr.Error, "referans ses"):
            app.save_clone_ref_ui(None, METIN, "", False, "Ad", "", "", True)
        # Yarım saniyelik ses: hata penceresi yok, ileti alanda (klon akışı sürer).
        kisa = app.clone_lib_check_ui(ref_wav(self.tmp / "k.wav", 0.5, lead_s=1.5, tail_s=1.5))
        self.assertIsNone(kisa[1])
        self.assertIn("konuşma bulunamadı", kisa[3])
        # Desteklenmeyen biçim (gr.Audio .flac/.ogg da alabilir).
        flac = self.tmp / "ref.flac"
        sf.write(str(flac), np.zeros(SR * 10, np.float32), SR)
        self.assertIn("WAV, MP3 ve M4A", app.clone_lib_check_ui(str(flac))[3])

    def test_empty_name_rejected(self):
        chk = self._check(12)
        with self.assertRaises(app.gr.Error):
            self._save(chk, name="  ")
        self.assertEqual(_seslerim(), [])

    def test_messages_in_page_language(self):
        chk_tr = self._check(5)
        with i18n.use("en"):
            chk = self._check(5, "b.wav")
        self.assertNotEqual(chk[3], chk_tr[3])
        self.assertIn("8", chk[3])


def _demo():
    with patch.object(app.guncelleme.urllib.request, "urlopen", side_effect=AssertionError("ağ çağrıldı")):
        return app.build_app()


class CloneLibraryUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = _demo()

    def _fns(self, fn):
        # 1.4.4 tur 2: "Kaydedildi" iletisi bildirim balonuna gider; işleyici _iletiyi_bildir ile sarılıdır.
        return [f for f in self.demo.fns.values() if getattr(f.fn, "__wrapped__", f.fn) is fn]

    def test_each_page_has_the_save_area(self):
        n = len(i18n.LANGUAGES)
        self.assertEqual(len(self._fns(app.clone_lib_check_ui)), 3 * n)  # yükleme, mikrofon kaydı, temizleme
        saves = self._fns(app.save_clone_ref_ui)
        self.assertEqual(len(saves), n)
        for f in saves:
            tipler = [type(i).__name__ for i in f.inputs]
            self.assertEqual(tipler[-1], "Checkbox")              # izin kutucuğu
            self.assertEqual(tipler[1], "Textbox")                # 2. adımdaki referans metni
            self.assertEqual([type(o).__name__ for o in f.outputs][:2], ["State", "State"])  # lib.voices/selected
        for f in self._fns(app.clone_lib_check_ui):
            self.assertEqual(type(f.inputs[0]).__name__, "Audio")
            self.assertIn("sv-mic-ref", f.inputs[0].elem_classes)  # Ses Klonlama referansı (dosya + mikrofon)

    def test_save_area_always_visible(self):
        # 1.4.4 tur 2: kapalı akordeon değil, her zaman görünen bölüm (gizlenen/katlanan bölüm yok).
        acc = [b for b in self.demo.blocks.values() if type(b).__name__ == "Accordion"
               and "sv-clone-lib" in (b.elem_classes or [])]
        self.assertEqual(acc, [])
        bolum = [b for b in self.demo.blocks.values() if type(b).__name__ == "Column"
                 and "sv-clone-lib" in (b.elem_classes or [])]
        self.assertEqual(len(bolum), len(i18n.LANGUAGES))
        self.assertTrue(all(b.visible is not False for b in bolum))
        # Kaydet düğmesi kaydetme simgesiyle (oynat ▶ değil).
        kaydet = [b for b in self.demo.blocks.values() if type(b).__name__ == "Button"
                  and "sv-ic-save" in (b.elem_classes or [])]
        self.assertGreaterEqual(len(kaydet), len(i18n.LANGUAGES))
        self.assertIn(".sv-btn.sv-ic-save { --ic:", app._CSS)

    def test_clone_generate_and_queue_wiring_unchanged(self):
        klon = self._fns(app._clone_generate)
        self.assertEqual(len(klon), len(i18n.LANGUAGES))
        for f in klon:
            self.assertEqual([type(i).__name__ for i in f.inputs], ["Textbox", "Audio", "Radio", "Textbox"])


class CloneLibraryI18nTests(unittest.TestCase):
    def test_new_keys_translated_in_every_language(self):
        kaynak = json.loads((ROOT / "locales" / "_kaynak.json").read_text(encoding="utf-8"))
        for anahtar in YENI_ANAHTARLAR:
            self.assertIn(anahtar, kaynak)
        for kod in i18n.LANGUAGES:
            if kod == i18n.DEFAULT:
                continue
            ceviri = json.loads((ROOT / "locales" / f"{kod}.json").read_text(encoding="utf-8"))
            for anahtar in YENI_ANAHTARLAR:
                self.assertTrue(ceviri.get(anahtar), (kod, anahtar))
                self.assertNotEqual(ceviri[anahtar], anahtar, (kod, anahtar))
                self.assertNotIn("\u2014", ceviri[anahtar], (kod, anahtar))  # uzun tire yok


if __name__ == "__main__":
    unittest.main()
