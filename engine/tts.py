"""Voce narrante.
- ElevenLabs (se in Impostazioni c'e' la chiave API e una voce): voci molto naturali, tempi parola per parola esatti.
- Kokoro (locale, gratis) come riserva: italiano, inglese, spagnolo, francese, portoghese, giapponese, cinese, hindi."""
import base64
import logging
import os
import subprocess
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger("tts")

# lingua whisper -> (voce maschile, voce femminile, codice lingua kokoro)
VOICES = {
    "it": ("im_nicola", "if_sara", "it"),
    "en": ("am_michael", "af_heart", "en-us"),
    "es": ("em_alex", "ef_dora", "es"),
    "fr": ("ff_siwis", "ff_siwis", "fr-fr"),
    "pt": ("pm_alex", "pf_dora", "pt-br"),
    "ja": ("jm_kumo", "jf_alpha", "ja"),
    "zh": ("zm_yunxi", "zf_xiaoxiao", "cmn"),
    "hi": ("hm_omega", "hf_alpha", "hi"),
}

_kokoro = None
_align = {}       # testo -> [(parola, inizio, fine)] dalla risposta di ElevenLabs
EL_API = "https://api.elevenlabs.io/v1"


def _el(cfg):
    el = cfg.get("elevenlabs") or {}
    return el if el.get("api_key") and el.get("voice_id") else None


def list_voices(cfg):
    import requests
    el = cfg.get("elevenlabs") or {}
    r = requests.get(f"{EL_API}/voices", headers={"xi-api-key": el.get("api_key", "")}, timeout=30)
    r.raise_for_status()
    return [{"id": v["voice_id"], "name": v["name"], "category": v.get("category"),
             "labels": v.get("labels") or {}, "preview": v.get("preview_url")} for v in r.json().get("voices", [])]


def _speak_eleven(text, lang, out_wav, cfg, el):
    import requests
    body = {"text": text, "model_id": el.get("model") or "eleven_multilingual_v2",
            "voice_settings": {"stability": 0.4, "similarity_boost": 0.8, "style": 0.35, "use_speaker_boost": True,
                               "speed": max(0.7, min(1.2, float(cfg.get("voice_speed", 1.1))))}}
    if lang and len(lang) == 2 and any(k in body["model_id"] for k in ("flash", "turbo", "v3")):
        body["language_code"] = lang
    r = requests.post(f"{EL_API}/text-to-speech/{el['voice_id']}/with-timestamps?output_format=mp3_44100_128",
                      headers={"xi-api-key": el["api_key"], "Content-Type": "application/json"}, json=body, timeout=90)
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs {r.status_code}: {r.text[:200]}")
    d = r.json()
    mp3 = Path(str(out_wav) + ".mp3")
    mp3.write_bytes(base64.b64decode(d["audio_base64"]))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(mp3), "-ac", "1", "-ar", "44100", str(out_wav)], check=True)
    mp3.unlink(missing_ok=True)
    # tempi delle parole dai tempi dei caratteri
    al = d.get("alignment") or d.get("normalized_alignment") or {}
    chars, st, en = al.get("characters", []), al.get("character_start_times_seconds", []), al.get("character_end_times_seconds", [])
    words, cur, s0, e0 = [], "", None, None
    for c, a, b in zip(chars, st, en):
        if c.isspace():
            if cur:
                words.append((cur, s0, e0))
            cur, s0 = "", None
            continue
        if s0 is None:
            s0 = a
        cur, e0 = cur + c, b
    if cur:
        words.append((cur, s0, e0))
    _align[text] = words
    with wave.open(str(out_wav)) as w:
        return w.getnframes() / w.getframerate()


def model_paths(cfg):
    cands = [cfg.get("tts_model_dir", ""),
             str(Path(__file__).parent / "models"),
             os.path.expanduser("~/Library/Application Support/Stream to Shorts/tts"),
             os.path.join(os.environ.get("APPDATA", ""), "Stream to Shorts", "tts")]
    for d in cands:
        if d and os.path.exists(os.path.join(d, "kokoro-v1.0.onnx")) and os.path.exists(os.path.join(d, "voices-v1.0.bin")):
            return os.path.join(d, "kokoro-v1.0.onnx"), os.path.join(d, "voices-v1.0.bin")
    return None


ROOT = Path(__file__).resolve().parent.parent
CLONE_LANGS = {"ar", "da", "de", "el", "en", "es", "fi", "fr", "he", "hi", "it", "ja", "ko", "ms", "nl", "no", "pl",
               "pt", "ru", "sv", "sw", "tr", "zh"}
_clone = None     # processo voiceclone.py acceso


def clone_ref(cfg):
    """Campione della voce da clonare (Impostazioni: voce = 'clone')."""
    if cfg.get("voice", "clone") != "clone":
        return None
    ref = Path(cfg.get("voice_clone_ref") or ROOT / "voices" / "mine" / "ref.wav")
    if not ref.is_absolute():
        ref = ROOT / ref
    py = ROOT / ".venv-voice" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return (ref, py) if ref.exists() and py.exists() else None


def _speak_clone(text, lang, out_wav, cfg, ref, py):
    import json
    global _clone
    if _clone is None or _clone.poll() is not None:
        log.info("Loading the cloned voice (the first time takes a while)")
        _clone = subprocess.Popen([str(py), str(ROOT / "engine" / "voiceclone.py")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                  bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def reply():
        while True:
            line = _clone.stdout.readline()
            if not line:
                raise RuntimeError("cloned voice: process ended")
            try:
                return json.loads(line)
            except ValueError:
                continue      # righe di log della libreria
    raw = Path(str(out_wav) + ".clone.wav")
    _clone.stdin.write(json.dumps({"text": text, "lang": lang, "ref": str(ref), "out": str(raw),
                                   "exaggeration": float(cfg.get("voice_clone_exaggeration", 0.55))}) + "\n")
    _clone.stdin.flush()
    r = reply()
    while "ready" in r:
        r = reply()
    if not r.get("ok"):
        raise RuntimeError(r.get("error", "cloned voice error"))
    # velocita' un po' piu' sostenuta e silenzi ai bordi tagliati, come per le altre voci
    sp = max(0.85, min(1.3, float(cfg.get("voice_speed", 1.08))))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-af",
                    f"silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse,atempo={sp:.3f}",
                    "-ac", "1", "-ar", "44100", str(out_wav)], check=True)
    raw.unlink(missing_ok=True)
    with wave.open(str(out_wav)) as w:
        return w.getnframes() / w.getframerate()


def available(cfg, lang):
    if cfg.get("voice", "clone") == "off":
        return False
    if clone_ref(cfg) and lang in CLONE_LANGS:
        return True
    return bool(_el(cfg)) or (lang in VOICES and model_paths(cfg) is not None)


def speak(text, lang, out_wav, cfg):
    """Genera la voce e ritorna la durata in secondi (ElevenLabs se configurato, altrimenti Kokoro)."""
    global _kokoro
    cl = clone_ref(cfg)
    if cl and lang in CLONE_LANGS:
        try:
            return _speak_clone(text, lang, out_wav, cfg, *cl)
        except Exception as e:
            log.warning("Cloned voice not available (%s): using the fallback voice", e)
    el = _el(cfg)
    if el:
        try:
            return _speak_eleven(text, lang, out_wav, cfg, el)
        except Exception as e:
            log.warning("ElevenLabs not available (%s): using Kokoro", e)
        if lang not in VOICES:
            raise RuntimeError(f"no Kokoro voice for the language {lang}")
    paths = model_paths(cfg)
    if not paths:
        raise RuntimeError("Kokoro model not found (kokoro-v1.0.onnx + voices-v1.0.bin)")
    if _kokoro is None:
        from kokoro_onnx import Kokoro
        _kokoro = Kokoro(*paths)
    male, female, code = VOICES[lang]
    voice = female if cfg.get("voice") == "female" else male
    if lang not in VOICES:
        raise RuntimeError(f"no Kokoro voice for the language {lang}")
    samples, sr = _kokoro.create(text, voice=voice, speed=float(cfg.get("voice_speed", 1.12)), lang=code)
    samples = np.asarray(samples, dtype=np.float32)
    peak = float(np.max(np.abs(samples))) or 1.0
    samples = samples / peak * 0.9
    with wave.open(str(out_wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((samples * 32767).astype(np.int16).tobytes())
    return len(samples) / sr


def word_times(text, start, dur):
    """Tempi parola per parola per i sottotitoli della voce: esatti con ElevenLabs, stimati con Kokoro."""
    if text in _align and _align[text]:
        return [{"w": w, "s": start + a, "e": start + b} for w, a, b in _align[text]]
    words = text.split()
    if not words:
        return []
    weights = [len(w) + 2 for w in words]
    tot = sum(weights)
    out, t = [], start
    for w, k in zip(words, weights):
        d = dur * k / tot
        out.append({"w": w, "s": t, "e": t + d})
        t += d
    return out
