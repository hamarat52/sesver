"""1.4.3: aday ve sonuç oynatıcıları.

- Tek oynatıcı: bir ses çalmaya başlayınca çalan öteki ses duraklar (_TEK_OYNATICI_JS, node ile gerçek JS).
- Yeni ses baştan çalar: her çıktı oynatıcısının değeri değişince oynatma konumu 0'a çekilir
  (Gradio 6 konumu değerden ayrı tutar; yeni ses eski konumdan başlıyordu).
"""
import json
import shutil
import subprocess
import unittest

import app


@unittest.skipUnless(shutil.which("node"), "node yok")
class TekOynaticiJsTests(unittest.TestCase):
    """Sayfadaki ve Gradio'nun sayfaya eklemediği (dalga oynatıcısı) <audio> öğeleri aynı kurala uyar."""

    HARNESS = r"""
const JS = %s;
const listeners = {};
globalThis.document = {addEventListener: (t, f, cap) => { listeners[t] = {f, cap}; }};
class HTMLMediaElement {
  constructor(ad) { this.ad = ad; this.paused = true; }
  play() { this.paused = false; return Promise.resolve(); }
  pause() { this.paused = true; }
}
globalThis.HTMLMediaElement = HTMLMediaElement;
(0, eval)(JS);
(0, eval)(JS);  // ikinci kez yüklenmek play()'i iki kez sarmaz
const [a1, a2, a3, a4] = ['aday1', 'aday2', 'aday3', 'sayfada'].map((ad) => new HTMLMediaElement(ad));
const st = () => [a1, a2, a3, a4].filter((a) => !a.paused).map((a) => a.ad);
const out = {};
a1.play(); out.bir = st();
a3.play(); out.ikinci = st();
a3.play(); out.ayni = st();
a3.pause(); a2.play(); out.duraklamisken = st();
// Sayfadaki <audio> kendi başına (ör. autoplay) çalarsa yalnız "play" olayı gelir.
a4.paused = false; listeners.play.f({target: a4}); out.olay = st();
listeners.play.f({target: {}}); out.medyaDegil = st();
out.yakalama = listeners.play.cap === true;
out.sarmal = HTMLMediaElement.prototype.play.toString().includes('tek(this)');
console.log(JSON.stringify(out));
"""

    def run_js(self):
        code = self.HARNESS % json.dumps(app._TEK_OYNATICI_JS)
        r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_starting_one_player_pauses_the_other(self):
        out = self.run_js()
        self.assertEqual(out["bir"], ["aday1"])
        self.assertEqual(out["ikinci"], ["aday3"])  # aday 1 çalarken aday 3: aday 1 durur
        self.assertEqual(out["ayni"], ["aday3"])
        self.assertEqual(out["duraklamisken"], ["aday2"])
        self.assertEqual(out["olay"], ["sayfada"])
        self.assertEqual(out["medyaDegil"], ["sayfada"])
        self.assertTrue(out["yakalama"])
        self.assertTrue(out["sarmal"])

    def test_page_script_includes_it(self):
        # Her dil sayfasının açılış betiğinde (demo.load js); ortak _JS'e eklenmez.
        for lang in app.i18n.LANGUAGES:
            self.assertIn(app._TEK_OYNATICI_JS, app._page_js(lang), lang)


class YeniSesBastanTests(unittest.TestCase):
    """Her sayfadaki (11 dil) her çıktı oynatıcısı değişince konumu 0'a çeken bir olaya bağlı."""

    @classmethod
    def setUpClass(cls):
        cls.demo = app.build_app()
        cls.comps = {c["id"]: c for c in cls.demo.config["components"]}

    def audios(self, cikti):
        # Çıktı oynatıcısı: interactive=False. Girdi (mikrofon, klon referansı): interactive verilmemiş.
        return [c for c in self.comps.values() if c.get("type") == "audio"
                and (c["props"].get("interactive") is False) is cikti]

    def reset_deps(self):
        out = {}
        for dep in self.demo.config["dependencies"]:
            for target, event in dep["targets"]:
                if event == "change" and self.comps.get(target, {}).get("type") == "audio":
                    out.setdefault(target, []).append(dep)
        return out

    def test_every_output_player_resets_position_on_new_audio(self):
        cikti = self.audios(True)
        # Ses Kütüphanesi (örnek, üretilen, efektli), 4 aday, hazırlanan kayıt, klon, Hızlı Mod, kuyruk: dil başına 11
        self.assertEqual(len(cikti), 11 * 11)
        deps = self.reset_deps()
        for c in cikti:
            with self.subTest(etiket=c["props"].get("label"), id=c["id"]):
                (dep,) = deps.get(c["id"], [None])
                self.assertIsNotNone(dep)
                self.assertEqual(dep["outputs"], [c["id"]])
                self.assertEqual(dep["inputs"], [])
                self.assertFalse(dep["queue"])
                fn = self.demo.fns[dep["id"]].fn
                self.assertEqual(fn(), app.gr.update(playback_position=0))

    def test_input_players_are_untouched(self):
        deps = self.reset_deps()
        girdi = self.audios(False)  # mikrofon kaydı, klon referansı
        self.assertTrue(girdi)
        for c in girdi:
            self.assertNotIn(c["id"], deps, c["props"].get("label"))

    def test_candidate_players_are_covered(self):
        deps = self.reset_deps()
        adaylar = [c for c in self.audios(True) if "sv-cand-audio" in (c["props"].get("elem_classes") or [])]
        self.assertEqual(len(adaylar), 4 * 11)
        self.assertTrue(all(c["id"] in deps for c in adaylar))


if __name__ == "__main__":
    unittest.main()
