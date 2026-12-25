"""SesVer — yerel VoxCPM2 ses üretimi."""
import os

# Üçüncü taraf modüller yüklenmeden önce telemetriyi kapat.
os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

import functools
import json
import logging
import random
import re
from html import escape
from pathlib import Path
from queue import Queue
from threading import Event, Lock, Thread
from time import perf_counter, sleep
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import gradio as gr
import numpy as np
import soundfile as sf

import audio_prep
import effects as fx
import gecici
import guncelleme
import guncelleme_kur
import hata_raporu
import hizlandirma as hiz
import i18n
import ice_aktarma
import kuyruk as kq
import kuyruk_arayuz as qa
import onarim
import surum
import voice_designer as vdes
import voice_library as vlib
from engines import ema as ema_motor  # Hızlı Mod; içe aktarmak torch/ema_lightning yüklemez
from i18n import t, tr_message

OUTPUT_DIR = Path(__file__).resolve().parent / "outputs"
MODEL_ID = "openbmb/VoxCPM2"
# Sabit model revizyonları (Hugging Face commit SHA'sı; 2026-11-08'de deponun main'i ile
# aynı olduğu doğrulandı). Depo sonradan güncellense de kullanıcılar aynı ağırlıkları alır;
# commit SHA'sı verildiğinde önbellekte o revizyon varsa dosyalar yeniden indirilmez.
# Değiştirmek bilinçli bir sürüm işidir (yeni SHA + gerçek üretim testi).
MODEL_REVISION = "32279effe8c19989596f05d353d1447f51d9e915"
WHISPER_MODEL = "small"  # faster-whisper bunu Systran/faster-whisper-small deposuna çevirir
WHISPER_REVISION = "536b0662742c02347bc0e980a01041f333bce120"
_model = None
_model_lock = Lock()
log = logging.getLogger("sesver")

# --- Duygu/ton seçici -------------------------------------------------------
# VoxCPM2'nin stil talimatı ayrı bir API parametresi değildir; metnin başına
# "(energetic)" gibi parantezli bir talimat eklenerek verilir (resmi demo ile
# aynı sözleşme — İngilizce anahtar kelime, Türkçe buton etiketi).
EMOTIONS = {
    "Nötr": None,
    "Sakin": "calm",
    "Enerjik": "energetic",
    "Neşeli": "cheerful",
    "Ciddi": "serious",
    "Heyecanlı": "excited",
    "Üzgün": "sad",
}


def _preview_text(text, emotion_label):
    instruction = EMOTIONS.get(emotion_label)
    text = (text or "").strip()
    if not instruction or not text:
        return text or t("(metin boş)")
    return f"({instruction}){text}"


def _in_lang(fn, lang):
    """Olay işleyicisini sabit bir arayüz dilinde çalıştırır (sayfa açılışındaki yarışa karşı)."""
    @functools.wraps(fn)
    def inner(*args, **kwargs):
        with i18n.use(lang):
            return fn(*args, **kwargs)
    return inner


def _choices(options):
    """Seçenek etiketi arayüz dilinde, değeri Türkçe anahtar (iş mantığı dilden bağımsız kalır)."""
    return [(t(k), k) for k in options]


# --- Üretim -------------------------------------------------------------


_gpu_disabled = False  # True: bu oturumda CUDA hatası yaşandı, bir daha denenmez (sonsuz döngü yok)


_model_yukleme_kilidi = Lock()  # iki istek (ör. durdurulan + yeni) modeli aynı anda iki kez yüklemesin
# Modelin bir kez indirilen boyutu (model.safetensors 4,58 GB + audiovae.pth 0,38 GB + küçük dosyalar).
MODEL_BOYUT_GB = 5
# Önbellekte bu dosyaların hepsi varsa model "diskte" sayılır (yalnız belleğe yüklenir, indirilmez).
_MODEL_DOSYALARI = ("config.json", "model.safetensors", "audiovae.pth")


def get_model(ilerleme=None):
    """Yalnız üretim kilidi içinden çağrılır; arayüz açılırken model yüklenmez.

    ``_gpu_disabled`` True ise (bu oturumda daha önce bir CUDA çalışma zamanı hatası:
    "no kernel image", CUDA OOM) model doğrudan CPU'da yüklenir: aynı oturumda
    ekran kartı bir daha denenmez (bkz. ``_reload_model_cpu``).
    ``ilerleme(bayt, toplam)``: model indirilirken bayt ilerlemesi (bkz. ``_model_yolu``).
    """
    global _model
    with _model_yukleme_kilidi:
        if _model is None:
            from voxcpm import VoxCPM
            _model = VoxCPM.from_pretrained(
                hf_model_id=_model_yolu(ilerleme), load_denoiser=False, optimize=False,
                device="cpu" if _gpu_disabled else None,
            )
    return _model


def _model_yolu(ilerleme=None):
    """VoxCPM2'nin sabit revizyonunun yerel klasörü (gerekirse bir kez indirilir).

    voxcpm 2.0.3 ``from_pretrained`` revizyon almaz; klasör yolu verilince indirmeyi
    atlayıp doğrudan onu yükler. ``HF_HUB_OFFLINE=1`` iken yalnız önbellek kullanılır.
    ``ilerleme`` verilirse indirme baytları ona bildirilir; kütüphanenin ham ilerleme
    satırı ("0/0 B | 0/0 B") hiçbir yere yazılmaz (bkz. ``_indirme_izleyici``).
    """
    from huggingface_hub import snapshot_download
    if ilerleme is None:
        return snapshot_download(repo_id=MODEL_ID, revision=MODEL_REVISION)
    return snapshot_download(repo_id=MODEL_ID, revision=MODEL_REVISION, tqdm_class=_indirme_izleyici(ilerleme))


def _indirme_izleyici(ilerleme):
    """snapshot_download'a verilen sessiz tqdm sınıfı: bayt çubuklarının (n, toplam) değerini
    ``ilerleme``ye iletir, ekrana/terminale hiçbir şey yazmaz. Hata ilerlemeyi bozar ama
    indirmeyi asla durdurmaz."""
    from tqdm.auto import tqdm

    class _Sessiz:
        def write(self, _metin):
            pass

        def flush(self):
            pass

    class _Izleyici(tqdm):
        def __init__(self, *args, **kwargs):
            kwargs.pop("name", None)  # huggingface_hub'ın kendi tqdm'ine özgü
            kwargs["disable"] = False
            kwargs["file"] = _Sessiz()
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            sonuc = super().update(n)
            if self.unit == "B":
                try:
                    ilerleme(int(self.n or 0), int(self.total or 0))
                except Exception:  # noqa: BLE001 — ilerleme gösterimi indirmeyi durdurmaz
                    pass
            return sonuc

    return _Izleyici


def _model_diskte():
    """Sabit revizyonun dosyaları Hugging Face önbelleğinde tam mı? Bilinemiyorsa None."""
    try:
        from huggingface_hub import try_to_load_from_cache
        return all(isinstance(try_to_load_from_cache(MODEL_ID, ad, revision=MODEL_REVISION), str)
                   for ad in _MODEL_DOSYALARI)
    except Exception:  # noqa: BLE001 — önbellek okunamıyorsa "bilinmiyor"
        return None


def _model_durumu():
    """Model durumu: "bellekte" (yüklü), "diskte" (önbellekte, yalnız yüklenecek) ya da "yok" (bir kez inecek).

    Önbellek okunamazsa "diskte" sayılır: kullanıcıya yanlışlıkla "indiriliyor" denmez; gerçekten
    indirme başlarsa ilerleme iletisi bunu ayrıca gösterir (bkz. ``_modeli_hazirla``)."""
    if _model is not None:
        return "bellekte"
    return "yok" if _model_diskte() is False else "diskte"


def _indirme_metni(bayt, toplam, lang=None):
    return t("Ses modeli indiriliyor: {done} / {total} GB (%{pct}). Bu yalnız bir kez olur.", lang,
             done=f"{bayt / 1e9:.2f}", total=f"{toplam / 1e9:.2f}", pct=int(bayt * 100 / toplam) if toplam else 0)


def _modeli_hazirla(progress):
    """Model kilidi içinden çağrılır (``yield from``): modeli yükler/indirir, indirme sürerken
    durum satırına anlamlı ilerleme verir ve modeli döndürür.

    Yükleme ayrı bir iş parçacığında yapılır; bu üreteç saniyede bir indirilen baytı yazar.
    Arayüz dili iş parçacığına geçmediği için metinler bu üreteçte ya da sabit dille kurulur."""
    if _model is not None:
        return get_model()
    lang = i18n.get_lang()
    son = {"bayt": 0, "toplam": 0}

    def ilerleme(bayt, toplam):
        if toplam != son["toplam"]:
            son.update(bayt=bayt, toplam=toplam)
        else:
            son["bayt"] = max(son["bayt"], bayt)
        if son["toplam"]:
            progress(0.05 + 0.13 * min(1.0, son["bayt"] / son["toplam"]),
                     desc=_indirme_metni(son["bayt"], son["toplam"], lang))

    kutu, bitti = {}, Event()

    def calis():
        try:
            kutu["model"] = get_model(ilerleme=ilerleme)
        except BaseException as exc:  # noqa: BLE001 — hata üretim akışına taşınır
            kutu["hata"] = exc
        finally:
            bitti.set()

    Thread(target=calis, name="sesver-model-yukleme", daemon=True).start()
    gosterilen = None
    while not bitti.wait(1.0):
        if son["toplam"] and son["bayt"] < son["toplam"]:
            metin = _indirme_metni(son["bayt"], son["toplam"], lang)
            if metin != gosterilen:
                gosterilen = metin
                yield None, None, metin
    if "hata" in kutu:
        raise kutu["hata"]
    return kutu["model"]


def _reload_model_cpu():
    """Ekran kartı çalışma anında patladığında (ör. Blackwell + cu126, CUDA OOM) tek seferlik
    CPU'ya düşüş: modeli boşaltır, ``_gpu_disabled``'ı işaretler ve CPU'da yeniden yükler.

    VoxCPM ``device=\"cpu\"`` parametresini doğrudan kabul eder (bkz. voxcpm/core.py
    ``resolve_runtime_device``); ``CUDA_VISIBLE_DEVICES`` gibi süreç çapında bir ortam
    değişkenine gerek yoktur ve zaten bu süreçte torch zaten CUDA ile başlatıldığı için
    işe yaramaz.
    """
    global _model, _gpu_disabled
    _gpu_disabled = True
    _model = None
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001 — bellek temizliği başarısız olsa da yeniden yükleme dener
        pass
    return get_model()


def _model_klasoru():
    """İnmiş ses modelinin Hugging Face önbelleğindeki klasörü (kullanıcıya gösterilir)."""
    ad = "models--" + MODEL_ID.replace("/", "--")  # ortak önbelleğin kendisi asla gösterilmez
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
        return str(Path(HF_HUB_CACHE) / ad)
    except Exception:  # noqa: BLE001: yalnız ileti için
        return f"~/.cache/huggingface/hub/{ad}"


def _cozumlu_ileti(entry, lang=None):
    """Çözümü belli hataların iletisi; diğerlerinde None (genel ileti kullanılır)."""
    if entry["code"] == "torch":
        if ONARICI.denetle_simdi():
            return _accel_block_reason(lang)
        return t("Üretim başarısız: **{neden}**. SesVer'i kapatıp yeniden açın.", lang, neden=escape(entry["reason"]))
    if entry["code"] == "model":
        return t("Üretim başarısız: **{neden}**. Bilgisayarı yeniden başlatıp deneyin. Sürerse şu klasörü silin; "
                 "model yeniden iner (yaklaşık {gb} GB): `{yol}`", lang, neden=escape(entry["reason"]),
                 gb=MODEL_BOYUT_GB, yol=_model_klasoru())
    return None


_whisper_model = None
_whisper_lock = Lock()


def _get_whisper():
    """Whisper'ı yalnız "Otomatik yazıya dök" tıklanınca yükler (küçük/int8/CPU)."""
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        _whisper_model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8",
                                      revision=WHISPER_REVISION)
    return _whisper_model


def _whisper_language():
    """Türkçe arayüzde Türkçe zorlanır (eski davranış); diğer arayüz dillerinde
    Whisper kaydın dilini kendisi algılar (VoxCPM2 çok dilli olduğu için kayıt
    Türkçe olmak zorunda değildir)."""
    return "tr" if i18n.get_lang() == i18n.DEFAULT else None


def auto_transcribe(reference_audio):
    if not reference_audio:
        raise gr.Error(t("Önce bir referans ses yükleyin."))
    gecici.dokun(reference_audio)
    try:
        with _whisper_lock:
            model = _get_whisper()
            segments, _info = model.transcribe(reference_audio, language=_whisper_language())
            text = " ".join(s.text.strip() for s in segments).strip()
    except Exception:
        import traceback
        traceback.print_exc()
        raise gr.Error(t("Otomatik yazıya dökme başarısız; metni elle yazabilirsiniz."))
    if not text:
        raise gr.Error(t("Ses anlaşılamadı; metni elle yazın."))
    return text


def transcribe_with_info(path):
    """auto_transcribe ile aynı model/kilit; VAD ile konuşma oranını da döndürür.

    VAD modeli faster-whisper'ın içinde gömülü gelir (yeni indirme yok).
    """
    with _whisper_lock:
        model = _get_whisper()
        segments, info = model.transcribe(path, language=_whisper_language(), vad_filter=True)
        text = " ".join(s.text.strip() for s in segments).strip()
    duration = float(getattr(info, "duration", 0) or 0)
    after = float(getattr(info, "duration_after_vad", duration) or 0)
    return text, (after / duration if duration else 0.0)


def _seed_everything(seed):
    """VoxCPM generate() seed almaz; rastgelelik torch.randn'den gelir."""
    import torch
    seed = int(seed)
    random.seed(seed)
    np.random.seed(seed % (2 ** 32))
    torch.manual_seed(seed)


def _build_kwargs(text, reference_audio, instruction, prompt_text, timesteps, voice_id=None, log_mode=None):
    """Üç kipin generate() parametrelerini tek yerde kurar ve tek satır loglar.

    Log yalnız kip/ses kimliği/parametre adlarını içerir; metin ve ses içeriği
    yazılmaz (gizlilik).
    """
    final_text = f"({instruction}){text}" if instruction else text
    kwargs = dict(text=final_text, cfg_value=2.0, inference_timesteps=int(timesteps))
    if prompt_text:
        # Devam kipi: model referansın GERÇEK içeriğini bilerek devam eder.
        # reference_wav_path ile birlikte verilince sonuç daha da sağlam olur.
        kwargs["prompt_wav_path"] = reference_audio
        kwargs["prompt_text"] = prompt_text
        kwargs["reference_wav_path"] = reference_audio
        mode = "devam+stil" if instruction else "devam"
    else:
        kwargs["reference_wav_path"] = reference_audio or None
        mode = ("kontrollu_klon" if instruction else "klon") if reference_audio else "referanssiz"
    mode = log_mode or mode
    names = ",".join(sorted(k for k, v in kwargs.items() if v is not None))
    log.info("istek kip=%s ses=%s parametreler=%s tarif=%s", mode, voice_id or "-", names,
             "var" if instruction else "yok")
    return mode, kwargs


def generate_audio(text, reference_audio, instruction=None, prompt_text=None, progress=gr.Progress(),
                   seed=None, timesteps=10, voice_id=None, log_mode=None):
    """Durumu hemen göster; aynı modelde üretimleri sıraya koy.

    prompt_text verilmişse VoxCPM2'nin "devam kipi" kullanılır: model referans
    sesin gerçek içeriğini bilerek devam eder, yalnız izole klonlamadan (ses
    rengini kopyalama) çok daha sadık bir taklit üretir. prompt_text yoksa
    (varsayılan) eski izole klonlama davranışı değişmeden kalır.

    progress: tahmini süreye göre 0.2→0.93 arası yumuşakça ilerleyen bir arka
    plan iş parçacığıyla beslenir (gerçek tqdm adımlarını değil, temiz Türkçe
    açıklamalı bir tahmini ilerleme gösterir — ham kütüphane çıktısı sızmaz).
    """
    # Eski çıktı, yeni istek başarısız olsa bile yeni ses sanılmasın.
    progress(0, desc=t("İstek kontrol ediliyor…"))
    yield None, None, t("İstek kontrol ediliyor…")
    ONARICI.bekle()  # açılıştaki denetim sürüyorsa: bozuk torch bu sürece yüklenip DLL'leri kilitlemesin
    blocked = _accel_block_reason()
    if blocked:
        # PyTorch bozuk, onarılıyor ya da Ayarlar'dan değişti: yarım/eski kurulumla model yüklenmesin.
        yield None, None, blocked
        raise gr.Error(blocked)
    text = (text or "").strip()
    prompt_text = (prompt_text or "").strip() or None
    if not text:
        raise gr.Error(t("Lütfen okunacak bir metin yazın."))
    if len(text) > 500:
        raise gr.Error(t("İlk sürümde en fazla 500 karakter kullanın; uzun metni bölün."))
    if prompt_text and not reference_audio:
        raise gr.Error(t("Referans metni yalnız bir referans ses yüklendiğinde kullanılabilir."))
    if reference_audio:
        gecici.dokun(reference_audio)  # klon referansı (dosya ya da mikrofon) kullanılıyor
        try:
            info = sf.info(reference_audio)
            if not 1 <= info.duration <= 30:
                raise ValueError("Süre 1–30 saniye olmalı.")
        except (OSError, RuntimeError, ValueError) as exc:
            raise gr.Error(t("Referans ses okunamadı. 1–30 saniyelik geçerli bir WAV yükleyin.")) from exc
    started = perf_counter()
    # Metin, tarif ve referans metni bundan sonra günlüğe (desktop._Tee) ve rapora hiç
    # yazılmaz: yalnız hata yolunda değil, kütüphane uyarısında da (bulgu 2).
    private = [text, prompt_text] + ([instruction] if instruction not in EMOTIONS.values() else [])
    hata_raporu.remember_private(*[v for v in private if v])
    # Model kilidinden ÖNCE ikinci ileti: kuyruk/elle üretim notu bu ilk iki iletiye eklenir
    # (_elle_oncelikli). İçerik modelin gerçek durumuna göre: önbellekte varsa "indiriliyor /
    # internet gerekir" denmez; yalnız gerçekten ilk kez inecekse boyutuyla söylenir.
    durum = _model_durumu()
    if durum == "yok":
        progress(0.05, desc=t("Ses modeli indiriliyor…"))
        yield None, None, t("İşleniyor… İlk kullanım: ses modeli bir kez indirilecek (yaklaşık {gb} GB, internet "
                            "gerekir). Sonraki açılışlarda yalnız yüklenir.", gb=MODEL_BOYUT_GB)
    elif durum == "diskte":
        progress(0.05, desc=t("Ses modeli yükleniyor…"))
        yield None, None, t("İşleniyor… Ses modeli belleğe yükleniyor. Model bilgisayarınızda kayıtlı; "
                            "indirme yapılmaz, birkaç dakika sürebilir.")
    else:
        progress(0.05, desc=t("İşleniyor…"))
        yield None, None, t("İşleniyor…")
    try:
        with _model_lock:
            model = yield from _modeli_hazirla(progress)
            # Kaba tahmin: karakter başına ~3-6 sn; uzun metin ve aynı anda
            # çalışan başka ağır uygulamalar süreyi belirgin artırabilir.
            est_min = max(1, round(len(text) * 3 / 60))
            est_max = max(est_min + 1, round(len(text) * 6 / 60))
            progress(0.2, desc=t("Ses üretiliyor…"))
            yield None, None, t(
                "Ses üretiliyor… Metninizin uzunluğuna göre tahmini {min}-{max} dakika "
                "sürebilir (başka ağır uygulamalar açıksa daha uzun sürer). "
                "**Pencereyi kapatmayın, bu normal**; bittiğinde burada 'Tamamlandı' yazacak.",
                min=est_min, max=est_max,
            )
            _mode, generate_kwargs = _build_kwargs(text, reference_audio, instruction, prompt_text, timesteps,
                                                   voice_id=voice_id, log_mode=log_mode)
            if seed is not None:
                # "Aynı tarif + aynı seed = aynı ses" için üretimden hemen önce.
                _seed_everything(seed)
            # Model.generate() tek bloklayıcı çağrı; gerçek adım bilgisi vermez.
            # Tahmini sürenin ortasına göre yumuşakça 0.2→0.93 arası ilerleyen
            # bir arka plan iş parçacığı, ilerlemeyi donuk göstermez.
            stop_ticking = Event()

            ticker_desc = t("Ses üretiliyor…")

            def _tick():
                est_seconds = max(10.0, (est_min + est_max) / 2 * 60)
                t0 = perf_counter()
                while not stop_ticking.wait(0.4):
                    frac = 0.2 + 0.73 * min(1.0, (perf_counter() - t0) / est_seconds)
                    progress(frac, desc=ticker_desc)

            ticker = Thread(target=_tick, daemon=True)
            ticker.start()
            try:
                try:
                    wav = model.generate(**generate_kwargs)
                except Exception as exc:
                    # "no kernel image"/CUDA OOM: torch.cuda.is_available() kuruluşta True
                    # dönmüş olabilir ama gerçek işlem burada patlar. Ekran kartı bu oturumda
                    # bir daha denenmez (_gpu_disabled); tek seferlik CPU'ya düşüş + tek bilgi.
                    code, _reason = hata_raporu.classify_error(exc)
                    if code not in ("cuda_kernel", "cuda_oom") or _gpu_disabled:
                        raise
                    log.warning("ekran kartı hatası (%s), bu oturumda CPU'ya tek seferlik geçiliyor: %s",
                                code, exc)
                    model = _reload_model_cpu()
                    fallback_msg = t("Ekran kartı bu sürümde kullanılamadı, işlemciyle devam ediliyor; "
                                    "daha yavaş. Ayrıntı: Ayarlar.")
                    progress(0.2, desc=fallback_msg)
                    yield None, None, fallback_msg
                    wav = model.generate(**generate_kwargs)
            finally:
                stop_ticking.set()
                ticker.join(timeout=2)
            progress(0.95, desc=t("Ses dosyası kaydediliyor…"))
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            output = str(OUTPUT_DIR / f"ai-ile-uretildi-{uuid4().hex}.wav")
            sf.write(output, wav, model.tts_model.sample_rate)
    except Exception as exc:
        # Ayrıntı (traceback) sesver_log.txt'ye yazılır; kullanıcının metni oradan ve hata
        # raporundan silinir (hata_raporu.record_error). Kullanıcıya hatanın türü söylenir.
        entry = hata_raporu.record_error(exc, redact=private, where=log_mode or "generate")
        yield None, None, _cozumlu_ileti(entry) or t(
            "Üretim başarısız: **{neden}**. Diğer ağır uygulamaları kapatıp kısa bir metinle tekrar deneyin; "
            "bellek hatasında SesVer'i yeniden başlatın. Ayrıntı: sesver_log.txt. Sorun sürerse "
            "“Hata raporu gönder” düğmesiyle bize bildirin.", neden=escape(entry["reason"])
        )
        return
    progress(1.0, desc=t("Tamamlandı"))
    yield output, output, t("Tamamlandı: {sec} saniye. AI ile üretildi.", sec=f"{perf_counter() - started:.1f}")


def _normal_generate(text, emotion_label, progress=gr.Progress()):
    yield from generate_audio(text, None, EMOTIONS.get(emotion_label), progress=progress)


def _clone_generate(text, reference_audio, emotion_label, prompt_text, progress=gr.Progress()):
    yield from generate_audio(text, reference_audio, EMOTIONS.get(emotion_label), prompt_text, progress=progress)


def _elle_oncelikli(uretec):
    """Elle Üret'i kuyrukla paylaştırır (generate_audio'nun gövdesine dokunmadan sarar).

    - 500 karakter sınırı aynen geçerlidir; ileti uzun metin için “Kuyruğa ekle”yi gösterir.
    - Kuyruk çalışıyorsa elle üretim, kuyruğun şu anki PARÇASI bitince araya girer
      (Kuyruk.elle_uretim); bekleme sırasında durum satırı bunu söyler.
    """
    @functools.wraps(uretec)
    def inner(text, *args, **kwargs):
        if len((text or "").strip()) > kq.PARCA_EN_FAZLA:
            yield None, None, t("İstek kontrol ediliyor…")
            raise gr.Error(t("Üret en fazla 500 karakter alır. Daha uzun metni (10.000 karaktere kadar) "
                             "“Kuyruğa ekle” ile ekleyin; parçalara bölünüp tek ses dosyası olur."))
        kuyruk = _KUYRUK if _KUYRUK is not None and _KUYRUK.calisiyor else None
        if kuyruk is None:
            yield from uretec(text, *args, **kwargs)
            return
        not_ = t("Kuyruk çalışıyor: üretiminiz kuyruğun şu anki parçası bitince başlayacak, sonra kuyruk "
                 "kaldığı yerden sürecek.")
        with kuyruk.elle_uretim():
            # generate_audio'nun ilk iki iletisi model kilidinden ÖNCE gelir ("kontrol ediliyor",
            # "işleniyor"); bekleme bu ikincisinden sonra olur. Not yalnız bu ikisine eklenir.
            for i, out in enumerate(uretec(text, *args, **kwargs)):
                if i < 2 and isinstance(out, tuple) and len(out) == 3 and out[0] is None and out[2]:
                    out = (out[0], out[1], f"{out[2]}\n\n{not_}")
                yield out
    return inner


generate_audio = _elle_oncelikli(generate_audio)


# --- Ses kütüphanesi --------------------------------------------------------
RANDOM_VOICE = "rastgele"
QUALITY = {"Hızlı": 6, "Dengeli": 10, "En İyi": 16}  # inference_timesteps (Dengeli = eski varsayılan)
SIMILARITY_NOTE = "Duygu seçmek sesin benzerliğini biraz azaltır."
DESIGN_KAYNAK = "Tarifle tasarlandı (sentetik ses, gerçek kişi değil)"
_RANDOM_CARD = {
    "id": RANDOM_VOICE, "ad": "🎲 Rastgele ses", "kategori": "Referanssız", "hazir": True, "ornek": None,
    "aciklama": "Her üretimde yeni, kalıcı olmayan bir ses. Duygu seçici serbestçe kullanılır.",
}


def _voice_list():
    """Kartlar için hafif liste (gr.State içinde tutulur)."""
    return [{k: v[k] for k in ("id", "ad", "aciklama", "kategori", "hazir", "ornek")} for v in vlib.list_voices()]


def _voice_name(voice):
    """Hazır seslerin (ve Rastgele kartının) adı/açıklaması arayüz dilinde gösterilir;
    kullanıcının kendi seslerine dokunulmaz."""
    return t(voice["ad"]) if voice.get("hazir") or voice.get("id") == RANDOM_VOICE else voice["ad"]


def _mode_info(voice_id, emotion_label, text=""):
    """Seçili sese ve duyguya göre kipi ve modele gidecek metni açıklar."""
    instruction = EMOTIONS.get(emotion_label)
    if not voice_id or voice_id == RANDOM_VOICE:
        return t("**Rastgele ses** · Üretilecek: _{text}_", text=_preview_text(text, emotion_label))
    voice = vlib.get_voice(voice_id)
    if not voice:
        return t("Seçili ses bulunamadı; kütüphaneden yeniden seçin.")
    if instruction:
        # 1.4.4: benzerlik uyarısı parlak kırmızı (.sv-danger); okunurluk için koyu kırmızı tonu (bkz. _CSS).
        note = f'<span class="sv-danger">{escape(t(SIMILARITY_NOTE))}</span>'
        return t("**{ad}** · Kontrollü Klon kipi (`{instruction}`). ⚠️ {note} En sadık sonuç için “Nötr” kalsın.",
                 ad=escape(_voice_name(voice)), instruction=instruction, note=note)
    return t("**{ad}** · Devam kipi: kayıtlı sesin kendi kaydı ve metniyle sürdürülür; "
             "tarif ya da duygu eklenmez (en yüksek benzerlik).", ad=escape(_voice_name(voice)))


def library_generate(text, emotion_label, quality="Dengeli", voice_id=RANDOM_VOICE,
                     progress=gr.Progress()):
    """Kütüphanedeki seçili sesle üretim.

    Rastgele → referanssız (eski Normal Üretim); kayıtlı ses + Nötr → Devam;
    kayıtlı ses + duygu → Kontrollü Klon.
    """
    instruction = EMOTIONS.get(emotion_label)
    steps = QUALITY.get(quality, 10)
    voice_id = voice_id or RANDOM_VOICE
    if voice_id == RANDOM_VOICE:
        yield from generate_audio(text, None, instruction, progress=progress, timesteps=steps,
                                  voice_id=RANDOM_VOICE)
        return
    voice = vlib.get_voice(voice_id)
    if not voice:
        raise gr.Error(t("Seçili ses bulunamadı; kütüphaneden yeniden seçin."))
    if instruction:
        yield from generate_audio(text, voice["ref_wav"], instruction, None, progress=progress,
                                  timesteps=steps, voice_id=voice_id)
    else:
        yield from generate_audio(text, voice["ref_wav"], None, voice["ref_text"], progress=progress,
                                  timesteps=steps, voice_id=voice_id)


def _voice_error(exc):
    # voice_library/audio_prep iletileri Türkçe üretilir; burada arayüz diline çevrilir.
    return gr.Error(tr_message(str(exc)) or t("İşlem yapılamadı."))


def _bildir(msg, sure=5):
    """Anlık sonuç iletisi (1.4.4): birkaç saniye görünen bildirim balonu, kalıcı durum yazısı değil.

    "Kuyruğa eklendi", "Ses silindi.", "Kaydedildi" gibi iletiler eskiden Sonuç kartında ya da kartların
    altında süresiz kalıyor, sonradan üretilen sesle ilgili sanılıyordu. Markdown kalını HTML'e çevrilir
    (bildirim HTML gösterir); başlık boş (Gradio'nun İngilizce "Success" başlığı çıkmasın)."""
    gr.Success(re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", msg or ""), duration=sure, title="")


def _bildirerek(fn, lang):
    """İleti döndüren olay işleyicisini sayfa dilinde çalıştırır, iletiyi bildirim balonuyla gösterir."""
    @functools.wraps(fn)
    def inner(*args, **kwargs):
        with i18n.use(lang):
            _bildir(fn(*args, **kwargs))
    return inner


def _iletiyi_bildir(fn, lang, sira):
    """fn'in döndürdüğü demetin `sira`. öğesi (ileti) bildirim balonuna gider, kalanı çıktılara.
    İşlevin kendisi (ve testleri) değişmez; ``__wrapped__`` ile ulaşılır."""
    @functools.wraps(fn)
    def inner(*args, **kwargs):
        with i18n.use(lang):
            out = list(fn(*args, **kwargs))
            _bildir(out.pop(sira))
            return tuple(out)
    return inner


def delete_voice_ui(voice_id, selected):
    """Onay penceresinde "Evet, sil": ses silinir, onay penceresi kapanır, "Ses silindi." anlık bildirimdir."""
    try:
        vlib.delete_voice(voice_id)
    except vlib.VoiceError as exc:
        raise _voice_error(exc)
    new_selected = RANDOM_VOICE if selected == voice_id else selected
    _bildir(t("Ses silindi."))
    return _voice_list(), new_selected, None, gr.update(visible=False)


# --- Efektler (üretim sonrası DSP) --------------------------------------------
_FX_KEYS = list(fx.EFFECTS)


def _fx_settings(levels=None, room="salon"):
    """Efekt düğmeleri ({ad: 0-100}) + oda ön ayarı → ses.json biçimindeki liste.

    1.4.4: aç/kapa kutucuğu yok; her efekt 0'dan başlar ve 0 = uygulanmaz. 0'dan büyük değerin ses
    işleme davranışı eskisiyle aynıdır (aynı effects.py zinciri, aynı yoğunluk)."""
    levels = levels if isinstance(levels, dict) else {}
    out = []
    for key in _FX_KEYS:
        try:
            level = int(round(float(levels.get(key) or 0)))
        except (TypeError, ValueError):
            level = 0
        if level > 0:
            entry = {"ad": key, "yogunluk": min(level, 100)}
            if key == "oda":
                entry["on_ayar"] = room if room in fx.ROOM_PRESETS else "salon"
            out.append(entry)
    return fx.clean_settings(out)


def _fx_values(efektler):
    """ses.json ön ayarı → [düğme değerleri {ad: 0-100}, oda ön ayarı] (select_voice_ui çıktısı)."""
    by_name = {e["ad"]: e for e in fx.clean_settings(efektler)}
    levels = {key: int(by_name[key]["yogunluk"]) if key in by_name else 0 for key in _FX_KEYS}
    return [levels, by_name.get("oda", {}).get("on_ayar", "salon")]


def apply_effects_ui(raw_path, levels=None, room="salon"):
    """Ham sesin kopyasına efekt zinciri; model yeniden çalışmaz."""
    settings = _fx_settings(levels, room)
    if not raw_path:
        return None, None, t("Önce bir ses üretin; efektler üretilen sese uygulanır.")
    if not settings:
        return None, None, t("Efekt kapalı; ham ses olduğu gibi kullanılıyor.")
    audio, sr = sf.read(str(raw_path), dtype="float32", always_2d=True)
    out = fx.apply(audio.mean(axis=1), sr, settings)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stem = Path(raw_path).stem.split("-fx-")[0]
    for old in OUTPUT_DIR.glob(f"{stem}-fx-*.wav"):
        old.unlink(missing_ok=True)
    path = OUTPUT_DIR / f"{stem}-fx-{uuid4().hex[:6]}.wav"
    sf.write(str(path), out, sr, subtype="PCM_16")
    names = ", ".join(f"{t(fx.EFFECTS[e['ad']])} %{e['yogunluk']}" for e in settings)
    return str(path), str(path), t(
        "Efekt uygulandı: {names}. Seviye {lufs} LUFS, tepe {peak} dBTP. Ham ses ayrıca korunuyor.",
        names=names, lufs=f"{fx.loudness_lufs(out, sr):.1f}", peak=f"{fx.true_peak_dbtp(out):.1f}",
    )


def save_fx_preset_ui(voice_id, levels=None, room="salon"):
    """Efekt ön ayarını seçili sese kaydeder (hazır seslerde de; kopyalamak gerekmez, bkz.
    voice_library.update_effects). Sonuç anlık bildirimdir."""
    if not voice_id or voice_id == RANDOM_VOICE:
        raise gr.Error(t("Ön ayar yalnız kayıtlı bir sese kaydedilebilir."))
    try:
        voice = vlib.update_effects(voice_id, _fx_settings(levels, room))
    except vlib.VoiceError as exc:
        raise _voice_error(exc)
    msg = t("Efekt ön ayarı **{ad}** sesine kaydedildi.", ad=escape(_voice_name(voice)))
    _bildir(msg)
    return msg


def select_voice_ui(voice_id, emotion_label, text):
    """Kart seçimi: kip açıklaması ve sesin efekt ön ayarı (düğme değerleri + oda) yüklenir."""
    voice = vlib.get_voice(voice_id) if voice_id != RANDOM_VOICE else None
    values = _fx_values(voice["varsayilan_efektler"] if voice else [])
    return [voice_id, _mode_info(voice_id, emotion_label, text)] + values


# --- Ses oluştur: seçimlerle tarif -------------------------------------------
_DMAP = vdes.load_map()
_SAMPLE_CATEGORIES = [(label, key) for key, label in _DMAP["kategori_etiketleri"].items()]
# Kısa referans (4-8 sn) devam kipinde kimlik kaymasına yol açıyor; varsayılan ve alt sınır buna göre.
_DEFAULT_SAMPLE_SECONDS = 14
_MIN_SAMPLE_SECONDS = 10
_MAX_SAMPLE_SECONDS = 20
_SHORT_SAMPLE_SECONDS = 8
_FRAGILE_TEXTURES = ("Nefesli", "Pürüzlü")
SHORT_SAMPLE_WARNING = ("Kısa örnek: bu sesle yapılan sonraki üretimlerde benzerlik düşebilir. "
                        "Daha uzun bir örnek cümleyle yeniden tasarlamanı öneririz.")
TEXTURE_WARNING = "Bu doku sonraki üretimlerde zayıflayabilir."


def _slider_labels(group):
    return list(_DMAP["gruplar"][group]["secenekler"])


def _slider_default(group):
    return _slider_labels(group).index(_DMAP["gruplar"][group]["varsayilan"]) + 1


def design_selections(cins, yas, kullanim, perde, ton, doku, hiz, enerji):
    """Arayüz değerlerini birleştiricinin beklediği sözlüğe çevirir (kaydırıcı 1'den başlar)."""
    def at(group, index):
        labels = _slider_labels(group)
        return labels[min(max(int(round(index or 1)) - 1, 0), len(labels) - 1)]

    return {"cinsiyet": cins, "yas": yas, "kullanim": kullanim, "perde": at("perde", perde), "ton": ton,
            "doku": list(doku or [])[:2], "hiz": at("hiz", hiz), "enerji": at("enerji", enerji)}


def rebuild_description_ui(cins, yas, kullanim, perde, ton, doku, hiz, enerji, manual, current):
    secimler = design_selections(cins, yas, kullanim, perde, ton, doku, hiz, enerji)
    tarif, parcalar, uyarilar = vdes.build_description(secimler, _DMAP)
    uyarilar = [tr_message(u) for u in uyarilar]
    if (doku or []) and len(doku) > 2:
        uyarilar.insert(0, t("Ses dokusu için en fazla 2 seçim kullanılır; ilk ikisi alındı."))
    warn = "  \n".join(f"⚠️ {escape(u)}" for u in uyarilar)
    head = (t('<p class="sv-fine"><b>Elle düzenlendi:</b> seçimler tarifin üzerine yazmıyor.</p>')
            if manual else "")
    # Rozet ipucu (fareyle üstüne gelince) seçimin arayüz dilindeki adını gösterir.
    parcalar = [(en, t(label)) for en, label in parcalar]
    return (current if manual else tarif), head + vdes.parts_html(parcalar), warn


def apply_template_ui(name, seconds):
    secimler, kategori = vdes.template(_DMAP, name)
    idx = {g: _slider_labels(g).index(secimler[g]) + 1 for g in ("perde", "hiz", "enerji")}
    kategori = kategori or "masal"
    return (secimler["cinsiyet"], secimler["yas"], secimler["kullanim"], idx["perde"], secimler["ton"],
            list(secimler["doku"]), idx["hiz"], idx["enerji"], kategori,
            vdes.sample_text(kategori, seconds, _DMAP), False)


def sample_estimate_md(text):
    sec = vdes.estimate_seconds(text, _DMAP)
    return t("Örnek ses ≈ **{sec} sn** (tahmini; okunacak metnin uzunluğundan hesaplanır).", sec=f"{sec:.0f}")


SEED_EN_FAZLA = 2 ** 32 - 1  # np.random.seed sınırı: aynı seed = aynı ses garantisi bu aralıkta geçerli


def seed_coz(deger):
    """Kullanıcının yazdığı seed → int (0..2^32-1); geçersizse None.

    Yalnız rakamlar kabul edilir (Arapça-Hint rakamları da): negatif, ondalıklı, boş ya da
    sınırı aşan değer reddedilir; sessizce yuvarlanmaz ya da mod alınmaz (aynı seed = aynı ses).
    """
    if isinstance(deger, bool):
        return None
    if isinstance(deger, int):
        sayi = deger
    else:
        metin = str(deger if deger is not None else "").strip()
        if not metin or not metin.isdecimal():
            return None
        sayi = int(metin)
    return sayi if 0 <= sayi <= SEED_EN_FAZLA else None


def _seed_hatasi(n):
    return gr.Error(t("Aday {n}: seed sıfır ya da pozitif bir tam sayı olmalı (en fazla {en_fazla}).",
                      n=n, en_fazla=SEED_EN_FAZLA))


def _aday_girdisi(tarif, text):
    tarif = (tarif or "").strip().strip("()").strip()
    text = (text or "").strip()
    if not tarif:
        raise gr.Error(t("Önce seçim yapın ya da Gelişmiş alanına bir tarif yazın."))
    if not text:
        raise gr.Error(t("Örnek cümle boş olamaz."))
    return tarif, text


def _aday_etiketi(n, seed, sec):
    return t("Aday {n} · seed {seed} · {sec} saniye", n=n, seed=seed, sec=f"{sec:.1f}")


def _aday_sesi(tarif, text, quality, seed, progress, sar):
    """Bir adayı üretir; generate_audio'nun ara iletilerini ``sar(ileti)`` ile verir.
    Döndürdüğü: (ses yolu ya da None, geçen saniye, son ileti)."""
    started = perf_counter()
    last = None
    for last in generate_audio(text, None, tarif, progress=progress, seed=seed,
                               timesteps=QUALITY.get(quality, 10), voice_id=f"aday-{seed}", log_mode="tasarim"):
        yield sar(last[2])
    return (last[0] if last else None), perf_counter() - started, (last[2] if last else None)


def design_candidates(tarif, text, quality, seed1, seed2, seed3, seed4, cands, cins, yas, kullanim, perde, ton,
                      doku, hiz, enerji, progress=gr.Progress()):
    """4 aday: aynı tarif + aynı cümle, kutulardaki seed'ler. Her aday hazır olunca kartına düşer.

    ``cands``: kart sırası ("0".."3") → {"seed", "yol", "sure", "tarif", "text", "secimler"}; seçme ve
    kaydetme adayın GERÇEKTEN üretildiği seed'i buradan alır (kutudaki sonradan değişmiş olabilir).
    """
    tarif, text = _aday_girdisi(tarif, text)
    seeds = []
    for i, deger in enumerate((seed1, seed2, seed3, seed4)):
        seed = seed_coz(deger)
        if seed is None:
            raise _seed_hatasi(i + 1)
        seeds.append(seed)
    secimler = design_selections(cins, yas, kullanim, perde, ton, doku, hiz, enerji)
    cands = {}
    audios: list = [None] * 4
    labels = [t("Aday {n} · seed {seed} · sırada", n=i + 1, seed=s) for i, s in enumerate(seeds)]

    def pack(status):
        return (*audios, *labels, status, cands, gr.update(visible=False), None)

    yield pack(t("4 aday sırayla üretilecek (seed {seeds}). İlk aday hazır olunca dinleyebilirsiniz.",
                 seeds=", ".join(map(str, seeds))))
    started = perf_counter()
    for i, seed in enumerate(seeds):
        labels[i] = t("Aday {n} · seed {seed} · üretiliyor…", n=i + 1, seed=seed)
        yol, sure, son = yield from _aday_sesi(tarif, text, quality, seed, progress,
                                               lambda msg, n=i + 1: pack(t("Aday {n}/4 · {msg}", n=n, msg=msg)))
        if not yol:
            labels[i] = t("Aday {n} · seed {seed} · başarısız", n=i + 1, seed=seed)
            yield pack(son or t("Üretim başarısız."))
            return
        audios[i] = yol
        cands[str(i)] = {"seed": seed, "yol": yol, "sure": round(sure, 1), "tarif": tarif, "text": text,
                         "secimler": secimler}
        labels[i] = _aday_etiketi(i + 1, seed, sure)
        if i < 3:
            yield pack(t("Aday {n}/4 hazır: {sec} saniye.", n=i + 1, sec=f"{sure:.1f}") + " " + t("Sıradaki üretiliyor…"))
        else:
            yield pack(t("Tamamlandı: 4 aday, toplam {sec} saniye. Birini seçip kaydedin.",
                         sec=f"{perf_counter() - started:.1f}"))


def regenerate_candidate(index, tarif, text, quality, seed_deger, cands, picked, cins, yas, kullanim, perde, ton,
                         doku, hiz, enerji, progress=gr.Progress()):
    """Tek adayı (kart ``index``) kutudaki seed'le yeniden üretir; diğer adaylara dokunulmaz.

    Çıktılar: o kartın sesi, etiketi, durum, cands, kaydet grubu, seçili aday. Seçili aday yeniden
    üretilirse seçim kalkar (kaydedilecek ses değişti); başka bir kart seçiliyse seçim korunur.
    """
    n = index + 1
    tarif, text = _aday_girdisi(tarif, text)
    seed = seed_coz(seed_deger)
    if seed is None:
        raise _seed_hatasi(n)
    secimler = design_selections(cins, yas, kullanim, perde, ton, doku, hiz, enerji)
    cands = dict(cands or {})
    eski = cands.get(str(index))
    keep = gr.update()
    label = t("Aday {n} · seed {seed} · üretiliyor…", n=n, seed=seed)
    yield keep, label, t("Aday {n} yeniden üretiliyor (seed {seed}). Diğer adaylar değişmez.", n=n, seed=seed), \
        cands, keep, keep
    yol, sure, son = yield from _aday_sesi(
        tarif, text, quality, seed, progress,
        lambda msg: (keep, label, t("Aday {n}/4 · {msg}", n=n, msg=msg), cands, keep, keep))
    if not yol:
        # Eski ses kartta kalır; etiketi de ona döner (ses ile etiket hep aynı seed'i gösterir).
        geri = _aday_etiketi(n, eski["seed"], eski["sure"]) if eski else \
            t("Aday {n} · seed {seed} · başarısız", n=n, seed=seed)
        yield keep, geri, son or t("Üretim başarısız."), cands, keep, keep
        return
    cands[str(index)] = {"seed": seed, "yol": yol, "sure": round(sure, 1), "tarif": tarif, "text": text,
                         "secimler": secimler}
    secim_kalkar = picked is not None and int(picked) == index
    yield (yol, _aday_etiketi(n, seed, sure),
           t("Tamamlandı: Aday {n}, seed {seed}, {sec} saniye. Diğer adaylar değişmedi.", n=n, seed=seed,
             sec=f"{sure:.1f}"),
           cands, gr.update(visible=False) if secim_kalkar else keep, None if secim_kalkar else keep)


def candidate_warnings(path, meta=None):
    """Kaydı engellemeyen uyarılar: kısa örnek ve sonradan zayıflayabilen doku."""
    out = []
    try:
        if sf.info(path).duration < _SHORT_SAMPLE_SECONDS:
            out.append(SHORT_SAMPLE_WARNING)
    except (RuntimeError, TypeError, OSError):
        pass
    doku = ((meta or {}).get("secimler") or {}).get("doku") or []
    if any(d in _FRAGILE_TEXTURES for d in doku):
        out.append(TEXTURE_WARNING)
    return out


def _secilen_aday(picked, cands):
    if picked is None:
        return None
    return (cands or {}).get(str(int(picked)))


def pick_candidate_ui(index, cands):
    """Kart ``index``'i seçer. Döner: (seçili kart sırası, kaydet grubu, ileti)."""
    aday = _secilen_aday(index, cands)
    if not aday or not aday.get("yol"):
        raise gr.Error(t("Bu aday henüz üretilmedi."))
    msg = t("Seçilen: **Aday {n}** (seed {seed}). Ad verip kaydedin.", n=index + 1, seed=aday["seed"])
    warns = candidate_warnings(aday["yol"], aday)
    if warns:
        msg += "\n\n" + "  \n".join(f"⚠️ {escape(t(w))}" for w in warns)
    return index, gr.update(visible=True), msg


def save_designed_ui(name, aciklama, kategori, picked, cands):
    """Seçili adayı kaydeder: referans o adayın sesi; seed/tarif/cümle o adayın gerçekten üretildiği değerler."""
    if picked is None:
        raise gr.Error(t("Önce bir aday seçin."))
    aday = _secilen_aday(picked, cands)
    if not aday or not aday.get("yol") or not Path(aday["yol"]).is_file():
        raise gr.Error(t("Seçilen aday bulunamadı; adayları yeniden üretin."))
    try:
        voice = vlib.save_voice(
            ad=name, ref_wav=aday["yol"], ref_text=aday["text"], kaynak=DESIGN_KAYNAK, aciklama=aciklama,
            kategori=(kategori or "").strip() or "Genel", tarif=aday["tarif"], seed=int(aday["seed"]),
            secimler=aday.get("secimler"),
        )
    except (vlib.VoiceError, PermissionError) as exc:
        raise _voice_error(exc)
    return _voice_list(), voice["id"], gr.Tabs(selected="lib"), t("Kaydedildi: **{ad}**.", ad=escape(voice["ad"]))


# --- Ses Klonlama › Referans ses (1.4.5) --------------------------------------
# Referans kaydı (dosya ya da mikrofon) 1. adımdaki tek kartta: kaynak seçimi, kayıt, dinleme, kaydın
# metni ve Ses Kütüphanesi'ne ekleme (Taslak B). Ses Oluştur'daki Dosya yükle sekmesi kalktı; onun
# yaptığı her şey burada: çözme, mono 16-bit, sessizlik kırpma, seviye uyarıları (audio_prep), yerel
# Whisper, izin kutucuğu, 8–20 sn kuralı, 20 sn üstünde 8–20 sn'lik bölüm seçme.
#
# Kayıt ve cihaz seçimi pencerede/tarayıcıda (_REF_JS): kayıt WAV'a çevrilip gizli referans bileşenine
# (c_reference, gr.Audio) dosya olarak yüklenir; seçilen dosya da aynı yoldan gider. Klonlama, kuyruk ve
# Otomatik yazıya dök 1.4.4'teki gibi bu bileşenin değerini kullanır (aynı Gradio ön işlemesi, aynı
# 1–30 sn denetimi). Kütüphaneye eklenen her zaman referans kayıt ve metnidir, klonun çıktısı değil
# (klondan klon kaliteyi düşürür). Ekleme bilgileri (ad, kategori, açıklama, izin; uzun kayıtta bölüm ve
# metni) açılır pencerede istenir. Hazırlık kopyaları SesVer'in geçici klasöründedir (gecici.py).
REF_MIK_DOSYA = "sesver-mikrofon-kaydi"  # _REF_JS'in mikrofon kaydına verdiği dosya adı (uzantısız)
REF_DALGA = 96  # karttaki dalga biçiminin çubuk sayısı
REF_KLON_EN_AZ, REF_KLON_EN_FAZLA = 1.0, 30.0  # generate_audio / kuyruga_ekle_klon_ui ile aynı sınır


def _ref_tepeler(audio, n=REF_DALGA):
    """Ham kaydın n parçalık tepe değerleri (0–1; karekök ölçek, sessiz yerler de görünür)."""
    audio = np.abs(np.asarray(audio, dtype=np.float32))
    if not len(audio):
        return [0.0] * n
    tepe = np.array([float(p.max()) if len(p) else 0.0 for p in np.array_split(audio, n)])
    en = float(tepe.max()) or 1.0
    return [round(float(np.sqrt(v / en)), 3) for v in tepe]


def _ref_dalga_svg(tepeler, cls="sv-ref-svg"):
    """Dalga çubukları (SVG). Çalma ilerlemesi ve bölüm dışı _REF_JS'te çubuk sınıflarıyla boyanır."""
    w, h = 4, 40
    rects = "".join(f'<rect x="{i * w + 0.8:.1f}" y="{(h - max(2.0, h * v)) / 2:.1f}" width="2.4" '
                    f'height="{max(2.0, h * v):.1f}" rx="1.2"/>' for i, v in enumerate(tepeler))
    return (f'<svg class="{cls}" viewBox="0 0 {len(tepeler) * w} {h}" preserveAspectRatio="none" '
            f'aria-hidden="true">{rects}</svg>')


def _ref_sn(sec):
    return t("{sn} sn", sn=f"{sec:.1f}")


def _ref_rozet(text, iyi):
    return (f'<span class="sv-ref-rozet {"iyi" if iyi else "uyari"}">{_svg(_IC_TIK if iyi else _IC_UYARI)}'
            f'{escape(text)}</span>')


def _ref_not_html(text):
    """Kütüphane satırındaki sarı tek satır (ör. 8 sn altı)."""
    return f'<div class="sv-ref-not">{_svg(_IC_UYARI)}<span>{escape(text)}</span></div>' if text else ""


def _ref_kutuphane_bas_html(aktif):
    alt = t("Bu kayıt ve metni Seslerim'e eklenir.") if aktif else t("Ses hazır olunca buradan eklersiniz.")
    baslik = t("Ses Kütüphanesi'ne ekle")
    return (f'<div class="sv-ref-kbas{"" if aktif else " pasif"}"><span class="sv-head-ic">{_svg(_IC_LIB)}</span>'
            f'<div><h4>{escape(baslik)}</h4><p>{escape(alt)}</p></div></div>')


def _ref_kisa_ileti(sec):
    return t("Kütüphane için en az 8 sn gerekir; bu kayıt {sec} sn (sessizlik hariç). Klonlamak için yeterli.",
             sec=f"{sec:.1f}")


def _ref_klon_suresi(path):
    """generate_audio'nun baktığı süre (sf.info); okunamazsa None."""
    try:
        return float(sf.info(path).duration)
    except (OSError, RuntimeError, ValueError):
        return None


def _ref_kart_html(ad, mik, sure, rozetler, uyarilar, tepeler, belirtec, kirp=(0.0, 0.0)):
    """Hazır referans kartı: ad, süre, rozetler, uyarılar, dalga biçimli oynatıcı, yeniden/kaldır.

    data-*: _REF_JS'in çalma, ilerleme ve yeniden kayıt için okuduğu değerler (ham kayıt saniyesi)."""
    yeniden = t("Yeniden kaydet") if mik else t("Başka dosya seç")
    kaldir, dinle = t("Kaldır"), t("Kaydı dinle")
    uyari = "".join(f'<p class="sv-ref-uyari">{_svg(_IC_UYARI)}<span>{escape(u)}</span></p>' for u in uyarilar)
    return (
        f'<div class="sv-ref-hazir" data-belirtec="{belirtec}" data-kaynak="{"mik" if mik else "dosya"}" '
        f'data-sure="{sure:.3f}" data-bas="{kirp[0]:.3f}" data-son="{kirp[1]:.3f}">'
        f'<div class="sv-ref-ust"><span class="sv-ref-ic">{_svg(_IC_MIC if mik else _IC_DOSYA)}</span>'
        f'<div class="sv-ref-ad"><b>{escape(ad)}</b><span>{escape(_ref_sn(sure))}</span></div>'
        f'<button type="button" class="sv-ref-ibtn" data-eylem="yeniden" title="{escape(yeniden)}" '
        f'aria-label="{escape(yeniden)}">{_svg(_IC_YENIDEN)}</button>'
        f'<button type="button" class="sv-ref-ibtn" data-eylem="kaldir" title="{escape(kaldir)}" '
        f'aria-label="{escape(kaldir)}">{_svg(_IC_TRASH)}</button></div>'
        f'<div class="sv-ref-rozetler">{"".join(rozetler)}</div>{uyari}'
        f'<div class="sv-ref-oynatici"><button type="button" class="sv-ref-oynat" data-eylem="oynat" '
        f'aria-label="{escape(dinle)}" aria-pressed="false">{_svg(_IC_PLAY_FILL, "sv-ic sv-ic-play")}'
        f'{_svg(_IC_PAUSE_FILL, "sv-ic sv-ic-pause")}</button>'
        f'<div class="sv-ref-dalga" data-eylem="atla">{_ref_dalga_svg(tepeler)}</div>'
        f'<span class="sv-ref-zaman">0:00 / {int(round(sure)) // 60}:{int(round(sure)) % 60:02d}</span></div></div>'
    )


def _ref_aralik_html(tepeler, sure, bas, son, belirtec):
    """Kütüphane penceresi, 20 sn üstü: dalga üstünde 8–20 sn'lik bölüm penceresi (sürükle / ok tuşları).

    Zamanlar ham kayıt saniyesidir (oynatıcıyla aynı); seçilebilir alan sessizlik kırpılmış bölümdür
    [bas, son]. _REF_JS seçimi gizli metin kutusuna "a-b" olarak yazar; sunucu _ref_bolum'da keser."""
    a, b = bas, bas + min(son - bas, audio_prep.MAX_SECONDS)
    veri = {
        "etiket": t("Kütüphane bölümü {a}–{b} sn"),
        "deger": t("{a}–{b} sn · {uzunluk} sn"),
    }
    attrs = " ".join(f'data-{k}="{escape(v)}"' for k, v in veri.items())
    bas_ad, son_ad, dinle = t("Bölüm başı"), t("Bölüm sonu"), t("Bölümü dinle")
    return (
        f'<div class="sv-ref-aralik-kap" data-belirtec="{belirtec}" data-sure="{sure:.3f}" data-bas="{bas:.3f}" '
        f'data-son="{son:.3f}" data-ilk="{a:.1f}-{b:.1f}" data-en-az="{audio_prep.MIN_SECONDS:g}" '
        f'data-en-fazla="{audio_prep.MAX_SECONDS:g}" {attrs}>'
        f'<div class="sv-ref-aralik"><span class="sv-ref-aralik-etiket"></span>{_ref_dalga_svg(tepeler)}'
        f'<div class="sv-ref-secim-pencere" data-tutamak="pencere">'
        f'<span class="sv-ref-tutamak" data-tutamak="bas" role="slider" tabindex="0" aria-label="{escape(bas_ad)}">'
        f'</span><span class="sv-ref-tutamak" data-tutamak="son" role="slider" tabindex="0" '
        f'aria-label="{escape(son_ad)}"></span></div></div>'
        f'<div class="sv-ref-bolum-bilgi"><span class="sv-fine">{escape(t("Seçilen bölüm"))}</span>'
        f'<b class="sv-ref-bolum-deger"></b><button type="button" class="sv-ref-mini" data-eylem="bolum-dinle">'
        f'{_svg(_IC_PLAY_FILL)}{escape(dinle)}</button></div></div>'
    )


def _ref_bos():
    """Referans yok (ilk açılış, Kaldır): _ref_ciktilar sırasıyla."""
    gizli = gr.update(visible=False)
    return ({}, "", gizli, _ref_kutuphane_bas_html(False), "", gr.update(visible=False, interactive=False),
            gizli, "", "", "", "")


def ref_check_ui(reference):
    """Referans geldi (dosya ya da mikrofon kaydı): kütüphane için hazırla ve kartı çiz.

    Hata penceresi açmaz: kayıt kütüphaneye uygun değilse de klonlama sürer; nedeni kartta ve kütüphane
    satırında yazar. Dönüş (_ref_ciktilar): durum, kart, metin alanı, kütüphane başlığı, sarı satır,
    Kütüphaneye ekle düğmesi, penceredeki bölüm grubu, bölüm seçici, seçilen bölüm, bölümün metni ve notu."""
    if not reference:
        return _ref_bos()
    gecici.dokun(reference)
    belirtec = uuid4().hex[:12]
    mik = Path(reference).stem.startswith(REF_MIK_DOSYA)
    ad = t("Mikrofon kaydı") if mik else Path(reference).name
    klon = _ref_klon_suresi(reference)
    if klon is not None and klon > REF_KLON_EN_FAZLA:
        rozetler = [_ref_rozet(t("Klon için uzun (en fazla 30 sn)"), False)]
    elif klon is None or klon < REF_KLON_EN_AZ:
        rozetler = [_ref_rozet(t("Klon için uygun değil"), False)]
    else:
        rozetler = [_ref_rozet(t("Klona uygun"), True)]
    acik = gr.update(visible=True)
    try:
        info = audio_prep.analyze(reference)
    except audio_prep.PrepError as exc:
        ileti = tr_message(str(exc))
        kart = _ref_kart_html(ad, mik, klon or 0.0, rozetler, [ileti], [0.0] * REF_DALGA, belirtec)
        return ({"belirtec": belirtec}, kart, acik, _ref_kutuphane_bas_html(True), _ref_not_html(ileti),
                gr.update(visible=True, interactive=False), gr.update(visible=False), "", "", "", "")
    sr, dur, lead = info["sr"], info["duration"], info["offset"]
    sure = info["raw_duration"]
    hedef = gecici.hazirlik_klasoru()
    full = str(audio_prep.write_wav(info["audio"], sr, hedef / f"yukleme-{uuid4().hex}-tam.wav"))
    long_ = dur > audio_prep.MAX_SECONDS
    kisa = dur < audio_prep.MIN_SECONDS
    if long_:
        rozetler.append(_ref_rozet(t("Kütüphane için bölüm seçin"), False))
    elif kisa:
        rozetler.append(_ref_rozet(t("Kütüphane için kısa"), False))
    else:
        rozetler.append(_ref_rozet(t("Kütüphaneye uygun"), True))
    uyarilar = [tr_message(w) for w in audio_prep.level_warnings(info["audio"])]
    tepeler = _ref_tepeler(info["raw"])
    kirp = (lead, lead + dur)
    durum = {"full": full, "prepared": None if long_ else full, "long": long_, "lead": lead, "dur": dur,
             "belirtec": belirtec}
    kart = _ref_kart_html(ad, mik, sure, rozetler, uyarilar, tepeler, belirtec, kirp)
    aralik = _ref_aralik_html(tepeler, sure, *kirp, belirtec) if long_ else ""
    ilk = f"{lead:.1f}-{lead + min(dur, audio_prep.MAX_SECONDS):.1f}" if long_ else ""
    return (durum, kart, acik, _ref_kutuphane_bas_html(True), _ref_not_html(_ref_kisa_ileti(dur) if kisa else ""),
            gr.update(visible=True, interactive=not kisa), gr.update(visible=long_), aralik, ilk, "", "")


def ref_clear_ui(text=None):
    """Kaldır: referans, kart ve kaydın metni boşalır (onay penceresi yok: henüz kütüphanede değil).
    Yeniden kaydet / başka dosya: aynı, ama kaydın metni yerinde kalır (``text`` verilir)."""
    return (None, *_ref_bos(), "" if text is None else text)


def _ref_bolum(durum, aralik):
    """Penceredeki bölümü (ham kayıt saniyesi, "a-b") sessizlik kırpılmış kayıttan keser; 8–20 sn denetimi.

    Seçim okunamazsa varsayılan (kırpılmış kaydın ilk 20 sn'si). Dönüş: geçici klasördeki bölüm WAV'ı."""
    full = (durum or {}).get("full")
    if not full or not Path(full).is_file():
        raise gr.Error(t("Önce bir referans ses yükleyin."))
    lead, dur = float(durum.get("lead") or 0.0), float(durum.get("dur") or 0.0)
    try:
        a, b = (float(x) for x in str(aralik or "").split("-", 1))
        if not (np.isfinite(a) and np.isfinite(b)):
            raise ValueError
    except ValueError:
        a, b = lead, lead + min(dur, audio_prep.MAX_SECONDS)
    a, b = min(max(a - lead, 0.0), dur), min(max(b - lead, 0.0), dur)
    gecici.dokun(full)
    audio, sr = sf.read(full, dtype="float32")
    try:
        clip = audio_prep.cut(audio, sr, round(a, 2), round(b, 2))
    except audio_prep.PrepError as exc:
        raise gr.Error(tr_message(str(exc)))
    return str(audio_prep.write_wav(clip, sr, gecici.hazirlik_klasoru() / f"yukleme-{uuid4().hex}.wav"))


def upload_transcribe_ui(prepared):
    """Bölümün metni (yerel Whisper + konuşma oranı notu)."""
    if not prepared:
        raise gr.Error(t("Önce bir referans ses yükleyin."))
    gecici.dokun(prepared)
    try:
        text, ratio = transcribe_with_info(prepared)
    except Exception:
        import traceback
        traceback.print_exc()
        raise gr.Error(t("Otomatik yazıya dökme başarısız; metni elle yazabilirsiniz."))
    note = t("Konuşma oranı ≈ %{pct}.", pct=f"{ratio * 100:.0f}")
    if ratio < 0.6:
        note += " " + t("⚠️ Kaydın büyük kısmında konuşma algılanmadı; müzik veya sessizlik olabilir.")
    if not text:
        note += " " + t("Ses anlaşılamadı; metni elle yazın.")
    return text, note + " " + t("Metni kayıtla birebir aynı olacak şekilde düzeltin.")


def ref_bolum_yazi_ui(durum, aralik):
    """Penceredeki Otomatik yazıya dök: seçilen bölümün metni (1.4.4'teki gibi bölüm için çalışır)."""
    return upload_transcribe_ui(_ref_bolum(durum, aralik))


def ref_lib_open_ui(durum):
    """Kütüphaneye ekle: pencere açılır (form görünür). Girdiler Vazgeç/Esc ile kaybolmaz."""
    durum = durum or {}
    if not durum.get("full"):
        raise gr.Error(t("Önce bir referans ses yükleyin."))
    if float(durum.get("dur") or 0.0) < audio_prep.MIN_SECONDS - 0.05:
        raise gr.Error(_ref_kisa_ileti(float(durum["dur"])))
    return gr.update(visible=True), gr.update(visible=True), gr.update(visible=False)


def _kutuphaneye_ekle(prepared, text, name, aciklama, kategori):
    """Seslerim'e ekler (eski Dosya yükle'nin kaydetme kuralları: 8–20 sn, ad, kategori). Dönüş: ses."""
    if not prepared or not Path(prepared).is_file():
        raise gr.Error(t("Önce bir referans ses yükleyin."))
    dur = sf.info(prepared).duration
    if not audio_prep.MIN_SECONDS - 0.05 <= dur <= audio_prep.MAX_SECONDS + 0.05:
        raise gr.Error(t("Kayıt {sec} sn; 8–20 sn arası olmalı.", sec=f"{dur:.1f}"))
    try:
        return vlib.save_voice(ad=name, ref_wav=prepared, ref_text=text, kaynak="yüklendi",
                               aciklama=aciklama, kategori=(kategori or "").strip() or "Genel")
    except (vlib.VoiceError, PermissionError) as exc:
        raise _voice_error(exc)


def ref_lib_save_ui(durum, aralik, prompt_text, range_text, name, aciklama, kategori, consent):
    """Penceredeki Kütüphaneye ekle: referansı (20 sn üstündeyse seçilen bölümü) Seslerim'e ekler.

    Metin: kayıt 8–20 sn ise karttaki "Kayıtta ne söyleniyor?", bölüm seçildiyse o bölümün metni.
    Başarıda pencere "Kütüphaneye eklendi" hâline geçer (Bu sesle seslendir), ses Ses Kütüphanesi'nde
    seçili olur, form bir sonraki ekleme için boşalır. Hatada pencere ve girdiler yerinde kalır.
    Dönüş: ses listesi, seçili ses, form, eklendi bölümü, eklendi metni, ad, açıklama, izin, eklenen ses."""
    durum = durum or {}
    if not consent:
        raise gr.Error(t("Kütüphaneye eklemek için izin kutucuğunu işaretleyin."))
    if not durum.get("full"):
        raise gr.Error(t("Önce bir referans ses yükleyin."))
    if float(durum.get("dur") or 0.0) < audio_prep.MIN_SECONDS - 0.05:
        raise gr.Error(_ref_kisa_ileti(float(durum["dur"])))
    long_ = bool(durum.get("long"))
    text = range_text if long_ else prompt_text
    if not (text or "").strip():
        if long_:
            raise gr.Error(t("Kütüphaneye eklemek için seçilen bölümün metni gerekli: yazın ya da Otomatik yazıya "
                             "dök'e basın."))
        raise gr.Error(t("Kütüphaneye eklemek için kaydın metni gerekli: kartta “Kayıtta ne söyleniyor?” alanına "
                         "yazın ya da Otomatik yazıya dök'e basın."))
    prepared = _ref_bolum(durum, aralik) if long_ else durum.get("prepared")
    gecici.dokun(prepared)
    voice = _kutuphaneye_ekle(prepared, text, name, aciklama, kategori)
    if long_:
        gecici.sil(prepared)  # bölüm kopyası voices/ altına kopyalandı
    eklendi = (f'<div class="sv-ref-eklendi"><span class="sv-ref-eklendi-ic">{_svg(_IC_TIK)}</span>'
               f'<h3>{escape(t("Kütüphaneye eklendi"))}</h3><p>'
               + t("<b>{ad}</b> Seslerim'e eklendi. Ses Kütüphanesi'nde bu sesle istediğiniz metni "
                   "seslendirebilirsiniz.", ad=escape(voice["ad"])) + "</p></div>")
    return (_voice_list(), voice["id"], gr.update(visible=False), gr.update(visible=True), eklendi, "", "", False,
            voice["id"])


# --- Görünüm --------------------------------------------------------------
# Referanslar: "Voice Aura" (noktalı/halftone doku, yüzen beyaz kartlar, küçük
# rozetler, ince tipografi) ve Dribbble "Futuristic AI Voice Generator"
# (krem zemin, kalın başlık + tek mercan vurgu, girişi saran gradient çerçeve,
# siyah hap buton). Yazı tipleri sistemden gelir: arayüz dış sunucudan
# font/görsel çekmez, her şey yerelde kalır.

_SAMPLE_TEXT = "Merhaba! Bu ses, bilgisayarımda yerel olarak çalışan bir yapay zekâ ile üretildi."


def _svg(paths, cls="sv-ic"):
    return (
        f'<svg class="{cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
        f'aria-hidden="true">{paths}</svg>'
    )


_IC_WAVE = '<path d="M3 10v4M7 7v10M11 4v16M15 8v8M19 10.5v3"/>'
_IC_LOCK = '<rect x="5" y="11" width="14" height="10" rx="2.5"/><path d="M8 11V7.5a4 4 0 0 1 8 0V11"/>'
_IC_TEXT = '<path d="M4 6.5V5h16v1.5M12 5v14M9 19h6"/>'
_IC_MIC = '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/>'
_IC_PEN = '<path d="M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16z"/><path d="m13.5 6.5 4 4"/>'
_IC_PLAY = '<circle cx="12" cy="12" r="9"/><path d="m10 8.5 5 3.5-5 3.5z"/>'
_IC_CPU = ('<rect x="5" y="5" width="14" height="14" rx="2.5"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/>'
           '<path d="M9.5 2v3M14.5 2v3M9.5 19v3M14.5 19v3M2 9.5h3M2 14.5h3M19 9.5h3M19 14.5h3"/>')
_IC_CLOUD = '<path d="M7 18a4.5 4.5 0 0 1-.5-9A6 6 0 0 1 18 8.5a4.5 4.5 0 0 1-1 9.5"/><path d="M12 11v9M9 17l3 3 3-3"/>'
_IC_CLOCK = '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>'
_IC_SHIELD = '<path d="M12 3 4.5 6v5.5c0 4.8 3.2 8.2 7.5 9.5 4.3-1.3 7.5-4.7 7.5-9.5V6z"/><path d="m9 12 2.2 2.2L15.5 10"/>'
_IC_LIB = '<rect x="4" y="4" width="6.5" height="6.5" rx="1.6"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.6"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.6"/><path d="M16.75 14v5.5M14 16.75h5.5"/>'
_IC_SPARK = '<path d="M12 3.5 13.8 9 19.5 10.8 13.8 12.6 12 18.5 10.2 12.6 4.5 10.8 10.2 9z"/><path d="M19 17v4M17 19h4"/>'
_IC_FX = '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>'
_IC_BOLT = '<path d="M13 2.5 5 13.5h6l-1 8 8-11h-6z"/>'


def _html(value, **kwargs):
    return gr.HTML(value, apply_default_css=False, **kwargs)


def _head(icon, title, text, step=None):
    badge = f'<span class="sv-step">{step}</span>' if step else f'<span class="sv-head-ic">{_svg(icon)}</span>'
    return _html(
        f'<div class="sv-head">{badge}<div><h3>{title}</h3><p>{text}</p></div></div>'
    )


_IC_TIK = '<path d="m5 12.5 4.5 4.5L19 7.5"/>'
_IC_UYARI = '<path d="M12 3.5 2.8 19.5h18.4z"/><path d="M12 10v4.5M12 17.2v.3"/>'
_IC_YENIDEN = '<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4v4.5h4.5"/>'
_IC_DOSYA = ('<path d="M14 3.5H7a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-10z"/><path d="M14 3.5v5h5"/>'
             '<path d="M9.5 16v-3M12 17v-5M14.5 16v-3"/>')
_IC_ASAGI = '<path d="m6 9 6 6 6-6"/>'
_IC_YUKLE = '<path d="M12 16V4m-5 5 5-5 5 5M5 20h14"/>'
_IC_PAUSE_FILL = ('<rect x="6.5" y="5" width="4" height="14" rx="1" fill="currentColor" stroke="none"/>'
                  '<rect x="13.5" y="5" width="4" height="14" rx="1" fill="currentColor" stroke="none"/>')

# Kayıt sürerken süre iletisi: (üst sınır sn, ileti anahtarı, ton). Ses Klonlama referansı 1–30 sn kabul
# (generate_audio), 3–15 sn önerilir. Cetvel 0–36 sn; turuncu bant önerilen 3–15 sn; 8 = kütüphane alt sınırı.
_REF_KURAL = [[1, "cshort", "short"], [3, "cbrief", "short"], [15.05, "ok", "ok"], [30.05, "clong", "long"],
              [1e9, "cover", "over"]]
_REF_CETVEL = 36
_REF_IMLER = (0, 3, 8, 15, 20, 30)
REF_KAYIT_EN_FAZLA = 60  # sn: unutulan kayıt büyümesin diye kayıt burada kendiliğinden durur


def _ref_kaydedici_html():
    """Referans kartının kaydedici bölümü (_REF_JS sürer): boş (Dosya seç / Mikrofonla kaydet), mikrofon
    seçimi, kayıt sürüyor ve hazırlanıyor hâlleri. Hazır kartı sunucu çizer (_ref_kart_html).

    Metinler bu sayfanın dilinde data-* özniteliklerinde durur; _REF_JS iletileri bunlardan yazar ({sn},
    {n} yer tutucu). İzin iletisi SesVer penceresinde (window.pywebview) Mac/Windows ayar yolunu, tarayıcıda
    adres çubuğunu söyler. Dalga, cetvel ve süre her dilde soldan sağa çizilir (medya zaman ekseni)."""
    data = {
        "wait": t("Mikrofon izni bekleniyor. Açılan pencerede izin verin."),
        "denied-mac": t("Mikrofon izni verilmedi. Sistem Ayarları > Gizlilik ve Güvenlik > Mikrofon'da SesVer'i "
                        "açın, SesVer'i yeniden başlatıp tekrar deneyin ya da dosya yükleyin."),
        "denied-win": t("Mikrofon izni verilmedi. Ayarlar > Gizlilik ve güvenlik > Mikrofon'da masaüstü "
                        "uygulamalarına izin verin, SesVer'i yeniden açıp tekrar deneyin ya da dosya yükleyin."),
        "denied-browser": t("Mikrofon izni verilmedi. Adres çubuğundaki simgeden ve sistem ayarlarından "
                            "tarayıcınıza izin verip tekrar deneyin ya da dosya yükleyin."),
        "nodevice": t("Mikrofon bulunamadı. Bir mikrofon bağlayıp tekrar deneyin ya da dosya yükleyin."),
        "busy": t("Mikrofon açılamadı; başka bir uygulama kullanıyor olabilir. Onu kapatıp tekrar deneyin "
                  "ya da dosya yükleyin."),
        "unsupported": t("Bu pencerede mikrofon kaydı kullanılamıyor. Dosya yükleyerek devam edin."),
        "error": t("Mikrofon açılamadı. Tekrar deneyin ya da dosya yükleyin."),
        "ok": t("{sn} sn · süre uygun"),
        "cshort": t("{sn} sn · en az 1 sn gerekir"),
        "cbrief": t("{sn} sn · kabul edilir; 3–15 sn önerilir"),
        "clong": t("{sn} sn · kabul edilir; 3–15 sn daha iyi sonuç verir"),
        "cover": t("{sn} sn · 30 sn'yi geçti; silip daha kısa kaydedin"),
        "varsayilan": t("Varsayılan mikrofon"),
        "numarali": t("Mikrofon {n}"),
        "tur": t("Yalnız WAV, MP3 ve M4A dosyaları kabul edilir."),
        "yuklenemedi": t("Kayıt yüklenemedi. Tekrar deneyin ya da başka bir dosya seçin."),
        "dinle": t("Kaydı dinle"),
        "duraklat": t("Duraklat"),
        "steps": json.dumps(_REF_KURAL),
        "en-fazla": str(REF_KAYIT_EN_FAZLA),
        "cetvel": str(_REF_CETVEL),
    }
    attrs = " ".join(f'data-{k}="{escape(v)}"' for k, v in data.items())
    seviye = "".join(f'<i style="height:{5 + i * 0.95:.1f}px"></i>' for i in range(14))
    canli = _ref_dalga_svg([0.0] * 100, "sv-ref-svg sv-ref-canli-svg")
    p = lambda x: f"{x / _REF_CETVEL * 100:.2f}%"  # noqa: E731
    imler = "".join(f'<span class="sv-ref-im" style="left:{p(x)}">{x}</span>' for x in _REF_IMLER)
    cetvel = (f'<div class="sv-ref-cetvel" aria-hidden="true"><div class="sv-ref-hat"></div>'
              f'<div class="sv-ref-bant" style="left:{p(3)};width:{p(12)}"></div><div class="sv-ref-dolu"></div>'
              f'<div class="sv-ref-imlec"></div>{imler}</div>')
    baslat, durdur, mikrofon = t("Kaydı başlat"), t("Durdur"), t("Mikrofon")
    return (
        f'<div class="sv-ref-kayitci" {attrs}>'
        '<input type="file" class="sv-ref-dosya-girdi" tabindex="-1" aria-hidden="true" hidden '
        'accept=".wav,.mp3,.m4a,audio/wav,audio/x-wav,audio/mpeg,audio/mp4,audio/x-m4a">'
        '<div class="sv-ref-bos"><div class="sv-ref-secim">'
        f'<button type="button" class="sv-ref-karo" data-eylem="dosya"><span class="sv-ref-karo-ic">{_svg(_IC_YUKLE)}'
        f'</span><b>{escape(t("Dosya seç"))}</b><span>{escape(t("ya da buraya sürükleyin"))}</span>'
        '<small>WAV · MP3 · M4A</small></button>'
        f'<button type="button" class="sv-ref-karo vurgu" data-eylem="mikrofon"><span class="sv-ref-karo-ic">'
        f'{_svg(_IC_MIC)}</span><b>{escape(t("Mikrofonla kaydet"))}</b>'
        f'<span>{escape(t("Konuşun, durdurun, dinleyin"))}</span><small>{escape(t("1–30 sn"))}</small></button>'
        f'</div><p class="sv-ref-ince sv-ref-orta">{escape(t("Kayıt ve dosya yalnız bu bilgisayarda kalır."))}</p></div>'
        '<div class="sv-ref-mik">'
        f'<div class="sv-ref-kaynak"><span>{escape(t("Kaynak"))}</span>'
        f'<button type="button" class="sv-ref-hap" data-eylem="dosya">{_svg(_IC_YUKLE)}{escape(t("Dosya"))}</button>'
        f'<span class="sv-ref-hap secili">{_svg(_IC_MIC)}{escape(mikrofon)}</span></div>'
        f'<div class="sv-ref-cihaz-alan"><span class="sv-ref-etiket" id="sv-ref-cihaz-etiket">{escape(mikrofon)}</span>'
        '<div class="sv-ref-secici"><button type="button" class="sv-ref-secici-kutu" data-eylem="menu" '
        'aria-haspopup="listbox" aria-expanded="false" aria-labelledby="sv-ref-cihaz-etiket sv-ref-cihaz-ad">'
        f'{_svg(_IC_MIC)}<span class="sv-ref-ad" id="sv-ref-cihaz-ad">{escape(data["varsayilan"])}</span>'
        f'{_svg(_IC_ASAGI)}</button><ul class="sv-ref-menu" role="listbox" aria-labelledby="sv-ref-cihaz-etiket" '
        'hidden></ul></div></div>'
        f'<div class="sv-ref-kayit-ust"><span class="sv-ref-rozet kayit">{escape(t("Kaydediliyor"))}</span>'
        f'<span class="sv-ref-cihaz">{_svg(_IC_MIC)}<span class="sv-ref-ad"></span></span></div>'
        '<div class="sv-ref-sayac">0:00</div>'
        f'<div class="sv-ref-canli">{canli}</div>'
        f'<div class="sv-ref-dugmeler"><span class="sv-ref-seviye" aria-hidden="true">{seviye}</span>'
        f'<button type="button" class="sv-ref-vazgec" data-eylem="vazgec">{escape(t("Vazgeç"))}</button>'
        f'<button type="button" class="sv-ref-yuvarlak bas" data-eylem="baslat" aria-label="{escape(baslat)}"><i></i>'
        f'</button><span class="sv-ref-yuvarlak-yazi bas" aria-hidden="true">{escape(baslat)}</span>'
        f'<button type="button" class="sv-ref-yuvarlak dur" data-eylem="durdur" aria-label="{escape(durdur)}"><i></i>'
        f'</button><span class="sv-ref-yuvarlak-yazi dur" aria-hidden="true">{escape(durdur)}</span></div>'
        f'{cetvel}'
        f'<p class="sv-ref-ince sv-ref-orta sv-ref-bant-yazi">{escape(t("Turuncu bant en iyi süre: 3–15 sn."))}</p>'
        '<p class="sv-ref-ince sv-ref-orta sv-ref-sure-yazi" aria-live="polite"></p></div>'
        f'<div class="sv-ref-yukleniyor" role="status"><span class="sv-ref-donen"></span>'
        f'{escape(t("Kayıt hazırlanıyor…"))}</div>'
        '<p class="sv-ref-ileti" role="status" aria-live="polite" hidden></p></div>'
    )


# --- Şemsiye marka imzası (HamaratLabs) -------------------------------
# İmza yalnız burada tanımlıdır; kalıcı marka (_brand), açılış ekranı (_splash) ve alt bilgi
# (_footer) buradan okur.
# Logo seçilince yalnız BRAND_SIGNATURE_HTML içindeki <b class="sv-sig-mark"> öğesini
# satır içi SVG ile değiştirin, ör.:
#   <svg class="sv-sig-mark" role="img" aria-label="HamaratLabs" viewBox="…">…</svg>
# ("by" metni ve dış <span class="sv-sig"> kalabilir; .sv-sig-mark CSS'i yüksekliği
# metin boyuna (1em) göre ayarlanacak şekilde güncellenmeli.)
BRAND_NAME = "HamaratLabs"
BRAND_SIGNATURE_HTML = (
    f'<span class="sv-sig" title="{BRAND_NAME}">'
    f'by <b class="sv-sig-mark">{BRAND_NAME}</b></span>'
)
BRAND_FOOTER_TEXT = f"{BRAND_NAME} tarafından geliştirildi"  # Türkçe hâli; çevirisi _footer() içinde
# 1.4.4: sol üstteki marka bu SABİT adrese gider. Bağlantı sıradan bir <a target="_blank">: tarayıcıda yeni
# sekme; SesVer penceresinde pywebview bunu kullanıcının varsayılan tarayıcısında açar (desktop.py,
# OPEN_EXTERNAL_LINKS_IN_BROWSER). Sayfaya URL açtıran bir köprü (js_api) eklenmedi.
BRAND_URL = "https://hamaratlabs.com"


def _brand():
    """Kalıcı marka: sol üstte küçük logo + SesVer + "by HamaratLabs" (dil çubuğunun solunda).
    Tıklanınca hamaratlabs.com açılır (BRAND_URL)."""
    return (f'<nav class="sv-nav"><a class="sv-brand sv-brand-link" href="{BRAND_URL}" target="_blank" '
            f'rel="noopener noreferrer" title="hamaratlabs.com"><span class="sv-logo">{_svg(_IC_WAVE)}</span>'
            f'<span class="sv-brand-text"><span>SesVer</span>{BRAND_SIGNATURE_HTML}</span></a></nav>')


# --- Açılış ekranı ---------------------------------------------------------
# Büyük karşılama (rozetler, başlık, açıklama) panelde kalıcı yer kaplamaz: uygulama her
# açıldığında bir kez ekranın ortasında belirir, kısa süre kalır ve kaybolur. Tıklama, tuş
# ya da kaydırma hemen geçer. "Bir kez" sunucu sürecine bağlıdır: her açılışta yeni bir
# kimlik üretilir; dil değiştirme (/en, /ar …), sayfa yenileme ve yeni sekme aynı kimliği
# görür ve tekrar oynatmaz. Hareket azaltma tercihinde hareketsiz ve kısa gösterilir.
SPLASH_BOOT_ID = uuid4().hex[:12]
SPLASH_KEY = "sesver-acilis"
SPLASH_HOLD_MS = 2000        # belirme dahil ekranda kalma süresi; ardından ~0,55 sn'de kaybolur
SPLASH_HOLD_STILL_MS = 1200  # hareket azaltma açıkken (animasyonsuz)


def _splash():
    rtl = ' dir="rtl"' if i18n.is_rtl(i18n.get_lang()) else ""
    return f"""
<div class="sv-splash" data-boot="{SPLASH_BOOT_ID}" aria-hidden="true"{rtl}>
  <div class="sv-aura"><i></i><i></i><i></i></div>
  <div class="sv-splash-in">
    <div class="sv-brand sv-brand-lg"><span class="sv-logo">{_svg(_IC_WAVE)}</span>
      <span class="sv-brand-text"><span>SesVer</span>{BRAND_SIGNATURE_HTML}</span></div>
    <div class="sv-badges">
      <span class="sv-badge"><b>TR</b>{t("Türkçe")}</span>
      <span class="sv-badge">{_svg(_IC_LOCK)}{t("Hesap gerekmez")}</span>
      <span class="sv-badge">{_svg(_IC_MIC)}{t("Ses klonlama")}</span>
    </div>
    <h1>{t('Yazdığınız metne<br><span class="sv-accent">ses verin.</span>')}</h1>
    <p>{t("Türkçe metni doğal bir sese çevirin ya da kısa bir kayıtla bir sesi klonlayın. "
          "Kurulum bir kez yapılır, gerisi tek tık.")}</p>
    <div class="sv-nav-tags">
      <span class="sv-tag"><span class="sv-live"></span>{t("Bilgisayarınızda çalışır")}</span>
      <span class="sv-tag">{t("Açık kaynak (MIT) · Ücretsiz")}</span>
    </div>
    <span class="sv-splash-bar"></span>
  </div>
</div>
"""


# gr.HTML js_on_load: bileşen DOM'a bağlanır bağlanmaz (ilk boyamadan önce) çalışır.
# Varsayılan CSS'te açılış ekranı gizlidir; yalnız oynayacaksa "is-on" eklenir, yoksa
# öğe hemen kaldırılır (yenilemede yanıp sönme olmaz). localStorage yoksa sessionStorage.
SPLASH_JS = f"""
const s = element.querySelector('.sv-splash');
if (!s) return;
const key = {SPLASH_KEY!r}, id = s.dataset.boot;
let seen = false;
for (const st of ['localStorage', 'sessionStorage']) {{
  try {{ seen = window[st].getItem(key) === id; window[st].setItem(key, id); break; }} catch (e) {{}}
}}
if (seen) {{ s.remove(); return; }}
const still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const hold = still ? {SPLASH_HOLD_STILL_MS} : {SPLASH_HOLD_MS};
const evs = ['pointerdown', 'keydown', 'wheel', 'touchstart'];
let done = false, timer = 0;
const end = (skip) => {{
  if (done) return;
  done = true;
  clearTimeout(timer);
  evs.forEach((ev) => window.removeEventListener(ev, onSkip, true));
  s.classList.add(skip ? 'is-skip' : 'is-out');
  setTimeout(() => s.remove(), skip || still ? 260 : 600);
}};
const onSkip = () => end(true);
s.style.setProperty('--sv-hold', hold + 'ms');
s.classList.add('is-on');
if (still) s.classList.add('is-still');
evs.forEach((ev) => window.addEventListener(ev, onSkip, {{ capture: true, passive: true }}));
timer = setTimeout(() => end(false), hold);
"""


def _info():
    return f"""
<div class="sv-info">
  <div class="sv-tile"><span class="sv-tile-ic">{_svg(_IC_CPU)}</span>
    <div><b>{t("16 GB+ RAM önerilir")}</b><span>{t("Daha az bellekte yavaşlayabilir veya durabilir.")}</span></div></div>
  <div class="sv-tile"><span class="sv-tile-ic">{_svg(_IC_CLOUD)}</span>
    <div>{_info_model()}</div></div>
  <div class="sv-tile"><span class="sv-tile-ic">{_svg(_IC_CLOCK)}</span>
    <div><b>{t("Biraz sabır")}</b><span>{t("Gerçek zamanlı değildir: 10 saniyelik ses, donanıma göre 1-2 dakika sürebilir.")}</span></div></div>
</div>
"""


def _info_model():
    """Model kutucuğu modelin gerçek durumuna göre (1.4.1): bilgisayardaysa "indirilir" demez.
    Önbellek okunamazsa (None) genel ve her durumda doğru olan eski metin kalır."""
    if _model is not None or _model_diskte():
        return (f'<b>{t("Ses modeli bilgisayarınızda")}</b>'
                f'<span>{t("Yeniden indirilmez; ilk üretimde yalnız belleğe yüklenir.")}</span>')
    return (f'<b>{t("İlk üretimde ~5 GB indirilir")}</b>'
            f'<span>{t("Bir kez internet gerekir; sonra model bilgisayarınızda kalır.")}</span>')


def _footer():
    return f"""
<footer class="sv-foot">
  <span class="sv-brand sv-brand-sm"><span class="sv-logo">{_svg(_IC_WAVE)}</span>SesVer</span>
  <span>{t("VoxCPM2 ile yerel ses üretimi")}</span><i></i>
  <span>{t("Paylaşırken “AI ile üretildi” yazın")}</span><i></i>
  <span class="sv-foot-sig">{t("{brand} tarafından geliştirildi", brand=BRAND_NAME)}</span>
</footer>
"""


def _ethics():
    return f"""
<div class="sv-ethics">
  <div class="sv-head"><span class="sv-head-ic">{_svg(_IC_SHIELD)}</span>
    <div><h3>{t("Sorumlu kullanım")}</h3><p>{t("Klonlama güçlü bir araçtır; lütfen dikkatli kullanın.")}</p></div></div>
  <ul>
    <li>{t("Yalnız <b>kendi sesinizi</b> veya açık izin aldığınız sesleri kullanın.")}</li>
    <li>{t("Paylaşırken <b>“AI ile üretildi”</b> etiketi ekleyin; otomatik filigran yoktur.")}</li>
    <li>{t("Birini taklit ederek yanıltmak ve dolandırıcılık için kullanmayın.")}</li>
  </ul>
</div>
"""


def _result_head():
    return (_IC_PLAY, t("Sonuç"), t("Ses hazır olunca burada dinleyip indirebilirsiniz."))


def _result_note():
    return ('<p class="sv-note">' + t("Üretim birkaç dakika sürebilir. Bu sırada pencereyi açık tutun; "
                                      "sayfa donmuş gibi görünse de çalışıyordur.") + "</p>")


# "Efekt ekle": efekt kartını görünür alana kaydırır ve ilk efekt düğmesine odaklanır (1.4.4: akordeon yok).
_FX_JUMP_JS = """() => {
  const el = document.querySelector('.sv-fx');
  const still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (el) setTimeout(() => {
    el.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'start' });
    const d = el.querySelector('.sv-knob-dial');
    if (d) d.focus({ preventScroll: true });
  }, 80);
  return [];
}"""

# Butonlardaki ikonlar CSS maskesiyle çizilir (metin etiketi değişmeden kalır).
_CSS = """
:root, .gradio-container {
  --sv-ink: #17130F;
  --sv-ink-2: #3B342E;
  --sv-muted: #7A7069;
  --sv-line: rgba(23, 19, 15, 0.09);
  --sv-line-2: rgba(23, 19, 15, 0.16);
  --sv-cream: #F4F1EC;
  --sv-paper: #FFFFFF;
  --sv-soft: #FAF8F5;
  --sv-coral: #F25C3B;
  --sv-grad: linear-gradient(118deg, #C9B8FF 0%, #F2A9CB 36%, #FF9C6E 70%, #FF5A3A 100%);
  --sv-shadow-sm: 0 1px 2px rgba(23, 19, 15, 0.06), 0 1px 1px rgba(23, 19, 15, 0.03);
  --sv-shadow: 0 1px 2px rgba(23, 19, 15, 0.04), 0 18px 40px -22px rgba(23, 19, 15, 0.28);
  --sv-shadow-lg: 0 2px 6px rgba(23, 19, 15, 0.04), 0 40px 80px -36px rgba(170, 60, 30, 0.45);
  --sv-ease: cubic-bezier(.2, .7, .2, 1);
  color-scheme: light;
}

/* --- Sayfa ------------------------------------------------------------ */
html, body, gradio-app { background: var(--sv-cream) !important; }
.gradio-container {
  max-width: 1120px !important;
  margin: 0 auto !important;
  padding: 0 clamp(14px, 3vw, 28px) 28px !important;
  background: transparent !important;
  color: var(--sv-ink);
  -webkit-font-smoothing: antialiased;
}
/* Sayfanın üstüne yayılan çok hafif nokta dokusu. */
.gradio-container::before {
  content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 0;
  background-image: radial-gradient(rgba(23, 19, 15, 0.10) 1px, transparent 1.3px);
  background-size: 14px 14px;
  -webkit-mask-image: radial-gradient(ellipse 75% 50% at 50% 0%, #000 0%, transparent 78%);
          mask-image: radial-gradient(ellipse 75% 50% at 50% 0%, #000 0%, transparent 78%);
}
.gradio-container > * { position: relative; z-index: 1; }
.gradio-container .main, .gradio-container .wrap.main { gap: 0 !important; }
.gradio-container .main.fillable { padding-left: 0 !important; padding-right: 0 !important; }
/* Gradio içeriği 768-1279 px pencerede 768 / 1024 px'e sabitliyordu: 900-1024 px pencerede iki yanda
   ~60-120 px boşluk kalıp sütunlar daralıyordu (1.4.3). İçerik kapsayıcının (en çok 1120 px) tamamını kullanır. */
.gradio-container .main.fillable { max-width: 100% !important; }
/* Not: Gradio @media içindeki seçicilere ".contain" ön eki ekler; kapsayıcı
   düzeyindeki boşluklar bu yüzden medya sorgusu yerine clamp() ile ayarlanır. */
.sv-ic { width: 18px; height: 18px; flex: none; }
.gradio-container .html-container { padding: 0 !important; }

/* --- Açılış ekranı (bkz. _splash / SPLASH_JS) --------------------------
   Varsayılan gizli; JS yalnız oynayacağı açılışta "is-on" ekler. Ekranı örten sabit
   katman: krem zemin, ortada marka + rozetler + başlık + açıklama, altta kalma süresini
   gösteren ince çizgi. Belirme ~0,9 sn (sırayla yükselerek), kalma SPLASH_HOLD_MS,
   kaybolma 0,55 sn (geçince 0,24 sn). Yalnız opacity + transform canlandırılır. */
.sv-splash { display: none; position: fixed; inset: 0; z-index: 1000; place-items: center;
  padding: 32px 20px; overflow: hidden; text-align: center; background: var(--sv-cream);
  color: var(--sv-ink); cursor: default; -webkit-user-select: none; user-select: none; }
.sv-splash.is-on { display: grid; }
/* Taşıyıcı blok akıştan çıkar: sütun aralığı (gap) eklemez, sayfa yukarıdan başlar. */
.block.sv-splash-host { position: absolute !important; width: 0 !important; height: 0 !important;
  margin: 0 !important; padding: 0 !important; border: 0 !important; }
.sv-splash-in { position: relative; z-index: 1; max-width: 760px; display: flex; flex-direction: column;
  align-items: center; }
.sv-aura { position: absolute; left: 50%; top: 50%; width: min(1100px, 100%); height: 520px;
  transform: translate(-50%, -52%); pointer-events: none; z-index: 0; }
.sv-aura i { position: absolute; inset: 0; display: block;
  background-image: radial-gradient(var(--sv-ink) var(--r), transparent calc(var(--r) + 0.6px));
  background-size: 9px 9px; background-position: center; }
.sv-aura i:nth-child(1) { --r: 0.7px; opacity: .22;
  -webkit-mask-image: radial-gradient(ellipse 50% 46% at 50% 55%, #000 25%, transparent 100%);
          mask-image: radial-gradient(ellipse 50% 46% at 50% 55%, #000 25%, transparent 100%); }
.sv-aura i:nth-child(2) { --r: 1.4px; opacity: .16;
  -webkit-mask-image: radial-gradient(ellipse 34% 24% at 50% 58%, #000 10%, transparent 100%);
          mask-image: radial-gradient(ellipse 34% 24% at 50% 58%, #000 10%, transparent 100%); }
.sv-aura i:nth-child(3) { --r: 2.2px; opacity: .10;
  -webkit-mask-image: radial-gradient(ellipse 20% 12% at 50% 60%, #000 0%, transparent 100%);
          mask-image: radial-gradient(ellipse 20% 12% at 50% 60%, #000 0%, transparent 100%); }
/* Nokta katmanları merkezden dışa doğru sırayla büyüyüp belirir (~1,9 sn), sonra durur.
   Bitiş anahtar karesi yok, fill-mode "backwards": bitince sabit stile döner. Katman
   display:none iken animasyon başlamaz; "is-on" ile görünür olunca bir kez oynar. */
@keyframes sv-aura-in { from { opacity: 0; transform: scale(var(--s0)); } }
.sv-aura i { transform-origin: 50% 58%;
  animation: sv-aura-in var(--d) var(--sv-ease) var(--dl) 1 backwards; }
.sv-aura i:nth-child(3) { --s0: .45; --d: 1.3s; --dl: 0s; }
.sv-aura i:nth-child(2) { --s0: .6;  --d: 1.5s; --dl: .12s; }
.sv-aura i:nth-child(1) { --s0: .75; --d: 1.7s; --dl: .24s; }
@media (prefers-reduced-motion: reduce) { .sv-aura i { animation: none !important; } }

@keyframes sv-rise { from { opacity: 0; transform: translateY(16px); } }
@keyframes sv-splash-out { to { opacity: 0; } }
@keyframes sv-lift { to { opacity: 0; transform: translateY(-14px) scale(.985); } }
@keyframes sv-fill { from { transform: scaleX(0); } }
.sv-splash-in > * { animation: sv-rise .75s var(--sv-ease) calc(80ms + var(--n) * 90ms) 1 backwards; }
.sv-splash-in > :nth-child(1) { --n: 0; }
.sv-splash-in > :nth-child(2) { --n: 1; }
.sv-splash-in > :nth-child(3) { --n: 2; }
.sv-splash-in > :nth-child(4) { --n: 3.4; }
.sv-splash-in > :nth-child(5) { --n: 4.4; }
.sv-splash-in > :nth-child(6) { --n: 5.4; }
.sv-splash.is-out { animation: sv-splash-out .55s var(--sv-ease) forwards; pointer-events: none; }
.sv-splash.is-out .sv-splash-in { animation: sv-lift .55s var(--sv-ease) forwards; }
.sv-splash.is-skip { animation: sv-splash-out .24s ease-out forwards; }
.sv-splash.is-skip .sv-splash-in { animation: sv-lift .24s ease-out forwards; }
.sv-splash-bar { position: relative; width: 112px; height: 2px; margin-top: 34px; border-radius: 2px;
  overflow: hidden; background: var(--sv-line); }
.sv-splash-bar::after { content: ""; position: absolute; inset: 0; background: var(--sv-grad);
  transform-origin: left center; animation: sv-fill var(--sv-hold, 2s) linear 1 backwards; }
.sv-splash[dir="rtl"] .sv-splash-bar::after { transform-origin: right center; }
/* Hareket azaltma: animasyon yok; kısa süre durağan görünür, 0,2 sn'de söner. */
.sv-splash.is-still, .sv-splash.is-still *, .sv-splash.is-still *::after { animation: none !important; }
.sv-splash.is-still { transition: opacity .2s linear; }
.sv-splash.is-still.is-out, .sv-splash.is-still.is-skip { opacity: 0; }
.sv-splash.is-still .sv-splash-bar { visibility: hidden; }
@media (prefers-reduced-motion: reduce) {
  .sv-splash, .sv-splash *, .sv-splash *::after { animation: none !important; } }

/* --- Marka (sol üst, kalıcı) ------------------------------------------ */
.sv-nav { display: flex; align-items: center; }
.sv-brand { display: inline-flex; align-items: center; gap: 10px; font-weight: 700;
  font-size: 1.05rem; letter-spacing: 0.02em; color: var(--sv-ink); text-transform: uppercase; }
.sv-logo { display: grid; place-items: center; width: 34px; height: 34px; border-radius: 11px;
  background: var(--sv-paper); border: 1px solid var(--sv-line); box-shadow: var(--sv-shadow-sm); }
.sv-logo .sv-ic { width: 17px; height: 17px; stroke-width: 2.2; }
.sv-brand-lg { gap: 12px; margin-bottom: 30px; font-size: 1.2rem; text-align: start; }
.sv-brand-lg .sv-logo { width: 46px; height: 46px; border-radius: 15px; }
.sv-brand-lg .sv-logo .sv-ic { width: 22px; height: 22px; }
.sv-brand-lg .sv-sig { font-size: .8rem; }
/* Ürün adı + altında küçük "by HamaratLabs" imzası (ürün markasını bastırmaz). 1.4.3: en az 12 px. */
.sv-brand-text { display: inline-flex; flex-direction: column; align-items: flex-start; gap: 1px;
  line-height: 1.1; }
.sv-sig { font-size: .75rem; font-weight: 500; letter-spacing: .01em; text-transform: none;
  color: var(--sv-muted); white-space: nowrap; }
.sv-sig-mark { font-weight: 650; color: var(--sv-ink-2); }
.sv-foot-sig { color: var(--sv-ink-2); }
.sv-nav-tags { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; margin-top: 28px; }
.sv-tag { display: inline-flex; align-items: center; gap: 8px; padding: 7px 13px; border-radius: 999px;
  font-size: .8rem; font-weight: 500; color: var(--sv-ink-2); background: rgba(255,255,255,.75);
  border: 1px solid var(--sv-line); box-shadow: var(--sv-shadow-sm); }
.sv-live { width: 7px; height: 7px; border-radius: 50%; background: #2DBE6C;
  box-shadow: 0 0 0 3px rgba(45, 190, 108, .18); }

.sv-badges { display: inline-flex; flex-wrap: wrap; justify-content: center; gap: 8px; margin-bottom: 22px; }
.sv-badge { display: inline-flex; align-items: center; gap: 7px; padding: 6px 12px 6px 8px;
  border-radius: 999px; background: var(--sv-paper); border: 1px solid var(--sv-line);
  box-shadow: var(--sv-shadow-sm); font-size: .8rem; font-weight: 500; color: var(--sv-ink-2); }
.sv-badge .sv-ic { width: 15px; height: 15px; color: var(--sv-coral); }
.sv-badge b { font-size: .64rem; font-weight: 700; letter-spacing: .04em; color: #fff;
  background: #E30A17; border-radius: 4px; padding: 2px 4px; line-height: 1; }
.sv-splash h1 { margin: 0; font-size: clamp(2.5rem, 5.4vw, 4.1rem); line-height: 1.02;
  font-weight: 700; letter-spacing: -0.032em; word-spacing: 0.04em; color: var(--sv-ink); }
.sv-accent { background: linear-gradient(92deg, #FF7A4D 0%, #F2476A 100%);
  -webkit-background-clip: text; background-clip: text; color: transparent; padding-right: .04em; }
.sv-splash-in p { margin: 20px auto 0; max-width: 540px; font-size: 1.08rem; line-height: 1.6;
  color: var(--sv-muted); }

/* --- Sekmeler: ortalanmış hap anahtar ------------------------------ */
#sv-tabs { background: transparent !important; border: 0 !important; padding: 0 !important; gap: 0 !important; }
#sv-tabs > .tab-wrapper { display: flex; justify-content: center; height: auto !important;
  border: 0 !important; margin: 0 0 26px; padding: 0 !important; }
#sv-tabs > .tab-wrapper::before, #sv-tabs > .tab-wrapper::after { display: none !important; }
#sv-tabs .tab-container[role="tablist"] { display: inline-flex; flex: 0 0 auto !important; width: auto !important;
  gap: 4px; padding: 5px; height: auto !important;
  border-radius: 999px; background: rgba(255,255,255,.8); border: 1px solid var(--sv-line) !important;
  box-shadow: var(--sv-shadow-sm), 0 10px 30px -18px rgba(23,19,15,.35); backdrop-filter: blur(8px); }
#sv-tabs .tab-container[role="tablist"]::after { display: none !important; }
#sv-tabs [role="tab"] { display: inline-flex; align-items: center; gap: 8px; height: auto !important;
  padding: 10px 20px 10px 16px !important; margin: 0 !important; border: 0 !important; border-radius: 999px !important;
  font-size: .95rem !important; font-weight: 600 !important; color: var(--sv-muted) !important;
  background: transparent !important; transition: background .2s var(--sv-ease), color .2s var(--sv-ease); }
#sv-tabs [role="tab"]::after { display: none !important; }
#sv-tabs [role="tab"]::before { content: ""; width: 17px; height: 17px; background: currentColor;
  -webkit-mask: var(--ic) center / contain no-repeat; mask: var(--ic) center / contain no-repeat; }
#sv-tabs [role="tab"]:nth-child(1) { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round'><rect x='4' y='4' width='6.5' height='6.5' rx='1.6'/><rect x='13.5' y='4' width='6.5' height='6.5' rx='1.6'/><rect x='4' y='13.5' width='6.5' height='6.5' rx='1.6'/><path d='M16.75 14v5.5M14 16.75h5.5'/></svg>"); }
#sv-tabs [role="tab"]:nth-child(2) { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M12 3.5 13.8 9 19.5 10.8 13.8 12.6 12 18.5 10.2 12.6 4.5 10.8 10.2 9z'/></svg>"); }
#sv-tabs [role="tab"]:nth-child(3) { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round'><rect x='9' y='3' width='6' height='11' rx='3'/><path d='M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21'/></svg>"); }
#sv-tabs [role="tab"]:nth-child(4) { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M13 2.5 5 13.5h6l-1 8 8-11h-6z'/></svg>"); }
#sv-tabs [role="tab"]:nth-child(5) { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M4 6.5h11M4 12h11M4 17.5h6'/><path d='m15.5 14.5 5 3-5 3z'/></svg>"); }
/* Ayarlar: herkesin tanıdığı dişli çark (1.4.4; eski simge güneşe benziyordu). Sağ üstteki giriş de aynı. */
#sv-tabs [role="tab"]:nth-child(6), .sv-top-ayarlar { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z'/><circle cx='12' cy='12' r='3'/></svg>"); }
/* İç sekmeler (Ses Oluştur): ikonsuz, sola dayalı, daha küçük hap. */
#sv-tabs [role="tab"]:hover { color: var(--sv-ink) !important; background: rgba(23,19,15,.04) !important; }
#sv-tabs [role="tab"].selected { color: #fff !important; background: var(--sv-ink) !important;
  box-shadow: 0 6px 16px -8px rgba(23,19,15,.7); }
#sv-tabs .tabitem { padding: 0 !important; border: 0 !important; background: transparent !important; }

/* --- Izgara ve kartlar --------------------------------------------- */
.sv-grid { gap: 22px !important; align-items: flex-start !important; flex-wrap: wrap !important; }
.sv-side { gap: 18px !important; }

/* Dribbble'daki gibi girişi saran gradient çerçeve, üstünde noktalı doku. */
.sv-frame { position: relative; background: var(--sv-grad) !important; border-radius: 30px !important;
  padding: 0 8px 8px !important; gap: 0 !important; border: 0 !important; box-shadow: var(--sv-shadow-lg); overflow: hidden; }
.sv-frame::before { content: ""; position: absolute; inset: 0; pointer-events: none;
  background-image: radial-gradient(rgba(255,255,255,.55) 1px, transparent 1.4px); background-size: 8px 8px;
  -webkit-mask-image: linear-gradient(180deg, #000 0, transparent 90px);
          mask-image: linear-gradient(180deg, #000 0, transparent 90px); }
.sv-frame-bar { position: relative; display: flex; align-items: center; justify-content: space-between;
  gap: 10px; padding: 12px 8px 12px; flex-wrap: wrap; }
.sv-chips { display: flex; gap: 6px; flex-wrap: wrap; }
.sv-chip { display: inline-flex; align-items: center; gap: 7px; padding: 7px 13px; border-radius: 999px;
  background: rgba(255,255,255,.88); box-shadow: 0 1px 2px rgba(80,20,10,.10); font-size: .8rem;
  font-weight: 600; color: var(--sv-ink-2); }
.sv-chip .sv-ic { width: 15px; height: 15px; }
.sv-chip-dark { background: rgba(23,19,15,.82); color: #fff; }

.sv-panel { position: relative; z-index: 1; background: var(--sv-paper) !important; border-radius: 23px !important;
  padding: 26px 26px 22px !important; gap: 20px !important; border: 0 !important;
  box-shadow: 0 1px 2px rgba(80,20,10,.08), 0 0 0 1px rgba(255,255,255,.6) inset; }
.sv-card { background: var(--sv-paper) !important; border: 1px solid var(--sv-line) !important;
  border-radius: 24px !important; padding: 24px !important; gap: 16px !important; box-shadow: var(--sv-shadow); }

/* Kart içindeki Gradio blokları: kendi kutularını kaldır, düzeni kart versin. */
.sv-panel .block, .sv-card .block, .sv-panel .form, .sv-card .form {
  background: transparent !important; border: 0 !important; box-shadow: none !important;
  padding: 0 !important; border-radius: 0 !important; }
.sv-panel .form, .sv-card .form { gap: 20px !important; }
.sv-panel .row, .sv-card .row { gap: 12px !important; }

.sv-head { display: flex; align-items: flex-start; gap: 13px; }
.sv-head h3 { margin: 1px 0 3px; font-size: 1.08rem; font-weight: 650; letter-spacing: -0.015em; color: var(--sv-ink); }
.sv-head p { margin: 0; font-size: .9rem; line-height: 1.5; color: var(--sv-muted); }
.sv-head-ic, .sv-step { flex: none; display: grid; place-items: center; width: 36px; height: 36px;
  border-radius: 12px; background: var(--sv-soft); border: 1px solid var(--sv-line); color: var(--sv-ink); }
.sv-step { font-size: .85rem; font-weight: 700; background: var(--sv-ink); color: #fff; border: 0; border-radius: 50%;
  width: 30px; height: 30px; margin-top: 1px; }
.sv-divider { height: 1px; background: var(--sv-line); margin: 2px 0; }

/* Etiketler */
.sv-panel [data-testid="block-info"], .sv-card [data-testid="block-info"] {
  display: inline-block; margin-bottom: 9px !important; font-size: .8rem !important; font-weight: 600 !important;
  color: var(--sv-ink-2) !important; letter-spacing: .01em; }

/* Metin kutuları */
.sv-panel textarea {
  background: var(--sv-soft) !important; border: 1px solid var(--sv-line) !important; border-radius: 16px !important;
  padding: 15px 17px !important; font-size: 1.03rem !important; line-height: 1.6 !important; color: var(--sv-ink) !important;
  box-shadow: inset 0 1px 2px rgba(23,19,15,.03) !important;
  transition: border-color .18s var(--sv-ease), box-shadow .18s var(--sv-ease), background .18s var(--sv-ease); }
.sv-panel textarea::placeholder { color: #A89E96 !important; }
.sv-panel textarea:hover { border-color: var(--sv-line-2) !important; }
.sv-panel textarea:focus { outline: none !important; background: #fff !important;
  border-color: rgba(242,92,59,.55) !important; box-shadow: 0 0 0 4px rgba(242,92,59,.12) !important; }
.sv-panel .input-container { background: transparent !important; }
.sv-panel label.container { background: transparent !important; box-shadow: none !important; border: 0 !important; }

/* Duygu seçici: Voice Aura'daki küçük hap etiketler, her tona ait renk noktasıyla. */
.sv-emotion .wrap { display: flex !important; flex-wrap: wrap; gap: 8px !important; }
.sv-emotion .wrap label {
  position: relative; display: inline-flex !important; align-items: center; gap: 8px; margin: 0 !important;
  padding: 8px 15px 8px 12px !important; border-radius: 999px !important; cursor: pointer;
  background: #fff !important; border: 1px solid var(--sv-line-2) !important; box-shadow: var(--sv-shadow-sm) !important;
  font-size: .9rem !important; font-weight: 550; color: var(--sv-ink-2) !important;
  transition: transform .15s var(--sv-ease), box-shadow .2s var(--sv-ease), background .2s, border-color .2s, color .2s; }
.sv-emotion .wrap label input { position: absolute !important; opacity: 0 !important; width: 1px !important;
  height: 1px !important; margin: 0 !important; pointer-events: none; }
.sv-emotion .wrap label span { margin: 0 !important; }
.sv-emotion .wrap label::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--dot, #B9B0A8);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--dot, #B9B0A8) 20%, transparent); }
.sv-emotion .wrap label:hover { transform: translateY(-1px); border-color: rgba(23,19,15,.3) !important;
  box-shadow: 0 6px 14px -8px rgba(23,19,15,.35) !important; }
.sv-emotion .wrap label:has(input:focus-visible) { outline: 2px solid var(--sv-coral); outline-offset: 2px; }
.sv-emotion .wrap label.selected { background: var(--sv-ink) !important; border-color: var(--sv-ink) !important;
  color: #fff !important; box-shadow: 0 8px 18px -10px rgba(23,19,15,.8) !important; }
/* Renk noktaları sıraya göre (etiket metni arayüz diline göre değiştiği için):
   Nötr, Sakin, Enerjik, Neşeli, Ciddi, Heyecanlı, Üzgün. */
.sv-emotion:not(.sv-plain) .wrap label:nth-child(2) { --dot: #4FA3E8; }
.sv-emotion:not(.sv-plain) .wrap label:nth-child(3) { --dot: #FF8A3D; }
.sv-emotion:not(.sv-plain) .wrap label:nth-child(4) { --dot: #F5C23A; }
.sv-emotion:not(.sv-plain) .wrap label:nth-child(5) { --dot: #6E7781; }
.sv-emotion:not(.sv-plain) .wrap label:nth-child(6) { --dot: #F2476A; }
.sv-emotion:not(.sv-plain) .wrap label:nth-child(7) { --dot: #7C6CF0; }

/* --- Arayüz dili seçici (sağ üst) ---------------------------------- */
/* Gradio'nun çok sayfalı gezinme çubuğu ("Home") gizlenir; diller arası geçiş seçiciyle yapılır. */
.nav-holder { display: none !important; }
.sv-langbar { flex-direction: row-reverse !important; justify-content: flex-start !important;
  align-items: center !important; gap: 8px 14px !important; padding-top: 12px; margin-bottom: 22px;
  position: relative; z-index: 3; flex-wrap: wrap !important; }
.sv-langbar > * { flex: 0 1 auto !important; min-width: 0 !important; }
.sv-langbar > .form { flex: 0 0 200px !important; width: 200px !important; background: transparent !important;
  border: 0 !important; box-shadow: none !important; }
.sv-langbar .block { background: transparent !important; border: 0 !important; box-shadow: none !important;
  padding: 0 !important; }
.sv-langbar .sv-lang { width: 100% !important; }
.sv-langbar .sv-lang .container > .wrap { border-radius: 999px !important; background: rgba(255,255,255,.85) !important;
  border: 1px solid var(--sv-line) !important; box-shadow: var(--sv-shadow-sm) !important; }
.sv-langbar .sv-lang input { font-size: .85rem !important; cursor: pointer; }
/* Kalıcı marka: satırın en solunda, doğal genişliğinde; boşluk girişler ile marka arasında kalır. */
.sv-langbar > .block.sv-brandbar { flex: 0 0 auto !important; width: auto !important; margin-right: auto;
  align-self: center; }

/* --- Sağdan sola diller (Arapça) ----------------------------------
   Pragmatik orta yol: metin RTL okunur ve sağa hizalanır, sayfa düzeni (ızgara,
   kartların yeri, sekmeler) LTR kalır. Kullanıcının yazdığı metin kutuları
   içeriğin kendi yönünü izler (Türkçe/İngilizce metin yine soldan sağa). */
body.sv-rtl .sv-head > div, body.sv-rtl .sv-tile > div, body.sv-rtl .sv-ethics ul,
body.sv-rtl .sv-hint, body.sv-rtl .sv-note, body.sv-rtl .sv-fine, body.sv-rtl .prose, body.sv-rtl .sv-vmeta,
body.sv-rtl .sv-empty, body.sv-rtl .sv-group-title, body.sv-rtl [data-testid="block-info"],
body.sv-rtl .sv-foot span { direction: rtl; }
body.sv-rtl .sv-head > div, body.sv-rtl .sv-tile > div, body.sv-rtl .sv-hint, body.sv-rtl .sv-fine,
body.sv-rtl .prose, body.sv-rtl .sv-vmeta, body.sv-rtl .sv-empty { text-align: right; }
body.sv-rtl .sv-ethics li { padding-left: 0; padding-right: 22px; }
body.sv-rtl .sv-ethics li::before { left: auto; right: 4px; }
body.sv-rtl textarea, body.sv-rtl input[type="text"] { unicode-bidi: plaintext; text-align: start; }

/* Önizleme: modele gidecek metin */
#preview-box { padding: 11px 14px !important; border-radius: 12px !important; background: var(--sv-soft) !important;
  border: 1px dashed var(--sv-line-2) !important; }
#preview-box p { margin: 0 !important; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: .8rem !important; line-height: 1.55 !important; color: var(--sv-muted) !important;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
#preview-box em { font-style: normal; color: var(--sv-ink-2); }

/* Alt eylem çubuğu. Dar panelde (pencere ~1100 px altı) ipucu iki düğmenin yanında tek kelimelik sütuna
   sıkışıp "Kuyruğa ekle"nin altına giriyordu (1.4.3): ipucu + iki düğmeli çubuk 500 px'ten darsa ipucu
   tam satır olur, düğmeler alt satırda yan yana kalır. Geniş panelde (varsayılan pencere) görünüm değişmez. */
.sv-actionbar { align-items: center !important; justify-content: flex-end; flex-wrap: wrap !important;
  padding-top: 18px; border-top: 1px solid var(--sv-line); gap: 16px !important; row-gap: 12px !important; }
.sv-actionbar > :first-child { flex: 1 1 0% !important; min-width: 0 !important; max-width: 100%; }
.sv-actionbar > :first-child:nth-last-child(3) { flex-basis: calc((500px - 100%) * 999) !important; }
.sv-hint { font-size: .82rem; line-height: 1.45; color: var(--sv-muted); }
.sv-hint b { color: var(--sv-ink-2); font-weight: 600; }

/* --- Butonlar ------------------------------------------------------ */
.sv-btn { border-radius: 999px !important; font-weight: 600 !important; letter-spacing: -0.005em;
  display: inline-flex !important; flex-direction: row !important; flex-wrap: nowrap !important;
  white-space: nowrap; align-items: center; justify-content: center; gap: 9px;
  transition: transform .15s var(--sv-ease), box-shadow .22s var(--sv-ease), background .2s, color .2s, border-color .2s !important; }
.sv-btn::before { content: ""; width: 17px; height: 17px; flex: none; background: currentColor;
  -webkit-mask: var(--ic) center / contain no-repeat; mask: var(--ic) center / contain no-repeat; }
.sv-btn:active { transform: translateY(0) scale(.98) !important; }
.sv-btn:focus-visible { outline: 2px solid var(--sv-coral) !important; outline-offset: 3px; }

.sv-btn-primary { min-height: 52px; padding: 0 28px !important; font-size: 1rem !important; color: #fff !important;
  background: var(--sv-ink) !important; border: 0 !important;
  box-shadow: inset 0 1px 0 rgba(255,255,255,.14), 0 10px 22px -10px rgba(23,19,15,.75) !important;
  --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><path d='M7 4.5v15l12.5-7.5z' fill='black'/></svg>"); }
.sv-btn-primary:hover { background: #000 !important; transform: translateY(-1px);
  box-shadow: inset 0 1px 0 rgba(255,255,255,.14), 0 16px 30px -12px rgba(242,92,59,.75) !important; }
.sv-btn-primary[disabled], .sv-btn-primary.disabled { opacity: .55; transform: none; }

.sv-btn-ghost { width: 100%; min-height: 48px; font-size: .95rem !important; color: var(--sv-ink) !important;
  background: #fff !important; border: 1px solid var(--sv-line-2) !important; box-shadow: var(--sv-shadow-sm) !important;
  --ic: none; }
.sv-btn-ghost::before { display: none; }
.sv-btn-ghost:hover { background: var(--sv-ink) !important; color: #fff !important; border-color: var(--sv-ink) !important;
  transform: translateY(-1px); box-shadow: 0 10px 22px -12px rgba(23,19,15,.7) !important; }

.sv-btn-soft { min-height: 46px; padding: 0 18px !important; font-size: .9rem !important; color: var(--sv-ink) !important;
  background: #FFF3EE !important; border: 1px solid rgba(242,92,59,.28) !important; box-shadow: none !important;
  --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16z'/><path d='m13.5 6.5 4 4'/></svg>"); }
.sv-btn-soft:hover { background: #FFE6DC !important; border-color: rgba(242,92,59,.5) !important; transform: translateY(-1px); }
/* Ayarlar (hızlandırma) düğmelerinin ikonları */
.sv-ic-download { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M12 4v11m-5-5 5 5 5-5M5 20h14'/></svg>"); }
.sv-ic-undo { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M9 14 4 9l5-5'/><path d='M4 9h10.5a5.5 5.5 0 0 1 0 11H11'/></svg>"); }
.sv-ic-refresh { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M20 11a8 8 0 0 0-14.5-4.5L4 8m0-4v4h4M4 13a8 8 0 0 0 14.5 4.5L20 16m0 4v-4h-4'/></svg>"); }

/* --- Sonuç kartı --------------------------------------------------- */
.sv-status { padding: 13px 15px 13px 40px !important; border-radius: 14px !important; position: relative;
  background: var(--sv-soft) !important; border: 1px solid var(--sv-line) !important; }
.sv-status::before { content: ""; position: absolute; left: 17px; top: 19px; width: 8px; height: 8px;
  border-radius: 50%; background: var(--sv-coral); box-shadow: 0 0 0 4px rgba(242,92,59,.16); }
.sv-status p { margin: 0 !important; font-size: .9rem !important; line-height: 1.5 !important; color: var(--sv-ink-2) !important; }
.sv-status strong { color: var(--sv-ink); }
.sv-accel-status p + p { margin-top: 8px !important; }
.sv-accel-log textarea, .sv-report-text textarea { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace !important;
  font-size: .76rem !important; line-height: 1.45 !important; }
/* Hata raporu önizlemesi (kullanıcı onayı olmadan hiçbir şey gönderilmez) */
.sv-report { gap: 8px !important; padding: 12px; border-radius: 14px; background: #FFF9F6;
  border: 1px solid rgba(242,92,59,.3); }
.sv-report-actions { flex-wrap: wrap !important; gap: 6px !important; align-items: center !important; }
.sv-report-consent p { margin: 0 !important; font-size: .86rem !important; line-height: 1.5 !important; }
/* Durum kutuları (Sonuç, Adaylar, Klon, Hızlı Mod): Gradio ilerleme göstergesi kutunun içinde, üstte kendi
   satırında; ileti soluklaşmaz ve göstergenin altında kalmaz (1.4.1: "yükleniyor / indirme yapılmaz" okunabilsin). */
.block.sv-status > .pending { opacity: 1 !important; }
.block.sv-status > .wrap { position: relative !important; transform: none !important; inset: auto !important;
  width: auto !important; height: auto !important; min-height: 0 !important; padding: 0 0 6px !important;
  margin: 0 !important; background: transparent !important; border-radius: 0 !important;
  flex-direction: row !important; justify-content: flex-start !important; align-items: center !important; gap: 8px; }
.block.sv-status > .wrap.hide { display: none !important; }
/* elem_classes hem bloğa hem iç .prose'a gider; nokta yalnız içteki kutuda kalsın (ilerleme satırına binmesin). */
.block.sv-status::before { display: none !important; }
.block.sv-status > .wrap .progress-text, .block.sv-status > .wrap .meta-text-center {
  position: static !important; transform: none !important; padding: 0 !important; text-align: left !important;
  justify-content: flex-start !important; font-size: .78rem !important; color: var(--sv-ink-2) !important; }
.block.sv-status > .wrap svg { width: 16px !important; height: 16px !important; margin: 0 !important; }
.block.sv-status > .wrap > div:has(> svg) { margin: 0 !important; line-height: 0; order: -1; }
/* Üretim sürerken (generating) yalnızca nabız çerçevesi: kartın içine tam oturur, kenarı kesmez. */
.block.sv-status > .wrap.generating { position: absolute !important; inset: 0 !important; padding: 0 !important;
  border-radius: inherit !important; }

.sv-card .block.sv-audio, .sv-panel .block.sv-audio {
  min-height: 132px; padding: 10px !important; border-radius: 16px !important; overflow: hidden;
  background: var(--sv-soft) !important; border: 1px dashed var(--sv-line-2) !important;
  transition: border-color .2s, background .2s; }
.sv-audio label[data-testid="block-label"] { position: static !important; background: transparent !important;
  border: 0 !important; box-shadow: none !important; padding: 2px 4px 6px !important; font-size: .78rem !important;
  font-weight: 600 !important; color: var(--sv-muted) !important; }
.sv-audio .empty { min-height: 80px; color: #B5ABA3; }
.sv-note { margin: 0; font-size: .8rem; line-height: 1.5; color: var(--sv-muted); text-align: center; }
.sv-fine { margin: -6px 0 0; font-size: .8rem; line-height: 1.5; color: var(--sv-muted); }
.sv-fine b { color: var(--sv-ink-2); font-weight: 600; }

/* --- Sorumlu kullanım --------------------------------------------- */
.sv-ethics ul { margin: 14px 0 0; padding: 0; list-style: none; display: grid; gap: 10px; }
.sv-ethics li { position: relative; padding-left: 22px; font-size: .88rem; line-height: 1.5; color: var(--sv-ink-2); }
.sv-ethics li::before { content: ""; position: absolute; left: 4px; top: .55em; width: 6px; height: 6px;
  border-radius: 50%; background: var(--sv-coral); }

/* --- Bilgi kutucukları ve alt bilgi ------------------------------- */
.sv-info { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-top: 34px; }
.sv-tile { display: flex; gap: 13px; align-items: flex-start; padding: 16px 18px; border-radius: 18px;
  background: rgba(255,255,255,.62); border: 1px solid var(--sv-line); transition: background .2s, transform .2s var(--sv-ease); }
.sv-tile:hover { background: #fff; transform: translateY(-2px); }
.sv-tile b { display: block; font-size: .9rem; font-weight: 650; color: var(--sv-ink); margin-bottom: 3px; }
.sv-tile span { font-size: .82rem; line-height: 1.45; color: var(--sv-muted); }
.sv-tile-ic { flex: none; display: grid; place-items: center; width: 34px; height: 34px; border-radius: 11px;
  background: var(--sv-grad); color: #fff; }
.sv-tile-ic .sv-ic { width: 17px; height: 17px; }
.sv-foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: 10px 14px;
  margin-top: 34px; padding-top: 22px; border-top: 1px solid var(--sv-line); font-size: .8rem; color: var(--sv-muted); }
.sv-foot i { width: 3px; height: 3px; border-radius: 50%; background: currentColor; opacity: .6; }
.sv-brand-sm { font-size: .8rem; gap: 8px; }
.sv-brand-sm .sv-logo { width: 26px; height: 26px; border-radius: 8px; }
.sv-brand-sm .sv-logo .sv-ic { width: 14px; height: 14px; }

/* İlerleme göstergesi rengi */
.gradio-container .progress-bar { background: var(--sv-grad) !important; }

/* --- Ses kütüphanesi kartları ------------------------------------- */
.sv-cards { gap: 12px !important; }
.sv-group-title { display: flex; align-items: center; gap: 8px; margin: 2px 2px -4px; font-size: .74rem;
  font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: var(--sv-muted); }
.sv-group-title span { display: inline-grid; place-items: center; min-width: 20px; height: 20px; padding: 0 6px;
  border-radius: 999px; background: var(--sv-soft); border: 1px solid var(--sv-line); font-size: .7rem;
  letter-spacing: 0; color: var(--sv-ink-2); }
.sv-empty { margin: 0; padding: 14px 16px; border-radius: 16px; border: 1px dashed var(--sv-line-2);
  font-size: .85rem; line-height: 1.5; color: var(--sv-muted); background: var(--sv-soft); }
/* Ses kartları (1.4.4): kartın tamamı seçim düğmesi (.sv-vpick), sağ üstte oynat (+ kendi seslerinde sil). */
.sv-cards-in { display: flex; flex-direction: column; gap: 12px; }
.sv-vgrid { display: flex; flex-wrap: wrap; gap: 10px; }
.sv-vcard { position: relative; flex: 1 1 200px; min-width: 180px; border-radius: 18px; background: var(--sv-soft);
  border: 1px solid var(--sv-line); transition: background .2s, border-color .2s, box-shadow .2s, transform .2s var(--sv-ease); }
.sv-vcard:hover { background: #fff; transform: translateY(-1px); box-shadow: var(--sv-shadow-sm); }
.sv-vcard.is-selected { background: #fff; border-color: var(--sv-ink);
  box-shadow: 0 0 0 1px var(--sv-ink), 0 14px 30px -20px rgba(23,19,15,.6); }
/* Seçili kartın sol alt köşesinde koyu onay rozeti (görünüşten belli olsun; yazı yok). */
.sv-vcard.is-selected::after { content: ""; position: absolute; inset-inline-end: 12px; bottom: 12px; width: 22px; height: 22px;
  border-radius: 50%; pointer-events: none; background: var(--sv-ink) url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='white' stroke-width='3' stroke-linecap='round' stroke-linejoin='round'><path d='m6 12.5 4 4L18 8.5'/></svg>") center / 13px no-repeat; }
.sv-vpick { display: flex; flex-direction: column; align-items: flex-start; gap: 2px; width: 100%; height: 100%;
  margin: 0; padding: 14px 58px 16px 14px; border: 0; border-radius: inherit; background: transparent; color: inherit;
  font: inherit; text-align: start; cursor: pointer; }
.sv-vcard:has(.sv-vdel) .sv-vpick { padding-inline-end: 92px; }
.sv-vpick:focus-visible { outline: 2px solid var(--sv-coral); outline-offset: 2px; }
.sv-vcard.is-selected .sv-vpick { padding-bottom: 40px; }
.sv-vname { margin: 6px 0 2px; font-size: .98rem; font-weight: 650; letter-spacing: -0.01em; color: var(--sv-ink); }
.sv-vdesc { font-size: .8rem; line-height: 1.45; color: var(--sv-muted); }
.sv-vtools { position: absolute; top: 10px; inset-inline-end: 10px; display: flex; gap: 6px; }
.sv-vbtn { display: grid; place-items: center; width: 36px; height: 36px; padding: 0; border-radius: 50%; cursor: pointer;
  color: var(--sv-ink); background: #fff; border: 1px solid var(--sv-line-2); box-shadow: var(--sv-shadow-sm);
  transition: background .15s, color .15s, border-color .15s, transform .15s var(--sv-ease); }
.sv-vbtn .sv-ic { width: 16px; height: 16px; }
.sv-vbtn:hover { transform: translateY(-1px); border-color: var(--sv-ink); }
.sv-vbtn:focus-visible { outline: 2px solid var(--sv-coral); outline-offset: 2px; }
.sv-vplay { color: #fff; background: var(--sv-ink); border-color: var(--sv-ink); }
.sv-vplay:hover { background: #000; }
.sv-vplay .sv-ic-play { margin-inline-start: 2px; }
.sv-vplay .sv-ic-stop, .sv-vplay.is-playing .sv-ic-play { display: none; }
.sv-vplay.is-playing .sv-ic-stop { display: block; }
.sv-vplay.is-playing { background: var(--sv-coral); border-color: var(--sv-coral); box-shadow: 0 0 0 4px rgba(242,92,59,.18); }
.sv-vdel { color: var(--sv-muted); }
.sv-vdel:hover { color: #C23A20; border-color: #D8452A; }
body.sv-rtl .sv-vpick { direction: rtl; }
.sv-cat { display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: .75rem; font-weight: 650;
  letter-spacing: .02em; color: #B4432A; background: #FFF3EE; border: 1px solid rgba(242,92,59,.25); }
.sv-cand-actions, .sv-templates { flex-wrap: wrap !important; gap: 6px !important;
  align-items: center !important; }
.sv-btn.sv-mini { min-height: 34px; min-width: 0 !important; width: auto !important; flex: 0 0 auto !important;
  padding: 0 13px !important; font-size: .82rem !important; color: var(--sv-ink) !important; background: #fff !important;
  border: 1px solid var(--sv-line-2) !important; box-shadow: none !important; --ic: none; }
.sv-btn.sv-mini::before { display: none; }
.sv-btn.sv-mini:hover { border-color: var(--sv-ink) !important; transform: translateY(-1px); }
.sv-btn.sv-mini-dark { background: var(--sv-ink) !important; color: #fff !important; border-color: var(--sv-ink) !important; }
.sv-btn.sv-mini-danger:hover { border-color: #D8452A !important; color: #C23A20 !important; }
.sv-fine-md p { margin: 0 !important; font-size: .82rem !important; line-height: 1.5 !important; color: var(--sv-muted) !important; }
.sv-fine-md strong { color: var(--sv-ink-2); }
.sv-card .block.sv-sample, .sv-panel .block.sv-sample { min-height: 0; }
/* Duygu hapları dışındaki seçim grupları: renk noktası yok. */
.sv-emotion.sv-plain .wrap label::before { display: none; }
.sv-emotion.sv-plain .wrap label { padding: 7px 14px !important; font-size: .86rem !important; }

/* --- Ses tasarımı -------------------------------------------------- */
.sv-sliders { flex-wrap: wrap !important; gap: 14px !important; }
.sv-sliders > * { flex: 1 1 200px !important; }
.sv-panel .sv-sliders [data-testid="block-info"] + span, .sv-panel .sv-sliders .info,
.sv-panel [data-testid="block-info"] ~ div[class*="info"] { font-size: .74rem !important; color: var(--sv-muted) !important; }
.sv-warn p { margin: 0 !important; padding: 9px 13px; border-radius: 12px; background: #FFF8E6;
  border: 1px solid rgba(214,158,20,.35); font-size: .84rem !important; line-height: 1.5 !important; color: #6B4E06 !important; }
.sv-warn:empty, .sv-warn p:empty { display: none; }
.sv-part { display: inline-block; margin: 0 6px 6px 0; padding: 4px 10px; border-radius: 999px; cursor: help;
  background: #fff; border: 1px solid var(--sv-line-2); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: .78rem; color: var(--sv-ink-2); }
.sv-part:hover { border-color: var(--sv-coral); color: var(--sv-ink); }
.sv-acc { border: 1px solid var(--sv-line) !important; border-radius: 16px !important; background: var(--sv-soft) !important;
  padding: 10px 14px !important; }
.sv-acc > button, .sv-acc .label-wrap { font-size: .86rem !important; font-weight: 600 !important; color: var(--sv-ink-2) !important; }
/* Kapalı akordeonda döndürülmüş ▼ simgesi kenardan ~5 px taşıyor, Windows'ta yatay kaydırma çubuğu açıyordu. */
.sv-acc .label-wrap { padding-inline-end: 6px !important; }
/* Adaylar: tek sütun liste. Her kart: başlık (aday · seed · süre), sade oynatıcı (oynat/duraklat +
   dalga + süre; ses, hız, atla düğmeleri yok) ve altta seed kutusu + Yeniden üret + Bunu seç.
   ~400-550 px panelde ve dar pencerede taşma/kaydırma çubuğu olmasın diye her şey min-width: 0. */
.sv-cgrid { flex-direction: column !important; flex-wrap: nowrap !important; gap: 8px !important; }
.sv-cand { flex: 0 0 auto !important; width: 100% !important; min-width: 0 !important; gap: 6px !important;
  padding: 10px 12px !important; border-radius: 16px !important; background: var(--sv-soft) !important;
  border: 1px solid var(--sv-line) !important; }
.sv-cand > * { min-width: 0 !important; }
.sv-cand-label p { margin: 0 !important; font-size: .8rem !important; font-weight: 600; color: var(--sv-ink-2) !important;
  overflow-wrap: anywhere; }
.sv-card .block.sv-cand-audio { min-height: 0 !important; padding: 4px 10px !important; background: #fff !important;
  border-style: solid !important; overflow: hidden; }
.sv-cand-audio .empty { min-height: 40px !important; }
.sv-cand-audio .component-wrapper { display: grid !important; grid-template-columns: 32px minmax(0, 1fr) auto;
  align-items: center; column-gap: 10px; padding: 0 !important; min-height: 44px; direction: ltr; }
.sv-cand-audio .controls, .sv-cand-audio .play-pause-wrapper { display: contents !important; }
.sv-cand-audio .control-wrapper, .sv-cand-audio .settings-wrapper, .sv-cand-audio .rewind,
.sv-cand-audio .skip, .sv-cand-audio .subtitle-display { display: none !important; }
.sv-cand-audio .play-pause-button { grid-column: 1; grid-row: 1; width: 32px !important; height: 32px !important;
  margin: 0 !important; }
.sv-cand-audio .waveform-container { grid-column: 2; grid-row: 1; min-width: 0 !important; width: 100% !important;
  height: 40px !important; margin: 0 !important; }
.sv-cand-audio #waveform, .sv-cand-audio #waveform > div { min-width: 0 !important; width: 100% !important; }
.sv-cand-audio .timestamps { grid-column: 3; grid-row: 1; display: flex !important; gap: 4px; margin: 0 !important;
  padding: 0 !important; font-size: .74rem !important; color: var(--sv-muted) !important; white-space: nowrap; }
.sv-cand-audio .timestamps time { font-variant-numeric: tabular-nums; }
.sv-cand-audio #duration::before { content: "/ "; }
.sv-card .row.sv-cand-row { flex-wrap: wrap !important; gap: 6px !important; align-items: center !important; }
.sv-cand-row > * { min-width: 0 !important; }
.sv-seed { flex: 0 1 auto !important; width: auto !important; }
.sv-seed label { display: flex !important; align-items: center !important; gap: 6px !important; margin: 0 !important; }
/* container=False Gradio'da etiketi yalnız ekran okuyucuya bırakır (sr-only); "Seed" görünür kalsın. */
.sv-seed [data-testid="block-info"], .sv-seed [data-testid="block-info"].sr-only, .sv-seed [data-testid="block-info"].hide {
  display: inline !important; position: static !important; width: auto !important; height: auto !important;
  clip: auto !important; clip-path: none !important; overflow: visible !important; margin: 0 !important;
  font-size: .74rem !important; font-weight: 600 !important; color: var(--sv-muted) !important; white-space: nowrap; }
.sv-seed .input-container { flex: 0 1 auto !important; min-width: 0; }
.sv-seed input { width: 13ch !important; min-width: 9ch !important; flex: 0 1 auto !important; height: 34px !important; padding: 4px 8px !important; border-radius: 10px !important;
  background: #fff !important; border: 1px solid var(--sv-line-2) !important; box-shadow: none !important;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace !important; font-size: .82rem !important;
  direction: ltr; }
.sv-seed input:focus { border-color: var(--sv-coral) !important; box-shadow: inset 0 0 0 1px var(--sv-coral) !important; }
.sv-seed.block { background: transparent !important; border: 0 !important; padding: 0 !important; }
.sv-cand-row .sv-btn.sv-mini { flex: 0 1 auto !important; white-space: nowrap; }
.sv-cand-row .sv-cand-pick { margin-inline-start: auto; }
.sv-seed-note { margin: -4px 0 0 !important; }
.sv-save { gap: 12px !important; padding: 16px !important; border-radius: 18px !important; background: #fff !important;
  border: 1px solid var(--sv-ink) !important; }
.sv-fx-row { flex-wrap: nowrap !important; align-items: center !important; gap: 10px !important; }
.sv-fx .sv-acc { margin-bottom: 4px; }

/* --- Dosya kutusu (Kuyruk > dosyadan içe aktar) ve izin kutucuğu ------ */
.sv-panel .block.sv-file { min-height: 120px; padding: 10px !important; border-radius: 16px !important;
  background: var(--sv-soft) !important; border: 1px dashed var(--sv-line-2) !important; }
.sv-panel .block.sv-file:hover { border-color: rgba(242,92,59,.55) !important; background: #FFF9F6 !important; }
.sv-consent label { font-size: .9rem !important; font-weight: 600 !important; color: var(--sv-ink) !important; }

/* --- Mobil --------------------------------------------------------- */
@media (max-width: 860px) {
  .sv-panel { padding: 20px 18px 18px !important; }
  .sv-card { padding: 20px !important; }
  .sv-actionbar { flex-wrap: wrap !important; }
  .sv-actionbar > * { flex: 1 1 100% !important; }
  .sv-actionbar .sv-btn-primary { width: 100%; }
  .sv-info { grid-template-columns: 1fr; }
  #sv-tabs [role="tab"] { padding: 9px 13px 9px 11px !important; font-size: .86rem !important; gap: 6px; }
  #sv-tabs [role="tab"]::before { width: 15px; height: 15px; }
  .sv-fx-row { flex-wrap: wrap !important; }
  .sv-vcard { flex: 1 1 100% !important; }
}
@media (max-width: 480px) {
  #sv-tabs > .tab-wrapper { max-width: 100%; min-width: 0; }
  #sv-tabs .tab-container[role="tablist"] { max-width: 100%; min-width: 0; flex-wrap: wrap; justify-content: center;
    gap: 2px; padding: 4px; }
  #sv-tabs > .tab-wrapper [role="tab"] { padding: 8px 10px !important; font-size: .78rem !important; flex: none; }
  /* Üç sekme 390 px'te tek satıra sığsın: dar ekranda ikonlar gizlenir (sığmazsa alt satıra geçer). */
  #sv-tabs > .tab-wrapper [role="tab"]::before { display: none !important; }
}
/* Güncelleme bildirimi: göze batmayan tek satırlık bilgi şeridi (guncelleme.py). */
.sv-update { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: center; gap: 4px 10px;
  margin: 0 auto 14px; padding: 8px 14px; max-width: 720px; border-radius: 12px; font-size: .84rem;
  line-height: 1.45; color: var(--sv-ink-2); background: var(--sv-paper); border: 1px solid var(--sv-line);
  box-shadow: var(--sv-shadow-sm); }
.sv-update b { font-weight: 650; color: var(--sv-ink); }
.sv-update a { color: var(--sv-coral); font-weight: 600; text-decoration: underline; text-underline-offset: 2px; }
.sv-update-note { flex-basis: 100%; text-align: center; color: var(--sv-muted); font-size: .8rem; }
/* Ayarlar → "Güncellemeleri şimdi denetle" sonucu: kartın içinde, sola (RTL'de sağa) hizalı. */
.sv-update-now { align-self: flex-start; }
.sv-update-result .sv-update { margin: 2px 0 0; max-width: none; justify-content: flex-start; box-shadow: none;
  background: var(--sv-soft); }
.sv-update-result .sv-update-note { text-align: start; }
.sv-update-result .sv-update-ok b { color: #1F7A4D; }
.sv-update-result .sv-update-err b { color: #B3361C; }
/* 1.4.5 uygulama içinden güncelleme: "Şimdi güncelle" (kartta ana düğme, şeritte küçük düğme), indirme
   ilerleme çubuğu ve "İndirmeyi durdur". */
.sv-update-go { align-self: stretch; }
.sv-update-stop { align-self: flex-start; }
.sv-ic-stop { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><rect x='6' y='6' width='12' height='12' rx='2' fill='black'/></svg>"); }
.sv-update-num { color: var(--sv-muted); font-variant-numeric: tabular-nums; }
.sv-update-bar { display: block; flex-basis: 100%; height: 8px; margin: 4px 0 2px; overflow: hidden;
  border-radius: 999px; background: var(--sv-line); }
.sv-update-bar > i { display: block; height: 100%; border-radius: inherit; background: var(--sv-coral);
  transition: width .25s ease; }
.sv-update-go-link { font: inherit; font-weight: 650; color: #fff; background: var(--sv-coral); border: 0;
  border-radius: 999px; padding: 3px 14px; cursor: pointer; }
.sv-update-go-link:hover { filter: brightness(.94); }
.sv-update-go-link:focus-visible { outline: 2px solid var(--sv-ink); outline-offset: 2px; }
@media (prefers-reduced-motion: reduce) { .sv-update-bar > i { transition: none; } }
/* Arapça: bildirim ve Güncellemeler kartındaki sonuç/ilerleme metni sağdan sola (çubuk da sağdan dolar). */
body.sv-rtl .sv-update { direction: rtl; }
body.sv-rtl .sv-update-num { unicode-bidi: plaintext; }
/* Sonuç kartında ses hazır olunca çıkan "Efekt ekle" girişi (ikon: Efektler kartınınki). */
.sv-fx-jump { align-self: flex-start; }
.sv-ic-fx { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M4 7h10M18 7h2M4 17h2M10 17h10'/><circle cx='16' cy='7' r='2'/><circle cx='8' cy='17' r='2'/></svg>"); }

/* --- Sağ üst: Kuyruk ve Ayarlar girişleri (dil seçicinin solunda) ---------------------
   Kuyruk ve Ayarlar birer gizli sekmedir: sekme düğmeleri CSS ile gizlenir, sağ üstteki
   girişler sekmeyi seçer. Açık olan görünümün girişi seçili sekme gibi koyu görünür. */
#sv-tab-kuyruk-button, #sv-tab-ayarlar-button { display: none !important; }
.sv-langbar > .sv-topnav { flex: 0 0 auto !important; width: auto !important; gap: 8px !important;
  align-self: flex-end; flex-wrap: nowrap !important; background: transparent !important; border: 0 !important; }
.sv-btn.sv-topbtn { min-height: 40px; min-width: 0 !important; padding: 0 15px 0 13px !important; font-size: .86rem !important;
  color: var(--sv-ink-2) !important; background: rgba(255,255,255,.85) !important; border: 1px solid var(--sv-line) !important;
  box-shadow: var(--sv-shadow-sm) !important; gap: 7px; font-variant-numeric: tabular-nums; }
.sv-btn.sv-topbtn::before { width: 16px; height: 16px; }
.sv-topnav > .sv-topbtn { flex: 0 0 auto !important; width: auto !important; }
.sv-btn.sv-topbtn:hover { color: var(--sv-ink) !important; border-color: var(--sv-line-2) !important; transform: translateY(-1px); }
.sv-top-kuyruk { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M4 6.5h11M4 12h11M4 17.5h6'/><path d='m15.5 14.5 5 3-5 3z'/></svg>"); }
/* .sv-top-ayarlar simgesi: dişli çark, Ayarlar sekmesi kuralıyla birlikte (yukarıda). */
.sv-top-kuyruk:not(.is-empty)::after { content: ""; width: 7px; height: 7px; border-radius: 50%; flex: none;
  background: #B9B0A8; }
.sv-top-kuyruk.is-running { color: var(--sv-ink) !important; border-color: rgba(242,92,59,.45) !important; }
.sv-top-kuyruk.is-running::after { background: var(--sv-coral); box-shadow: 0 0 0 3px rgba(242,92,59,.18);
  animation: sv-pulse 1.6s ease-in-out infinite; }
.sv-top-kuyruk.is-done::after { background: #2DBE6C; }
.sv-top-kuyruk.is-error::after { background: #D8452A; }
@keyframes sv-pulse { 50% { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .sv-top-kuyruk.is-running::after { animation: none; } }
body:has(#sv-tab-kuyruk-button[aria-selected="true"]) .sv-btn.sv-top-kuyruk,
body:has(#sv-tab-ayarlar-button[aria-selected="true"]) .sv-btn.sv-top-ayarlar {
  color: #fff !important; background: var(--sv-ink) !important; border-color: var(--sv-ink) !important;
  box-shadow: 0 6px 16px -8px rgba(23,19,15,.7) !important; }

/* --- Kuyruk görünümü (taslak A) ---------------------------------------------------- */
.sv-btn-queue { min-height: 52px; padding: 0 20px !important; font-size: .95rem !important; color: var(--sv-ink) !important;
  background: #fff !important; border: 1px solid var(--sv-line-2) !important; box-shadow: var(--sv-shadow-sm) !important;
  --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round'><path d='M12 5v14M5 12h14'/></svg>"); }
.sv-btn-queue:hover { border-color: var(--sv-ink) !important; transform: translateY(-1px); }
.sv-btn-queue[disabled] { opacity: .5; transform: none; }
.sv-btn.sv-no-ic::before { display: none; }
.sv-ic-plus { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round'><path d='M12 5v14M5 12h14'/></svg>"); }
.sv-ic-pause { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><rect x='6.5' y='5' width='4' height='14' rx='1' fill='black'/><rect x='13.5' y='5' width='4' height='14' rx='1' fill='black'/></svg>"); }
.sv-ic-upload { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M12 16V4m-5 5 5-5 5 5M5 20h14'/></svg>"); }
.sv-btn-soft.sv-ic-upload { width: 100%; }
.sv-btn.sv-template { align-self: flex-start; color: var(--sv-coral) !important; }
.sv-qview { display: flex; flex-direction: column; gap: 14px; }
/* Kuyruk eylem çubuğu: "Kuyruğu boşalt" görününce açıklama daralmasın, düğmeler alt satıra geçsin. */
.sv-actionbar.sv-qactions { flex-wrap: wrap !important; justify-content: flex-end; row-gap: 12px !important; }
.sv-actionbar.sv-qactions > :first-child { flex: 1 1 240px !important; min-width: 240px !important; }
.sv-qview .sv-qwarnbox { margin-top: 0; }
.sv-qsummary { display: flex; flex-wrap: wrap; gap: 8px; }
.sv-qstat { display: inline-flex; align-items: baseline; gap: 6px; padding: 7px 12px; border-radius: 999px;
  background: var(--sv-soft); border: 1px solid var(--sv-line); font-size: .82rem; color: var(--sv-muted); }
.sv-qstat b { font-size: 1rem; font-weight: 700; color: var(--sv-ink); font-variant-numeric: tabular-nums; }
.sv-qnote, .sv-qwarnbox { padding: 10px 13px; border-radius: 12px; background: #FFF8E6;
  border: 1px solid rgba(214,158,20,.35); font-size: .84rem; line-height: 1.5; color: #6B4E06; }
.sv-qwarnbox { margin-top: 10px; }
.sv-qlist { border: 1px solid var(--sv-line); border-radius: 16px; overflow: hidden; background: #fff; }
.sv-qrow { display: grid; grid-template-columns: 28px minmax(0, 1fr) 118px auto; align-items: center; gap: 12px;
  padding: 12px 14px; border-top: 1px solid var(--sv-line); }
.sv-qrow:first-child { border-top: 0; }
.sv-qrow.is-run { background: #FFF9F6; box-shadow: inset 3px 0 0 var(--sv-coral); }
.sv-qrow.is-err { background: #FFFBFA; }
.sv-qno { font-size: .8rem; font-weight: 700; color: var(--sv-muted); font-variant-numeric: tabular-nums; }
.sv-qmain { min-width: 0; }
.sv-qtext { font-size: .92rem; font-weight: 600; line-height: 1.4; color: var(--sv-ink); overflow: hidden;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow-wrap: anywhere; }
.sv-qmeta { margin-top: 3px; font-size: .76rem; line-height: 1.5; color: var(--sv-muted); overflow: hidden;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow-wrap: anywhere; }
.sv-qfile { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .72rem; color: var(--sv-ink-2); }
.sv-qerr { color: #B3261E; font-weight: 600; }
.sv-qwarn { color: #8A5A00; font-weight: 600; }
.sv-qparts { display: flex; flex-wrap: wrap; gap: 3px; margin-top: 7px; }
.sv-qparts i { width: 14px; height: 4px; border-radius: 2px; background: rgba(23,19,15,.12); }
.sv-qparts i.d { background: #F4A58E; }
.sv-qparts i.a { background: var(--sv-coral); }
.sv-qstate { display: flex; flex-direction: column; align-items: flex-start; gap: 4px; min-width: 0; }
.sv-qtime { font-size: .74rem; color: var(--sv-muted); font-variant-numeric: tabular-nums; }
.sv-qbadge { display: inline-flex; align-items: center; gap: 5px; padding: 2px 9px; border-radius: 999px;
  font-size: .72rem; font-weight: 650; white-space: nowrap; border: 1px solid var(--sv-line-2); }
.sv-qbadge::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.sv-qbadge.b-ok { color: #17824A; background: #EFFAF3; border-color: rgba(23,130,74,.25); }
.sv-qbadge.b-err { color: #B3261E; background: #FFF1EF; border-color: rgba(179,38,30,.25); }
.sv-qbadge.b-run { color: #B4432A; background: #FFF3EE; border-color: rgba(242,92,59,.35); }
.sv-qbadge.b-wait { color: var(--sv-muted); background: var(--sv-soft); }
.sv-qbadge.b-long { color: #5B4BC4; background: #F3F0FF; border-color: rgba(91,75,196,.25); margin-right: 2px; }
.sv-qbadge.b-long::before { display: none; }
.sv-qact { display: flex; gap: 6px; justify-content: flex-end; }
.sv-qicon { display: grid; place-items: center; width: 32px; height: 32px; padding: 0; border-radius: 10px;
  border: 1px solid var(--sv-line-2); background: #fff; color: var(--sv-ink); cursor: pointer;
  transition: border-color .15s, transform .15s var(--sv-ease); }
.sv-qicon svg { width: 15px; height: 15px; }
.sv-qicon:hover:not([disabled]), .sv-qmini:hover { border-color: var(--sv-ink); transform: translateY(-1px); }
.sv-qicon:focus-visible, .sv-qmini:focus-visible { outline: 2px solid var(--sv-coral); outline-offset: 2px; }
.sv-qicon[disabled] { opacity: .35; cursor: default; }
.sv-qmini { min-height: 32px; padding: 0 12px; border-radius: 999px; border: 1px solid var(--sv-line-2); background: #fff;
  font-size: .8rem; font-weight: 600; color: var(--sv-ink); cursor: pointer; white-space: nowrap; }
.sv-qempty { padding: 18px; border-radius: 16px; border: 1px dashed var(--sv-line-2); background: var(--sv-soft);
  font-size: .88rem; line-height: 1.55; color: var(--sv-muted); }
.sv-qempty b { color: var(--sv-ink-2); }
.sv-qnow { margin-top: 14px; padding: 12px 14px; border-radius: 14px; background: var(--sv-soft);
  border: 1px solid var(--sv-line); font-size: .86rem; line-height: 1.55; color: var(--sv-ink-2); }
.sv-qbar { height: 6px; margin-top: 14px; border-radius: 999px; background: rgba(23,19,15,.08); overflow: hidden; }
.sv-qbar i { display: block; height: 100%; border-radius: inherit; background: var(--sv-grad); }
.sv-qfine { margin: 8px 0 0; font-size: .78rem; line-height: 1.5; color: var(--sv-muted); }
.sv-qfine b { color: var(--sv-ink-2); }
.sv-qok { margin-top: 14px; padding: 11px 13px; border-radius: 12px; background: #EFFAF3;
  border: 1px solid rgba(23,130,74,.25); font-size: .84rem; line-height: 1.5; color: #17502F; }
.sv-card .sv-head + .sv-qfine { margin-top: 12px; }
.sv-qbanner { max-width: 760px; margin: 0 auto 14px !important; padding: 8px 10px 8px 16px !important;
  border-radius: 14px; background: #FFF3EE !important; border: 1px solid rgba(242,92,59,.3) !important;
  align-items: center !important; gap: 8px !important; flex-wrap: wrap !important; }
.sv-qbanner > :first-child { flex: 1 1 260px !important; font-size: .86rem; line-height: 1.45; color: var(--sv-ink-2); }
/* 1.4.6 onarım şeridi: kuyruk bandıyla aynı görünüm; sonuç olumluysa yeşil. */
.sv-onarim-ic b { color: var(--sv-ink); font-weight: 650; }
.sv-onarim-ic a { color: var(--sv-coral); font-weight: 600; text-decoration: underline; text-underline-offset: 2px; }
.sv-onarim-ic .sv-update-bar { margin: 8px 0 4px; }
.sv-qbanner.sv-onarim:has(.is-ok) { background: #EFFAF3 !important; border-color: rgba(23,130,74,.25) !important; }
body.sv-rtl .sv-onarim-ic { direction: rtl; text-align: right; }
/* İçe aktarma önizlemesi (taslak D) */
.sv-import { margin-bottom: 22px; }
.sv-import-top { justify-content: space-between !important; align-items: flex-start !important; flex-wrap: nowrap !important; }
.sv-import-cols { flex-wrap: wrap !important; gap: 12px !important; align-items: flex-start !important; }
.sv-import-cols > * { flex: 1 1 180px !important; }
.sv-ifile { display: flex; align-items: center; gap: 12px; padding: 12px 14px; border-radius: 16px;
  background: var(--sv-soft); border: 1px dashed var(--sv-line-2); font-size: .92rem; }
.sv-ifile .sv-qfine { margin: 2px 0 0; }
.sv-ifi { flex: none; display: grid; place-items: center; width: 38px; height: 38px; border-radius: 12px;
  background: var(--sv-grad); color: #fff; font-weight: 700; font-size: .72rem; }
.sv-itable { border: 1px solid var(--sv-line); border-radius: 16px; overflow: auto; max-height: 460px; }
.sv-itable table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: .84rem; }
.sv-itable th { position: sticky; top: 0; text-align: start; font-size: .7rem; letter-spacing: .06em;
  text-transform: uppercase; color: var(--sv-muted); font-weight: 700; padding: 9px 10px; background: var(--sv-soft);
  border-bottom: 1px solid var(--sv-line); }
.sv-itable td { padding: 9px 10px; border-bottom: 1px solid var(--sv-line); vertical-align: middle; color: var(--sv-ink-2); }
.sv-itable tr:last-child td { border-bottom: 0; }
.sv-itable td.t { max-width: 320px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: var(--sv-ink);
  font-weight: 550; }
.sv-itable tr.rej td { background: #FFFBFA; }
.sv-itable tr.over td { color: var(--sv-muted); background: #FAFAF8; }
.sv-ireason { color: #B3261E; font-weight: 600; }
body.sv-rtl .sv-qmeta, body.sv-rtl .sv-qempty, body.sv-rtl .sv-qnow, body.sv-rtl .sv-qfine, body.sv-rtl .sv-qok,
body.sv-rtl .sv-qwarnbox, body.sv-rtl .sv-qnote, body.sv-rtl .sv-qbanner span, body.sv-rtl .sv-qtime,
body.sv-rtl .sv-itable { direction: rtl; text-align: right; }
@media (max-width: 860px) {
  .sv-qrow { grid-template-columns: 26px minmax(0, 1fr) auto; row-gap: 6px; }
  .sv-qstate { grid-column: 2; grid-row: 2; flex-direction: row; align-items: center; gap: 8px; }
  .sv-qact { grid-column: 3; grid-row: 1 / span 2; }
  .sv-import-top { flex-wrap: wrap !important; }
}
@media (max-width: 480px) {
  .sv-qrow { grid-template-columns: 22px minmax(0, 1fr); }
  .sv-qact { grid-column: 2; grid-row: 3; justify-content: flex-start; }
  .sv-langbar > .form { flex: 1 1 130px !important; width: auto !important; }
  .sv-btn.sv-topbtn { padding: 0 11px !important; font-size: .8rem !important; }
  .sv-btn.sv-topbtn::before { display: none; }
}

/* ==== 1.4.4 tur 2 ======================================================================== */
/* Sekme geçişi: koyu seçim kutusu (.sv-tab-ink, _SEKME_JS) yeni sekmeye kayar; sekme yazısı üstte kalır. */
#sv-tabs > .tab-wrapper .tab-container[role="tablist"] { position: relative; }
#sv-tabs .sv-tab-ink { position: absolute; left: 0; top: 0; z-index: 0; border-radius: 999px; pointer-events: none;
  background: var(--sv-ink); box-shadow: 0 6px 16px -8px rgba(23,19,15,.7);
  transition: transform .36s var(--sv-ease), width .36s var(--sv-ease), height .36s var(--sv-ease), opacity .2s; }
#sv-tabs [role="tablist"].sv-has-ink [role="tab"] { position: relative; z-index: 1; }
#sv-tabs [role="tablist"].sv-has-ink [role="tab"].selected { background: transparent !important; box-shadow: none; }
#sv-tabs [role="tablist"].sv-has-ink [role="tab"]:not(.selected):hover { background: rgba(23,19,15,.04) !important; }
@media (prefers-reduced-motion: reduce) { #sv-tabs .sv-tab-ink { transition: none !important; } }

/* Marka bağlantısı (hamaratlabs.com) */
a.sv-brand-link { text-decoration: none; color: var(--sv-ink); border-radius: 12px; }
a.sv-brand-link:hover .sv-sig-mark { color: var(--sv-coral); }
a.sv-brand-link:hover .sv-logo { border-color: var(--sv-line-2); }
a.sv-brand-link:focus-visible { outline: 2px solid var(--sv-coral); outline-offset: 4px; }

/* Ses Kütüphanesi başlığı: okuma dili seçici (çip görünümünde açılır liste). */
.row.sv-frame-bar-row { flex-wrap: wrap !important; align-items: center !important; gap: 6px !important;
  background: transparent !important; border: 0 !important; }
.sv-frame-bar-row > * { flex: 0 0 auto !important; width: auto !important; min-width: 0 !important; }
.sv-frame-bar-row > .sv-frame-chips { flex: 0 1 auto !important; }
.sv-frame-bar-row > .sv-frame-lock { margin-inline-start: auto; }
.sv-read-tag { padding-inline-end: 9px; margin-inline-end: -4px; }
.sv-read-tag .sv-ic { color: var(--sv-coral); }
.block.sv-read-lang { width: auto !important; background: transparent !important; border: 0 !important;
  box-shadow: none !important; padding: 0 !important; }
.sv-read-lang .wrap { min-height: 0 !important; height: 32px; border-radius: 999px !important; padding: 0 4px 0 12px !important;
  background: rgba(255,255,255,.95) !important; border: 1.5px solid var(--sv-ink) !important;
  box-shadow: 0 1px 2px rgba(80,20,10,.10) !important; cursor: pointer; }
.sv-read-lang .wrap-inner { padding: 0 !important; min-height: 0 !important; height: 100%; }
.sv-read-lang .secondary-wrap { height: 100%; align-items: center; }
.sv-read-lang .wrap:hover { background: #fff !important; }
.sv-read-lang .wrap:focus-within { box-shadow: 0 0 0 3px rgba(242,92,59,.35) !important; }
.sv-read-lang input { width: 12ch !important; min-width: 0 !important; height: 28px !important; padding: 0 !important;
  font-size: .82rem !important; font-weight: 650 !important; color: var(--sv-ink) !important; cursor: pointer; }
.sv-read-lang .icon-wrap { color: var(--sv-ink) !important; width: 18px; }
.sv-read-note p { color: #8A2E17 !important; }

/* Benzerlik uyarısı: parlak kırmızı (#DC0000: kâğıt #FFF üstünde 5,2:1, krem #F4F1EC üstünde 4,6:1; WCAG AA). */
.sv-danger, #preview-box .sv-danger { color: #DC0000 !important; font-weight: 650; font-family: inherit; }
.sv-fine.sv-danger-note { color: #DC0000; font-weight: 550; }
.sv-fine.sv-danger-note b { color: #DC0000; }

/* Efekt düğmeleri (fiziksel ses düğmesi; ~%85 yay) */
.sv-knob-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(92px, 1fr)); gap: 14px 8px; }
.sv-knob { display: flex; flex-direction: column; align-items: center; gap: 6px; min-width: 0; }
.sv-knob-dial { position: relative; width: 76px; height: 76px; border-radius: 50%; cursor: grab; touch-action: none;
  -webkit-user-select: none; user-select: none; outline: none; }
.sv-knob.is-drag .sv-knob-dial { cursor: grabbing; }
.sv-knob-dial svg { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
.sv-knob-track, .sv-knob-fill { fill: none; stroke-width: 8; stroke-linecap: round; }
.sv-knob-track { stroke: #ECE6DF; }
.sv-knob-fill { stroke: var(--sv-coral); }
.sv-knob-cap { position: absolute; inset: 17px; border-radius: 50%; background: linear-gradient(180deg, #fff, #F3EFEA);
  border: 1px solid var(--sv-line-2); box-shadow: 0 4px 10px -4px rgba(23,19,15,.35), inset 0 1px 0 #fff;
  transform: rotate(calc((var(--v, 0) * 3.06 - 153) * 1deg)); transition: transform .08s linear; }
.sv-knob-cap i { position: absolute; left: 50%; top: 4px; width: 3px; height: 9px; margin-left: -1.5px; border-radius: 2px;
  background: var(--sv-ink-2); }
.sv-knob.is-on .sv-knob-cap i { background: var(--sv-coral); }
.sv-knob-val { position: absolute; left: 0; right: 0; bottom: -3px; text-align: center; font-size: .72rem; font-weight: 700;
  font-variant-numeric: tabular-nums; color: var(--sv-muted); pointer-events: none; }
.sv-knob.is-on .sv-knob-val { color: var(--sv-ink); }
.sv-knob-label { max-width: 100%; text-align: center; font-size: .78rem; font-weight: 600; line-height: 1.25;
  color: var(--sv-ink-2); overflow-wrap: anywhere; }
.sv-knob-dial:focus-visible { box-shadow: 0 0 0 3px rgba(242,92,59,.45); }
.sv-knob-dial:hover .sv-knob-track { stroke: #E2DAD1; }
@media (prefers-reduced-motion: reduce) { .sv-knob-cap { transition: none; } }

/* Onay pencereleri (.sv-modal: ekranı örten katman; .sv-modal-box: ortadaki kutu) */
.sv-modal { position: fixed !important; inset: 0 !important; z-index: 900 !important; display: flex !important;
  align-items: center !important; justify-content: center !important; padding: 20px !important; margin: 0 !important;
  width: auto !important; max-width: none !important; background: rgba(23,19,15,.48) !important; border: 0 !important;
  border-radius: 0 !important; box-shadow: none !important; overflow: auto; animation: sv-modal-in .18s ease-out; }
.sv-modal.hide, .sv-modal[hidden] { display: none !important; }
.sv-modal > .sv-modal-box, .sv-modal-box { position: relative; flex: 0 1 auto !important; width: min(440px, 100%) !important;
  max-height: calc(100vh - 40px); overflow: auto; gap: 18px !important; padding: 24px !important; border-radius: 22px !important;
  background: var(--sv-paper) !important; border: 1px solid var(--sv-line) !important;
  box-shadow: 0 30px 80px -20px rgba(23,19,15,.55) !important; animation: sv-modal-box .2s var(--sv-ease); }
.sv-modal-box.sv-modal-wide { width: min(980px, 100%) !important; }
.sv-modal-box.sv-report { width: min(640px, 100%) !important; }
.sv-modal-text p { margin: 0 !important; font-size: 1rem !important; line-height: 1.55 !important; color: var(--sv-ink) !important; }
.sv-modal-text p + p { margin-top: 8px !important; }
.row.sv-modal-actions { justify-content: flex-end !important; gap: 10px !important; flex-wrap: wrap !important; }
.sv-btn.sv-modal-cancel, .sv-btn.sv-modal-danger { min-height: 44px; padding: 0 20px !important; font-size: .92rem !important;
  flex: 0 0 auto !important; width: auto !important; }
.sv-btn.sv-modal-cancel::before, .sv-btn.sv-modal-danger::before { display: none; }
.sv-btn.sv-modal-cancel { color: var(--sv-ink) !important; background: #fff !important; border: 1px solid var(--sv-line-2) !important;
  box-shadow: none !important; }
.sv-btn.sv-modal-cancel:hover { border-color: var(--sv-ink) !important; }
.sv-btn.sv-modal-danger { color: #fff !important; background: #C4201B !important; border: 0 !important;
  box-shadow: 0 10px 22px -12px rgba(196,32,27,.9) !important; }
.sv-btn.sv-modal-danger:hover { background: #A51814 !important; }
.sv-btn.sv-modal-cancel:focus-visible, .sv-btn.sv-modal-danger:focus-visible { outline: 2px solid var(--sv-coral) !important;
  outline-offset: 3px; }
html.sv-modal-open, html.sv-modal-open body { overflow: hidden !important; }
@keyframes sv-modal-in { from { opacity: 0; } }
@keyframes sv-modal-box { from { opacity: 0; transform: translateY(8px) scale(.98); } }
@media (prefers-reduced-motion: reduce) { .sv-modal, .sv-modal-box { animation: none !important; } }
body.sv-rtl .sv-modal-text { direction: rtl; text-align: right; }

/* Dosya indirme alanı (gr.File, ör. Hızlı Mod altyazısı): okunur dosya adı + açıkça "İndir" düğmesi.
   Düğme yazısı sayfa dilinde --sv-indir değişkeninden gelir (_build_page). */
.block.sv-dlfile { padding: 12px 14px !important; border-radius: 16px !important; background: var(--sv-soft) !important;
  border: 1px solid var(--sv-line) !important; box-shadow: none !important; }
.sv-dlfile label[data-testid="block-label"] { position: static !important; display: inline-flex !important; margin: 0 0 8px !important;
  padding: 0 !important; background: transparent !important; border: 0 !important; box-shadow: none !important;
  font-size: .8rem !important; font-weight: 650 !important; color: var(--sv-ink-2) !important; }
.sv-dlfile .file-preview-holder, .sv-dlfile table, .sv-dlfile tbody { display: block !important; width: 100% !important;
  max-height: none !important; overflow: visible !important; }
.sv-dlfile tr.file { display: flex !important; align-items: center; gap: 12px; padding: 0 !important; background: transparent !important;
  border: 0 !important; }
.sv-dlfile td { padding: 0 !important; border: 0 !important; }
.sv-dlfile td.filename { flex: 1 1 auto; min-width: 0; font-size: .88rem !important; font-weight: 600; color: var(--sv-ink) !important;
  white-space: normal !important; overflow-wrap: anywhere; }
.sv-dlfile td.filename * { white-space: normal !important; overflow: visible !important; text-overflow: clip !important;
  max-width: none !important; }
.sv-dlfile td.download { flex: 0 0 auto; }
.sv-dlfile td.download a { display: inline-flex !important; align-items: center; gap: 8px; min-height: 40px; padding: 0 16px;
  border-radius: 999px; font-size: 0 !important; color: #fff !important; background: var(--sv-ink); text-decoration: none !important;
  white-space: nowrap; }
.sv-dlfile td.download a:hover { background: #000; }
.sv-dlfile td.download a > * { display: none !important; }
.sv-dlfile td.download a::before { content: ""; width: 16px; height: 16px; background: currentColor;
  -webkit-mask: var(--sv-ic-dl) center / contain no-repeat; mask: var(--sv-ic-dl) center / contain no-repeat; }
.sv-dlfile td.download a::after { content: var(--sv-indir, "⬇"); font-size: .86rem; font-weight: 650; }
.sv-dlfile { --sv-ic-dl: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'><path d='M12 4v11m-5-5 5 5 5-5M5 20h14'/></svg>"); }

/* Anlık sonuç bildirimi (_bildir): Gradio'nun İngilizce "Success" başlığı gizlenir, yalnız ileti kalır. */
.toast-body.success .toast-title { display: none !important; }
.toast-body.success .toast-text { color: var(--sv-ink) !important; font-size: .9rem !important; }

/* Kaydet düğmeleri: kaydetme simgesi (oynat değil). */
.sv-btn.sv-ic-save { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z'/><path d='M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7'/><path d='M7 3v4a1 1 0 0 0 1 1h7'/></svg>"); }


/* --- Ses Klonlama > Referans ses kartı (1.4.5, Taslak B) ----------------------------------------
   Tek kart: kaydedici (boş / mikrofon / kayıt / hazırlanıyor, _REF_JS) + hazır kart (sunucu) + kaydın
   metni + Ses Kütüphanesi'ne ekle satırı. Durum #sv-ref[data-durum]'dadır. */
.sv-ref { --rec: #D9302A; --ok: #1F9D5A; --ok-bg: #EAF7EF; --warn: #A15C00; --warn-bg: #FFF5E0;
  --warn-line: #F2C46B; position: relative; gap: 0 !important; padding: 0 !important; background: #fff !important;
  border: 1px solid var(--sv-line-2) !important; border-radius: 22px !important; box-shadow: var(--sv-shadow-sm);
  transition: border-color .2s, box-shadow .2s; }
.sv-ref.sv-ref-surukle { border-color: var(--sv-coral) !important; box-shadow: 0 0 0 4px rgba(242,92,59,.14); }
.sv-ref .sv-ref-tasiyici, .sv-ref .sv-ref-komut, .sv-ref-aralik-girdi { display: none !important; }
.sv-ref-kayitci { display: flex; flex-direction: column; gap: 14px; padding: 18px; border-radius: 22px 22px 0 0; }
.sv-ref[data-durum="hazir"] .sv-ref-kayitci { display: none; }
.sv-ref[data-durum="mikrofon"] .sv-ref-kayitci, .sv-ref[data-durum="kayit"] .sv-ref-kayitci {
  background: linear-gradient(180deg, #FFF8F5, #fff 60%); }
.sv-ref-bos, .sv-ref-mik, .sv-ref-yukleniyor { display: none; flex-direction: column; gap: 14px; }
.sv-ref:not([data-durum]) .sv-ref-bos, .sv-ref[data-durum="bos"] .sv-ref-bos { display: flex; }
.sv-ref[data-durum="mikrofon"] .sv-ref-mik, .sv-ref[data-durum="kayit"] .sv-ref-mik { display: flex; }
.sv-ref[data-durum="hazirlaniyor"] .sv-ref-yukleniyor { display: flex; }
.sv-ref-ince { margin: 0; font-size: .8rem; line-height: 1.5; color: var(--sv-muted); }
.sv-ref-orta { text-align: center; }
.sv-ref .sv-ic { width: 18px; height: 18px; flex: none; }

/* Boş: iki büyük seçenek */
.sv-ref-secim { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; }
.sv-ref-karo { display: flex; flex-direction: column; align-items: center; text-align: center; gap: 4px; padding: 22px 12px 18px;
  border-radius: 18px; border: 1.5px dashed var(--sv-line-2); background: var(--sv-soft); color: var(--sv-ink); font: inherit;
  cursor: pointer; transition: border-color .15s, background .15s, transform .15s var(--sv-ease); }
.sv-ref-karo:hover { border-color: rgba(242,92,59,.55); background: #FFF9F6; transform: translateY(-1px); }
.sv-ref-karo:focus-visible { outline: 2px solid var(--sv-coral); outline-offset: 2px; }
.sv-ref-karo.vurgu { border: 1.5px solid rgba(242,92,59,.35); background: #FFF6F2; }
.sv-ref-karo-ic { display: grid; place-items: center; width: 52px; height: 52px; border-radius: 50%; margin-bottom: 8px;
  background: #fff; border: 1px solid var(--sv-line-2); color: var(--sv-ink); box-shadow: var(--sv-shadow-sm); }
.sv-ref-karo.vurgu .sv-ref-karo-ic { background: var(--rec); border-color: var(--rec); color: #fff; }
.sv-ref-karo-ic .sv-ic { width: 22px; height: 22px; }
.sv-ref-karo b { font-size: 1rem; font-weight: 650; }
.sv-ref-karo span { font-size: .84rem; color: var(--sv-muted); }
.sv-ref-karo small { margin-top: 6px; font-size: .74rem; font-weight: 600; letter-spacing: .02em; color: var(--sv-ink-2); }

/* Mikrofon: kaynak, cihaz seçici, seviye, başlat / kayıt: sayaç, canlı dalga, durdur */
.sv-ref-kaynak { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.sv-ref-kaynak > span:first-child { margin-inline-end: 4px; font-size: .8rem; font-weight: 600; color: var(--sv-ink-2); }
.sv-ref-hap { display: inline-flex; align-items: center; gap: 6px; height: 34px; padding: 0 13px; border-radius: 999px;
  border: 1px solid var(--sv-line-2); font: inherit; font-size: .84rem; font-weight: 600; color: var(--sv-muted);
  background: #fff; cursor: pointer; }
.sv-ref-hap .sv-ic { width: 15px; height: 15px; }
button.sv-ref-hap:hover { color: var(--sv-ink); border-color: var(--sv-ink); }
.sv-ref-hap.secili { background: var(--sv-ink); border-color: var(--sv-ink); color: #fff; cursor: default; }
.sv-ref-cihaz-alan { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.sv-ref-etiket { font-size: .8rem; font-weight: 600; color: var(--sv-ink-2); letter-spacing: .01em; }
.sv-ref-secici { position: relative; }
.sv-ref-secici-kutu { display: flex; align-items: center; gap: 10px; width: 100%; min-height: 48px; padding: 0 14px;
  background: #fff; border: 1px solid var(--sv-line-2); border-radius: 14px; box-shadow: var(--sv-shadow-sm);
  font: inherit; font-size: .93rem; color: var(--sv-ink); cursor: pointer; text-align: start; }
.sv-ref-secici-kutu .sv-ref-ad { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  font-weight: 550; }
.sv-ref-secici-kutu .sv-ic { color: var(--sv-ink-2); }
.sv-ref-secici-kutu[aria-expanded="true"] { border-color: var(--sv-ink); box-shadow: 0 0 0 3px rgba(23,19,15,.08); }
.sv-ref-secici-kutu:focus-visible { outline: 2px solid var(--sv-coral); outline-offset: 2px; }
.sv-ref-secici-kutu:disabled { background: var(--sv-soft); color: var(--sv-muted); box-shadow: none; cursor: default; }
.sv-ref-menu { position: absolute; z-index: 30; left: 0; right: 0; top: calc(100% + 6px); margin: 0; padding: 6px;
  list-style: none; background: #fff; border: 1px solid var(--sv-line-2); border-radius: 16px;
  box-shadow: 0 24px 50px -20px rgba(23,19,15,.45); max-height: 260px; overflow-y: auto; }
.sv-ref-menu li { display: flex; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 10px; font-size: .9rem;
  cursor: pointer; }
.sv-ref-menu li .sv-ref-ad { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.sv-ref-menu li[aria-selected="true"] { background: var(--sv-soft); font-weight: 600; }
.sv-ref-menu li.etkin, .sv-ref-menu li:hover { background: #F3EFEA; }
.sv-ref-menu li .sv-ref-tik { width: 16px; height: 16px; color: var(--sv-coral); stroke-width: 2.6; visibility: hidden; }
.sv-ref-menu li[aria-selected="true"] .sv-ref-tik { visibility: visible; }
.sv-ref-kayit-ust { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.sv-ref-cihaz { display: inline-flex; align-items: center; gap: 6px; min-width: 0; font-size: .8rem; color: var(--sv-muted);
  white-space: nowrap; overflow: hidden; }
.sv-ref-cihaz .sv-ref-ad { overflow: hidden; text-overflow: ellipsis; }
.sv-ref-cihaz .sv-ic { width: 15px; height: 15px; }
.sv-ref-sayac { text-align: center; font-size: 2.6rem; font-weight: 650; letter-spacing: -0.03em; line-height: 1;
  font-variant-numeric: tabular-nums; color: var(--sv-ink); }
.sv-ref-dugmeler { position: relative; display: flex; flex-direction: column; align-items: center; gap: 8px; padding: 6px 0 2px; }
.sv-ref-seviye { position: absolute; inset-inline-start: 0; top: 30px; display: flex; align-items: flex-end; gap: 3px; height: 18px; }
.sv-ref-seviye i { width: 4px; border-radius: 2px; background: #DCD4CB; transition: background .08s; }
.sv-ref-seviye i.acik { background: var(--ok); }
.sv-ref-vazgec { position: absolute; inset-inline-start: 0; top: 22px; min-height: 40px; padding: 0 6px; border: 0;
  background: none; font: inherit; font-size: .9rem; font-weight: 600; color: var(--sv-ink-2); cursor: pointer; }
.sv-ref-vazgec:hover { color: var(--sv-ink); text-decoration: underline; text-underline-offset: 3px; }
.sv-ref-yuvarlak { display: grid; place-items: center; width: 68px; height: 68px; padding: 0; border-radius: 50%; cursor: pointer;
  background: #fff; border: 1px solid var(--sv-line-2); box-shadow: 0 10px 24px -12px rgba(23,19,15,.5);
  transition: transform .15s var(--sv-ease); }
.sv-ref-yuvarlak:hover { transform: scale(1.04); }
.sv-ref-yuvarlak:focus-visible, .sv-ref-vazgec:focus-visible, .sv-ref-hap:focus-visible { outline: 2px solid var(--sv-coral); outline-offset: 3px; }
.sv-ref-yuvarlak.bas i { width: 30px; height: 30px; border-radius: 50%; background: var(--rec); }
.sv-ref-yuvarlak.dur { background: var(--sv-ink); border-color: var(--sv-ink);
  box-shadow: 0 0 0 6px rgba(229,55,42,.16), 0 10px 24px -12px rgba(23,19,15,.6); }
.sv-ref-yuvarlak.dur i { width: 22px; height: 22px; border-radius: 5px; background: #fff; }
.sv-ref-yuvarlak-yazi { font-size: .88rem; font-weight: 650; color: var(--sv-ink); }
.sv-ref[data-durum="mikrofon"] .sv-ref-kayit-ust, .sv-ref[data-durum="mikrofon"] .sv-ref-sayac,
.sv-ref[data-durum="mikrofon"] .sv-ref-canli, .sv-ref[data-durum="mikrofon"] .sv-ref-vazgec,
.sv-ref[data-durum="mikrofon"] .dur, .sv-ref[data-durum="mikrofon"] .sv-ref-sure-yazi,
.sv-ref[data-durum="kayit"] .sv-ref-kaynak, .sv-ref[data-durum="kayit"] .sv-ref-cihaz-alan,
.sv-ref[data-durum="kayit"] .sv-ref-seviye, .sv-ref[data-durum="kayit"] .bas,
.sv-ref[data-durum="kayit"] .sv-ref-bant-yazi { display: none !important; }

/* Dalga, cetvel (her dilde soldan sağa: medya zaman ekseni) */
.sv-ref-svg { display: block; width: 100%; height: 48px; }
.sv-ref-svg rect { fill: #CFC6BD; }
.sv-ref-svg rect.ilerle { fill: var(--sv-coral); }
.sv-ref-svg rect.disari { fill: #E6E0DA; }
.sv-ref-svg rect.canli { fill: var(--rec); }
.sv-ref-canli-svg rect { fill: #ECE7E1; }
.sv-ref-canli, .sv-ref-cetvel, .sv-ref-oynatici, .sv-ref-aralik { direction: ltr; }
.sv-ref-canli .sv-ref-svg { height: 52px; }
.sv-ref-cetvel { position: relative; height: 34px; }
.sv-ref-hat, .sv-ref-bant, .sv-ref-dolu { position: absolute; top: 8px; height: 6px; border-radius: 6px; }
.sv-ref-hat { left: 0; right: 0; background: #ECE6DF; }
.sv-ref-bant { background: rgba(242,92,59,.35); }
.sv-ref-dolu { left: 0; width: 0; background: var(--rec); }
.sv-ref-imlec { position: absolute; top: 3px; left: 0; width: 3px; height: 16px; border-radius: 2px; background: var(--sv-ink);
  display: none; }
.sv-ref[data-durum="kayit"] .sv-ref-imlec { display: block; }
.sv-ref-im { position: absolute; top: 19px; transform: translateX(-50%); font-size: .68rem; color: var(--sv-muted);
  font-variant-numeric: tabular-nums; }
.sv-ref-im:first-of-type { transform: none; }
.sv-ref-ileti { margin: 0; padding: 10px 12px; border-radius: 12px; font-size: .85rem; line-height: 1.5; color: #8A2E17;
  background: #FFF1EC; border: 1px solid rgba(242,92,59,.35); }
.sv-ref[data-durum="hazir"] .sv-ref-ileti { display: none; }
.sv-ref-yukleniyor { flex-direction: row !important; align-items: center; justify-content: center; gap: 10px; min-height: 96px;
  font-size: .9rem; font-weight: 600; color: var(--sv-ink-2); }
.sv-ref-donen { width: 18px; height: 18px; border-radius: 50%; border: 2.5px solid #F0D5CC; border-top-color: var(--sv-coral);
  animation: sv-ref-don .8s linear infinite; }
@keyframes sv-ref-don { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .sv-ref-donen { animation: none; } }

/* Hazır kart (sunucu çizer) */
.sv-ref-kart-kap:empty, .sv-ref-kart-kap .html-container:empty { display: none !important; }
.sv-ref-hazir { display: flex; flex-direction: column; gap: 14px; padding: 18px 18px 14px; }
.sv-ref-ust { display: flex; align-items: center; gap: 10px; }
.sv-ref-ic { display: grid; place-items: center; width: 40px; height: 40px; border-radius: 12px; background: #FFF3EE;
  color: var(--sv-coral); flex: none; }
.sv-ref-ad { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.sv-ref-ad b { font-size: .98rem; font-weight: 650; color: var(--sv-ink); overflow-wrap: anywhere; }
.sv-ref-ad span { font-size: .8rem; color: var(--sv-muted); font-variant-numeric: tabular-nums; }
.sv-ref-ibtn { display: grid; place-items: center; width: 36px; height: 36px; padding: 0; border-radius: 50%; flex: none;
  background: #fff; border: 1px solid var(--sv-line-2); color: var(--sv-ink-2); cursor: pointer;
  transition: border-color .15s, color .15s, transform .15s var(--sv-ease); }
.sv-ref-ibtn .sv-ic { width: 17px; height: 17px; }
.sv-ref-ibtn:hover { border-color: var(--sv-ink); color: var(--sv-ink); transform: translateY(-1px); }
.sv-ref-ibtn[data-eylem="kaldir"]:hover { border-color: #D8452A; color: #C23A20; }
.sv-ref-ibtn:focus-visible, .sv-ref-oynat:focus-visible, .sv-ref-mini:focus-visible { outline: 2px solid var(--sv-coral); outline-offset: 2px; }
.sv-ref-rozetler { display: flex; gap: 6px; flex-wrap: wrap; margin-top: -4px; }
.sv-ref-rozet { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px; font-size: .76rem;
  font-weight: 600; background: var(--sv-soft); border: 1px solid var(--sv-line); color: var(--sv-ink-2); white-space: nowrap; }
.sv-ref-rozet .sv-ic { width: 13px; height: 13px; stroke-width: 2.4; }
.sv-ref-rozet.iyi { background: var(--ok-bg); border-color: rgba(31,157,90,.25); color: #146B3C; }
.sv-ref-rozet.uyari { background: var(--warn-bg); border-color: var(--warn-line); color: var(--warn); }
.sv-ref-rozet.kayit { background: #FDECEA; border-color: rgba(229,55,42,.3); color: #B3261B; }
.sv-ref-rozet.kayit::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--rec);
  box-shadow: 0 0 0 4px rgba(229,55,42,.18); animation: sv-ref-yanip .9s ease-in-out infinite alternate; }
@keyframes sv-ref-yanip { to { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .sv-ref-rozet.kayit::before { animation: none; } }
.sv-ref-uyari { display: flex; align-items: flex-start; gap: 8px; margin: -4px 0 0; font-size: .82rem; line-height: 1.45;
  color: #6B3E00; }
.sv-ref-uyari .sv-ic { width: 15px; height: 15px; margin-top: 2px; color: var(--warn); }
.sv-ref-oynatici { display: flex; align-items: center; gap: 12px; padding: 10px 12px; border-radius: 14px;
  background: var(--sv-soft); border: 1px solid var(--sv-line); }
.sv-ref-oynat { display: grid; place-items: center; width: 40px; height: 40px; padding: 0; border: 0; border-radius: 50%;
  background: var(--sv-ink); color: #fff; flex: none; cursor: pointer; }
.sv-ref-oynat .sv-ic { width: 18px; height: 18px; }
.sv-ref-oynat .sv-ic-pause, .sv-ref-oynat[aria-pressed="true"] .sv-ic-play { display: none; }
.sv-ref-oynat[aria-pressed="true"] .sv-ic-pause { display: block; }
.sv-ref-dalga { flex: 1; min-width: 0; cursor: pointer; }
.sv-ref-dalga .sv-ref-svg { height: 44px; }
.sv-ref-zaman { font-size: .78rem; color: var(--sv-muted); font-variant-numeric: tabular-nums; white-space: nowrap; }

/* Kaydın metni (Gradio metin kutusu, kartın içinde) */
.sv-ref .sv-ref-metin { gap: 10px !important; padding: 0 18px 18px !important; }
.sv-ref-metin-alt { align-items: center !important; justify-content: space-between !important; flex-wrap: wrap !important;
  gap: 10px !important; }
.sv-ref-metin-alt > * { flex: 0 1 auto !important; min-width: 0 !important; width: auto !important; }
.sv-ref-metin-alt > .sv-btn { margin-inline-start: auto; }
.sv-ref-metin-alt .sv-fine { margin: 0; }

/* Ses Kütüphanesi'ne ekle satırı */
.sv-ref .sv-ref-kutuphane { gap: 14px !important; padding: 18px !important; background: var(--sv-soft) !important;
  border-top: 1px solid var(--sv-line) !important; border-radius: 0 0 22px 22px !important; }
.sv-ref-kbar { align-items: center !important; justify-content: space-between !important; flex-wrap: wrap !important;
  gap: 12px !important; }
.sv-ref-kbar > * { flex: 0 1 auto !important; min-width: 0 !important; width: auto !important; }
.sv-ref-kbar > .sv-btn { margin-inline-start: auto; }
.sv-ref-kbas { display: flex; align-items: center; gap: 12px; }
.sv-ref-kbas .sv-head-ic { background: #fff; }
.sv-ref-kbas h4 { margin: 0 0 2px; font-size: .98rem; font-weight: 650; color: var(--sv-ink); }
.sv-ref-kbas p { margin: 0; font-size: .84rem; color: var(--sv-muted); }
.sv-ref-kbas.pasif { opacity: .55; }
.sv-btn.sv-ref-ekle { min-height: 46px; padding: 0 18px !important; font-size: .92rem !important; color: var(--sv-ink) !important;
  background: #fff !important; border: 1.5px solid var(--sv-ink) !important; box-shadow: var(--sv-shadow-sm) !important; }
.sv-btn.sv-ref-ekle:hover { background: var(--sv-ink) !important; color: #fff !important; transform: translateY(-1px); }
.sv-btn.sv-ref-ekle[disabled] { opacity: .45; transform: none; background: #fff !important; color: var(--sv-ink) !important;
  border-color: var(--sv-line-2) !important; box-shadow: none !important; }
.sv-ic-lib { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><rect x='4' y='4' width='6.5' height='6.5' rx='1.6'/><rect x='13.5' y='4' width='6.5' height='6.5' rx='1.6'/><rect x='4' y='13.5' width='6.5' height='6.5' rx='1.6'/><path d='M16.75 14v5.5M14 16.75h5.5'/></svg>"); }
.sv-ref-not { display: flex; gap: 10px; align-items: flex-start; padding: 12px 14px; border-radius: 14px; font-size: .88rem;
  line-height: 1.45; background: var(--warn-bg); border: 1px solid var(--warn-line); color: #6B3E00; }
.sv-ref-not .sv-ic { width: 17px; height: 17px; color: var(--warn); margin-top: 1px; }
body.sv-rtl .sv-ref-kayitci, body.sv-rtl .sv-ref-hazir, body.sv-rtl .sv-ref-kbas, body.sv-rtl .sv-ref-not { direction: rtl; }

/* Kütüphane penceresi */
.sv-modal-box.sv-ref-pencere { width: min(560px, 100%) !important; max-height: calc(100vh - 32px); gap: 0 !important;
  padding: 22px 22px 0 !important; }
.sv-ref-pencere .block, .sv-ref-pencere .form { background: transparent !important; border: 0 !important;
  box-shadow: none !important; padding: 0 !important; border-radius: 0 !important; }
.sv-ref-pencere .form, .sv-ref-pencere .sv-ref-form, .sv-ref-pencere .sv-ref-bolum { gap: 16px !important; }
.sv-ref-pencere .sv-ref-form, .sv-ref-pencere .sv-ref-tamam { gap: 16px !important; padding-bottom: 0 !important; }
.sv-ref-pencere [data-testid="block-info"] { display: inline-block; margin-bottom: 8px !important; font-size: .8rem !important;
  font-weight: 600 !important; color: var(--sv-ink-2) !important; }
.sv-ref-pencere textarea, .sv-ref-pencere input[type="text"] { background: var(--sv-soft) !important;
  border: 1px solid var(--sv-line) !important; border-radius: 14px !important; padding: 12px 15px !important;
  font-size: 1rem !important; line-height: 1.5 !important; color: var(--sv-ink) !important; box-shadow: none !important; }
.sv-ref-pencere textarea:focus, .sv-ref-pencere input[type="text"]:focus { outline: none !important; background: #fff !important;
  border-color: rgba(242,92,59,.55) !important; box-shadow: 0 0 0 4px rgba(242,92,59,.12) !important; }
.sv-ref-pencere textarea::placeholder { color: #A89E96 !important; }
.sv-ref-pencere .input-container, .sv-ref-pencere label.container { background: transparent !important; border: 0 !important;
  box-shadow: none !important; }
.sv-ref-iki { flex-wrap: wrap !important; gap: 12px !important; }
.sv-ref-iki > * { flex: 1 1 180px !important; min-width: 0 !important; }
.sv-ref-pencere .sv-modal-actions { position: sticky; bottom: 0; z-index: 60; width: calc(100% + 44px) !important;
  max-width: none !important; margin: 2px -22px 0 !important; padding: 14px 22px 18px !important; background: #fff !important;
  border-top: 1px solid var(--sv-line); border-radius: 0 0 22px 22px; }
.sv-ref-pencere .sv-modal-actions > .sv-btn { flex: 0 0 auto !important; width: auto !important; }
.sv-ref-pencere .sv-btn-primary { min-height: 44px; padding: 0 20px !important; font-size: .92rem !important; }
.sv-ref-pencere .sv-btn-primary.sv-modal-ilk { --ic: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><path d='M7 4.5v15l12.5-7.5z' fill='black'/></svg>"); }
.sv-ref-aralik-kap { display: flex; flex-direction: column; gap: 12px; padding: 30px 12px 10px; border-radius: 14px;
  background: var(--sv-soft); border: 1px solid var(--sv-line); }
.sv-ref-aralik { position: relative; touch-action: none; user-select: none; -webkit-user-select: none; }
.sv-ref-aralik .sv-ref-svg { height: 48px; }
.sv-ref-pencere { --rec: #D9302A; --ok: #1F9D5A; --ok-bg: #EAF7EF; --warn: #A15C00; --warn-bg: #FFF5E0; --warn-line: #F2C46B; }
.sv-ref-aralik [data-tutamak="pencere"] { position: absolute; top: -6px; bottom: -6px; border: 2px solid var(--sv-coral);
  border-radius: 10px; background: rgba(242,92,59,.08); cursor: grab; }
.sv-ref-aralik [data-tutamak="pencere"]:active { cursor: grabbing; }
.sv-ref-tutamak { position: absolute; top: 50%; width: 14px; height: 32px; margin-top: -16px; border-radius: 6px; background: #fff;
  border: 2px solid var(--sv-coral); box-shadow: var(--sv-shadow-sm); cursor: ew-resize; }
.sv-ref-tutamak[data-tutamak="bas"] { left: -8px; }
.sv-ref-tutamak[data-tutamak="son"] { right: -8px; }
.sv-ref-tutamak:focus-visible { outline: 2px solid var(--sv-ink); outline-offset: 2px; }
.sv-ref-aralik-etiket { position: absolute; top: -30px; left: 50%; transform: translateX(-50%); padding: 3px 9px;
  border-radius: 999px; background: var(--sv-coral); color: #fff; font-size: .72rem; font-weight: 700; white-space: nowrap;
  pointer-events: none; }
.sv-ref-bolum-bilgi { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.sv-ref-bolum-bilgi .sv-fine { margin: 0; }
.sv-ref-bolum-bilgi b { font-size: .9rem; font-variant-numeric: tabular-nums; color: var(--sv-ink); }
.sv-ref-mini { display: inline-flex; align-items: center; gap: 7px; min-height: 34px; margin-inline-start: auto; padding: 0 13px;
  border-radius: 999px; border: 1px solid var(--sv-line-2); background: #fff; font: inherit; font-size: .82rem; font-weight: 600;
  color: var(--sv-ink); cursor: pointer; }
.sv-ref-mini .sv-ic { width: 14px; height: 14px; }
.sv-ref-mini:hover { border-color: var(--sv-ink); }
.sv-ref-mini[aria-pressed="true"] { background: var(--sv-ink); color: #fff; border-color: var(--sv-ink); }
.sv-ref-eklendi { display: flex; flex-direction: column; align-items: center; text-align: center; gap: 8px; padding: 8px 6px 4px; }
.sv-ref-eklendi-ic { display: grid; place-items: center; width: 52px; height: 52px; border-radius: 50%; background: #EAF7EF;
  color: #1F9D5A; }
.sv-ref-eklendi-ic .sv-ic { width: 26px; height: 26px; stroke-width: 2.4; }
.sv-ref-eklendi h3 { margin: 4px 0 0; font-size: 1.15rem; font-weight: 650; color: var(--sv-ink); }
.sv-ref-eklendi p { margin: 0; font-size: .95rem; line-height: 1.55; color: var(--sv-ink-2); }
.sv-ref-tamam .sv-modal-actions { justify-content: center !important; }
body.sv-rtl .sv-ref-pencere { direction: rtl; }
"""

_THEME = gr.themes.Base(
    primary_hue="orange",
    neutral_hue="stone",
    font=["Inter", "-apple-system", "BlinkMacSystemFont", "SF Pro Text", "Segoe UI", "Roboto",
          "Helvetica Neue", "Arial", "sans-serif"],
    font_mono=["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
).set(
    body_background_fill="#F4F1EC",
    body_text_color="#17130F",
    color_accent="#F25C3B",
    color_accent_soft="#FFE6DC",
    loader_color="#F25C3B",
    slider_color="#F25C3B",
)

# Tasarım açık renk için kurgulandı; sistem karanlık modda olsa da açık kalsın.
# Üretim olayları gr.Progress(track_tqdm=True) KULLANMAZ: Gradio kütüphanelerin tqdm çubuklarını
# (huggingface_hub'ın "Downloading bytes"/"Reconstructing" baytları, VoxCPM'in adımları) durum
# satırına ham "0/0 B | 0/0 B | 6.4s" olarak basıyordu (1.4.0, model önbellekteyken bile). İlerleme
# yalnız kendi temiz metnimizle verilir (bkz. _modeli_hazirla). Aşağıdaki süpürge ikinci savunmadır:
# yine de sızan ham, teknik ilerleme metnini hangi sınıfı kullanırsa kullansın tarayıp gizler.
# Desen tek kaynaktır (_HAM_ILERLEME); tests/test_app.py örneklerle (ve kendi iletilerimizin
# eşleşmediğini) sınar.
_HAM_ILERLEME = (r"Downloading bytes|Reconstructing|Fetching \d+ files|/\s*\d+\s*steps"
                 r"|\d[\d.]*[kMGT]?/\d[\d.]*[kMGT]?\s*(?:B|it)\b")
# Referans ses kartı (1.4.5, Ses Klonlama › 1). Durum makinesi #sv-ref[data-durum]: bos → mikrofon → kayit →
# hazirlaniyor → hazir (hazır kartı sunucu çizer: ref_check_ui). Yapılanlar:
# - Dosya: kartın "Dosya seç"i ya da karta sürükle-bırak; yalnız WAV/MP3/M4A.
# - Mikrofon: izin istenir (getUserMedia), cihaz adları izin sonrası enumerateDevices'tan gelir; ad gelmezse
#   "Varsayılan mikrofon" / "Mikrofon 2" yazılır. Seçilen cihaz bu bilgisayarda (localStorage) hatırlanır.
#   Kayıt Web Audio ile ham PCM alınıp tarayıcıda 16-bit mono WAV'a çevrilir (Gradio kaydedicisi gibi;
#   sunucuda ikinci dönüştürme yok). En fazla REF_KAYIT_EN_FAZLA sn.
# - Kayıt da dosya da gizli referans bileşenine (.sv-ref-tasiyici, gr.Audio) yerel sunucuya dosya olarak
#   yüklenir: Gradio'nun kendi yükleme yolu (127.0.0.1), aynı .upload olayı. Ses başka yere gitmez.
# - Kaldır / yeniden kayıt gizli komut düğmeleriyle sunucuya iletilir (.sv-ref-komut-*).
# - Hazır kartta dinleme (tek oynatıcı kuralına uyar: _TEK_OYNATICI_JS play()'i sarar), kütüphane
#   penceresinde 20 sn üstü bölüm seçimi (sürükle, ok tuşları) ve Bölümü dinle; seçim gizli metin kutusuna
#   "a-b" (ham kayıt saniyesi) yazılır.
# - Mikrofon önizleme akışı kart görünmez olunca (başka sekme) kapanır, geri gelince yeniden açılır.
# Metinler kaydedicinin data-* özniteliklerindedir (_ref_kaydedici_html). Her dil sayfasının açılış
# betiğinde (_page_js) çalışır.
_REF_JS = r"""
    (() => {
        if (window.__svRef) return;
        window.__svRef = true;
        const N_CANLI = 100;
        const S = {
            durum: 'bos', akis: null, ctx: null, kaynakDugum: null, analiz: null, isleyici: null, kayitta: false,
            parcalar: [], ornek: 0, sr: 48000, canli: new Array(N_CANLI).fill(0), cihazlar: [], cihaz: '',
            etkin: '', istek: 0, bekle: 0, url: null, au: null, raf: 0, seviyeRaf: 0, bolumSon: null,
            yukleme: 0, yuklemeZaman: 0, eskiBelirtec: '', yoksay: new Set(), aralik: null, gizliZaman: 0, uyudu: false,
            menuEtkin: -1,
        };
        try { S.cihaz = localStorage.getItem('sv-mikrofon') || ''; } catch (e) { /* yok */ }
        const kok = () => document.getElementById('sv-ref');
        const kayitci = () => document.querySelector('#sv-ref .sv-ref-kayitci');
        const icinde = (sel) => { const k = kok(); return k ? k.querySelector(sel) : null; };
        const uyu = (ms) => new Promise((r) => setTimeout(r, ms));
        const sn = (x) => (Math.round(x * 10) / 10).toFixed(1);
        const dk = (x) => { const t = Math.max(0, Math.round(x)); return Math.floor(t / 60) + ':' + String(t % 60).padStart(2, '0'); };
        function metin(anahtar, yer) {
            const k = kayitci();
            let s = (k && k.dataset[anahtar]) || '';
            Object.keys(yer || {}).forEach((a) => { s = s.split('{' + a + '}').join(yer[a]); });
            return s;
        }
        function durumYaz(d) {
            S.durum = d;
            const k = kok();
            if (k) k.dataset.durum = d;
            if (d !== 'mikrofon') menuKapat();
        }
        function ileti(anahtar) {
            const e = icinde('.sv-ref-ileti');
            if (!e) return;
            const s = anahtar ? (metin(anahtar) || metin('error')) : '';
            e.textContent = s;
            e.hidden = !s;
        }
        function izinYok() {
            if (!window.pywebview) return 'deniedBrowser';
            return /Mac/i.test(navigator.platform || navigator.userAgent) ? 'deniedMac' : 'deniedWin';
        }
        function neden(e) {
            const n = (e && e.name) || '';
            if (['NotAllowedError', 'SecurityError', 'PermissionDeniedError'].includes(n)) return izinYok();
            if (['NotFoundError', 'DevicesNotFoundError', 'OverconstrainedError'].includes(n)) return 'nodevice';
            if (['NotReadableError', 'TrackStartError', 'AbortError'].includes(n)) return 'busy';
            return 'error';
        }
        // Kayıt sürerken süre iletisi: [üst sınır sn, anahtar, ton] listesinden saniyenin düştüğü satır.
        const kuralSec = (kural, s) => kural.find((k) => s < k[0]) || kural[kural.length - 1];
        function komut(ad) {
            const b = document.querySelector('#sv-ref .sv-ref-komut-' + ad);
            const btn = b && (b.tagName === 'BUTTON' ? b : b.querySelector('button'));
            if (btn) btn.click();
        }
        const kart = () => {
            const c = icinde('.sv-ref-hazir');
            return c && !S.yoksay.has(c.dataset.belirtec) ? c : null;
        };

        // --- Mikrofon: izin, cihazlar, seviye ---------------------------------------------------
        function ctxHazirla() {
            if (!S.ctx) {
                const C = window.AudioContext || window.webkitAudioContext;
                if (!C) return null;
                S.ctx = new C();
            }
            if (S.ctx.state === 'suspended') S.ctx.resume().catch(() => {});
            return S.ctx;
        }
        function akisKapat() {
            cancelAnimationFrame(S.seviyeRaf);
            S.seviyeRaf = 0;
            try { if (S.kaynakDugum) S.kaynakDugum.disconnect(); } catch (e) { /* yok */ }
            S.kaynakDugum = null;
            S.analiz = null;
            if (S.akis) S.akis.getTracks().forEach((t) => t.stop());
            S.akis = null;
            document.querySelectorAll('#sv-ref .sv-ref-seviye i').forEach((i) => i.classList.remove('acik'));
        }
        function gum(id) {
            return navigator.mediaDevices.getUserMedia({ audio: id ? { deviceId: { exact: id } } : true });
        }
        async function akisAc() {
            akisKapat();
            const istek = ++S.istek;
            clearTimeout(S.bekle);
            S.bekle = setTimeout(() => { if (istek === S.istek) ileti('wait'); }, 1500);
            let akis = null, hata = null;
            try {
                akis = await gum(S.cihaz);
            } catch (e) {
                hata = e;
                if (S.cihaz && ['OverconstrainedError', 'NotFoundError'].includes(e && e.name)) {
                    S.cihaz = '';
                    try { akis = await gum(''); hata = null; } catch (e2) { hata = e2; }
                }
            }
            clearTimeout(S.bekle);
            if (istek !== S.istek || !['mikrofon', 'kayit'].includes(S.durum)) {
                if (akis) akis.getTracks().forEach((t) => t.stop());
                return false;
            }
            if (!akis) { ileti(neden(hata)); return false; }
            ileti('');
            S.akis = akis;
            const iz = akis.getAudioTracks()[0];
            const ayar = (iz && iz.getSettings) ? iz.getSettings() : {};
            S.etkin = S.cihaz || ayar.deviceId || '';
            S.etkinAd = (iz && iz.label) || '';
            const ctx = ctxHazirla();
            if (ctx) {
                S.kaynakDugum = ctx.createMediaStreamSource(akis);
                S.analiz = ctx.createAnalyser();
                S.analiz.fftSize = 1024;
                S.kaynakDugum.connect(S.analiz);
                seviyeCiz();
            }
            await listele();
            return true;
        }
        async function listele() {
            let liste = [];
            try {
                liste = (await navigator.mediaDevices.enumerateDevices())
                    .filter((d) => d.kind === 'audioinput' && d.deviceId !== 'communications');
            } catch (e) { /* yok */ }
            S.cihazlar = liste.map((d, i) => ({
                id: d.deviceId || '',
                ad: d.label || (i === 0 || d.deviceId === 'default' ? metin('varsayilan') : metin('numarali', { n: i + 1 })),
            }));
            if (!S.cihazlar.length) S.cihazlar = [{ id: '', ad: S.etkinAd || metin('varsayilan') }];
            if (!S.cihazlar.some((c) => c.id === S.etkin)) {
                const v = S.cihazlar.find((c) => c.id === 'default') || S.cihazlar[0];
                S.etkin = v.id;
            }
            seciciCiz();
        }
        function etkinAd() {
            const c = S.cihazlar.find((x) => x.id === S.etkin);
            return (c && c.ad) || S.etkinAd || metin('varsayilan');
        }
        function seciciCiz() {
            const ad = etkinAd();
            const a = icinde('.sv-ref-secici-kutu .sv-ref-ad');
            if (a) a.textContent = ad;
            const b = icinde('.sv-ref-cihaz .sv-ref-ad');
            if (b) b.textContent = ad;
            const m = icinde('.sv-ref-menu');
            if (!m) return;
            m.textContent = '';
            const tik = '<svg class="sv-ic sv-ref-tik" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
                'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>';
            const mik = '<svg class="sv-ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
                'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/>' +
                '<path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/></svg>';
            S.cihazlar.forEach((c, i) => {
                const li = document.createElement('li');
                li.setAttribute('role', 'option');
                li.id = 'sv-ref-cihaz-' + i;
                li.dataset.i = String(i);
                li.setAttribute('aria-selected', c.id === S.etkin ? 'true' : 'false');
                li.innerHTML = mik + '<span class="sv-ref-ad"></span>' + tik;
                li.querySelector('.sv-ref-ad').textContent = c.ad;
                m.append(li);
            });
        }
        function seviyeCiz() {
            cancelAnimationFrame(S.seviyeRaf);
            const buf = new Float32Array(1024);
            const dongu = () => {
                if (!S.analiz) return;
                S.analiz.getFloatTimeDomainData(buf);
                let t = 0;
                for (let i = 0; i < buf.length; i++) t += buf[i] * buf[i];
                const db = 20 * Math.log10(Math.sqrt(t / buf.length) + 1e-9);
                const acik = Math.max(0, Math.min(14, Math.round((db + 60) / 50 * 14)));
                document.querySelectorAll('#sv-ref .sv-ref-seviye i').forEach((e, i) => e.classList.toggle('acik', i < acik));
                S.seviyeRaf = requestAnimationFrame(dongu);
            };
            S.seviyeRaf = requestAnimationFrame(dongu);
        }
        function menuAcik() { const m = icinde('.sv-ref-menu'); return !!(m && !m.hidden); }
        function menuEtkinYaz(i) {
            const m = icinde('.sv-ref-menu');
            if (!m) return;
            const ogeler = [...m.children];
            if (!ogeler.length) return;
            S.menuEtkin = (i + ogeler.length) % ogeler.length;
            ogeler.forEach((o, j) => o.classList.toggle('etkin', j === S.menuEtkin));
            const k = icinde('.sv-ref-secici-kutu');
            if (k) k.setAttribute('aria-activedescendant', ogeler[S.menuEtkin].id);
            ogeler[S.menuEtkin].scrollIntoView({ block: 'nearest' });
        }
        function menuAc() {
            const m = icinde('.sv-ref-menu'), k = icinde('.sv-ref-secici-kutu');
            if (!m || !k || k.disabled) return;
            m.hidden = false;
            k.setAttribute('aria-expanded', 'true');
            menuEtkinYaz(Math.max(0, S.cihazlar.findIndex((c) => c.id === S.etkin)));
        }
        function menuKapat() {
            const m = icinde('.sv-ref-menu'), k = icinde('.sv-ref-secici-kutu');
            if (m) m.hidden = true;
            if (k) { k.setAttribute('aria-expanded', 'false'); k.removeAttribute('aria-activedescendant'); }
        }
        function cihazSec(i) {
            const c = S.cihazlar[i];
            menuKapat();
            if (!c) return;
            S.cihaz = c.id;
            S.etkin = c.id;
            try { localStorage.setItem('sv-mikrofon', c.id); } catch (e) { /* yok */ }
            seciciCiz();
            akisAc();
        }
        async function mikrofonAc() {
            sesDurdur();
            ileti('');
            durumYaz('mikrofon');
            cetvelCiz(0);
            if (!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)) { ileti('unsupported'); return; }
            ctxHazirla();
            await akisAc();
        }

        // --- Kayıt -------------------------------------------------------------------------------
        function cetvelCiz(saniye) {
            const olcek = parseFloat(metin('cetvel')) || 36;
            const p = Math.min(saniye / olcek, 1) * 100;
            const d = icinde('.sv-ref-dolu'), im = icinde('.sv-ref-imlec');
            if (d) d.style.width = p.toFixed(2) + '%';
            if (im) im.style.left = 'calc(' + p.toFixed(2) + '% - 1.5px)';
        }
        function kayitCiz() {
            const s = S.ornek / S.sr;
            const sayac = icinde('.sv-ref-sayac');
            if (sayac) sayac.textContent = dk(Math.floor(s));
            cetvelCiz(s);
            let kural = [[1e9, 'ok', 'ok']];
            try { kural = JSON.parse(metin('steps')); } catch (e) { /* varsayılan */ }
            const r = kuralSec(kural, s);
            const y = icinde('.sv-ref-sure-yazi');
            if (y) { y.textContent = metin(r[1], { sn: sn(s) }); y.dataset.ton = r[2]; }
            const svg = icinde('.sv-ref-canli-svg');
            if (svg) {
                const rects = svg.querySelectorAll('rect');
                const dolu = Math.min(N_CANLI, Math.ceil(s / (parseFloat(metin('cetvel')) || 36) * N_CANLI));
                rects.forEach((rc, i) => {
                    const h = i < dolu ? Math.max(2, 40 * Math.min(1, Math.sqrt(S.canli[i] || 0))) : 2;
                    rc.setAttribute('height', h.toFixed(1));
                    rc.setAttribute('y', ((40 - h) / 2).toFixed(1));
                    rc.classList.toggle('canli', i < dolu);
                });
            }
        }
        async function baslat() {
            if (S.kayitta) return;
            if (!S.akis && !(await akisAc())) return;
            const ctx = ctxHazirla();
            if (!ctx || !S.kaynakDugum) { ileti('unsupported'); return; }
            if (ctx.state === 'suspended') { try { await ctx.resume(); } catch (e) { /* yok */ } }
            S.sr = ctx.sampleRate;
            S.parcalar = [];
            S.ornek = 0;
            S.canli = new Array(N_CANLI).fill(0);
            const enFazla = parseFloat(metin('enFazla')) || 60;
            const olcek = parseFloat(metin('cetvel')) || 36;
            const isl = ctx.createScriptProcessor(4096, 1, 1);
            isl.onaudioprocess = (ev) => {
                if (!S.kayitta) return;
                const v = ev.inputBuffer.getChannelData(0);
                S.parcalar.push(new Float32Array(v));
                let tepe = 0;
                for (let i = 0; i < v.length; i++) { const a = Math.abs(v[i]); if (a > tepe) tepe = a; }
                const yuva = Math.floor((S.ornek / S.sr) / olcek * N_CANLI);
                if (yuva < N_CANLI) S.canli[yuva] = Math.max(S.canli[yuva] || 0, tepe);
                S.ornek += v.length;
                kayitCiz();
                if (S.ornek / S.sr >= enFazla) setTimeout(() => durdur(true), 0);
            };
            S.kaynakDugum.connect(isl);
            isl.connect(ctx.destination);  // Chromium'da onaudioprocess için gerekli; çıkış sessizdir
            S.isleyici = isl;
            S.kayitta = true;
            ileti('');
            durumYaz('kayit');
            kayitCiz();
            const d = icinde('.sv-ref-yuvarlak.dur');
            if (d) setTimeout(() => d.focus(), 30);
        }
        function wavBayt(parcalar, sr) {
            const n = parcalar.reduce((a, p) => a + p.length, 0);
            const buf = new ArrayBuffer(44 + n * 2);
            const v = new DataView(buf);
            const yaz = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
            yaz(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); yaz(8, 'WAVE'); yaz(12, 'fmt ');
            v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, sr, true);
            v.setUint32(28, sr * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); yaz(36, 'data');
            v.setUint32(40, n * 2, true);
            let o = 44;
            parcalar.forEach((p) => {
                for (let i = 0; i < p.length; i++, o += 2) {
                    const x = Math.max(-1, Math.min(1, p[i]));
                    v.setInt16(o, x < 0 ? x * 0x8000 : x * 0x7FFF, true);
                }
            });
            return buf;
        }
        const wav = (parcalar, sr) => new Blob([wavBayt(parcalar, sr)], { type: 'audio/wav' });
        function durdur(gonder) {
            if (!S.kayitta) return;
            S.kayitta = false;
            try { if (S.kaynakDugum && S.isleyici) S.kaynakDugum.disconnect(S.isleyici); } catch (e) { /* yok */ }
            try { if (S.isleyici) S.isleyici.disconnect(); } catch (e) { /* yok */ }
            if (S.isleyici) S.isleyici.onaudioprocess = null;
            S.isleyici = null;
            const parcalar = S.parcalar;
            S.parcalar = [];
            if (!gonder) {
                durumYaz('mikrofon');
                cetvelCiz(0);
                const b = icinde('.sv-ref-yuvarlak.bas');
                if (b) setTimeout(() => b.focus(), 30);
                return;
            }
            akisKapat();
            const f = new File([wav(parcalar, S.sr)], 'sesver-mikrofon-kaydi.wav', { type: 'audio/wav' });
            yukle(f);
        }

        // --- Yükleme (gizli referans bileşenine) ----------------------------------------------------
        const tasiyiciGirdi = () => document.querySelector('#sv-ref .sv-ref-tasiyici input[type="file"]');
        async function yukle(dosya) {
            if (!/\.(wav|mp3|m4a)$/i.test(dosya.name || '')) { ileti('tur'); return; }
            sesDurdur();
            if (S.url) URL.revokeObjectURL(S.url);
            S.url = URL.createObjectURL(dosya);
            const c = icinde('.sv-ref-hazir');
            S.eskiBelirtec = c ? c.dataset.belirtec : '';
            if (S.eskiBelirtec) S.yoksay.add(S.eskiBelirtec);
            ileti('');
            durumYaz('hazirlaniyor');
            const istek = ++S.yukleme;
            S.yuklemeZaman = Date.now();
            let girdi = tasiyiciGirdi();
            if (!girdi) {
                komut('bosalt');
                for (let i = 0; i < 80 && !(girdi = tasiyiciGirdi()); i++) await uyu(100);
            }
            if (istek !== S.yukleme) return;
            if (!girdi) { durumYaz('bos'); ileti('yuklenemedi'); return; }
            const dt = new DataTransfer();
            dt.items.add(dosya);
            girdi.files = dt.files;
            girdi.dispatchEvent(new Event('change', { bubbles: true }));
            S.yuklemeZaman = Date.now();
        }
        function dosyaSec() {
            const g = icinde('.sv-ref-dosya-girdi');
            if (g) { g.value = ''; g.click(); }
        }

        // --- Oynatıcı ------------------------------------------------------------------------------
        function ses() {
            if (!S.au) {
                S.au = new Audio();
                S.au.preload = 'auto';
                ['play', 'pause', 'ended', 'timeupdate', 'loadedmetadata', 'error'].forEach((e) => S.au.addEventListener(e, oynaticiCiz));
                S.au.addEventListener('play', dongu);
            }
            return S.au;
        }
        function kaynakAdresi() {
            if (S.url) return S.url;
            const a = document.querySelector('#sv-ref .sv-ref-tasiyici a[href*="/gradio_api/file="]');
            return a ? a.href : '';
        }
        function sesDurdur() {
            if (S.au && !S.au.paused) S.au.pause();
            S.bolumSon = null;
        }
        function hazirla(au) {
            const u = kaynakAdresi();
            if (!u) return false;
            if (au.dataset.kaynak !== u) { au.src = u; au.dataset.kaynak = u; }
            return true;
        }
        function oynat() {
            const au = ses();
            if (!au.paused && S.bolumSon === null) { au.pause(); return; }
            if (!hazirla(au)) return;
            S.bolumSon = null;
            if (au.ended) au.currentTime = 0;
            au.play().catch(() => {});
        }
        function bolumDinle() {
            const au = ses();
            if (!au.paused && S.bolumSon !== null) { au.pause(); S.bolumSon = null; oynaticiCiz(); return; }
            if (!hazirla(au) || !S.aralik) return;
            const bas = () => { au.currentTime = S.aralik.a; S.bolumSon = S.aralik.b; au.play().catch(() => {}); };
            if (au.readyState >= 1) bas(); else au.addEventListener('loadedmetadata', bas, { once: true });
            S.bolumSon = S.aralik.b;
        }
        function sure() {
            const c = kart();
            const d = S.au && isFinite(S.au.duration) && S.au.duration > 0 ? S.au.duration : 0;
            return d || (c ? parseFloat(c.dataset.sure) : 0) || 0;
        }
        function dongu() {
            cancelAnimationFrame(S.raf);
            const adim = () => {
                if (!S.au || S.au.paused) return;
                if (S.bolumSon !== null && S.au.currentTime >= S.bolumSon) { S.au.pause(); S.bolumSon = null; }
                oynaticiCiz();
                S.raf = requestAnimationFrame(adim);
            };
            S.raf = requestAnimationFrame(adim);
        }
        function oynaticiCiz() {
            const c = kart();
            const au = S.au;
            const calan = !!(au && !au.paused);
            const t = au ? au.currentTime || 0 : 0;
            const toplam = sure();
            if (c) {
                const b = c.querySelector('.sv-ref-oynat');
                const tam = calan && S.bolumSon === null;
                if (b) {
                    b.setAttribute('aria-pressed', tam ? 'true' : 'false');
                    b.setAttribute('aria-label', metin(tam ? 'duraklat' : 'dinle'));
                }
                const oran = toplam ? Math.min(1, t / toplam) : 0;
                const rects = c.querySelectorAll('.sv-ref-dalga rect');
                rects.forEach((r, i) => r.classList.toggle('ilerle', (i + 0.5) / rects.length <= oran && (calan || t > 0)));
                const z = c.querySelector('.sv-ref-zaman');
                if (z) z.textContent = dk(t) + ' / ' + dk(toplam);
            }
            const m = document.querySelector('.sv-ref-aralik-kap [data-eylem="bolum-dinle"]');
            if (m) m.setAttribute('aria-pressed', calan && S.bolumSon !== null ? 'true' : 'false');
        }
        function atla(ev, el) {
            const au = ses();
            if (!hazirla(au)) return;
            const r = el.getBoundingClientRect();
            const oran = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
            const git = () => { au.currentTime = oran * sure(); oynaticiCiz(); };
            if (au.readyState >= 1) git(); else au.addEventListener('loadedmetadata', git, { once: true });
        }

        // --- Bölüm seçici (kütüphane penceresi, 20 sn üstü) ------------------------------------------
        const aralikKap = () => document.querySelector('.sv-ref-aralik-kap');
        function aralikSinir(k) {
            return { toplam: parseFloat(k.dataset.sure) || 1, lo: parseFloat(k.dataset.bas) || 0,
                hi: parseFloat(k.dataset.son) || 0, enAz: parseFloat(k.dataset.enAz) || 8, enCok: parseFloat(k.dataset.enFazla) || 20 };
        }
        function aralikCiz(k) {
            if (!k || !S.aralik) return;
            const { toplam } = aralikSinir(k);
            const { a, b } = S.aralik;
            const p = k.querySelector('[data-tutamak="pencere"]');
            if (p) { p.style.left = (a / toplam * 100).toFixed(3) + '%'; p.style.width = ((b - a) / toplam * 100).toFixed(3) + '%'; }
            const rects = k.querySelectorAll('.sv-ref-aralik rect');
            rects.forEach((r, i) => { const x = (i + 0.5) / rects.length * toplam; r.classList.toggle('disari', x < a || x > b); });
            const e = k.querySelector('.sv-ref-aralik-etiket');
            if (e) {
                e.textContent = (k.dataset.etiket || '').split('{a}').join(sn(a)).split('{b}').join(sn(b));
                e.style.left = (((a + b) / 2) / toplam * 100).toFixed(3) + '%';
            }
            const d = k.querySelector('.sv-ref-bolum-deger');
            if (d) d.textContent = (k.dataset.deger || '').split('{a}').join(sn(a)).split('{b}').join(sn(b)).split('{uzunluk}').join(sn(b - a));
            k.querySelectorAll('.sv-ref-tutamak').forEach((h) => {
                const bas = h.dataset.tutamak === 'bas';
                h.setAttribute('aria-valuemin', sn(aralikSinir(k).lo));
                h.setAttribute('aria-valuemax', sn(aralikSinir(k).hi));
                h.setAttribute('aria-valuenow', sn(bas ? a : b));
                h.setAttribute('aria-valuetext', sn(bas ? a : b));
            });
        }
        function aralikYaz() {
            const g = document.querySelector('.sv-ref-aralik-girdi textarea, .sv-ref-aralik-girdi input');
            if (!g || !S.aralik) return;
            const v = S.aralik.a.toFixed(1) + '-' + S.aralik.b.toFixed(1);
            if (g.value === v) return;
            g.value = v;
            g.dispatchEvent(new Event('input', { bubbles: true }));
        }
        function aralikKur() {
            const k = aralikKap();
            if (!k) return;
            if (k.dataset.kuruldu === k.dataset.belirtec) return;
            k.dataset.kuruldu = k.dataset.belirtec;
            if (!S.aralik || S.aralik.belirtec !== k.dataset.belirtec) {
                const [a, b] = (k.dataset.ilk || '0-0').split('-').map(parseFloat);
                S.aralik = { a, b, belirtec: k.dataset.belirtec };
            }
            aralikCiz(k);
            aralikYaz();
        }
        const yuvarla = (x) => Math.round(x * 10) / 10;
        // Bölüm sınırı (saf işlev): baş/son tutamağı ya da bütün pencere x saniyeye; [lo, hi] içinde, enAz–enCok sn.
        function aralikSinirla(tur, x, aralik, sinir, bas0) {
            const { lo, hi, enAz, enCok } = sinir;
            let { a, b } = aralik;
            if (tur === 'bas') a = Math.min(Math.max(x, lo, b - enCok), b - enAz);
            else if (tur === 'son') b = Math.max(Math.min(x, hi, a + enCok), a + enAz);
            else {
                const uz = bas0.b - bas0.a;
                a = Math.min(Math.max(bas0.a + x, lo), hi - uz);
                b = a + uz;
            }
            a = yuvarla(a); b = yuvarla(b);
            if (b - a > enCok) b = yuvarla(a + enCok);
            if (b - a < enAz) b = yuvarla(a + enAz);
            return { a, b };
        }
        function aralikTasi(tur, x, k, bas0) {
            const { a, b } = aralikSinirla(tur, x, S.aralik, aralikSinir(k), bas0);
            S.aralik = { a, b, belirtec: S.aralik.belirtec };
            aralikCiz(k);
        }
        let surukle = null;
        document.addEventListener('pointerdown', (ev) => {
            const h = ev.target.closest && ev.target.closest('.sv-ref-aralik [data-tutamak]');
            if (!h || !S.aralik) return;
            const k = h.closest('.sv-ref-aralik-kap'), alan = k.querySelector('.sv-ref-aralik');
            const r = alan.getBoundingClientRect();
            surukle = { tur: h.dataset.tutamak, k, r, x0: ev.clientX, bas0: { a: S.aralik.a, b: S.aralik.b }, id: ev.pointerId };
            try { h.setPointerCapture(ev.pointerId); } catch (e) { /* yok */ }
            if (h.classList.contains('sv-ref-tutamak')) h.focus();  // ok tuşlarıyla ince ayar için
            ev.preventDefault();
            ev.stopPropagation();
        }, true);
        document.addEventListener('pointermove', (ev) => {
            if (!surukle || ev.pointerId !== surukle.id) return;
            const { toplam } = aralikSinir(surukle.k);
            if (surukle.tur === 'pencere') aralikTasi('pencere', (ev.clientX - surukle.x0) / surukle.r.width * toplam, surukle.k, surukle.bas0);
            else aralikTasi(surukle.tur, (ev.clientX - surukle.r.left) / surukle.r.width * toplam, surukle.k);
        }, true);
        const birak = (ev) => { if (surukle && ev.pointerId === surukle.id) { surukle = null; aralikYaz(); } };
        document.addEventListener('pointerup', birak, true);
        document.addEventListener('pointercancel', birak, true);

        // --- Olaylar -------------------------------------------------------------------------------
        document.addEventListener('click', (ev) => {
            const el = ev.target.closest && ev.target.closest('[data-eylem]');
            const kapsam = el && el.closest('#sv-ref, .sv-ref-aralik-kap');
            if (menuAcik() && !(ev.target.closest && ev.target.closest('.sv-ref-secici'))) menuKapat();
            if (!el || !kapsam) {
                const li = ev.target.closest && ev.target.closest('.sv-ref-menu li');
                if (li) cihazSec(parseInt(li.dataset.i, 10));
                return;
            }
            const e = el.dataset.eylem;
            if (e === 'dosya') {
                if (S.durum === 'mikrofon') { S.istek++; akisKapat(); durumYaz('bos'); }
                dosyaSec();
            } else if (e === 'mikrofon') mikrofonAc();
            else if (e === 'menu') { if (menuAcik()) menuKapat(); else menuAc(); }
            else if (e === 'baslat') baslat();
            else if (e === 'durdur') durdur(true);
            else if (e === 'vazgec') durdur(false);
            else if (e === 'oynat') oynat();
            else if (e === 'atla') atla(ev, el);
            else if (e === 'bolum-dinle') bolumDinle();
            else if (e === 'kaldir' || e === 'yeniden') {
                const c = kart();
                const mik = c && c.dataset.kaynak === 'mik';
                if (e === 'yeniden' && !mik) { dosyaSec(); return; }
                sesDurdur();
                if (c) S.yoksay.add(c.dataset.belirtec);
                if (S.url) { URL.revokeObjectURL(S.url); S.url = null; }
                komut(e === 'kaldir' ? 'temizle' : 'bosalt');
                if (e === 'kaldir') { durumYaz('bos'); const k = icinde('[data-eylem="mikrofon"]'); if (k) k.focus(); }
                else mikrofonAc();
            }
        });
        document.addEventListener('change', (ev) => {
            const g = ev.target;
            if (!(g && g.classList && g.classList.contains('sv-ref-dosya-girdi'))) return;
            const f = g.files && g.files[0];
            if (f) yukle(f);
        });
        document.addEventListener('keydown', (ev) => {
            const h = ev.target.closest && ev.target.closest('.sv-ref-tutamak');
            if (h && S.aralik) {
                const k = h.closest('.sv-ref-aralik-kap');
                const adim = ev.shiftKey ? 1 : 0.1;
                const tur = h.dataset.tutamak;
                const simdi = tur === 'bas' ? S.aralik.a : S.aralik.b;
                const { lo, hi } = aralikSinir(k);
                let x = null;
                if (ev.key === 'ArrowLeft' || ev.key === 'ArrowDown') x = simdi - adim;
                else if (ev.key === 'ArrowRight' || ev.key === 'ArrowUp') x = simdi + adim;
                else if (ev.key === 'Home') x = tur === 'bas' ? lo : -1e9;
                else if (ev.key === 'End') x = tur === 'son' ? hi : 1e9;
                if (x !== null) { ev.preventDefault(); aralikTasi(tur, x, k); aralikYaz(); }
                return;
            }
            const kutu = ev.target.closest && ev.target.closest('.sv-ref-secici-kutu');
            if (!kutu) return;
            if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
                ev.preventDefault();
                if (!menuAcik()) menuAc(); else menuEtkinYaz(S.menuEtkin + (ev.key === 'ArrowDown' ? 1 : -1));
            } else if ((ev.key === 'Enter' || ev.key === ' ') && menuAcik()) {
                ev.preventDefault();
                cihazSec(S.menuEtkin);
            } else if (ev.key === 'Escape' && menuAcik()) {
                ev.preventDefault();
                ev.stopPropagation();
                menuKapat();
            }
        }, true);
        const surukleUygun = () => ['bos', 'mikrofon', 'hazir'].includes(S.durum) && !S.kayitta;
        document.addEventListener('dragover', (ev) => {
            const k = kok();
            if (!k || !k.contains(ev.target) || !surukleUygun()) return;
            ev.preventDefault();
            k.classList.add('sv-ref-surukle');
        });
        document.addEventListener('dragleave', (ev) => {
            const k = kok();
            if (k && (!ev.relatedTarget || !k.contains(ev.relatedTarget))) k.classList.remove('sv-ref-surukle');
        });
        document.addEventListener('drop', (ev) => {
            const k = kok();
            if (!k || !k.contains(ev.target)) return;
            ev.preventDefault();
            k.classList.remove('sv-ref-surukle');
            if (!surukleUygun()) return;
            const f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
            if (!f) return;
            if (S.durum === 'mikrofon') { S.istek++; akisKapat(); }
            yukle(f);
        });

        // --- Gözcü: sunucu kartı geldi / gitti, görünürlük ---------------------------------------
        function tara() {
            const k = kok();
            if (!k) return;
            if (!k.dataset.durum) k.dataset.durum = S.durum;
            const c = kart();
            if (c && !S.kayitta && S.durum !== 'hazir' && S.durum !== 'mikrofon') {
                S.yoksay.delete(S.eskiBelirtec);
                durumYaz('hazir');
                oynaticiCiz();
            } else if (!c && S.durum === 'hazir') {
                durumYaz('bos');
            }
            if (S.durum === 'hazirlaniyor' && Date.now() - S.yuklemeZaman > 60000) { durumYaz('bos'); ileti('yuklenemedi'); }
            aralikKur();
            // Kart görünmüyorsa (başka sekme) mikrofon önizlemesi kapanır; geri gelince yeniden açılır.
            const gorunur = !!k.offsetParent;
            if (!gorunur && S.akis && !S.kayitta) {
                if (!S.gizliZaman) S.gizliZaman = Date.now();
                else if (Date.now() - S.gizliZaman > 1000) { akisKapat(); S.uyudu = true; }
            } else if (gorunur) {
                S.gizliZaman = 0;
                if (S.uyudu && S.durum === 'mikrofon') { S.uyudu = false; akisAc(); }
            }
        }
        setInterval(tara, 250);
        tara();
        // Saf yardımcılar (testler node ile çağırır: tests/test_mikrofon_kaydi.py).
        window.__svRefAraclar = { neden, kuralSec, wavBayt, aralikSinirla, sn, dk };
    })();
"""
# Bu sesle seslendir (kütüphane penceresi): Ses Kütüphanesi açılınca seçili kart görünür, metin kutusuna geçilir.
_SESLENDIR_JS = """() => {
    setTimeout(() => {
        const c = document.querySelector('.sv-vcard.is-selected');
        if (c) c.scrollIntoView({ block: 'center', behavior: 'smooth' });
        const m = document.querySelector('.sv-lang-hint textarea');
        if (m && m.offsetParent) setTimeout(() => m.focus({ preventScroll: true }), 400);
    }, 250);
}"""
# Tek oynatıcı (1.4.3): bir ses çalmaya başlayınca sayfada çalan öteki ses duraklar (adaylar, üretilen ve
# efektli ses, örnekler, klon, Hızlı Mod, kuyruk). Gradio'nun dalga oynatıcısı <audio> öğesini sayfaya
# eklemeden kullanır; onun "play" olayı belgeye ulaşmaz. Bu yüzden play() sarılır; sayfadaki öğeler için
# belge düzeyinde "play" de dinlenir. Duraklatılan öğe kendi oynatıcısında "duraklat" durumuna geçer.
# Her dil sayfasının açılış betiğinde (_page_js) çalışır.
_TEK_OYNATICI_JS = """
    (() => {
        const proto = HTMLMediaElement.prototype;
        if (proto.__svTek) return;
        proto.__svTek = true;
        const calan = new Set();
        function tek(el) {
            calan.forEach((o) => {
                if (o === el) return;
                calan.delete(o);
                if (!o.paused) o.pause();
            });
            calan.add(el);
        }
        const play = proto.play;
        proto.play = function () {
            tek(this);
            return play.apply(this, arguments);
        };
        document.addEventListener('play', (ev) => {
            if (ev.target instanceof HTMLMediaElement) tek(ev.target);
        }, true);
    })();
"""
# Sekme geçişi (1.4.4): üst sekmelerdeki koyu seçim kutusu yeni sekmeye kayarak geçer. Kutu sekme
# listesinin içinde tek bir öğedir (.sv-tab-ink), seçili sekmenin konumuna/boyutuna taşınır (fiziksel
# offsetLeft: sağdan sola sayfada da doğru yöne). Hareket azaltma açıkken anında. Kutu yoksa (betik
# çalışmadıysa) eski görünüm (.selected arka planı) kalır. Gizli sekmeler (Kuyruk/Ayarlar) seçilince
# kutu söner; sağ üstteki giriş koyu görünür.
_SEKME_JS = """
    (() => {
        if (window.__svSekme) return;
        window.__svSekme = true;
        const still = () => !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        let list = null, ink = null, gozcu = null, boy = null;
        function yerlestir(anim) {
            if (!list || !list.isConnected) return;
            if (!ink || ink.parentNode !== list) {
                ink = document.createElement('span');
                ink.className = 'sv-tab-ink';
                ink.setAttribute('aria-hidden', 'true');
                list.append(ink);  // sonda: sekmelerin :nth-child simge kuralları kaymasın
                list.classList.add('sv-has-ink');
                anim = false;
            }
            const sel = list.querySelector('[role="tab"][aria-selected="true"], [role="tab"].selected');
            if (!sel || !sel.getClientRects().length) { ink.style.opacity = '0'; return; }
            const gecis = anim && !still() && ink.style.opacity !== '0';
            ink.style.transition = gecis ? '' : 'none';
            ink.style.opacity = '1';
            ink.style.width = sel.offsetWidth + 'px';
            ink.style.height = sel.offsetHeight + 'px';
            ink.style.transform = 'translate(' + sel.offsetLeft + 'px, ' + sel.offsetTop + 'px)';
            if (!gecis) { void ink.offsetWidth; ink.style.transition = ''; }
        }
        function bagla() {
            const l = document.querySelector('#sv-tabs > .tab-wrapper [role="tablist"]');
            if (!l || l === list) { if (list) yerlestir(false); return; }
            list = l;
            if (gozcu) gozcu.disconnect();
            gozcu = new MutationObserver(() => yerlestir(true));
            gozcu.observe(list, { subtree: true, attributes: true, attributeFilter: ['class', 'aria-selected'] });
            if (window.ResizeObserver) {
                if (boy) boy.disconnect();
                boy = new ResizeObserver(() => yerlestir(false));
                boy.observe(list);
            }
            yerlestir(false);
        }
        setInterval(bagla, 500);
        bagla();
    })();
"""
# Açılış şeridindeki "Şimdi güncelle" (1.4.5): Ayarlar'ı açar ve Güncellemeler kartındaki asıl düğmeye
# basar (akış, ilerleme ve onay penceresi tek yerde: Ayarlar → Güncellemeler). Sekmeler tembel çizildiği
# için düğme görünene kadar kısa aralıkla denenir.
_GUNCELLE_JS = """
    (() => {
        if (window.__svGuncelle) return;
        window.__svGuncelle = true;
        document.addEventListener('click', (ev) => {
            const d = ev.target.closest && ev.target.closest('[data-sv-guncelle]');
            if (!d) return;
            ev.preventDefault();
            const ayar = document.querySelector('button.sv-top-ayarlar, .sv-top-ayarlar button');
            if (ayar) ayar.click();
            let n = 0;
            const dene = () => {
                const g = document.getElementById('sv-update-go');
                const b = g && (g.tagName === 'BUTTON' ? g : g.querySelector('button'));
                if (b && b.getClientRects().length && !b.disabled) {
                    b.scrollIntoView({block: 'center'});
                    b.click();
                    return;
                }
                if (++n < 40) setTimeout(dene, 100);
            };
            setTimeout(dene, 150);
        });
    })();
"""
# Onay pencereleri (1.4.4; bkz. _onay_penceresi): görünür .sv-modal'a dialog rolü, ilk odak güvenli
# düğmede (Vazgeç), Tab pencerede döner, Esc ve arka plana tıklama Vazgeç'e basar; kapanınca odak açan
# öğeye (yoksa sayfaya) döner. Sayfa kaydırması pencere açıkken kilitli.
_MODAL_JS = """
    (() => {
        if (window.__svModal) return;
        window.__svModal = true;
        let acik = null, onceki = null, sonOdak = null;
        const odak = (m) => [...m.querySelectorAll('button, [href], input, textarea, select, [tabindex]')]
            .filter((e) => !e.disabled && e.tabIndex >= 0 && e.getClientRects().length);
        const vazgec = (m) => m.querySelector('.sv-modal-cancel button, button.sv-modal-cancel, .sv-modal-cancel');
        // İlk odak: formda ilk alan / sonuç hâlinde ana düğme (.sv-modal-ilk), yoksa güvenli düğme (Vazgeç).
        const ilkOdak = (m) => [...m.querySelectorAll('.sv-modal-ilk input, .sv-modal-ilk textarea, button.sv-modal-ilk, .sv-modal-ilk button')]
            .find((e) => !e.disabled && e.getClientRects().length) || vazgec(m) || odak(m)[0];
        function tara() {
            const m = [...document.querySelectorAll('.sv-modal')].find((e) => e.getClientRects().length);
            if (m && m === acik && sonOdak && (!sonOdak.isConnected || !sonOdak.getClientRects().length)
                && !m.contains(document.activeElement)) {
                // Odaktaki öğe pencereden kalktı (ör. form → "eklendi" hâli); odak kaybolmasın.
                sonOdak = null;
                const ilk = ilkOdak(m);
                if (ilk) ilk.focus();
            } else if (m && m !== acik) {
                acik = m;
                onceki = document.activeElement;
                m.setAttribute('role', 'dialog');
                m.setAttribute('aria-modal', 'true');
                const metin = m.querySelector('.sv-modal-text, .sv-head h3');
                if (metin) {
                    metin.id = metin.id || 'sv-modal-' + Math.random().toString(36).slice(2, 9);
                    m.setAttribute('aria-labelledby', metin.id);
                }
                document.documentElement.classList.add('sv-modal-open');
                setTimeout(() => { const ilk = ilkOdak(m); if (ilk) ilk.focus(); }, 40);
            } else if (!m && acik) {
                acik = null;
                document.documentElement.classList.remove('sv-modal-open');
                if (onceki && onceki.isConnected && onceki.getClientRects().length) onceki.focus();
                onceki = null;
            }
        }
        setInterval(tara, 100);
        document.addEventListener('keydown', (ev) => {
            if (!acik) return;
            if (ev.key === 'Escape') {
                ev.preventDefault();
                ev.stopPropagation();
                const c = vazgec(acik);
                if (c) c.click();
                return;
            }
            if (ev.key !== 'Tab') return;
            const f = odak(acik);
            if (!f.length) return;
            const i = f.indexOf(document.activeElement);
            if (ev.shiftKey && i <= 0) { ev.preventDefault(); f[f.length - 1].focus(); }
            else if (!ev.shiftKey && (i === -1 || i === f.length - 1)) { ev.preventDefault(); f[0].focus(); }
        }, true);
        document.addEventListener('focusin', (ev) => {
            if (acik && acik.contains(ev.target)) sonOdak = ev.target;
            if (!acik || acik.contains(ev.target) || ev.target.closest('.toast-wrap, [data-testid="toast-body"]')) return;
            const f = odak(acik);
            if (f.length) f[0].focus();
        }, true);
        document.addEventListener('mousedown', (ev) => {
            if (acik && ev.target === acik) { const c = vazgec(acik); if (c) c.click(); }
        }, true);
    })();
"""
# Seed alanları (1.4.4; Ses Oluştur adayları + Hızlı Mod): yalnız rakam yazılır (Arapça-Hint rakamları
# Latin'e çevrilir), 0'ın altı yazılamaz (eksi işareti girmez), üst sınırı (SEED_EN_FAZLA) aşan tuş/yapıştırma
# geri alınır. Boş bırakmak serbesttir (Hızlı Mod: rastgele). Sunucu yine denetler (seed_coz).
_SEED_JS = """
    (() => {
        if (window.__svSeed) return;
        window.__svSeed = true;
        const EN = %d;
        const alan = (e) => !!(e && e.matches && e.matches('.sv-seed-alan input, .sv-seed-alan textarea'));
        const latin = (s) => s.replace(/[\\u0660-\\u0669]/g, (d) => String(d.charCodeAt(0) - 0x660))
            .replace(/[\\u06F0-\\u06F9]/g, (d) => String(d.charCodeAt(0) - 0x6F0));
        document.addEventListener('focusin', (ev) => {
            const e = ev.target;
            if (!alan(e)) return;
            e.setAttribute('inputmode', 'numeric');
            e.setAttribute('autocomplete', 'off');
            if (e.dataset.svSon === undefined) e.dataset.svSon = e.value;
        }, true);
        document.addEventListener('input', (ev) => {
            const e = ev.target;
            if (!alan(e)) return;
            let v = latin(e.value).replace(/[^0-9]+/g, '');
            if (v.length > 1) v = v.replace(/^0+(?=[0-9])/, '');
            if (v !== '' && (v.length > String(EN).length || Number(v) > EN)) v = e.dataset.svSon || '';
            if (v !== e.value) {
                const p = Math.max(0, (e.selectionStart || 0) - (e.value.length - v.length));
                e.value = v;
                try { e.setSelectionRange(p, p); } catch (x) { /* yok */ }
            }
            e.dataset.svSon = v;
        }, true);
    })();
""" % SEED_EN_FAZLA
_JS = """() => {
    document.querySelectorAll('.dark').forEach((el) => el.classList.remove('dark'));
    const raw = new RegExp(%s);
    function sweep() {
        document.querySelectorAll('body *').forEach((el) => {
            const t = el.textContent || '';
            if (t.length < 300 && raw.test(t)) {
                const childMatch = [...el.children].some((c) => raw.test(c.textContent || ''));
                if (!childMatch) el.style.display = 'none';
            }
        });
    }
    new MutationObserver(sweep).observe(document.body, { childList: true, subtree: true, characterData: true });
    setInterval(sweep, 150);
}""" % json.dumps(_HAM_ILERLEME)


def _frame_bar(chips):
    inner = "".join(f'<span class="sv-chip">{c}</span>' for c in chips)
    return _html(f'<div class="sv-frame-bar"><div class="sv-chips">{inner}</div>'
                 f'<span class="sv-chip sv-chip-dark">{_svg(_IC_LOCK)}{t("Yerel")}</span></div>')


_IC_SPEAK = ('<path d="M4 9.5v5M8 7v10M12 4.5v15"/><path d="M16 8.5a5 5 0 0 1 0 7M18.6 6a8.5 8.5 0 0 1 0 12"/>')
_IC_PLAY_FILL = '<path d="M8.5 5.8v12.4a.8.8 0 0 0 1.2.7l10-6.2a.8.8 0 0 0 0-1.4l-10-6.2a.8.8 0 0 0-1.2.7z" fill="currentColor" stroke="none"/>'
_IC_STOP_FILL = '<rect x="6.5" y="6.5" width="11" height="11" rx="2.2" fill="currentColor" stroke="none"/>'
_IC_TRASH = ('<path d="M4.5 7h15M10 11v6M14 11v6"/><path d="M6.5 7l.9 11.2A2 2 0 0 0 9.4 20h5.2a2 2 0 0 0 2-1.8L17.5 7"/>'
             '<path d="M9.5 7V5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v2"/>')

# --- Okuma dili (1.4.4) -----------------------------------------------------------------------
# VoxCPM2 30 dili metinden kendisi tanır, dil etiketi gerekmez (OpenBMB/VoxCPM README: "30-Language
# Multilingual ... no language tag needed"; Türkçe dahil). Bu yüzden okuma dili modele GİTMEZ ve
# üretimi değiştirmez; yazmaya yardım eder: çevirisi olan dillerde (arayüzün 11 dili) örnek metin ve
# metin kutusu ipucu o dilde, sağdan sola yazılan dillerde (Arapça, İbranice) kutu sağdan başlar ve
# Türkçe dışında yalnız Türkçe okuyan Hızlı Mod'un durumu söylenir. Arayüz dilinden (sağ üstteki
# seçici) ayrıdır; varsayılanı sayfanın dilidir. Liste README'deki 30 dildir (adlar kendi dillerinde).
OKUMA_DILLERI = {
    "tr": "Türkçe", "ar": "العربية", "da": "Dansk", "de": "Deutsch", "el": "Ελληνικά", "en": "English",
    "es": "Español", "fi": "Suomi", "fr": "Français", "he": "עברית", "hi": "हिन्दी", "id": "Bahasa Indonesia",
    "it": "Italiano", "ja": "日本語", "km": "ខ្មែរ", "ko": "한국어", "lo": "ລາວ", "ms": "Bahasa Melayu",
    "my": "မြန်မာ", "nl": "Nederlands", "no": "Norsk", "pl": "Polski", "pt": "Português", "ru": "Русский",
    "sv": "Svenska", "sw": "Kiswahili", "th": "ไทย", "tl": "Tagalog", "vi": "Tiếng Việt", "zh": "中文",
}
OKUMA_SAGDAN_SOLA = ("ar", "he")


def _metin_ipucu(dil):
    """Metin kutusu ipucu, okuma dilinde (çevirisi olan dillerde)."""
    return t("Seslendirilecek metni buraya yazın…", dil)


def _okuma_secenekleri():
    """Türkçe başta; sonra Latin alfabeli adlar, sonra diğer yazılar (kendi içinde alfabetik)."""
    def anahtar(item):
        ad = item[1]
        return (ord(ad[0]) > 0x24F, vlib.fold(ad) if ord(ad[0]) <= 0x24F else ad)
    rest = sorted(((k, v) for k, v in OKUMA_DILLERI.items() if k != "tr"), key=anahtar)
    return [(OKUMA_DILLERI["tr"], "tr")] + [(v, k) for k, v in rest]


def _okuma_varsayilan(lang):
    return lang if lang in OKUMA_DILLERI else "tr"


def okuma_dili_ui(kod, text, lang):
    """Okuma dili değişti: (metin kutusu güncellemesi, not). Metin yalnız boşsa ya da bir dilin örnek
    metniyse o dilin örneğiyle değişir; kullanıcının yazdığına dokunulmaz."""
    kod = kod if kod in OKUMA_DILLERI else "tr"
    ornekler = {t(_SAMPLE_TEXT, dil) for dil in i18n.LANGUAGES} | {""}
    yeni = {"rtl": kod in OKUMA_SAGDAN_SOLA,
            "placeholder": _metin_ipucu(kod if kod in i18n.LANGUAGES else lang)}
    if kod in i18n.LANGUAGES and (text or "").strip() in ornekler:
        yeni["value"] = t(_SAMPLE_TEXT, kod)
    note = "" if kod == "tr" else t("Hızlı Mod yalnız Türkçe okur.", lang)
    return gr.update(**yeni), note


# --- Ses kartları (1.4.4) ----------------------------------------------------------------------
# Kartın tamamı seçim düğmesidir (fare, dokunma, klavye: Tab + Enter/Boşluk); "Seç" ve "Kopyala" yok.
# Sağ üstte yalnız oynat simgesi (çalarken durdur); örnek tarayıcıda çalar, sayfadaki tek oynatıcı
# kuralına (_TEK_OYNATICI_JS) uyar. Kendi seslerinde çöp kutusu silme onay penceresini açar.
def _dosya_adresi(path):
    """Gradio'nun izinli dosya yolu (allowed_paths: voices/hazir, voices/seslerim); kök _KART_JS'te eklenir."""
    return "/gradio_api/file=" + quote(str(path))


def _card_html(voice, selected=False):
    # Hazır seslerin meta verisi Türkçe yazılmıştır; arayüz diline çevrilir (kendi sesleriniz olduğu gibi kalır).
    tr_ = t if voice.get("hazir") or voice.get("id") == RANDOM_VOICE else (lambda s: s)
    ad = _voice_name(voice)
    vid = escape(voice["id"])
    pick = (f'<button type="button" class="sv-vpick" data-act="sec" data-id="{vid}" '
            f'aria-pressed="{"true" if selected else "false"}">'
            f'<span class="sv-cat">{escape(tr_(voice["kategori"] or "Genel"))}</span>'
            f'<span class="sv-vname">{escape(ad)}</span>'
            f'<span class="sv-vdesc">{escape(tr_(voice["aciklama"] or ""))}</span></button>')
    tools = []
    if voice.get("ornek"):
        dinle, durdur = t("Örneği dinle: {ad}", ad=ad), t("Örneği durdur: {ad}", ad=ad)
        tools.append(f'<button type="button" class="sv-vbtn sv-vplay" data-act="dinle" '
                     f'data-src="{escape(_dosya_adresi(voice["ornek"]))}" aria-pressed="false" '
                     f'aria-label="{escape(dinle)}" title="{escape(dinle)}" data-label-play="{escape(dinle)}" '
                     f'data-label-stop="{escape(durdur)}">{_svg(_IC_PLAY_FILL, "sv-ic sv-ic-play")}'
                     f'{_svg(_IC_STOP_FILL, "sv-ic sv-ic-stop")}</button>')
    if not voice.get("hazir") and voice.get("id") != RANDOM_VOICE:
        sil = t("Sil: {ad}", ad=ad)
        tools.append(f'<button type="button" class="sv-vbtn sv-vdel" data-act="sil" data-id="{vid}" '
                     f'aria-label="{escape(sil)}" title="{escape(sil)}">{_svg(_IC_TRASH)}</button>')
    return (f'<div class="sv-vcard{" is-selected" if selected else ""}" data-id="{vid}">{pick}'
            f'<div class="sv-vtools">{"".join(tools)}</div></div>')


def _cards_html(items, current):
    """Ses kartlarının tamamı (Hazır sesler | Seslerim). Seçim/silme tıklamaları _KART_JS → kart_komut_ui."""
    hazir = [_RANDOM_CARD] + [v for v in items or [] if v["hazir"]]
    mine = [v for v in items or [] if not v["hazir"]]
    parts = []
    for title, group in ((t("Hazır sesler"), hazir), (t("Seslerim"), mine)):
        parts.append(f'<div class="sv-group-title">{title}<span>{len(group)}</span></div>')
        if not group:
            parts.append('<p class="sv-empty">' + t("Henüz kayıtlı sesiniz yok. “Ses Oluştur” sekmesinden "
                                                    "seçimlerle tarif edin ya da “Ses Klonlama”da kendi kaydınızı "
                                                    "kütüphaneye ekleyin.") + "</p>")
            continue
        parts.append('<div class="sv-vgrid">' + "".join(_card_html(v, v["id"] == current) for v in group) + "</div>")
    return '<div class="sv-cards-in">' + "".join(parts) + "</div>"


def kart_komut_ui(emotion, text, evt: gr.EventData):
    """Kart tıklaması (_KART_JS olay verisi: act, id). Çıktılar: seçili ses, kip açıklaması, efekt
    düğmeleri, oda, silinecek ses, silme onay penceresi, onay metni."""
    data = getattr(evt, "_data", None) or {}
    act, vid = str(data.get("act") or ""), str(data.get("id") or "")
    keep = gr.update()
    if act == "sec" and (vid == RANDOM_VOICE or vlib.get_voice(vid)):
        return (*select_voice_ui(vid, emotion, text), keep, keep, keep)
    if act == "sil":
        voice = vlib.get_voice(vid)
        if voice and not voice["hazir"]:
            return (keep, keep, keep, keep, vid, gr.update(visible=True),
                    t("**{ad}** silinsin mi? Bu işlem geri alınamaz.", ad=escape(voice["ad"])))
    return (keep,) * 7


# Kart ızgarası (gr.HTML js_on_load): olay yetkilendirme kökte; Gradio yeniden çizimi DOM'u yerinde
# yamaladığı için (aynı düğümler) dinleyiciler kalır. Seçim anında görünür (sunucu cevabını beklemez).
_KART_JS = """
const kok = () => ((window.gradio_config && window.gradio_config.root) || location.origin).replace(/\\/$/, '');
let au = null, calan = null;
function durum() {
  element.querySelectorAll('.sv-vplay').forEach((b) => {
    const on = !!(au && !au.paused && calan === b.dataset.src);
    b.classList.toggle('is-playing', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
    const ad = on ? b.dataset.labelStop : b.dataset.labelPlay;
    b.setAttribute('aria-label', ad);
    b.setAttribute('title', ad);
  });
}
function dinle(b) {
  if (!au) {
    au = new Audio();
    au.preload = 'none';
    ['play', 'pause', 'ended', 'error'].forEach((e) => au.addEventListener(e, durum));
  }
  if (calan === b.dataset.src && !au.paused) {
    au.pause();
    au.currentTime = 0;
    calan = null;
    durum();
    return;
  }
  calan = b.dataset.src;
  au.src = kok() + b.dataset.src;
  au.play().catch(() => { calan = null; durum(); });
  durum();
}
element.addEventListener('click', (ev) => {
  const b = ev.target.closest('[data-act]');
  if (!b || !element.contains(b)) return;
  ev.preventDefault();
  const act = b.dataset.act;
  if (act === 'dinle') { dinle(b); return; }
  if (act === 'sec') {
    if (b.getAttribute('aria-pressed') === 'true') return;
    element.querySelectorAll('.sv-vcard').forEach((c) => c.classList.toggle('is-selected', c.dataset.id === b.dataset.id));
    element.querySelectorAll('.sv-vpick').forEach((p) => p.setAttribute('aria-pressed', p.dataset.id === b.dataset.id ? 'true' : 'false'));
  }
  trigger('click', { act: act, id: b.dataset.id });
});
watch('value', durum);
"""


# --- Efekt düğmeleri (1.4.4) -------------------------------------------------------------------
# Fiziksel cihazlardaki döner ses düğmesi: ~%85'lik yay (306°, boşluk altta). Değer 0-100, adım 5;
# 0 = efekt uygulanmaz. Fare/dokunma: düğmeyi çevirir gibi sürükle (ya da yaya tıkla), tekerlek,
# klavye (oklar, PageUp/PageDown, Home/End), çift tıklama 0'a döndürür. Ekran okuyucu: role="slider".
# Şablon gr.HTML'in ${...} ifadeleriyle tarayıcıda değerden çizilir; JS sürüklerken DOM'u doğrudan
# günceller, bırakınca props.value'yu yazar (Gradio "change" olayı → apply_effects_ui).
FX_YAY = 306
_FX_YOL = "M 31.84 85.64 A 40 40 0 1 1 68.16 85.64"  # merkez (50,50), r=40, -153°..+153° (üstten saat yönü)


def _js_template_text(s):
    """Çevrilmiş metni şablon içine güvenle koy (HTML kaçışı + JS şablon dizgisi karakterleri)."""
    return escape(s).replace("\\", "&#92;").replace("`", "&#96;").replace("$", "&#36;")


def _fx_knobs_template():
    parts = []
    for key, label in fx.EFFECTS.items():
        ad = _js_template_text(t(label))
        v = "(+((value || {})." + key + ") || 0)"
        parts.append(
            f'<div class="sv-knob${{{v} > 0 ? \' is-on\' : \'\'}}" data-key="{key}">'
            f'<div class="sv-knob-dial" role="slider" tabindex="0" aria-label="{ad}" aria-valuemin="0" '
            f'aria-valuemax="100" aria-valuenow="${{{v}}}" aria-valuetext="${{{v}}}" style="--v: ${{{v}}}">'
            f'<svg viewBox="0 0 100 100" aria-hidden="true" focusable="false">'
            f'<path class="sv-knob-track" d="{_FX_YOL}" pathLength="100"/>'
            f'<path class="sv-knob-fill" d="{_FX_YOL}" pathLength="100" '
            f'style="stroke-dasharray: ${{{v}}} 100; stroke-opacity: ${{{v} > 0 ? 1 : 0}}"/></svg>'
            f'<span class="sv-knob-cap"><i></i></span>'
            f'<span class="sv-knob-val" aria-hidden="true">${{{v}}}</span></div>'
            f'<span class="sv-knob-label" aria-hidden="true">{ad}</span></div>')
    return '<div class="sv-knob-grid">' + "".join(parts) + "</div>"


_KNOB_JS = """
const ADIM = 5, YAY = %d;
const sinir = (v) => Math.max(0, Math.min(100, Math.round(v / ADIM) * ADIM));
const deger = (k) => parseInt(k.querySelector('.sv-knob-dial').getAttribute('aria-valuenow'), 10) || 0;
let bekleyen = {}, zaman = 0, teker = 0;
function goster(k, v) {
  const d = k.querySelector('.sv-knob-dial');
  d.style.setProperty('--v', v);
  d.setAttribute('aria-valuenow', v);
  d.setAttribute('aria-valuetext', String(v));
  k.querySelector('.sv-knob-val').textContent = v;
  const f = k.querySelector('.sv-knob-fill');
  f.style.strokeDasharray = v + ' 100';
  f.style.strokeOpacity = v > 0 ? 1 : 0;
  k.classList.toggle('is-on', v > 0);
}
function isle() {
  clearTimeout(zaman);
  zaman = 0;
  if (!Object.keys(bekleyen).length) return;
  props.value = Object.assign({}, props.value || {}, bekleyen);
  bekleyen = {};
}
function ayarla(k, v, hemen) {
  v = sinir(v);
  if (v !== deger(k)) {
    goster(k, v);
    bekleyen[k.dataset.key] = v;
  }
  clearTimeout(zaman);
  if (hemen) isle(); else zaman = setTimeout(isle, 450);
}
function acidan(d, e, onceki) {
  const r = d.getBoundingClientRect();
  const a = Math.atan2(e.clientX - (r.left + r.width / 2), (r.top + r.height / 2) - e.clientY) * 180 / Math.PI;
  if (Math.abs(a) > YAY / 2) return onceki > 50 ? 100 : 0;  // alttaki boşluk: yakın uçta kal
  return (a + YAY / 2) / YAY * 100;
}
element.addEventListener('pointerdown', (ev) => {
  const d = ev.target.closest('.sv-knob-dial');
  if (!d || ev.button > 0) return;
  ev.preventDefault();
  d.focus();
  const k = d.closest('.sv-knob');
  k.classList.add('is-drag');
  try { d.setPointerCapture(ev.pointerId); } catch (e) { /* yok */ }
  ayarla(k, acidan(d, ev, deger(k)), false);
  clearTimeout(zaman);
  const move = (e) => { ayarla(k, acidan(d, e, deger(k)), false); clearTimeout(zaman); };
  const up = () => {
    d.removeEventListener('pointermove', move);
    d.removeEventListener('pointerup', up);
    d.removeEventListener('pointercancel', up);
    k.classList.remove('is-drag');
    isle();
  };
  d.addEventListener('pointermove', move);
  d.addEventListener('pointerup', up);
  d.addEventListener('pointercancel', up);
});
element.addEventListener('keydown', (ev) => {
  const d = ev.target.closest('.sv-knob-dial');
  if (!d) return;
  const k = d.closest('.sv-knob'), v = deger(k);
  const rtl = getComputedStyle(d).direction === 'rtl';
  const adim = { ArrowUp: ADIM, ArrowDown: -ADIM, ArrowRight: rtl ? -ADIM : ADIM, ArrowLeft: rtl ? ADIM : -ADIM,
                 PageUp: 20, PageDown: -20 }[ev.key];
  let n = adim === undefined ? null : v + adim;
  if (ev.key === 'Home') n = 0;
  if (ev.key === 'End') n = 100;
  if (n === null) return;
  ev.preventDefault();
  ayarla(k, n, false);
});
element.addEventListener('wheel', (ev) => {
  const d = ev.target.closest('.sv-knob-dial');
  if (!d) return;
  ev.preventDefault();
  teker += ev.deltaY;
  if (Math.abs(teker) < 30) return;
  const k = d.closest('.sv-knob');
  ayarla(k, deger(k) + (teker < 0 ? ADIM : -ADIM), false);
  teker = 0;
}, { passive: false });
element.addEventListener('dblclick', (ev) => {
  const d = ev.target.closest('.sv-knob-dial');
  if (d) ayarla(d.closest('.sv-knob'), 0, true);
});
""" % FX_YAY


# --- Onay penceresi (1.4.4) --------------------------------------------------------------------
# Bütün onaylar sayfa içi şerit değil açılır penceredir (.sv-modal: ekranı örten yarı saydam katman +
# ortada kutu). Esc ve arka plana tıklama = Vazgeç, odak pencerede kalır, kapanınca açan öğeye döner
# (_MODAL_JS). Yıkıcı düğme kırmızı (.sv-modal-danger); güvenli düğme (Vazgeç) ilk odak.
def _onay_penceresi(evet, metin=""):
    with gr.Column(visible=False, elem_classes=["sv-modal"]) as kap:
        with gr.Column(elem_classes=["sv-modal-box"]):
            msg = gr.Markdown(metin, elem_classes=["sv-modal-text"])
            with gr.Row(elem_classes=["sv-modal-actions"]):
                no = gr.Button(t("Vazgeç"), scale=0, min_width=0, elem_classes=["sv-btn", "sv-modal-cancel"])
                yes = gr.Button(evet, scale=0, min_width=0, elem_classes=["sv-btn", "sv-modal-danger"])
    return SimpleNamespace(kap=kap, msg=msg, yes=yes, no=no)


def _library_tab(demo):
    """Ses Kütüphanesi: kartlar (Hazır sesler | Seslerim), üretim ve efektler."""
    lang = i18n.get_lang()  # bu sayfanın arayüz dili
    okuma = _okuma_varsayilan(lang)
    with gr.Row(equal_height=False, elem_classes=["sv-grid"]):
        with gr.Column(scale=7, min_width=340, elem_classes=["sv-frame"]):
            with gr.Row(elem_classes=["sv-frame-bar", "sv-frame-bar-row"]):
                _html(f'<div class="sv-chips"><span class="sv-chip">{_svg(_IC_LIB)}{t("Ses kütüphanesi")}</span>'
                      f'<span class="sv-chip sv-read-tag">{_svg(_IC_SPEAK)}{t("Okuma dili")}</span></div>',
                      elem_classes=["sv-frame-chips"])
                read_lang = gr.Dropdown(choices=_okuma_secenekleri(), value=okuma, label=t("Okuma dili"),
                                        show_label=False, container=False, filterable=False, interactive=True,
                                        scale=0, min_width=0, elem_classes=["sv-read-lang"])
                _html(f'<span class="sv-chip sv-chip-dark">{_svg(_IC_LOCK)}{t("Yerel")}</span>',
                      elem_classes=["sv-frame-lock"])
            with gr.Column(elem_classes=["sv-panel"]):
                voices = gr.State(_voice_list())
                selected = gr.State(RANDOM_VOICE)
                pending = gr.State(None)
                _head(None, t("Bir ses seçin"),
                      t("Kayıtlı bir sesle her üretimde aynı kişi konuşur. ▶ ile 3 saniyelik örneği dinleyin."),
                      step="1")
                cards = gr.HTML(_cards_html(voices.value, RANDOM_VOICE), js_on_load=_KART_JS,
                                apply_default_css=False, elem_classes=["sv-cards"])
                _html('<div class="sv-divider"></div>')
                _head(None, t("Metninizi yazın"),
                      t("Kayıtlı seste duygu seçmeyin: ses “Devam” kipinde en yüksek benzerlikle sürer."), step="2")
                text = gr.Textbox(label=t("Metin"), lines=5, max_length=kq.OGE_METIN_EN_FAZLA,
                                  value=t(_SAMPLE_TEXT, okuma), placeholder=_metin_ipucu(okuma),
                                  rtl=okuma in OKUMA_SAGDAN_SOLA,
                                  info=t("Hangi dilde yazarsanız o dilde okur."), elem_classes=["sv-lang-hint"])
                read_note = gr.Markdown("", elem_classes=["sv-fine-md", "sv-read-note"])
                quality = gr.Radio(choices=_choices(QUALITY), value="Dengeli", label=t("Kalite"),
                                   elem_classes=["sv-emotion", "sv-plain"])
                emotion = gr.Radio(choices=_choices(EMOTIONS), value="Nötr", label=t("Duygu / ton (isteğe bağlı)"),
                                   elem_classes=["sv-emotion"])
                mode_md = gr.Markdown(elem_id="preview-box")
                with gr.Row(elem_classes=["sv-actionbar"]):
                    _html('<div class="sv-hint">' + t("<b>Üret: en fazla 500 karakter.</b><br>"
                                                      "Kuyruğa ekle: 10.000 karaktere kadar.") + "</div>")
                    queue_add = gr.Button(t("Kuyruğa ekle"), scale=0, min_width=150,
                                          elem_classes=["sv-btn", "sv-btn-queue"])
                    button = gr.Button(t("Üret"), variant="primary", scale=0, min_width=170,
                                       elem_classes=["sv-btn", "sv-btn-primary"])
        with gr.Column(scale=5, min_width=300, elem_classes=["sv-side"]):
            with gr.Column(elem_classes=["sv-card"]):
                _head(*_result_head())
                status = gr.Markdown(t("Hazır. Bir ses seçip metninizi yazın ve Üret'e basın."),
                                     elem_classes=["sv-status"])
                report_button = _report_panel(lang)
                # Gradio 6 gr.Audio varsayılanı buttons=["download", "share"]; "share" sesi herkese açık
                # Hugging Face Discussions'a yüklemeye çalışır (yerellik vaadiyle çelişir, Spaces dışında
                # "Error" verir). Bu yüzden her gr.Audio'da yalnız "download" açık bırakılır.
                audio = gr.Audio(label=t("Üretilen ses (AI ile üretildi)"), type="filepath", interactive=False,
                                 buttons=["download"], elem_classes=["sv-audio"])
                download = gr.DownloadButton(t("⬇ WAV indir"), variant="secondary",
                                             elem_classes=["sv-btn", "sv-btn-ghost"])
                # Ses hazır olunca burada bir giriş çıkar: efekt kartına kaydırır (1.4.1; 1.4.4'ten beri
                # efekt ayarları hep açık, akordeon yok).
                fx_jump = gr.Button(t("Efekt ekle"), visible=False, size="sm",
                                    elem_classes=["sv-btn", "sv-btn-soft", "sv-ic-fx", "sv-fx-jump"])
                _html(_result_note())
            with gr.Column(elem_classes=["sv-card", "sv-fx"]):
                _head(_IC_FX, t("Efektler"), t("Üretilen sese uygulanır; 0 = kapalı."))
                levels, room_value = _fx_values([])
                fx_knobs = gr.HTML(levels, html_template=_fx_knobs_template(), js_on_load=_KNOB_JS,
                                   apply_default_css=False, elem_classes=["sv-knobs"])
                room = gr.Radio(choices=[(t(v[0]), k) for k, v in fx.ROOM_PRESETS.items()],
                                value=room_value, label=t("Oda ön ayarı"), elem_classes=["sv-emotion", "sv-plain"])
                fx_preset = gr.Button(t("Bu sese ön ayar olarak kaydet"), size="sm",
                                      elem_classes=["sv-btn", "sv-mini"])
                fx_status = gr.Markdown(t("Efekt kapalı; ham ses olduğu gibi kullanılıyor."),
                                        elem_classes=["sv-status"])
                fx_audio = gr.Audio(label=t("Efektli ses (AI ile üretildi)"), type="filepath", interactive=False,
                                    buttons=["download"], elem_classes=["sv-audio"])
                fx_download = gr.DownloadButton(t("⬇ Efektli WAV indir"), variant="secondary",
                                                elem_classes=["sv-btn", "sv-btn-ghost"])
    silme = _onay_penceresi(t("Evet, sil"))

    fx_controls = [fx_knobs, room]
    select_outputs = [selected, mode_md, *fx_controls]

    # Kartlar: ses listesi ya da seçim değişince (bu sekmeden ya da Ses Oluştur / Ses Klonlama'dan
    # kaydedince) yeniden çizilir.
    render = dict(fn=_in_lang(_cards_html, lang), inputs=[voices, selected], outputs=cards, queue=False,
                  show_progress="hidden")
    voices.change(**render)
    selected.change(**render)
    cards.click(kart_komut_ui, inputs=[emotion, text],
                outputs=[*select_outputs, pending, silme.kap, silme.msg], queue=False, show_progress="hidden")
    silme.yes.click(_in_lang(delete_voice_ui, lang), inputs=[pending, selected],
                    outputs=[voices, selected, pending, silme.kap], show_progress="hidden").then(
        select_voice_ui, inputs=[selected, emotion, text], outputs=select_outputs, show_progress="hidden")
    silme.no.click(lambda: (None, gr.update(visible=False)), outputs=[pending, silme.kap], queue=False,
                   show_progress="hidden")

    read_lang.change(lambda kod, metin: okuma_dili_ui(kod, metin, lang), inputs=[read_lang, text],
                     outputs=[text, read_note], queue=False, show_progress="hidden")
    for trigger in (text.change, emotion.change):
        trigger(_mode_info, inputs=[selected, emotion, text], outputs=mode_md, queue=False)
    demo.load(_in_lang(_mode_info, lang), inputs=[selected, emotion, text], outputs=mode_md)

    generation = _watch_failures(
        button.click, report_button,
        fn=library_generate, inputs=[text, emotion, quality, selected], outputs=[audio, download, status],
        concurrency_limit=1, api_name="generate_audio", show_progress="full",
    )
    fx_inputs = [audio, *fx_controls]
    fx_outputs = [fx_audio, fx_download, fx_status]
    generation.then(apply_effects_ui, inputs=fx_inputs, outputs=fx_outputs)
    generation.then(lambda a: gr.update(visible=bool(a)), inputs=audio, outputs=fx_jump, queue=False,
                    show_progress="hidden")
    fx_jump.click(None, js=_FX_JUMP_JS)
    for control in fx_controls:
        control.change(apply_effects_ui, inputs=fx_inputs, outputs=fx_outputs, show_progress="hidden")
    fx_preset.click(_in_lang(save_fx_preset_ui, lang), inputs=[selected, *fx_controls], show_progress="hidden")
    queue_add.click(_bildirerek(kuyruga_ekle_kutuphane_ui, lang),
                    inputs=[text, emotion, quality, selected, *fx_controls],
                    show_progress="hidden", concurrency_limit=None, concurrency_id="sv-kuyruk-islem")
    return SimpleNamespace(voices=voices, selected=selected, emotion=emotion, text=text,
                           select_outputs=select_outputs)


def _design_subtab(lib, tabs):
    """Ses Oluştur → Seçimlerle tarif et (kurallı birleştirici, 4 aday)."""
    groups = _DMAP["gruplar"]

    def choice(group, **kw):
        return gr.Radio(choices=_choices(vdes.group_choices(_DMAP, group)), value=_DMAP.get("bos_secenek"),
                        label=t(groups[group]["etiket"]), elem_classes=["sv-emotion", "sv-plain"], **kw)

    def scale(group):
        labels = _slider_labels(group)
        return gr.Slider(1, len(labels), value=_slider_default(group), step=1, label=t(groups[group]["etiket"]),
                         info=" · ".join(f"{i + 1} {t(lab)}" for i, lab in enumerate(labels)), min_width=220)

    with gr.Row(equal_height=False, elem_classes=["sv-grid"]):
        with gr.Column(scale=7, min_width=340, elem_classes=["sv-frame"]):
            _frame_bar([f"{_svg(_IC_SPARK)}{t('Ses tasarımı')}", t("Seçimlerle, LLM'siz")])
            with gr.Column(elem_classes=["sv-panel"]):
                _head(None, t("Şablonla başlayın"),
                      t("İsteğe bağlı: bir şablon seçimleri doldurur, sonra değiştirebilirsiniz."), step="1")
                with gr.Row(elem_classes=["sv-templates"]):
                    template_buttons = [(name, gr.Button(t(name), size="sm", scale=0,
                                                         elem_classes=["sv-btn", "sv-mini"]))
                                        for name in _DMAP["sablonlar"]]
                _html('<div class="sv-divider"></div>')
                _head(None, t("Sesi tarif edin"),
                      t("Her seçim İngilizce bir parçaya dönüşür; tarif otomatik kurulur."), step="2")
                cins = choice("cinsiyet")
                yas = choice("yas")
                kullanim = choice("kullanim")
                ton = choice("ton")
                doku = gr.CheckboxGroup(choices=_choices(groups["doku"]["secenekler"]), value=[],
                                        label=t(groups["doku"]["etiket"]), elem_classes=["sv-emotion", "sv-plain"])
                with gr.Row(elem_classes=["sv-sliders"]):
                    perde = scale("perde")
                    hiz = scale("hiz")
                    enerji = scale("enerji")
                warn_md = gr.Markdown("", elem_classes=["sv-warn"])
                manual = gr.State(False)
                with gr.Accordion(t("Gelişmiş: oluşan İngilizce tarif"), open=False, elem_classes=["sv-acc"]):
                    parts = _html("")
                    tarif = gr.Textbox(label=t("Tarif (İngilizce, elle düzenlenebilir)"), lines=2, value="a voice")
                    rebuild = gr.Button(t("Seçimlerden yeniden kur"), size="sm", elem_classes=["sv-btn", "sv-mini"])
                _html('<div class="sv-divider"></div>')
                _head(None, t("Örnek cümle"),
                      t("Adaylar bu cümleyi okur. Süreyi kaydırıcıyla seçin; metni dilediğiniz gibi değiştirin."),
                      step="3")
                with gr.Row(elem_classes=["sv-sliders"]):
                    category = gr.Radio(choices=[(t(label), key) for label, key in _SAMPLE_CATEGORIES],
                                        value="masal", label=t("Örnek metin türü"),
                                        elem_classes=["sv-emotion", "sv-plain"], min_width=220)
                    seconds = gr.Slider(_MIN_SAMPLE_SECONDS, _MAX_SAMPLE_SECONDS, value=_DEFAULT_SAMPLE_SECONDS, step=1,
                                        label=t("Örnek ses süresi (sn)"), min_width=220)
                first_text = vdes.sample_text("masal", _DEFAULT_SAMPLE_SECONDS, _DMAP)
                sample = gr.Textbox(label=t("Örnek cümle"), lines=3, max_length=500, value=first_text)
                estimate = gr.Markdown(sample_estimate_md(first_text), elem_classes=["sv-fine-md"])
                quality = gr.Radio(choices=_choices(QUALITY), value="Dengeli", label=t("Kalite"),
                                   elem_classes=["sv-emotion", "sv-plain"])
                with gr.Row(elem_classes=["sv-actionbar"]):
                    _html('<div class="sv-hint">' + t("<b>4 aday sırayla üretilir.</b><br>Her biri hazır olunca "
                                                      "dinlenebilir; uzun cümle daha uzun sürer.") + "</div>")
                    try_button = gr.Button(t("Sesleri Dene"), variant="primary", scale=0, min_width=190,
                                           elem_classes=["sv-btn", "sv-btn-primary"])
        with gr.Column(scale=5, min_width=300, elem_classes=["sv-side"]):
            with gr.Column(elem_classes=["sv-card"]):
                _head(_IC_PLAY, t("Adaylar"), t("Aynı tarif ve cümle, farklı seed. Dinleyin, birini seçin."))
                # 1.4.6: ilk adaya kadar yalnız durum yazısı; kart, not ve düğmeler gerektikçe gelir (gorunum).
                seed_note = _html('<p class="sv-fine sv-seed-note">' + escape(t(
                    "Aynı tarif, aynı cümle ve aynı seed aynı sesi verir. Bir adayın seed'ini değiştirip "
                    "“Yeniden üret”e basın; diğer adaylar değişmez.")) + "</p>", visible=False)
                d_status = gr.Markdown(t("Henüz aday yok. Seçimleri yapıp “Sesleri Dene”ye basın."),
                                       elem_classes=["sv-status", "sv-cand-status"])
                d_report_button = _report_panel(i18n.get_lang())
                cand_card, cand_audio, cand_label, cand_pick, cand_seed, cand_regen = [], [], [], [], [], []
                # Aday kartları: tek sütun liste (dar panelde taşmaz). Oynatıcıda yalnız oynat/duraklat,
                # dalga ve süre kalır (CSS: .sv-cand-audio); altta seed kutusu + Yeniden üret + Bunu seç.
                with gr.Column(visible=False, elem_classes=["sv-cgrid"]) as cand_grid:
                    for i, varsayilan in enumerate(vdes.candidate_seeds(0)):
                        with gr.Column(min_width=0, visible=False, elem_classes=["sv-cand"]) as kart:
                            cand_card.append(kart)
                            cand_label.append(gr.Markdown(t("Aday {n}", n=i + 1), elem_classes=["sv-cand-label"]))
                            cand_audio.append(gr.Audio(label=t("Aday {n}", n=i + 1), show_label=False,
                                                       type="filepath", interactive=False, buttons=[],
                                                       elem_classes=["sv-audio", "sv-cand-audio"]))
                            with gr.Row(elem_classes=["sv-cand-row"]):
                                cand_seed.append(gr.Textbox(value=str(varsayilan),
                                                            label=f"{t('Seed')} (0–{SEED_EN_FAZLA})", max_lines=1,
                                                            max_length=len(str(SEED_EN_FAZLA)), container=False,
                                                            scale=0, min_width=0, elem_classes=["sv-seed", "sv-seed-alan"]))
                                cand_regen.append(gr.Button(t("Yeniden üret"), size="sm", scale=0, min_width=0,
                                                            elem_classes=["sv-btn", "sv-mini", "sv-cand-regen"]))
                                cand_pick.append(gr.Button(t("Bunu seç"), size="sm", scale=0, min_width=0,
                                                           elem_classes=["sv-btn", "sv-mini", "sv-cand-pick"]))
                with gr.Row(elem_classes=["sv-cand-actions"]):
                    stop = gr.Button(t("Durdur"), size="sm", scale=0, visible=False,
                                     elem_classes=["sv-btn", "sv-mini", "sv-mini-danger"])
                    more = gr.Button(t("4 aday daha"), size="sm", scale=0, visible=False, elem_classes=["sv-btn", "sv-mini"])
                    change = gr.Button(t("Seçimleri değiştir"), size="sm", scale=0, visible=False,
                                       elem_classes=["sv-btn", "sv-mini"])
                with gr.Column(visible=False, elem_classes=["sv-save"]) as save_group:
                    picked_md = gr.Markdown("")
                    name = gr.Textbox(label=t("Ses adı"), placeholder=t("Örn. Gece Anlatıcısı"), max_length=60)
                    aciklama = gr.Textbox(label=t("Kısa açıklama (isteğe bağlı)"), max_length=160)
                    kategori = gr.Textbox(label=t("Kategori"), value=t("Masal"), max_length=40)
                    save = gr.Button(t("Kaydet"), variant="primary", elem_classes=["sv-btn", "sv-btn-primary", "sv-ic-save"])

    batch = gr.State(0)
    cands = gr.State({})
    picked = gr.State(None)
    selections = [cins, yas, kullanim, perde, ton, doku, hiz, enerji]
    rebuild_args = dict(fn=_in_lang(rebuild_description_ui, i18n.get_lang()), inputs=[*selections, manual, tarif],
                        outputs=[tarif, parts, warn_md], queue=False)
    for control in selections:
        control.change(**rebuild_args)

    texture_warning = t("Ses dokusu için en fazla 2 seçim yapılabilir.")

    def limit_texture(values):
        if len(values or []) > 2:
            gr.Warning(texture_warning)
            return values[:2]
        return gr.update()

    def tarif_changed(*values):
        # Kutu seçimlerden kurulandan farklıysa kullanıcı elle yazmıştır.
        sel, current = values[:8], values[8]
        built = vdes.build_description(design_selections(*sel), _DMAP)[0]
        is_manual = (current or "").strip() != built
        _tarif, parts_html, warn = rebuild_description_ui(*sel, is_manual, current)
        return is_manual, parts_html, warn

    doku.input(limit_texture, inputs=doku, outputs=doku, queue=False)
    tarif.change(tarif_changed, inputs=[*selections, tarif], outputs=[manual, parts, warn_md], queue=False)
    rebuild.click(lambda *v: (False, *rebuild_description_ui(*v[:-1], False, v[-1])),
                  inputs=[*selections, tarif], outputs=[manual, tarif, parts, warn_md], queue=False)
    def template_click(name, secs):
        values = apply_template_ui(name, secs)
        return (*values, *rebuild_description_ui(*values[:8], False, ""))

    for tname, tbutton in template_buttons:
        tbutton.click(lambda s, n=tname: template_click(n, s), inputs=[seconds],
                      outputs=[*selections, category, sample, manual, tarif, parts, warn_md], queue=False)
    for trigger in (category.change, seconds.change):
        trigger(lambda k, s: vdes.sample_text(k, s, _DMAP), inputs=[category, seconds], outputs=sample, queue=False)
    sample.change(sample_estimate_md, inputs=sample, outputs=estimate, queue=False)

    # Tüm aday üretimleri (4 aday, 4 aday daha, tek aday yeniden üret) aynı sırayı paylaşır: biri
    # sürerken diğeri beklemeye girer, model aynı anda iki iş görmez.
    ortak = dict(concurrency_limit=1, concurrency_id="sv-adaylar", show_progress="full", show_progress_on=[d_status])
    gorunur = [cand_grid, *cand_card, seed_note, more, change, stop]
    durdu = gr.State(False)
    stopped_msg = t("Durduruldu. Çalışmakta olan aday bitene kadar model meşgul kalabilir.")

    def gorunum(adaylar, suruyor=False):
        """Yalnız sesi hazır adayın kartı; "Durdur" üretim sürerken, öbür düğmeler en az bir aday varken."""
        var = [str(i) in (adaylar or {}) for i in range(4)]
        dolu = any(var)
        return tuple(gr.update(visible=v) for v in (dolu, *var, dolu, dolu and not suruyor, dolu and not suruyor,
                                                    suruyor))

    # Açık parametreler (*args değil): Gradio gr.Progress'i parametre sırasına göre yerleştirir (regen_fn gibi).
    def dene(tarif_, text_, quality_, seed1, seed2, seed3, seed4, cands_, cins_, yas_, kullanim_, perde_, ton_,
             doku_, hiz_, enerji_, progress=gr.Progress()):
        son = None
        for cikti in design_candidates(tarif_, text_, quality_, seed1, seed2, seed3, seed4, cands_, cins_, yas_,
                                       kullanim_, perde_, ton_, doku_, hiz_, enerji_, progress=progress):
            yeni = gorunum(cikti[9], suruyor=True)
            # durdu yalnız başta sıfırlanır: "Durdur"dan sonra geç gelen bir çıktı onu geri almasın.
            yield (*cikti, *(yeni if yeni != son else (gr.update(),) * len(gorunur)), gr.update() if son else False)
            son = yeni

    def bitince(event):
        """Üretim bitti ya da hata verdi: "Durdur" gider, kartlar üretilen adaylara göre kalır. İptalle aynı
        anda yola çıkmış son çıktı "Durduruldu" iletisini ezmiş olabilir; durdurulduysa yeniden yazılır."""
        event.then(lambda c, d: (stopped_msg if d else gr.update(), *gorunum(c)), inputs=[cands, durdu],
                   outputs=[d_status, *gorunur], queue=False, show_progress="hidden", api_visibility="private")
        return event

    run_args = dict(fn=dene, inputs=[tarif, sample, quality, *cand_seed, cands, *selections],
                    outputs=[*cand_audio, *cand_label, d_status, cands, save_group, picked, *gorunur, durdu],
                    api_name="design_candidates", **ortak)
    # "Sesleri Dene": kutulardaki seed'lerle (ilk açılışta 11/22/33/44; kullanıcı değiştirdiyse onlar).
    first_run = bitince(_watch_failures(try_button.click, d_report_button, **run_args))

    def next_seeds(b):
        b = int(b or 0) + 1
        return (b, *map(str, vdes.candidate_seeds(b)))

    # "4 aday daha": kutulara sıradaki varsayılan seed'ler yazılır (55/66/77/88 …), sonra 4 aday üretilir.
    more_run = bitince(_watch_failures(
        more.click(next_seeds, inputs=batch, outputs=[batch, *cand_seed], queue=False).then,
        d_report_button, **run_args))

    def regen_fn(i):
        # Açık parametreler (*args değil): Gradio gr.Progress'i parametre sırasına göre yerleştirir.
        def regen(tarif_, text_, quality_, seed_, cands_, picked_, cins_, yas_, kullanim_, perde_, ton_, doku_,
                  hiz_, enerji_, progress=gr.Progress()):
            yield from regenerate_candidate(i, tarif_, text_, quality_, seed_, cands_, picked_, cins_, yas_,
                                            kullanim_, perde_, ton_, doku_, hiz_, enerji_, progress=progress)
        return regen

    regen_runs = []
    for i, rbutton in enumerate(cand_regen):
        rbutton.click(lambda: (gr.update(visible=True), False), outputs=[stop, durdu], queue=False,
                      show_progress="hidden", api_visibility="private")
        regen_runs.append(bitince(_watch_failures(
            rbutton.click, d_report_button, fn=regen_fn(i),
            inputs=[tarif, sample, quality, cand_seed[i], cands, picked, *selections],
            outputs=[cand_audio[i], cand_label[i], d_status, cands, save_group, picked], **ortak)))
    change_msg = t("Seçimleri soldan değiştirip yeniden “Sesleri Dene”ye basın; kutulardaki seed'ler kullanılır.")
    stop.click(lambda c: (stopped_msg, *gorunum(c), True), inputs=cands, outputs=[d_status, *gorunur, durdu],
               cancels=[first_run, more_run, *regen_runs], queue=False)
    change.click(lambda: (gr.update(visible=False), None, change_msg),
                 outputs=[save_group, picked, d_status], queue=False)
    for i, pbutton in enumerate(cand_pick):
        pbutton.click(lambda c, i=i: pick_candidate_ui(i, c), inputs=[cands],
                      outputs=[picked, save_group, picked_md], queue=False)
    # Kaydedince Ses Kütüphanesi'ne geçilir; "Kaydedildi" anlık bildirimdir (1.4.4, kalıcı yazı değil).
    save.click(_iletiyi_bildir(save_designed_ui, i18n.get_lang(), 3), inputs=[name, aciklama, kategori, picked, cands],
               outputs=[lib.voices, lib.selected, tabs]).then(
        select_voice_ui, inputs=[lib.selected, lib.emotion, lib.text], outputs=lib.select_outputs)
    return rebuild_args


_GRADIO_LOCALES = {"zh": "zh-CN"}  # Gradio'nun kendi (yerleşik) metinleri için yerel ad


def _page_js(lang):
    """Sayfa açılışında: <html lang>, RTL sınıfı, sekme başlığı, Gradio'nun kendi
    yerleşik metinlerinin (ör. ses bileşenindeki "Drop Audio Here") dili ve tek oynatıcı kuralı."""
    import json
    return f"""() => {{
    const lang = {json.dumps(lang)}, glang = {json.dumps(_GRADIO_LOCALES.get(lang, lang))};
    document.documentElement.lang = lang;
    document.body.classList.toggle('sv-rtl', {json.dumps(i18n.is_rtl(lang))});
    document.title = {json.dumps(t("SesVer · Türkçe yerel ses üretimi"), ensure_ascii=False)};
    // Dosya indirme alanının (.sv-dlfile) düğme yazısı bu sayfanın dilinde (CSS content: var(--sv-indir)).
    document.documentElement.style.setProperty('--sv-indir', {json.dumps(json.dumps(t("İndir"), ensure_ascii=False), ensure_ascii=False)});
    const urls = performance.getEntriesByType('resource').map((r) => r.name)
        .concat([...document.querySelectorAll('script[src],link[href]')].map((e) => e.src || e.href));
    const core = urls.find((u) => /\\/assets\\/core-[^/]*\\.js/.test(u));
    if (core) import(core).then((m) => m.changeLocale && m.changeLocale(glang)).catch(() => {{}});
{_TEK_OYNATICI_JS}
{_SEKME_JS}
{_MODAL_JS}
{_GUNCELLE_JS}
{_SEED_JS}
{_REF_JS}
}}"""


def _switch_js():
    """Dil seçiciden: aynı sunucuda seçilen dilin sayfasına geçer (Türkçe = kök adres)."""
    import json
    codes = json.dumps([c for c in i18n.LANGUAGES if c != i18n.DEFAULT])
    return f"""(v) => {{
    const codes = {codes};
    const parts = window.location.pathname.replace(/\\/+$/, '').split('/');
    if (codes.includes(parts[parts.length - 1])) parts.pop();
    const target = parts.join('/') + '/' + (codes.includes(v) ? v : '');
    if (target !== window.location.pathname) window.location.assign(target + window.location.search);
    return v;
}}"""


def _remember_language(lang):
    def remember():
        # Sunucu tarafı iletiler (hata/durum) bu dilde üretilir; seçim ayarlar.json'da saklanır.
        i18n.set_lang(lang)
    return remember


def _language_bar(lang):
    # DOM sırası: seçici, sonra Kuyruk/Ayarlar girişleri, sonra marka (CSS row-reverse ile seçici sağ
    # üstte, girişler hemen solunda durur). Girişler gizli sekmeleri açar (bkz. _build_page).
    with gr.Row(elem_classes=["sv-langbar"]):
        # Görünür etiket yok (Yusuf: "arayüz dili yazmasına gerek yok"); etiket metni ekran okuyucu
        # için erişilebilir ad olarak kalır (show_label=False → Gradio gizli etiket, bkz. _CSS .sv-lang).
        picker = gr.Dropdown(
            choices=[(name, code) for code, name in i18n.LANGUAGES.items()], value=lang,
            label=t("Arayüz dili"), show_label=False, interactive=True, filterable=False, scale=0, min_width=170,
            elem_classes=["sv-lang"],
        )
        with gr.Row(elem_classes=["sv-topnav"]):
            # 1.4.6: dosyadan içe aktarma her ekrandan tek tıkla (Kuyruk'taki aynı pencere).
            csv_btn = gr.Button(t("TXT / CSV yükle"), scale=0, min_width=0,
                                elem_classes=["sv-btn", "sv-topbtn", "sv-top-csv", "sv-ic-upload"])
            queue_btn = gr.Button(t("Kuyruk"), scale=0, min_width=0,
                                  elem_classes=["sv-btn", "sv-topbtn", "sv-top-kuyruk", "is-empty"])
            settings_btn = gr.Button(t("Ayarlar"), scale=0, min_width=0,
                                     elem_classes=["sv-btn", "sv-topbtn", "sv-top-ayarlar"])
        _html(_brand(), elem_classes=["sv-brandbar"])  # DOM'da en sonda = görünümde en solda
    picker.change(None, inputs=picker, js=_switch_js())
    return csv_btn, queue_btn, settings_btn


def _guncelleme_bildirimi(lang):
    """Sayfa yüklenince: açılışta başlatılan arka plan kontrolünün sonucunu gösterir.

    Kontrol başlatılmadıysa (testler, ayar kapalı, SESVER_GUNCELLEME_KONTROLU=0) ya da
    yeni sürüm yok/hata varsa bildirim gizli kalır. Bekleme en fazla kontrolün toplam
    süre sınırına kadardır ve kendi eşzamanlılık havuzunda çalışır; ses üretim
    kuyruğunu bekletmez.

    1.4.5: çıktılar (üst şerit, Ayarlar → Güncellemeler sonucu, "Şimdi güncelle" düğmesi). Windows kurulum
    programıyla kurulmuş SesVer'de yeni sürümün doğrulanabilir kurulum dosyası varsa düğme görünür ve
    şeritteki "Şimdi güncelle" onu açar. Bir önceki uygulama içi güncellemenin sonucu (guncelleme_kur.
    onceki_sonuc) ilk sayfa yüklemesinde bir kez gösterilir: başarı köşe bildirimi, başarısızlık şerit.
    """
    def goster():
        onceki = guncelleme_kur.onceki_sonuc()
        ileti = guncelleme.onceki_sonuc_iletisi(onceki, lang)
        if ileti:
            _bildir(ileti, sure=8)
        bilgi = guncelleme.sonuc()
        uygun = bool(bilgi is not None and bilgi.kurulum is not None and guncelleme_kur.guncellenebilir())
        metin = guncelleme.onceki_sonuc_html(onceki, lang) or \
            guncelleme.bildirim_html(bilgi, lang=lang, guncellenebilir=uygun, dugme=True)
        kart = guncelleme.bildirim_html(bilgi, lang=lang, guncellenebilir=uygun)
        return (gr.update(value=metin, visible=bool(metin)),
                gr.update(value=kart, visible=True) if kart else gr.update(),
                gr.update(visible=uygun))
    return goster


def _bastan_baslat(demo, onceki):
    """Yeni ses baştan çalar (1.4.3): sayfadaki her çıktı oynatıcısının (etkileşimsiz gr.Audio) değeri
    değişince konumu 0'a çekilir.

    Gradio 6'da oynatıcı konumu (playback_position) değerden ayrı tutulur ve yeni ses yüklenince o
    konuma atlar: aday 3 yarıya kadar dinlenip adaylar yeniden üretilince yeni ses de yarıdan başlıyordu.
    ``onceki``: bu sayfa kurulmadan önceki blok kimlikleri (yalnız bu sayfanın oynatıcıları bağlanır).
    """
    for blok in list(demo.blocks.values()):
        if blok._id in onceki or not isinstance(blok, gr.Audio) or blok.interactive is not False:
            continue
        blok.change(lambda: gr.update(playback_position=0), outputs=blok, queue=False,
                    show_progress="hidden", api_visibility="private")


def _build_page(demo, lang):
    """Bir dilin tam sayfası; tüm metinler kurulurken o dilde üretilir."""
    onceki = set(demo.blocks)
    with i18n.use(lang):
        # Açılış ekranı: sabit katman (akışta yer kaplamaz); uygulama açılışı başına bir kez oynar.
        _html(_splash(), js_on_load=SPLASH_JS, elem_classes=["sv-splash-host"])
        csv_btn, queue_btn, settings_btn = _language_bar(lang)
        _onarim_seridi(demo, lang)
        update_note = _html("", visible=False, elem_id="sv-update-note")
        # Bildirimin yükleme olayı Ayarlar sekmesi kurulduktan sonra bağlanır (çıktıları orada).
        # Önceki oturumdan bekleyen öğe varsa (kuyruk kendiliğinden başlamaz): her sekmede görünen bant.
        with gr.Row(visible=False, elem_classes=["sv-qbanner"]) as banner:
            banner_html = _html("")
            banner_go = gr.Button(t("Kaldığı yerden devam et"), size="sm", scale=0,
                                  elem_classes=["sv-btn", "sv-mini", "sv-mini-dark"])
            banner_show = gr.Button(t("Kuyruğu göster"), size="sm", scale=0, elem_classes=["sv-btn", "sv-mini"])

        with gr.Tabs(elem_id="sv-tabs", selected="lib", overflow_behavior="wrap") as tabs:
            with gr.Tab(t("Ses Kütüphanesi"), id="lib"):
                lib = _library_tab(demo)

            # 1.4.5: Ses Oluştur yalnız tarifle ses yaratır; kendi kaydınız (eski Dosya yükle) Ses Klonlama'daki
            # Referans ses kartından Ses Kütüphanesi'ne eklenir. Tek görünüm kaldığı için alt sekme yok.
            with gr.Tab(t("Ses Oluştur"), id="olustur"):
                rebuild_args = _design_subtab(lib, tabs)
                demo.load(**rebuild_args)

            with gr.Tab(t("Ses Klonlama"), id="klon"):
                _clone_tab(lib, tabs)

            with gr.Tab(t("Hızlı Mod"), id="hizli") as fast:
                fast_refresh = _fast_tab()
            # Kurulu mu? (hızlı: dosya boyutları + paket sürümü; ağa çıkmaz, torch yüklemez)
            fast.select(**fast_refresh)
            demo.load(**fast_refresh)

            # Kuyruk ve Ayarlar sekme çubuğunda görünmez (CSS); sağ üstteki girişlerle açılır.
            with gr.Tab(t("Kuyruk"), id="kuyruk", elem_id="sv-tab-kuyruk"):
                queue = _queue_tab(lang, lib)

            with gr.Tab(t("Ayarlar"), id="ayarlar", elem_id="sv-tab-ayarlar"):
                accel_refresh, accel_out, update_check, accel_scanning, upd = _settings_tab()

        # Sekmelerin dışında: pencere her sekmeden (üstteki "TXT / CSV yükle") ve Kuyruk'tan açılır.
        queue.__dict__.update(vars(_ice_penceresi()))
        demo.load(_guncelleme_bildirimi(lang), outputs=[update_note, upd.result, upd.go], show_progress="hidden",
                  concurrency_limit=None, concurrency_id="sv-guncelleme", api_visibility="private")
        # Sağ üst girişler: görünüm değişir (sekme), Ayarlar açılınca donanım taraması (~3 sn) yapılır.
        queue_btn.click(lambda: gr.Tabs(selected="kuyruk"), outputs=tabs, queue=False, show_progress="hidden")
        settings_btn.click(lambda: gr.Tabs(selected="ayarlar"), outputs=tabs, queue=False,
                           show_progress="hidden").then(
            accel_scanning, outputs=accel_out[0], queue=False, show_progress="hidden").then(
            accel_refresh, outputs=accel_out, show_progress="hidden")
        settings_btn.click(guncelleme.ayar_acik_mi, outputs=update_check, queue=False, show_progress="hidden")
        _queue_wiring(demo, lang, queue, queue_btn, banner, banner_html, banner_go, banner_show, tabs, csv_btn)

        info = _html(_info())
        # Model bu oturumda inmiş olabilir: sayfa her açılışta kutucuğu yeniden hesaplar (dosya denetimi, ağ yok).
        demo.load(_in_lang(_info, lang), outputs=info, queue=False, show_progress="hidden",
                  api_visibility="private")
        _html(_footer())
        demo.load(None, js=_page_js(lang))
        demo.load(_remember_language(lang), queue=False, show_progress="hidden")
        _bastan_baslat(demo, onceki)


def build_app():
    """Her arayüz dili ayrı bir sayfadır (Türkçe kökte, diğerleri /en, /es …).

    Gradio bileşen metinleri sunucuda kurulur ve sonradan topluca değiştirilemez
    (gr.I18n yalnız statik etiketleri çevirir; HTML blokları ve sunucu iletileri
    kapsam dışıdır). Bu yüzden dil seçici ilgili sayfaya geçer; tüm sayfalar
    açılışta bir kez kurulur (~0,1 sn/dil).
    """
    # Yüklemeler ve mikrofon kayıtları SesVer'in kendi geçici oturum klasörüne (bkz. gecici.py):
    # bileşenler kurulmadan ÖNCE, çünkü Gradio önbellek yolunu bileşen kurulurken okur.
    gecici.kur()
    with gr.Blocks(title=t("SesVer · Türkçe yerel ses üretimi", i18n.DEFAULT), analytics_enabled=False) as demo:
        _build_page(demo, i18n.DEFAULT)
    for code, name in i18n.LANGUAGES.items():
        if code == i18n.DEFAULT:
            continue
        with demo.route(name, f"/{code}", show_in_navbar=False):
            _build_page(demo, code)
    gecici.izle(demo)  # aralıklı temizlik kullanıcı yüklemelerini demo.upload_file_set'ten bilir
    return demo.queue(default_concurrency_limit=1, max_size=8)


def _clone_tab(lib, tabs):
    """Ses Klonlama sekmesi (1.4.5): 1. Referans ses (tek kart: kaynak, kayıt, dinleme, kaydın metni,
    Ses Kütüphanesi'ne ekle), 2. Yeni metin. Kütüphane bilgileri açılır pencerede istenir."""
    with gr.Row(equal_height=False, elem_classes=["sv-grid"]):
        with gr.Column(scale=7, min_width=340, elem_classes=["sv-frame"]):
            _html(
                f'<div class="sv-frame-bar"><div class="sv-chips">'
                f'<span class="sv-chip">{_svg(_IC_MIC)}{t("Ses klonlama")}</span>'
                f'<span class="sv-chip">{t("2 adım")}</span></div>'
                f'<span class="sv-chip sv-chip-dark">{_svg(_IC_LOCK)}{t("Yerel")}</span></div>'
            )
            with gr.Column(elem_classes=["sv-panel"]):
                _head(None, t("Referans ses"), t("Tek kişinin konuştuğu, müziksiz 3–15 sn en iyi sonucu verir."),
                      step="1")
                # Referans kartı (Taslak B). data-durum (_REF_JS): bos | mikrofon | kayit | hazirlaniyor | hazir.
                with gr.Column(elem_classes=["sv-ref"], elem_id="sv-ref"):
                    _html(_ref_kaydedici_html())
                    ref_card = _html("", elem_classes=["sv-ref-kart-kap"])
                    with gr.Column(visible=False, elem_classes=["sv-ref-metin"]) as ref_text_box:
                        c_prompt_text = gr.Textbox(
                            label=t("Kayıtta ne söyleniyor?"), lines=2,
                            placeholder=t("Kayıtta tam olarak ne söylendiğini yazın ya da otomatik doldurun."),
                        )
                        with gr.Row(elem_classes=["sv-ref-metin-alt"]):
                            _html('<p class="sv-fine">' + escape(t("İsteğe bağlı; ses çok daha benzer çıkar.")) + "</p>")
                            c_transcribe_btn = gr.Button(t("Otomatik yazıya dök"), scale=0, min_width=0,
                                                         elem_classes=["sv-btn", "sv-btn-soft"])
                    with gr.Column(elem_classes=["sv-ref-kutuphane"]):
                        with gr.Row(elem_classes=["sv-ref-kbar"]):
                            lib_head = _html(_ref_kutuphane_bas_html(False))
                            cl_open = gr.Button(t("Kütüphaneye ekle"), visible=False, interactive=False, scale=0,
                                                min_width=0, elem_classes=["sv-btn", "sv-ref-ekle", "sv-ic-lib"])
                        cl_note = _html("")
                    # Değer taşıyıcı: kayıt ya da seçilen dosya buraya yüklenir (_REF_JS); görünmez. Klonlama,
                    # kuyruk ve Otomatik yazıya dök bu değeri 1.4.4'teki gibi kullanır.
                    c_reference = gr.Audio(label=t("Referans ses (gerekli)"), sources=["upload"], type="filepath",
                                           buttons=["download"], elem_classes=["sv-ref-tasiyici"])
                    ref_clear = gr.Button("x", elem_classes=["sv-ref-komut", "sv-ref-komut-temizle"])
                    ref_empty = gr.Button("x", elem_classes=["sv-ref-komut", "sv-ref-komut-bosalt"])
                _html('<div class="sv-divider"></div>')
                _head(None, t("Yeni metni yazın"),
                      t("Klonlanan ses bu metni okuyacak."), step="2")
                c_text = gr.Textbox(
                    label=t("Metin"), lines=4, max_length=kq.OGE_METIN_EN_FAZLA, value=t(_SAMPLE_TEXT),
                    placeholder=t("Klonlanan sesin okuyacağı metni yazın…"),
                    info=t("Hangi dilde yazarsanız o dilde okur."), elem_classes=["sv-lang-hint"],
                )
                c_emotion = gr.Radio(
                    choices=_choices(EMOTIONS), value="Nötr",
                    label=t("Duygu / ton (isteğe bağlı, varsayılan: nötr)"),
                    elem_classes=["sv-emotion"],
                )
                # 1.4.4: benzerlik ipucu Ses Kütüphanesi'ndeki uyarıyla aynı kuralla parlak kırmızı.
                _html('<p class="sv-fine sv-danger-note">' + t("<b>İpucu:</b> Bir duygu seçmek, klonun orijinal sese "
                                                               "benzerliğini biraz azaltabilir. En sadık sonuç için "
                                                               "“Nötr” kalsın.") + "</p>")
                with gr.Row(elem_classes=["sv-actionbar"]):
                    _html('<div class="sv-hint">' + t("<b>Üret: en fazla 500 karakter.</b><br>"
                                                      "Kuyruğa ekle: 10.000 karaktere kadar.") + "</div>")
                    c_queue_add = gr.Button(t("Kuyruğa ekle"), scale=0, min_width=150,
                                            elem_classes=["sv-btn", "sv-btn-queue"])
                    c_button = gr.Button(
                        t("Klonla ve Üret"), variant="primary", scale=0, min_width=190,
                        elem_classes=["sv-btn", "sv-btn-primary"],
                    )
        with gr.Column(scale=5, min_width=300, elem_classes=["sv-side"]):
            with gr.Column(elem_classes=["sv-card"]):
                _head(*_result_head())
                c_status = gr.Markdown(
                    t("Hazır. Metin ve referans ses yükleyip Klonla ve Üret'e basın."),
                    elem_classes=["sv-status"],
                )
                c_report_button = _report_panel(i18n.get_lang())
                c_audio = gr.Audio(
                    label=t("Üretilen ses (AI ile üretildi)"), type="filepath", interactive=False,
                    buttons=["download"], elem_classes=["sv-audio"],
                )
                c_download = gr.DownloadButton(
                    t("⬇ WAV indir"), variant="secondary", elem_classes=["sv-btn", "sv-btn-ghost"],
                )
                _html(_result_note())
            with gr.Column(elem_classes=["sv-card"]):
                _html(_ethics())

    # Ses Kütüphanesi'ne ekle penceresi (.sv-modal; Esc / Vazgeç / arka plan kapatır, girdiler kalır).
    with gr.Column(visible=False, elem_classes=["sv-modal"]) as m_kap:
        with gr.Column(elem_classes=["sv-modal-box", "sv-ref-pencere"]):
            with gr.Column(visible=False, elem_classes=["sv-ref-form"]) as m_form:
                _head(_IC_LIB, t("Ses Kütüphanesi'ne ekle"), escape(t("Bu kayıt ve metni Seslerim'e eklenir.")))
                with gr.Column(visible=False, elem_classes=["sv-ref-bolum"]) as m_bolum:
                    m_aralik = _html("")
                    cl_aralik = gr.Textbox("", show_label=False, container=False, lines=1, max_lines=1,
                                           elem_classes=["sv-ref-aralik-girdi"])
                    cl_text = gr.Textbox(label=t("Seçilen bölümün metni (gerekli)"), lines=2,
                                         placeholder=t("Kayıtta tam olarak ne söylendiği…"))
                    with gr.Row(elem_classes=["sv-ref-metin-alt"]):
                        cl_transcribe_md = gr.Markdown("", elem_classes=["sv-fine-md"])
                        cl_transcribe = gr.Button(t("Otomatik yazıya dök"), scale=0, min_width=0,
                                                  elem_classes=["sv-btn", "sv-btn-soft"])
                with gr.Row(elem_classes=["sv-ref-iki"]):
                    cl_name = gr.Textbox(label=t("Ses adı"), max_length=60, placeholder=t("Örn. Kendi sesim"),
                                         elem_classes=["sv-modal-ilk"])
                    cl_cat = gr.Textbox(label=t("Kategori"), value=t("Kişisel"), max_length=40)
                cl_desc = gr.Textbox(label=t("Kısa açıklama (isteğe bağlı)"), max_length=160)
                cl_consent = gr.Checkbox(label=t("Bu ses bana ait ya da sahibinden açık izin aldım."), value=False,
                                         elem_classes=["sv-consent"])
                with gr.Row(elem_classes=["sv-modal-actions"]):
                    m_cancel = gr.Button(t("Vazgeç"), scale=0, min_width=0, elem_classes=["sv-btn", "sv-modal-cancel"])
                    cl_save = gr.Button(t("Kütüphaneye ekle"), variant="primary", interactive=False, scale=0,
                                        min_width=0, elem_classes=["sv-btn", "sv-btn-primary", "sv-ic-lib"])
            with gr.Column(visible=False, elem_classes=["sv-ref-tamam"]) as m_done:
                m_done_html = _html("")
                with gr.Row(elem_classes=["sv-modal-actions"]):
                    m_close = gr.Button(t("Kapat"), scale=0, min_width=0, elem_classes=["sv-btn", "sv-modal-cancel"])
                    m_go = gr.Button(t("Bu sesle seslendir"), variant="primary", scale=0, min_width=0,
                                     elem_classes=["sv-btn", "sv-btn-primary", "sv-modal-ilk"])

    _watch_failures(
        c_button.click, c_report_button,
        fn=_clone_generate, inputs=[c_text, c_reference, c_emotion, c_prompt_text],
        outputs=[c_audio, c_download, c_status],
        concurrency_limit=1, api_name="clone_audio", show_progress="full",
    )
    c_transcribe_btn.click(
        auto_transcribe, inputs=[c_reference], outputs=[c_prompt_text],
        concurrency_limit=1, show_progress="full",
    )
    c_queue_add.click(_bildirerek(kuyruga_ekle_klon_ui, i18n.get_lang()),
                      inputs=[c_text, c_reference, c_emotion, c_prompt_text], show_progress="hidden",
                      concurrency_limit=None, concurrency_id="sv-kuyruk-islem")

    # Referans geldi (dosya ya da mikrofon kaydı, _REF_JS yükler): hazırla, kartı çiz. .change değil: girdi
    # oynatıcısına değer-değişti olayı bağlanmaz (bkz. _bastan_baslat).
    lang = i18n.get_lang()  # bu sayfanın dili: sunucu iletileri ve kart metinleri bu dilde
    gizli = dict(show_progress="hidden", api_visibility="private")
    ref_durum = gr.State({})
    son_ses = gr.State(None)
    ref_ciktilar = [ref_durum, ref_card, ref_text_box, lib_head, cl_note, cl_open, m_bolum, m_aralik, cl_aralik,
                    cl_text, cl_transcribe_md]
    c_reference.upload(_in_lang(ref_check_ui, lang), inputs=c_reference, outputs=ref_ciktilar, **gizli)
    # _REF_JS komutları: Kaldır (metin de silinir) / yeniden kayıt ya da başka dosya (metin kalır).
    ref_clear.click(_in_lang(ref_clear_ui, lang), outputs=[c_reference, *ref_ciktilar, c_prompt_text], queue=False,
                    **gizli)
    ref_empty.click(_in_lang(ref_clear_ui, lang), inputs=c_prompt_text,
                    outputs=[c_reference, *ref_ciktilar, c_prompt_text], queue=False, **gizli)

    cl_open.click(_in_lang(ref_lib_open_ui, lang), inputs=ref_durum, outputs=[m_kap, m_form, m_done], queue=False,
                  **gizli)
    for kapat in (m_cancel, m_close):
        kapat.click(lambda: gr.update(visible=False), outputs=m_kap, queue=False, **gizli)
    cl_transcribe.click(_in_lang(ref_bolum_yazi_ui, lang), inputs=[ref_durum, cl_aralik],
                        outputs=[cl_text, cl_transcribe_md], concurrency_limit=1, show_progress="full",
                        api_visibility="private")
    cl_consent.change(lambda v: gr.update(interactive=bool(v)), inputs=cl_consent, outputs=cl_save, queue=False,
                      show_progress="hidden")
    cl_save.click(_in_lang(ref_lib_save_ui, lang),
                  inputs=[ref_durum, cl_aralik, c_prompt_text, cl_text, cl_name, cl_desc, cl_cat, cl_consent],
                  outputs=[lib.voices, lib.selected, m_form, m_done, m_done_html, cl_name, cl_desc, cl_consent,
                           son_ses], **gizli).success(
        select_voice_ui, inputs=[lib.selected, lib.emotion, lib.text], outputs=lib.select_outputs)
    # Bu sesle seslendir: pencere kapanır, Ses Kütüphanesi açılır, yeni ses seçili gelir, metin kutusuna geçilir.
    m_go.click(lambda vid: (gr.update(visible=False), gr.Tabs(selected="lib"), vid), inputs=son_ses,
               outputs=[m_kap, tabs, lib.selected], queue=False, **gizli).then(
        select_voice_ui, inputs=[lib.selected, lib.emotion, lib.text], outputs=lib.select_outputs,
        show_progress="hidden").then(None, js=_SESLENDIR_JS)


# --- ⚡ Hızlı Mod (EMA Lightning) -----------------------------------------------
# Kurulum/motor mantığı engines/ema.py'de (SHA-256 doğrulamalı indirme, iptal, geri alma).
# Burada yalnız arayüz ve iletiler var. Paketler SesVer'in kendi Python ortamına
# (python-embed / .venv) pip ile kurulur; ağırlıklar models/ema-lightning'e iner.
# İletiler sabit sayfa diliyle (t(..., lang)) üretilir: üreteç olaylarında i18n.use()
# bağlamı iş parçacıkları arasında taşınmaz.

_fast = {"engine": None, "cancel": Event()}
_fast_lock = Lock()  # kurulum / kaldırma aynı anda tek


def _fast_engine():
    if _fast["engine"] is None:
        _fast["engine"] = ema_motor.EmaEngine(output_dir=OUTPUT_DIR, write_srt=False)
    return _fast["engine"]


def _fast_views(ready, lang, note=None):
    """(kurulu değil sütunu, kurulu sütunu, kurulum durumu) güncellemeleri."""
    return (gr.update(visible=not ready), gr.update(visible=ready),
            note if note is not None else gr.update())


def _fast_refresh_ui(lang):
    """Sekme açılınca/sayfa yüklenince: kurulu mu? (hızlı; ağa çıkmaz, torch yüklemez)."""
    st = ema_motor.ema_status()
    install = gr.update(interactive=st.dependencies_ok and not _fast_lock.locked())
    note = gr.update()
    if not st.dependencies_ok:
        note = t("Hızlı Mod için gereken temel paketler eksik ya da eski: {liste}. "
                 "SesVer'i kapatıp başlatıcıyla yeniden açın.", lang,
                 liste=escape(", ".join(st.missing_dependencies)))
    return (*_fast_views(st.ready, lang, note), install)


def _fast_progress_text(p, lang):
    if p.stage == "paket":
        return t("Paketler kuruluyor (ema-lightning, normalizer-tr)…", lang)
    if p.stage == "indirme" and p.total_bytes:
        return t("Model indiriliyor: {done} / {total} MB ({pct}%)", lang,
                 done=f"{p.done_bytes / 1e6:.1f}", total=f"{p.total_bytes / 1e6:.1f}",
                 pct=int(p.done_bytes * 100 / p.total_bytes))
    if p.stage == "dogrulama":
        return t("İndirilen dosyalar doğrulanıyor (SHA-256)…", lang)
    if p.stage == "geri_alma":
        return t("Yarım kurulum geri alınıyor…", lang)
    return t("Kurulum denetleniyor…", lang)


def _fast_install_ui(lang):
    """"Hızlı Mod'u indir": arka planda ema_install; ilerleme durum satırına yazılır.

    Çıktılar: durum, indir düğmesi, iptal düğmesi, kurulu değil sütunu, kurulu sütunu.
    """
    keep = gr.update()
    blocked = _accel_block_reason(lang)
    if blocked:
        raise gr.Error(blocked)
    if not _fast_lock.acquire(blocking=False):
        raise gr.Error(t("Hızlı Mod kurulumu zaten sürüyor.", lang))
    try:
        _fast["cancel"].clear()
        events, box = Queue(), {}
        started = perf_counter()

        def work():
            try:
                box["status"] = ema_motor.ema_install(events.put, cancel=_fast["cancel"])
            except BaseException as exc:  # noqa: BLE001 — hata ana akışa taşınır
                box["error"] = exc
            finally:
                events.put(None)

        Thread(target=work, name="sesver-hizli-kurulum", daemon=True).start()
        off, on = gr.update(interactive=False), gr.update(visible=True, interactive=True)
        yield "⏳ " + t("Kurulum denetleniyor…", lang), off, on, keep, keep
        while True:
            item = events.get()
            if item is None:
                break
            yield "⏳ " + _fast_progress_text(item, lang), off, keep, keep, keep
        hide_cancel, enable = gr.update(visible=False), gr.update(interactive=True)
        exc = box.get("error")
        if exc is None:
            sec = f"{perf_counter() - started:.1f}"
            log.info("Hızlı Mod kuruldu (%s sn).", sec)
            yield (t("Hızlı Mod hazır (kurulum {sec} sn). Metninizi yazıp Üret'e basın.", lang, sec=sec),
                   enable, hide_cancel, *_fast_views(True, lang)[:2])
            return
        if isinstance(exc, ema_motor.InstallCancelledError):
            log.info("Hızlı Mod kurulumu iptal edildi.")
            yield t("İndirme iptal edildi; yarım dosya kalmadı.", lang), enable, hide_cancel, keep, keep
            return
        with i18n.use(lang):
            entry = hata_raporu.record_error(exc, where="hizli_mod_kurulum")
        if isinstance(exc, ema_motor.EmaNetworkError):
            msg = t("İndirme başarısız: internet bağlantınızı kontrol edip yeniden deneyin. "
                    "Yarım dosya kalmadı; tam inen dosyalar tekrar inmez.", lang)
        else:
            msg = t("Hızlı Mod kurulamadı: **{neden}**. Ayrıntı: sesver_log.txt. Sorun sürerse "
                    "“Hata raporu gönder” düğmesiyle bize bildirin.", lang, neden=escape(entry["reason"]))
        yield msg, enable, hide_cancel, keep, keep
    finally:
        _fast_lock.release()


def _fast_cancel_ui(lang):
    _fast["cancel"].set()
    return "⏳ " + t("İptal ediliyor…", lang)


def _fast_generate_ui(text, speed, seed, want_srt, lang):
    """Hızlı Mod üretimi. Çıktılar: ses, WAV indirme, SRT dosyası, durum."""
    hide = gr.update(value=None, visible=False)
    yield None, None, hide, t("Ses üretiliyor…", lang)
    ONARICI.bekle()
    blocked = _accel_block_reason(lang)
    if blocked:
        yield None, None, hide, blocked
        raise gr.Error(blocked)
    text = (text or "").strip()
    if not text:
        raise gr.Error(t("Lütfen okunacak bir metin yazın.", lang))
    if len(text) > ema_motor.MAX_TEXT_CHARS:
        raise gr.Error(t("Hızlı Mod'da en fazla {n} karakter kullanın; uzun metni bölün.", lang,
                         n=ema_motor.MAX_TEXT_CHARS))
    seed = "" if seed is None else str(seed).strip()
    if not seed:
        seed = None
    else:
        # 1.4.4: Ses Oluştur adaylarıyla aynı aralık (0..SEED_EN_FAZLA). EMA Lightning'in kendi sınırı yok
        # (negatif olmayan tam sayı; parça seed'i (seed * 1_000_003 + i) % 2**63), bu yüzden aynı aralık.
        seed = seed_coz(seed)
        if seed is None:
            raise gr.Error(t("Seed 0 ile {en_fazla} arasında bir tam sayı olmalı.", lang, en_fazla=SEED_EN_FAZLA))
    if not ema_motor.ema_status().ready:
        raise gr.Error(t("Hızlı Mod kurulu değil. Önce “Hızlı Mod'u indir” düğmesine basın.", lang))
    started = perf_counter()
    hata_raporu.remember_private(text)  # metin günlüğe/rapora hiç yazılmaz (bulgu 2)
    log.info("istek kip=hizli hiz=%.2f seed=%s srt=%s karakter=%d", float(speed), "var" if seed is not None
             else "rastgele", "evet" if want_srt else "hayir", len(text))
    try:
        res = _fast_engine().synthesize(text, speed=float(speed), seed=seed, srt=bool(want_srt))
    except Exception as exc:  # noqa: BLE001 — kullanıcıya tür, ayrıntı günlüğe/rapora
        with i18n.use(lang):
            entry = hata_raporu.record_error(exc, redact=[text], where="hizli_mod")
        yield None, None, hide, _cozumlu_ileti(entry, lang) or t(
            "Üretim başarısız: **{neden}**. Ayrıntı: sesver_log.txt. Sorun sürerse "
            "“Hata raporu gönder” düğmesiyle bize bildirin.", lang, neden=escape(entry["reason"]))
        return
    meta = res.meta
    srt_file = gr.update(value=meta["srt_path"], visible=True) if meta.get("srt_path") else hide
    yield res.path, res.path, srt_file, t(
        "Tamamlandı: {sec} saniye, ses {dur} saniye (seed {seed}). AI ile üretildi.", lang,
        sec=f"{perf_counter() - started:.1f}", dur=f"{meta['duration']:.1f}", seed=meta.get("seed"))


def _fast_remove_ui(lang):
    """"Hızlı Mod'u kaldır" (onaylandıktan sonra): ağırlıklar + iki paket silinir."""
    if not _fast_lock.acquire(blocking=False):
        raise gr.Error(t("Hızlı Mod kurulumu zaten sürüyor.", lang))
    try:
        result = ema_motor.ema_uninstall(packages=True)
    except Exception as exc:  # noqa: BLE001
        with i18n.use(lang):
            entry = hata_raporu.record_error(exc, where="hizli_mod_kaldir")
        return (t("Hızlı Mod kaldırılamadı: **{neden}**. SesVer'i kapatıp yeniden açın, sonra tekrar "
                  "deneyin.", lang, neden=escape(entry["reason"])), gr.update(), gr.update())
    finally:
        _fast_lock.release()
    _fast["engine"] = None
    log.info("Hızlı Mod kaldırıldı: %s, paketler: %s", ema_motor.format_size(result["freed_bytes"]),
             ", ".join(result["packages_removed"]) or "-")
    return (t("Hızlı Mod kaldırıldı ({size} boşaldı). İsterseniz yeniden indirebilirsiniz.", lang,
              size=ema_motor.format_size(result["freed_bytes"])), *_fast_views(False, lang)[:2])


def _fast_tab():
    """⚡ Hızlı Mod sekmesi. Sayfa yüklenince/sekme seçilince çağrılacak (fn, outputs) döndürür."""
    lang = i18n.get_lang()
    st = ema_motor.ema_status()
    with gr.Row(equal_height=False, elem_classes=["sv-grid"]):
        with gr.Column(scale=7, min_width=340, elem_classes=["sv-frame"]):
            _html(
                f'<div class="sv-frame-bar"><div class="sv-chips">'
                f'<span class="sv-chip">{_svg(_IC_BOLT)}{t("Hızlı Mod")}</span>'
                f'<span class="sv-chip">EMA Lightning</span></div>'
                f'<span class="sv-chip sv-chip-dark">{_svg(_IC_LOCK)}{t("Yerel")}</span></div>'
            )
            with gr.Column(elem_classes=["sv-panel"]):
                with gr.Column(visible=not st.ready) as setup_col:
                    _head(_IC_BOLT, t("Hızlı Mod'u indirin"),
                          t("Saniyeler içinde Türkçe seslendirme. <b>Yalnız Türkçe</b> ve <b>tek bir ses</b> "
                            "vardır; ses klonu, ses tarifi ve duygu seçimi yoktur (bunlar için diğer "
                            "sekmeleri kullanın). Bir kez yaklaşık <b>35 MB</b> indirilir, sonra internetsiz "
                            "çalışır. “Kalite: Hızlı” ayarından farklı, ayrı bir ses motorudur (EMA Lightning)."))
                    with gr.Row():
                        install = gr.Button(t("Hızlı Mod'u indir"), variant="primary",
                                            interactive=st.dependencies_ok,
                                            elem_classes=["sv-btn", "sv-btn-primary", "sv-ic-download"])
                        cancel = gr.Button(t("İptal"), visible=False, elem_classes=["sv-btn", "sv-btn-soft"])
                    _html('<p class="sv-fine">' + t(
                        "İndirilen dosyalar SHA-256 ile doğrulanır. Model: EMA Lightning (Apache-2.0).") + "</p>")
                with gr.Column(visible=st.ready) as ready_col:
                    _head(_IC_TEXT, t("Metni yazın"),
                          t("Tek Türkçe ses okur. Hızı ayarlayabilir, beğendiğiniz okumayı seed ile sabitleyebilirsiniz."))
                    # Örnek metin bilerek Türkçe kalır: Hızlı Mod yalnız Türkçe okur.
                    f_text = gr.Textbox(label=t("Metin"), lines=5, max_length=ema_motor.MAX_TEXT_CHARS,
                                        value="Merhaba, bu SesVer Hızlı Mod denemesidir.",
                                        placeholder=t("Okunacak Türkçe metni yazın…"))
                    with gr.Row():
                        f_speed = gr.Slider(0.5, 2.0, value=1.0, step=0.05, label=t("Konuşma hızı"))
                        # gr.Number boşken 0 gösterip 0 gönderiyor; "boş = rastgele" için metin kutusu. 1.4.4: yalnız
                        # rakam, 0..SEED_EN_FAZLA (_SEED_JS); sınır etikette.
                        f_seed = gr.Textbox(value="", max_lines=1, max_length=len(str(SEED_EN_FAZLA)),
                                            label=f"{t('Seed (isteğe bağlı)')} · 0–{SEED_EN_FAZLA}",
                                            info=t("Boş bırakılırsa her seferinde farklı bir okuma."),
                                            elem_classes=["sv-seed-alan"])
                    f_srt = gr.Checkbox(value=False, label=t("Altyazı (SRT) dosyası da oluştur"))
                    with gr.Row(elem_classes=["sv-actionbar"]):
                        _html('<div class="sv-hint">' + t("<b>Yalnız Türkçe.</b><br>"
                                                          "En fazla 5000 karakter.") + "</div>")
                        f_button = gr.Button(t("Üret"), variant="primary", scale=0, min_width=190,
                                             elem_classes=["sv-btn", "sv-btn-primary"])
                    _html('<div class="sv-divider"></div>')
                    with gr.Row():
                        remove = gr.Button(t("Hızlı Mod'u kaldır"), size="sm", scale=0,
                                           elem_classes=["sv-btn", "sv-mini"])
                setup_status = gr.Markdown("", elem_classes=["sv-fine-md"])
        with gr.Column(scale=5, min_width=300, elem_classes=["sv-side"]):
            with gr.Column(elem_classes=["sv-card"]):
                _head(*_result_head())
                f_status = gr.Markdown(t("Hazır. Metni yazıp Üret'e basın."), elem_classes=["sv-status"])
                f_report = _report_panel(lang)
                f_audio = gr.Audio(label=t("Üretilen ses (AI ile üretildi)"), type="filepath", interactive=False,
                                   buttons=["download"], elem_classes=["sv-audio"])
                f_download = gr.DownloadButton(t("⬇ WAV indir"), variant="secondary",
                                               elem_classes=["sv-btn", "sv-btn-ghost"])
                f_srt_file = gr.File(label=t("Altyazı (SRT)"), visible=False, interactive=False,
                                     elem_classes=["sv-dlfile"])
                _html(_result_note())
    kaldir = _onay_penceresi(t("Evet, kaldır"), t("Model dosyaları (~34 MB) ve Hızlı Mod paketleri silinecek. "
                                                  "Ürettiğiniz sesler kalır."))
    confirm_row, confirm_yes, confirm_no = kaldir.kap, kaldir.yes, kaldir.no

    views = [setup_col, ready_col]

    def do_install():
        yield from _fast_install_ui(lang)

    def do_generate(text, speed, seed, want_srt):
        yield from _fast_generate_ui(text, speed, seed, want_srt, lang)

    _watch_failures(
        install.click, f_report,
        fn=do_install, outputs=[setup_status, install, cancel, *views],
        concurrency_limit=1, concurrency_id="sv-hizli-kurulum", show_progress="hidden",
    )
    cancel.click(lambda: _fast_cancel_ui(lang), outputs=setup_status, queue=False, show_progress="hidden")
    _watch_failures(
        f_button.click, f_report,
        fn=do_generate, inputs=[f_text, f_speed, f_seed, f_srt],
        outputs=[f_audio, f_download, f_srt_file, f_status],
        concurrency_limit=1, concurrency_id="sv-hizli", api_name="fast_audio", show_progress="full",
    )
    remove.click(lambda: gr.update(visible=True), outputs=confirm_row, queue=False, show_progress="hidden")
    confirm_no.click(lambda: gr.update(visible=False), outputs=confirm_row, queue=False, show_progress="hidden")
    _watch_failures(
        confirm_yes.click(lambda: gr.update(visible=False), outputs=confirm_row, queue=False,
                          show_progress="hidden").then, f_report,
        fn=lambda: _fast_remove_ui(lang), outputs=[setup_status, *views], show_progress="minimal",
    )
    return dict(fn=lambda: _fast_refresh_ui(lang), outputs=[*views, setup_status, install],
                queue=False, show_progress="hidden")


# --- Ayarlar: ekran kartı (GPU) hızlandırma ---------------------------------
# Algılama/kurulum mantığı hizlandirma.py'de; burada yalnız arayüz ve iletiler var.
# PyTorch'un CPU/CUDA/ROCm derlemeleri ayrı paketlerdir: kurulumdan sonra değişiklik
# ancak SesVer yeniden başlatılınca devreye girer (bu sınır arayüzde açıkça söylenir).

_accel = {"busy": False, "restart": False, "scan": None}
_accel_lock = Lock()


# PyTorch açılıyor mu, açılmıyorsa onarım (1.4.6; mantık onarim.py'de). Açılışta başlatılır
# (desktop.main / __main__); başlatılmadıysa (testler) hiçbir şeyi engellemez.
ONARICI = onarim.Onarici(gunluk=log.warning)


def _accel_block_reason(lang=None):
    d = ONARICI.anlik()
    if d["durum"] == onarim.ONARILIYOR:
        return t("Onarım sürüyor; bitene kadar ses üretilemez.", lang)
    if d["durum"] == onarim.ONARILDI and d.get("yeniden_baslat"):
        return t("Onarım tamamlandı. Ses üretmeden önce SesVer'i kapatıp yeniden açın.", lang)
    if ONARICI.bozuk():
        return t("Ses üretimi için gereken bir bileşen açılamıyor. Çözümü sayfanın üstündeki şeritte.", lang)
    if _accel["busy"]:
        return t("Ekran kartı kurulumu sürüyor; bitene kadar ses üretilemez.", lang)
    if _accel["restart"]:
        return t("Ekran kartı ayarı değişti. Ses üretmeden önce SesVer'i kapatıp yeniden açın.", lang)
    return None


VC_ADRESI = "https://aka.ms/vs/17/release/vc_redist.x64.exe"  # torch/__init__.py'nin verdiği Microsoft adresi
_ONARIM_BASARI_SN = 120  # "Onarım tamamlandı" şeridi bu kadar görünür (yeniden başlatma gerekiyorsa kalır)


def _gb(x):
    return f"{x:.1f}".removesuffix(".0")


def _onarim_neden(d, lang):
    """Son onarımın neden bitmediği: tek cümle neden + ne yapılacağı."""
    kod = d.get("hata")
    if kod == "disk" and d.get("gereken") and d.get("bos") is not None:
        return t("Yeterli disk alanı yok: {free} GB boş, en az {need} GB gerekir.", lang, free=f"{d['bos']:.1f}",
                 need=_gb(d["gereken"])) + " " + t("Yer açıp yeniden deneyin.", lang)
    return {
        "disk": lambda: t("Disk doldu.", lang) + " " + t("Yer açıp yeniden deneyin.", lang),
        "ag": lambda: t("İndirilemedi. İnternet bağlantınızı kontrol edip yeniden deneyin.", lang),
        "dogrulama": lambda: t("İndirilen dosya doğrulanamadığı için kurulmadı. Biraz sonra yeniden deneyin.", lang),
        "suruyor": lambda: t("Onarım başka bir SesVer penceresinde sürüyor; bitmesini bekleyin.", lang),
        "sinanamadi": lambda: t("Kuruldu ama açıldığı görülemedi. Bilgisayarı yeniden başlatıp SesVer'i açın.", lang),
    }.get(kod, lambda: t("Virüs tarayıcınız bir dosyayı engellemiş olabilir; karantinasına bakıp yeniden deneyin.",
                         lang))()


def _onarim_gorunum(lang):
    """Onarım şeridi: (görünür mü, HTML, "Onar" görünür mü, "İşlemci sürümünü kur" görünür mü)."""
    d = ONARICI.anlik()
    durum = d["durum"]

    def kutu(baslik, metin, sinif="", ek=""):
        return (f'<div class="sv-onarim-ic {sinif}" role="status"><b>{escape(baslik)}</b> '
                f"<span>{metin}</span>{ek}</div>")

    if durum == onarim.ONARILIYOR:
        bayt, toplam = d.get("bayt") or 0, d.get("toplam") or 0
        ek = ""
        if d.get("asama") == "indiriliyor":
            metin = t("İndiriliyor… {done} / {total} MB", lang, done=bayt // 2 ** 20, total=toplam // 2 ** 20) \
                if toplam else t("İndirme başlıyor…", lang)
            yuzde = min(100, bayt * 100 // toplam) if toplam else 0
            ek = f'<span class="sv-update-bar"><i style="width:{yuzde}%"></i></span>'
        elif d.get("asama") == "kuruluyor":
            metin = t("Kuruluyor…", lang)
        else:
            metin = t("Sınanıyor…", lang)
        return True, kutu(t("Onarılıyor.", lang), escape(metin + " " + t("SesVer'i kapatmayın.", lang)), ek=ek), \
            False, False
    if durum == onarim.ONARILDI:
        if not d.get("yeniden_baslat") and onarim.time.monotonic() - d["zaman"] > _ONARIM_BASARI_SN:
            return False, "", False, False
        metin = t("İşlemci sürümü kuruldu: ekran kartı kullanılmaz, üretim daha yavaş olur.", lang) + " " \
            if d.get("islemci") else ""
        metin += t("SesVer'i kapatıp yeniden açın.", lang) if d.get("yeniden_baslat") \
            else t("Şimdi ses üretebilirsiniz.", lang)
        return True, kutu(t("Onarım tamamlandı.", lang), escape(metin), "is-ok"), False, False
    if durum == onarim.VC_EKSIK:
        # Bağlantı metni çeviride <a>…</a> ile işaretlidir.
        metin = t("Windows'un Visual C++ bileşeni eksik. <a>Microsoft'tan indirip kurun</a>, sonra SesVer'i kapatıp "
                  "yeniden açın.", lang).replace("<a>", f'<a href="{VC_ADRESI}" target="_blank" rel="noopener">')
        return True, kutu(t("Ses üretilemiyor.", lang), metin), False, False
    if durum != onarim.BOZUK:
        return False, "", False, False
    if d.get("yeniden_ac"):
        return True, kutu(t("Ses üretilemiyor.", lang), escape(t(
            "Gerekli dosyaların bir bölümü eksik ya da bozuk. SesVer'i kapatıp yeniden açın, sonra burada Onar'a "
            "basın.", lang))), False, False
    if not d.get("hata"):
        return True, kutu(t("Ses üretilemiyor.", lang), escape(t(
            "Gerekli dosyaların bir bölümü eksik ya da bozuk; neden virüs tarayıcısı olabilir. Onar, yaklaşık {gb} GB "
            "indirip düzeltir.", lang,
            gb=_gb(d["indirme"])))), True, False
    metin = _onarim_neden(d, lang)
    if d.get("islemci_sun"):
        metin += " " + t("Ya da işlemci sürümünü kurun (yaklaşık {gb} GB indirme): çalışır, daha yavaş üretir.", lang,
                         gb=_gb(onarim.BOYUT[onarim.CPU][0]))
    return True, kutu(t("Onarım tamamlanamadı.", lang), escape(metin), "is-err"), d["hata"] != "suruyor", \
        bool(d.get("islemci_sun"))


def _onarim_seridi(demo, lang):
    """Her sekmenin (Ayarlar dahil) üstünde görünen tek onarım yeri. Sağlam kurulumda hiç görünmez."""
    with gr.Row(visible=False, elem_classes=["sv-qbanner", "sv-onarim"]) as serit:
        metin = _html("")
        onar = gr.Button(t("Onar"), size="sm", scale=0, elem_classes=["sv-btn", "sv-mini", "sv-mini-dark"])
        islemci = gr.Button(t("İşlemci sürümünü kur"), size="sm", scale=0, visible=False,
                            elem_classes=["sv-btn", "sv-mini"])
    seen = gr.State("")
    cikti = [serit, metin, onar, islemci, seen]
    quiet = dict(queue=False, show_progress="hidden", api_visibility="private")

    def ciz(son=None):
        g = _onarim_gorunum(lang)
        anahtar = repr(g)
        if anahtar == son or (not son and not g[0]):
            return tuple(gr.update() for _ in cikti)
        return (gr.update(visible=g[0]), g[1], gr.update(visible=g[2]), gr.update(visible=g[3]), anahtar)

    def basla(cpu):
        def calis():
            if _accel["busy"] or _fast_lock.locked():
                gr.Warning(t("Başka bir kurulum sürüyor; bitince yeniden deneyin.", lang))
            else:
                ONARICI.onar(islemci=cpu)
            return ciz()
        return calis

    gr.Timer(1.5).tick(ciz, inputs=seen, outputs=cikti, **quiet)
    demo.load(ciz, outputs=cikti, **quiet)
    # gr.Warning yalnız kuyruktaki olaylarda görünür; kendi sınırsız havuzunda (üretimi beklemez).
    ortak = dict(show_progress="hidden", concurrency_limit=None, concurrency_id="sv-onarim", api_visibility="private",
                 trigger_mode="once")
    onar.click(basla(False), outputs=cikti, **ortak)
    islemci.click(basla(True), outputs=cikti, **ortak)


def _accel_scan(force=False):
    """(donanım, kurulu torch bilgisi, plan); torch okuması ~3 sn sürdüğü için önbelleklenir."""
    if force or _accel["scan"] is None:
        hw = hiz.detect()
        info = hiz.probe_torch()
        _accel["scan"] = (hw, info, hiz.plan(hw, info))
    return _accel["scan"]


def _backend_label(backend):
    return {"cuda": "NVIDIA CUDA", "rocm": "AMD ROCm", "mps": "Apple MPS",
            "cpu": t("İşlemci (CPU)")}.get(backend, t("okunamadı"))


def _accel_plan_md(p):
    gpu = f"**{escape(p['gpu'] or '')}**"
    durum = p["durum"]
    if durum == hiz.MAC:
        if p["gpu"]:
            return t("Apple Silicon Mac'te SesVer ekran kartını (MPS) zaten otomatik kullanır; "
                     "ek kurulum gerekmez.")
        return t("Bu Mac'te ekran kartı hızlandırması yok; SesVer işlemciyle (CPU) çalışır.")
    if durum == hiz.ACTIVE:
        return t("✅ Ekran kartı hızlandırması etkin: ses üretimi {gpu} üzerinde çalışır.", gpu=gpu)
    if durum == hiz.INSTALL:
        return t("{gpu} algılandı: {backend} hızlandırması kullanılabilir. Şu an işlemci (CPU) "
                 "kullanılıyor; aşağıdaki düğmeyle etkinleştirebilirsiniz.",
                 gpu=gpu, backend=_backend_label(p["hedef"]))
    if durum == hiz.BROKEN:
        return t("⚠️ {backend} destekli PyTorch kurulu ama ekran kartı kullanılamıyor (sürücü eksik "
                 "veya uyumsuz olabilir). Ekran kartı sürücüsünü güncelleyip yeniden tarayın ya da "
                 "işlemci (CPU) sürümüne geri dönün.", backend=_backend_label(p["hedef"]))
    if durum == hiz.DRIVER_OLD:
        return t("{gpu} algılandı ama NVIDIA sürücüsü çok eski (sürüm {driver}; en az 525 gerekir). "
                 "Sürücüyü nvidia.com/drivers adresinden güncelleyip bu sayfayı yeniden tarayın.",
                 gpu=gpu, driver=escape(p["surucu"] or "?"))
    if durum == hiz.NO_DRIVER:
        return t("{gpu} algılandı ama NVIDIA sürücüsü (nvidia-smi) bulunamadı. Sürücüyü "
                 "nvidia.com/drivers adresinden kurup bu sayfayı yeniden tarayın.", gpu=gpu)
    if durum == hiz.AMD_WINDOWS:
        return t("{gpu} algılandı. Windows'ta AMD hızlandırması SesVer'de henüz kullanılamıyor: "
                 "DirectML eklentisi (torch-directml) yalnız eski PyTorch 2.4 ile çalışıyor, ses "
                 "modeli ise PyTorch 2.5 veya üstünü istiyor; AMD'nin Windows için PyTorch sürümü de "
                 "yalnız Python 3.12 ve belirli kartları destekliyor. SesVer işlemciyle (CPU) "
                 "çalışmaya devam eder.", gpu=gpu)
    if durum == hiz.PLATFORM:
        return t("{gpu} algılandı ama bu işletim sistemi/işlemci için hazır bir PyTorch hızlandırma "
                 "paketi yok; SesVer işlemciyle (CPU) çalışır.", gpu=gpu)
    return t("Ekran kartı algılanmadı; SesVer işlemciyle (CPU) çalışmaya devam eder.")


def _accel_status_md(scan):
    hw, info, p = scan
    names = ", ".join(escape(g["name"]) for g in hw["gpus"])
    detected = (t("**Algılanan ekran kartı:** {gpu}", gpu=names) if names
                else t("**Algılanan ekran kartı:** bulunamadı"))
    if _accel["restart"]:
        # Yeni PyTorch diskte, eskisi bellekte: "kullanılacak cihaz" yeniden başlatana dek anlamsız.
        return detected + "\n\n" + t("🔄 **SesVer'i kapatıp yeniden açın.** Yeni PyTorch kuruldu; değişiklik "
                                     "ancak yeniden başlatınca devreye girer. O zamana kadar ses üretimi kapalı.")
    lines = [detected,
             t("**Ses modelinin kullanacağı cihaz:** {backend}",
               backend=_backend_label(hiz.active_backend(info))),
             t("**Kurulu PyTorch:** {version}", version=escape(info["version"]))
             if info and info.get("version") else t("**Kurulu PyTorch:** okunamadı")]
    return "  \n".join(lines) + "\n\n" + _accel_plan_md(p)


def _accel_can_install(scan):
    return scan[2]["durum"] == hiz.INSTALL and not _accel["restart"]


def _accel_can_rollback(scan):
    hw, info, _p = scan
    return hw["system"] != "Darwin" and hiz.build_of(info) in ("cuda", "rocm") and not _accel["restart"]


def _accel_need_md(scan):
    target = scan[2]["hedef"] if _accel_can_install(scan) else ("cpu" if _accel_can_rollback(scan) else None)
    if not target:
        return gr.update(value="", visible=False)
    download, disk = hiz.SIZES[target]
    return gr.update(visible=True, value=t(
        "**Gereksinimler:** internet bağlantısı, yaklaşık {download} GB indirme ve en az {disk} GB boş "
        "disk alanı. Bağlantınıza göre 5–30 dakika sürebilir; bu sırada ses üretilemez.",
        download=download, disk=disk))


def _accel_refresh(force=False):
    """Sekme açılınca/“Yeniden tara”: durum, düğmeler ve gereksinim notu."""
    if _accel["busy"]:
        return (gr.update(), gr.update(), gr.update(), gr.update())

    def onarimda():
        """Bozuk/onarılıyor: kurulum düğmeleri gizlenir (tek eylem üstteki şeritte)."""
        _accel["scan"] = None  # onarımdan sonra yeniden taransın
        gizle = gr.update(visible=False)
        return _accel_block_reason(), gizle, gizle, gizle

    ONARICI.bekle()
    if force and ONARICI.bozuk():
        ONARICI.denetle_simdi()  # "Yeniden tara": dosya karantinadan geri gelmiş olabilir
    if ONARICI.bozuk() or ONARICI.suruyor():
        return onarimda()
    scan = _accel_scan(force)
    if (scan[1] or {}).get("error") and ONARICI.denetle_simdi():
        return onarimda()
    return (_accel_status_md(scan), gr.update(visible=_accel_can_install(scan), interactive=True),
            gr.update(visible=_accel_can_rollback(scan), interactive=True), _accel_need_md(scan))


def _accel_install_ui(target):
    """target "gpu": algılanan karta uygun derleme; "cpu": hızlandırmayı kaldırıp CPU derlemesi.

    Çıktılar: sonuç iletisi, kurulum günlüğü, etkinleştir/geri dön düğmeleri, durum, gereksinim
    notu. İlerleme sonuç iletisine yazılır (Gradio'nun bekleme katmanı metni soluklaştırıyor).
    """
    if not _accel_lock.acquire(blocking=False):
        raise gr.Error(t("Kurulum zaten sürüyor."))
    try:
        if ONARICI.bozuk() or ONARICI.suruyor():
            raise gr.Error(_accel_block_reason())
        if not _model_lock.acquire(blocking=False):
            raise gr.Error(t("Şu an ses üretiliyor; bitmesini bekleyip tekrar deneyin."))
        _model_lock.release()
        if hiz.windows_files_locked():
            raise gr.Error(t("Ses modeli bu oturumda yüklendiği için PyTorch dosyaları kilitli. SesVer'i "
                             "kapatıp yeniden açın ve ses üretmeden önce kurulumu buradan başlatın."))
        scan = _accel_scan()
        tag = hiz.CPU if target == "cpu" else scan[2]["etiket"]
        allowed = _accel_can_rollback(scan) if target == "cpu" else _accel_can_install(scan)
        if not tag or not allowed:
            raise gr.Error(t("Bu sistem için uygun PyTorch paketi bulunamadı."))
        size_key = "cpu" if target == "cpu" else scan[2]["hedef"]
        need, free = hiz.SIZES[size_key][1], hiz.free_gb()
        if free is not None and free < need:
            raise gr.Error(t("Yeterli disk alanı yok: {free} GB boş, en az {need} GB gerekir.",
                             free=f"{free:.1f}", need=need))
        _accel["busy"] = True
        off, keep = gr.update(interactive=False), gr.update()

        def ui(msg, log_value=keep, buttons=off, status=keep, need_md=keep):
            return msg, log_value, buttons, buttons, status, need_md

        def done_ui(msg, log_value=keep):
            """Bitiş: durum, düğmeler ve not taze taramayla yeniden çizilir."""
            _accel["busy"] = False
            status, install, rollback, need_md = _accel_refresh(force=not _accel["restart"])
            return msg, log_value, install, rollback, status, need_md

        yield ui(t("PyTorch sürümleri kontrol ediliyor…"), gr.update(value="", visible=True))
        installed = hiz.installed_versions()
        try:
            versions = hiz.resolve(tag, installed)
        except OSError:
            yield done_ui(t("PyTorch indirme sunucusuna bağlanılamadı. İnternet bağlantınızı kontrol edin."),
                          gr.update(visible=False))
            return
        if not versions:
            yield done_ui(t("Bu sistem için uygun PyTorch paketi bulunamadı."), gr.update(visible=False))
            return
        cmd = hiz.install_command(tag, *versions, pip_version=installed.get("pip"))
        log.info("Hızlandırma kurulumu: %s", " ".join(cmd[1:]))
        lines = ["$ pip " + " ".join(cmd[4:])]
        working = "⏳ " + t("İndiriliyor ve kuruluyor… Pencereyi kapatmayın.")
        yield ui(working, "\n".join(lines))
        proc = hiz.start_install(cmd)
        last = perf_counter()
        for raw in proc.stdout:
            got = hiz.parse_progress(raw)
            if got:
                working = "⏳ " + t("İndiriliyor… {done} / {total} MB", done=got[0] // 2 ** 20,
                                    total=got[1] // 2 ** 20) + f" ({got[0] * 100 // got[1]}%)"
            elif raw.strip():
                lines = (lines + [raw.rstrip()])[-60:]
                if lines[-1].startswith("Installing collected packages"):
                    working = "⏳ " + t("İndiriliyor ve kuruluyor… Pencereyi kapatmayın.")
            if perf_counter() - last > 0.5:
                last = perf_counter()
                yield ui(working, "\n".join(lines))
        code = proc.wait()
        log_text = "\n".join(lines)
        if code != 0:
            log.warning("Hızlandırma kurulumu başarısız (çıkış kodu %s)", code)
            if hiz.build_of(hiz.probe_torch()) is None:
                ONARICI.yeniden_denetle()  # bozuk kaldıysa üstte "Onar" şeridi çıkar
                # pip normalde geri alır; alamadıysa (ör. disk doldu) bunu saklamıyoruz.
                msg = t("❌ Kurulum başarısız oldu (çıkış kodu {code}) ve PyTorch şu an okunamıyor. İnternet "
                        "bağlantısını ve disk alanını kontrol edip kurulumu tekrarlayın; ayrıntılar günlükte.",
                        code=code)
            else:
                msg = t("❌ Kurulum başarısız oldu (çıkış kodu {code}). Mevcut PyTorch korunur ve SesVer "
                        "eskisi gibi çalışır; ayrıntılar günlükte.", code=code)
            yield done_ui(msg, log_text)
            return
        _accel["restart"] = True  # bu süreçteki eski torch'la artık üretim yapılmasın
        yield ui("⏳ " + t("Kurulum doğrulanıyor…"), log_text)
        info = hiz.probe_torch()
        log_text += f"\n\ntorch {info.get('version') if info else '?'}"
        if target == "cpu":
            msg = t("✅ İşlemci (CPU) sürümü kuruldu.")
        elif info and info.get("cuda_ok"):
            msg = t("✅ Kurulum tamamlandı; {gpu} PyTorch tarafından görüldü.",
                    gpu=escape(info.get("device_name") or scan[2]["gpu"] or ""))
        else:
            msg = t("⚠️ Kurulum tamamlandı ama test sırasında ekran kartı görülemedi. Yeniden "
                    "başlattıktan sonra bu sayfadan durumu kontrol edin.")
        yield done_ui(msg, log_text)
    finally:
        _accel["busy"] = False
        _accel_lock.release()


# --- Hata raporu (kullanıcı onaylı; mailto + dosya, hiçbir şey kendiliğinden gönderilmez) ---------
# Rapor içeriği ve maskeleme hata_raporu.py'de; burada yalnız önizleme/onay arayüzü var.


def report_open_ui(include_prev=None):
    """“Hata raporu gönder”: raporu kurar ve önizleme kutusunu açar (henüz hiçbir şey açılmaz/gönderilmez)."""
    prev_exists = hata_raporu.PREV_LOG_PATH.is_file()
    if include_prev is None:  # varsayılan: önceki oturumun günlüğü hata içeriyorsa eklenir
        include_prev = prev_exists and hata_raporu.log_has_error()
    include_prev = bool(include_prev) and prev_exists
    report = hata_raporu.build_report(include_previous=include_prev)
    return (gr.update(visible=True), gr.update(visible=prev_exists, value=include_prev),
            report["text"], report, "")


def report_rebuild_ui(include_prev):
    report = hata_raporu.build_report(include_previous=bool(include_prev))
    return report["text"], report


def report_send_ui(report):
    """Onaydan sonra: dosyayı kaydet + klasörde göster + e-posta TASLAĞI aç (gönderen kullanıcıdır)."""
    if not report:
        raise gr.Error(t("Önce “Hata raporu gönder” ile raporu hazırlayın."))
    try:
        path, opened = hata_raporu.send(report)
    except OSError as exc:
        raise gr.Error(t("Rapor dosyası yazılamadı: {hata}", hata=f"{type(exc).__name__}: {exc}")) from exc
    return hata_raporu.send_message(path, opened, fmt_path=lambda p: f"`{p}`", fmt_addr=lambda a: f"**{a}**")


def report_copy_ui(report):
    if not report:
        raise gr.Error(t("Önce “Hata raporu gönder” ile raporu hazırlayın."))
    ok = hata_raporu.copy_to_clipboard(hata_raporu.clipboard_text(report))
    return hata_raporu.copy_message(ok, fmt_addr=lambda a: f"**{a}**")


def _report_panel(lang, visible=False):
    """“Hata raporu gönder” düğmesi + önizleme/onay kutusu. Düğmeyi döndürür (görünürlüğü dışarıdan yönetilir)."""
    button = gr.Button(t("Hata raporu gönder"), size="sm", visible=visible,
                       elem_classes=["sv-btn", "sv-mini", "sv-report-btn"])
    report = gr.State(None)
    # 1.4.4: önizleme ve onay sayfa içi kutu değil, açılır penceredir (bkz. _onay_penceresi / _MODAL_JS).
    with gr.Column(visible=False, elem_classes=["sv-modal"]) as box:
        with gr.Column(elem_classes=["sv-modal-box", "sv-report"]):
            consent, details = hata_raporu.consent_text()
            gr.Markdown(f"**{consent}** {details}", elem_classes=["sv-report-consent", "sv-modal-text"])
            prev = gr.Checkbox(label=t("Önceki oturumun günlüğünü de ekle"), value=False, visible=False)
            text = gr.Textbox(label=t("Rapor önizlemesi"), lines=12, max_lines=12, interactive=False,
                              elem_classes=["sv-report-text"])
            with gr.Row(elem_classes=["sv-report-actions"]):
                mail = gr.Button(t("E-posta uygulamasında aç"), size="sm", scale=0,
                                 elem_classes=["sv-btn", "sv-mini", "sv-mini-dark"])
                copy = gr.Button(t("Panoya kopyala"), size="sm", scale=0, elem_classes=["sv-btn", "sv-mini"])
                cancel = gr.Button(t("Vazgeç"), size="sm", scale=0, elem_classes=["sv-btn", "sv-mini", "sv-modal-cancel"])
            gr.Markdown(hata_raporu.recipient_text(f"**{hata_raporu.DESTEK_EPOSTA}**"), elem_classes=["sv-fine-md"])
            msg = gr.Markdown("", elem_classes=["sv-fine-md"])
    button.click(_in_lang(lambda: report_open_ui(), lang), outputs=[box, prev, text, report, msg],
                 show_progress="minimal")
    prev.input(_in_lang(report_rebuild_ui, lang), inputs=prev, outputs=[text, report], show_progress="minimal")
    mail.click(_in_lang(report_send_ui, lang), inputs=report, outputs=msg, show_progress="minimal")
    copy.click(_in_lang(report_copy_ui, lang), inputs=report, outputs=msg, show_progress="hidden")
    cancel.click(lambda: (gr.update(visible=False), None, ""), outputs=[box, report, msg], queue=False)
    return button


def _watch_failures(trigger, button, **run):
    """``trigger`` (ör. ``button.click``) → rapor düğmesini gizle → üretim (``run``) → üretim sırasında
    yeni bir hata kaydedildiyse düğmeyi göster. Üretim olayını döndürür (``.then``/``cancels`` için).

    Adımlar zincirlenir: gizleme + hata sayacı anlık görüntüsü üretimden ÖNCE kesinleşir (paralel
    olaylarda hızlı düşen bir üretim sayacı anlık görüntüden önce artırabiliyordu). Üretim
    işlevlerinin çıktıları ve API'leri değişmez.
    """
    seen = gr.State(0)
    event = trigger(lambda: (gr.update(visible=False), _ui_hata_sayisi()), outputs=[button, seen],
                    queue=False, show_progress="hidden").then(**run)
    event.then(lambda n: gr.update(visible=_ui_hata_sayisi() > int(n or 0)), inputs=seen,
               outputs=button, queue=False, show_progress="hidden")
    return event


def _ui_hata_sayisi():
    """Arayüzdeki üretimlerin hata sayısı: arka planda çalışan kuyruğun hataları sayılmaz (onlar
    kuyruk listesinde görünür); yoksa elle üretim beklerken düşen bir kuyruk öğesi bu sekmedeki
    “Hata raporu gönder” düğmesini yanlışlıkla gösterirdi."""
    return hata_raporu.error_count() - _kuyruk_hata_sayisi


def _update_toggle_ui(acik):
    """Ayarlar → "Açılışta güncellemeleri denetle" değişince ayarlar.json'a yazar."""
    acik = guncelleme.ayar_degistir(acik)
    return t("Kaydedildi: açılışta güncellemeler denetlenecek.") if acik else \
        t("Kaydedildi: açılışta güncelleme denetimi yapılmayacak.")


def _update_check_now_ui(lang):
    """Ayarlar → "Güncellemeleri şimdi denetle": o an GitHub'a bakar, sonucu hemen gösterir.

    Kullanıcı bastığı için açılış ayarı kapalıyken de çalışır. İstek sürerken düğme pasif ve
    "Denetleniyor…" yazar; art arda basma ya da ikinci sekme yeni istek atmaz
    (guncelleme.elle_denetle tek uçuş). 1.4.5: yeni sürümün doğrulanabilir kurulum dosyası varsa ve bu
    SesVer Windows kurulum programıyla kurulmuşsa "Şimdi güncelle" düğmesi görünür."""
    def denetle():
        yield (gr.update(value=t("Denetleniyor…", lang), interactive=False),
               gr.update(value="", visible=False), gr.update())
        sonuc = guncelleme.elle_denetle()
        uygun = bool(sonuc.durum == "yeni" and sonuc.kurulum is not None and guncelleme_kur.guncellenebilir())
        yield (gr.update(value=t("Güncellemeleri şimdi denetle", lang), interactive=True),
               gr.update(value=guncelleme.denetim_html(sonuc, lang=lang, guncellenebilir=uygun), visible=True),
               gr.update(visible=uygun, interactive=True))
    return denetle


# --- Uygulama içinden güncelleme (1.4.5, yalnız Windows kurulum programıyla kurulmuş SesVer) -------
# İndirme/doğrulama/kurulum guncelleme_kur.py'de; burada yalnız arayüz: ilerleme şeridi, durdurma,
# kuyrukta iş varken açılır pencere, hata iletisi (her zaman Release sayfası bağlantısıyla).
_GUNCELLEYICI = guncelleme_kur.Guncelleyici()
_GUNCELLEME_YOKLAMA_SN = 0.25


def _guncelleme_engeli():
    """Kapanmadan önce kullanıcıya sorulacak işler: (kuyrukta bekleyen + süren üretim sayısı,
    süren elle üretim var mı). Kuyruk kaydı okunamazsa (0, ...) döner; güncellemeyi engellemez."""
    kuyruktaki, calisiyor = 0, False
    try:
        k = _kuyruk()
        d = k.durum()
        s = d.get("sayilar") or {}
        kuyruktaki = int(s.get(kq.BEKLIYOR, 0)) + int(s.get(kq.URETILIYOR, 0))
        calisiyor = bool(k.calisiyor)
        elle = int(d.get("elle_bekleyen") or 0) > 0
    except Exception as exc:  # noqa: BLE001
        log.info("Güncelleme öncesi kuyruk okunamadı (%s).", exc)
        elle = False
    # Kuyruk çalışmıyorken model kilidi tutuluyorsa elle bir üretim (Üret, adaylar) sürüyordur.
    elle = elle or (_model_lock.locked() and not calisiyor)
    return kuyruktaki, elle


def _guncelle_ui(lang, onayli=False):
    """"Şimdi güncelle" (onayli=False) ve açılır penceredeki "Kapat ve güncelle" (onayli=True).

    Çıktılar: (Şimdi güncelle, ilerleme şeridi, İndirmeyi durdur, sonuç şeridi, pencere, pencere metni).
    Kuyrukta iş varsa önce pencere açılır ve indirme başlamaz; indirme sırasında iş eklendiyse pencere
    kurulumdan hemen önce açılır (indirilen, doğrulanmış dosya bekler, yeniden inmez)."""
    gizle = gr.update(visible=False)

    def cikti(go=None, prog=None, stop=None, sonuc=None, kap=None, msg=None):
        return tuple(gr.update() if x is None else x for x in (go, prog, stop, sonuc, kap, msg))

    def hata(neden, sayfa=None):
        return cikti(go=gr.update(visible=True, interactive=True), prog=gizle, stop=gizle, kap=gizle,
                     sonuc=gr.update(value=guncelleme.kurulum_hata_html(neden, sayfa, lang), visible=True))

    def sor(kuyruktaki, elle):
        return cikti(go=gr.update(visible=True, interactive=True), prog=gizle, stop=gizle,
                     kap=gr.update(visible=True), msg=guncelleme.kapanma_uyarisi(kuyruktaki, elle, lang))

    def akis():
        if not guncelleme_kur.guncellenebilir():
            yield cikti(go=gizle, kap=gizle)
            return
        if _accel["busy"] or ONARICI.suruyor():
            yield hata("mesgul")
            return
        engel = _guncelleme_engeli()
        if any(engel) and not onayli:
            yield sor(*engel)
            return
        # İndirme sürerken "Şimdi güncelle" gizlenir (yerini ilerleme şeridi ve "İndirmeyi durdur" alır).
        yield cikti(go=gizle, kap=gizle, sonuc=gizle,
                    prog=gr.update(value=guncelleme.ilerleme_html({"asama": "denetleniyor"}, lang),
                                   visible=True))
        sayfa = None
        hazir = _GUNCELLEYICI.hazir()
        if hazir is not None:
            kurulum = hazir[0]
        else:
            sonuc = guncelleme.elle_denetle()
            sayfa = sonuc.sayfa or None
            if sonuc.durum == "hata":
                yield hata(sonuc.neden)
                return
            if sonuc.durum == "guncel":
                yield cikti(go=gizle, prog=gizle, stop=gizle,
                            sonuc=gr.update(value=guncelleme.denetim_html(sonuc, lang=lang), visible=True))
                return
            if sonuc.kurulum is None:
                yield hata("kurulum_yok", sayfa)
                return
            kurulum = sonuc.kurulum
        _GUNCELLEYICI.baslat(kurulum)  # sürüyorsa yeni indirme açmaz; aşağıda sürenin ilerlemesi izlenir
        onceki = None
        try:
            while True:
                d = _GUNCELLEYICI.anlik()
                if d["asama"] not in ("indiriliyor", "dogrulaniyor"):
                    break
                metin = guncelleme.ilerleme_html(d, lang)
                if metin != onceki:
                    onceki = metin
                    yield cikti(prog=gr.update(value=metin, visible=True), stop=gr.update(visible=True))
                sleep(_GUNCELLEME_YOKLAMA_SN)
        except GeneratorExit:  # sayfa kapandı: indirme yarım kalmasın diye durdurulur (dosya silinir)
            _GUNCELLEYICI.iptal()
            raise
        d = _GUNCELLEYICI.anlik()
        if d["asama"] == "iptal":
            _bildir(t("İndirme durduruldu.", lang))
            yield cikti(go=gr.update(visible=True, interactive=True), prog=gizle, stop=gizle)
            return
        if d["asama"] != "hazir":
            yield hata(d.get("neden", "yanit"), sayfa)
            return
        engel = _guncelleme_engeli()
        if any(engel) and not onayli:
            yield sor(*engel)
            return
        yield cikti(stop=gizle, go=gizle, prog=gr.update(
            value=guncelleme.ilerleme_html({"asama": "kuruluyor", "surum": kurulum.surum}, lang), visible=True))
        try:
            _GUNCELLEYICI.kur()
        except guncelleme_kur.IndirmeHatasi as exc:
            yield hata(exc.neden, sayfa)
    return akis


def _guncelleme_durdur():
    _GUNCELLEYICI.iptal()


def _settings_tab():
    """Ayarlar sekmesi: ekran kartı algılama ve hızlandırmalı PyTorch kurulumu + sorun bildirme."""
    lang = i18n.get_lang()
    with gr.Row(equal_height=False, elem_classes=["sv-grid"]):
        with gr.Column(scale=7, min_width=340, elem_classes=["sv-frame"]):
            _html(
                f'<div class="sv-frame-bar"><div class="sv-chips">'
                f'<span class="sv-chip">{_svg(_IC_CPU)}{t("Donanım")}</span></div>'
                f'<span class="sv-chip sv-chip-dark">{_svg(_IC_LOCK)}{t("Yerel")}</span></div>'
            )
            with gr.Column(elem_classes=["sv-panel"]):
                _head(_IC_CPU, t("Ekran kartı hızlandırma"),
                      t("SesVer ekran kartınızı otomatik algılar; uygunsa doğru PyTorch sürümünü buradan "
                        "kurar. Hiçbir şeye dokunmazsanız SesVer bugünkü gibi çalışmaya devam eder."))
                status = gr.Markdown(t("Donanım taranıyor…"), elem_classes=["sv-status", "sv-accel-status"])
                need = gr.Markdown("", visible=False, elem_classes=["sv-fine-md"])
                with gr.Row():
                    install = gr.Button(t("Hızlandırmayı etkinleştir"), variant="primary", visible=False,
                                        elem_classes=["sv-btn", "sv-btn-primary", "sv-ic-download"])
                    rollback = gr.Button(t("İşlemci (CPU) sürümüne geri dön"), visible=False,
                                         elem_classes=["sv-btn", "sv-btn-soft", "sv-ic-undo"])
                    rescan = gr.Button(t("Yeniden tara"), elem_classes=["sv-btn", "sv-btn-soft", "sv-ic-refresh"])
                result = gr.Markdown("", elem_classes=["sv-fine-md"])
                log_box = gr.Textbox(label=t("Kurulum günlüğü"), lines=10, max_lines=16, interactive=False,
                                     visible=False, autoscroll=True, elem_classes=["sv-accel-log"])
                _html('<p class="sv-fine">' + t(
                    "<b>Neden yeniden başlatma?</b> PyTorch'un işlemci (CPU), NVIDIA (CUDA) ve AMD (ROCm) "
                    "sürümleri ayrı paketlerdir; çalışan uygulama kullandığı sürümü değiştiremez. "
                    "Apple Silicon Mac'te ekran kartı zaten kullanılır.") + "</p>")
        with gr.Column(scale=5, min_width=300, elem_classes=["sv-side"]):
            with gr.Column(elem_classes=["sv-card"]):
                _head(_IC_SHIELD, t("Sorun bildir / Hata raporu gönder"),
                      t("Bir sorun yaşarsanız teknik raporu (sistem bilgisi ve günlüğün son satırları) "
                        "e-postayla geliştiriciye gönderebilirsiniz. Önce raporu görürsünüz; hiçbir şey "
                        "kendiliğinden gönderilmez."))
                _report_panel(lang, visible=True)
            with gr.Column(elem_classes=["sv-card"]):
                _head(_IC_CLOUD, t("Güncellemeler"),
                      t("Bu sürüm: <b>v{surum}</b>. Açılışta yalnız GitHub'daki son sürüm numarasına "
                        "bakılır (tek bir istek, en fazla 3 sn); hiçbir kişisel veri gönderilmez.",
                        surum=escape(surum.__version__)))
                # Değer sabit verilir; Ayarlar açılınca yenilenir (_build_page). Çağrılabilir değer
                # (value=fonksiyon) Gradio'da her sayfa için önceki sayfaların yükleme olaylarını da
                # biriktiriyordu: /ar'da 21, /ja'da 66 kuyruk isteği → "currently busy" (max_size=8).
                update_check = gr.Checkbox(
                    label=t("Açılışta güncellemeleri denetle"), value=guncelleme.ayar_acik_mi(),
                    elem_classes=["sv-update-toggle"])
                update_now = gr.Button(t("Güncellemeleri şimdi denetle"), size="sm",
                                       elem_classes=["sv-btn", "sv-btn-soft", "sv-ic-refresh", "sv-update-now"])
                update_result = _html("", visible=False, elem_classes=["sv-update-result"])
                # 1.4.5: yalnız Windows kurulum programıyla kurulmuş SesVer'de ve yeni sürümün doğrulanabilir
                # kurulum dosyası varsa görünür (_guncelleme_bildirimi, _update_check_now_ui).
                update_go = gr.Button(t("Şimdi güncelle"), variant="primary", visible=False, elem_id="sv-update-go",
                                      elem_classes=["sv-btn", "sv-btn-primary", "sv-ic-download", "sv-update-go"])
                update_prog = _html("", visible=False, elem_classes=["sv-update-result", "sv-update-progress"])
                update_stop = gr.Button(t("İndirmeyi durdur"), size="sm", visible=False,
                                        elem_classes=["sv-btn", "sv-btn-soft", "sv-ic-stop", "sv-update-stop"])
    update_onay = _onay_penceresi(t("Kapat ve güncelle"))
    # "Kaydedildi: …" anlık bildirimdir (1.4.4), kutunun altında kalıcı yazı değil. Bildirim kuyruk ister.
    update_check.input(_bildirerek(_update_toggle_ui, lang), inputs=update_check,
                       show_progress="hidden", concurrency_limit=None, concurrency_id="sv-ayar")
    # trigger_mode="once": istek sürerken yeni tıklama yok sayılır; ayrıca sunucuda tek uçuş.
    update_now.click(_update_check_now_ui(lang), outputs=[update_now, update_result, update_go], trigger_mode="once",
                     concurrency_limit=1, concurrency_id="sv-guncelleme-elle", show_progress="hidden",
                     api_visibility="private")
    # "Şimdi güncelle": indirme arka planda (tek indirme, guncelleme_kur.Guncelleyici); olay ilerlemeyi
    # yoklar. Kendi sınırsız havuzunda: ses üretimini beklemez, onu bekletmez.
    upd_out = [update_go, update_prog, update_stop, update_result, update_onay.kap, update_onay.msg]
    update_go.click(_guncelle_ui(lang), outputs=upd_out, trigger_mode="once", show_progress="hidden",
                    concurrency_limit=None, concurrency_id="sv-guncelleme-kur", api_visibility="private")
    update_onay.yes.click(lambda: gr.update(visible=False), outputs=update_onay.kap, queue=False,
                          show_progress="hidden").then(
        _guncelle_ui(lang, onayli=True), outputs=upd_out, show_progress="hidden", concurrency_limit=None,
        concurrency_id="sv-guncelleme-kur", api_visibility="private")
    update_onay.no.click(lambda: gr.update(visible=False), outputs=update_onay.kap, queue=False,
                         show_progress="hidden")
    update_stop.click(_guncelleme_durdur, queue=False, show_progress="hidden", api_visibility="private")
    refresh_out = [status, install, rollback, need]

    def enable_gpu():
        yield from _accel_install_ui("gpu")

    def back_to_cpu():
        yield from _accel_install_ui("cpu")

    install_out = [result, log_box, install, rollback, status, need]
    install.click(enable_gpu, outputs=install_out, concurrency_limit=1, show_progress="hidden")
    rollback.click(back_to_cpu, outputs=install_out, concurrency_limit=1, show_progress="hidden")
    scanning_msg = t("Donanım taranıyor…")

    def scanning(force=False):
        # Tarama (~3 sn) sürerken Gradio'nun ham "processing | 2.1s" sayacı yerine (1.4.1 ilkesi: ham
        # ilerleme satırı gösterilmez) kısa, çevrilmiş bir durum. Önbellekteki tarama anında döner (ileti
        # yanıp sönmesin); kurulum sürerken durum iletisine dokunulmaz.
        if not force and (ONARICI.bozuk() or ONARICI.suruyor()):
            return _accel_block_reason(lang)
        if _accel["busy"] or (not force and _accel["scan"] is not None):
            return gr.update()
        return scanning_msg

    rescan.click(lambda: scanning(force=True), outputs=status, queue=False, show_progress="hidden").then(
        lambda: _accel_refresh(force=True), outputs=refresh_out, show_progress="hidden")
    return (lambda: _accel_refresh(), refresh_out, update_check, scanning,
            SimpleNamespace(result=update_result, go=update_go))


# --- Üretim kuyruğu: akşam sıraya koy, sabah sonuçları gör ------------------------------
# Çekirdek kuyruk.py'de (kalıcı kayıt, tek işçi, uzun metin parçaları, uyku engeli, ozet.txt);
# metin/HTML parçaları kuyruk_arayuz.py'de. Burada: model çağrısı (uret_fn), efekt, hata
# sınıflandırma ve arayüz bağlantısı. Kuyruk ilk kullanımda kurulur (arayüz kurulurken diske
# yazılmaz). Kuyruk işçisi model kilidini elle üretimle paylaşır; elle Üret parça arasında
# araya girer (_elle_oncelikli).

_KUYRUK = None
_KUYRUK_KURULUM = Lock()
_kuyruk_hata_sayisi = 0  # kuyruk işçisinin kaydettiği hatalar (_ui_hata_sayisi bunları düşer)
_kuyruk_ortam_onbellek = {"zaman": -1e9, "pilde": None}
_IC_QUEUE = '<path d="M4 6.5h11M4 12h11M4 17.5h6"/><path d="m15.5 14.5 5 3-5 3z"/>'
_IC_UPLOAD = '<path d="M12 16V4m-5 5 5-5 5 5M5 20h14"/>'
_IC_PLUS = '<path d="M12 5v14M5 12h14"/>'


class KuyrukUretimHatasi(Exception):
    """Kuyruk öğesine özgü, kodu bilinen üretim hatası (ör. referans kopyası silinmiş)."""

    def __init__(self, kod):
        super().__init__(kod)
        self.kod = kod


def _kuyruk():
    """Süreç genelindeki tek kuyruk (ilk çağrıda kurulur; açılışta yarıda kalanı beklemeye alır)."""
    global _KUYRUK
    with _KUYRUK_KURULUM:
        if _KUYRUK is None:
            _KUYRUK = kq.Kuyruk(
                cikti_dir=OUTPUT_DIR, uret_fn=_kuyruk_parca_uret, efekt_fn=_kuyruk_efekt,
                siniflandir=_kuyruk_siniflandir, blok_fn=_accel_block_reason, temizlik_fn=_kuyruk_temizlik,
                ceviri=lambda s, **kw: t(s, **kw), hata_metni=qa.hata_metni)
        return _KUYRUK


def _kuyruk_istek_ayarlari(istek):
    """Kuyruk isteği → (referans, talimat, referans metni, adım sayısı, günlük kipi).

    Kip kuralları elle üretimle aynıdır: rastgele → referanssız; kayıtlı ses + Nötr → devam;
    kayıtlı ses + duygu → kontrollü klon; klon → referans (+ varsa metni) ve duygu.
    """
    instruction = EMOTIONS.get(istek.get("duygu"))
    steps = QUALITY.get(istek.get("kalite"), 10)
    ref = istek.get("ref_yol")
    if istek.get("tur") == "klon":
        return ref, instruction, istek.get("ref_metin") or None, steps, "kuyruk-klon"
    if (istek.get("ses_id") or RANDOM_VOICE) == RANDOM_VOICE:
        return None, instruction, None, steps, "kuyruk-rastgele"
    if instruction:
        return ref, instruction, None, steps, "kuyruk-kontrollu-klon"
    return ref, None, istek.get("ref_metin") or None, steps, "kuyruk-devam"


def _kuyruk_parca_uret(istek, hedef):
    """Kuyruk işçisinin uret_fn'i: tek parçayı `hedef` WAV'ına yazar, hatada istisna fırlatır.

    generate_audio ile aynı model, kilit ve tek seferlik GPU→CPU geçişi; ama ileti üretmez
    (işçi iş parçacığında arayüz dili yoktur) ve 500 karakter sınırını parça zaten sağlar.
    """
    # Elle üretimdeki gibi: parça metni ve referans metni modele gitmeden maskeye girer; kütüphane
    # uyarısı, ilerleme çıktısı ya da traceback sesver_log.txt'ye metni yazamaz. Önceki oturumdan
    # kalan (kuyruk.json'dan yüklenen) öğeler de bu yoldan geçer (siberguvenlik 1.3.0 bulgu A).
    hata_raporu.remember_private(istek.get("metin"), istek.get("ref_metin"))
    ONARICI.bekle()
    if ONARICI.bozuk():
        raise KuyrukUretimHatasi("torch")
    reference, instruction, prompt_text, steps, kip = _kuyruk_istek_ayarlari(istek)
    if reference:
        try:
            if not 1 <= sf.info(reference).duration <= 30:
                raise ValueError("referans süresi")
        except (OSError, RuntimeError, ValueError) as exc:
            raise KuyrukUretimHatasi("ref_okunamadi") from exc
    with _model_lock:
        model = get_model()
        _mode, kwargs = _build_kwargs(istek["metin"], reference, instruction, prompt_text, steps,
                                      voice_id=istek.get("ses_id") or "klon", log_mode=kip)
        try:
            wav = model.generate(**kwargs)
        except Exception as exc:
            code, _reason = hata_raporu.classify_error(exc)
            if code not in ("cuda_kernel", "cuda_oom") or _gpu_disabled:
                raise
            log.warning("kuyruk: ekran kartı hatası (%s), bu oturumda CPU'ya tek seferlik geçiliyor", code)
            model = _reload_model_cpu()
            wav = model.generate(**kwargs)
        sf.write(str(hedef), wav, model.tts_model.sample_rate)


def _kuyruk_efekt(ham, hedef, efektler):
    """Birleşmiş ham sesin efektli kopyası (ham dosya korunur; apply_effects_ui eski kopyaları sildiği
    için kullanılmaz)."""
    audio, sr = sf.read(str(ham), dtype="float32", always_2d=True)
    out = fx.apply(audio.mean(axis=1), sr, fx.clean_settings(efektler))
    sf.write(str(hedef), out, sr, subtype="PCM_16")


def _kuyruk_siniflandir(exc, oge):
    """Hata kaydı (metin günlükten/rapordan maskelenir) + kuyruğun saklayacağı hata kodu."""
    global _kuyruk_hata_sayisi
    entry = hata_raporu.record_error(exc, redact=[oge.get("metin"), oge.get("ref_metin")], where="kuyruk")
    _kuyruk_hata_sayisi += 1
    if entry["code"] == "torch":
        ONARICI.yeniden_denetle()  # arka planda; sonraki öğe sonucu bekler (_kuyruk_parca_uret)
    return getattr(exc, "kod", None) or entry["code"]


def _kuyruk_temizlik():
    """Her parçadan sonra: çöp toplama, MPS/CUDA önbelleği; günlüğe yalnız boş bellek yazılır."""
    import gc
    import sys
    gc.collect()
    torch = sys.modules.get("torch")
    try:
        if torch is not None:
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
                torch.mps.empty_cache()
    except Exception:  # noqa: BLE001 — önbellek boşaltılamasa da kuyruk sürer
        pass
    mem = hata_raporu.memory_info()
    if mem and mem[1]:
        log.info("kuyruk: boş bellek %.1f GB", mem[1] / 1024 ** 3)


def _kuyruk_ortam():
    """(pilde mi, model diskte mi, çıktı diskinde boş GB). Pil okuması 60 sn önbelleklenir."""
    import shutil
    import time
    import uyku_engeli
    now = time.monotonic()
    if now - _kuyruk_ortam_onbellek["zaman"] > 60:
        _kuyruk_ortam_onbellek.update(zaman=now, pilde=uyku_engeli.pilde_mi())
    # Model bellekte ya da önbellekte mi (generate_audio'daki ilk üretim iletisiyle aynı karar).
    model_var = _model_durumu() != "yok"
    try:
        hedef = OUTPUT_DIR if OUTPUT_DIR.exists() else OUTPUT_DIR.parent
        bos_gb = shutil.disk_usage(hedef).free / 1024 ** 3
    except OSError:
        bos_gb = None
    return _kuyruk_ortam_onbellek["pilde"], model_var, bos_gb


def _kuyruk_ses_ayarlari(voice_id):
    """Kütüphanedeki seçim → kuyruk öğesinin ses alanları (referans kuyruk/ref'e kopyalanır)."""
    voice_id = voice_id or RANDOM_VOICE
    if voice_id == RANDOM_VOICE:
        return {"ses_id": kq.RASTGELE, "ses_adi": "Rastgele ses", "ref_kaynak": None, "ref_metin": None}
    voice = vlib.get_voice(voice_id)
    if not voice:
        raise gr.Error(t("Seçili ses bulunamadı; kütüphaneden yeniden seçin."))
    return {"ses_id": voice_id, "ses_adi": voice["ad"], "ref_kaynak": voice["ref_wav"],
            "ref_metin": voice["ref_text"]}


def _kuyruga_ekle(tur, text, **ayarlar):
    k = _kuyruk()
    try:
        oge = k.ekle(tur, text, **ayarlar)
    except kq.KuyrukHatasi as exc:
        raise gr.Error(qa.red_metni(exc.kod, exc.bilgi)) from None
    ogeler = k.durum()["ogeler"]
    sira = next((i for i, o in enumerate(ogeler, 1) if o["id"] == oge["id"]), len(ogeler))
    if oge["parca_sayisi"] > 1:
        msg = t("**Kuyruğa eklendi:** listede {sira}. sırada; {n} parçaya bölündü, sonunda tek dosya olur.",
                sira=sira, n=oge["parca_sayisi"])
    else:
        msg = t("**Kuyruğa eklendi:** listede {sira}. sırada.", sira=sira)
    if k.calisiyor:
        return msg + " " + t("Kuyruk çalışıyor; sırası gelince üretilecek.")
    return msg + " " + t("Başlatmak için sağ üstteki **Kuyruk** düğmesine basın.")


def kuyruga_ekle_kutuphane_ui(text, emotion, quality, voice_id, *fx_vals):
    """Ses Kütüphanesi → “Kuyruğa ekle”: o anki ses, duygu, kalite ve efektlerin anlık görüntüsü."""
    ayarlar = _kuyruk_ses_ayarlari(voice_id)
    efektler = _fx_settings(*fx_vals) if fx_vals else []
    return _kuyruga_ekle("kutuphane", text, duygu=emotion or "Nötr", kalite=quality or "Dengeli",
                         efektler=efektler, **ayarlar)


def kuyruga_ekle_klon_ui(text, reference_audio, emotion, prompt_text):
    """Ses Klonlama → “Kuyruğa ekle”: referans ses kuyruk klasörüne kopyalanır (geçici dosya silinse de
    gece üretilebilsin). Klonda kalite/efekt yok (bugünkü davranış)."""
    if not reference_audio:
        raise gr.Error(t("Önce bir referans ses yükleyin."))
    gecici.dokun(reference_audio)
    try:
        if not 1 <= sf.info(reference_audio).duration <= 30:
            raise ValueError("referans süresi")
    except (OSError, RuntimeError, ValueError) as exc:
        raise gr.Error(t("Referans ses okunamadı. 1–30 saniyelik geçerli bir WAV yükleyin.")) from exc
    return _kuyruga_ekle("klon", text, ses_adi=f"Klon ({Path(reference_audio).stem[:40]})",
                         ref_kaynak=reference_audio, ref_metin=(prompt_text or "").strip() or None,
                         duygu=emotion or "Nötr", kalite="Dengeli")


def _kuyruk_gorunum():
    """Kuyruk görünümünün tüm parçaları (sıra _queue_wiring'deki `view` listesiyle aynı) ve sürüm."""
    k = _kuyruk()
    d = k.durum()
    etiket, sinif = qa.ust_dugme(d)
    ana_etiket, ana_etkin, durdur_mu = qa.ana_dugme(d)
    neden = qa.duraklatma_metni(d)
    calisiyor = d["durum"] in (kq.CALISIYOR, kq.DURUYOR)
    klasor = d.get("oturum_klasoru")
    pilde, model_var, bos_gb = _kuyruk_ortam()
    return (
        gr.update(value=etiket, elem_classes=["sv-btn", "sv-topbtn", "sv-top-kuyruk", sinif]),
        gr.update(visible=qa.banner_gorunur_mu(d)),
        qa.banner_html(d),
        # Özet, duraklatma nedeni ve liste tek blokta (boş bloklar araya boşluk koymasın).
        '<div class="sv-qview">' + qa.ozet_html(d)
        + (f'<div class="sv-qnote">{escape(neden)}</div>' if neden else "") + qa.liste_html(d) + "</div>",
        qa.simdi_html(d),
        qa.gece_html(d, pilde, model_var, bos_gb),
        gr.update(value=ana_etiket, interactive=ana_etkin,
                  elem_classes=["sv-btn", "sv-btn-primary"] + (["sv-ic-pause"] if durdur_mu else [])),
        gr.update(interactive=d["sayilar"][kq.BITTI] > 0 and not d["salt_okunur"]),
        gr.update(visible=bool(d["ogeler"]) and not calisiyor and not d["salt_okunur"]),
        gr.update(visible=bool(klasor and Path(klasor).is_dir())),
    ), d["surum"]


def kuyruk_komut_ui(act, oid):
    """Listedeki düğmeler: yukari, asagi, cikar, yeniden, dinle, klasor. (oynatıcı güncellemesi) döner."""
    k = _kuyruk()
    try:
        if act == "yukari":
            k.yukari(oid)
        elif act == "asagi":
            k.asagi(oid)
        elif act == "cikar":
            k.cikar(oid)
        elif act == "yeniden":
            k.yeniden_dene(oid)
        elif act in ("dinle", "klasor"):
            oge = next((o for o in k.durum()["ogeler"] if o["id"] == oid), None)
            yol = oge and (oge.get("efektli") or oge.get("cikti"))
            if not yol or not Path(yol).is_file():
                raise kq.KuyrukHatasi("oge_yok")
            if act == "dinle":
                return yol
            hata_raporu.reveal(yol)
    except kq.KuyrukHatasi as exc:
        gr.Warning(qa.red_metni(exc.kod, exc.bilgi))
    return None


def kuyruk_baslat_durdur_ui():
    k = _kuyruk()
    if k.calisiyor:
        k.durdur()
        gr.Info(t("Şu anki parça bitince kuyruk duracak. Kalan öğeler kaybolmaz."))
        return
    ONARICI.bekle()
    blocked = _accel_block_reason()
    if blocked:
        gr.Warning(blocked)
        return
    try:
        k.baslat()
    except kq.KuyrukHatasi as exc:
        gr.Warning(qa.red_metni(exc.kod, exc.bilgi))
        return
    import uyku_engeli
    if uyku_engeli.pilde_mi():
        gr.Warning(t("Bilgisayar pilde çalışıyor. Gece boyu sürmesi için prize takın ve kapağı açık bırakın."))


def _ses_bulucu():
    """İçe aktarma: hücredeki ses adı → kayıtlı ses (Türkçe/İngilizce yazım ve hazır seslerin tüm
    çevirileri kabul edilir; büyük/küçük harf ve Türkçe harf farkı gözetilmez)."""
    tablo = {}
    for v in vlib.list_voices():
        adlar = {v["ad"]} | (i18n.all_translations(v["ad"]) if v["hazir"] else set())
        for ad in adlar:
            tablo.setdefault(ice_aktarma.katla(ad), {"id": v["id"], "ad": v["ad"], "ref_wav": v["ref_wav"],
                                                    "ref_text": v["ref_text"]})
    return lambda ad: tablo.get(ice_aktarma.katla(ad))


def _ice_ayarlar(ses_id, duygu, kalite):
    try:
        ses = _kuyruk_ses_ayarlari(ses_id)
    except gr.Error:
        ses = _kuyruk_ses_ayarlari(RANDOM_VOICE)
    return dict(ses, tur="kutuphane", duygu=duygu or "Nötr", kalite=kalite or "Dengeli", efektler=[])


def _ice_hesapla(yol, ses_id, duygu, kalite, kip, kalan_yer):
    csv_mi = Path(yol).suffix.lower() == ".csv"
    # Boyut okumadan önce denetlenir; okuma da sınırla kesilir (dosya bu arada büyüse bile).
    sinir = ice_aktarma.DOSYA_EN_FAZLA_BAYT
    if Path(yol).stat().st_size > sinir:
        return ice_aktarma.Onizleme(hata="dosya_buyuk"), csv_mi
    with Path(yol).open("rb") as f:
        veri = f.read(sinir + 1)
    ayar = _ice_ayarlar(ses_id, duygu, kalite)
    if csv_mi:
        return ice_aktarma.onizle_csv(veri, ayar, ses_bul=_ses_bulucu(), kalan_yer=kalan_yer), csv_mi
    return ice_aktarma.onizle_txt(veri, kip or "paragraf", ayar, kalan_yer=kalan_yer), csv_mi


def ice_onizle_ui(yol, ses_id, duygu, kalite, kip):
    """İçe aktarma önizlemesi: (dosya bilgisi + özet + uyarı + tablo HTML'i, ekle düğmesi). Kuyruğa EKLEMEZ."""
    if not yol:
        return "", gr.update(value=t("Kuyruğa ekle"), interactive=False)
    kuyrukta = len(_kuyruk().durum()["ogeler"])
    try:
        tum, csv_mi = _ice_hesapla(yol, ses_id, duygu, kalite, kip, 10 ** 6)
        sinirli, _ = _ice_hesapla(yol, ses_id, duygu, kalite, kip, kq.KUYRUK_EN_FAZLA - kuyrukta)
    except OSError:
        return ('<div class="sv-qwarnbox">' + escape(t("Dosya okunamadı.")) + "</div>",
                gr.update(value=t("Kuyruğa ekle"), interactive=False))
    ozet, uyari, tablo, n = qa.ice_onizleme(tum, sinirli, kuyrukta)
    dosya = "" if tum.hata else qa.ice_dosya_html(Path(yol).name, tum, csv_mi)
    etiket = t("{n} öğeyi kuyruğa ekle", n=n) if n else t("Eklenecek öğe yok")
    return ('<div class="sv-qview">' + dosya + ozet + uyari + tablo + "</div>",
            gr.update(value=etiket, interactive=n > 0))


def ice_ekle_ui(yol, ses_id, duygu, kalite, kip):
    """Onaydan sonra: önizlemedeki öğeler kuyruğa eklenir (hepsi ya da hiçbiri). Eklenen sayısı döner."""
    if not yol:
        raise gr.Error(t("Önce bir TXT ya da CSV dosyası seçin."))
    k = _kuyruk()
    sinirli, _ = _ice_hesapla(yol, ses_id, duygu, kalite, kip,
                              kq.KUYRUK_EN_FAZLA - len(k.durum()["ogeler"]))
    if sinirli.hata or not sinirli.ogeler:
        raise gr.Error(t("Eklenecek öğe yok."))
    try:
        eklenen = k.ekle_toplu(sinirli.istekler())
    except kq.KuyrukHatasi as exc:
        raise gr.Error(qa.red_metni(exc.kod, exc.bilgi)) from None
    log.info("kuyruk: içe aktarma %d öğe ekledi (%d satır reddedildi)", len(eklenen), len(sinirli.reddedilen))
    return len(eklenen)


def _sablon_yolu(lang):
    """İndirilebilir örnek CSV (UTF-8 BOM, `;`): Türkçe sayfada Türkçe, diğerlerinde İngilizce başlıklar."""
    import tempfile
    dil = "tr" if lang == i18n.DEFAULT else "en"
    yol = Path(tempfile.gettempdir()) / "sesver-sablon" / ("kuyruk-ornegi.csv" if dil == "tr" else "queue-template.csv")
    try:
        yol.parent.mkdir(parents=True, exist_ok=True)
        veri = ice_aktarma.sablon_csv(dil)
        if not yol.is_file() or yol.read_bytes() != veri:
            yol.write_bytes(veri)
    except OSError:
        return None
    return str(yol)


def _voice_choices():
    return [("🎲 " + t("Rastgele ses"), RANDOM_VOICE)] + [(_voice_name(v), v["id"]) for v in vlib.list_voices()]


def _ice_penceresi():
    """Dosyadan içe aktarma penceresi (taslak D). Tek pencere, iki giriş: üst çubuk ve Kuyruk."""
    # 1.4.4: içe aktarma önizlemesi (onaylamadan hiçbir şey eklenmez) açılır pencerede; liste arkada kalır.
    with gr.Column(visible=False, elem_classes=["sv-modal"]) as ice_col:
        with gr.Column(elem_classes=["sv-modal-box", "sv-modal-wide", "sv-import"]):
            with gr.Row(elem_classes=["sv-import-top"]):
                _head(_IC_UPLOAD, t("Dosyadan içe aktar"),
                      t("Önizleme: onaylamadan kuyruğa hiçbir şey eklenmez. Dosya yalnız bu bilgisayarda okunur."))
                ice_close = gr.Button(t("✕ Kapat"), size="sm", scale=0, elem_classes=["sv-btn", "sv-mini"])
            ice_file = gr.File(label=t("TXT ya da CSV dosyası"), file_types=[".txt", ".csv"], type="filepath",
                               elem_classes=["sv-file"])
            with gr.Row(elem_classes=["sv-import-cols"]):
                ice_voice = gr.Dropdown(choices=_voice_choices(), value=RANDOM_VOICE, filterable=False,
                                        label=t("Varsayılan ses (sütunu boş satırlar)"), min_width=200)
                ice_emotion = gr.Dropdown(choices=_choices(EMOTIONS), value="Nötr", label=t("Duygu"),
                                          filterable=False, min_width=150)
                ice_quality = gr.Dropdown(choices=_choices(QUALITY), value="Dengeli", label=t("Kalite"),
                                          filterable=False, min_width=150)
                ice_mode = gr.Radio(choices=[(t("Tamamı tek öğe"), "tek"), (t("Her paragraf ayrı öğe"), "paragraf")],
                                    value="paragraf", label=t("TXT dosyasında"), min_width=220,
                                    elem_classes=["sv-emotion", "sv-plain"])
            ice_view = _html("")
            _html('<p class="sv-fine">' + t("<b>Reddedilen satırlar</b> eklenmez; dosyayı düzeltip yeniden "
                                            "yükleyebilirsiniz. Sütun adları Türkçe ya da İngilizce olabilir "
                                            "(metin/text, ses/voice, duygu/emotion, kalite/quality).") + "</p>")
            with gr.Row(elem_classes=["sv-actionbar"]):
                _html('<div class="sv-hint">' + t("Uzun öğeler cümle sonlarından en fazla 500 karakterlik "
                                                  "parçalara bölünür, sonunda tek WAV olur.") + "</div>")
                ice_cancel = gr.Button(t("Vazgeç"), scale=0, min_width=120,
                                       elem_classes=["sv-btn", "sv-btn-queue", "sv-no-ic", "sv-modal-cancel"])
                ice_add = gr.Button(t("Kuyruğa ekle"), variant="primary", interactive=False, scale=0, min_width=200,
                                    elem_classes=["sv-btn", "sv-btn-primary", "sv-ic-plus"])
    return SimpleNamespace(ice_col=ice_col, ice_close=ice_close, ice_file=ice_file, ice_voice=ice_voice,
                           ice_emotion=ice_emotion, ice_quality=ice_quality, ice_mode=ice_mode, ice_view=ice_view,
                           ice_cancel=ice_cancel, ice_add=ice_add)


def _queue_tab(lang, lib):
    """Kuyruk görünümü (taslak A): solda geniş liste, sağda şu an / kuyruğa ekle / gece boyunca.
    Olaylar _queue_wiring'de; içe aktarma penceresi _ice_penceresi'nde."""
    with gr.Row(equal_height=False, elem_classes=["sv-grid"]) as main_grid:
        with gr.Column(scale=7, min_width=340, elem_classes=["sv-frame"]):
            _frame_bar([f"{_svg(_IC_QUEUE)}{t('Üretim kuyruğu')}", t("Sırayla, tek tek")])
            with gr.Column(elem_classes=["sv-panel"]):
                _head(_IC_QUEUE, t("Kuyruk"),
                      t("Öğeler sırayla üretilir. Biri hata verirse kuyruk durmaz, sonrakine geçer."))
                listing = gr.HTML("", js_on_load=qa.LISTE_JS, apply_default_css=False,
                                  elem_classes=["sv-qlist-wrap"])
                with gr.Row(elem_classes=["sv-actionbar", "sv-qactions"]):
                    _html('<div class="sv-hint">' + t("<b>Durdur:</b> şu anki parça bitince durur.<br>"
                                                      "Kalan öğeler kaybolmaz; “Devam et” ile sürer.") + "</div>")
                    clear_all = gr.Button(t("Kuyruğu boşalt"), size="sm", scale=0, visible=False,
                                          elem_classes=["sv-btn", "sv-mini", "sv-mini-danger"])
                    clear_done = gr.Button(t("Bitenleri temizle"), scale=0, min_width=150, interactive=False,
                                           elem_classes=["sv-btn", "sv-btn-queue", "sv-no-ic"])
                    main = gr.Button(t("Başlat"), variant="primary", scale=0, min_width=170, interactive=False,
                                     elem_classes=["sv-btn", "sv-btn-primary"])
        with gr.Column(scale=5, min_width=300, elem_classes=["sv-side"]):
            with gr.Column(elem_classes=["sv-card"]):
                now = _html("")
            with gr.Column(visible=False, elem_classes=["sv-card"]) as player_col:
                _head(_IC_PLAY, t("Dinle"), t("Kuyrukta biten öğe. AI ile üretildi."))
                player = gr.Audio(label=t("Üretilen ses (AI ile üretildi)"), type="filepath", interactive=False,
                                  autoplay=True, buttons=["download"], elem_classes=["sv-audio"])
            with gr.Column(elem_classes=["sv-card"]):
                _head(_IC_PLUS, t("Kuyruğa ekle"), t("En fazla 50 öğe; tek öğe 10.000 karaktere kadar."))
                import_btn = gr.Button(t("Dosyadan içe aktar (TXT / CSV)"),
                                       elem_classes=["sv-btn", "sv-btn-soft", "sv-ic-upload"])
                _html('<p class="sv-fine">' + t("<b>Ses Kütüphanesi</b> ve <b>Ses Klonlama</b> sekmelerinde "
                                                "“Üret”in yanındaki <b>Kuyruğa ekle</b> düğmesiyle de eklenir.")
                      + "</p>")
                gr.DownloadButton(t("Örnek CSV şablonu"), value=_sablon_yolu(lang), size="sm",
                                  elem_classes=["sv-btn", "sv-mini", "sv-template"])
            with gr.Column(elem_classes=["sv-card"]):
                night = _html("")
                folder_btn = gr.Button(t("Klasörü aç · ozet.txt"), visible=False,
                                       elem_classes=["sv-btn", "sv-btn-ghost"])
    bosalt = _onay_penceresi(t("Evet, boşalt"), t("Kuyruk boşaltılsın mı? Liste ve referans kopyaları silinir; "
                                                  "üretilmiş ses dosyaları klasörde kalır."))
    confirm_row, confirm_yes, confirm_no = bosalt.kap, bosalt.yes, bosalt.no
    return SimpleNamespace(
        main_grid=main_grid,
        listing=listing, confirm_row=confirm_row, confirm_yes=confirm_yes,
        confirm_no=confirm_no, clear_all=clear_all, clear_done=clear_done, main=main, now=now,
        player_col=player_col, player=player, import_btn=import_btn, night=night, folder_btn=folder_btn,
        lib=lib)


def _queue_wiring(demo, lang, q, queue_btn, banner, banner_html, banner_go, banner_show, tabs, csv_btn):
    """Kuyruk görünümünün olayları: 2 sn'lik yoklama (yalnız değişince yeniden çizer), liste
    düğmeleri, başlat/durdur, temizleme, içe aktarma ve sağ üstteki durum (\"Kuyruk 3/10\")."""
    view = [queue_btn, banner, banner_html, q.listing, q.now, q.night, q.main, q.clear_done, q.clear_all,
            q.folder_btn]
    seen = gr.State(-1)
    keep = tuple(gr.update() for _ in view)

    def full():
        with i18n.use(lang):
            parts, surum_ = _kuyruk_gorunum()
            return (*parts, surum_)

    def poll(last):
        if _KUYRUK is not None and last == _KUYRUK.surum:
            return (*keep, last)
        return full()

    quiet = dict(queue=False, show_progress="hidden")
    # gr.Info/gr.Warning yalnız kuyruktaki olaylarda görünür; işlemler kendi sınırsız havuzunda
    # çalışır (uzun bir elle üretim sürerken beklemezler).
    act = dict(show_progress="hidden", concurrency_limit=None, concurrency_id="sv-kuyruk-islem")
    gr.Timer(2.0).tick(poll, inputs=seen, outputs=[*view, seen], **quiet)
    demo.load(full, outputs=[*view, seen], **quiet)

    def command(evt: gr.EventData):
        data = getattr(evt, "_data", None) or {}
        with i18n.use(lang):
            path = kuyruk_komut_ui(str(data.get("act") or ""), str(data.get("id") or ""))
        player = (gr.update(visible=True), gr.update(value=path)) if path else (gr.update(), gr.update())
        return (*full(), *player)

    q.listing.click(command, outputs=[*view, seen, q.player_col, q.player], **act)

    def start_stop():
        with i18n.use(lang):
            kuyruk_baslat_durdur_ui()
        return full()

    q.main.click(start_stop, outputs=[*view, seen], **act)
    banner_go.click(start_stop, outputs=[*view, seen], **act)
    banner_show.click(lambda: gr.Tabs(selected="kuyruk"), outputs=tabs, **quiet)

    def clear_done():
        with i18n.use(lang):
            try:
                n = _kuyruk().bitenleri_temizle()
                gr.Info(t("{n} biten öğe listeden kaldırıldı; ses dosyaları klasörde duruyor.", n=n))
            except kq.KuyrukHatasi as exc:
                gr.Warning(qa.red_metni(exc.kod, exc.bilgi))
        return full()

    q.clear_done.click(clear_done, outputs=[*view, seen], **act)
    q.clear_all.click(lambda: gr.update(visible=True), outputs=q.confirm_row, **quiet)
    q.confirm_no.click(lambda: gr.update(visible=False), outputs=q.confirm_row, **quiet)

    def clear_all():
        with i18n.use(lang):
            try:
                _kuyruk().temizle()
            except kq.KuyrukHatasi as exc:
                gr.Warning(qa.red_metni(exc.kod, exc.bilgi))
        return (gr.update(visible=False), *full())

    q.confirm_yes.click(clear_all, outputs=[q.confirm_row, *view, seen], **act)

    def open_folder():
        klasor = _kuyruk().durum().get("oturum_klasoru")
        if klasor and Path(klasor).is_dir():
            ozet = Path(klasor) / "ozet.txt"
            hata_raporu.reveal(ozet if ozet.is_file() else klasor)

    q.folder_btn.click(open_folder, **quiet)

    # İçe aktarma (taslak D): kart açılır, liste gizlenir; onaylamadan hiçbir şey eklenmez.
    ice_inputs = [q.ice_file, q.ice_voice, q.ice_emotion, q.ice_quality, q.ice_mode]
    ice_outputs = [q.ice_view, q.ice_add]

    def ice_open(selected):
        with i18n.use(lang):
            choices = _voice_choices()
        value = selected if any(v == selected for _, v in choices) else RANDOM_VOICE
        # 1.4.4: önizleme açılır pencerede; arkadaki liste gizlenmez (main_grid olduğu gibi kalır).
        return gr.update(visible=True), gr.update(), gr.update(choices=choices, value=value)

    def ice_close():
        return (gr.update(visible=False), gr.update(visible=True), None, "",
                gr.update(value=t("Kuyruğa ekle", lang), interactive=False))

    close_outputs = [q.ice_col, q.main_grid, q.ice_file, q.ice_view, q.ice_add]
    for giris in (q.import_btn, csv_btn):
        giris.click(ice_open, inputs=q.lib.selected, outputs=[q.ice_col, q.main_grid, q.ice_voice], **quiet)
    q.ice_close.click(ice_close, outputs=close_outputs, **quiet)
    q.ice_cancel.click(ice_close, outputs=close_outputs, **quiet)
    preview = _in_lang(ice_onizle_ui, lang)
    for control in (q.ice_file, q.ice_voice, q.ice_emotion, q.ice_quality, q.ice_mode):
        control.change(preview, inputs=ice_inputs, outputs=ice_outputs, **quiet)

    def ice_add(*values):
        with i18n.use(lang):
            n = ice_ekle_ui(*values)
            gr.Info(t("{n} öğe kuyruğa eklendi.", n=n))
        # Hangi ekrandan açılmış olursa olsun: eklenenler ve Başlat görünsün.
        return (*ice_close(), *full(), gr.Tabs(selected="kuyruk"))

    q.ice_add.click(ice_add, inputs=ice_inputs, outputs=[*close_outputs, *view, seen, tabs], **act)


def _setup_logging():
    """Yalnız SesVer'in tek satırlık istek loglarını terminale yazar."""
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s [sesver] %(message)s", "%H:%M:%S"))
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


PORT_TRIES = 5  # 7860, 7861, … 7864


def launch_with_port_retry(demo, port, tries=PORT_TRIES, **launch_kwargs):
    """demo.launch()'u `port`'ta dener; port doluysa (OSError) port += 1 ile toplam `tries`
    kez dener ve sunucunun açıldığı portu döndürür. Portu önce soketle yoklayıp sonra
    launch etmek yarış doğurur (port arada kapılabilir); bu yüzden doğrudan launch denenir.
    Hepsi doluysa anlaşılır bir OSError fırlatır."""
    first, last_exc = port, None
    for attempt in range(tries):
        try:
            demo.launch(server_port=port, **launch_kwargs)
            if port != first:
                print(f"SesVer {port} portunda açıldı.", flush=True)
            return port
        except OSError as exc:
            last_exc = exc
            if attempt + 1 < tries:
                print(f"Port {port} kullanımda, {port + 1} portu deneniyor.", flush=True)
                port += 1
    raise OSError(
        f"{first}-{port} arasındaki portların hepsi kullanımda; SesVer başlatılamadı. "
        "Açık kalmış başka bir SesVer penceresini kapatıp yeniden deneyin ya da "
        f"GRADIO_SERVER_PORT ile başka bir port belirtin. (Son hata: {last_exc})"
    )


if __name__ == "__main__":
    _setup_logging()
    _port = int(os.environ.get("GRADIO_SERVER_PORT", "7860"))
    _lang = i18n.saved_language()  # kayıtlı tercih; yoksa sistem dili (desteklenmiyorsa en)
    _page = i18n.page_path(_lang)
    print(f"Arayüz dili: {_lang} ({'ayarlar.json' if i18n.stored_language() else 'sistem dili'}) -> "
          f"http://127.0.0.1:{_port}/{_page}", flush=True)
    # Port doluysa (OSError) 7860..7864 sırayla denenir — yokla-sonra-kullan yarışı yok.
    guncelleme.baslat()  # "Yeni sürüm var" kontrolü arka planda; arayüz beklemez
    ONARICI.baslat()  # PyTorch açılıyor mu (ayrı süreçte, arka planda)
    launch_with_port_retry(
        build_app(), _port,
        server_name="127.0.0.1",
        share=False, inbrowser=False,
        css=_CSS, theme=_THEME, js=_JS, footer_links=[],
        allowed_paths=[str(vlib.VOICES_DIR / "hazir"), str(vlib.VOICES_DIR / "seslerim")],
    )
