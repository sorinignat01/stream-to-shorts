"""Trova da sola le live FINITE nelle ultime 24 ore degli streamer seguiti, le scarica e le mette in libreria.

Uso:  python engine/discover.py --config C --data D [--hours 24] [--dry]
- Twitch: l'archivio delle dirette (/videos?filter=archives); YouTube: la scheda /streams.
- Salta le dirette ancora in corso (le registra gia' il monitor) e quelle gia' viste (library/seen_vods.json).
- Le live lunghe (spesso 8-12 ore) non si scaricano intere: oltre `auto_vod_max_hours` (3 h) si prendono
  tratti da 1 ora sparsi sulla live, ognuno diventa un contenuto in libreria.
- Filtro facoltativo sul titolo (`auto_vod_keywords`, es. gta, rp): lista vuota = tutte le live."""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import editor           # noqa: E402
import engine as eng    # noqa: E402

NOWIN = getattr(eng, "NOWIN", {})


def _ytdlp(args, timeout=120):
    r = subprocess.run([editor.find_bin("yt-dlp"), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, **NOWIN)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "yt-dlp failed")
    return r.stdout


def archive_url(url):
    u = url.rstrip("/")
    if "twitch.tv/" in u and "/videos" not in u:
        return u + "/videos?filter=archives&sort=time"
    if ("youtube.com/@" in u or "youtube.com/channel/" in u) and not u.endswith("/streams"):
        return u + "/streams"
    return u


def recent_vods(streamer, hours, per_channel=4):
    """[{id, url, title, start, end, duration}] delle dirette finite nelle ultime `hours` ore."""
    out, now = [], time.time()
    flat = json.loads(_ytdlp(["--flat-playlist", "-J", "--playlist-end", str(per_channel), archive_url(streamer["url"])]))
    for e in flat.get("entries") or []:
        url = e.get("url") or e.get("webpage_url")
        if not url:
            continue
        try:
            info = json.loads(_ytdlp(["-J", "--skip-download", url]))
        except Exception as ex:
            eng.log.warning("Info not available for %s: %s", url, ex)
            continue
        if info.get("live_status") in ("is_live", "is_upcoming", "post_live") or info.get("is_live") and info.get("live_status") != "was_live":
            continue        # ancora in diretta: ci pensa il monitor
        start, dur = info.get("timestamp") or info.get("release_timestamp"), float(info.get("duration") or 0)
        if not start or not dur:
            continue
        end = start + dur
        if now - end > hours * 3600:
            break           # l'archivio e' in ordine dal piu' recente: le altre sono piu' vecchie
        out.append({"id": str(info.get("id") or e.get("id")), "url": url, "title": info.get("title") or "",
                    "start": start, "end": end, "duration": dur})
    return out


def windows(duration, max_hours, piece=3600):
    """Tratti (inizio, fine) in secondi: tutta la live se e' corta, altrimenti pezzi da 1 h sparsi."""
    cap = max_hours * 3600
    if duration <= cap + 600:
        return [(0, duration)]
    n = max(1, int(cap // piece))
    step = duration / n
    return [(int(i * step + (step - piece) / 2), int(i * step + (step + piece) / 2)) for i in range(n)]


def download_section(url, a, b, out):
    """Scarica solo il tratto a-b (secondi) in 1080p."""
    eng.emit("vod", stage="download", progress=0, src=url)
    fmt = "bv*[height<=1080][height>=720]+ba/b[height<=1080][height>=720]/bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"
    args = ["-f", fmt, "--merge-output-format", "mp4", "--newline", "-o", str(out), url]
    if a > 0 or b:
        args[0:0] = ["--download-sections", f"*{a}-{b}"]
    p = subprocess.Popen([editor.find_bin("yt-dlp"), *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", **NOWIN)
    for line in p.stdout:
        if "[download]" in line and "%" in line:
            try:
                eng.emit("vod", stage="download", progress=float(line.split("%")[0].split()[-1]), src=url)
            except ValueError:
                pass
    if p.wait() != 0 or not Path(out).exists():
        raise RuntimeError(f"download failed: {url} ({a}-{b} s)")
    return str(out)


def _hms(s):
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}"


def discover(cfg, data, hours=None, dry=False):
    hours = float(hours or cfg.get("auto_vod_hours", 24))
    max_hours = float(cfg.get("auto_vod_max_hours", 3))
    max_vods = int(cfg.get("auto_vod_max", 3))
    kws = [k.lower() for k in cfg.get("auto_vod_keywords", []) if k.strip()]
    lib = eng.lib_dir(data)
    seen_f = lib / "seen_vods.json"
    seen = json.loads(seen_f.read_text(encoding="utf-8")) if seen_f.exists() else {}
    known = {s.get("url") for s in eng.load_sources(data)}
    found = []
    for st in cfg.get("streamers", []):
        if not st.get("url"):
            continue
        try:
            vods = recent_vods(st, hours)
        except Exception as ex:
            eng.emit("log", level="warning", msg=f"Archive of {st.get('name')} not readable: {ex}")
            continue
        for v in vods:
            if v["id"] in seen or v["url"] in known:
                continue
            if kws and not any(k in v["title"].lower() for k in kws):
                eng.emit("log", level="info", msg=f"Skipping «{v['title'][:60]}» of {st['name']}: title without {', '.join(kws)}")
                seen[v["id"]] = {"skipped": "keywords", "t": time.time()}
                continue
            found.append({**v, "streamer": st.get("name") or "streamer"})
    found.sort(key=lambda v: -v["end"])
    found = found[:max_vods]
    eng.emit("discover", found=[{k: v[k] for k in ("streamer", "title", "url", "duration")} for v in found])
    if dry or not found:
        eng.emit("log", level="info", msg=f"Streams finished in the last {hours:g} hours: {len(found)} new")
        return found
    eng.prune_library(data, cfg)
    inc = Path(data) / "incoming"
    inc.mkdir(parents=True, exist_ok=True)
    added = 0
    for v in found:
        parts = windows(v["duration"], max_hours)
        eng.emit("log", level="info", msg=f"Downloading the stream of {v['streamer']} «{v['title'][:60]}» "
                                          f"({_hms(v['duration'])}, {len(parts)} tratt{'o' if len(parts) == 1 else 'i'})")
        for k, (a, b) in enumerate(parts):
            out = inc / f"{eng.slug(v['streamer'])}_{eng.slug(v['id'])}_{k}.mp4"
            try:
                end = None if (a == 0 and b >= v["duration"]) else b
                # 1080p60 occupa circa 1 MB al secondo: senza spazio non si scarica (e si ferma qui)
                eng.disk_check(data, cfg, ((end or v["duration"]) - a) * 1024 ** 2, "download the stream", floor="min")
                path = download_section(v["url"], a, end, out)
                chat = None
                if cfg.get("funny_signal", True) and cfg.get("chat_download", True):
                    # chat dello stesso tratto, t relativo all'inizio del tratto; se manca si va avanti con l'audio
                    chat = eng.fetch_chat(v["url"], out.with_suffix(".chat.jsonl"), start=a or None, end=end)
                eng.ingest_source(path, v["streamer"], cfg, data, move=True, chat_path=chat)
                added += 1
            except eng.storage.DiskFull as ex:
                eng.emit("vod", stage="errore", error=str(ex), src=v["url"])
                eng.emit("log", level="warning", msg=str(ex))
                eng.emit_library(data, cfg)
                return found        # niente seen: la live si riprova quando c'e' spazio
            except Exception as ex:
                eng.log.exception("Stream %s not added", v["url"])
                eng.emit("vod", stage="errore", error=str(ex), src=v["url"])
                out.unlink(missing_ok=True)
                out.with_suffix(".chat.jsonl").unlink(missing_ok=True)
            eng.emit_library(data, cfg)
        seen[v["id"]] = {"url": v["url"], "t": time.time()}
        eng._save(seen_f, seen)
    # dimentica le live viste piu' di una settimana fa
    seen = {k: x for k, x in seen.items() if time.time() - x.get("t", 0) < 7 * 86400}
    eng._save(seen_f, seen)
    if added:
        eng.think_and_make(cfg, data)
    eng.emit("vod", stage="fatto")
    eng.emit_library(data, cfg)
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--data", default=str(Path(__file__).parent.parent / "data"))
    ap.add_argument("--hours", type=float)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    try:
        cfg = eng.read_json(a.config)
        cfg.setdefault("cam_cache_dir", str(Path(a.data).resolve() / "cache"))
        discover(cfg, a.data, a.hours, a.dry)
    except Exception as e:
        eng.log.exception("discover")
        eng.emit("error", msg=f"search for finished streams: {e}", cmd="discover")
        sys.exit(1)


if __name__ == "__main__":
    main()
