"""SignPath Foundation ön koşulları: README'deki "Code signing policy" ve "Privacy policy".

Kaynak: https://signpath.org/terms ("Conditions for the website / repository", 2026-11-03 ve
2026-11-07'de okundu). Gizlilik politikasındaki sunucu listesi koddaki gerçek dış bağlantılarla
karşılaştırılır: çalışma zamanı kodunda README'de yazmayan bir sunucuya bağlantı eklenirse ya
da README koddan kalkmış bir bağlantıyı sayarsa test kırmızı olur.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")

SIGNPATH_SENTENCE = ("Free code signing provided by [SignPath.io](https://about.signpath.io), "
                     "certificate by [SignPath Foundation](https://signpath.org)")

# SesVer'in kendisinin (ya da başlatıcının) bağlandığı sunucuları içerebilen dosyalar.
RUNTIME_FILES = ("app.py", "desktop.py", "guncelleme.py", "guncelleme_kur.py", "guncelleme_yardimci.py",
                 "hizlandirma.py", "hata_raporu.py", "audio_prep.py",
                 "voice_designer.py", "voice_library.py", "i18n.py", "engines/ema.py", "WINDOWS_BASLAT.bat",
                 "macos_ortak.sh", "windows/SesVer.iss")
# Kodda geçen ama SesVer'in bağlanmadığı adresler: kullanıcıya gösterilen metin, yorum, SVG ad alanı.
NOT_CONNECTIONS = {"127.0.0.1", "www.python.org", "developer.microsoft.com", "docs.nvidia.com", "www.w3.org",
                   # 1.4.4: sol üstteki marka bağlantısı; yalnız tıklanınca kullanıcının tarayıcısında açılır,
                   # SesVer'in kendisi bağlanmaz.
                   "hamaratlabs.com"}


def _section(title):
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", README, re.M | re.S)
    assert m, f"README'de '## {title}' yok"
    return m.group(1)


def _code_hosts():
    hosts = {}
    for rel in RUNTIME_FILES:
        text = (ROOT / rel).read_text(encoding="utf-8-sig")
        for host in re.findall(r"https?://([A-Za-z0-9.-]+)", text):
            hosts.setdefault(host, set()).add(rel)
    return hosts


class CodeSigningPolicyTests(unittest.TestCase):
    def test_required_items(self):
        sec = _section("Code signing policy")
        self.assertIn(SIGNPATH_SENTENCE, sec)  # birebir zorunlu cümle
        self.assertIn("Committers and reviewers: [Muhammed Yusuf Hamarat](https://github.com/hamarat52)", sec)
        self.assertIn("Approvers: [Muhammed Yusuf Hamarat](https://github.com/hamarat52)", sec)
        self.assertIn("[Privacy policy](#privacy-policy)", sec)
        self.assertIn('**"SignPath Foundation"** as the publisher', sec)  # yayıncı adı dürüstçe
        self.assertIn("**not signed**", sec)  # kabul edilene kadar imzasız
        self.assertIn("[Code signing policy](#code-signing-policy)", README.split("## Code signing policy")[0])

    def test_unsigned_warnings_kept(self):
        self.assertIn("kurulum programı kod imzasız olduğu için bu uyarı çıkar", README)
        wf = (ROOT / ".github" / "workflows" / "windows-installer.yml").read_text(encoding="utf-8")
        self.assertIn("(kurulum programı kod imzasızdır)", wf)

    def test_release_notes_link_to_policy(self):
        wf = (ROOT / ".github" / "workflows" / "windows-installer.yml").read_text(encoding="utf-8")
        notes = wf.split("$notlar = @(")[1].split("\n          )\n")[0]
        self.assertIn("Code signing policy", notes)
        self.assertIn("https://github.com/$env:REPO#code-signing-policy", notes)

    def test_no_em_dash_in_new_sections(self):
        for title in ("Code signing policy", "Privacy policy"):
            self.assertNotIn("\u2014", _section(title))

    def test_application_stage_is_clear_before_the_required_sentence(self):
        # Siberguvenlik 1.2.1 bulgu E: zorunlu cümle birebir kalır, bağlamı ondan önce gelir.
        sec = _section("Code signing policy")
        bag = sec.index("_Application stage:_")
        self.assertLess(bag, sec.index(SIGNPATH_SENTENCE))
        self.assertIn("takes effect only after the application is accepted", sec[bag:sec.index(SIGNPATH_SENTENCE)])
        self.assertIn("not signed", sec[bag:sec.index(SIGNPATH_SENTENCE)])


class PrivacyPolicyTests(unittest.TestCase):
    def test_every_runtime_host_is_listed(self):
        policy = _section("Privacy policy")
        missing = {h: sorted(f) for h, f in _code_hosts().items()
                   if h not in NOT_CONNECTIONS and f"`{h}`" not in policy}
        self.assertEqual(missing, {})

    def test_every_listed_host_exists_in_code_or_is_a_download_mirror(self):
        policy = _section("Privacy policy")
        table = policy.split("| When |")[1].split("\n\n")[0]
        servers = " ".join(row.split("|")[2] for row in table.splitlines()[2:] if row.startswith("|"))
        listed = set(re.findall(r"`([a-z0-9-]+(?:\.[a-z0-9-]+)+)`", servers))
        self.assertGreaterEqual(len(listed), 6)
        code = _code_hosts()
        # Dizinlerin verdiği dosya sunucuları (kodda adres olarak geçmez, pip dizinden okur): PyPI'ninki ve
        # download.pytorch.org'un Windows paketleri için verdiği (2026-12-25'te dizin sayfalarında görüldü).
        dosya = {"files.pythonhosted.org", "download-r2.pytorch.org"}
        self.assertEqual(sorted(h for h in listed if h not in code and h not in dosya), [])

    def test_situations_and_controls_match_code(self):
        policy = _section("Privacy policy")
        guncelleme = (ROOT / "guncelleme.py").read_text(encoding="utf-8")
        self.assertIn('API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"', guncelleme)
        self.assertIn('ORTAM_DEGISKENI = "SESVER_GUNCELLEME_KONTROLU"', guncelleme)
        self.assertIn("SESVER_GUNCELLEME_KONTROLU=0", policy)
        self.assertIn("Açılışta güncellemeleri denetle", policy)
        # 1.4.1: elle denetim düğmesi aynı GitHub satırında ve Türkçe özette (aynı tek GET isteği).
        github_satiri = next(r for r in policy.splitlines() if r.startswith("| Every start"))
        self.assertIn("when you click **Güncellemeleri şimdi denetle**", github_satiri)
        self.assertIn("also when the start-up check is off", github_satiri)
        self.assertIn("`api.github.com`", github_satiri)
        self.assertIn("the button checks only when you click it", github_satiri)
        self.assertIn("siz **Güncellemeleri şimdi denetle**'ye bastığınızda aynı tek istek",
                      policy.split("**Türkçe özet:**")[1])
        self.assertIn("ELLE_ZAMAN_ASIMI_SN = 10.0", guncelleme)
        self.assertIn("at most 10 s", github_satiri)
        self.assertIn("istek=_istek_yap", guncelleme.split("class _ElleDenetleyici")[1])  # aynı istek işlevi
        app = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn('MODEL_ID = "openbmb/VoxCPM2"', app)
        self.assertIn("`openbmb/VoxCPM2`", policy)
        self.assertIn('WHISPER_MODEL = "small"', app)
        self.assertIn("WhisperModel(WHISPER_MODEL", app)
        self.assertIn('os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"', app)
        self.assertIn('os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"', app)
        ema = (ROOT / "engines" / "ema.py").read_text(encoding="utf-8")
        self.assertIn('HF_REPO = "canberkkkkkk/ema-lightning"', ema)
        self.assertIn("`canberkkkkkk/ema-lightning`", policy)
        hr = (ROOT / "hata_raporu.py").read_text(encoding="utf-8")
        self.assertIn('DESTEK_EPOSTA = "hermes.agent.hamarat@gmail.com"', hr)
        self.assertIn("addressed to hermes.agent.hamarat@gmail.com", policy)
        self.assertNotIn("will not transfer any information", policy)  # kalıp cümle SesVer için yanlış olur
        for link in ("https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement",
                     "https://policies.python.org/pypi.org/Privacy-Notice/", "https://huggingface.co/privacy"):
            self.assertIn(link, policy)

    def test_in_app_update_row_matches_code(self):
        """1.4.5 "Şimdi güncelle": README satırı koddaki adres, başlıklar ve SHA-256 denetimiyle aynı."""
        policy = _section("Privacy policy")
        satir = next(r for r in policy.splitlines() if r.startswith("| Only when you click **Şimdi güncelle**"))
        for parca in ("`api.github.com`, `github.com`", "`SesVer-Kurulum-<version>.exe`", "without a body",
                      "`User-Agent: SesVer/<version>`, `Accept`", "SHA-256", "deleted and not run",
                      "`sesver-guncelleme`", "never starts on its own", "Mac, Linux and source"):
            self.assertIn(parca, satir)
        g = (ROOT / "guncelleme.py").read_text(encoding="utf-8")
        self.assertIn('GITHUB = "https://github.com"', g)
        self.assertIn('return f"{kok}/{REPO}/releases/download/v{surum_}/SesVer-Kurulum-{surum_}.exe"', g)
        kur = (ROOT / "guncelleme_kur.py").read_text(encoding="utf-8")
        ac = kur.split("def _ac(")[1].split("\ndef ")[0]
        self.assertEqual(re.findall(r'"([A-Za-z-]+)": ', ac), ["Accept", "User-Agent"])
        self.assertIn('method="GET"', ac)
        self.assertIn('KLASOR_ADI = "sesver-guncelleme"', kur)
        self.assertIn("hmac.compare_digest(h.hexdigest(), kurulum.sha256)", kur)
        self.assertIn("SESVER_GUNCELLEME_DENEME_SUNUCUSU", policy)
        self.assertIn("**Şimdi güncelle**'ye bastığınızda", policy.split("**Türkçe özet:**")[1])

    def test_download_cdns_and_installer_option_are_described(self):
        # Bulgu D: indirmeler sağlayıcıların CDN adreslerine yönlenir (2026-11-07 curl -I ile görüldü:
        # GitHub release → release-assets.githubusercontent.com, HF LFS → *.cdn.hf.co).
        policy = _section("Privacy policy")
        for parca in ("download CDNs", "`release-assets.githubusercontent.com`", "`*.cdn.hf.co`", "CloudFront"):
            self.assertIn(parca, policy)
        # Kurulumdaki gizlilik sayfası ve kapatma yolu (Yusuf'un kararı, SignPath koşulu).
        self.assertIn('"Gizlilik ve güncelleme denetimi" (Privacy and update check) page', policy)
        self.assertIn("`/GUNCELLEMEDENETIMI=0`", policy)
        iss = (ROOT / "windows" / "SesVer.iss").read_text(encoding="utf-8-sig")
        self.assertIn("turkish.GizlilikSayfaBaslik=Gizlilik ve güncelleme denetimi\n", iss)
        self.assertIn("english.GizlilikSayfaBaslik=Privacy and update check\n", iss)
        self.assertIn("{param:GUNCELLEMEDENETIMI|}", iss)


def _iss_mesajlari(dil):
    iss = (ROOT / "windows" / "SesVer.iss").read_text(encoding="utf-8-sig")
    return dict(re.findall(rf"^{dil}\.([A-Za-z0-9]+)=(.*)$", iss, re.M))


# README gizlilik tablosundaki her satırın ("When" sütunundaki ayırt edici parça) kurulumdaki
# özette (Türkçe, İngilizce) karşılığı. README'ye yeni satır eklenip burada karşılığı yoksa test
# kırmızı olur: kurulum metni politikadan geri kalmaz (siberguvenlik 1.2.1 bulgu F).
OZET_KARSILIKLARI = (
    ("Every start", ("GuncellemeAciklama", "her açılışta GitHub"), ("GuncellemeAciklama", "at every start whether")),
    # 1.4.5: uygulama içinden güncelleme (ne zaman: yalnız siz basınca; nereye: GitHub; ne gönderilmez).
    ("Only when you click **Şimdi güncelle**",
     ("GuncellemeAciklama", "yalnız siz Şimdi güncelle'ye basınca GitHub'dan indirir; kişisel veri gönderilmez"),
     ("GuncellemeAciklama", "only when you click Update now; no personal data is sent")),
    ("First-time setup (Windows installer page", ("GizlilikOzeti", "kurulum"), ("GizlilikOzeti", "setup")),
    ("after an update that changes a lock file in `kilit/`",
     ("GizlilikOzeti", "paketleri değiştiren güncellemeler"), ("GizlilikOzeti", "updates that change its packages")),
    ("at most twice more at start if the installed PyTorch cannot use the card",
     ("GizlilikOzeti", "NVIDIA kartta PyTorch, gerekirse açılışta da"),
     ("GizlilikOzeti", "PyTorch on NVIDIA cards, at startup too if needed")),
    ("First **Generate**", ("GizlilikOzeti", "ilk üretimde indirme"), ("GizlilikOzeti", "downloaded on the first generation")),
    ("from a fixed model revision",
     ("GizlilikOzeti", "sabit model sürümü, sonra önbellekten"),
     ("GizlilikOzeti", "fixed model revision, then used from the cache")),
    ("First use of **Otomatik yazıya dök**", ("GizlilikOzeti", "yazıya dökme modeli"),
     ("GizlilikOzeti", "the transcription model")),
    ("Only when you click **Hızlı Mod'u indir**", ("GizlilikOzeti", "sizin başlattığınız indirmeler"),
     ("GizlilikOzeti", "downloads you start yourself")),
    # 1.4.6: Onar'ı kullanıcı başlatır; başlatıcının tek seferlik onarımı kurulumun/güncellemenin parçasıdır.
    ("When you click **Onar** (Repair)", ("GizlilikOzeti", "sizin başlattığınız indirmeler"),
     ("GizlilikOzeti", "downloads you start yourself")),
    ("at the end of setup or a package update", ("GizlilikOzeti", "kurulum ve paketleri değiştiren güncellemeler"),
     ("GizlilikOzeti", "setup and updates that change its packages")),
    ("Only when you click **Hızlandırmayı etkinleştir**", ("GizlilikOzeti", "sizin başlattığınız indirmeler"),
     ("GizlilikOzeti", "downloads you start yourself")),
    ("Only when you click **Hata raporu gönder**", ("GizlilikOzeti", "Hata raporu otomatik gönderilmez"),
     ("GizlilikOzeti", "Error reports are never sent automatically")),
)


class InstallerSummaryTests(unittest.TestCase):
    """Kurulumdaki kısa gizlilik özeti README Privacy policy tablosuyla çelişmez (SignPath ikisini okur)."""

    def test_every_policy_row_has_a_counterpart_in_both_installer_languages(self):
        policy = _section("Privacy policy")
        table = policy.split("| When |")[1].split("\n\n")[0]
        rows = [r.split("|")[1] for r in table.splitlines()[2:] if r.startswith("|")]
        self.assertGreaterEqual(len(rows), 9)
        tr, en = _iss_mesajlari("turkish"), _iss_mesajlari("english")
        for row in rows:
            with self.subTest(row=row.strip()):
                eslesen = [k for k in OZET_KARSILIKLARI if k[0] in row]
                self.assertTrue(eslesen, "README satırının kurulum özetinde karşılığı tanımlı değil")
                for _parca, (tr_anahtar, tr_metin), (en_anahtar, en_metin) in eslesen:
                    self.assertIn(tr_metin, tr[tr_anahtar])
                    self.assertIn(en_metin, en[en_anahtar])
        for parca, _tr, _en in OZET_KARSILIKLARI:  # karşılık tablosunda README'den kalkmış satır yok
            self.assertTrue(any(parca in r for r in rows), parca)

    def test_only_is_qualified_and_page_stays_short(self):
        tr, en = _iss_mesajlari("turkish"), _iss_mesajlari("english")
        # "yalnız/only" listesi güncelleme denetimini dışarıda bıraktığını açıkça söyler.
        self.assertIn("Aşağıdaki güncelleme denetimi dışında internete yalnız şunlar için bağlanır:", tr["GizlilikOzeti"])
        self.assertIn("Apart from the update check below, it connects to the internet only for:", en["GizlilikOzeti"])
        for d in (tr, en):
            self.assertLessEqual(len(d["GizlilikOzeti"]), 560)  # tam liste README'de; sayfa kısa kalır
            self.assertIn("#privacy-policy", d["GizlilikBaglantisi"])

    def test_the_three_connections_exist_in_code(self):
        """F'de adı geçen üç bağlantının koddaki karşılığı (README tablosunda satırları var)."""
        policy = _section("Privacy policy")
        # 1) Her oturumun ilk üretiminde Hugging Face güncellik denetimi: model tembel yüklenir ve
        #    from_pretrained local_files_only vermez (voxcpm 2.0.3 snapshot_download'a gider).
        app = (ROOT / "app.py").read_text(encoding="utf-8")
        yukle = app.split("_model = VoxCPM.from_pretrained(")[1].split(")")[0]
        self.assertIn("hf_model_id=_model_yolu(", yukle)
        self.assertNotIn("local_files_only", yukle)
        # Sabit revizyon (commit SHA): önbellekte varsa dosyalar yeniden indirilmez.
        self.assertRegex(app, r'MODEL_REVISION = "[0-9a-f]{40}"')
        self.assertIn("snapshot_download(repo_id=MODEL_ID, revision=MODEL_REVISION)", app)
        self.assertIn("from a fixed model revision; afterwards the cached files are used", policy)
        # 2) Kilit değişen güncellemeden sonra pip (Windows ve macOS başlatıcıları).
        bat = (ROOT / "WINDOWS_BASLAT.bat").read_text(encoding="utf-8")
        self.assertIn('if not "%SV_ISARET%"=="%SV_BEKLENEN%" goto :esitle', bat)
        self.assertIn('call :kilitli_kur "%TEMEL_KILIT%"', bat)
        mac = (ROOT / "macos_ortak.sh").read_text(encoding="utf-8")
        self.assertIn("kilit_sha256=", mac)
        self.assertIn("after an update that changes a lock file in `kilit/`", policy)
        # 3) NVIDIA kartta PyTorch kartı kullanamazsa açılışta download.pytorch.org.
        duzelt = bat.split('call :durum 6 "Ekran karti dogrulaniyor"')[1].split("\n:gpu_fix_isaretle\n")[0]
        self.assertIn("hizlandirma.py --cuda-dogrula", duzelt)
        self.assertIn('"%PYEXE%" onarim.py --onar %CUDA_ETIKET%', duzelt)  # kilitli indirme: onarim.kilit_yolu
        self.assertIn("--index-url https://download.pytorch.org/whl/cu130",
                      (ROOT / "kilit" / "torch-cu130.txt").read_text(encoding="utf-8"))
        self.assertIn("at most twice more at start if the installed PyTorch cannot use the card | "
                      "`download.pytorch.org`, `download-r2.pytorch.org`",
                      policy)
        for satir in policy.splitlines():  # dizin ilk addan, Windows paketleri ikincisinden gelir
            if satir.startswith("|") and "`download.pytorch.org`" in satir:
                self.assertIn("`download-r2.pytorch.org`", satir)
        self.assertIn("When you click **Onar** (Repair)", policy)
        self.assertIn("**Onar**'a basınca", policy)


if __name__ == "__main__":
    unittest.main()
