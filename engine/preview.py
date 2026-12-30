"""Anteprime delle inquadrature: un fotogramma di QUESTA clip in ogni layout, fatto col vero editor.render.

Uso:  python engine/preview.py --clip <cartella della clip> --config C --data D [--layouts auto,cutout,split,...] [--t S]
      [--cached-only] [--force]
- Rende ~0.6 s attorno al momento migliore (peak della clip, altrimenti il centro del tratto piu' lungo) senza
  voce, musica ne' effetti, poi ne estrae un JPG 540x960.
- Cache: <clip>/previews/<layout>-<hash>.jpg (+ .json col layout scelto davvero). L'hash comprende la data di
  modifica di editor.py (e dei moduli di inquadratura), del raw.mp4, gli overrides salvati e l'istante: se il codice
  delle inquadrature cambia, le anteprime si rifanno da sole.
- Eventi JSON su stdout (come engine.py): {"event":"preview", layout, file, actual, cached} per ogni layout,
  {"event":"preview_error", layout, error} se uno non riesce, alla fine {"event":"previews", items:[...]};
  {"event":"preview_fatal", msg} se la clip non si puo' vedere in anteprima (piu' parti, sorgente eliminata).
Non tocca final.mp4 ne' clip.json."""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

LAYOUTS = ("auto", "cutout", "split")
WIN = 0.6                     # secondi resi per ogni anteprima
PRE, PROXY_LEN = 1.4, 3.2     # pezzo corto di raw.mp4 (attorno all'istante) su cui si rende: la scontornatura
                              # dell'avatar lavora su tutto il file, sul raw intero ci vorrebbero minuti
# moduli che decidono la geometria: se cambia uno di questi, le anteprime si rifanno
GEOM_FILES = ("editor.py", "reframe.py", "matting.py", "detect.py")
# overrides salvati che cambiano l'inquadratura (tagli, audio e sottotitoli no)
GEOM_KEYS = ("style", "cam_box", "game_box", "track")


def emit(event, **kw):
    print(json.dumps({"event": event, **kw}, ensure_ascii=False), flush=True)


def code_stamp():
    here = Path(__file__).parent
    out = []
    for f in GEOM_FILES:
        p = here / f
        if p.exists():
            st = p.stat()
            out.append(f"{f}:{st.st_size}:{int(st.st_mtime)}")
    return "|".join(out)


def pick_time(rec, segs, dur):
    """Istante dell'anteprima nel tempo di raw.mp4: il picco della clip se cade in un tratto, sennò il centro del
    tratto piu' lungo."""
    peak = rec.get("peak")
    start = rec.get("source_start")
    if isinstance(peak, (int, float)) and isinstance(start, (int, float)):
        t = float(peak) - float(start)
        for a, b in segs:
            if a + WIN / 2 <= t <= b - WIN / 2:
                return t
    if segs:
        a, b = max(segs, key=lambda s: s[1] - s[0])
        return (a + b) / 2
    return (dur or 2.0) / 2


def make_proxy(editor, raw, start, length, folder, cfg, streamer):
    """Copia corta di raw.mp4 (start..start+length) + le analisi della webcam/grafiche fatte sul raw INTERO, cosi'
    l'inquadratura e' la stessa del video vero (webcam trovata sull'intera clip, non su 3 secondi)."""
    proxy = folder / "raw.mp4"
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(raw), "-t", f"{length:.3f}",
                        "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(proxy)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not proxy.exists():
        raise RuntimeError((r.stderr or "ffmpeg").strip().splitlines()[-1])
    # funzioni interne dell'editor: se cambiano, si va avanti e le analisi si rifanno sul pezzo corto
    try:
        cam = editor.find_cam(raw, cfg, streamer)          # cache .cam.json del raw (come un rimontaggio)
        side = {"key": editor._file_key(proxy), "v": editor.CAM_SIDECAR_V, "cam": cam}
        try:
            side["overlays"] = editor.get_overlays(raw, cam)
        except Exception:
            pass
        old = editor._side_read(raw)
        if "claude_overlays" in old:
            side["claude_overlays"] = old["claude_overlays"]
        (folder / "raw.mp4.cam.json").write_text(json.dumps(side), encoding="utf-8")
    except Exception as e:
        print(f"preview: webcam not copied ({e})", file=sys.stderr)
    try:
        editor._face_cache[(str(proxy), 24)] = editor._face_hits(raw)
    except Exception as e:
        print(f"preview: faces not copied ({e})", file=sys.stderr)
    return proxy


def shift_tx(tx, off, length):
    """Trascrizione spostata sul pezzo corto (tempi - off), solo cio' che cade dentro."""
    out = {k: v for k, v in (tx or {}).items() if k not in ("words", "segments")}
    for k in ("words", "segments"):
        items = []
        for w in (tx or {}).get(k) or []:
            try:
                s_, e_ = float(w["s"]) - off, float(w["e"]) - off
            except (KeyError, TypeError, ValueError):
                continue
            if e_ > 0 and s_ < length:
                items.append({**w, "s": round(max(0.0, s_), 3), "e": round(min(length, e_), 3)})
        out[k] = items
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clip", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--layouts", default=",".join(LAYOUTS))
    ap.add_argument("--t", type=float, default=None, help="time in seconds of raw.mp4 (default: peak/centre)")
    ap.add_argument("--force", action="store_true", help="make it again even if cached")
    ap.add_argument("--style", choices=("story", "reaction"), help="style to try (default: the saved one)")
    ap.add_argument("--cached-only", action="store_true", help="only the ones already made (no render)")
    a = ap.parse_args()

    try:
        import editor
        d = Path(a.clip).resolve()
        rec = json.loads((d / "clip.json").read_text(encoding="utf-8"))
        cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
        cfg.setdefault("cam_cache_dir", str(Path(a.data).resolve() / "cache"))
        raw = d / "raw.mp4"
        if rec.get("parts_spec"):
            raise RuntimeError("this video has several parts: previews are not available")
        if rec.get("kind"):
            raise RuntimeError("this video joins several moments: previews are not available")
        if not raw.exists():
            raise RuntimeError("the source video of this clip is gone: previews are not available")
        if not isinstance(rec.get("plan"), dict) or not rec["plan"].get("segments"):
            raise RuntimeError("this clip has no edit plan: previews are not available")
    except Exception as e:
        emit("preview_fatal", msg=str(e) or type(e).__name__)     # non "error": l'app non deve fare un avviso globale
        return

    want = [x for x in (s.strip() for s in a.layouts.split(",")) if x in LAYOUTS] or list(LAYOUTS)
    info = editor.probe(raw)
    ov_saved = rec.get("overrides") or {}
    segs = ov_saved.get("segments") or rec["plan"]["segments"]
    segs = [[float(x), float(y)] for x, y in segs]
    dur = info.get("duration") or 0
    t = a.t if a.t is not None else pick_time(rec, segs, dur)
    t0 = max(0.0, min(t - WIN / 2, max(0.0, dur - WIN))) if dur else max(0.0, t - WIN / 2)
    t1 = t0 + WIN
    geom = {k: ov_saved[k] for k in GEOM_KEYS if k in ov_saved}
    if a.style:
        geom["style"] = a.style
    rst = raw.stat()
    base_key = json.dumps([code_stamp(), rst.st_size, int(rst.st_mtime), round(t0, 2), geom,
                           cfg.get("overlay_hide"), cfg.get("reframe_track"), cfg.get("game_subs_cover", True)],
                          sort_keys=True)
    outdir = d / "previews"

    off = max(0.0, t0 - PRE)
    plan = dict(rec["plan"])
    plan["segments"] = [[round(t0 - off, 3), round(t1 - off, 3)]]
    plan["zooms"] = []
    plan["flashes"] = []
    plan["sfx"] = []
    plan["outro_voice"] = ""
    # effetti nuovi del piano (secondi del raw intero, qui il pezzo e' spostato di `off`): fuori dall'anteprima,
    # che serve solo per l'inquadratura (niente apertura, ralenti, fermo immagine, meme, scritte nel punto sbagliato)
    for k in ("cold_open", "replay", "freeze", "meme", "shake", "emoji", "names", "context", "zoom_fx", "end_after_peak"):
        plan.pop(k, None)

    items = []
    rcfg = {**cfg, "diarize": False, "music": "off"}     # un colore solo per i sottotitoli: niente analisi delle voci
    proxy_dir = None
    src, tx = raw, rec.get("tx") or {"words": []}

    def ensure_proxy():
        nonlocal proxy_dir, src, tx
        if proxy_dir is not None:
            return
        proxy_dir = Path(tempfile.mkdtemp(prefix="gtaprevsrc_"))
        try:
            src = make_proxy(editor, raw, off, PROXY_LEN, proxy_dir, cfg, rec.get("streamer"))
            tx = shift_tx(rec.get("tx") or {}, off, PROXY_LEN)
        except Exception as e:                     # niente pezzo corto: si rende sul raw intero (piu' lento)
            print(f"preview: short piece failed ({e}), using the whole raw file", file=sys.stderr)
            src, tx = raw, rec.get("tx") or {"words": []}
            plan["segments"] = [[round(t0, 3), round(t1, 3)]]

    for lay in want:
        h = hashlib.sha1(f"{lay}|{base_key}".encode()).hexdigest()[:12]
        jpg = outdir / f"{lay}-{h}.jpg"
        meta = jpg.with_suffix(".json")
        if jpg.exists() and meta.exists() and not a.force:
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                item = {"layout": lay, "file": str(jpg), "actual": m.get("actual"), "t": m.get("t"), "cached": True}
                items.append(item)
                emit("preview", **item)
                continue
            except Exception:
                pass
        if a.cached_only:
            continue
        emit("preview_start", layout=lay)
        outdir.mkdir(exist_ok=True)
        ensure_proxy()
        tmp = Path(tempfile.mkdtemp(prefix="gtaprev_"))
        try:
            ov = {**geom, "layout": lay, "narration": "off", "sfx": False, "rng_seed": str(d / "final.mp4")}
            if ov_saved.get("captions"):
                sh = off if src is not raw else 0.0
                ov["captions"] = [{**c, "s": round(float(c["s"]) - sh, 3)} for c in ov_saved["captions"]
                                  if isinstance(c, dict) and isinstance(c.get("s"), (int, float))]
            mp4 = tmp / "p.mp4"
            started = time.time()
            res = editor.render(src, plan, tx, rcfg, mp4, facecam="auto", lang=rec.get("language"),
                                music=False, overrides=ov, streamer=rec.get("streamer"))
            # fotogramma a meta' del pezzo reso (il titolo e' gia' visibile, gli stacchi d'inizio sono passati)
            mid = max(0.05, float(res.get("duration") or WIN) / 2)
            part = jpg.with_suffix(".part.jpg")
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{mid:.2f}", "-i", str(mp4), "-frames:v", "1",
                                "-vf", "scale=540:960:flags=lanczos", "-q:v", "3", str(part)],
                               capture_output=True, text=True)
            if r.returncode != 0 or not part.exists():
                raise RuntimeError((r.stderr or "ffmpeg did not extract the frame").strip().splitlines()[-1])
            for old in outdir.glob(f"{lay}-*"):          # anteprime vecchie dello stesso layout
                if old.name not in (jpg.name, meta.name, part.name):
                    try:                                  # Windows: file ancora aperto (immagine mostrata) -> resta
                        old.unlink(missing_ok=True)
                    except OSError:
                        pass
            part.replace(jpg)
            m = {"layout": lay, "actual": res.get("layout"), "t": round(t0 + mid, 2),
                 "secs": round(time.time() - started, 1)}
            meta.write_text(json.dumps(m), encoding="utf-8")
            item = {"layout": lay, "file": str(jpg), "actual": m["actual"], "t": m["t"], "cached": False}
            items.append(item)
            emit("preview", **item)
        except Exception as e:
            items.append({"layout": lay, "error": str(e) or type(e).__name__})
            emit("preview_error", layout=lay, error=str(e) or type(e).__name__)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if proxy_dir is not None:
        shutil.rmtree(proxy_dir, ignore_errors=True)
    emit("previews", items=items, t=round(t, 2))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        emit("preview_fatal", msg=str(e) or type(e).__name__)
