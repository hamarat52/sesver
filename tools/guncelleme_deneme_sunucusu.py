"""Uygulama içinden güncelleme için yerel deneme sunucusu (yalnız 127.0.0.1): GitHub'ın iki uç noktasını taklit eder.

    GET /repos/hamarat52/sesver/releases/latest                       -> release JSON (tag, assets, digest, SHA256 notu)
    GET /hamarat52/sesver/releases/download/v<X.Y.Z>/SesVer-Kurulum-<X.Y.Z>.exe -> 302 /release-assets/<ad>
    GET /release-assets/<ad>                                          -> kurulum dosyası (isteğe bağlı yavaş)
    GET /saglik                                                       -> 200 "tamam" (hazır mı denetimi)

SesVer bu sunucuyu yalnız SESVER_GUNCELLEME_DENEME_SUNUCUSU=http://127.0.0.1:<port> verilirse kullanır
(bkz. guncelleme.deneme_sunucusu); adres ve SHA-256 kuralları GitHub'dakiyle aynıdır.

    python tools/guncelleme_deneme_sunucusu.py --kurulum SesVer-Kurulum-1.4.5.exe --surum 1.4.5 --port 18765
        [--bozuk-sha]      asset digest'i ve release notundaki SHA256 yanlış (dosya doğru): SesVer indirir ama çalıştırmaz
        [--hiz-kbps 300]   indirmeyi yavaşlatır (ilerleme çubuğunu görmek için)
        [--gunluk x.jsonl] her isteği bir satır JSON olarak yazar (yol, yöntem, başlık adları, gövde uzunluğu)

Kullanım yerleri: .github/workflows/windows-installer.yml (full-launch, adım 4b) ve yerel ekran görüntüleri.
Yalnız standart kütüphane.
"""
import argparse
import hashlib
import http.server
import json
import sys
import time
from pathlib import Path

REPO = "hamarat52/sesver"


def release_json(kok, surum, boyut, ozet):
    ad = f"SesVer-Kurulum-{surum}.exe"
    adres = f"{kok}/{REPO}/releases/download/v{surum}/{ad}"
    return {
        "tag_name": f"v{surum}", "name": f"SesVer {surum}", "draft": False, "prerelease": False,
        "html_url": f"https://github.com/{REPO}/releases/tag/v{surum}",
        "assets": [
            {"name": ad, "size": boyut, "digest": f"sha256:{ozet}", "state": "uploaded",
             "content_type": "application/octet-stream", "browser_download_url": adres},
            {"name": "SesVer-Kurulum-Windows.exe", "size": boyut, "digest": f"sha256:{ozet}", "state": "uploaded",
             "content_type": "application/octet-stream",
             "browser_download_url": f"{kok}/{REPO}/releases/download/v{surum}/SesVer-Kurulum-Windows.exe"},
        ],
        "body": f"## Deneme\n\n### SHA256\n\n```\n{ozet}  {ad}\n{ozet}  SesVer-Kurulum-Windows.exe\n```\n",
    }


def isleyici(veri, surum, ozet, hiz_kbps=0, gunluk=None):
    ad = f"SesVer-Kurulum-{surum}.exe"

    class Isleyici(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _kaydet(self, kod):
            satir = {"zaman": round(time.time(), 3), "yontem": self.command, "yol": self.path, "kod": kod,
                     "basliklar": sorted(self.headers.keys()), "user_agent": self.headers.get("User-Agent"),
                     "govde": int(self.headers.get("Content-Length") or 0)}
            print(json.dumps(satir, ensure_ascii=False), flush=True)
            if gunluk:
                with open(gunluk, "a", encoding="utf-8") as f:
                    f.write(json.dumps(satir, ensure_ascii=False) + "\n")

        def _gonder(self, kod, govde=b"", tur="application/json", ek=None):
            self._kaydet(kod)
            self.send_response(kod)
            self.send_header("Content-Type", tur)
            self.send_header("Content-Length", str(len(govde)))
            for a, d in (ek or {}).items():
                self.send_header(a, d)
            self.end_headers()
            if govde:
                self.wfile.write(govde)

        def do_GET(self):  # noqa: N802
            kok = f"http://127.0.0.1:{self.server.server_address[1]}"
            if self.path == "/saglik":
                return self._gonder(200, b"tamam", "text/plain")
            if self.path == f"/repos/{REPO}/releases/latest":
                return self._gonder(200, json.dumps(release_json(kok, surum, len(veri), ozet)).encode())
            if self.path == f"/{REPO}/releases/download/v{surum}/{ad}":
                return self._gonder(302, ek={"Location": f"/release-assets/{ad}"})
            if self.path == f"/release-assets/{ad}":
                self._kaydet(200)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(veri)))
                self.end_headers()
                parca = 64 * 1024
                for i in range(0, len(veri), parca):
                    self.wfile.write(veri[i:i + parca])
                    if hiz_kbps:
                        time.sleep(parca / (hiz_kbps * 1024))
                return None
            return self._gonder(404, b"{}")

        def log_message(self, *a):  # stderr'e Apache satırı yazmasın; _kaydet yeter
            pass

    return Isleyici


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--kurulum", required=True)
    p.add_argument("--surum", required=True)
    p.add_argument("--port", type=int, default=18765)
    p.add_argument("--bozuk-sha", action="store_true")
    p.add_argument("--hiz-kbps", type=int, default=0)
    p.add_argument("--gunluk")
    a = p.parse_args(argv)
    veri = Path(a.kurulum).read_bytes()
    ozet = hashlib.sha256(veri).hexdigest()
    if a.bozuk_sha:
        ozet = hashlib.sha256(veri + b"bozuk").hexdigest()
    sunucu = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), isleyici(veri, a.surum, ozet, a.hiz_kbps, a.gunluk))
    print(json.dumps({"adres": f"http://127.0.0.1:{sunucu.server_address[1]}", "surum": a.surum, "boyut": len(veri),
                      "yayinlanan_sha256": ozet, "bozuk_sha": a.bozuk_sha}), flush=True)
    try:
        sunucu.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
