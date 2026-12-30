"""Punteggio "fa ridere" per secondo: risate della chat (VOD Twitch / YouTube) + risate nell'audio (PANNs).

Uso tipico:
    chat = download_chat(url, "work/chat.jsonl")             # opzionale
    f = funny_per_second("work/audio.mp4", dur, chat, cfg)   # {"score": 0..1 per secondo, ...}
    windows = peaks(f["score"])                              # [(start, end, value)]

Tutto degrada senza eccezioni: senza torch/panns/checkpoint -> laugh a zero e has_laugh_model=False,
senza chat -> solo audio. Il modulo non scrive mai su stdout (engine.py lo usa per parlare con Electron).
"""
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
from pathlib import Path

import numpy as np

log = logging.getLogger("funny")

# su Windows niente finestra di console per i processi figli (ffmpeg, yt-dlp, TwitchDownloaderCLI)
_NOWIN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}

HERE = Path(__file__).resolve().parent
MODELS = HERE / "models"
BIN = HERE / "bin"
CKPT = MODELS / "Cnn14_DecisionLevelMax.pth"
CKPT_URL = "https://zenodo.org/record/3987831/files/Cnn14_DecisionLevelMax_mAP%3D0.385.pth?download=1"
LABELS = MODELS / "class_labels_indices.csv"
LABELS_URL = "http://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv"
LAUGH_CLASSES = ("Laughter", "Baby laughter", "Giggle", "Snicker", "Belly laugh", "Chuckle, chortle")

SR = 32000
CHUNK_S = 60
FPS = 100            # Cnn14_DecisionLevelMax: hop 320 a 32 kHz -> 100 frame al secondo
CACHE_VERSION = 1

# token di risata della chat: confronto su token interi, senza maiuscole/minuscole
LAUGH_WORDS = {"kekw", "lul", "omegalul", "lmao", "lmfao", "icant", "kekl", "pepelaugh"}
LAUGH_EMOJI = ("\U0001F602", "\U0001F923", "\U0001F480")   # 😂 🤣 💀
LAUGH_RE = re.compile(r"^(?:a?h?a(?:ha)+h?|ah(?:ah)+a?|h(?:ah)+a?|(?:ja){2,}j?|x+d+)$")
TOKEN_STRIP = ".,!?;:\"'()[]{}*~"
MAX_PER_MSG = 3      # chi scrive "KEKW KEKW KEKW KEKW..." conta al massimo 3
MIN_MESSAGES = 30    # sotto questa soglia la chat non dice nulla


def _find_bin(name):
    """editor.find_bin se disponibile (cerca anche in /opt/homebrew/bin), altrimenti PATH."""
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import editor
        return editor.find_bin(name)
    except Exception:
        return shutil.which(name) or name


def _ffmpeg():
    return _find_bin("ffmpeg")


def _n(duration):
    try:
        return max(0, int(math.ceil(float(duration))))
    except Exception:
        return 0


def _fit(arr, n):
    arr = np.asarray(arr, dtype=np.float32).ravel()
    if len(arr) >= n:
        return arr[:n].copy()
    return np.concatenate([arr, np.zeros(n - len(arr), np.float32)])


def _progress(cb, value, stage):
    if cb:
        try:
            cb(float(value), stage)
        except Exception:
            pass

# ---------------------------------------------------------------- download chat

def _twitch_id(url):
    m = re.search(r"twitch\.tv/(?:[^/]+/)?videos?/(\d+)", url or "") or re.search(r"twitch\.tv/videos/(\d+)", url or "")
    if m:
        return m.group(1)
    m = re.fullmatch(r"v?(\d{6,})", (url or "").strip())
    return m.group(1) if m else None


def _is_youtube(url):
    return bool(re.search(r"(youtube\.com|youtu\.be)/", url or ""))


def _write_jsonl(rows, out_path):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".part")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, out_path)
    return str(out_path)


def _in_section(t, start, end):
    if start is not None and t < start:
        return False
    if end is not None and t > end:
        return False
    return True


def _twitch_rows(js, start, end):
    off = float(start or 0)
    rows = []
    for c in js.get("comments") or []:
        try:
            t = float(c.get("content_offset_seconds", 0))
            if not _in_section(t, start, end):
                continue
            msg = c.get("message") or {}
            frags = msg.get("fragments") or []
            emotes = [f.get("text", "") for f in frags if f.get("emoticon")]
            user = (c.get("commenter") or {}).get("display_name") or (c.get("commenter") or {}).get("name") or ""
            rows.append({"t": round(t - off, 3), "user": user, "text": msg.get("body") or "", "emotes": emotes})
        except Exception:
            continue
    rows.sort(key=lambda r: r["t"])
    return rows


def _download_twitch(vid, out_path, start, end, timeout):
    exe = BIN / ("TwitchDownloaderCLI.exe" if os.name == "nt" else "TwitchDownloaderCLI")
    if not exe.exists():
        log.warning("TwitchDownloaderCLI missing: run scripts/get_twitch_downloader.sh")
        return None
    with tempfile.TemporaryDirectory() as td:
        raw = Path(td) / "chat.json"
        cmd = [str(exe), "chatdownload", "-u", vid, "-o", str(raw), "--temp-path", td]
        if start is not None:
            cmd += ["-b", f"{int(round(float(start) * 1000))}ms"]  # "3600.000s" viene letto come 3600000 s
        if end is not None:
            cmd += ["-e", f"{int(round(float(end) * 1000))}ms"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                               **_NOWIN)
        except Exception as e:
            log.warning("Twitch chat: %s", e)
            return None
        if r.returncode != 0 or not raw.exists():
            log.warning("Twitch chat failed (%s): %s", r.returncode, (r.stderr or r.stdout)[-400:])
            return None
        try:
            js = json.loads(raw.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning("Twitch chat not readable: %s", e)
            return None
    return _write_jsonl(_twitch_rows(js, start, end), out_path)


def _yt_runs(runs):
    text, emotes = [], []
    for r in runs or []:
        if "text" in r:
            text.append(r["text"])
        elif "emoji" in r:
            e = r["emoji"]
            sc = (e.get("shortcuts") or [""])[0]
            eid = e.get("emojiId", "")
            # emoji unicode: emojiId e' il carattere stesso; quelle custom hanno shortcut :nome:
            tok = eid if eid and len(eid) <= 4 else (sc or eid)
            text.append(tok)
            emotes.append(sc or eid)
    return "".join(text), emotes


def _youtube_rows(lines, start, end):
    off = float(start or 0)
    rows = []
    for line in lines:
        try:
            d = json.loads(line)
        except Exception:
            continue
        rep = d.get("replayChatItemAction") or {}
        try:
            t = float(rep.get("videoOffsetTimeMsec", 0)) / 1000.0
        except Exception:
            continue
        if not _in_section(t, start, end):
            continue
        for a in rep.get("actions") or []:
            item = ((a.get("addChatItemAction") or {}).get("item") or {})
            r = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
            if not r:
                continue
            text, emotes = _yt_runs((r.get("message") or {}).get("runs"))
            user = (r.get("authorName") or {}).get("simpleText", "")
            rows.append({"t": round(t - off, 3), "user": user, "text": text, "emotes": emotes})
    rows.sort(key=lambda r: r["t"])
    return rows


def _download_youtube(url, out_path, start, end, timeout):
    with tempfile.TemporaryDirectory() as td:
        cmd = [_find_bin("yt-dlp"), "--skip-download", "--write-subs", "--sub-langs", "live_chat",
               "--no-progress", "-o", os.path.join(td, "chat.%(ext)s"), url]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                               **_NOWIN)
        except Exception as e:
            log.warning("YouTube chat: %s", e)
            return None
        files = list(Path(td).glob("*.live_chat.json"))
        if not files:
            log.warning("no YouTube chat (%s): %s", r.returncode, (r.stderr or "")[-400:])
            return None
        with open(files[0], encoding="utf-8") as f:
            rows = _youtube_rows(f, start, end)
    return _write_jsonl(rows, out_path)


def download_chat(url, out_path, start=None, end=None, timeout=3600):
    """Scarica la chat replay di un VOD Twitch o di una live YouTube in JSONL
    ({"t", "user", "text", "emotes"} per riga, t in secondi dall'inizio del video o da `start`).
    Ritorna il percorso o None se non c'e' chat / il download fallisce."""
    try:
        vid = _twitch_id(url)
        if vid:
            return _download_twitch(vid, out_path, start, end, timeout)
        if _is_youtube(url):
            return _download_youtube(url, out_path, start, end, timeout)
        log.info("chat: source not supported %s", url)
    except Exception as e:
        log.warning("download_chat: %s", e)
    return None

# ---------------------------------------------------------------- punteggio chat

def _rolling_mean(x, w):
    """Media mobile centrata (stessa lunghezza, bordi con finestra ridotta)."""
    if w <= 1 or len(x) == 0:
        return x.astype(np.float32)
    c = np.concatenate([[0.0], np.cumsum(x, dtype=np.float64)])
    n = len(x)
    i = np.arange(n)
    lo = np.clip(i - w // 2, 0, n)
    hi = np.clip(i - w // 2 + w, 0, n)
    return ((c[hi] - c[lo]) / np.maximum(hi - lo, 1)).astype(np.float32)


def _rolling_median(x, w, step=10):
    """Mediana mobile centrata, calcolata ogni `step` secondi e interpolata (veloce su VOD di ore)."""
    n = len(x)
    if n == 0:
        return x.astype(np.float32)
    centers = np.arange(0, n, step)
    med = np.empty(len(centers), np.float32)
    for k, c in enumerate(centers):
        med[k] = np.median(x[max(0, c - w // 2): min(n, c - w // 2 + w)])
    return np.interp(np.arange(n), centers, med).astype(np.float32)


def _laugh_count(text, extra):
    n = 0
    low = (text or "").lower()
    for e in LAUGH_EMOJI:
        n += low.count(e)
    for tok in low.split():
        tok = tok.strip(TOKEN_STRIP)
        if not tok:
            continue
        if tok in LAUGH_WORDS or tok in extra or LAUGH_RE.match(tok):
            n += 1
    return min(n, MAX_PER_MSG)


def chat_score(chat_path, duration, cfg=None):
    """Risate della chat per secondo: conteggio token, spostato indietro di chat_lag_s,
    media su 10 s, diviso per la mediana mobile (5 min) e log1p. Zeri se la chat manca o e' scarsa."""
    n = _n(duration)
    out = np.zeros(n, np.float32)
    try:
        cfg = cfg or {}
        if not chat_path or not os.path.exists(chat_path) or n == 0:
            return out
        lag = float(cfg.get("chat_lag_s", 5))
        extra = {str(t).lower() for t in (cfg.get("laugh_tokens") or [])}
        counts = np.zeros(n, np.float32)
        msgs = 0
        with open(chat_path, encoding="utf-8") as f:
            for line in f:
                try:
                    m = json.loads(line)
                    t = float(m["t"])
                except Exception:
                    continue
                msgs += 1
                c = _laugh_count(m.get("text", ""), extra)
                if not c:
                    continue
                i = int(math.floor(t - lag))
                if 0 <= i < n:
                    counts[i] += c
        if msgs < MIN_MESSAGES or counts.sum() < 3:
            return out
        smooth = _rolling_mean(counts, 10)
        base = _rolling_median(smooth, 300)
        # la mediana delle risate e' quasi sempre 0: pavimento = media globale (almeno 0.05/s)
        floor = max(0.05, float(smooth.mean()))
        out = np.log1p(smooth / np.maximum(base, floor)).astype(np.float32)
    except Exception as e:
        log.warning("chat_score: %s", e)
        return np.zeros(n, np.float32)
    return out

# ---------------------------------------------------------------- risate nell'audio (PANNs)

_MODEL = {"net": None, "device": None, "idx": None, "tried": False, "err": None}
_MODEL_LOCK = threading.Lock()


def _download(url, dest, min_size=0):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    try:
        import urllib.request
        with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        if part.stat().st_size < min_size:
            raise IOError(f"file too small ({part.stat().st_size} bytes)")
        os.replace(part, dest)
        return True
    except Exception as e:
        log.warning("download %s failed: %s", url, e)
        try:
            part.unlink()
        except Exception:
            pass
        return False


def _laugh_indices():
    import csv
    if not LABELS.exists() and not _download(LABELS_URL, LABELS, 10000):
        return None
    with open(LABELS, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    names = {r[2]: int(r[0]) for r in rows[1:] if len(r) >= 3}
    idx = [names[c] for c in LAUGH_CLASSES if c in names]
    missing = [c for c in LAUGH_CLASSES if c not in names]
    if missing:
        log.warning("missing AudioSet classes: %s", missing)
    return idx or None


def _import_models():
    """Importa panns_inference.models senza eseguire panns_inference/__init__.py,
    che al primo import prova a scaricare le etichette in ~/panns_data con wget."""
    import importlib.util
    if "panns_inference.models" in sys.modules:
        return sys.modules["panns_inference.models"]
    spec = importlib.util.find_spec("panns_inference") if "panns_inference" not in sys.modules else None
    if spec is not None:
        pkg = types.ModuleType("panns_inference")
        pkg.__path__ = list(spec.submodule_search_locations)
        sys.modules["panns_inference"] = pkg
    os.environ.setdefault("MPLBACKEND", "Agg")
    import panns_inference.models as models
    return models


def load_model(auto_download=True):
    """Carica Cnn14_DecisionLevelMax una sola volta per processo. Ritorna (net, device, idx) o None."""
    with _MODEL_LOCK:
        if _MODEL["net"] is not None:
            return _MODEL["net"], _MODEL["device"], _MODEL["idx"]
        if _MODEL["tried"]:
            return None
        _MODEL["tried"] = True
        try:
            import torch
            models = _import_models()
            idx = _laugh_indices()
            if not idx:
                raise RuntimeError("AudioSet labels not available")
            if not CKPT.exists() or CKPT.stat().st_size < 3e8:
                if not auto_download or not _download(CKPT_URL, CKPT, int(3e8)):
                    raise RuntimeError(f"missing checkpoint: {CKPT}")
            net = models.Cnn14_DecisionLevelMax(sample_rate=SR, window_size=1024, hop_size=320, mel_bins=64,
                                                fmin=50, fmax=14000, classes_num=527, interpolate_mode="nearest")
            ck = torch.load(str(CKPT), map_location="cpu", weights_only=True)
            net.load_state_dict(ck["model"])
            net.eval()
            device = "cpu"
            if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
                try:
                    probe = torch.zeros(1, SR * 2)
                    with torch.no_grad():
                        ref = net(probe)["framewise_output"]
                        net.to("mps")
                        got = net(probe.to("mps"))["framewise_output"].cpu()
                    if float((ref - got).abs().max()) < 1e-3:
                        device = "mps"
                    else:
                        net.to("cpu")
                except Exception as e:
                    log.info("MPS not usable, staying on CPU: %s", e)
                    net.to("cpu")
            elif torch.cuda.is_available():
                net.to("cuda")
                device = "cuda"
            _MODEL.update(net=net, device=device, idx=idx)
            log.info("laugh model loaded on %s", device)
            return net, device, idx
        except Exception as e:
            _MODEL["err"] = str(e)
            log.warning("laugh model not available: %s", e)
            return None


def _cache_path(media_path, cache):
    if cache:
        return str(cache)
    # percorso cosi' come dato (niente realpath): un symlink non porta la cache nella cartella originale
    return os.path.abspath(str(media_path)) + ".laugh.npy"


def _laugh_prob(media_path, duration, cache=None, on_progress=None):
    """Probabilita' massima delle classi di risata, per secondo. None se il modello manca."""
    n = _n(duration)
    cp = _cache_path(media_path, cache)
    try:
        if os.path.exists(cp):
            arr = np.load(cp)
            if len(arr) >= n:
                return arr[:n].astype(np.float32)
    except Exception:
        pass
    m = load_model()
    if m is None or n == 0 or not media_path or not os.path.exists(media_path):
        return None
    net, device, idx = m
    import torch
    out = np.zeros(n, np.float32)
    chunk = SR * CHUNK_S
    cmd = [_ffmpeg(), "-v", "error", "-nostdin", "-i", str(media_path), "-vn", "-ac", "1", "-ar", str(SR),
           "-f", "f32le", "-"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **_NOWIN)
    except Exception as e:
        log.warning("ffmpeg: %s", e)
        return None
    sec = 0
    try:
        while sec < n:
            buf = proc.stdout.read(chunk * 4)
            if not buf:
                break
            x = np.frombuffer(buf, dtype=np.float32)
            secs = int(math.ceil(len(x) / SR))
            if len(x) < chunk:  # ultimo pezzo: completo a 60 s con silenzio
                x = np.concatenate([x, np.zeros(chunk - len(x), np.float32)])
            with torch.no_grad():
                fw = net(torch.from_numpy(x.copy())[None].to(device))["framewise_output"][0]
                fw = fw[:, idx].max(dim=1).values.cpu().numpy()
            per = fw[: CHUNK_S * FPS].reshape(CHUNK_S, FPS).max(axis=1)
            k = min(secs, n - sec)
            out[sec: sec + k] = per[:k]
            sec += k
            _progress(on_progress, 100.0 * sec / n, "audio laughs")
    except Exception as e:
        log.warning("laugh analysis: %s", e)
        return None
    finally:
        try:
            proc.stdout.close()
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
    if sec == 0:
        return None
    try:
        np.save(cp, out)
        if not cp.endswith(".npy") and os.path.exists(cp + ".npy"):
            os.replace(cp + ".npy", cp)
    except Exception as e:
        log.info("laugh cache not saved: %s", e)
    return out


def _rolling_z(x, w=300):
    mean = _rolling_mean(x, w)
    sq = _rolling_mean(x.astype(np.float64) ** 2, w)
    std = np.sqrt(np.maximum(sq - mean.astype(np.float64) ** 2, 0)).astype(np.float32)
    # pavimento sulla deviazione: in tratti senza risate un minimo rumore non deve diventare un picco
    return ((x - mean) / np.maximum(std, 0.02)).astype(np.float32)


def laugh_score(media_path, duration, cache=None, on_progress=None):
    """z-score mobile (finestra 5 min) delle risate rilevate nell'audio. Zeri se il modello manca."""
    n = _n(duration)
    try:
        p = _laugh_prob(media_path, duration, cache, on_progress)
        if p is None:
            return np.zeros(n, np.float32)
        return _fit(_rolling_z(p), n)
    except Exception as e:
        log.warning("laugh_score: %s", e)
        return np.zeros(n, np.float32)

# ---------------------------------------------------------------- combinazione

def _unit(x, lo, hi):
    return np.clip((np.asarray(x, np.float32) - lo) / (hi - lo), 0, 1).astype(np.float32)


def funny_per_second(media_path, duration, chat_path=None, cfg=None, on_progress=None):
    """{"score": 0..1, "laugh": z-score audio, "chat": punteggio chat, "laugh_prob": prob grezza,
    "has_chat": bool, "has_laugh_model": bool}. Peso 0.6 chat + 0.4 audio se c'e' chat, altrimenti solo audio.
    Scala fissa (non min-max per file): un file senza risate resta vicino a 0."""
    cfg = cfg or {}
    n = _n(duration)
    zeros = np.zeros(n, np.float32)
    res = {"score": zeros.copy(), "laugh": zeros.copy(), "chat": zeros.copy(), "laugh_prob": zeros.copy(),
           "has_chat": False, "has_laugh_model": False}
    try:
        prob = None
        if cfg.get("laugh_model", True):
            prob = _laugh_prob(media_path, duration, cfg.get("laugh_cache"), on_progress)
        if prob is not None:
            prob = _fit(prob, n)
            z = _rolling_z(prob)
            res.update(laugh=z, laugh_prob=prob, has_laugh_model=True)
            # serve sia un picco relativo (z) sia una risata vera (probabilita' assoluta)
            audio = _unit(z, 1.0, 4.0) * _unit(prob, 0.03, 0.25)
        else:
            audio = zeros
        chat = chat_score(chat_path, duration, cfg) if chat_path else zeros
        has_chat = bool(chat_path) and bool(np.any(chat > 0))
        res.update(chat=chat, has_chat=has_chat)
        if has_chat:
            # log1p(1)=0.69 e' "come al solito"; log1p(6)=1.95 e' 5x la norma
            c = _unit(chat, math.log1p(1.0), math.log1p(6.0))
            score = 0.6 * c + 0.4 * audio
        else:
            score = audio
        res["score"] = _fit(np.clip(score, 0, 1), n)
    except Exception as e:
        log.warning("funny_per_second: %s", e)
    return res


def peaks(score, thr=0.6, min_gap=20):
    """Finestre [(start, end, value)] dove score >= thr; finestre separate da meno di min_gap s vengono unite.
    end e' esclusivo (secondo successivo all'ultimo sopra soglia), value e' il massimo nella finestra."""
    s = np.asarray(score if score is not None else [], np.float32).ravel()
    above = np.flatnonzero(s >= thr)
    if len(above) == 0:
        return []
    out = []
    a = b = int(above[0])
    for i in above[1:]:
        i = int(i)
        if i - b <= min_gap:
            b = i
        else:
            out.append((a, b + 1, round(float(s[a: b + 1].max()), 4)))
            a = b = i
    out.append((a, b + 1, round(float(s[a: b + 1].max()), 4)))
    return out


if __name__ == "__main__":  # diagnostica: python engine/funny.py media.mp4 [chat.jsonl]
    import time
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    media = sys.argv[1]
    chat_p = sys.argv[2] if len(sys.argv) > 2 else None
    dur = float(subprocess.run([_find_bin("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                                "-of", "csv=p=0", media], capture_output=True, text=True).stdout.strip())
    t0 = time.time()
    r = funny_per_second(media, dur, chat_p)
    sys.stderr.write(f"{dur:.0f}s in {time.time() - t0:.1f}s, model={r['has_laugh_model']} chat={r['has_chat']}\n")
    for p in peaks(r["score"]):
        sys.stderr.write(f"{p}\n")
