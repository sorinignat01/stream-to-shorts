"""Reframe che segue il soggetto (stile "ReframeAnything"): la finestra 9:16 sul gameplay 16:9 si sposta piano dietro
all'azione invece di restare fissa al centro.

1. soggetto per fotogramma (~5 fps, fotogrammi piccoli in grigio): flusso ottico Farneback, si toglie il movimento della
   telecamera (mediana del flusso) e resta cio' che si muove per conto suo; quando la telecamera insegue (guida,
   inseguimenti) vale anche il contrario, cio' che resta fermo e ha bordi mentre lo sfondo scorre = il personaggio/l'auto
   seguiti. Peso verso il centro-basso (terza persona di GTA); webcam, grafiche della diretta, HUD e pixel fermi esclusi.
2. percorso liscio: mediana -> zona morta con isteresi (o "cinematic": fermo, si sposta solo sui grandi spostamenti) ->
   limite di velocita' -> media mobile. Tutti i passaggi restano dentro ai valori di partenza: niente sbalzi oltre il
   soggetto, niente tremolio; se il percorso si muove poco resta il ritaglio fisso.
3. espressione ffmpeg lineare a tratti per crop x, con uno scalino netto a ogni stacco (mai una panoramica sul taglio).

Impostazioni: cfg['reframe_track'] = auto|on|off (+ 'cinematic' come modo), override per clip overrides['track'] con gli
stessi valori. Un ritaglio scelto a mano (overrides['game_box']) vince sempre."""
import os
import subprocess

import numpy as np

SW, SH = 256, 144          # fotogrammi di analisi
FPS = 5.0                  # campioni al secondo
MODES = ("auto", "on", "off", "cinematic")
_NOWIN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}   # niente console su Windows

# parametri del percorso, in frazioni della larghezza del ritaglio (cw) e secondi
DEAD = 0.15                # il soggetto puo' muoversi di +-15% di cw attorno al centro senza spostare la finestra
VMAX = 0.45                # velocita' massima della finestra: 45% di cw al secondo
SMOOTH_S = 0.6             # media mobile finale (ease in/out)
MIN_RUN_S = 1.0            # tratti di soggetto trovato piu' corti di cosi' (tra due buchi) non contano
MED_S = 1.4                # mediana sui campioni grezzi (toglie i salti di un fotogramma)
MIN_MOVE = 0.05            # spostamenti netti piu' piccoli di cosi' (5% di cw) non si fanno
MIN_RANGE = 0.08           # se la finestra si muoverebbe meno di cosi' in tutto il tratto: resta ferma
CINE_JUMP = 0.28           # cinematic: si sposta solo se il soggetto resta oltre il 28% di cw...
CINE_HOLD_S = 1.0          # ...per almeno un secondo
AUTO_SPREAD = 0.30         # auto: segue solo se il soggetto spazia (p90-p10) oltre il 30% di cw...
AUTO_CAM = 1.5             # ...e la telecamera si muove (mediana del flusso, px a 256x144)


def track_mode(cfg, ov):
    """Modo scelto: override della clip > cfg['reframe_track'] > auto. -> auto|on|off|cinematic"""
    v = (ov or {}).get("track")
    if v is None or v == "":
        v = (cfg or {}).get("reframe_track", "auto")
    if v is True:
        v = "on"
    elif v is False:
        v = "off"
    v = str(v).lower()
    return v if v in MODES else "auto"


# ---------------------------------------------------------------- soggetto per fotogramma

def _read_segment(path, a, b, fps=FPS):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.3f}", "-i", str(path), "-t", f"{max(0.05, b - a):.3f}",
                          "-an", "-sn", "-vf", f"fps={fps},scale={SW}:{SH}:flags=area,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, **_NOWIN).stdout
    k = len(raw) // (SW * SH)
    return np.frombuffer(raw[:k * SW * SH], np.uint8).reshape(k, SH, SW)


def exclusion_mask(iw, ih, boxes=(), hud=True):
    """True = pixel utile. boxes: riquadri [x,y,w,h] in pixel della sorgente (webcam, grafiche) da togliere."""
    m = np.ones((SH, SW), bool)
    sx, sy = SW / iw, SH / ih
    for b in boxes or ():
        x, y, w, h = b
        pad = 0.04 * SW
        x0, y0 = int(max(0, x * sx - pad)), int(max(0, y * sy - pad))
        x1, y1 = int(min(SW, (x + w) * sx + pad)), int(min(SH, (y + h) * sy + pad))
        m[y0:y1, x0:x1] = False
    if hud:
        m[: int(SH * 0.08)] = False                              # bussola / nomi / scritte in alto
        m[int(SH * 0.94):] = False
        m[int(SH * 0.70):, : int(SW * 0.22)] = False             # minimappa in basso a sinistra
        m[: int(SH * 0.22), int(SW * 0.80):] = False             # soldi / info in alto a destra
        m[int(SH * 0.78):, int(SW * 0.82):] = False              # telefono / tachimetro in basso a destra
    return m


def _prior():
    xs = (np.arange(SW) + 0.5) / SW
    ys = (np.arange(SH) + 0.5) / SH
    px = np.exp(-0.5 * ((xs - 0.5) / 0.30) ** 2)
    py = np.exp(-0.5 * ((ys - 0.60) / 0.28) ** 2)
    return np.outer(py, px).astype(np.float32)


def subject_x(frames, mask, pool_s=1.0, fps=FPS):
    """Centro orizzontale del soggetto (0-1) per ogni fotogramma (NaN = incerto) e quanto si muove la telecamera (px).
    frames: [k, SH, SW] uint8 consecutivi a ~fps. Le colonne della salienza sono mediate su `pool_s` secondi prima del
    baricentro: un soggetto che resta li' vince sul rumore di un singolo fotogramma."""
    import cv2
    k = len(frames)
    xs = np.full(k, np.nan)
    cam = np.zeros(k)
    if k < 2:
        return xs, cam
    static = frames.astype(np.float32).std(axis=0) < 3.0 if k >= 6 else np.zeros((SH, SW), bool)   # grafiche ferme
    valid = mask & ~static
    if valid.mean() < 0.2:
        return xs, cam
    prior = _prior()
    prof = np.zeros((k, SW))
    ok = np.zeros(k, bool)
    gy_, gx_ = np.mgrid[2:SH:6, 2:SW:6]
    gv = valid[gy_, gx_]
    src = np.stack([gx_[gv], gy_[gv]], axis=1).astype(np.float32)
    yy, xx = np.mgrid[0:SH, 0:SW].astype(np.float32)
    for i in range(1, k):
        fl = cv2.calcOpticalFlowFarneback(frames[i - 1], frames[i], None, 0.5, 3, 13, 3, 5, 1.1, 0)
        mag = np.hypot(fl[..., 0], fl[..., 1])
        cam[i] = float(np.median(mag[valid]))
        # movimento della telecamera = modello affine robusto del flusso (rotazione, panoramica e anche l'espansione
        # quando si va avanti); il residuo e' cio' che la telecamera non spiega
        A = None
        if len(src) >= 12:
            A, _ = cv2.estimateAffine2D(src, src + fl[gy_[gv], gx_[gv]], method=cv2.RANSAC, ransacReprojThreshold=1.5)
        if A is None:
            med = np.median(fl[valid], axis=0)
            px, py = np.full_like(xx, med[0]), np.full_like(yy, med[1])
        else:
            px = A[0, 0] * xx + A[0, 1] * yy + A[0, 2] - xx
            py = A[1, 0] * xx + A[1, 1] * yy + A[1, 2] - yy
        res = np.hypot(fl[..., 0] - px, fl[..., 1] - py)
        s_move = np.clip(res - 1.0, 0, None)                       # si muove per conto suo
        # telecamera che insegue (guida, corsa): con bordi e quasi fermo mentre il resto scorre
        w_f = float(np.clip((cam[i] - 1.5) / 3.0, 0, 1))
        s = (1 - w_f) * s_move / (s_move[valid].mean() + 1e-3)
        if w_f > 0:
            gx = cv2.Sobel(frames[i], cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(frames[i], cv2.CV_32F, 0, 1, ksize=3)
            # fermo sullo schermo dove la telecamera farebbe scorrere tutto: il personaggio/l'auto inseguiti (il punto
            # verso cui si va e' fermo anche lui, ma la' il modello prevede gia' ~0 e il residuo e' basso)
            s_follow = (np.clip(np.hypot(gx, gy) / 60.0, 0, 1) * np.exp(-mag / (0.3 * cam[i] + 0.3))
                        * np.clip(res / (cam[i] + 1e-3), 0, 1))
            s = s + w_f * s_follow / (s_follow[valid].mean() + 1e-3)
        elif float(s_move[valid].mean()) < 0.05:
            continue                                               # scena ferma: niente da seguire
        s = s * prior
        s[~valid] = 0
        prof[i] = s.sum(axis=0)
        ok[i] = prof[i].sum() > 1e-6
    n = max(1, int(round(pool_s * fps)))
    cols = np.arange(SW) + 0.5
    for i in range(k):
        lo, hi = max(0, i - n // 2), min(k, i + n // 2 + 1)
        if ok[lo:hi].sum() < max(1, (hi - lo) // 2):
            continue
        col = prof[lo:hi][ok[lo:hi]]
        col = (col / col.sum(axis=1, keepdims=True)).mean(axis=0)
        col = np.convolve(col, np.ones(9) / 9, mode="same")
        if col.max() * SW < 1.5:                                   # piatto: nessun soggetto distinto
            continue
        p2 = col ** 2
        xs[i] = float((p2 * cols).sum() / p2.sum()) / SW
    return xs, cam


# ---------------------------------------------------------------- percorso liscio (funzioni pure, testate)

def _fill(x, default):
    x = np.array(x, float)
    if np.all(np.isnan(x)):
        return np.full(len(x), default)
    first = np.flatnonzero(~np.isnan(x))[0]
    x[:first] = default                 # prima del primo soggetto: centro (non il soggetto che arrivera' dopo)
    for i in range(1, len(x)):
        if np.isnan(x[i]):
            x[i] = x[i - 1]
    return x


def _drop_short(x, n):
    """Toglie (NaN) i tratti di soggetto trovato piu' corti di n campioni: un lampo isolato non sposta la finestra."""
    ok = ~np.isnan(x)
    i = 0
    while i < len(x):
        if ok[i]:
            j = i
            while j < len(x) and ok[j]:
                j += 1
            if j - i < n:
                x[i:j] = np.nan
            i = j
        else:
            i += 1
    return x


def _median(x, n):
    if n <= 1 or len(x) < 3:
        return x.copy()
    h = n // 2
    xp = np.pad(x, (h, h), mode="edge")
    return np.array([np.median(xp[i:i + 2 * h + 1]) for i in range(len(x))])


def _box(x, n):
    if n <= 1 or len(x) < 2:
        return x.copy()
    h = n // 2
    xp = np.pad(x, (h, h), mode="edge")
    return np.convolve(xp, np.ones(2 * h + 1) / (2 * h + 1), mode="valid")


def dead_zone(x, dz, start=None):
    """Finestra che si sposta solo quanto basta perche' il soggetto resti entro +-dz dal centro (isteresi)."""
    out = np.empty(len(x))
    c = x[0] if start is None else start
    for i, v in enumerate(x):
        if v > c + dz:
            c = v - dz
        elif v < c - dz:
            c = v + dz
        out[i] = c
    return out


def cinematic(x, jump, hold_n, start=None):
    """Ferma finche' il soggetto non resta oltre `jump` dal centro per `hold_n` campioni; poi si ricentra sulla mediana."""
    out = np.empty(len(x))
    c = float(np.median(x[: max(1, hold_n)])) if start is None else start
    run = 0
    for i, v in enumerate(x):
        run = run + 1 if abs(v - c) > jump else 0
        if run >= hold_n:
            c = float(np.median(x[i - hold_n + 1: i + 1]))
            run = 0
        out[i] = c
    return out


def rate_limit(x, vmax_step):
    """Limite di velocita' simmetrico (avanti e indietro, poi media): nessun passo oltre vmax_step, nessun ritardo."""
    def fwd(a):
        o = a.copy()
        for i in range(1, len(o)):
            o[i] = o[i - 1] + max(-vmax_step, min(vmax_step, a[i] - o[i - 1]))
        return o
    return 0.5 * (fwd(x) + fwd(x[::-1])[::-1])


def smooth_path(target, dt, cw, lo, hi, mode="on", start=None):
    """Centro della finestra (px) per ogni campione, dal centro del soggetto `target` (px, NaN = incerto).
    lo/hi: limiti del centro della finestra. dt: secondi tra i campioni. -> array, stessa lunghezza."""
    x = _drop_short(np.array(target, float), max(2, int(round(MIN_RUN_S / dt))))
    x = _fill(x, (lo + hi) / 2)
    x = np.clip(_median(x, int(round(MED_S / dt)) | 1), lo, hi)
    if start is None:                       # partenza: mediana dei primi 2 s, non il primo campione (spesso storto)
        start = float(np.median(x[: max(1, int(round(2.0 / dt)))]))
    if mode == "cinematic":
        c = cinematic(x, CINE_JUMP * cw, max(1, int(round(CINE_HOLD_S / dt))), start)
        c = rate_limit(c, 1.6 * VMAX * cw * dt)
    else:
        c = dead_zone(x, DEAD * cw, start)
        c = rate_limit(c, VMAX * cw * dt)
    c = _box(c, int(round(SMOOTH_S / dt)) | 1)
    c = flatten_small(np.clip(c, lo, hi), MIN_MOVE * cw)
    c = np.clip(c, lo, hi)
    if c.max() - c.min() < MIN_RANGE * cw:      # quasi fermo: meglio fermo del tutto
        c[:] = float(np.median(c))
    return c


def join_segments(paths, tol=1.0):
    """[(t0, durata, centri, dt)] per tratto del montaggio -> chiavi [(t, centro)] sul tempo del video finale.
    A ogni stacco lo scalino cade subito prima di t0: il primo fotogramma del tratto nuovo ha gia' la sua x."""
    pts = []
    for t0, dur, c, dt in paths:
        ts = t0 + (np.arange(len(c)) + 0.5) * dt
        seg = [(t0, c[0])] + [(t, x) for t, x in zip(ts, c) if t0 < t < t0 + dur] + [(t0 + dur, c[-1])]
        seg = simplify(seg, tol)
        if pts:
            xp = pts[-1][1]
            pts = [p for p in pts if p[0] < t0 - 0.012] + [(t0 - 0.012, xp)]
            seg[0] = (t0 - 0.002, seg[0][1])
        pts += seg
    return [(float(t), float(x)) for t, x in pts]


def flatten_small(c, thr, gap_n=3):
    """Toglie gli spostamenti netti piu' piccoli di thr (lenti scivolamenti di pochi pixel, che ingranditi ~2.7x si
    vedono a scatti): la finestra resta dov'e' e lo scarto si recupera nel primo spostamento vero."""
    c = np.asarray(c, float)
    mv = np.abs(np.diff(c)) > 1e-6
    eps_, i = [], 0
    while i < len(mv):                      # episodi di movimento (pause piu' corte di gap_n campioni incluse)
        if mv[i]:
            j = i
            while j < len(mv) and (mv[j] or (j + gap_n < len(mv) and mv[j:j + gap_n + 1].any())):
                j += 1
            eps_.append((i, j))             # c[i] -> c[j]
            i = j
        else:
            i += 1
    out, shift, prev = c.copy(), 0.0, 0
    for s0, e0 in eps_:
        out[prev:s0 + 1] = c[prev:s0 + 1] + shift
        here = c[s0] + shift
        if abs(c[e0] - here) < thr:
            out[s0:e0 + 1] = here
            shift = here - c[e0]
        else:
            r = np.linspace(0, 1, e0 - s0 + 1)
            out[s0:e0 + 1] = c[s0:e0 + 1] + shift * (1 - r)
            shift = 0.0
        prev = e0 + 1
    out[prev:] = c[prev:] + shift
    return out


def simplify(points, tol=1.0):
    """Ramer-Douglas-Peucker sui punti [(t, x)]: meno chiavi nell'espressione, scarto massimo `tol` pixel."""
    if len(points) <= 2:
        return list(points)
    p = np.array(points, float)
    a, b = p[0], p[-1]
    d = np.abs(np.interp(p[:, 0], [a[0], b[0]], [a[1], b[1]]) - p[:, 1])
    i = int(np.argmax(d))
    if d[i] <= tol:
        return [tuple(a), tuple(b)]
    return simplify(points[: i + 1], tol)[:-1] + simplify(points[i:], tol)


# ---------------------------------------------------------------- dal video al percorso

def track_path(raw, segs, iw, ih, cw, mode="auto", boxes=(), fps=FPS):
    """Percorso del bordo sinistro della finestra larga `cw` sul tempo del video montato.
    segs: tratti [a, b] del raw nell'ordine del montaggio. boxes: riquadri da escludere (webcam, grafiche).
    -> (punti [(t_out, x_left)] o None se il ritaglio resta fisso, statistiche)"""
    stats = {"mode": mode}
    if mode == "off" or cw >= iw:
        return None, stats
    mask = exclusion_mask(iw, ih, boxes)
    lo, hi = cw / 2, iw - cw / 2
    dt = 1.0 / fps
    per_seg, all_t = [], []
    t_out = 0.0
    for a, b in segs:
        fr = _read_segment(raw, a, b, fps)
        xs, cam = subject_x(fr, mask) if len(fr) else (np.zeros(0), np.zeros(0))
        per_seg.append((t_out, b - a, xs * iw, cam))
        good = xs[~np.isnan(xs)] * iw
        all_t.append(_median(good, int(round(2.0 * fps)) | 1) if len(good) else good)     # spaziare vero, non rumore
        t_out += b - a
    found = np.concatenate(all_t) if all_t else np.zeros(0)
    n_tot = sum(len(s[2]) for s in per_seg)
    stats["found"] = round(len(found) / max(1, n_tot), 2)
    spread = float(np.percentile(found, 90) - np.percentile(found, 10)) / cw if len(found) >= 5 else 0.0
    stats["spread"] = round(spread, 2)
    stats["cam_motion"] = round(float(np.median(np.concatenate([s[3] for s in per_seg]))) if n_tot else 0.0, 2)
    # auto: solo con la telecamera in movimento (guida, corsa, inseguimenti) e un soggetto che spazia davvero; scene
    # ferme (menu, dialoghi, creazione del personaggio) restano col ritaglio fisso anche se qualcosa si muove
    if mode == "auto" and (spread < AUTO_SPREAD or stats["found"] < 0.5 or stats["cam_motion"] < AUTO_CAM):
        stats["active"] = False
        return None, stats
    sub = "cinematic" if mode == "cinematic" else "on"
    paths = []
    for t0, dur, tx, _ in per_seg:
        c = smooth_path(tx, dt, cw, lo, hi, sub) if len(tx) else np.array([(lo + hi) / 2])
        paths.append((t0, dur, c, dt))
    pts = join_segments(paths)
    pts = [(float(t), float(min(iw - cw, max(0.0, x - cw / 2)))) for t, x in pts]
    xs_left = [x for _, x in pts]
    stats["active"] = max(xs_left) - min(xs_left) >= 2
    stats["keys"] = len(pts)
    stats["range_px"] = round(max(xs_left) - min(xs_left), 1)
    if not stats["active"]:
        return None, stats
    return pts, stats


def cam_limits(iw, cw, cams):
    """Limiti (min, max) del bordo sinistro della finestra larga `cw` perche' non mostri di nessuna webcam/avatar
    (riquadri [x, y, w, h] sopra al gioco) piu' di quanto ne mostra il ritaglio fisso al centro. None = nessun posto."""
    lo, hi = 0.0, float(iw - cw)
    x0 = (iw - cw) / 2
    for b in cams or ():
        try:
            c0, c1 = float(b[0]), float(b[0]) + float(b[2])
        except (TypeError, ValueError, IndexError):
            continue
        if c1 <= c0:
            continue
        o0 = max(0.0, min(x0 + cw, c1) - max(x0, c0))       # quanto ne vede il ritaglio fisso
        if o0 >= min(c1 - c0, cw) - 1e-6:
            continue                                           # gia' tutta dentro: spostarsi non ne mostra di piu'
        if (c0 + c1) / 2 < x0 + cw / 2:
            lo = max(lo, c1 - o0)                              # webcam a sinistra: la finestra non va oltre a sinistra
        else:
            hi = min(hi, c0 + o0 - cw)                         # webcam a destra
    return (lo, hi) if hi >= lo else None


def clamp_path(pts, iw, cw, cams):
    """Percorso [(t, x_sinistro)] tenuto dentro cam_limits: la finestra che segue il soggetto non scivola sulla webcam.
    -> punti, oppure None se cosi' il ritaglio resterebbe (quasi) fermo."""
    if not pts:
        return pts
    lim = cam_limits(iw, cw, cams)
    if lim is None:
        return None
    lo, hi = lim
    out = [(t, float(min(hi, max(lo, x)))) for t, x in pts]
    xs = [x for _, x in out]
    return out if max(xs) - min(xs) >= MIN_RANGE * cw else None      # quasi fermo: meglio fermo del tutto


def shift_path(pts, d, iw, cw):
    """Stesso percorso per una finestra di larghezza diversa (centro invariato: d = (cw_vecchia - cw) / 2)."""
    return [(t, float(min(iw - cw, max(0.0, x + d)))) for t, x in pts]


def crop_expr(pts, var="t"):
    """Espressione ffmpeg per crop x dai punti [(t, x)]: lineare a tratti su intervalli semiaperti [t0, t1) (sulle chiavi
    vale un solo tratto); gli scalini (due chiavi a 0.01 s) restano netti. Somma di tratti, niente if annidati."""
    pts = [(round(t, 3), round(x, 1)) for t, x in pts]
    pts = [p for i, p in enumerate(pts) if i == 0 or p[0] > pts[i - 1][0]]
    if len(pts) == 1:
        return f"{pts[0][1]}"
    terms = [f"lt({var},{pts[0][0]})*{pts[0][1]}"]
    for (t0, x0), (t1, x1) in zip(pts, pts[1:]):
        span = f"gte({var},{t0})*lt({var},{t1})"
        if x0 == x1:
            terms.append(f"{span}*{x0}")
        else:
            terms.append(f"{span}*({x0}+{(x1 - x0) / (t1 - t0):.4f}*({var}-{t0}))")
    terms.append(f"gte({var},{pts[-1][0]})*{pts[-1][1]}")
    return "+".join(terms)
