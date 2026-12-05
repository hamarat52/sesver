"""Uygulama içinden güncelleme duman testi (CDP): açık bir SesVer penceresinde "Şimdi güncelle"ye gerçek
tıklamayla basar ve sonucu JSON olarak basar. Windows CI'da (full-launch, adım 4b) WebView2'nin hata ayıklama
portuyla, yerelde Chrome/Edge ile çalışır; CDP istemcisi tools/mikrofon_duman.py'dekidir (yalnız 127.0.0.1).

    python tools/guncelleme_duman.py --cdp http://127.0.0.1:9222 --uygulama http://127.0.0.1:7860 \\
        --beklenen dogrulama|kur [--ekran kanit.png]

Akış: Ayarlar → "Güncellemeleri şimdi denetle" → "Şimdi güncelle" görünür olmalı → tıklanır. Kuyruk uyarısı
penceresi açılırsa raporlanır ve "Kapat ve güncelle"ye basılır.
  dogrulama: indirme biter, SHA-256 tutmaz: hata şeridi data-sv-neden="dogrulama" görünmeli, SesVer açık kalmalı.
  kur:       "Kurulum başlıyor" (data-sv-durum="kuruluyor") görünmeli, ardından SesVer kapanmalı (sekme/bağlantı
             gider, --uygulama yanıt vermez).
Çıkış: 0 beklenen oldu, 1 olmadı, 2/4 SesVer ya da port yok (mikrofon_duman.sekme_bekle), 5 beklenmeyen hata.
"""
import argparse
import base64
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mikrofon_duman as md  # noqa: E402

DURUM_JS = """(() => {
  const vis = (e) => e && e.getClientRects().length;
  const go = document.getElementById('sv-update-go');
  const gob = go && (go.tagName === 'BUTTON' ? go : go.querySelector('button'));
  const prog = [...document.querySelectorAll('.sv-update-progress [data-sv-durum]')].find(vis);
  const err = [...document.querySelectorAll('.sv-update-result [data-sv-neden]')].find(vis);
  const modal = [...document.querySelectorAll('.sv-modal')].find(vis);
  const sonuc = [...document.querySelectorAll('.sv-update-result .sv-update')].find(vis);
  return {go: !!(gob && vis(gob)), go_aktif: !!(gob && !gob.disabled),
          ilerleme: prog ? prog.dataset.svDurum : null, ilerleme_metni: prog ? prog.innerText.trim() : null,
          hata: err ? err.dataset.svNeden : null, hata_metni: err ? err.innerText.trim() : null,
          pencere: modal ? modal.innerText.trim().slice(0, 300) : null,
          sonuc_metni: sonuc ? sonuc.innerText.trim().slice(0, 300) : null};
})()"""


def _ekran(s, yol):
    if not yol:
        return
    try:
        veri = s.cdp("Page.captureScreenshot", format="png")["data"]
        with open(yol, "wb") as f:
            f.write(base64.b64decode(veri))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"bilgi": f"ekran görüntüsü alınamadı: {exc}"}, ensure_ascii=False), flush=True)


def _bekle(s, kosul, sure, adim=0.25):
    son, bitis = None, time.monotonic() + sure
    while time.monotonic() < bitis:
        son = s.js(DURUM_JS)
        if son and kosul(son):
            return son, True
        time.sleep(adim)
    return son, False


def calistir(s, beklenen, ekran, uygulama):
    rapor = {"beklenen": beklenen, "gozlenen_ilerleme": []}
    s.cdp("Runtime.enable")
    for _ in range(120):
        if s.js("[...document.querySelectorAll('#sv-tabs button[role=tab]')].filter(x => x.offsetParent).length"):
            break
        time.sleep(0.5)
    s.cdp("Input.dispatchKeyEvent", type="keyDown", key="Escape")  # açılış ekranını geç
    s.cdp("Input.dispatchKeyEvent", type="keyUp", key="Escape")
    time.sleep(1.5)
    s.tikla(".sv-top-ayarlar")
    s.tikla(".sv-update-now")
    durum, oldu = _bekle(s, lambda d: d["go"] and d["go_aktif"], 30)
    rapor["denetim"] = durum
    if not oldu:
        rapor["hata"] = "'Şimdi güncelle' görünmedi"
        return rapor, 1
    s.tikla("#sv-update-go")
    bitis = time.monotonic() + 300
    while time.monotonic() < bitis:
        try:
            d = s.js(DURUM_JS)
        except (ConnectionError, OSError) as exc:
            rapor["baglanti"] = f"kapandı: {exc}"
            break
        if not d:
            time.sleep(0.2)
            continue
        if d["ilerleme"] and (not rapor["gozlenen_ilerleme"] or rapor["gozlenen_ilerleme"][-1] != d["ilerleme"]):
            rapor["gozlenen_ilerleme"].append(d["ilerleme"])
            if d["ilerleme"] == "kuruluyor":
                _ekran(s, ekran)
                break  # kur: kapanmayı aşağıda uygulama adresinden izle (sekme her ortamda kapanmayabilir)
        if d["pencere"] and not rapor.get("kuyruk_uyarisi"):
            rapor["kuyruk_uyarisi"] = d["pencere"]
            s.tikla(".sv-modal .sv-modal-danger")
            continue
        if d["hata"]:
            rapor.update(hata_nedeni=d["hata"], hata_metni=d["hata_metni"])
            _ekran(s, ekran)
            break
        time.sleep(0.2)
    if beklenen == "dogrulama":
        acik = md._yanit_veriyor(uygulama) if uygulama else None
        rapor["sesver_acik"] = acik
        gecti = rapor.get("hata_nedeni") == "dogrulama" and acik is not False
        return rapor, 0 if gecti else 1
    # kur: SesVer kapanmalı (yardımcı kurulumu başlatır).
    bitis = time.monotonic() + 90
    kapandi = False
    while time.monotonic() < bitis:
        if uygulama and not md._yanit_veriyor(uygulama):
            kapandi = True
            break
        time.sleep(0.5)
    rapor["sesver_kapandi"] = kapandi
    gecti = "kuruluyor" in rapor["gozlenen_ilerleme"] and kapandi and not rapor.get("hata_nedeni")
    return rapor, 0 if gecti else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cdp", default="http://127.0.0.1:9222")
    ap.add_argument("--uygulama", required=True)
    ap.add_argument("--beklenen", choices=("dogrulama", "kur"), required=True)
    ap.add_argument("--ekran")
    ap.add_argument("--bekle", type=float, default=300)
    ap.add_argument("--cdp-bekle", type=float, default=90)
    a = ap.parse_args()
    for adres in (a.cdp, a.uygulama):
        if not md._yerel_mi(adres):
            raise ValueError(f"yalnız yerel adres: {adres}")
    sekme, kod, hata = md.sekme_bekle(a.cdp, a.uygulama, a.bekle, a.cdp_bekle)
    if not sekme:
        print(json.dumps({"hata": hata, "kod": kod}, ensure_ascii=False), flush=True)
        return kod
    ws = md.WebSocket(sekme["webSocketDebuggerUrl"])
    try:
        rapor, kod = calistir(md.Sekme(ws), a.beklenen, a.ekran, a.uygulama)
    finally:
        try:
            ws.close()
        except OSError:
            pass
    rapor["kod"] = kod
    print(json.dumps(rapor, ensure_ascii=False, indent=1), flush=True)
    return kod


def _ana():
    md._utf8_cikti()
    try:
        return main()
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        print(json.dumps({"hata": f"beklenmeyen hata: {type(exc).__name__}: {exc}", "kod": 5}, ensure_ascii=False),
              flush=True)
        return 5


if __name__ == "__main__":
    sys.exit(_ana())
