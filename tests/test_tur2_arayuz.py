"""1.4.4 tur 2: Yusuf'un arayüz geri bildirimleri (14 madde) için davranış testleri.

Model yüklenmez, ağ çağrılmaz. Tarayıcıda görülen davranış (sürükleme, kayma animasyonu, Esc) ayrıca
gerçek tarayıcıda denendi (rapor: webdev-1.4.4-tur2-rapor.md); burada sunucu tarafı ve sayfaya giden
HTML/CSS/JS sözleşmesi denetlenir.
"""
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

import app
import effects as fx
import i18n
import voice_library as vl

ROOT = Path(__file__).resolve().parent.parent
N = len(i18n.LANGUAGES)


def _demo():
    with patch.object(app.guncelleme.urllib.request, "urlopen", side_effect=AssertionError("ağ çağrıldı")):
        return app.build_app()


def _kontrast(a, b):
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class _Ortak(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = _demo()
        cls.blocks = list(cls.demo.blocks.values())

    def sinifli(self, tur, sinif):
        return [b for b in self.blocks if type(b).__name__ == tur and sinif in (b.elem_classes or [])]

    def fns(self, fn):
        return [f for f in self.demo.fns.values() if getattr(f.fn, "__wrapped__", f.fn) is fn]


class _GeciciSesler(unittest.TestCase):
    """voices/ yerine geçici klasör: bir hazır ses + bir kişisel ses."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = patch.object(vl, "VOICES_DIR", self.tmp)
        p.start()
        self.addCleanup(p.stop)
        wav = self.tmp / "kaynak.wav"
        sr = 24000
        tt = np.linspace(0, 10, sr * 10, endpoint=False)
        sf.write(str(wav), (0.2 * np.sin(2 * np.pi * 180 * tt)).astype("float32"), sr)
        self.hazir = vl.save_voice(ad="Hazır Anlatıcı", ref_wav=wav, ref_text="Merhaba dünya.",
                                   kaynak="Tarifle tasarlandı (sentetik ses, gerçek kişi değil)",
                                   voice_id="hazir-anlatici", hazir=True)
        self.kisisel = vl.save_voice(ad="Benim sesim", ref_wav=wav, ref_text="Merhaba dünya.",
                                     kaynak="Yüklendi", kategori="Kişisel", voice_id="benim-sesim")


# 1 ---------------------------------------------------------------------------------------------
class AyarlarSimgesiTests(unittest.TestCase):
    def test_settings_tab_and_top_button_use_gear(self):
        css = app._CSS
        kural = re.search(r'#sv-tabs \[role="tab"\]:nth-child\(6\), \.sv-top-ayarlar \{ --ic: url\("([^"]+)"\)', css)
        self.assertIsNotNone(kural)
        assert kural is not None
        svg = kural.group(1)
        self.assertIn("<circle cx='12' cy='12' r='3'/>", svg)  # çarkın göbeği
        self.assertIn("M12.22 2h-.44", svg)                    # dişli dış çizgisi (lucide settings)
        # Sonrasında .sv-top-ayarlar simgesini ezen başka bir --ic kuralı yok.
        sonrasi = css[kural.end():]
        self.assertNotRegex(sonrasi, r"\.sv-top-ayarlar[^{]*\{[^}]*--ic:")


# 2 ---------------------------------------------------------------------------------------------
class OkumaDiliTests(_Ortak):
    def test_list_is_the_30_model_languages_turkish_first(self):
        self.assertEqual(len(app.OKUMA_DILLERI), 30)
        secenekler = app._okuma_secenekleri()
        self.assertEqual(secenekler[0], ("Türkçe", "tr"))
        self.assertEqual(sorted(k for _, k in secenekler), sorted(app.OKUMA_DILLERI))
        for kod in i18n.LANGUAGES:  # arayüzün 11 dili modelin dilleri arasında
            self.assertIn(kod, app.OKUMA_DILLERI)

    def test_chip_is_a_dropdown_on_every_page(self):
        acilir = self.sinifli("Dropdown", "sv-read-lang")
        self.assertEqual(len(acilir), N)
        for d in acilir:
            self.assertEqual(len(d.choices), 30)

    def test_reading_language_never_reaches_the_model(self):
        for d in self.sinifli("Dropdown", "sv-read-lang"):
            kullanan = [f for f in self.demo.fns.values() if d in f.inputs]
            self.assertEqual(len(kullanan), 1)
            self.assertEqual([type(o).__name__ for o in kullanan[0].outputs], ["Textbox", "Markdown"])
        for f in self.fns(app.library_generate):
            self.assertFalse(any("sv-read-lang" in (i.elem_classes or []) for i in f.inputs))

    def test_sample_text_hint_and_fast_mode_note(self):
        en, not_ = app.okuma_dili_ui("en", app.t(app._SAMPLE_TEXT, "tr"), "tr")
        self.assertEqual(en["value"], app.t(app._SAMPLE_TEXT, "en"))
        self.assertEqual(en["placeholder"], app.t("Seslendirilecek metni buraya yazın…", "en"))
        self.assertFalse(en["rtl"])
        self.assertEqual(not_, "Hızlı Mod yalnız Türkçe okur.")
        ar, _ = app.okuma_dili_ui("ar", "", "tr")
        self.assertTrue(ar["rtl"])
        self.assertEqual(ar["value"], app.t(app._SAMPLE_TEXT, "ar"))
        tr, not_tr = app.okuma_dili_ui("tr", "", "en")
        self.assertEqual(not_tr, "")
        # Kullanıcının yazdığı metne dokunulmaz.
        kendi, _ = app.okuma_dili_ui("de", "Benim metnim.", "tr")
        self.assertNotIn("value", kendi)
        # Çevirisi olmayan dil: örnek yok, ipucu arayüz dilinde, Hızlı Mod notu var.
        ko, not_ko = app.okuma_dili_ui("ko", "", "en")
        self.assertNotIn("value", ko)
        self.assertEqual(ko["placeholder"], app.t("Seslendirilecek metni buraya yazın…", "en"))
        self.assertEqual(not_ko, "Fast Mode reads Turkish only.")
        bilinmeyen, _ = app.okuma_dili_ui("xx", "", "tr")
        self.assertFalse(bilinmeyen["rtl"])


# 3, 4, 5 ---------------------------------------------------------------------------------------
class KartTests(_GeciciSesler):
    def test_whole_card_is_the_select_button_no_select_or_copy_buttons(self):
        html = app._cards_html(vl.list_voices(), "benim-sesim")
        self.assertEqual(html.count('class="sv-vpick"'), 3)  # rastgele + hazır + kişisel
        for yazi in (">Seç<", "✓ Seçili", "Kopyala", "▶ Örnek"):
            self.assertNotIn(yazi, html)
        secili = re.findall(r'<div class="sv-vcard is-selected" data-id="([^"]+)">', html)
        self.assertEqual(secili, ["benim-sesim"])
        self.assertIn('data-act="sec" data-id="benim-sesim" aria-pressed="true"', html)
        self.assertIn('data-act="sec" data-id="hazir-anlatici" aria-pressed="false"', html)
        self.assertFalse(hasattr(app, "copy_voice_ui"))
        self.assertNotIn("copy_voice", (ROOT / "app.py").read_text(encoding="utf-8"))

    def test_card_click_selects_voice_without_extra_button(self):
        evt = SimpleNamespace(_data={"act": "sec", "id": "hazir-anlatici"})
        out = app.kart_komut_ui("Nötr", "Merhaba.", evt)
        self.assertEqual(out[0], "hazir-anlatici")
        self.assertIn("Hazır Anlatıcı", out[1])
        self.assertEqual(out[2], {k: 0 for k in app._FX_KEYS})  # efekt düğmeleri 0'dan
        # Bilinmeyen ses / komut: hiçbir şey değişmez.
        bos = app.kart_komut_ui("Nötr", "", SimpleNamespace(_data={"act": "sec", "id": "yok-boyle"}))
        self.assertTrue(all(o == app.gr.update() for o in bos))

    def test_sample_play_icon_top_right_with_accessible_name(self):
        html = app._card_html(vl.get_voice("hazir-anlatici"))
        self.assertIn('class="sv-vtools"', html)
        self.assertIn('class="sv-vbtn sv-vplay" data-act="dinle"', html)
        self.assertIn('aria-label="Örneği dinle: Hazır Anlatıcı"', html)
        self.assertIn('data-label-stop="Örneği durdur: Hazır Anlatıcı"', html)
        self.assertNotIn("sv-vdel", html)  # hazır ses silinmez
        kendi = app._card_html(vl.get_voice("benim-sesim"))
        self.assertIn('aria-label="Sil: Benim sesim"', kendi)
        css = app._CSS
        self.assertRegex(css, r"\.sv-vtools \{ position: absolute; top: 10px; inset-inline-end: 10px;")
        # Tek oynatıcı kuralı: örnek de HTMLMediaElement.play ile çalar (_TEK_OYNATICI_JS önceki sesi durdurur).
        self.assertIn("au.play()", app._KART_JS)
        self.assertIn("proto.play = function", app._TEK_OYNATICI_JS)

    def test_effect_preset_on_shipped_voice_without_copy(self):
        msg = app.save_fx_preset_ui("hazir-anlatici", {"telefon": 40}, "salon")
        self.assertIn("Hazır Anlatıcı", msg)
        self.assertEqual(vl.get_voice("hazir-anlatici")["varsayilan_efektler"], [{"ad": "telefon", "yogunluk": 40}])
        sel = app.select_voice_ui("hazir-anlatici", "Nötr", "")
        self.assertEqual(sel[2]["telefon"], 40)


# 6 ---------------------------------------------------------------------------------------------
class EfektTests(_Ortak):
    def test_no_accordion_no_checkboxes_knobs_start_at_zero(self):
        self.assertEqual([b for b in self.blocks if type(b).__name__ == "Accordion"
                          and "Efekt" in str(getattr(b, "label", ""))], [])
        dugmeler = self.sinifli("HTML", "sv-knobs")
        self.assertEqual(len(dugmeler), N)
        for d in dugmeler:
            self.assertEqual(d.value, {k: 0 for k in app._FX_KEYS})
        sablon = app._fx_knobs_template()
        self.assertEqual(sablon.count('role="slider"'), len(fx.EFFECTS))
        self.assertEqual(sablon.count('aria-valuemin="0"'), len(fx.EFFECTS))
        self.assertEqual(sablon.count('aria-valuemax="100"'), len(fx.EFFECTS))
        self.assertEqual(app.FX_YAY, 306)  # 306/360 = %85 yay
        for olay in ("pointerdown", "keydown", "wheel", "ArrowUp", "Home", "End"):
            self.assertIn(olay, app._KNOB_JS)

    def test_zero_means_raw_audio_and_positive_values_unchanged(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        sr = 24000
        tt = np.linspace(0, 1.5, int(sr * 1.5), endpoint=False)
        ham = (0.3 * np.sin(2 * np.pi * 220 * tt)).astype("float32")
        raw = tmp / "ham.wav"
        sf.write(str(raw), ham, sr, subtype="PCM_16")
        with patch.object(app, "OUTPUT_DIR", tmp):
            sifir = app.apply_effects_ui(str(raw), {k: 0 for k in app._FX_KEYS}, "salon")
            self.assertEqual(sifir[:2], (None, None))  # efektli kopya yok: ham ses kullanılır
            self.assertEqual(app._fx_settings({k: 0 for k in app._FX_KEYS}), [])
            self.assertEqual(app._fx_settings(None), [])
            yol, _, _ = app.apply_effects_ui(str(raw), {"telefon": 60, "oda": 25}, "kilise")
        beklenen = fx.apply(sf.read(str(raw), dtype="float32")[0], sr,
                            [{"ad": "telefon", "yogunluk": 60}, {"ad": "oda", "yogunluk": 25, "on_ayar": "kilise"}])
        cikti, _ = sf.read(yol, dtype="float32")
        self.assertLess(float(np.max(np.abs(cikti - beklenen))), 2 / 32768)
        self.assertEqual(app._fx_values(app._fx_settings({"lofi": 100, "oda": 30}, "kucuk"))[1], "kucuk")

    def test_short_description(self):
        self.assertNotIn("Cızırtı, eski radyo, telefon, telsiz", (ROOT / "app.py").read_text(encoding="utf-8"))


# 7 ---------------------------------------------------------------------------------------------
class SekmeGecisiTests(unittest.TestCase):
    def test_tab_ink_glides_and_respects_reduced_motion(self):
        js, css = app._SEKME_JS, app._CSS
        self.assertIn("sv-tab-ink", js)
        self.assertIn("offsetLeft", js)  # fiziksel konum: RTL'de de doğru yöne
        self.assertIn("prefers-reduced-motion", js)
        self.assertRegex(css, r"#sv-tabs \.sv-tab-ink \{[^}]*transition: transform")
        self.assertIn("@media (prefers-reduced-motion: reduce) { #sv-tabs .sv-tab-ink { transition: none", css)
        self.assertIn(app._SEKME_JS.strip()[:40], app._page_js("tr") if hasattr(app, "_page_js") else app._SEKME_JS)


# 8 ---------------------------------------------------------------------------------------------
class BenzerlikUyarisiTests(_GeciciSesler):
    def test_similarity_note_bright_red_and_readable(self):
        bilgi = app._mode_info("benim-sesim", "Sakin", "Merhaba.")
        self.assertIn(f'<span class="sv-danger">{app.SIMILARITY_NOTE}</span>', bilgi)
        self.assertIn(".sv-danger, #preview-box .sv-danger { color: #DC0000", app._CSS)
        for zemin in ("#FFFFFF", "#F4F1EC", "#FAF8F5"):
            self.assertGreaterEqual(_kontrast("#DC0000", zemin), 4.5, zemin)
        # Nötr (devam kipi): uyarı yok.
        self.assertNotIn("sv-danger", app._mode_info("benim-sesim", "Nötr", ""))

    def test_clone_tip_same_rule(self):
        self.assertIn('<p class="sv-fine sv-danger-note">', (ROOT / "app.py").read_text(encoding="utf-8"))
        self.assertIn(".sv-fine.sv-danger-note { color: #DC0000;", app._CSS)


# 9 ---------------------------------------------------------------------------------------------
class GeciciIletiTests(_Ortak):
    def test_results_are_toasts_not_persistent_status(self):
        with patch.object(app.gr, "Success") as balon:
            app._bildir("Kuyruğa eklendi: **1.** sırada")
        balon.assert_called_once_with("Kuyruğa eklendi: <b>1.</b> sırada", duration=5, title="")
        for fn in (app.kuyruga_ekle_kutuphane_ui, app.kuyruga_ekle_klon_ui):
            bagli = self.fns(fn)
            self.assertEqual(len(bagli), N, fn.__name__)
            self.assertTrue(all(f.outputs == [] for f in bagli), fn.__name__)  # Sonuç kartına yazmaz
        for f in self.fns(app.delete_voice_ui):
            self.assertNotIn("Markdown", [type(o).__name__ for o in f.outputs])
        for f in self.fns(app.ref_lib_save_ui) + self.fns(app.save_designed_ui):
            self.assertNotIn("Markdown", [type(o).__name__ for o in f.outputs])

    def test_toast_title_hidden(self):
        self.assertIn(".toast-body.success .toast-title { display: none", app._CSS)


class SilmeTests(_GeciciSesler):
    def test_delete_opens_modal_and_cancel_keeps_voice(self):
        out = app.kart_komut_ui("Nötr", "", SimpleNamespace(_data={"act": "sil", "id": "benim-sesim"}))
        self.assertEqual(out[4], "benim-sesim")
        self.assertEqual(out[5], app.gr.update(visible=True))
        self.assertIn("silinsin mi?", out[6])
        # Hazır ses için onay açılmaz.
        hazir = app.kart_komut_ui("Nötr", "", SimpleNamespace(_data={"act": "sil", "id": "hazir-anlatici"}))
        self.assertEqual(hazir[5], app.gr.update())
        # Evet, sil: silinir, pencere kapanır, ileti anlık bildirim.
        with patch.object(app.gr, "Success") as balon:
            sonuc = app.delete_voice_ui("benim-sesim", "benim-sesim")
        self.assertIsNone(vl.get_voice("benim-sesim"))
        self.assertEqual(sonuc[1], app.RANDOM_VOICE)
        self.assertEqual(sonuc[3], app.gr.update(visible=False))
        self.assertEqual(balon.call_args.args[0], "Ses silindi.")


# 10 --------------------------------------------------------------------------------------------
class OnayPencereleriTests(_Ortak):
    def test_all_confirmations_are_modals(self):
        kaynak = (ROOT / "app.py").read_text(encoding="utf-8") + (ROOT / "kuyruk_arayuz.py").read_text(encoding="utf-8")
        self.assertNotIn("sv-confirm", kaynak)
        pencereler = self.sinifli("Column", "sv-modal")
        # Sayfa başına: ses silme, Hızlı Mod'u kaldır, kuyruğu boşalt, içe aktarma önizlemesi, hata raporu
        # (hata raporu düğmesi olan 5 sekmenin her birinde), 1.4.5'ten beri "Şimdi güncelle" kuyruk uyarısı
        # ve Ses Klonlama › Kütüphaneye ekle = 11.
        self.assertEqual(len(pencereler), 11 * N)
        self.assertTrue(all(p.visible is False for p in pencereler))  # açılışta kapalı
        for metin in ("Escape", "'Tab'", "aria-modal", "role", "dialog"):
            self.assertIn(metin, app._MODAL_JS)
        self.assertIn(".sv-btn.sv-modal-danger { color: #fff !important; background: #C4201B", app._CSS)

    def test_cancel_buttons_only_close(self):
        vazgec = {b._id for b in self.sinifli("Button", "sv-modal-cancel")}
        self.assertGreaterEqual(len(vazgec), 4 * N)
        for f in self.demo.fns.values():
            if not any(tid in vazgec and ev == "click" for tid, ev in f.targets) or f.fn is None:
                continue
            if f.inputs:  # hata raporu Vazgeç'i gibi girdisi olanlar başka testlerde
                continue
            out = f.fn()
            out = out if isinstance(out, tuple) else (out,)
            kapanan = [o for o, b in zip(out, f.outputs) if "sv-modal" in (b.elem_classes or [])]
            self.assertEqual(kapanan, [app.gr.update(visible=False)])  # yalnız pencere kapanır


# 11 --------------------------------------------------------------------------------------------
class MarkaBaglantisiTests(unittest.TestCase):
    def test_brand_opens_only_hamaratlabs(self):
        marka = app._brand()
        self.assertEqual(re.findall(r'href="([^"]+)"', marka), ["https://hamaratlabs.com"])
        self.assertIn('target="_blank"', marka)
        self.assertIn('rel="noopener noreferrer"', marka)
        self.assertEqual(app.BRAND_URL, "https://hamaratlabs.com")

    def test_no_generic_url_bridge_in_desktop(self):
        desktop = (ROOT / "desktop.py").read_text(encoding="utf-8")
        self.assertIn('webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True', desktop)
        api = desktop.split("class ReportApi", 1)[1].split("\nclass ", 1)[0].split("\ndef ", 1)[0]
        yontemler = re.findall(r"\n    def (\w+)", api)
        self.assertEqual([y for y in yontemler if not y.startswith("_")], ["hazirla", "eposta", "kopyala"])
        self.assertNotRegex(api, r"webbrowser|open_url|startfile|\bopen\(")


# 12 --------------------------------------------------------------------------------------------
class SeedSiniriTests(_Ortak):
    def test_seed_parse_bounds(self):
        en = app.SEED_EN_FAZLA
        self.assertEqual(en, 2 ** 32 - 1)
        for gecerli, beklenen in (("0", 0), ("42", 42), (str(en), en), (" 7 ", 7), ("٤٢", 42)):
            self.assertEqual(app.seed_coz(gecerli), beklenen, gecerli)
        for gecersiz in ("", "-1", str(en + 1), "1.5", "abc", "1e3", None, True):
            self.assertIsNone(app.seed_coz(gecersiz), gecersiz)

    def test_seed_fields_digit_only_with_visible_bound(self):
        alanlar = self.sinifli("Textbox", "sv-seed-alan")
        self.assertEqual(len(alanlar), 5 * N)  # 4 aday + Hızlı Mod
        for a in alanlar:
            self.assertEqual(a.max_length, len(str(app.SEED_EN_FAZLA)))
            self.assertIn(f"0–{app.SEED_EN_FAZLA}", a.label)
        js = app._SEED_JS
        self.assertIn(f"const EN = {app.SEED_EN_FAZLA};", js)
        self.assertIn("replace(/[^0-9]+/g, '')", js)
        self.assertIn(app._SEED_JS.strip()[:30], app._page_js("tr") if hasattr(app, "_page_js") else js)

    def _hizli(self, seed):
        motor = SimpleNamespace(synthesize=lambda *a, **k: (_ for _ in ()).throw(AssertionError("motor")))
        durum = SimpleNamespace(ready=False)
        with patch.object(app, "_accel_block_reason", return_value=None), \
             patch.object(app.ema_motor, "ema_status", return_value=durum), \
             patch.object(app, "_fast_engine", return_value=motor):
            gen = app._fast_generate_ui("Merhaba.", 1.0, seed, False, "tr")
            next(gen)
            with self.assertRaises(app.gr.Error) as ctx:
                next(gen)
        return getattr(ctx.exception, "message", str(ctx.exception))

    def test_fast_mode_seed_server_side(self):
        sinir = f"Seed 0 ile {app.SEED_EN_FAZLA} arasında bir tam sayı olmalı."
        for kotu in ("-1", str(app.SEED_EN_FAZLA + 1), "abc", "3.5"):
            self.assertEqual(self._hizli(kotu), sinir, kotu)
        # Sınır içi ve boş: seed denetiminden geçer (sonraki adım: Hızlı Mod kurulu değil).
        for iyi in ("", None, "0", str(app.SEED_EN_FAZLA)):
            self.assertIn("Hızlı Mod kurulu değil", self._hizli(iyi), iyi)

    def test_candidate_seed_server_side(self):
        with patch.object(app, "_aday_sesi", side_effect=AssertionError("model")):
            for kotu in ("-3", str(app.SEED_EN_FAZLA + 1), "x"):
                with self.assertRaises(app.gr.Error):
                    gen = app.design_candidates("a calm voice", "Merhaba.", "Dengeli", kotu, "22", "33", "44",
                                                [None] * 4, *[None] * 8)
                    for _ in gen:
                        pass


# 13 --------------------------------------------------------------------------------------------
class DosyaIndirmeTests(_Ortak):
    def test_every_download_file_field_has_the_clear_button_look(self):
        indirme = [b for b in self.blocks if type(b).__name__ == "File" and b.interactive is False]
        self.assertTrue(indirme)
        self.assertTrue(all("sv-dlfile" in (b.elem_classes or []) for b in indirme),
                        [b.label for b in indirme if "sv-dlfile" not in (b.elem_classes or [])])
        css = app._CSS
        self.assertIn(".sv-dlfile td.download a::after { content: var(--sv-indir", css)
        self.assertIn("white-space: normal !important; overflow-wrap: anywhere;", css)  # dosya adı kesilmez


if __name__ == "__main__":
    unittest.main()
