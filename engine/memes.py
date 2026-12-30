"""Libreria dei meme dell'utente (<data>/memes/): clip brevi che l'utente scarica da solo e importa dall'app.
Niente download da siti: qui si copia solo un file locale scelto dall'utente.
  <data>/memes/<id>.mp4      la clip (max 10 s; i formati non mp4 si convertono)
  <data>/memes/index.json    {"memes": [{id, file, tags, emozione, testo, durata_utile, durata, ...}]}
L'indice e' quello che legge editor.load_memes per il piano di montaggio. Le etichette le scrive una chiamata Claude
economica (passo 'meme_tag': sonnet, ragionamento basso) da 3 fotogrammi e dalla trascrizione dell'audio.
Questo modulo non importa engine (import circolare): trascrizione ed eventi arrivano come funzioni."""
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from pathlib import Path

import editor

log = logging.getLogger("memes")

STEP = "meme_tag"
editor.STEP_DEFAULTS.setdefault(STEP, "sonnet")      # passo nuovo, registrato da qui (cfg 'meme_tag_claude_model' vince)
editor.EFFORT_DEFAULTS.setdefault(STEP, "low")
MAX_SECS = 10.0
TAG_TIMEOUT = 120

TAG_SCHEMA = {
    "type": "object",
    "properties": {
        "tags": {"type": "array", "items": {"type": "string"}},
        "emozione": {"type": "string"},
        "testo": {"type": "string"},
        "durata_utile": {"type": "number"},
    },
    "required": ["tags", "emozione", "testo", "durata_utile"],
}

TAG_PROMPT = """You tag a short reaction meme clip for a library used by an automated editor of gaming shorts.
The 3 images are frames of the clip at {times} s (it lasts {dur:.1f} s). {audio}
Return:
- tags: 3-8 short lowercase tags in English that a video editor would search for (the reaction, the situation, the famous character or scene if you recognise it), e.g. "shock", "laugh", "facepalm", "fail", "win".
- emozione: the main emotion in one or two English words (e.g. "surprise", "embarrassment", "triumph").
- testo: the words said or written in the meme, as they are (empty if none).
- durata_utile: how many seconds from the start are enough for the reaction to land (0.5-{dur:.1f}); the best cutaways are 0.8-2 s."""


def memes_dir(data):
    return Path(data) / "memes"


def index_path(data):
    return memes_dir(data) / "index.json"


def load_index(data):
    """Voci dell'indice come sono salvate (lista). Accetta le stesse forme di editor.load_memes; [] se manca o e' rotto."""
    try:
        raw = json.loads(index_path(data).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("memes") if isinstance(raw.get("memes"), list) else [{"id": k, **v} for k, v in raw.items()
                                                                              if isinstance(v, dict)]
    return [m for m in raw if isinstance(m, dict) and str(m.get("id") or "").strip()] if isinstance(raw, list) else []


def save_index(data, items):
    """Scrittura atomica (file temporaneo + os.replace): un'interruzione non lascia mai l'indice a meta'."""
    d = memes_dir(data)
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="index.", suffix=".tmp", dir=str(d))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"memes": items}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, index_path(data))
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def meme_id(name, taken):
    """Id leggibile dal nome del file (minuscole, trattini), con -2, -3... se esiste gia'."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40].strip("-") or "meme"
    out, k = s, 2
    while out in taken:
        out, k = f"{s}-{k}", k + 1
    return out


def name_tags(name):
    """Etichette di riserva dal nome del file (se Claude non risponde)."""
    words = [w for w in re.split(r"[^a-z0-9]+", unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore")
                                 .decode().lower()) if len(w) > 2 and not w.isdigit()]
    return list(dict.fromkeys(words))[:6]


def validate(path):
    """ffprobe: deve essere un video leggibile di al massimo MAX_SECS. -> info (editor.probe) o ValueError."""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"file not found: {p}")
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                            "-of", "json", str(p)], capture_output=True, text=True, timeout=60)
        d = json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise ValueError(f"file not readable: {e}")
    streams = d.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video" and s.get("width")), None)
    if r.returncode != 0 or not v:
        raise ValueError("not a readable video")
    dur = editor._num((d.get("format") or {}).get("duration"), 0.0)
    if dur <= 0.1:
        raise ValueError("empty video or no duration")
    if dur > MAX_SECS + 0.05:
        raise ValueError(f"the meme lasts {dur:.1f} s: at most {MAX_SECS:.0f} s (cut it before importing it)")
    return {"duration": dur, "w": int(v["width"]), "h": int(v.get("height") or 0),
            "audio": any(s.get("codec_type") == "audio" for s in streams)}


def _frames(path, dur, out_dir):
    """3 fotogrammi (20%, 50%, 80%) larghi 480 px. -> ([file], [secondi])"""
    files, times = [], []
    for i, f in enumerate((0.2, 0.5, 0.8)):
        t = round(dur * f, 2)
        out = Path(out_dir) / f"f{i}.jpg"
        try:
            editor.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=480:-2", "-q:v", "4", str(out)])
        except Exception as e:
            log.warning("meme frame at %.1f s not extracted (%s)", t, e)
            continue
        if out.exists():
            files.append(str(out))
            times.append(t)
    return files, times


def sanitize_tags(r, dur, fallback=()):
    r = r if isinstance(r, dict) else {}
    tags = [" ".join(str(t).lower().split())[:30] for t in (r.get("tags") or []) if str(t).strip()]
    tags = list(dict.fromkeys(tags))[:8] or list(fallback)
    du = editor._num(r.get("durata_utile"))
    du = round(min(dur, max(0.5, du)), 2) if du is not None else round(min(dur, 2.0), 2)
    return {"tags": tags, "emozione": " ".join(str(r.get("emozione") or "").split())[:40],
            "testo": " ".join(str(r.get("testo") or "").split())[:160], "durata_utile": du}


def tag_meme(path, info, cfg, transcribe=None, fallback=()):
    """Una chiamata Claude economica: 3 fotogrammi + trascrizione (se c'e' audio) -> {tags, emozione, testo, durata_utile}."""
    dur = float(info["duration"])
    heard = ""
    if info.get("audio") and transcribe:
        try:
            tx = transcribe(path)
            heard = " ".join(s.get("text", "") for s in (tx or {}).get("segments") or []).strip()
        except Exception as e:
            log.warning("meme transcription failed (%s)", e)
    audio = f'Audio transcript: "{heard[:400]}"' if heard else ("The audio has no clear words." if info.get("audio")
                                                                  else "The clip has no audio.")
    tmp = Path(tempfile.mkdtemp(prefix="meme_"))
    try:
        files, times = _frames(path, dur, tmp)
        prompt = TAG_PROMPT.format(times=", ".join(f"{t:.1f}" for t in times) or "-", dur=dur, audio=audio)
        r = editor.ask_claude(prompt, TAG_SCHEMA, dict(cfg or {}), timeout=TAG_TIMEOUT, images=files or None, step=STEP)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out = sanitize_tags(r, dur, fallback)
    if heard and not out["testo"]:
        out["testo"] = heard[:160]
    return out


def _copy_in(src, dst, info):
    """mp4 si copia cosi' com'e'; gli altri formati (mov, webm, gif...) si convertono in mp4 H.264/AAC."""
    if Path(src).suffix.lower() == ".mp4":
        shutil.copy2(src, dst)
        return
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-t", f"{MAX_SECS:.2f}",
           "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "20", "-movflags", "+faststart"]
    cmd += ["-c:a", "aac", "-b:a", "160k"] if info.get("audio") else ["-an"]
    editor.run(cmd + [str(dst)])


def add_meme(src, data, cfg, transcribe=None):
    """Importa un file scelto dall'utente: controlla, copia in <data>/memes/<id>.mp4, etichetta e salva l'indice.
    -> voce dell'indice. ValueError se il file non va bene (niente viene scritto)."""
    src = Path(src)
    info = validate(src)
    d = memes_dir(data)
    d.mkdir(parents=True, exist_ok=True)
    items = load_index(data)
    taken = {m["id"] for m in items} | {p.stem for p in d.glob("*.mp4")}
    mid = meme_id(src.stem, taken)
    dst = d / f"{mid}.mp4"
    part = d / f"{mid}.part.mp4"
    try:
        _copy_in(src, part, info)
        os.replace(part, dst)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    fb = name_tags(src.stem)
    try:
        tags = tag_meme(dst, info, cfg, transcribe, fallback=fb)
    except Exception as e:          # il meme resta, con le etichette dal nome del file
        log.warning("labels of the meme %s not generated (%s): using the file name", mid, e)
        tags = sanitize_tags({}, info["duration"], fb)
    entry = {"id": mid, "file": dst.name, **tags, "durata": round(info["duration"], 2), "w": info["w"], "h": info["h"],
             "audio": info["audio"], "nome": src.name, "added": time.time()}
    items = [m for m in load_index(data) if m.get("id") != mid] + [entry]     # riletto: un altro import nel frattempo
    save_index(data, items)
    log.info("meme %s imported (%s)", mid, ", ".join(entry["tags"]) or "without labels")
    return entry


def list_memes(data):
    """Voci dell'indice con il percorso del file e se c'e' ancora."""
    d = memes_dir(data)
    out = []
    for m in load_index(data):
        f = d / (m.get("file") or f"{m['id']}.mp4")
        out.append({**m, "path": str(f), "exists": f.exists()})
    return out


def remove_meme(data, mid):
    """Toglie il meme dall'indice e cancella il suo file. -> True se c'era."""
    mid = str(mid or "").strip()
    items = load_index(data)
    hit = [m for m in items if m.get("id") == mid]
    if not hit:
        return False
    save_index(data, [m for m in items if m.get("id") != mid])
    d = memes_dir(data).resolve()
    for m in hit:
        f = (d / (m.get("file") or f"{mid}.mp4")).resolve()
        if f.parent == d:                   # solo dentro la cartella dei meme
            f.unlink(missing_ok=True)
    return True
