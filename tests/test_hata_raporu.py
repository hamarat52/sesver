"""Hata raporu (hata_raporu.py): maskeleme, mailto, sınıflandırma, günlük döndürme, gizlilik.

Hiçbir test e-posta göndermez ya da gerçek bir uygulama açmaz: Windows/macOS yolları
(os.startfile, explorer /select, open -R, clip, pbcopy) sahte işlevlerle doğrulanır.
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hata_raporu as hr  # noqa: E402

FAKE_SYSTEM = ["SesVer: 1.2.0 (abc1234)", "OS: Windows 11 Home 10.0.22631", "Arch: AMD64",
               "Python: CPython 3.11.9", "Torch: 2.14.1+cu130 (in-process)",
               "CUDA: 13.0 | HIP: - | cuda.is_available: True | mps: False",
               "GPU (torch): NVIDIA GeForce RTX 4060 Laptop GPU | VRAM: 8.0 GB | cc 8.9",
               "RAM: 9.1 GB available / 15.7 GB total", "Disk free (SesVer folder): 120.4 GB", "UI language: tr"]


def _report(tail_lines=0, line="x" * 60, message="boom", **kw):
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "sesver_log.txt"
        log.write_text("\n".join(f"{i:04d} {line}" for i in range(tail_lines)), encoding="utf-8")
        err = {"where": "generate", "code": "other", "reason": "RuntimeError", "type": "RuntimeError",
               "message": message, "traceback": "Traceback...\nRuntimeError: " + message,
               "time": hr.datetime.datetime(2026, 10, 30, 12, 0, 0).astimezone()}
        return hr.build_report(error=err, log_path=log, prev_path=Path(tmp) / "yok.txt", system=FAKE_SYSTEM,
                               now=hr.datetime.datetime(2026, 10, 30, 12, 0, 5).astimezone(), **kw)


class SanitizeTests(unittest.TestCase):
    def test_windows_home_paths(self):
        cases = [
            r'File "C:\Users\Yusuf Hamarat\SesVer\app.py", line 247',
            "File 'C:\\\\Users\\\\yusuf\\\\SesVer\\\\app.py'",  # repr içindeki çift ters bölü
            "C:/Users/yusuf/AppData/Local/huggingface/hub",
            r"d:\users\Yusuf\x.txt",
        ]
        for text in cases:
            with self.subTest(text=text):
                out = hr.sanitize(text, homes=[])
                self.assertIn("<ev>", out)
                self.assertNotIn("Yusuf", out)
                self.assertNotIn("yusuf", out)
        self.assertEqual(hr.sanitize(r"C:\Users\Yusuf\SesVer\app.py", homes=[]), r"<ev>\SesVer\app.py")

    def test_macos_and_linux_home_paths(self):
        self.assertEqual(hr.sanitize("/Users/ornekkullanici/Desktop/SesVer/app.py", homes=[]),
                         "<ev>/Desktop/SesVer/app.py")
        self.assertEqual(hr.sanitize("open /home/ali/.cache/x", homes=[]), "open <ev>/.cache/x")
        # Bu makinenin ev dizini (ör. özel bir yol) de maskelenir.
        self.assertEqual(hr.sanitize("/srv/kisi/proje/a.py", homes=["/srv/kisi"]), "<ev>/proje/a.py")

    def test_emails_and_tokens(self):
        text = ("mail ali.veli+test@example.co.uk token hf_AbCdEfGhIjKlMnOpQrSt key sk-proj-1234567890abcdef "
                "HF_TOKEN=hf_zzzzzzzzzzzz password: hunter2secret Authorization: Bearer abc.def.ghi123456 "
                "ghp_0123456789abcdefABCDEF")
        out = hr.sanitize(text, homes=[])
        for secret in ("ali.veli", "example.co.uk", "hf_AbCd", "sk-proj", "hf_zzzz", "hunter2secret",
                       "abc.def.ghi123456", "ghp_0123"):
            self.assertNotIn(secret, out)
        self.assertIn("<e-posta>", out)
        self.assertIn("<anahtar>", out)
        # Sıradan teknik metin bozulmaz.
        plain = "torch 2.14.1+cu130 | CUDA error: out of memory | sesver_log.txt"
        self.assertEqual(hr.sanitize(plain, homes=[]), plain)

    def test_report_is_sanitized(self):
        rep = _report(message=r"cannot open C:\Users\Yusuf\SesVer\x.wav (user yusuf@mail.com, hf_abcdefghijkl)")
        self.assertNotIn("Yusuf", rep["text"])
        self.assertNotIn("yusuf@mail.com", rep["text"])
        self.assertNotIn("hf_abcdefghijkl", rep["text"])
        self.assertIn(r"<ev>\SesVer\x.wav", rep["text"])


class MailtoTests(unittest.TestCase):
    def _parts(self, url):
        self.assertTrue(url.startswith("mailto:"))
        addr, query = url[len("mailto:"):].split("?", 1)
        q = dict(p.split("=", 1) for p in query.split("&"))
        return addr, urllib.parse.unquote(q["subject"]), urllib.parse.unquote(q["body"])

    def test_recipient_subject_and_attachment_note(self):
        rep = _report(tail_lines=3)
        url = hr.mailto_url(rep)
        addr, subject, body = self._parts(url)
        self.assertEqual(addr, "hermes.agent.hamarat@gmail.com")
        self.assertEqual(hr.DESTEK_EPOSTA, "hermes.agent.hamarat@gmail.com")
        self.assertRegex(subject, r"^SesVer hata raporu \S+.* \((Windows|macOS|Linux)\b.*\)$")
        self.assertEqual(rep["filename"], "SesVer-hata-raporu-20261030-120005.txt")
        self.assertIn("SesVer-hata-raporu-20261030-120005.txt", body)
        self.assertIn("dosyasını bu e-postaya ekleyin", body)
        self.assertIn("RuntimeError: boom", body)
        self.assertIn("0002 " + "x" * 60, body)
        self.assertNotIn("(tam rapor ekte)", body)  # sığdı: kırpma yok
        self.assertIn("%0D%0A", url)  # RFC 6068 satır sonu

    def test_long_log_is_trimmed_to_limit_keeping_newest_lines(self):
        rep = _report(tail_lines=300)
        url = hr.mailto_url(rep)
        self.assertLessEqual(len(url), 1800)
        _addr, _subject, body = self._parts(url)
        self.assertIn("(tam rapor ekte)", body)
        self.assertIn("0299 ", body)  # en yeni satır kalır
        self.assertNotIn("0000 ", body)  # en eski atılır
        self.assertIn("UI language: tr", body)  # özet korunur
        # Tam rapor hepsini içerir (dosyaya yazılan).
        self.assertIn("0000 ", rep["text"])
        for limit in (600, 1000, 1800):
            self.assertLessEqual(len(hr.mailto_url(rep, limit=limit)), limit)

    def test_huge_error_message_still_fits(self):
        rep = _report(tail_lines=50, message="ğüşiöç " * 600)
        url = hr.mailto_url(rep)
        self.assertLessEqual(len(url), 1800)
        _addr, _subject, body = self._parts(url)
        self.assertIn("(tam rapor ekte)", body)
        self.assertIn("SesVer-hata-raporu-", body)


class ClassifyTests(unittest.TestCase):
    def test_known_error_kinds(self):
        class OutOfMemoryError(RuntimeError):  # torch.OutOfMemoryError taklidi
            pass

        class LocalEntryNotFoundError(Exception):  # huggingface_hub taklidi
            pass

        cases = [
            (OutOfMemoryError("CUDA out of memory. Tried to allocate 2.00 GiB (GPU 0; 8.00 GiB total)"), "cuda_oom"),
            (RuntimeError("CUDA error: out of memory"), "cuda_oom"),
            (RuntimeError("CUDA error: no kernel image is available for execution on the device\n"
                          "CUDA kernel errors might be asynchronously reported"), "cuda_kernel"),
            (MemoryError(), "ram"),
            (RuntimeError("[enforce fail at alloc_cpu.cpp:117] DefaultCPUAllocator: not enough memory"), "ram"),
            (LocalEntryNotFoundError("Cannot find the requested files in the disk cache"), "download"),
            (ConnectionError("HTTPSConnectionPool(host='huggingface.co'): Max retries exceeded"), "download"),
            (OSError(28, "No space left on device"), "disk"),
            (RuntimeError("MPS backend out of memory"), "gpu_oom"),
            (ValueError("something odd"), "other"),
        ]
        for exc, code in cases:
            with self.subTest(exc=repr(exc)[:60]):
                got, reason = hr.classify_error(exc)
                self.assertEqual(got, code)
                self.assertTrue(reason)
        self.assertEqual(hr.classify_error(ValueError("x")), ("other", "ValueError"))
        self.assertEqual(hr.classify_error("KeyError: 'abc'")[1], "KeyError")
        self.assertEqual(hr.classify_error("CUDA error: no kernel image is available")[0], "cuda_kernel")

    def test_windows_memory_errors(self):
        """1.4.6: 1455 (sayfalama dosyası) ve 1450 (sistem kaynağı) bellek hatasıdır, PyTorch yolunda da."""
        for metin in ("[WinError 1455] Disk belleği dosyası bu işlemin tamamlanması için çok küçük. Error loading "
                      '"C:\\x\\torch\\lib\\torch_cpu.dll" or one of its dependencies.',
                      "[WinError 1450] Insufficient system resources exist to complete the requested service",
                      "The paging file is too small for this operation to complete. (os error 1455)"):
            self.assertEqual(hr.classify_error(OSError(metin))[0], "ram", metin)
        self.assertNotEqual(hr.classify_error(OSError("[WinError 14550] x"))[0], "ram")

    def test_broken_pytorch_is_named_without_class_name(self):
        dll = (r'[WinError 126] Belirtilen modül bulunamadı. Error loading "C:\Users\x\python-embed\Lib\site-packages'
               r'\torch\lib\caffe2_nvrtc.dll" or one of its dependencies.')
        for exc in (OSError(dll), RuntimeError(f"EMA modeli yüklenemedi: OSError: {dll}"),
                    ModuleNotFoundError("No module named 'torch'"),
                    ImportError("dlopen(/x/site-packages/torch/_C.so, 0x0002): Library not loaded: @rpath/libc10.dylib")):
            kod, neden = hr.classify_error(exc)
            self.assertEqual(kod, "torch", exc)
            self.assertNotRegex(neden, "OSError|WinError|PyTorch")
        self.assertNotEqual(hr.classify_error(ModuleNotFoundError("No module named 'torchcodec'"))[0], "torch")

    def test_unreadable_downloaded_model_is_not_a_download_error(self):
        kok = r"C:\Users\x\.cache\huggingface\hub\models--openbmb--VoxCPM2"
        for exc in (OSError(22, "Invalid argument", kok + r"\snapshots\32279eff\config.json"),
                    PermissionError(13, "Permission denied", "/Users/x/.cache/huggingface/hub/models--openbmb--VoxCPM2/blobs/ab12"),
                    RuntimeError("Error while deserializing header: incomplete metadata")):
            self.assertEqual(hr.classify_error(exc)[0], "model", exc)
        # Gerçek indirme hataları bugünkü gibi: ağ belirtisi varsa ya da yazılan dosya indirmenin kendisiyse.
        for exc in (OSError(22, "Invalid argument", kok + r"\blobs\ab12.incomplete"),
                    ConnectionError(f"HTTPSConnectionPool(host='huggingface.co'): Max retries exceeded ({kok}\\snapshots\\a)"),
                    RuntimeError("Couldn't reach huggingface to download the file")):
            self.assertEqual(hr.classify_error(exc)[0], "download", exc)

    def test_chained_cause_is_used_and_reason_is_translated(self):
        try:
            try:
                raise MemoryError()
            except MemoryError as inner:
                raise RuntimeError("model yüklenemedi") from inner
        except RuntimeError as exc:
            self.assertEqual(hr.classify_error(exc)[0], "ram")
        with hr_lang("en"):
            self.assertEqual(hr.classify_error(MemoryError())[1], "not enough memory (RAM)")
        self.assertEqual(hr.classify_error(MemoryError())[1], "bellek (RAM) yetersiz")


@contextlib.contextmanager
def hr_lang(lang):
    import i18n
    with i18n.use(lang):
        yield


class LogRotationTests(unittest.TestCase):
    def test_previous_log_is_kept_single_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, prev = Path(tmp) / "sesver_log.txt", Path(tmp) / "sesver_log_onceki.txt"
            self.assertFalse(hr.rotate_log(log, prev))  # ilk açılış: günlük yok
            log.write_text("oturum 1\nTraceback (most recent call last):\nRuntimeError: x\n", encoding="utf-8")
            self.assertTrue(hr.rotate_log(log, prev))
            self.assertFalse(log.exists())
            self.assertIn("oturum 1", prev.read_text(encoding="utf-8"))
            self.assertTrue(hr.log_has_error(prev))
            log.write_text("oturum 2 temiz\n", encoding="utf-8")
            self.assertTrue(hr.rotate_log(log, prev))
            self.assertEqual(prev.read_text(encoding="utf-8"), "oturum 2 temiz\n")  # tek kopya
            self.assertFalse(hr.log_has_error(prev))
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["sesver_log_onceki.txt"])
            log.write_text("", encoding="utf-8")  # boş günlük önceki kanıtın üzerine yazılmaz
            self.assertFalse(hr.rotate_log(log, prev))
            self.assertEqual(prev.read_text(encoding="utf-8"), "oturum 2 temiz\n")

    def test_desktop_rotates_before_truncating(self):
        import desktop
        with tempfile.TemporaryDirectory() as tmp:
            log, prev = os.path.join(tmp, "sesver_log.txt"), os.path.join(tmp, "sesver_log_onceki.txt")
            Path(log).write_text("onceki oturum: Üretim başarısız\n", encoding="utf-8")
            with mock.patch.object(desktop, "LOG_PATH", log), mock.patch.object(desktop, "PREV_LOG_PATH", prev), \
                    mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", io.StringIO()), \
                    mock.patch.object(sys, "excepthook", sys.excepthook), mock.patch.object(desktop.atexit, "register"):
                desktop._setup_log_file()
                sys.stdout.flush()
                sys.stdout._log.close()
            self.assertEqual(Path(prev).read_text(encoding="utf-8"), "onceki oturum: Üretim başarısız\n")
            self.assertIn("SesVer günlüğü", Path(log).read_text(encoding="utf-8"))

    def test_report_can_include_previous_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, prev = Path(tmp) / "sesver_log.txt", Path(tmp) / "sesver_log_onceki.txt"
            log.write_text("simdiki\n", encoding="utf-8")
            prev.write_text(f"SesVer günlüğü {hr.LOG_MARK} 2026-11-07\neski hata satiri\n", encoding="utf-8")
            kw = dict(error={}, log_path=log, prev_path=prev, system=FAKE_SYSTEM)
            self.assertNotIn("eski hata satiri", hr.build_report(**kw)["text"])
            text = hr.build_report(include_previous=True, **kw)["text"]
            self.assertIn("eski hata satiri", text)
            self.assertIn("sesver_log_onceki.txt (previous session", text)

    def test_previous_log_from_unmasked_version_is_not_included(self):
        """Bulgu 2: 1.2.0 günlüğünde o oturumun metni silinmemiş olabilir; rapora girmez."""
        with tempfile.TemporaryDirectory() as tmp:
            log, prev = Path(tmp) / "sesver_log.txt", Path(tmp) / "sesver_log_onceki.txt"
            log.write_text("simdiki\n", encoding="utf-8")
            prev.write_text("SesVer günlüğü 2026-11-01 | Python 3.11.9\nUserWarning: Gizli eski metin 4711\n",
                            encoding="utf-8")
            self.assertFalse(hr.log_is_masked(prev))
            text = hr.build_report(error={}, include_previous=True, log_path=log, prev_path=prev,
                                   system=FAKE_SYSTEM)["text"]
            self.assertNotIn("4711", text)
            self.assertIn("written by an older SesVer version without masking; not included", text)


class PrivacyTests(unittest.TestCase):
    """Üretim metnini içeren sahte bir hata akışında metin ne günlüğe ne rapora girer."""

    SECRET = "Gizli müşteri cümlesi 4711. Bu ikinci cümle de kimseye gitmemeli"

    def test_user_text_never_reaches_log_or_report(self):
        import app
        second = self.SECRET.split(". ")[1]
        failing = RuntimeError(f"tokenizer failed on {self.SECRET!r}; last chunk: {second}")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "sesver_log.txt"
            with open(log, "w", encoding="utf-8") as fh, contextlib.redirect_stderr(fh), \
                    mock.patch.object(app, "get_model", side_effect=failing):
                events = list(app.generate_audio(self.SECRET, None))
            status = events[-1][2]
            self.assertIn("RuntimeError", status)  # gerçek hata türü kullanıcıya söylenir
            self.assertIn("sesver_log.txt", status)
            self.assertNotIn("terminalde", status)
            logged = log.read_text(encoding="utf-8")
            self.assertIn("Traceback", logged)
            self.assertIn("<metin>", logged)
            report = hr.build_report(log_path=log, prev_path=Path(tmp) / "yok", system=FAKE_SYSTEM)
            url = hr.mailto_url(report)
            for blob in (logged, report["text"], urllib.parse.unquote(url), hr.clipboard_text(report)):
                self.assertNotIn("4711", blob)
                self.assertNotIn("Gizli müşteri", blob)
                self.assertNotIn("kimseye gitmemeli", blob)
            self.assertIn("RuntimeError: tokenizer failed on", report["text"])
            self.assertEqual(hr.last_error()["code"], "other")

    def test_text_warned_outside_record_error_never_reaches_disk_or_next_session(self):
        """Bulgu 2: kütüphane uyarısı/yakalanmamış istisna metni günlüğe düşürse bile diskteki
        sesver_log.txt'de olmaz; sonraki oturumda (bellek boş) önceki günlük rapora temiz girer."""
        import app
        import desktop
        secret = "Bambaşka gizli paragraf 9182. Sonraki oturumda da görünmemeli"

        def warn_then_fail(*_args, **_kwargs):  # get_model(ilerleme=...) imzası (1.4.1)
            print(f"UserWarning: tokenizer could not handle {secret!r}", file=sys.stderr, flush=True)
            print(f"last chunk: {secret.split('. ')[1]}", file=sys.stderr, flush=True)
            raise MemoryError("yapay")

        with tempfile.TemporaryDirectory() as tmp:
            log_path, prev_path = Path(tmp) / "sesver_log.txt", Path(tmp) / "sesver_log_onceki.txt"
            with open(log_path, "w", encoding="utf-8") as fh:
                tee = desktop._Tee(io.StringIO(), fh)
                print(f"SesVer günlüğü {hr.LOG_MARK} test", file=tee, flush=True)
                with mock.patch.object(sys, "stderr", tee), mock.patch.object(app, "get_model",
                                                                              side_effect=warn_then_fail):
                    list(app.generate_audio(secret, None))
                tee.flush()
            on_disk = log_path.read_text(encoding="utf-8")
            self.assertIn("UserWarning: tokenizer could not handle", on_disk)
            self.assertIn("<metin>", on_disk)
            # Yeni oturum: bellekteki silme listesi yok, günlük önceki oturuma döner.
            with mock.patch.object(hr, "_redact", hr.collections.deque(maxlen=256)):
                self.assertTrue(hr.rotate_log(log_path, prev_path))
                log_path.write_text("yeni oturum\n", encoding="utf-8")
                report = hr.build_report(error={}, include_previous=True, log_path=log_path,
                                         prev_path=prev_path, system=FAKE_SYSTEM)
            self.assertIn("(previous session", report["text"])
            for blob in (on_disk, report["text"]):
                self.assertNotIn("9182", blob)
                self.assertNotIn("Bambaşka gizli", blob)
                self.assertNotIn("görünmemeli", blob)

    def test_generation_status_names_cuda_error(self):
        import app
        with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(
                app, "get_model", side_effect=RuntimeError("CUDA error: no kernel image is available for "
                                                             "execution on the device")):
            before = hr.error_count()
            status = list(app.generate_audio("Merhaba", None))[-1][2]
        self.assertIn("CUDA çekirdeği bu kartta yok", status)
        self.assertEqual(hr.error_count(), before + 1)


class PlatformActionTests(unittest.TestCase):
    """Windows yolları bu Mac'te çalıştırılamaz: komutlar sahte işlevlerle doğrulanır."""

    def test_windows_reveal_mailto_and_clipboard(self):
        calls = []
        self.assertTrue(hr.reveal(r"C:\SesVer\hata_raporlari\r.txt", platform_name="win32",
                                  popen=lambda cmd: calls.append(cmd)))
        self.assertEqual(calls, [["explorer", r"/select,C:\SesVer\hata_raporlari\r.txt"]])
        opened = []
        self.assertTrue(hr.open_mailto("mailto:x@y.z?subject=a", platform_name="win32", startfile=opened.append))
        self.assertEqual(opened, ["mailto:x@y.z?subject=a"])

        def no_client(url):
            raise OSError("Bu işlem için ilişkilendirilmiş uygulama yok")
        self.assertFalse(hr.open_mailto("mailto:x", platform_name="win32", startfile=no_client))
        got = {}

        def run(cmd, **kw):
            got.update(cmd=cmd, **kw)
            return mock.Mock(returncode=0)
        self.assertTrue(hr.copy_to_clipboard("Alıcı ğ", platform_name="win32", run=run))
        self.assertEqual(got["cmd"], ["clip"])
        self.assertEqual(got["input"], "\ufeffAlıcı ğ".encode("utf-16-le"))
        self.assertIn("creationflags", got)

    def test_macos_reveal_mailto_and_clipboard(self):
        calls = []
        hr.reveal("/tmp/r.txt", platform_name="darwin", popen=lambda cmd: calls.append(cmd))
        self.assertEqual(calls, [["open", "-R", "/tmp/r.txt"]])
        ran = []
        ok = hr.open_mailto("mailto:a@b.c", platform_name="darwin",
                            run=lambda cmd, **kw: ran.append(cmd) or mock.Mock(returncode=0))
        self.assertTrue(ok)
        self.assertEqual(ran, [["open", "mailto:a@b.c"]])
        self.assertFalse(hr.open_mailto("mailto:a@b.c", platform_name="darwin",
                                        run=lambda cmd, **kw: mock.Mock(returncode=1)))
        ran.clear()
        hr.copy_to_clipboard("x", platform_name="darwin", run=lambda cmd, **kw: ran.append(cmd) or mock.Mock(returncode=0))
        self.assertEqual(ran, [["pbcopy"]])

    def test_send_saves_reveals_and_opens_draft_only(self):
        rep = _report(tail_lines=5)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(hr, "reveal") as reveal, \
                mock.patch.object(hr, "open_mailto", return_value=True) as open_mailto:
            path, opened = hr.send(rep, directory=tmp)
            self.assertTrue(opened)
            self.assertEqual(path.name, "SesVer-hata-raporu-20261030-120005.txt")
            self.assertRegex(path.name, r"^SesVer-hata-raporu-\d{8}-\d{6}\.txt$")
            self.assertEqual(path.read_text(encoding="utf-8"), rep["text"])
            reveal.assert_called_once_with(path)
            self.assertTrue(open_mailto.call_args[0][0].startswith("mailto:hermes.agent.hamarat@gmail.com?subject="))
        self.assertIn("hermes.agent.hamarat@gmail.com", hr.clipboard_text(rep))


class SystemInfoTests(unittest.TestCase):
    def test_system_lines_have_required_fields(self):
        fake_torch = {"source": "subprocess", "version": "2.14.1+cu130", "cuda": "13.0", "hip": None,
                      "cuda_ok": True, "mps_ok": False, "device_name": "NVIDIA GeForce RTX 4060",
                      "vram_total": 8 * 1024 ** 3}
        fake_hw = {"system": "Windows", "machine": "amd64", "nvidia_smi": True,
                   "gpus": [{"vendor": "nvidia", "name": "NVIDIA GeForce RTX 4060", "driver": "581.15",
                             "compute_cap": 8.9}]}
        with mock.patch.object(hr, "torch_info", return_value=fake_torch), \
                mock.patch.object(hr, "gpu_info", return_value=fake_hw):
            text = "\n".join(hr.system_lines())
        for needle in ("SesVer:", "OS:", "Arch:", "Python:", "Torch: 2.14.1+cu130", "CUDA: 13.0",
                       "cuda.is_available: True", "NVIDIA GeForce RTX 4060", "VRAM: 8.0 GB", "driver 581.15",
                       "Disk free", "UI language:"):
            self.assertIn(needle, text)

    def test_sesver_version_kaynaklari(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with mock.patch.object(hr, "ROOT", root), \
                    mock.patch.object(hr, "VERSION_FILE", root / ".sesver_payload_version"), \
                    mock.patch.object(hr.surum, "oku", return_value="1.2.0"):
                # Windows kurulumu: damga yok, .git yok -> VERSION
                self.assertEqual(hr.sesver_version(), "1.2.0")
                # Geliştirici kopyası: VERSION + git describe
                (root / ".git").mkdir()
                with mock.patch.object(hr, "_run", return_value="v1.1.0-12-gabc1234"):
                    self.assertEqual(hr.sesver_version(), "1.2.0 (dev v1.1.0-12-gabc1234)")
                # macOS DMG damgası her şeyden önce gelir
                (root / ".sesver_payload_version").write_text("1.2.0 (abc1234)\n", encoding="utf-8")
                self.assertEqual(hr.sesver_version(), "1.2.0 (abc1234)")
            with mock.patch.object(hr, "ROOT", root / "yok"), \
                    mock.patch.object(hr, "VERSION_FILE", root / "yok" / "damga"), \
                    mock.patch.object(hr.surum, "oku", return_value=hr.surum.BILINMEYEN):
                self.assertEqual(hr.sesver_version(), "unknown")

    def test_torch_is_not_imported_by_module(self):
        src = (ROOT / "hata_raporu.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"(?m)^\s*(import torch|from torch)")
        self.assertEqual(src.count("hermes.agent.hamarat@gmail.com"), 1)  # alıcı tek yerde tanımlı


class UiTests(unittest.TestCase):
    def test_desktop_error_page_has_report_flow(self):
        import desktop
        entry = hr.record_text_error("MemoryError: yapay", "Traceback ...\nMemoryError: yapay", where="startup")
        self.assertEqual((entry["type"], entry["message"], entry["code"]), ("MemoryError", "yapay", "ram"))
        page = desktop._report_html()
        for needle in ("Hata raporu gönder", "E-posta uygulamasında aç", "Panoya kopyala",
                       "metnim ve seslerim dahil değil", "hermes.agent.hamarat@gmail.com", "pywebview.api"):
            self.assertIn(needle, page)
        self.assertNotRegex(page, r"\{(send|consent|details|prev|mail|copy|to|wait|noapi|title)\}")
        api = desktop.ReportApi()
        api._arm()  # başlatma hatası ekranı (bkz. _load_ui)
        self.assertIn("raporu hazırlayın", api.eposta())  # önizleme olmadan taslak açılmaz
        with mock.patch.object(hr, "system_lines", return_value=FAKE_SYSTEM):
            data = api.hazirla(False)
        self.assertIn("SesVer error report", data["text"])
        with mock.patch.object(hr, "send", return_value=(Path("/tmp/r.txt"), True)) as send:
            self.assertIn("E-posta taslağı açıldı", api.eposta())
            send.assert_called_once()

    def test_report_api_is_closed_on_gradio_page(self):
        """Bulgu 4: js_api aynı penceredeki 127.0.0.1 Gradio sayfasından çağrılamaz."""
        import desktop

        class FakeWindow:
            url = html = ""

            def load_url(self, url):
                self.url = url

            def load_html(self, page):
                self.html = page

        # pywebview js_api'ye alt çizgisiz, çağrılabilir öznitelikleri açar (webview/util.py
        # get_functions). Sayfanın görebildiği yöntemler bunlardır; kilidi açan _arm değil.
        api = desktop.ReportApi()
        exposed = sorted(n for n in dir(api) if not n.startswith("_") and callable(getattr(api, n)))
        self.assertEqual(exposed, ["eposta", "hazirla", "kopyala"])

        # Başarılı açılış: Gradio sayfası yüklenir, API kapalı kalır; hiçbir yan etki olmaz.
        server = mock.Mock(url="http://127.0.0.1:7860")
        server.wait_ready.return_value = True
        window = FakeWindow()
        with mock.patch.object(desktop, "_report_status"):
            desktop._load_ui(window, server, api)
        self.assertTrue(window.url.startswith("http://127.0.0.1:7860"))
        with mock.patch.object(hr, "build_report") as build, mock.patch.object(hr, "send") as send, \
                mock.patch.object(hr, "copy_to_clipboard") as copy:
            for call in (lambda: api.hazirla(True), api.eposta, api.kopyala):
                with self.assertRaises(PermissionError):
                    call()
            build.assert_not_called()
            send.assert_not_called()
            copy.assert_not_called()

        # Başlatma hatası: hata ekranı açılırken API etkinleşir.
        api2 = desktop.ReportApi()
        server2 = mock.Mock(error="RuntimeError: yapay", traceback="")
        server2.wait_ready.return_value = False
        window2 = FakeWindow()
        with mock.patch.object(desktop, "_report_status"), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            desktop._load_ui(window2, server2, api2)
        self.assertEqual(window2.url, "")
        self.assertIn("pywebview.api", window2.html)
        with mock.patch.object(hr, "system_lines", return_value=FAKE_SYSTEM):
            self.assertIn("SesVer error report", api2.hazirla(False)["text"])

    def test_launchers_tell_where_to_send_log(self):
        bat = (ROOT / "WINDOWS_BASLAT.bat").read_bytes()
        line = b"echo Sorun surerse sesver_log.txt dosyasini hermes.agent.hamarat@gmail.com adresine gonderin.\r\n"
        # Yalnız :baslat_durum (desktop.py açılamadı): sesver_log.txt yazılırken maskelenir.
        # :hata (kurulum adımı) bu dosyayı istemez: kurulum çıktısı yalnız konsoldadır.
        self.assertEqual(bat.count(line), 1)
        self.assertIn(b"echo Bu dosyada ev klasoru yollariniz gizlidir.\r\n", bat)
        self.assertIn(b"echo Sorun surerse hermes.agent.hamarat@gmail.com adresine yazin ve durdugu adimi "
                      b"bildirin: %ADIM%\r\n", bat)
        line.decode("ascii")  # eklenen satır ASCII (bat'ın echo satırlarında Türkçe karakter yok)
        sh = (ROOT / "macos_ortak.sh").read_text(encoding="utf-8")
        self.assertEqual(sh.count("hermes.agent.hamarat@gmail.com adresine gönderin."), 2)

    def test_every_send_instruction_names_a_masked_file(self):
        """Kabul ölçütü (bulgu 1): kullanıcıya gönderilmesi söylenen her dosya maskelidir.

        sesver_log.txt desktop._Tee ile yazılırken, kurulum_log_paylas.txt sihirbazda
        (SesVer.iss PaylasilabilirGunlukYaz) maskelenir; kurulum_log.txt hiçbir yerde
        gönderilecek dosya olarak geçmez.
        """
        import re
        masked = {"sesver_log.txt", "kurulum_log_paylas.txt"}
        sources = {
            "WINDOWS_BASLAT.bat": (ROOT / "WINDOWS_BASLAT.bat").read_text(encoding="utf-8"),
            "windows/SesVer.iss": (ROOT / "windows" / "SesVer.iss").read_text(encoding="utf-8-sig"),
            "windows-installer.yml": (ROOT / ".github" / "workflows" / "windows-installer.yml").read_text(
                encoding="utf-8"),
            "README.md": (ROOT / "README.md").read_text(encoding="utf-8"),
            "AI_KURULUM.md": (ROOT / "AI_KURULUM.md").read_text(encoding="utf-8"),
            "macos_ortak.sh": (ROOT / "macos_ortak.sh").read_text(encoding="utf-8"),
        }
        found = 0
        for name, text in sources.items():
            for line in text.splitlines():
                if not re.search(r"gönder|gonder|\bsend\b", line, re.I):
                    continue
                if line.lstrip().lower().startswith(("rem ", ";", "#", "//")):
                    continue  # yorum satırları kullanıcıya gösterilmez
                files = set(re.findall(r"\b[a-z_]+_log(?:_[a-z]+)?\.txt\b", line))
                for f in files - {"kurulum_log.txt"}:
                    self.assertIn(f, masked, f"{name}: {line.strip()[:120]}")
                found += bool(files & masked)
                if "kurulum_log.txt" in files:
                    self.assertRegex(line, r"göndermeyin|isteme\b", f"{name}: {line.strip()[:120]}")
        self.assertGreaterEqual(found, 8)

    def test_log_file_is_masked_while_writing(self):
        """desktop._Tee: sesver_log.txt'ye ev klasörü yolu, e-posta ve anahtar yazılmaz; konsol aynen."""
        import desktop
        console, log = io.StringIO(), io.StringIO()
        with mock.patch.object(hr, "_home_variants", return_value=[r"D:\Profiller\ozel kisi"]):
            tee = desktop._Tee(console, log)
        tee.write("SesVer günlüğü | Python 3.11.9 | C:\\Users\\Ornek Kisi\\AppData\\Local\\Programs\\"
                  "SesVer\\python-embed\\pythonw.exe\n")
        tee.write('  File "C:\\Us')  # yol iki write() çağrısına bölünür
        tee.write('ers\\baskakisi\\AppData\\Local\\Programs\\SesVer\\app.py", line 12\n')
        tee.write("cache: d:\\profiller\\OZEL KISI\\hf | /Users/ornekkullanici/x | ali@example.com\n")
        tee.write("yarim satir C:\\Users\\baskakisi\\x")
        self.assertNotIn("yarim satir", log.getvalue())  # satır sonu gelmeden yazılmaz
        tee.flush()
        out = log.getvalue()
        for leaked in ("Ornek Kisi", "Kisi", "baskakisi", "OZEL KISI", "ornekkullanici", "ali@example.com"):
            self.assertNotIn(leaked, out)
        self.assertIn(r"<ev>\AppData\Local\Programs\SesVer\app.py", out)
        self.assertIn(r"cache: <ev>\hf | <ev>/x | <e-posta>", out)
        self.assertTrue(out.endswith(r"yarim satir <ev>\x"))
        self.assertIn("Ornek Kisi", console.getvalue())  # kullanıcının kendi ekranı değişmez

    def test_long_line_without_newline_is_not_split_past_the_mask(self):
        """Siberguvenlik 1.2.1 bulgu C: 8192 karakteri aşan satır sonu yok çıktı kesilirken,
        kesime denk gelen ve sonraki write() ile tamamlanan metin/yol maskeden kaçmaz."""
        import desktop
        secret = "Bu benim gizli metnim, kimse görmesin"
        with mock.patch.object(hr, "_redact", hr.collections.deque(maxlen=256)):
            hr.remember_private(secret)
            for split in (len("Bu benim gizli "), len("Bu b"), len(secret) - 2):
                with self.subTest(split=split):
                    log = io.StringIO()
                    with mock.patch.object(hr, "_home_variants", return_value=[]):
                        tee = desktop._Tee(None, log)
                    dolgu = "\r" + "%" * (desktop._Tee._PENDING_LIMIT - 30)  # tqdm benzeri, satır sonu yok
                    tee.write(dolgu + "x C:\\Users\\Orn")
                    tee.write("ek Kisi\\AppData " + secret[:split])  # sınır aşılır: kesim burada
                    tee.write(secret[split:] + " son")
                    tee.flush()
                    out = log.getvalue()
                    for leaked in ("Bu benim", "gizli", "görmesin", "Orn", "Kisi"):
                        self.assertNotIn(leaked, out)
                    self.assertIn("x <ev>\\AppData <metin> son", out)
                    self.assertEqual(out.count("%"), len(dolgu) - 1)  # teknik çıktı kaybolmaz

    def test_mask_is_idempotent_for_pending_tail(self):
        # Taşmada bekletilen kuyruk maskelenmiş metindir; sonra yeniden maskelenince değişmemeli.
        import desktop
        tee = desktop._Tee(None, io.StringIO())
        for sample in ("C:\\Users\\Ornek Kisi\\x token=abc123 ali@example.com Bearer abcdefghijkl",
                       "<ev>\\x <metin> <e-posta> <anahtar> password=<gizli>"):
            once = tee._clean(sample)
            self.assertEqual(tee._clean(once), once)

    def test_settings_and_result_cards_have_report_button(self):
        import app
        demo = app.build_app()
        labels = [c["props"].get("value") for c in demo.config["components"] if c.get("type") == "button"]
        self.assertGreaterEqual(labels.count("Hata raporu gönder"), 4)  # ayarlar + 3 sonuç kartı (TR sayfa)
        self.assertIn("Send error report", labels)
        # Yarış önlemi: üretim, düğmeyi gizleyen/sayacı alan adımdan SONRA zincirlenir; ardından göster adımı gelir.
        deps = demo.config["dependencies"]
        btn = {c["id"] for c in demo.config["components"]
               if c.get("type") == "button" and c["props"].get("value") == "Hata raporu gönder"}
        for api in ("generate_audio", "clone_audio"):
            gen = next(i for i, d in enumerate(deps) if d.get("api_name") == api)
            hide = deps[deps[gen]["trigger_after"]]
            self.assertFalse(hide["queue"])
            self.assertTrue(btn & set(hide["outputs"]))
            show = [d for d in deps if d.get("trigger_after") == gen and btn & set(d["outputs"])]
            self.assertEqual(len(show), 1)
        with mock.patch.object(hr, "system_lines", return_value=FAKE_SYSTEM):
            box, prev, text, report, msg = app.report_open_ui()
        self.assertTrue(box["visible"])
        self.assertIn("SesVer error report", text)
        self.assertEqual(report["text"], text)


class DuplicatePrefixTests(unittest.TestCase):
    """Başlatma hatası satırı tür adını iki kez yazmasın ("MemoryError: MemoryError: …")."""

    def test_exc_line_does_not_repeat_type(self):
        class _ArrayMemoryError(MemoryError):  # numpy.core._exceptions._ArrayMemoryError taklidi
            pass

        cases = [
            (MemoryError("Unable to allocate 2 GiB"), "MemoryError: Unable to allocate 2 GiB"),
            (MemoryError("MemoryError: Unable to allocate 2 GiB"), "MemoryError: Unable to allocate 2 GiB"),
            (MemoryError("MemoryError: MemoryError: x"), "MemoryError: x"),
            (MemoryError("builtins.MemoryError: x"), "MemoryError: x"),
            (MemoryError(), "MemoryError"),
            (MemoryError("MemoryError"), "MemoryError"),
            (RuntimeError("MemoryError: x"), "RuntimeError: MemoryError: x"),  # farklı tür: zincir bilgisi kalır
            (RuntimeError("MemoryErrorish: x"), "RuntimeError: MemoryErrorish: x"),
            (_ArrayMemoryError("Unable to allocate"), "_ArrayMemoryError: Unable to allocate"),
        ]
        for exc, want in cases:
            with self.subTest(exc=repr(exc)):
                self.assertEqual(hr.exc_line(exc), want)

    def test_record_text_error_splits_type_once(self):
        cases = [
            ("MemoryError: MemoryError: x", ("MemoryError", "x")),
            ("MemoryError: ", ("MemoryError", "")),
            ("MemoryError", ("MemoryError", "")),
            ("torch.OutOfMemoryError: CUDA out of memory", ("OutOfMemoryError", "CUDA out of memory")),
            ("_ArrayMemoryError: Unable to allocate", ("_ArrayMemoryError", "Unable to allocate")),
            ("RuntimeError: MemoryError while loading", ("RuntimeError", "MemoryError while loading")),
            ("Sunucu 120 sn içinde başlatılamadı.", ("Error", "Sunucu 120 sn içinde başlatılamadı.")),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                entry = hr.record_text_error(text, "", where="startup")
                self.assertEqual((entry["type"], entry["message"]), want)
                self.assertNotIn(f"{want[0]}: {want[0]}", f"{entry['type']}: {entry['message']}")

    def test_desktop_startup_error_shows_type_once(self):
        import desktop

        class FakeWindow:
            html = ""

            def load_html(self, page):
                self.html = page

        server = desktop.Server(0)
        with mock.patch.object(desktop.app, "build_app",
                               side_effect=MemoryError("MemoryError: Unable to allocate 2.00 GiB")):
            server._run()
        self.assertEqual(server.error, "MemoryError: Unable to allocate 2.00 GiB")
        window = FakeWindow()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            desktop._load_ui(window, server)
        self.assertIn("MemoryError: Unable to allocate 2.00 GiB", window.html)
        self.assertNotIn("MemoryError: MemoryError", window.html)
        err = hr.last_error()
        assert err is not None
        self.assertEqual((err["type"], err["message"], err["code"]), ("MemoryError", "Unable to allocate 2.00 GiB", "ram"))
        with tempfile.TemporaryDirectory() as tmp:
            text = hr.build_report(error=err, log_path=Path(tmp) / "yok.txt", prev_path=Path(tmp) / "yok2.txt",
                                   system=FAKE_SYSTEM)["text"]
        summary = text.split("--- Traceback ---")[0]  # traceback'in son satırı Python'un ham çıktısıdır
        self.assertIn("Error: MemoryError: Unable to allocate 2.00 GiB", summary)
        self.assertNotIn("MemoryError: MemoryError", summary)


if __name__ == "__main__":
    unittest.main()
