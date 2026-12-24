"""Mikrofonla kayıt (1.4.2; 1.4.5'ten beri yalnız Ses Klonlama › Referans ses kartında).

Kayıt pencerede/tarayıcıda alınır (_REF_JS: izin, cihaz seçici, Web Audio ile 16-bit mono WAV) ve gizli
referans bileşenine dosya olarak yüklenir; sonrası seçilen dosyayla aynıdır: aynı hazırlık (audio_prep),
aynı 1–30 sn klon denetimi, aynı yazıya dökme. İzin reddi / cihaz yok iletileri sayfanın dilinde; Mac
paketi mikrofon iznini isteyebilir (Info.plist + entitlement). Model yüklenmez; ağ çağrılmaz.
"""
import json
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

import app
import audio_prep
import i18n

ROOT = Path(__file__).resolve().parent.parent
SR = 44100
MIC_KEYS = [
    "Mikrofon kaydı", "Mikrofon izni bekleniyor. Açılan pencerede izin verin.",
    "Mikrofon izni verilmedi. Sistem Ayarları > Gizlilik ve Güvenlik > Mikrofon'da SesVer'i açın, SesVer'i "
    "yeniden başlatıp tekrar deneyin ya da dosya yükleyin.",
    "Mikrofon izni verilmedi. Ayarlar > Gizlilik ve güvenlik > Mikrofon'da masaüstü uygulamalarına izin verin, "
    "SesVer'i yeniden açıp tekrar deneyin ya da dosya yükleyin.",
    "Mikrofon izni verilmedi. Adres çubuğundaki simgeden ve sistem ayarlarından tarayıcınıza izin verip tekrar "
    "deneyin ya da dosya yükleyin.",
    "Mikrofon bulunamadı. Bir mikrofon bağlayıp tekrar deneyin ya da dosya yükleyin.",
    "Mikrofon açılamadı; başka bir uygulama kullanıyor olabilir. Onu kapatıp tekrar deneyin ya da dosya yükleyin.",
    "Bu pencerede mikrofon kaydı kullanılamıyor. Dosya yükleyerek devam edin.",
    "Mikrofon açılamadı. Tekrar deneyin ya da dosya yükleyin.",
    "{sn} sn · süre uygun", "{sn} sn · en az 1 sn gerekir", "{sn} sn · kabul edilir; 3–15 sn önerilir",
    "{sn} sn · kabul edilir; 3–15 sn daha iyi sonuç verir", "{sn} sn · 30 sn'yi geçti; silip daha kısa kaydedin",
    "Varsayılan mikrofon", "Mikrofon {n}", "Kaydı başlat", "Kaydediliyor", "Mikrofonla kaydet",
]
# 1.4.4'teki Gradio kaydedicisine ve Dosya yükle'deki 8–20 sn göstergesine özel metinler: kalktı.
KALKAN_MIC_KEYS = [
    "Mikrofonla kaydedin", "{sn} sn · en az 8 sn konuşun",
    "{sn} sn · 20 sn'yi geçti, kullanılacak aralığı sonra seçersiniz",
    "Kaydet'e basın, 8–20 saniye konuşun ve Durdur'a basın. Dinleyin; beğenmezseniz silip yeniden kaydedin. "
    "Kayıt yalnız bu bilgisayarda kalır.",
    "Mikrofonla kaydetmek için kutunun altındaki mikrofon simgesine, sonra Kaydet'e basın. 3–15 saniye konuşup "
    "Durdur'a basın; dinleyin, beğenmezseniz silip yeniden kaydedin. Kayıt yalnız bu bilgisayarda kalır.",
]


def recorder_wav(path, speech_s, lead_s=0.6, tail_s=0.8):
    """Tarayıcı kaydedicisinin yükleyebileceği biçim: 44.1 kHz, stereo, 16-bit PCM; başta/sonda sessizlik."""
    t = np.arange(int(speech_s * SR)) / SR
    speech = (0.3 * np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    mono = np.concatenate([np.zeros(int(lead_s * SR), np.float32), speech, np.zeros(int(tail_s * SR), np.float32)])
    sf.write(str(path), np.stack([mono, mono], axis=1), SR, subtype="PCM_16")
    return str(path)


def _demo():
    with patch.object(app.guncelleme.urllib.request, "urlopen", side_effect=AssertionError("ağ çağrıldı")):
        return app.build_app()


class RecorderUiTests(unittest.TestCase):
    """Kaydedici (Referans ses kartı): her dil sayfasında, iletiler sayfanın dilinde, kurallar sunucuyla aynı."""

    @classmethod
    def setUpClass(cls):
        cls.demo = _demo()
        cls.comps = cls.demo.config["components"]

    def _kayitcilar(self):
        return [str(c["props"].get("value")) for c in self.comps if c["type"] == "html"
                and "sv-ref-kayitci" in str(c["props"].get("value"))]

    def test_recorder_on_every_language_page_in_its_language(self):
        kayitci = self._kayitcilar()
        self.assertEqual(len(kayitci), len(i18n.LANGUAGES))
        tr = next(h for h in kayitci if "Mikrofon izni verilmedi" in h)
        en = next(h for h in kayitci if "Microphone permission was not given" in h)
        for h in (tr, en):
            for anahtar in ("wait", "denied-mac", "denied-win", "denied-browser", "nodevice", "busy", "unsupported",
                            "error", "ok", "cshort", "cbrief", "clong", "cover", "varsayilan", "numarali", "tur",
                            "yuklenemedi", "dinle", "duraklat", "steps", "en-fazla", "cetvel"):
                self.assertRegex(h, rf'data-{anahtar}="[^"]+"')
            self.assertIn("{sn}", h)
            self.assertIn('accept=".wav,.mp3,.m4a', h)  # yalnız Dosya yükle'nin kabul ettiği biçimler
        self.assertIn("Sistem Ayarları &gt; Gizlilik ve Güvenlik &gt; Mikrofon", tr)
        self.assertIn("System Settings &gt; Privacy &amp; Security &gt; Microphone", en)
        self.assertIn("Kayıt ve dosya yalnız bu bilgisayarda kalır.", tr)

    def test_duration_rule_matches_server_limits(self):
        kural = app._REF_KURAL
        self.assertEqual(kural[0][0], app.REF_KLON_EN_AZ)  # generate_audio: 1 <= süre
        self.assertAlmostEqual(kural[-2][0], app.REF_KLON_EN_FAZLA, delta=0.1)  # süre <= 30
        self.assertEqual([k[1] for k in kural], ["cshort", "cbrief", "ok", "clong", "cover"])
        self.assertEqual((app.REF_KLON_EN_AZ, app.REF_KLON_EN_FAZLA), (1.0, 30.0))
        html = app._ref_kaydedici_html()
        self.assertIn('class="sv-ref-bant" style="left:8.33%;width:33.33%"', html)  # turuncu bant 3–15 sn / 36
        for im in (0, 3, 8, 15, 20, 30):
            self.assertIn(f">{im}</span>", html)
        self.assertLessEqual(app.REF_KAYIT_EN_FAZLA, 60)  # unutulan kayıt büyümez

    def test_js_runs_on_every_page_and_distinguishes_window_and_browser(self):
        for lang in ("tr", "en", "ar"):
            self.assertIn(app._REF_JS.strip()[:60], app._page_js(lang))
        self.assertNotIn("_MIC_JS", dir(app))  # Gradio kaydedicisi yardımcısı kalktı
        for ad, anahtar in (("NotAllowedError", "izinYok()"), ("NotFoundError", "'nodevice'"),
                            ("NotReadableError", "'busy'")):
            satir = next(s for s in app._REF_JS.splitlines() if ad in s)
            self.assertIn(anahtar, satir)
        self.assertIn("window.pywebview", app._REF_JS)
        self.assertIn("enumerateDevices", app._REF_JS)
        self.assertIn("deviceId: { exact: id }", app._REF_JS)  # seçilen cihazla kayıt
        # Ses yalnız yerel sunucuya, Gradio'nun kendi yükleme girdisiyle gider; başka ağ çağrısı yok.
        for yasak in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket(", "http://", "https://"):
            self.assertNotIn(yasak, app._REF_JS)

    def test_texts_translated_without_em_dash_and_old_ones_removed(self):
        kaynak = json.loads((ROOT / "locales" / "_kaynak.json").read_text(encoding="utf-8"))
        for k in MIC_KEYS:
            self.assertIn(k, kaynak)
            self.assertNotIn("\u2014", k)
        for k in KALKAN_MIC_KEYS:
            self.assertNotIn(k, kaynak)
        for lang in i18n.LANGUAGES:
            if lang == i18n.DEFAULT:
                continue
            d = json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in MIC_KEYS:
                with self.subTest(dil=lang, anahtar=k[:30]):
                    self.assertTrue(d.get(k, "").strip())
                    self.assertNotIn("\u2014", d[k])
                    self.assertEqual(re.findall(r"\{[^{}]*\}", k), re.findall(r"\{[^{}]*\}", d[k]))
        for lang in ("tr", "en", "ar"):
            with i18n.use(lang):
                self.assertNotIn("\u2014", app._ref_kaydedici_html())


@unittest.skipUnless(shutil.which("node"), "node yok")
class RecorderJsBehaviourTests(unittest.TestCase):
    """_REF_JS gerçek JavaScript olarak çalışır (node, en küçük DOM taklidi); saf yardımcıları
    (window.__svRefAraclar) denenir: hata → ileti, süre kuralı, WAV kodlama, bölüm sınırları."""

    HARNESS = r"""
const REF_JS = %s;
const senaryo = %s;
globalThis.window = senaryo.pywebview ? {pywebview: {}} : {};
Object.defineProperty(globalThis, 'navigator', {value: {platform: senaryo.platform || 'MacIntel',
  userAgent: senaryo.platform || 'MacIntel'}, configurable: true});
globalThis.localStorage = {getItem: () => null, setItem() {}};
globalThis.document = {getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
  addEventListener() {}};
(0, eval)(REF_JS);
const A = window.__svRefAraclar;
const out = {};
out.neden = ['NotAllowedError', 'SecurityError', 'NotFoundError', 'OverconstrainedError', 'NotReadableError',
             'AbortError', 'TypeError'].map((n) => A.neden({name: n}));
const kural = senaryo.kural;
out.kural = [0.5, 2, 9, 15.04, 22, 31].map((s) => A.kuralSec(kural, s)[1]);
const sr = 48000, n = sr * (senaryo.saniye || 1);
const parca = new Float32Array(n);
for (let i = 0; i < n; i++) parca[i] = 0.5 * Math.sin(2 * Math.PI * 220 * i / sr);
parca[0] = 2; parca[1] = -2;  // taşma kırpılır
const buf = Buffer.from(A.wavBayt([parca.subarray(0, n / 2), parca.subarray(n / 2)], sr));
out.wav = buf.toString('base64');
const s = {lo: 0.5, hi: 25.5, enAz: 8, enCok: 20};
out.aralik = [
  A.aralikSinirla('son', 30, {a: 0.5, b: 20.5}, s),      // en çok 20 sn, sona kadar
  A.aralikSinirla('son', 3, {a: 0.5, b: 20.5}, s),       // en az 8 sn
  A.aralikSinirla('bas', -4, {a: 2, b: 14}, s),          // baştaki sessizliğin içine girmez
  A.aralikSinirla('bas', 10, {a: 2, b: 14}, s),          // en az 8 sn
  A.aralikSinirla('pencere', 50, {a: 2, b: 14}, s, {a: 2, b: 14}),   // pencere sona dayanır, uzunluk aynı
];
out.sure = [A.sn(9.26), A.dk(65.4)];
process.stdout.write(JSON.stringify(out) + '\n', () => process.exit(0));  // büyük çıktı boru üstünde kesilmesin
"""

    def run_js(self, **senaryo):
        senaryo.setdefault("kural", app._REF_KURAL)
        code = self.HARNESS % (json.dumps(app._REF_JS), json.dumps(senaryo))
        r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_errors_map_to_messages_by_window(self):
        mac = self.run_js(pywebview=True, platform="MacIntel")["neden"]
        self.assertEqual(mac, ["deniedMac", "deniedMac", "nodevice", "nodevice", "busy", "busy", "error"])
        self.assertEqual(self.run_js(pywebview=True, platform="Win32")["neden"][0], "deniedWin")
        self.assertEqual(self.run_js(pywebview=False, platform="MacIntel")["neden"][0], "deniedBrowser")

    def test_live_duration_rule(self):
        self.assertEqual(self.run_js()["kural"], ["cshort", "cbrief", "ok", "ok", "clong", "cover"])

    def test_section_bounds(self):
        aralik = self.run_js()["aralik"]
        self.assertEqual(aralik, [{"a": 0.5, "b": 20.5}, {"a": 0.5, "b": 8.5}, {"a": 0.5, "b": 14},
                                  {"a": 6, "b": 14}, {"a": 13.5, "b": 25.5}])
        self.assertEqual(self.run_js()["sure"], ["9.3", "1:05"])

    def test_browser_wav_is_read_by_the_server_like_a_file(self):
        import base64
        veri = base64.b64decode(self.run_js(saniye=10)["wav"])
        with tempfile.TemporaryDirectory() as d:
            yol = Path(d) / f"{app.REF_MIK_DOSYA}.wav"
            yol.write_bytes(veri)
            info = sf.info(str(yol))
            self.assertEqual((info.samplerate, info.channels, info.subtype), (48000, 1, "PCM_16"))
            self.assertAlmostEqual(info.duration, 10, places=3)
            ses, _ = sf.read(str(yol), dtype="int16")
            self.assertEqual((int(ses[0]), int(ses[1])), (32767, -32768))  # taşma kırpıldı
            with patch.object(app, "OUTPUT_DIR", Path(d) / "out"):
                durum, kart, *_ = app.ref_check_ui(str(yol))
            self.assertIn("Mikrofon kaydı", kart)
            self.assertIn("Kütüphaneye uygun", kart)
            self.assertAlmostEqual(durum["dur"], 10, delta=0.1)


class CloneReferenceMicTests(unittest.TestCase):
    """Kayıt da dosya da aynı referans değeridir: klonlama ve kuyruk 1–30 sn denetimi, Otomatik yazıya dök.
    Model yüklenmez (get_model / Whisper taklit)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_recording_is_checked_like_a_file(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        model = SimpleNamespace(tts_model=SimpleNamespace(sample_rate=48000), generate=Mock(return_value=np.zeros(4800)))
        uygun = recorder_wav(self.tmp / f"{app.REF_MIK_DOSYA}.wav", 8)
        dosya = self.tmp / "yuklenen.wav"
        shutil.copy(uygun, dosya)
        with patch.object(app, "OUTPUT_DIR", self.tmp / "out"), patch.object(app, "get_model", return_value=model):
            for ref in (uygun, str(dosya)):
                list(app._clone_generate("Merhaba.", ref, "Nötr", None))
                # Klonlama sonucu bugünkü yol: referans aynen modele gider (hazırlanmış kopya değil).
                self.assertEqual(model.generate.call_args.kwargs.get("reference_wav_path"), ref)
        for sn, lead, tail in ((31, 0.6, 0.8), (0.4, 0.1, 0.1)):  # 30 sn üstü / 1 sn altı: ikisi de aynı ret
            kayit = recorder_wav(self.tmp / f"audio-{sn}.wav", sn, lead_s=lead, tail_s=tail)
            kopya = self.tmp / f"dosya-{sn}.wav"
            shutil.copy(kayit, kopya)
            for ref in (kayit, str(kopya)):
                with self.subTest(sn=sn, ref=Path(ref).name), patch.object(app, "get_model") as load:
                    with self.assertRaisesRegex(app.gr.Error, "1–30 saniyelik"):
                        list(app._clone_generate("Merhaba.", ref, "Nötr", None))
                    load.assert_not_called()
                    with self.assertRaisesRegex(app.gr.Error, "1–30 saniyelik"):
                        app.kuyruga_ekle_klon_ui("Merhaba.", ref, "Nötr", "")

    def test_short_reference_still_clones(self):
        # 8 sn altı: kütüphaneye eklenemez ama klonlama çalışır (Yusuf'un durumu).
        from types import SimpleNamespace
        from unittest.mock import Mock
        model = SimpleNamespace(tts_model=SimpleNamespace(sample_rate=48000), generate=Mock(return_value=np.zeros(4800)))
        kisa = recorder_wav(self.tmp / f"{app.REF_MIK_DOSYA}.wav", 5)
        with patch.object(app, "OUTPUT_DIR", self.tmp / "out"):
            durum = app.ref_check_ui(kisa)
            self.assertFalse(durum[5]["interactive"])
            with patch.object(app, "get_model", return_value=model):
                list(app._clone_generate("Merhaba.", kisa, "Nötr", "Bu benim sesim."))
        self.assertEqual(model.generate.call_args.kwargs.get("prompt_wav_path"), kisa)

    def test_auto_transcribe_runs_on_the_recording(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        kayit = recorder_wav(self.tmp / "audio.wav", 5)
        whisper = Mock(transcribe=Mock(return_value=([SimpleNamespace(text=" Bu benim sesim. ")], None)))
        with patch.object(app, "_get_whisper", return_value=whisper):
            self.assertEqual(app.auto_transcribe(kayit), "Bu benim sesim.")
        self.assertEqual(whisper.transcribe.call_args.args[0], kayit)  # kaydın kendisi, değişmeden

    def test_audio_prep_reports_trim_offset(self):
        kayit = recorder_wav(self.tmp / "audio.wav", 10, lead_s=1.0, tail_s=1.0)
        info = audio_prep.analyze(kayit)
        self.assertAlmostEqual(info["raw_duration"], 12, places=2)
        self.assertAlmostEqual(info["offset"], 0.95, delta=0.06)  # 50 ms pay
        self.assertAlmostEqual(info["duration"], 10.1, delta=0.1)


class MacPackagingTests(unittest.TestCase):
    def test_info_plist_has_microphone_usage(self):
        with open(ROOT / "SesVer.app" / "Contents" / "Info.plist", "rb") as f:
            info = plistlib.load(f)
        metin = info["NSMicrophoneUsageDescription"]
        self.assertIn("mikrofon", metin)
        self.assertIn("microphone", metin)
        self.assertNotIn("\u2014", metin)
        # DMG paketinde silinen anahtarlar yalnız klasör izinleri; mikrofon metni kalır.
        rel = (ROOT / "macos" / "release_mac.sh").read_text(encoding="utf-8")
        silinen = rel.split("for k in ")[1].split("; do")[0]
        self.assertNotIn("NSMicrophoneUsageDescription", silinen)
        self.assertIn('cp "$SRC/SesVer.app/Contents/Info.plist"', rel)

    def test_entitlements_only_audio_input(self):
        with open(ROOT / "macos" / "SesVer.entitlements", "rb") as f:
            ent = plistlib.load(f)
        self.assertEqual(ent, {"com.apple.security.device.audio-input": True})
        doc = (ROOT / "docs" / "macos-yayin.md").read_text(encoding="utf-8")
        self.assertIn("requires entitlement com.apple.security.device.audio-input but it is missing", doc)


class WindowsCiSmokeTests(unittest.TestCase):
    """windows-installer.yml: mikrofon duman testi ayrı bir job; başarısızlık kırmızı, yayın akışı aynı."""

    @classmethod
    def setUpClass(cls):
        import yaml
        cls.wf = yaml.safe_load((ROOT / ".github" / "workflows" / "windows-installer.yml").read_text(encoding="utf-8"))

    def test_job_runs_the_tool_in_the_real_window_with_fake_device(self):
        job = self.wf["jobs"]["mikrofon-duman"]
        self.assertEqual(job["runs-on"], "windows-latest")
        self.assertEqual(job["permissions"], {"contents": "read"})
        adim = next(s for s in job["steps"] if s.get("name", "").startswith("Mikrofon kaydı duman testi"))
        self.assertNotIn("continue-on-error", adim)
        self.assertNotIn("continue-on-error", job)
        bayrak = adim["env"]["SV_CI_WEBVIEW2_BAYRAKLARI"]
        for b in ("--remote-debugging-port=9222", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"):
            self.assertIn(b, bayrak)
        run = adim["run"]
        self.assertIn("-ArgumentList '-E', '-s', 'desktop.py'", run)  # tarayıcı değil, kısayolla aynı gerçek pencere
        self.assertIn(r"python-embed\pythonw.exe", run)
        self.assertIn(r"tools\mikrofon_duman.py --cdp http://127.0.0.1:9222 --uygulama http://127.0.0.1:7860", run)
        self.assertIn("--bekle 300 --cdp-bekle 90", run)  # açılmazsa 5 dk, açıldıysa port için 90 sn
        self.assertNotIn("--alan", run)  # varsayılan "hepsi": Ses Oluştur ve Ses Klonlama birlikte
        self.assertIn("if ($kod -ne 0) { throw", run)
        self.assertIn("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8", run)

    def test_webview2_flags_go_through_hklm_policy_because_the_runner_is_elevated(self):
        # 1.4.2'nin ikinci CI koşusu: WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS ortam değişkeniyle 9222
        # hiç açılmadı. GitHub'ın Windows makineleri yönetici (UAC kapalı) çalışır; WebView2 150+
        # yükseltilmiş süreçte WEBVIEW2_* değişkenlerini yok sayar, HKLM ilkesini okur
        # (MicrosoftEdge/WebView2Feedback#5640). Biçim: ...\WebView2\AdditionalBrowserArguments
        # anahtarı, değer adı ana sürecin dosya adı (CreateCoreWebView2EnvironmentWithOptions).
        adim = next(s for s in self.wf["jobs"]["mikrofon-duman"]["steps"]
                    if s.get("name", "").startswith("Mikrofon kaydı duman testi"))
        run = adim["run"]
        self.assertIn(r"'HKLM:\SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments'", run)
        self.assertIn("New-ItemProperty -Path $pol -Name 'pythonw.exe' -PropertyType String "
                      "-Value $env:SV_CI_WEBVIEW2_BAYRAKLARI", run)
        self.assertNotIn("-Name '*'", run)  # yalnız SesVer'in süreci, bütün WebView2 uygulamaları değil
        # İlke SesVer başlatılmadan önce yazılır; tanı (bütünlük düzeyi, WebView2 sürümü, ana sürecin
        # komut satırı, 9222) kanıt dosyasına girer.
        self.assertLess(run.index("New-ItemProperty"), run.index("Start-Process -FilePath $pyw"))
        for tani in ("whoami /groups", "EdgeUpdate\\Clients\\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
                     "Name='msedgewebview2.exe'", "Get-NetTCPConnection -LocalPort 9222",
                     "sesver-mikrofon-tani.txt"):
            self.assertIn(tani, run)
        # Ortam değişkeni yolu kalmadı (yükseltilmiş süreçte etkisiz, yanıltıcı olur).
        self.assertNotIn("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", json.dumps(adim.get("env", {})))

    def test_exit_codes_are_explained_and_powershell_strings_parse(self):
        adim = next(s for s in self.wf["jobs"]["mikrofon-duman"]["steps"]
                    if s.get("name", "").startswith("Mikrofon kaydı duman testi"))
        run = adim["run"]
        for kod in ("1 {", "2 {", "4 {", "5 {"):
            self.assertIn(kod, run)
        # "...$kod: ..." PowerShell'de sürücü önekli değişken sanılır ve betik ayrıştırılamaz
        # (810d368'deki surum notu hatası); çift tırnak içinde $ad: yalnız ${ad}: biçiminde.
        for satir in run.splitlines():
            for parca in re.findall(r'"[^"]*"', satir):
                self.assertNotRegex(parca, r"\$(?!env:|global:|script:)[A-Za-z_]\w*:", satir)

    def test_environment_is_installed_by_the_real_launcher(self):
        # 1.4.2'nin ilk CI koşusu, iş bat'taki kurulumu elle kopyaladığı ve torch-pypi'yi --no-deps'siz
        # kurduğu için düştü. Artık kurulum yalnız WINDOWS_BASLAT.bat /yalniz-kurulum ile yapılır:
        # job'da paket listesi, pip bayrağı ya da ayrı Python yoktur (kopya kalmadı, sapma olamaz).
        job = self.wf["jobs"]["mikrofon-duman"]
        adlar = [s.get("name", "") for s in job["steps"]]
        kur_i = next(i for i, a in enumerate(adlar) if a.startswith("SesVer ortamını kur"))
        duman_i = next(i for i, a in enumerate(adlar) if a.startswith("Mikrofon kaydı duman testi"))
        self.assertLess(kur_i, duman_i)
        kur = job["steps"][kur_i]
        self.assertNotIn("continue-on-error", kur)
        run = kur["run"]
        self.assertIn(r'WINDOWS_BASLAT.bat`"", ' + "'/yalniz-kurulum'", run)
        self.assertIn("$durum -notlike '*|tamam'", run)  # bat'ın son durum satırı (sihirbazla aynı biçim)
        self.assertIn(r"python-embed\sesver_kurulum_tamam.txt", run)
        self.assertIn(r"tools\mikrofon_duman.py --paket-denetimi", run)
        tum = "\n".join(s.get("run", "") for s in job["steps"])
        for yasak in ("pip install", "--require-hashes", "--no-deps", "kilit\\", "RUNNER_TOOL_CACHE", ".venv"):
            self.assertNotIn(yasak, tum)

    def test_launcher_first_install_order_and_flags(self):
        # CI artık bat'a güvendiği için bat'ın sırası ve bayrakları burada sabitlenir: pip, torch ve
        # voxcpm --no-deps (torch'un filelock vb. bağımlılıkları temel kilitte hash'li gelir;
        # --no-deps olmadan --require-hashes "versions pinned" hatasıyla düşer), temel kilit en son.
        bat = (ROOT / "WINDOWS_BASLAT.bat").read_text(encoding="utf-8").replace("\r\n", "\n")

        def kurulumlar(bas, son):
            blok = bat.split(f"\n{bas}\n", 1)[1].split(f"\n{son}\n", 1)[0]
            ek, out = None, []
            for satir in blok.splitlines():
                m = re.match(r'set "?SV_EK=([^"]*)"?$', satir.strip())
                if m:
                    ek = m.group(1)
                m = re.match(r'call :kilitli_kur "([^"]+)"$', satir.strip())
                if m:
                    out.append((m.group(1), ek))
            return out

        self.assertEqual(kurulumlar(":ilk_kurulum", ":kurulum_bitti"), [
            (r"kilit\pip.txt", "--no-deps"),
            # 1.4.6: 2-2,6 GB'lık paketin ikinci kopyası pip önbelleğine yazılmasın (az disk).
            (r"kilit\torch-%CUDA_ETIKET%.txt", "--no-deps --no-cache-dir"),
            (r"kilit\torch-pypi.txt", "--no-deps"),
            (r"kilit\voxcpm.txt", "--no-deps"),
            ("%TEMEL_KILIT%", ""),
        ])
        self.assertEqual(kurulumlar(":esitle", ":esitle_hata"), [
            (r"kilit\pip.txt", "--no-deps"),
            ("%TORCH_KILIT%", "--no-deps"),
            (r"kilit\voxcpm.txt", "--no-deps"),
            ("%TEMEL_KILIT%", "%SV_KISIT%"),
        ])
        self.assertIn('set "KILIT_PIP=--require-hashes --only-binary=:all:', bat)
        self.assertIn('"%PYEXE%" -m pip install %KILIT_PIP% %SV_EK% -r "%~1"', bat)

    def test_package_check_lists_what_the_smoke_test_needs(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mikrofon_duman_pk", ROOT / "tools" / "mikrofon_duman.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Pencere (pywebview + WebView2 köprüsü pythonnet), arayüz, ses, yazıya dökme ve model paketleri.
        for ad in ("gradio", "numpy", "soundfile", "scipy", "webview", "pythonnet", "faster_whisper", "torch", "voxcpm"):
            self.assertIn(ad, mod.GEREKLI_PAKETLER)
        self.assertEqual(mod.eksik_paketler(("json", "boyle_bir_paket_yok_sv")), ["boyle_bir_paket_yok_sv"])
        kilit = (ROOT / "kilit" / "windows-x64-py311.txt").read_text(encoding="utf-8")
        for paket in ("gradio==", "numpy==", "soundfile==", "scipy==", "pywebview==", "pythonnet==",
                      "faster-whisper=="):
            self.assertRegex(kilit, rf"(?m)^{re.escape(paket)}")  # Windows temel kilidinde gerçekten var
        self.assertRegex((ROOT / "kilit" / "torch-pypi.txt").read_text(encoding="utf-8"), r"(?m)^torch==")
        self.assertRegex((ROOT / "kilit" / "voxcpm.txt").read_text(encoding="utf-8"), r"(?m)^voxcpm==")

    def test_release_and_existing_jobs_unchanged(self):
        self.assertEqual(self.wf["jobs"]["release"]["needs"], "build")
        self.assertEqual(set(self.wf["jobs"]), {"build", "release", "full-launch", "mikrofon-duman",
                                                 "onarim-duman"})
        for ad in ("mikrofon-duman", "onarim-duman"):
            self.assertNotIn("needs", self.wf["jobs"][ad])

    def test_tool_uses_only_the_standard_library(self):
        # Kilitli Windows paket listesinde WebSocket kütüphanesi yok; araç ek paket istememeli.
        import ast
        kaynak = (ROOT / "tools" / "mikrofon_duman.py").read_text(encoding="utf-8")
        modul = set()
        for n in ast.walk(ast.parse(kaynak)):
            if isinstance(n, ast.Import):
                modul |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                modul.add(n.module.split(".")[0])
        self.assertLessEqual(modul, set(sys.stdlib_module_names))

    def test_websocket_client_roundtrip(self):
        import importlib.util
        import socket
        import struct
        spec = importlib.util.spec_from_file_location("mikrofon_duman", ROOT / "tools" / "mikrofon_duman.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Klon referansı denetimi: sunucudan inen kaydın süresi, sunucunun 1–30 sn sınırıyla.
        with tempfile.TemporaryDirectory() as d:
            veri = Path(recorder_wav(Path(d) / "audio.wav", 10)).read_bytes()
        sure, kanal, genislik = mod.wav_bilgisi(veri)
        self.assertAlmostEqual(sure, 11.4, places=2)
        self.assertEqual((kanal, genislik), (2, 2))
        self.assertEqual((mod.KLON_MIN, mod.KLON_MAX), (1.0, 30.0))
        with self.assertRaises(ValueError):
            mod.wav_bilgisi(b"RIFF bozuk")
        with self.assertRaises(ValueError):  # kayıt yalnız yerel sunucudan indirilir
            mod._yerel_indir("http://example.com/gradio_api/file=/x.wav")
        with self.assertRaises(ValueError):  # yalnız yerel adres
            mod.WebSocket("ws://example.com:9222/devtools/page/x")
        a, b = socket.socketpair()
        ws = object.__new__(mod.WebSocket)
        ws.sock = a
        a.settimeout(20)
        b.settimeout(20)
        ws.send('{"id": 1}')
        b1, b2 = b.recv(2)
        self.assertEqual(b1, 0x81)
        self.assertTrue(b2 & 0x80)  # istemci çerçevesi maskeli
        n = b2 & 0x7F
        mask = b.recv(4)
        veri = bytes(x ^ mask[i % 4] for i, x in enumerate(b.recv(n)))
        self.assertEqual(veri, b'{"id": 1}')
        uzun = ("x" * 70000).encode()

        def gonder():  # soket tamponu küçük: sunucu tarafı ayrı thread'den yazar
            b.sendall(bytes([0x89, 0]))  # ping → pong yanıtlanır, atlanır
            b.sendall(bytes([0x01, 126]) + struct.pack("!H", 3) + b"abc")  # parçalı ileti, 1. parça
            b.sendall(bytes([0x80, 127]) + struct.pack("!Q", len(uzun)) + uzun)  # devam, son parça

        import threading
        th = threading.Thread(target=gonder, daemon=True)
        th.start()
        a.settimeout(20)
        self.assertEqual(ws.recv(), "abc" + "x" * 70000)
        th.join(20)
        b.settimeout(20)
        self.assertEqual(b.recv(2), bytes([0x8A, 0x80]))  # pong, boş, maskeli
        a.close()
        b.close()


def _duman_modulu(ad="mikrofon_duman_t"):
    import importlib.util
    spec = importlib.util.spec_from_file_location(ad, ROOT / "tools" / "mikrofon_duman.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Son kullanıcıda WebView2'ye uzaktan hata ayıklama portu ya da sahte medya açtırabilecek her şey.
CI_BAYRAKLARI = ("remote-debugging", "REMOTE_DEBUGGING_PORT", "use-fake-device-for-media-stream",
                 "use-fake-ui-for-media-stream", "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
                 "AdditionalBrowserArguments", "SV_CI_WEBVIEW2_BAYRAKLARI", "open_devtools", "debug=True")


class NoDebugPortOutsideCiTests(unittest.TestCase):
    """Siberguvenlik: CDP portu ve sahte medya yalnız CI duman adımında; kurulan SesVer'de asla."""

    def _dagitilan_dosyalar(self):
        # windows/SesVer.iss ve macos/release_mac.sh'in kopyaladığı kod: kökteki *.py, engines/*.py,
        # başlatıcılar ve Mac paketinin kendi dosyaları (tools/ ve tests/ dağıtılmaz).
        yollar = sorted(ROOT.glob("*.py")) + sorted((ROOT / "engines").glob("*.py"))
        yollar += [ROOT / "WINDOWS_BASLAT.bat", ROOT / "windows" / "SesVer.iss",
                   ROOT / "macos" / "release_mac.sh", ROOT / "macos" / "build_app_launcher.sh",
                   ROOT / "macos" / "sesver_app_launcher.c",
                   ROOT / "SesVer.app" / "Contents" / "Resources" / "sesver_app.sh"]
        return [p for p in yollar if p.is_file()]

    def test_shipped_code_never_sets_debug_port_or_fake_media(self):
        dosyalar = self._dagitilan_dosyalar()
        self.assertIn(ROOT / "desktop.py", dosyalar)
        self.assertIn(ROOT / "app.py", dosyalar)
        for p in dosyalar:
            metin = p.read_text(encoding="utf-8", errors="replace")
            for b in CI_BAYRAKLARI:
                self.assertNotIn(b, metin, f"{p.relative_to(ROOT)}: {b}")
        # Dağıtım listeleri tools/ klasörünü (duman aracı) içermez.
        iss = (ROOT / "windows" / "SesVer.iss").read_text(encoding="utf-8")
        self.assertFalse([s for s in iss.splitlines() if s.startswith("Source:") and "tools" in s])
        mac = (ROOT / "macos" / "release_mac.sh").read_text(encoding="utf-8")
        self.assertNotRegex(mac, r"cp [^\n]*tools/")

    def test_window_starts_without_debug_even_if_ci_variable_is_set(self):
        import desktop
        import webview
        ortam = {"SV_CI_WEBVIEW2_BAYRAKLARI": "--remote-debugging-port=9222 --use-fake-device-for-media-stream"}
        eski = dict(webview.settings.items())  # pywebview'in sözlüğü yeni anahtar kabul etmez: elle geri yükle
        try:
            with patch.dict("os.environ", ortam), \
                    patch.object(desktop, "_check_webview_backend"), \
                    patch.object(webview, "create_window") as cw, patch.object(webview, "start") as st:
                desktop._run_window(object())
                self.assertIsNone(webview.settings["REMOTE_DEBUGGING_PORT"])
                self.assertFalse(webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] and st.call_args.kwargs.get("debug"))
                self.assertNotIn("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", __import__("os").environ)
        finally:
            for k, v in eski.items():
                webview.settings[k] = v
        cw.assert_called_once()
        st.assert_called_once()
        self.assertFalse(st.call_args.kwargs.get("debug", False))
        self.assertNotIn("debug", cw.call_args.kwargs)

    def test_flags_only_in_the_ci_smoke_step(self):
        import yaml
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / "windows-installer.yml").read_text(encoding="utf-8"))
        self.assertFalse(any(b in json.dumps(wf.get("env", {})) for b in CI_BAYRAKLARI))
        bulunan = []
        for jad, job in wf["jobs"].items():
            self.assertFalse(any(b in json.dumps(job.get("env", {})) for b in CI_BAYRAKLARI), jad)
            for s in job.get("steps", []):
                metin = json.dumps(s, ensure_ascii=False)
                if any(b in metin for b in ("remote-debugging", "use-fake-", "Edge\\\\WebView2")):
                    bulunan.append((jad, s.get("name", "")))
        # 1.4.5: tam testin uygulama içi güncelleme adımı (4b) da "Şimdi güncelle"ye tıklamak için aynı HKLM
        # ilkesiyle yalnız hata ayıklama portunu açar ve adım sonunda ilkeyi kaldırır.
        self.assertEqual(bulunan, [("full-launch", "Sihirbaz ilk kurulumu (/VERYSILENT /ORTAMKUR) ve kısayoldan tam açılış"),
                                   ("mikrofon-duman", "Mikrofon kaydı duman testi (WebView2 sahte cihaz, tools/mikrofon_duman.py)")])
        tam = next(s["run"] for s in wf["jobs"]["full-launch"]["steps"] if "run" in s and "remote-debugging" in s["run"])
        self.assertNotIn("use-fake-", tam)
        self.assertIn("Remove-ItemProperty -Path $gPol -Name 'pythonw.exe'", tam)


class SmokeToolWaitAndOutputTests(unittest.TestCase):
    """tools/mikrofon_duman.py: duvar saatiyle bekleme, açık çıkış kodları, cp1252 konsolda çökmeme."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _duman_modulu()

    def _bekle(self, cdp_yanit, uygulama_acilis=None, uygulama="http://127.0.0.1:7860", **kw):
        saat = [0.0]

        def simdi():
            saat[0] += 1.0  # her tur ~1 sn (Windows'ta kapalı porta bağlantı ~2 sn de sürebilir)
            return saat[0]

        with patch.object(self.mod, "_cdp_sekmesi", side_effect=lambda cdp: cdp_yanit(saat[0])), \
                patch.object(self.mod, "_yanit_veriyor",
                             side_effect=lambda u: uygulama_acilis is not None and saat[0] >= uygulama_acilis), \
                patch("builtins.print"):
            sonuc = self.mod.sekme_bekle("http://127.0.0.1:9222", uygulama, uyku=0, saat=simdi, **kw)
        return sonuc, saat[0]

    def test_app_never_opens_ends_at_five_minutes_with_code_2(self):
        (sekme, kod, ileti), t = self._bekle(lambda t: (False, None))
        self.assertEqual((sekme, kod), (None, 2))
        self.assertIn("300 sn içinde açılmadı", ileti)
        self.assertLess(t, 305)  # tur sayısı değil saat: 15 dk değil 5 dk

    def test_app_open_but_no_debug_port_ends_early_with_code_4(self):
        (sekme, kod, ileti), t = self._bekle(lambda t: (False, None), uygulama_acilis=40)
        self.assertEqual((sekme, kod), (None, 4))
        self.assertIn("açılmadı", ileti)
        self.assertIn("HKLM", ileti)
        self.assertLess(t, 40 + 90 + 5)

    def test_port_open_without_sesver_tab_is_code_4(self):
        (sekme, kod, ileti), _ = self._bekle(lambda t: (True, None), uygulama_acilis=10)
        self.assertEqual(kod, 4)
        self.assertIn("yanıt veriyor ama", ileti)

    def test_tab_found(self):
        hedef = {"url": "http://127.0.0.1:7860/tr", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/1"}
        (sekme, kod, ileti), _ = self._bekle(lambda t: (t >= 60, hedef if t >= 60 else None), uygulama_acilis=30)
        self.assertEqual((sekme, kod, ileti), (hedef, 0, None))

    def test_without_app_url_old_behaviour_code_2(self):
        (sekme, kod, ileti), t = self._bekle(lambda t: (False, None), uygulama=None, bekle=20)
        self.assertEqual(kod, 2)
        self.assertIn("bulunamadı", ileti)
        self.assertLess(t, 25)

    def _calistir(self, *args):
        ortam = dict(__import__("os").environ, PYTHONIOENCODING="cp1252")  # Windows CI konsolu gibi
        return subprocess.run([sys.executable, str(ROOT / "tools" / "mikrofon_duman.py"), *args],
                              capture_output=True, env=ortam, timeout=60)

    def test_turkish_error_on_cp1252_console_keeps_exit_code(self):
        # 284e33b koşusu: "bulunamadı" cp1252'de UnicodeEncodeError → çıkış 1 ("kayıt geçmedi" sanıldı).
        r = self._calistir("--cdp", "http://127.0.0.1:9", "--bekle", "1")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn(b"UnicodeEncodeError", r.stderr)
        self.assertEqual(json.loads(r.stdout.decode("utf-8").strip().splitlines()[-1])["kod"], 2)
        self.assertIn("bulunamadı", r.stdout.decode("utf-8"))

    def test_unexpected_error_is_5_not_1(self):
        r = self._calistir("--cdp", "http://example.com:9222", "--bekle", "1")
        self.assertEqual(r.returncode, 5)
        self.assertIn("yalnız yerel adres", r.stdout.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
