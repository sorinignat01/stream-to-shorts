"""Critica finale del video finito (protocollo gusto-video): controlli automatici con ffmpeg (loudness, neri, silenzi,
sottotitoli sopra il volto), foglio di fotogrammi del video finito e un passo Claude 'review' (sonnet, ragionamento
basso) che dice se funziona, i 3 problemi piu' gravi, cosa tenere e una correzione che il motore sa applicare da solo
(spostare la fine, togliere un effetto, spostare uno zoom). Un solo rimontaggio al massimo: lo decide engine.py.
Nessuna funzione di qui deve far fallire una clip: engine.py chiama tutto dentro try/except."""
import copy
import logging
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import editor

log = logging.getLogger("review")

STEP = "review"
REVIEW_MODEL, REVIEW_EFFORT, REVIEW_TIMEOUT = "sonnet", "low", 180
# passo nuovo registrato da qui (ask_claude legge questi dizionari a ogni chiamata; cfg 'review_claude_model' vince)
editor.STEP_DEFAULTS.setdefault(STEP, REVIEW_MODEL)
editor.EFFORT_DEFAULTS.setdefault(STEP, REVIEW_EFFORT)

LUFS_TARGET, LUFS_TOL, TP_MAX = -14.0, 2.0, -0.5
BLACK_MIN, SILENCE_DB, SILENCE_MIN = 0.2, -45, 0.7
SHEET_MAX, SHEET_CELL = 24, 160            # celle del foglio (verticale 9:16) e larghezza di ogni cella
END_DELTA, ZOOM_DELTA = (-6.0, 3.0), 2.0     # limiti delle correzioni automatiche
EFFECTS = ("zoom", "cold_open", "replay", "freeze", "meme", "shake", "emoji", "context", "names", "label", "sfx", "flash")
PATCH_TYPES = ("sposta_fine", "togli_effetto", "sposta_zoom")

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "funziona": {"type": "string"},
        "problemi": {"type": "array", "items": {"type": "object", "properties": {
            "t": {"type": "number"}, "cosa": {"type": "string"}, "correzione": {"type": "string"}},
            "required": ["t", "cosa", "correzione"]}},
        "da_tenere": {"type": "string"},
        "patch": {"type": "array", "items": {"type": "object", "properties": {
            "tipo": {"type": "string", "enum": list(PATCH_TYPES)},
            "effetto": {"type": "string", "enum": list(EFFECTS)},
            "indice": {"type": "integer"}, "delta": {"type": "number"}},
            "required": ["tipo"]}},
    },
    "required": ["funziona", "problemi", "da_tenere", "patch"],
}

# ---------------------------------------------------------------- controlli automatici (ffmpeg)

_NUM = r"(-?(?:\d+(?:\.\d+)?|inf))"


def _f(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def parse_ebur128(stderr):
    """Riepilogo finale di ebur128 -> {"I": LUFS, "LRA": LU, "TP": dBTP} (None dove manca). Solo il blocco 'Summary':
    le righe per fotogramma contengono anche loro 'I:'."""
    txt = stderr or ""
    k = txt.rfind("Summary:")
    if k < 0:
        return {"I": None, "LRA": None, "TP": None}
    s = txt[k:]

    def get(pat):
        m = re.search(pat, s)
        v = _f(m.group(1)) if m else None
        return v if v is not None and math.isfinite(v) else None      # -inf: video muto
    return {"I": get(r"\bI:\s*" + _NUM), "LRA": get(r"\bLRA:\s*" + _NUM), "TP": get(r"True peak:\s*Peak:\s*" + _NUM)}


def parse_blackdetect(stderr):
    """[[inizio, fine]] dei tratti neri."""
    return [[round(float(a), 3), round(float(b), 3)] for a, b in
            re.findall(r"black_start:\s*(-?[\d.]+)\s+black_end:\s*(-?[\d.]+)", stderr or "")]


def parse_silencedetect(stderr, total=None):
    """[[inizio, fine]] dei silenzi; un silenzio aperto fino alla fine si chiude su total."""
    out, start = [], None
    for m in re.finditer(r"silence_(start|end):\s*(-?[\d.]+)", stderr or ""):
        v = float(m.group(2))
        if m.group(1) == "start":
            start = max(0.0, v)
        elif start is not None:
            out.append([round(start, 3), round(v, 3)])
            start = None
    if start is not None and total:
        out.append([round(start, 3), round(float(total), 3)])
    return out


def measure(video):
    """Un passaggio di ffmpeg: loudness (ebur128 con true peak), tratti neri, silenzi. -> dict grezzo."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(video),
                        "-vf", f"scale=240:-2,blackdetect=d={BLACK_MIN}:pix_th=0.10",
                        "-af", f"silencedetect=n={SILENCE_DB}dB:d={SILENCE_MIN},ebur128=peak=true",
                        "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=300)
    err = r.stderr or ""
    dur = None
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", err)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return {"loudness": parse_ebur128(err), "black": parse_blackdetect(err),
            "silence": parse_silencedetect(err, dur), "duration": dur}


def check_issues(checks, total=None):
    """Controlli -> problemi in italiano (lista di stringhe), quelli che si sentono o si vedono davvero."""
    out = []
    ld = checks.get("loudness") or {}
    if ld.get("I") is not None and abs(ld["I"] - LUFS_TARGET) > LUFS_TOL:
        out.append(f"average volume {ld['I']:.1f} LUFS (target {LUFS_TARGET:.0f})")
    if ld.get("TP") is not None and ld["TP"] > TP_MAX:
        out.append(f"peaks at {ld['TP']:.1f} dBTP: risk of distortion")
    for a, b in checks.get("black") or []:
        out.append(f"black frames from {a:.1f} to {b:.1f} s")
    end = total or checks.get("duration")
    for a, b in checks.get("silence") or []:
        if b - a >= SILENCE_MIN and not (end and a >= end - 0.4):
            out.append(f"silence from {a:.1f} to {b:.1f} s")
    fc = checks.get("face_caption")
    if fc and fc.get("hits", 0) >= 2 and fc["hits"] * 3 >= fc.get("frames", 99):
        out.append(f"captions over the face in {fc['hits']} frames out of {fc['frames']}")
    return out[:8]


def caption_band(res=None):
    """Fascia verticale (y0, y1) della parola dei sottotitoli nel video finito: cap_y dal render se lo restituisce,
    altrimenti la posizione sicura predefinita (la parola sta a +130 nel PNG dei sottotitoli, alta CAP_BAND)."""
    cap_y = (res or {}).get("cap_y")
    cap_y = cap_y if isinstance(cap_y, (int, float)) else editor.SAFE_CAP_Y
    mid = cap_y + 130
    return mid - editor.CAP_BAND // 2, mid + editor.CAP_BAND // 2


def face_caption_overlap(video, times, band, xr=None):
    """Quanti fotogrammi (ai secondi `times` del video finito) hanno un volto che tocca la fascia dei sottotitoli.
    -> {"hits", "frames"} o None se il rilevatore di volti non c'e' / non riesce."""
    try:
        import cv2
        import numpy as np
        if not (editor.YUNET.exists() and hasattr(cv2, "FaceDetectorYN")):
            return None
        x0, x1 = xr or (editor.COL_CX - editor.TEXT_W // 2, editor.COL_CX + editor.TEXT_W // 2)
        sc = 0.5
        fw, fh = int(editor.W * sc), int(editor.H * sc)
        det = cv2.FaceDetectorYN.create(str(editor.YUNET), "", (fw, fh), 0.6, 0.3, 20)
        hits = n = 0
        for t in times:
            r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                                "-vf", f"scale={fw}:{fh}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                               capture_output=True, timeout=60)
            if len(r.stdout) < fw * fh * 3:
                continue
            fr = np.frombuffer(r.stdout[:fw * fh * 3], np.uint8).reshape(fh, fw, 3)
            n += 1
            _, faces = det.detect(fr)
            for f in faces if faces is not None else []:
                x, y, w, h = (float(v) / sc for v in f[:4])
                if y < band[1] and y + h > band[0] and x < x1 and x + w > x0:
                    hits += 1
                    break
        return {"hits": hits, "frames": n} if n else None
    except Exception as e:
        log.warning("caption/face check failed (%s)", e)
        return None


def run_checks(video, res=None, face_times=None):
    """Tutti i controlli automatici del video finito: {loudness, black, silence, face_caption, problemi}."""
    c = measure(video)
    if face_times:
        c["face_caption"] = face_caption_overlap(video, face_times, caption_band(res))
    c["problemi"] = check_issues(c, (res or {}).get("duration"))
    return c

# ---------------------------------------------------------------- foglio di fotogrammi (come gusto-video)


def sheet_times(total, n=None):
    """Secondi dei fotogrammi del foglio: uno ogni ~2 s (6-24 celle), presi a meta' di ogni intervallo."""
    n = n or int(min(SHEET_MAX, max(6, round(total / 2))))
    step = total / n
    return n, step, [round(step * (i + 0.5), 2) for i in range(n)]


def contact_sheet(video, out, total):
    """Foglio del video finito con ffmpeg (fps + scale + tile, il comando di gusto-video) e i secondi scritti su ogni
    cella (con PIL: questo ffmpeg non ha drawtext). -> (out, [secondi])."""
    n, step, times = sheet_times(total)
    cols = 6 if n > 12 else (3 if n <= 6 else 4)
    rows = -(-n // cols)
    # fotogrammi scelti per numero (esatti): il filtro fps prende l'ultimo fotogramma di ogni intervallo, non quello
    # del secondo scritto sulla cella
    fps = editor.probe(video).get("fps") or 30.0
    pick = "+".join(f"eq(n\\,{int(round(t * fps))})" for t in times)
    editor.run(["ffmpeg", "-y", "-v", "error", "-i", str(video),
                "-vf", f"select='{pick}',scale={SHEET_CELL}:-2,tile={cols}x{rows}", "-fps_mode", "vfr",
                "-frames:v", "1", "-q:v", "4", str(out)])
    try:
        from PIL import Image, ImageDraw
        im = Image.open(out).convert("RGB")
        cw, ch = im.width // cols, im.height // rows
        d = ImageDraw.Draw(im)
        font = editor._font(max(12, cw // 7))
        for i, t in enumerate(times):
            d.text(((i % cols) * cw + 4, (i // cols) * ch + 3), f"{t:.1f}s", font=font, fill=(255, 230, 0),
                   stroke_width=2, stroke_fill=(0, 0, 0))
        im.save(out, quality=82)
    except Exception as e:          # senza scritte va bene lo stesso: i secondi sono anche nel prompt
        log.warning("seconds on the sheet not written (%s)", e)
    return out, times

# ---------------------------------------------------------------- piano: indici degli effetti e tempi del video finito


def out_offsets(plan):
    """[(a, b, inizio nel video finito)] per ogni taglio, approssimato: cold open prima di tutto, replay e freeze
    aggiungono la loro durata dopo il punto in cui stanno."""
    co = plan.get("cold_open") or {}
    off = (co["end"] - co["start"]) if co.get("end") is not None and co.get("start") is not None else 0.0
    rp, fr = plan.get("replay") or {}, plan.get("freeze") or {}
    extra = []
    if rp.get("end") is not None:
        extra.append((rp["end"], (rp["end"] - rp["start"]) / max(0.1, rp.get("speed", 0.45))))
    if fr.get("t") is not None:
        extra.append((fr["t"], fr.get("dur", 0.6)))
    rows = []
    for a, b in _segs(plan):
        rows.append((a, b, off))
        off += (b - a) + sum(d for t, d in extra if a <= t <= b)
    return rows


def raw_to_out(t, plan, tl=None):
    """Secondo del raw -> secondo del video finito: con la timeline del render (res["timeline"]) e' esatto, senza
    si stima dai tagli (out_offsets)."""
    if tl:
        try:
            return editor.map_time(t, tl)
        except Exception:
            pass
    for a, b, o in out_offsets(plan):
        if a <= t <= b:
            return o + (t - a)
    return None


def _segs(plan):
    return [(float(s[0]), float(s[1])) if isinstance(s, (list, tuple)) else (float(s["start"]), float(s["end"]))
            for s in plan.get("segments") or []]


def _piece_out(k, v, plan, tl=None):
    """(inizio, fine) nel video finito dell'apertura sul momento o del replay; None se non si trova."""
    kind = {"cold_open": "cold", "replay": "replay"}[k]
    if tl and isinstance(tl[0], dict):
        for o0, o1, p in editor.tl_spans(tl):
            if p["kind"] == kind:
                return o0, o1
        return None
    try:
        a, b = float(v["start"]), float(v["end"])
    except (KeyError, TypeError, ValueError):
        return None
    if kind == "cold":
        return 0.0, b - a
    o = raw_to_out(b, plan)
    if o is None:
        return None
    return o, o + (b - a) / max(0.1, float(v.get("speed") or 0.45))


def effect_lines(plan, tl=None):
    """Elenco degli effetti del piano con l'indice (quello che la correzione deve citare) e il secondo nel video."""
    fx = {f.get("t"): f for f in plan.get("zoom_fx") or []}
    o = lambda t: (f"{raw_to_out(t, plan, tl):.1f}" if raw_to_out(t, plan, tl) is not None else "?")    # noqa: E731
    rows = []
    for i, t in enumerate(plan.get("zooms") or []):
        f = fx.get(t) or {}
        rows.append(f"zoom {i}: video {o(t)} s ({f.get('kind', 'snap')}{' x%.2f' % f['amount'] if f.get('amount') else ''})"
                    + (" - the key moment" if i == 0 else ""))
    for k in ("cold_open", "replay"):
        v = plan.get(k)
        if isinstance(v, dict) and v.get("start") is not None:
            # secondi del video finito come per gli altri effetti (il foglio e i problemi del critico sono su quel tempo):
            # con i secondi del raw il critico confondeva il replay con un altro punto del video
            w = _piece_out(k, v, plan, tl)
            where = f"video {w[0]:.1f}-{w[1]:.1f} s" if w else "video ?"
            rows.append(f"{k}: {where} (raw {v['start']:.1f}-{v['end']:.1f} s)"
                        + (f" at speed {v.get('speed')}" if k == "replay" else ""))
    if isinstance(plan.get("freeze"), dict):
        rows.append(f"freeze: video {o(plan['freeze']['t'])} s \"{plan['freeze'].get('text', '')}\"")
    if isinstance(plan.get("meme"), dict):
        rows.append(f"meme: video {o(plan['meme']['t'])} s ({plan['meme'].get('id')})")
    if isinstance(plan.get("context"), dict):
        rows.append(f"context: \"{plan['context'].get('text', '')}\"")
    for key, name, txt in (("shake", "shake", None), ("emoji", "emoji", "emoji"), ("names", "names", "label"),
                           ("labels", "label", "text"), ("sfx", "sfx", "kind")):
        for i, v in enumerate(plan.get(key) or []):
            if isinstance(v, dict) and v.get("t") is not None:
                rows.append(f"{name} {i}: video {o(v['t'])} s" + (f" \"{v.get(txt, '')}\"" if txt else ""))
    for i, t in enumerate(plan.get("flashes") or []):
        rows.append(f"flash {i}: video {o(t)} s")
    return rows


def kept_lines(plan, tx, tl=None):
    """Le frasi tenute nel montaggio, coi secondi del video finito."""
    out = []
    for s in (tx or {}).get("segments") or []:
        m = (s["s"] + s["e"]) / 2
        t = raw_to_out(m, plan, tl)
        if t is not None:
            out.append(f"[{t:.1f}] {s.get('text', '').strip()}")
    return "\n".join(out[:60]) or "(no speech)"


REVIEW_RULES = """You are the final critic of an automated editor of vertical gaming shorts ({game}). You get a contact sheet of the FINISHED video (each cell labelled with its second of the finished video), the kept lines, the effects of the edit and automatic measurements.
Judge it like a demanding short-form editor, in this order:
1. funziona: one sentence - does the moment land, what arrives and what does not.
2. problemi: the 3 worst problems at most, worst first, each with the second of the finished video (t), what is wrong (cosa) and the fix (correzione). Concrete, no small details, no empty praise. Only real problems: an empty list is fine.
3. da_tenere: what works and must not be lost in a revision (one or two sentences).
Write funziona, cosa, correzione and da_tenere in English, short and plain.
{patch_rules}"""

PATCH_RULES = """4. patch: corrections the engine can apply by itself, at most 2, only for a problem you listed; empty list when the fix is anything else or nothing is wrong. Allowed:
- {"tipo": "sposta_fine", "delta": seconds} moves the end of the video (negative = ends earlier; -6..+3), e.g. when it drags on after the laugh or cuts the reaction.
- {"tipo": "togli_effetto", "effetto": one of zoom|cold_open|replay|freeze|meme|shake|emoji|context|names|label|sfx|flash, "indice": the index in the list below (0 for single effects)} removes an effect that does not add, spoils the joke or covers something.
- {"tipo": "sposta_zoom", "indice": zoom index, "delta": seconds -2..+2} when a zoom misses the punchline word or the impact.
Never invent other fields."""


def build_prompt(plan, tx, total, checks, times, cfg, patchable=True, parts=None, tl=None):
    rules = REVIEW_RULES.format(game=editor.game_name(cfg or {}),
                                patch_rules=PATCH_RULES if patchable else "4. patch: always an empty list.")
    probs = (checks or {}).get("problemi") or []
    body = [rules, "",
            f"Finished video: {total:.1f} s, style {plan.get('style', 'story')}. Title: {plan.get('title') or plan.get('header') or '-'}",
            f"Contact sheet cells at seconds: {', '.join(f'{t:.1f}' for t in times)}" if times else "(no contact sheet)"]
    if parts:
        body.append("Parts in order: " + "; ".join(parts))
    else:
        body += ["", "Kept lines ([second of the finished video] text):", kept_lines(plan, tx, tl), "",
                 "Effects (index: where):", "\n".join(effect_lines(plan, tl)) or "(none)"]
    body += ["", "Automatic checks: " + ("; ".join(probs) if probs else "nothing wrong measured")]
    ld = (checks or {}).get("loudness") or {}
    if ld.get("I") is not None:
        body.append(f"Loudness {ld['I']:.1f} LUFS, true peak {ld.get('TP')} dBTP.")
    return "\n".join(body)


def sanitize_review(r, patchable=True):
    """Risposta del critico -> forma fissa (testi puliti, al massimo 3 problemi e 2 correzioni valide)."""
    r = r if isinstance(r, dict) else {}
    txt = lambda v, n=300: " ".join(str(v or "").split())[:n]       # noqa: E731
    probs = []
    for p in r.get("problemi") or []:
        if isinstance(p, dict) and txt(p.get("cosa")):
            probs.append({"t": round(editor._num(p.get("t"), 0.0), 1), "cosa": txt(p.get("cosa"), 200),
                          "correzione": txt(p.get("correzione"), 200)})
    patch = []
    for p in (r.get("patch") or []) if patchable else []:
        if not isinstance(p, dict) or p.get("tipo") not in PATCH_TYPES:
            continue
        q = {"tipo": p["tipo"]}
        if p["tipo"] in ("sposta_fine", "sposta_zoom"):
            d = editor._num(p.get("delta"))
            if d is None:
                continue
            q["delta"] = round(d, 2)
        if p["tipo"] in ("togli_effetto", "sposta_zoom"):
            q["indice"] = int(editor._num(p.get("indice"), 0))
        if p["tipo"] == "togli_effetto":
            if p.get("effetto") not in EFFECTS:
                continue
            q["effetto"] = p["effetto"]
        patch.append(q)
    return {"funziona": txt(r.get("funziona")), "problemi": probs[:3], "da_tenere": txt(r.get("da_tenere")),
            "patch": patch[:2]}


def review_video(video, plan, tx, cfg, res=None, patchable=True, parts=None, workdir=None):
    """Controlli automatici + foglio del video finito + passo Claude 'review'. -> critica (dict) con 'controlli'.
    Solleva se Claude non risponde: chi chiama decide (la clip non deve mai fallire per questo)."""
    video = Path(video)
    total = float((res or {}).get("duration") or editor.probe(video)["duration"])
    n, step, times = sheet_times(total)
    # volti: sei istanti sparsi nel video (i sottotitoli ci sono quasi sempre quando si parla)
    try:
        checks = run_checks(video, res, face_times=times[1::max(1, len(times) // 6)][:6])
    except Exception as e:
        log.warning("automatic checks failed (%s)", e)
        checks = {"problemi": []}
    tmp = Path(workdir or tempfile.mkdtemp(prefix="review_"))
    try:
        try:
            sheet, times = contact_sheet(video, tmp / "sheet.jpg", total)
        except Exception as e:
            log.warning("sheet of the finished video failed (%s): reviewing from the text only", e)
            sheet, times = None, []
        prompt = build_prompt(plan, tx, total, checks, times, cfg, patchable, parts, tl=(res or {}).get("timeline"))
        rcfg = dict(cfg or {})
        r = editor.ask_claude(prompt, REVIEW_SCHEMA, rcfg, timeout=int(rcfg.get("review_timeout", REVIEW_TIMEOUT)),
                              images=[str(sheet)] if sheet else None, step=STEP,
                              system=editor.editing_taste() or None)
    finally:
        if not workdir:
            shutil.rmtree(tmp, ignore_errors=True)
    crit = sanitize_review(r, patchable)
    crit["controlli"] = {k: checks.get(k) for k in ("loudness", "problemi", "face_caption") if checks.get(k) is not None}
    return crit

# ---------------------------------------------------------------- correzioni automatiche (sul piano, mai su sanitize)


def _inside(t, segs):
    return t is not None and any(a <= t <= b for a, b in segs)


def prune_to_segments(plan):
    """Dopo un cambio dei tagli: via ogni effetto fuori dai tagli (cold open e replay devono stare in un taglio solo).
    zooms e zoom_fx restano allineati. Modifica plan e lo restituisce."""
    segs = _segs(plan)
    keep = lambda t: _inside(editor._num(t), segs)      # noqa: E731
    if "zooms" in plan:
        plan["zooms"] = [z for z in plan.get("zooms") or [] if keep(z)]
    if "zoom_fx" in plan:
        plan["zoom_fx"] = [f for f in plan.get("zoom_fx") or [] if keep(f.get("t"))]
    for k in ("labels", "sfx", "shake", "emoji", "names"):
        if k in plan:
            plan[k] = [x for x in plan.get(k) or [] if isinstance(x, dict) and keep(x.get("t"))]
    if "flashes" in plan:
        plan["flashes"] = [t for t in plan.get("flashes") or [] if keep(t)]
    for k in ("freeze", "meme"):
        if isinstance(plan.get(k), dict) and not keep(plan[k].get("t")):
            plan.pop(k)
    for k in ("cold_open", "replay"):
        v = plan.get(k)
        if isinstance(v, dict):
            a, b = editor._num(v.get("start")), editor._num(v.get("end"))
            if a is None or b is None or not any(x <= a and b <= y + 1e-6 for x, y in segs):
                plan.pop(k)
    p = editor._num(plan.get("end_after_peak"))
    if p is not None and not _inside(p, segs):
        plan.pop("end_after_peak")
    return plan


def _move_end(plan, delta, words, duration):
    segs = [list(s) for s in _segs(plan)]
    if not segs:
        return None
    end = segs[-1][1] + delta
    if delta < 0:
        # mai prima del picco della risata: la fine resta almeno 0.3 s dopo end_after_peak (regola "finisci dopo la risata")
        peak = editor._num(plan.get("end_after_peak"))
        if peak is not None and _inside(peak, segs):
            end = max(end, peak + 0.3)
            if end >= segs[-1][1] - 0.1:
                return None
        while segs and segs[-1][0] >= end - 0.8 and not (peak is not None and segs[-1][0] <= peak <= segs[-1][1]):
            segs.pop()      # pezzi che finirebbero tutti dopo la nuova fine (o troppo corti)
        if not segs:
            return None
        if end < segs[-1][1]:
            w = next((w for w in words if w["s"] < end < w["e"]), None)
            if w:           # mai a meta' di una parola: si finisce dopo, se e' vicina, se no prima
                end = w["e"] + 0.05 if w["e"] - end <= 0.4 else w["s"] - 0.02
            segs[-1][1] = max(segs[-1][0] + 0.8, end)
    else:
        end = min(duration, end)
        w = next((w for w in words if w["s"] < end < w["e"]), None)
        if w and w["e"] - end <= 0.6:
            end = min(duration, w["e"] + 0.05)
        segs[-1][1] = max(segs[-1][1], end)
    total = sum(b - a for a, b in segs)
    if total < editor.CLIP_MIN - 0.5 or total > editor.CLIP_MAX + 0.5:
        return None
    return [[round(a, 3), round(b, 3)] for a, b in segs]


def apply_patch(plan, patch, tx, duration):
    """Correzioni del critico -> (piano nuovo, [descrizioni in italiano]) o (None, []) se nessuna si puo' applicare.
    Lavora su una copia; non richiama sanitize_plan (che rifarebbe gli zoom 'vecchi' e la durata minima)."""
    p = copy.deepcopy(plan)
    words = sorted((tx or {}).get("words") or [], key=lambda w: w["s"])
    done = []
    for q in patch or []:
        tipo = q.get("tipo")
        if tipo == "sposta_fine":
            d = min(END_DELTA[1], max(END_DELTA[0], float(q.get("delta") or 0)))
            if abs(d) < 0.1:
                continue
            segs = _move_end(p, d, words, duration)
            if not segs:
                continue
            old = _segs(p)[-1][1]
            p["segments"] = segs
            prune_to_segments(p)
            done.append(f"end moved by {segs[-1][1] - old:+.1f} s")
        elif tipo == "togli_effetto":
            k, i = q.get("effetto"), int(q.get("indice") or 0)
            if k == "zoom":
                zs = p.get("zooms") or []
                if 0 <= i < len(zs):
                    t = zs.pop(i)
                    if "zoom_fx" in p:
                        p["zoom_fx"] = [f for f in p.get("zoom_fx") or [] if f.get("t") != t]
                    done.append(f"removed the zoom {i}")
            elif k in ("cold_open", "replay", "freeze", "meme", "context"):
                if p.pop(k, None) is not None:
                    done.append(f"removed {k}")
            else:
                key = {"label": "labels", "flash": "flashes"}.get(k, k)
                lst = p.get(key)
                if isinstance(lst, list) and 0 <= i < len(lst):
                    lst.pop(i)
                    done.append(f"removed {k} {i}")
        elif tipo == "sposta_zoom":
            zs, i = p.get("zooms") or [], int(q.get("indice") or 0)
            d = min(ZOOM_DELTA, max(-ZOOM_DELTA, float(q.get("delta") or 0)))
            if not (0 <= i < len(zs)) or abs(d) < 0.05:
                continue
            t0 = zs[i]
            t = round(t0 + d, 3)
            if not _inside(t, _segs(p)) or any(abs(t - z) < 1.5 for j, z in enumerate(zs) if j != i):
                continue
            zs[i] = t
            for f in p.get("zoom_fx") or []:
                if f.get("t") == t0:
                    f["t"] = t
                    break
            done.append(f"zoom {i} moved by {d:+.1f} s")
    return (p, done) if done else (None, [])
