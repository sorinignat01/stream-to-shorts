"""Montaggio: trascrizione, piano di Claude, reframe 9:16, zoom, titolo e sottotitoli animati."""
import bisect
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("editor")
W, H = 1080, 1920
FPS = 30

# ---------------------------------------------------------------- zone sicure di YouTube Shorts + TikTok (1080x1920)
# Unico posto con questi numeri: li usano tutti i layout, il titolo e i sottotitoli. Valori prudenti (template verticali
# di TikTok e Google, il caso peggiore dei due): fuori da qui solo sfondo (gioco sfocato), mai cose da vedere o leggere.
SAFE_TOP = 288          # sopra: schede "Seguiti / Per te" (TikTok), ricerca e menu (Shorts)
SAFE_BOTTOM = 1248      # sotto: descrizione, nome del canale, iscriviti, musica, barra di avanzamento
SAFE_RIGHT = 888        # a destra: colonna dei pulsanti (mi piace, commenti, condividi), da y ~840 in giu'
COL_X0 = 32             # a sinistra non c'e' interfaccia sopra SAFE_BOTTOM: i riquadri possono arrivare quasi al bordo
COL_CX = (COL_X0 + SAFE_RIGHT) // 2     # 460: asse della colonna sicura (un po' a sinistra del centro del video)
COL_W = SAFE_RIGHT - COL_X0             # 856: larghezza massima di gioco e webcam
TEXT_W = 760            # larghezza massima di sottotitoli e scritte, centrati su COL_CX (80..840)
CAP_BAND = 130          # altezza della fascia dei sottotitoli (parola da 124 px col contorno)
SAFE_CAP_Y = SAFE_BOTTOM - CAP_BAND // 2 - 130     # 1053: PNG dei sottotitoli (parola a +130) che finisce sopra SAFE_BOTTOM
TITLE_Y = SAFE_TOP - 10                  # PNG del titolo (10 px vuoti sopra il riquadro bianco)
TITLE_SECS = 4.0        # titolo sopra al gioco (Diviso) senza voce del gancio: sparisce dopo qualche secondo

# Diviso: webcam/avatar intero in alto, sottotitoli in mezzo, gioco 16:9 intero sotto, sfondo = gioco sfocato.
# Webcam e gioco sono immagini, non testo: possono usare una zona un po' piu' ampia di quella delle scritte (sotto le
# schede in alto e fino a dove inizia davvero la descrizione in basso), restando fuori dalla colonna dei pulsanti.
MEDIA_TOP = 210         # sotto le schede "Seguiti / Per te": il volto non finisce sotto le scritte in alto
MEDIA_BOTTOM = 1400     # il gioco finisce sopra nome del canale e descrizione (testo da y ~1450 in giu')
MEDIA_W = 920           # gioco e webcam sull'asse COL_CX (0..920): sotto i pulsanti a destra solo ~20 px di bordo
STACK_GAME_W = {"story": 1080, "reaction": 1080}     # gioco a meta' schermo: largo quanto il video
STACK_GAME_H = {"story": 640, "reaction": 600}       # (16:9 appena stretto ai lati)
STACK_CAM_MAX = {"story": 400, "reaction": 440}      # altezza massima della webcam in alto: ~21% / ~23% del video
STACK_CAM_W = 1000      # larghezza massima della webcam in alto (sopra i pulsanti a destra, che iniziano a y ~840)
STACK_CAM_MIN = 200
CAM_UPSCALE_MAX = 4.0   # webcam/avatar piccoli: ingranditi al massimo 4x (oltre si vede sgranato)
# Le due inquadrature automatiche (scelte dal piano, framing):
#   wide  -> Sfocato: gioco scalato largo quanto il video al centro, scena sfocata sopra e sotto, streamer sopra al gioco
#   close -> Sagoma: gioco a tutto schermo, streamer scontornato appoggiato in basso
BLUR_GAME = (1080, 860)                              # Sfocato: ~70% della larghezza della scena 16:9
BLUR_Y = 360            # sotto al titolo; i sottotitoli sulla parte bassa del gioco (SAFE_CAP_Y)
BLUR_CAM_H = 300        # Sfocato: webcam fuori dalla finestra del gioco -> riquadro in basso a sinistra sul gioco
CUT_MAX = (560, 420)    # Sagoma: streamer scontornato al massimo 560x420, a sinistra a meta' altezza sopra al gioco
CUT_X = 24              # Sagoma: distanza dal bordo sinistro
SPLIT_CAM_H = {"story": 620, "reaction": 700}     # Diviso: webcam a tutta larghezza in alto, alta ~1/3 del video
CARD_BORDER = 4         # bordino chiaro attorno a webcam e gioco sopra lo sfondo sfocato


def _even(v):
    return int(v) // 2 * 2


def stack_geometry(cam_w, cam_h, style="story", top=MEDIA_TOP):
    """Gioco a meta' schermo: webcam in alto (alta fino a STACK_CAM_MAX), fascia dei sottotitoli, gioco largo quanto il
    video subito sotto. Se non ci sta (titolo in alto che spinge giu'), si rimpicciolisce prima la webcam (fino a
    STACK_CAM_MIN), poi il gioco."""
    style = style if style in STACK_GAME_W else "story"
    top = max(top, MEDIA_TOP)
    gw0, gh0 = STACK_GAME_W[style], STACK_GAME_H[style]
    gw, gh = gw0, gh0
    room = MEDIA_BOTTOM - gh - CAP_BAND - top
    if room < STACK_CAM_MIN:
        gh = max(240, _even(MEDIA_BOTTOM - CAP_BAND - top - STACK_CAM_MIN))
        gw = min(gw0, _even(gh * gw0 / gh0))
        room = MEDIA_BOTTOM - gh - CAP_BAND - top
    max_h = max(2, min(STACK_CAM_MAX[style], room))
    s = min(STACK_CAM_W / max(1, cam_w), max_h / max(1, cam_h), CAM_UPSCALE_MAX)
    w, h = max(2, _even(cam_w * s)), max(2, _even(cam_h * s))
    cy = _even(top + max(0, (max_h - h) // 2))   # webcam piu' bassa del massimo: centrata nel suo spazio
    gy = _even(top + max_h + CAP_BAND)
    cap_mid = (cy + h + gy) // 2
    return {"cam": (_even(W / 2 - w / 2), cy, w, h), "game": (_even(W / 2 - gw / 2), gy, gw, gh),
            "cap_y": min(SAFE_CAP_Y, cap_mid - 130)}

def split_geometry(style="story", top=0):
    """Diviso: webcam a tutta larghezza in alto (alta SPLIT_CAM_H, ritagliata per riempire), gioco a tutta larghezza
    sotto fino in fondo, titolo a cavallo del confine, sottotitoli sul gioco."""
    style = style if style in SPLIT_CAM_H else "story"
    top = _even(max(0, top))
    ch = SPLIT_CAM_H[style]
    gy = top + ch
    return {"cam": (0, top, W, ch), "game": (0, gy, W, H - gy), "cap_y": SAFE_CAP_Y}


def cutout_geometry(cam_w, cam_h):
    """Gioco a tutto schermo: streamer scontornato grande al massimo CUT_MAX, a sinistra a meta' altezza (fuori dalla
    colonna dei pulsanti a destra), sottotitoli sotto di lui. -> (x, y, w, h, cap_y)."""
    s = min(CUT_MAX[0] / max(1, cam_w), CUT_MAX[1] / max(1, cam_h), CAM_UPSCALE_MAX)
    w, h = max(2, _even(cam_w * s)), max(2, _even(cam_h * s))
    y = _even((H - h) / 2)
    return CUT_X, y, w, h, SAFE_CAP_Y


def clean_scene(sc):
    """Scena Libera (overrides["scene"], editor stile OBS): {"game": [x, y, w, h], "cam": [x, y, w, h] o null,
    "front": "cam"|"game", "cut": true = webcam scontornata} in pixel del video finale 1080x1920. Riquadri anche in parte fuori dal video; misure pari.
    -> scena pulita o None se non valida."""
    if not isinstance(sc, dict):
        return None

    def box(b):
        try:
            x, y, w, h = (float(v) for v in b)
        except (TypeError, ValueError):
            return None
        if not (40 <= w <= 3 * W and 40 <= h <= 3 * H and -w < x < W and -h < y < H):
            return None                    # troppo piccolo o tutto fuori dal video
        # posizione pari e bordo destro/basso tenuto (arrotondati a parte lasciavano strisce di 2 px sul bordo)
        x0, y0 = _even(round(x)), _even(round(y))
        x1, y1 = round(x + w), round(y + h)
        w_, h_ = (x1 - x0) + (x1 - x0) % 2, (y1 - y0) + (y1 - y0) % 2
        if x0 + w_ <= 0 or y0 + h_ <= 0 or w_ < 40 or h_ < 40:
            return None
        return [x0, y0, w_, h_]
    game = box(sc.get("game"))
    if not game:
        return None
    cam = box(sc.get("cam")) if sc.get("cam") is not None else None
    return {"game": game, "cam": cam, "front": "game" if sc.get("front") == "game" else "cam",
            "cut": bool(sc.get("cut")) and cam is not None}


def cover_crop(x, y, w, h, aspect, up=0.5):
    """Riquadro (x, y, w, h) della sorgente -> il pezzo col rapporto `aspect` che lo riempie (si taglia quel che
    avanza; in verticale `up` sceglie dove: 0.5 al centro, meno = piu' in alto)."""
    if w / max(1, h) > aspect:
        nw = min(w, max(2, _even(h * aspect)))
        return x + (w - nw) // 2, y, nw, h
    nh = min(h, max(2, _even(w / aspect)))
    return x, y + int((h - nh) * up), w, nh


def blur_geometry():
    """Sfocato: gioco largo quanto il video al centro, sottotitoli subito sotto. -> (x, y, w, h, cap_y)."""
    gw, gh = BLUR_GAME
    return 0, BLUR_Y, gw, gh, SAFE_CAP_Y


def blur_cam_box(cam, iw, ih, gt, gh_, fg_w, fg_h):
    """Sfocato: la webcam si vede gia' dentro la finestra del gioco? -> None; altrimenti il riquadro (x, y, w, h) dove
    rimetterla, in basso a sinistra sul gioco."""
    if not cam:
        return None
    cx, cy, cw, ch = cam
    view = min(iw, gh_ * fg_w / fg_h)
    x0 = (iw - view) / 2
    if cx >= x0 - 2 and cx + cw <= x0 + view + 2 and cy >= gt - 2 and cy + ch <= gt + gh_ + 2:
        return None
    s = min(BLUR_CAM_H / max(1, ch), 420 / max(1, cw), CAM_UPSCALE_MAX)
    w, h = max(2, _even(cw * s)), max(2, _even(ch * s))
    x = 0 if cx + cw / 2 < iw / 2 else fg_w - w - 2 * CARD_BORDER     # dal lato dove stava (copre il pezzo tagliato)
    return x, BLUR_Y + fg_h - h - 2 * CARD_BORDER, w, h

# ---------------------------------------------------------------- posizione delle scritte (zone da lasciare libere)
# Regola unica per tutti i layout (render): ogni layout dice dove vorrebbe titolo e sottotitoli (le posizioni di
# sempre) e quali riquadri del video finale non vanno coperti: 'hard' = volto, streamer scontornato, sottotitoli
# impressi nel gioco (mai coperti se c'e' un altro posto), 'soft' = il resto della fonte della webcam (meglio non
# coprirlo). place_texts sceglie titolo e sottotitoli insieme, free_y le scritte piccole. Ordine dei criteri: meno
# pixel 'hard' coperti, poi meno pixel 'soft', poi il minimo spostamento dalle posizioni preferite. Le posizioni scelte
# finiscono nel risultato di render (top_y, cap_y, keep_clear): l'app (editor della scena Libera) puo' rifare la stessa
# regola con queste costanti. SPECCHIO: se cambia qualcosa qui, va cambiato anche nell'app.
# Righe con inchiostro dentro i PNG (misurate con getbbox, ombra compresa): cio' che deve restare fuori dai volti.
TITLE_INK = (10, 10)        # make_title_png / make_header_png: 10 px vuoti sopra e sotto -> top_y+10 .. top_y+top_h-10
CAP_INK = (55, 230)         # _draw_word (PNG alto 260): parola 73..201; col pop (1.25) e le lettere che scendono 53..244
CAP_WORD_INK = (68, 205)    # la parola ferma (senza i 2 fotogrammi del pop): cio' che le scritte piccole lasciano libero
NAME_INK = 14               # nome del personaggio (make_name_png a cap_y-5, righe 19..73): da cap_y+14
LABEL_INK = (20, 100)       # make_label_png (PNG alto 110), stile story
POP_LABEL_INK = (80, 200)   # _draw_pop(size=84): etichette dello stile reaction (PNG alto 260)
FREEZE_INK = (75, 205)      # _draw_pop(size=110): scritta del fermo immagine
EMOJI_INK = (10, 160)       # make_emoji_png(px=150): righe 10..160, colonne CAP_CX +-75
EMOJI_HALF_W = 80
LIST_X = (20, 640)          # lista della classifica (make_list_png, a x=20, larga 620)
KEEP_PAD = 14               # aria attorno a volti e streamer
TEXT_GAP = 16               # aria tra il titolo e i sottotitoli (che stanno sempre sotto al titolo)
FACE_BOX = (0.8, 0.9, 1.1)  # volto (centro cx, cy, misura fs) -> riquadro cx+-0.8fs, cy-0.9fs .. cy+1.1fs (capelli, mento)
HEAD_FALLBACK = (0.18, 0.06, 0.64, 0.66)    # senza volto trovato: x, y, w, h (frazioni) della webcam disegnata


def _text_x():
    """Colonne delle scritte centrate (sottotitoli, etichette, contesto): 80..840."""
    return CAP_CX - CAP_MAXW // 2, CAP_CX + CAP_MAXW // 2


def keep_box(x, y, w, h, kind="hard", pad=KEEP_PAD):
    """Riquadro da lasciare libero dalle scritte, in pixel del video finale -> (x0, y0, x1, y1, kind), tagliato sul
    video; None se resta fuori. kind 'hard' = volto / streamer scontornato (mai coperto se c'e' un altro posto),
    'soft' = resto della webcam (meglio non coprirlo)."""
    x0, y0 = max(0, int(x) - pad), max(0, int(y) - pad)
    x1, y1 = min(W, int(x + w) + pad), min(H, int(y + h) + pad)
    return (x0, y0, x1, y1, kind) if x1 > x0 and y1 > y0 else None


def unpad(keep, pad=KEEP_PAD):
    """Zone keep_box senza l'aria attorno (l'emoji puo' arrivare a filo dello streamer)."""
    return [(r[0] + (pad if r[0] > 0 else 0), r[1] + (pad if r[1] > 0 else 0), r[2] - (pad if r[2] < W else 0),
             r[3] - (pad if r[3] < H else 0), r[4]) for r in keep if r]


def _area(r, x0, y0, x1, y1):
    w = min(r[2], x1) - max(r[0], x0)
    h = min(r[3], y1) - max(r[1], y0)
    return w * h if w > 0 and h > 0 else 0


def _cost(keep, x, y0, y1, soft=True, avoid=()):
    """(px coperti di zone 'hard' e di altre scritte `avoid`, px coperti di zone 'soft') della riga x, y0..y1."""
    hard = sum(_area(r, x[0], y0, x[1], y1) for r in keep if r and r[4] == "hard")
    hard += sum(_area(r, x[0], y0, x[1], y1) for r in avoid if r)
    sft = sum(_area(r, x[0], y0, x[1], y1) for r in keep if r and r[4] == "soft") if soft else 0
    return hard, sft


def free_y(keep, pref, ink, lo, hi, x=None, avoid=(), soft=True, step=2):
    """Riga y di un PNG di testo con inchiostro sulle righe y+ink[0]..y+ink[1] e sulle colonne x: la piu' vicina a
    `pref` dentro [lo, hi] che non tocca zone 'hard' ne' le scritte in `avoid` (x0, y0, x1, y1), poi meno zone 'soft'
    possibile. Se non c'e' un posto pulito, quello che copre meno. Senza niente da evitare: `pref` com'e'."""
    x = x or _text_x()
    pref, lo, hi = int(pref), int(lo), int(hi)
    if not any(keep) and not any(avoid):
        return pref
    if lo > hi:
        return pref
    pref_c = min(max(pref, lo), hi)
    best, best_k = pref_c, None
    for y in sorted({*range(lo + lo % 2, hi + 1, step), pref_c}, key=lambda v: (abs(v - pref), v < pref)):
        h, s = _cost(keep, x, y + ink[0], y + ink[1], soft, avoid)
        k = (h, s, abs(y - pref))
        if best_k is None or k < best_k:
            best, best_k = y, k
            if h == 0 and s == 0:
                break                 # ordinati per distanza: il primo pulito e' il migliore
    if best_k and best_k[:2] == _cost(keep, x, pref + ink[0], pref + ink[1], soft, avoid):
        return pref                   # spostarla non toglie niente: resta dove la voleva il layout
    return best


def place_texts(keep, top_h, top_pref=None, cap_pref=None, title_x=None, title_soft=True, cap_ink=CAP_INK,
                top_range=None, cap_range=None, step=2):
    """Titolo (top.png, alto top_h) e sottotitoli (PNG a cap_y) insieme, fuori dalle zone `keep` (keep_box) e dentro
    le zone sicure di TikTok/Shorts: si preferiscono le posizioni predefinite e ci si sposta solo quanto serve.
    Ordine: prima nessuna zona 'hard' coperta (volto, streamer), poi meno 'soft' (resto della webcam), poi il minimo
    spostamento dalle preferite. I sottotitoli restano sempre sotto al titolo (con TEXT_GAP di aria).
    title_soft=False: l'intestazione delle classifiche evita solo i volti. top_range=(y, y): titolo fermo.
    -> {"top_y", "cap_y", "moved": True se almeno uno non e' dove lo voleva il layout}"""
    top_pref = TITLE_Y if top_pref is None else int(top_pref)
    cap_pref = SAFE_CAP_Y if cap_pref is None else int(cap_pref)
    keep = [r for r in keep if r]
    if not keep:
        return {"top_y": top_pref, "cap_y": cap_pref, "moved": False}
    title_x = title_x or (COL_X0, SAFE_RIGHT)
    cap_x = _text_x()
    has_title = top_h > 4
    t_lo, t_hi = top_range or (TITLE_Y, SAFE_BOTTOM - top_h)
    c_lo, c_hi = cap_range or (SAFE_TOP - cap_ink[0], SAFE_CAP_Y)
    if has_title:
        t_lo, t_hi = min(t_lo, top_pref), max(t_hi, top_pref)
    else:
        t_lo = t_hi = top_pref
    c_hi = max(c_hi, min(cap_pref, SAFE_CAP_Y))

    def cap_at(y):
        h, s = _cost(keep, cap_x, y + cap_ink[0], y + cap_ink[1])
        return h, s, abs(y - cap_pref)
    cys = sorted({*range(c_lo + c_lo % 2, c_hi + 1, step), min(max(cap_pref, c_lo), c_hi)})
    ccost = [cap_at(y) for y in cys]
    suf = [None] * len(cys)              # migliore sottotitolo con y >= cys[i]: minimo dei suffissi
    for i in range(len(cys) - 1, -1, -1):
        cand = (ccost[i], cys[i])
        suf[i] = cand if i == len(cys) - 1 or cand[0] < suf[i + 1][0] else suf[i + 1]
    best = None
    for ty in sorted({*range(t_lo + t_lo % 2, t_hi + 1, step), top_pref}):
        if has_title:
            th, ts = _cost(keep, title_x, ty + TITLE_INK[0], ty + top_h - TITLE_INK[1], title_soft)
            need = ty + top_h - TITLE_INK[1] + TEXT_GAP - cap_ink[0]   # prima riga possibile per i sottotitoli
        else:
            th = ts = 0
            need = c_lo
        i = bisect.bisect_left(cys, need)
        if i >= len(cys):
            continue
        (ch, cs, cd), cy = suf[i]
        k = (th + ch, ts + cs, abs(ty - top_pref) + cd)
        if best is None or k < best[0]:
            best = (k, ty, cy)
    if best is None:                  # titolo troppo alto per starci col resto: come prima
        return {"top_y": top_pref, "cap_y": max(min(cap_pref, c_hi), top_pref + top_h + 10), "moved": False}
    _, ty, cy = best
    return {"top_y": ty, "cap_y": cy, "moved": ty != top_pref or cy != cap_pref}


def cam_view(cam, kb, cut=False):
    """Come cam_fill (o lo scontorno, cut=True) disegna la webcam `cam` (x, y, w, h sulla sorgente) nel riquadro kb
    del video -> (sx, sy, s, ox, oy, dw, dh): punto sorgente p -> (p - (sx, sy)) * s + (ox, oy); dw x dh = disegnato."""
    cx, cy, cw, ch = cam
    kx, ky, kw, kh = kb
    if not cut:            # la webcam riempie sempre il riquadro, da bordo a bordo (niente gioco sfocato ai lati)
        cc = cover_crop(cx, cy, cw, ch, kw / kh, up=0.35)
        return cc[0], cc[1], kw / cc[2], kx, ky, kw, kh
    s = min(kw / cw, kh / ch)
    fw, fh = max(2, _even(cw * s)), max(2, _even(ch * s))
    return cx, cy, s, kx + (kw - fw) // 2, ky + kh - fh, fw, fh          # scontornata: appoggiata in basso


def face_keep(face, cam, view):
    """Volto stabile (cx, cy, fs, ... da _stable_face, sulla sorgente) -> riquadro 'hard' nel video (capelli e mento
    compresi, tagliato sulla webcam disegnata). Senza volto (o volto fuori dalla webcam): la parte centrale alta della
    webcam disegnata, dove di solito c'e' la testa (HEAD_FALLBACK)."""
    sx, sy, s, ox, oy, dw, dh = view
    if face and cam:
        fx, fy, fs = face[0], face[1], face[2]
        cx, cy, cw, ch = cam
        if cx <= fx <= cx + cw and cy <= fy <= cy + ch:
            a, b, c = FACE_BOX
            x0, y0 = (fx - a * fs - sx) * s + ox, (fy - b * fs - sy) * s + oy
            x1, y1 = (fx + a * fs - sx) * s + ox, (fy + c * fs - sy) * s + oy
            x0, y0, x1, y1 = max(x0, ox), max(y0, oy), min(x1, ox + dw), min(y1, oy + dh)
            if x1 > x0 and y1 > y0:
                return keep_box(x0, y0, x1 - x0, y1 - y0, "hard")
    fx_, fy_, fw_, fh_ = HEAD_FALLBACK
    return keep_box(ox + fx_ * dw, oy + fy_ * dh, fw_ * dw, fh_ * dh, "hard")


def scene_keep(scene, cam, cut=False, face=None):
    """Scena Libera -> zone da lasciare libere dalle scritte: scontornata (cut) = lo streamer disegnato ('hard',
    senza il 20% basso che sfuma), altrimenti tutta la fonte della webcam ('soft') + il volto ('hard'). Con il gioco
    davanti (front 'game') non conta cio' che il gioco copre del tutto."""
    kb = scene.get("cam") if scene else None
    if not kb or not cam:
        return []
    kx, ky, kw, kh = kb
    if cut:
        v = cam_view(cam, kb, cut=True)
        out = [keep_box(v[3], v[4], v[5], int(v[6] * 0.8), "hard")]
    else:
        v = cam_view(cam, kb)
        out = [keep_box(kx, ky, kw, kh, "soft"), face_keep(face, cam, v)]
    out = [r for r in out if r]
    if scene.get("front") == "game":
        gx, gy, gw, gh = scene["game"]
        m = KEEP_PAD
        out = [r for r in out if not (r[0] >= gx - m and r[1] >= gy - m and r[2] <= gx + gw + m and r[3] <= gy + gh + m)]
    return out

# ---------------------------------------------------------------- utilita'

def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} failed: {r.stderr[-1500:]}")
    return r


def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height,avg_frame_rate,color_space,color_range",
             "-of", "json", str(path)])
    d = json.loads(r.stdout)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), {})
    return {"duration": float(d["format"].get("duration", 0)), "w": v.get("width", 1920), "h": v.get("height", 1080),
            "audio": any(s["codec_type"] == "audio" for s in d["streams"]), "fps": _rate(v.get("avg_frame_rate")),
            "colorspace": v.get("color_space") or "unknown", "color_range": v.get("color_range") or "unknown"}


# BT.709 limitato: le sorgenti HD senza etichette di colore si leggono cosi' (altrimenti ffmpeg le tratta da BT.601
# e i colori pieni delle scritte virano) e ogni file finale le dichiara tutte e quattro
BT709_TAGS = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]


def _input_color(info):
    return BT709_TAGS if info.get("colorspace", "unknown") == "unknown" and info.get("h", 0) >= 720 else []


def _rate(r):
    try:
        a, b = str(r).split("/") if "/" in str(r) else (r, 1)
        return float(a) / float(b) if float(b) else 0.0
    except (TypeError, ValueError):
        return 0.0


def out_fps(info):
    """60 fps se la sorgente e' a 50-60 fps, altrimenti 30."""
    return 60 if info.get("fps", 0) >= 49 else FPS


SHARPEN = ",unsharp=5:5:0.6:5:5:0.0"


def _sharp(factor):
    """Leggera nitidezza solo dopo un ingrandimento vero (> 1.3x), prima delle scritte."""
    return SHARPEN if factor > 1.3 else ""


def find_bin(name):
    p = shutil.which(name)
    if p:
        return p
    for d in ("/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.local/bin"), os.path.expanduser("~/.claude/local")):
        if os.path.exists(os.path.join(d, name)):
            return os.path.join(d, name)
    return name


def fmt(t):
    t = max(0, int(t))
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"

# ---------------------------------------------------------------- taglio grezzo

def av_offset(path):
    """Secondi di cui il video parte dopo l'audio nel file (negativo: l'audio parte dopo). 0 se manca una traccia."""
    try:
        r = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time", "-of", "json", str(path)])
        st = {}
        for x in json.loads(r.stdout)["streams"]:
            if x.get("codec_type") in ("video", "audio") and x["codec_type"] not in st:
                st[x["codec_type"]] = float(x.get("start_time") or 0)
        return st["video"] - st["audio"] if len(st) == 2 else 0.0
    except Exception:
        return 0.0


def align_av(path, tol=0.02):
    """Audio e video del file con la stessa partenza. Nei sorgenti tagliati con la ricerca direttamente sul punto
    (.ts della live) il video arrivava con l'etichetta di tempo spostata di ~1 s rispetto al suo contenuto (verificato
    contro la registrazione: immagine e audio giusti, solo l'etichetta sbagliata). Il montaggio taglia sulle etichette,
    quindi prendeva video e audio da istanti diversi: fuori sincrono. Qui ogni traccia riparte da zero e il file si
    sostituisce. -> secondi di sfasamento tolti"""
    d = av_offset(path)
    if abs(d) <= tol:
        return 0.0
    p = Path(path)
    tmp = p.with_name(p.stem + ".align.mp4")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(p), "-filter_complex",
         "[0:v]setpts=PTS-STARTPTS[v];[0:a]asetpts=PTS-STARTPTS[a]", "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "10", "-c:a", "aac", "-b:a", "256k", str(tmp)])
    os.replace(tmp, p)
    log.info("%s: audio and video realigned (%.2f s)", p.name, d)
    return d


def cut_raw(sources, t_start, t_end, out):
    """Estrae [t_start, t_end] (secondi della registrazione) da uno o piu' blocchi consecutivi."""
    parts = [s for s in sources if s[2] > t_start and s[1] < t_end]
    if not parts:
        raise RuntimeError("no block covers the requested moment")
    t_start = max(t_start, parts[0][1])
    t_end = min(t_end, parts[-1][2])
    off, dur = t_start - parts[0][1], t_end - t_start
    # intermedio quasi senza perdite e veloce: il file finale viene ricodificato comunque
    enc = ["-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "10",
           "-c:a", "aac", "-b:a", "256k", str(out)]
    if len(parts) == 1:
        # ricerca sull'ingresso 10 s prima (sui .ts della live cade su un fotogramma chiave ben prima del punto), poi
        # taglio esatto in uscita: audio e video partono insieme (cercando proprio sul punto il video partiva ~1 s
        # dopo l'audio e il video montato andava fuori sincrono)
        pre = min(off, 10.0)
        run(["ffmpeg", "-y", "-v", "error", "-ss", f"{off - pre:.3f}", "-i", str(parts[0][0]), "-ss", f"{pre:.3f}",
             "-t", f"{dur:.3f}", *enc])
        align_av(out)
        return t_start, t_end
    pre = max(0.0, off - 10.0)         # inpoint salta quasi tutto, l'ultimo tratto (<= 10 s) lo fa -ss in uscita
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        for i, p in enumerate(parts):
            f.write(f"file '{Path(p[0]).resolve().as_posix()}'\n")
            if i == 0 and pre > 0:
                f.write(f"inpoint {pre:.3f}\n")
        lst = f.name
    try:
        run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst,
             "-ss", f"{off - pre:.3f}", "-t", f"{dur:.3f}", *enc])
    finally:
        os.unlink(lst)
    align_av(out)
    return t_start, t_end

# ---------------------------------------------------------------- trascrizione

_whisper_model = None


def transcribe(path, cfg):
    """Ritorna {"segments": [{s,e,text}], "words": [{w,s,e}]}. Usa whisper.cpp se c'e' un modello ggml, altrimenti openai-whisper."""
    ggml = cfg.get("whisper_cpp_model", "")
    if ggml and os.path.exists(os.path.expanduser(ggml)):
        try:
            return _transcribe_cpp(path, os.path.expanduser(ggml), cfg)
        except Exception as e:
            log.warning("whisper.cpp failed (%s), using openai-whisper", e)
    global _whisper_model
    import whisper
    if _whisper_model is None:
        _whisper_model = whisper.load_model(cfg.get("whisper_model", "small"))
    lang = cfg.get("transcribe_language") or None
    r = _whisper_model.transcribe(str(path), word_timestamps=True, condition_on_previous_text=False,
                                  language=lang, fp16=False)
    segs, words = [], []
    for s in r["segments"]:
        segs.append({"s": s["start"], "e": s["end"], "text": s["text"].strip()})
        for w in s.get("words", []):
            words.append({"w": w["word"].strip(), "s": w["start"], "e": w["end"]})
    return {"segments": segs, "words": [w for w in words if w["w"]], "language": r.get("language")}


def _transcribe_cpp(path, model, cfg):
    tmp = Path(tempfile.mkdtemp())
    wav = tmp / "a.wav"
    run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
    lang = cfg.get("transcribe_language") or "auto"
    run([find_bin("whisper-cli"), "-m", model, "-f", str(wav), "-l", lang, "-ml", "1", "-sow", "-oj", "-of", str(tmp / "out"), "-np",
         "-t", str(os.cpu_count() or 4)])
    data = json.loads((tmp / "out.json").read_text(encoding="utf-8", errors="replace"))
    words = []
    for t in data.get("transcription", []):
        raw_txt = t["text"]
        txt = raw_txt.strip()
        if not txt:
            continue
        s_, e_ = t["offsets"]["from"] / 1000, t["offsets"]["to"] / 1000
        # con -ml 1 ogni pezzo e' un token: una parola nuova comincia con lo spazio, il resto e' un pezzo della prima
        if words and not raw_txt[:1].isspace() and s_ - words[-1]["e"] < 0.3:
            words[-1]["w"] += txt
            words[-1]["e"] = max(words[-1]["e"], e_)
            continue
        words.append({"w": txt, "s": s_, "e": e_})
    shutil.rmtree(tmp, ignore_errors=True)
    # ricostruisce le frasi: pausa > 0.8 s o punteggiatura finale
    segs, cur = [], []
    for w in words:
        if cur and (w["s"] - cur[-1]["e"] > 0.8 or re.search(r"[.!?]$", cur[-1]["w"])):
            segs.append({"s": cur[0]["s"], "e": cur[-1]["e"], "text": " ".join(x["w"] for x in cur)})
            cur = []
        cur.append(w)
    if cur:
        segs.append({"s": cur[0]["s"], "e": cur[-1]["e"], "text": " ".join(x["w"] for x in cur)})
    return {"segments": segs, "words": words, "language": data.get("result", {}).get("language")}

# ---------------------------------------------------------------- Claude

CLAUDE_SYSTEM = ("You are one step of an automated video-clipping pipeline. Follow the user instructions and return the result "
                 "only through the StructuredOutput tool, matching the JSON schema.")
# modello e ragionamento per passo (cfg '<step>_claude_model' / '<step>_effort' vincono)
STEP_DEFAULTS = {"scout": "opus", "cam": "sonnet", "rank": "sonnet", "verify": "opus", "plan": "opus", "director": "opus"}
EFFORT_DEFAULTS = {"scout": "low", "cam": "low", "verify": "medium", "rank": "medium", "plan": "medium", "director": "high"}
BUDGET_DEFAULTS = {"director": 1.0}
on_event = None          # il chiamante puo' impostarlo (es. engine.emit) per ricevere 'claude_usage'

# ---------------------------------------------------------------- gioco (cfg 'game': gta6 | gta5_rp | auto)

KNOWLEDGE_DIR = Path(__file__).resolve().parent / "knowledge"
KNOWLEDGE_STEPS = ("scout", "verify", "director", "plan", "rank")     # non 'cam': li' conta solo l'immagine
GAME_NAMES = {"gta6": "GTA 6", "gta5_rp": "GTA RP"}
GAME_HASHTAGS = {"gta6": "#gta6 #gtavi #gta", "gta5_rp": "#gtarp #gta5 #gta"}
_knowledge_cache = {}


def game_key(cfg):
    """'gta6' o 'gta5_rp'. 'auto' (o valore sconosciuto): gta5_rp se game_label parla di RP / GTA V, altrimenti gta6.
    Oggi (GTA VI solo su console, niente FiveM) gli stream RP sono GTA V."""
    g = str((cfg or {}).get("game") or "auto").strip().lower()
    if g in GAME_NAMES:
        return g
    lab = str((cfg or {}).get("game_label") or "GTA RP").lower().replace(" ", "")
    is5 = "gta5" in lab or ("gtav" in lab and "gtavi" not in lab)
    return "gta5_rp" if ("rp" in lab or is5) else "gta6"


def _label_is_gta6(lab):
    lab = lab.lower().replace(" ", "")
    return "gta6" in lab or "gtavi" in lab


def game_name(cfg):
    """Nome del gioco per i prompt: l'etichetta dell'utente se e' coerente con 'game', se no quello di 'game'
    (con game='gta6' e l'etichetta predefinita 'GTA RP' i prompt dicono 'GTA 6')."""
    k, lab = game_key(cfg), str((cfg or {}).get("game_label") or "").strip()
    if lab and _label_is_gta6(lab) == (k == "gta6") and (k == "gta5_rp" or "rp" not in lab.lower().split()):
        return lab
    return GAME_NAMES[k]


def game_hashtags(cfg):
    return GAME_HASHTAGS[game_key(cfg)]


def game_knowledge(cfg):
    """Scheda del gioco (engine/knowledge/<game>.md), letta una volta e tenuta in memoria. '' se manca."""
    k = game_key(cfg)
    if k not in _knowledge_cache:
        try:
            _knowledge_cache[k] = (KNOWLEDGE_DIR / f"{k}.md").read_text(encoding="utf-8").strip()
        except OSError as e:
            log.warning("game card %s not readable: %s", k, e)
            _knowledge_cache[k] = ""
    return _knowledge_cache[k]


TASTE_STEPS = ("plan", "director")    # gusto di montaggio (gusto-video + video-use) solo dove si decide il montaggio
_taste_cache = []


def editing_taste():
    """Gusto di montaggio (engine/knowledge/editing_taste.md), letto una volta: testo fisso, identico in ogni chiamata
    (cache del prompt). '' se manca."""
    if not _taste_cache:
        try:
            _taste_cache.append((KNOWLEDGE_DIR / "editing_taste.md").read_text(encoding="utf-8").strip())
        except OSError as e:
            log.warning("editing taste not readable: %s", e)
            _taste_cache.append("")
    return _taste_cache[0]


class _NoClaudeResult(RuntimeError):
    """La CLI non ha restituito nessun risultato leggibile (formato/opzioni), non un errore del modello."""


def _img_block(p):
    import base64
    ext = Path(p).suffix.lower()
    mt = {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(ext, "image/jpeg")
    return {"type": "image", "source": {"type": "base64", "media_type": mt,
                                        "data": base64.b64encode(Path(p).read_bytes()).decode("ascii")}}


def _claude_usage(d, step, model, secs):
    u = d.get("usage") or {}
    vals = dict(step=step or "-", model=model, input=int(u.get("input_tokens") or 0),
                cache_write=int(u.get("cache_creation_input_tokens") or 0), cache_read=int(u.get("cache_read_input_tokens") or 0),
                output=int(u.get("output_tokens") or 0), cost=float(d.get("total_cost_usd") or 0), turns=d.get("num_turns"),
                secs=round((d.get("duration_ms") or secs * 1000) / 1000, 1))
    log.info("claude %s %s in=%d cw=%d cr=%d out=%d $%.4f turns=%s %.1fs", vals["step"], model, vals["input"],
             vals["cache_write"], vals["cache_read"], vals["output"], vals["cost"], vals["turns"], vals["secs"])
    path = os.environ.get("CLAUDE_USAGE_LOG")
    if path:            # ogni chiamata Claude come riga JSON: misura dei costi per passo (cache, output, turni)
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": round(time.time(), 1), **vals}) + "\n")
        except OSError:
            pass
    import sys
    fn = on_event or getattr(sys.modules.get("__main__"), "emit", None)
    if callable(fn):
        try:
            fn("claude_usage", **vals)
        except Exception:
            pass


def ask_claude(prompt, schema, cfg, timeout=420, images=None, step=None, effort=None, system=None):
    """Una chiamata a `claude -p` isolata (niente MCP, skill, CLAUDE.md, sessioni salvate) con risposta JSON da `schema`.
    images: file immagine mandati nel messaggio (stream-json base64); se non va, ripiega sullo strumento Read.
    step: scout|cam|rank|verify|plan|director -> modello/effort/budget di quel passo. system: istruzioni di sistema in piu'."""
    model = ((cfg.get(f"{step}_claude_model") if step else None)
             or (cfg.get("claude_model") if step == "plan" else None)     # "Modello Claude" = montaggio
             or STEP_DEFAULTS.get(step) or cfg.get("claude_model", "opus"))
    eff = effort or (cfg.get(f"{step}_effort") if step else None) or EFFORT_DEFAULTS.get(step)
    budget = (cfg.get(f"{step}_budget_usd") if step else None) or max(BUDGET_DEFAULTS.get(step, 0),
                                                                       float(cfg.get("claude_call_budget_usd", 0.5)))
    iso = cfg.get("claude_isolated", True)
    # scheda del gioco prima delle istruzioni del chiamante: testo identico in tutte le chiamate (cache del prompt)
    know = game_knowledge(cfg) if step in KNOWLEDGE_STEPS else ""
    # poi il gusto di montaggio (piano e regista): dopo la scheda, cosi' il prefisso comune agli altri passi non cambia
    taste = editing_taste() if step in TASTE_STEPS else ""
    system = "\n\n".join(x for x in (know, taste, system) if x) or None

    def build(isolated, inline, legacy):
        cmd = [find_bin("claude"), "-p", "--model", model, "--json-schema", json.dumps(schema)]
        if eff and not legacy:
            cmd += ["--effort", str(eff)]
        if isolated and not legacy:
            cmd += ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands",
                    "--setting-sources", "", "--no-session-persistence", "--system-prompt",
                    CLAUDE_SYSTEM + ("\n\n" + system if system else ""), "--max-budget-usd", f"{float(budget):g}"]
        elif system:
            cmd += ["--append-system-prompt", system]
        if images and inline:
            cmd += ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--tools", ""]
            content = [_img_block(p) for p in images] + [{"type": "text", "text": prompt}]
            return cmd, json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
        cmd += ["--output-format", "json"]
        if images:
            dirs = sorted({str(Path(p).resolve().parent) for p in images})
            cmd += ["--tools", "Read", "--allowedTools", "Read"] + [x for d in dirs for x in ("--add-dir", d)]
            return cmd, (prompt + "\n\nLook at these frames with the Read tool before answering:\n"
                         + "\n".join(str(Path(p).resolve()) for p in images))
        return cmd + ["--tools", ""], prompt

    def attempt(inline, legacy=False):
        cmd, stdin = build(iso, inline, legacy)
        kw = {}
        if iso and not legacy:   # niente CLAUDE.md / stato git della cartella, niente connettori claude.ai
            kw = {"cwd": tempfile.gettempdir(), "env": {**os.environ, "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}}
        t0 = time.time()
        r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                           errors="replace", **kw)
        if r.returncode != 0 and not legacy and "unknown option" in (r.stderr + r.stdout).lower():
            log.warning("claude CLI without the new options (%s): retrying without isolation", r.stderr.strip()[-200:])
            return attempt(inline, legacy=True)
        d = None
        if images and inline:
            for line in r.stdout.splitlines():
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if isinstance(o, dict) and o.get("type") == "result":
                    d = o
        else:
            try:
                d = json.loads(r.stdout)
            except ValueError:
                d = None
        if not isinstance(d, dict):
            raise _NoClaudeResult(f"claude: {r.stderr[-800:] or r.stdout[-800:]}")
        _claude_usage(d, step, model, time.time() - t0)
        if d.get("is_error"):
            raise RuntimeError(f"claude: {d.get('result') or d.get('subtype')}")
        if d.get("structured_output") is not None:
            return d["structured_output"]
        m = re.search(r"\{.*\}", d.get("result") or "", re.S)
        if not m:
            raise RuntimeError(f"claude: answer without JSON ({(d.get('result') or d.get('subtype') or '')[:200]})")
        return json.loads(m.group(0))

    if images and cfg.get("claude_inline_images", True):
        try:
            return attempt(True)
        except _NoClaudeResult as e:     # solo se il formato stream-json non va; un errore vero del modello si propaga
            log.warning("images in the message failed (%s): using the Read tool", e)
    return attempt(False)


_REPEAT_RE = re.compile(r"\b(\w+)([,.!?]?\s+\1\b[,.!?]?){2,}", re.I)


def _collapse_repeats(t):
    t = re.sub(r"\s+", " ", t).strip()
    def rep(m):
        n = len(re.findall(r"\b" + re.escape(m.group(1)) + r"\b", m.group(0), re.I))
        return f"{m.group(1)} x{n}"
    return _REPEAT_RE.sub(rep, t)


def tx_lines(segs, a=None, b=None, gap=1.5, maxlen=160, nd=0):
    """Trascrizione compatta per i prompt: '[123] testo' per riga. Salta righe vuote e doppioni consecutivi, 3+ parole
    ripetute diventano 'no x4', unisce i segmenti con pausa < gap finche' la riga resta <= maxlen.
    a/b: solo i segmenti che toccano [a, b] (secondi). nd: decimali dei tempi."""
    out, prev = [], None
    for s in segs:
        if (a is not None and s["e"] < a) or (b is not None and s["s"] > b):
            continue
        t = _collapse_repeats(s.get("text") or "")
        if not t or (prev is not None and t.lower() == prev):
            continue
        prev = t.lower()
        if out and s["s"] - out[-1][1] < gap and len(out[-1][2]) + 1 + len(t) <= maxlen:
            out[-1][1] = s["e"]
            out[-1][2] += " " + t
        else:
            out.append([s["s"], s["e"], t])
    return "\n".join(f"[{x[0]:.{nd}f}] {x[2]}" for x in out)


LANG_NAMES = {"it": "Italian", "en": "English", "es": "Spanish", "fr": "French", "de": "German", "pt": "Portuguese",
              "ja": "Japanese", "zh": "Chinese", "ko": "Korean", "ru": "Russian", "pl": "Polish", "tr": "Turkish",
              "nl": "Dutch", "sv": "Swedish", "ar": "Arabic", "hi": "Hindi", "uk": "Ukrainian", "ro": "Romanian"}


def content_lang(cfg, tx):
    """Lingua di titoli, post e voce: quella della live (rilevata da Whisper) se l'impostazione e' 'auto'."""
    want = cfg.get("content_language", "auto")
    if want and want != "auto":
        code = next((c for c, n in LANG_NAMES.items() if n.lower() == want.lower() or c == want.lower()), "en")
        return code, LANG_NAMES.get(code, want)
    code = (tx or {}).get("language") or "en"
    return code, LANG_NAMES.get(code, code)


MUSIC_MOODS = ("tense", "funny", "epic", "chill", "sad")
# piani senza 'mood' (vecchi o di riserva): si ricava dagli effetti scelti da Claude
_SFX_MOOD = {"fail": "funny", "fart": "funny", "meme": "funny", "censor": "funny", "camera": "funny", "glitch": "funny",
             "impact": "funny", "win": "epic", "riser": "tense"}


def plan_mood(plan):
    """Mood della musica per il piano: plan['mood'] se valido, se no il piu' votato dagli effetti del piano
    (a parita' vince il primo effetto), None se non c'e' niente da cui capirlo (traccia qualsiasi)."""
    m = (plan or {}).get("mood")
    if m in MUSIC_MOODS:
        return m
    votes = [_SFX_MOOD[x.get("kind")] for x in (plan or {}).get("sfx") or [] if x.get("kind") in _SFX_MOOD]
    return max(votes, key=votes.count) if votes else None


ZOOM_KINDS = ("snap", "smooth", "crash")
ZOOM_AMOUNT = {"snap": 1.15, "smooth": 1.12, "crash": 1.25}     # ingrandimento predefinito per tipo (1.10-1.30)
CLIP_MIN, CLIP_MAX = 12.0, 50.0                                  # durata del montaggio (obiettivo 18-35 s)

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "keep": {"type": "boolean"},
        "viral_score": {"type": "integer", "minimum": 1, "maximum": 10},
        "why": {"type": "string"},
        "title": {"type": "string"},
        "caption": {"type": "string"},
        "segments": {"type": "array", "items": {"type": "object", "properties": {
            "start": {"type": "number"}, "end": {"type": "number"}}, "required": ["start", "end"]}},
        "zooms": {"type": "array", "items": {"type": "object", "properties": {
            "t": {"type": "number"}, "kind": {"type": "string", "enum": list(ZOOM_KINDS)},
            "amount": {"type": "number", "minimum": 1.1, "maximum": 1.3}, "hold": {"type": "number"}},
            "required": ["t", "kind", "amount", "hold"]}},
        "hook_voice": {"type": "string"},
        "outro_voice": {"type": "string"},
        "labels": {"type": "array", "items": {"type": "object", "properties": {
            "t": {"type": "number"}, "text": {"type": "string"}}, "required": ["t", "text"]}},
        "style": {"type": "string", "enum": ["story", "reaction"]},
        "sfx": {"type": "array", "items": {"type": "object", "properties": {
            "t": {"type": "number"}, "kind": {"type": "string", "enum": ["meme", "fail", "win", "impact", "fart", "censor",
                                                                          "camera", "riser", "glitch"]}},
            "required": ["t", "kind"]}},
        "flashes": {"type": "array", "items": {"type": "number"}},
        "emphasis": {"type": "array", "items": {"type": "string"}},
        "zoom_target": {"type": "string", "enum": ["face", "action"]},
        "zoom_intensity": {"type": "number", "minimum": 0.3, "maximum": 1.5},
        "mood": {"type": "string", "enum": ["tense", "funny", "epic", "chill", "sad"]},
        # scelte di montaggio nuove: tutte facoltative (i piani vecchi non le hanno e si rendono come prima)
        "cold_open": {"type": "object", "properties": {"start": {"type": "number"}, "end": {"type": "number"}},
                      "required": ["start", "end"]},
        "replay": {"type": "object", "properties": {"start": {"type": "number"}, "end": {"type": "number"},
                                                    "speed": {"type": "number", "minimum": 0.4, "maximum": 0.5}},
                   "required": ["start", "end", "speed"]},
        "freeze": {"type": "object", "properties": {"t": {"type": "number"}, "text": {"type": "string"}},
                   "required": ["t", "text"]},
        "shake": {"type": "array", "items": {"type": "object", "properties": {"t": {"type": "number"}}, "required": ["t"]}},
        "end_after_peak": {"type": "number"},
        "loop": {"type": "boolean"},
        "framing": {"type": "string", "enum": ["wide", "close"]},
        "context": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        "names": {"type": "array", "items": {"type": "object", "properties": {
            "speaker": {"type": "string"}, "label": {"type": "string"}, "t": {"type": "number"}},
            "required": ["speaker", "label", "t"]}},
        "emoji": {"type": "array", "items": {"type": "object", "properties": {
            "t": {"type": "number"}, "emoji": {"type": "string"}}, "required": ["t", "emoji"]}},
    },
    "required": ["keep", "viral_score", "why", "title", "caption", "segments", "zooms", "hook_voice", "outro_voice", "labels",
                 "style", "flashes", "sfx"],
}
# 'meme' entra nello schema solo quando c'e' una libreria di meme (plan_schema)
MEME_FIELD = {"type": "object", "properties": {"t": {"type": "number"}, "id": {"type": "string"},
                                              "dur": {"type": "number", "minimum": 0.8, "maximum": 2.0}},
              "required": ["t", "id", "dur"]}


def plan_schema(memes=None):
    """PLAN_SCHEMA, con il campo 'meme' (id solo tra quelli della libreria) se ci sono meme da offrire."""
    ids = [m["id"] for m in memes or [] if m.get("id")]
    if not ids:
        return PLAN_SCHEMA
    s = {**PLAN_SCHEMA, "properties": dict(PLAN_SCHEMA["properties"])}
    s["properties"]["meme"] = {**MEME_FIELD, "properties": {**MEME_FIELD["properties"],
                                                             "id": {"type": "string", "enum": ids}}}
    return s


EDITOR_RULES = """You are a top short-form editor who cuts {game} streamer clips that go viral on TikTok, YouTube Shorts and Instagram Reels.
Editing rules:
- The first 1-2 seconds must hook: start right where tension begins or with the most intriguing line. Never open on dead air, greetings, menu screens or slow setup.
- Keep just enough build-up for the payoff to land, then cut shortly after the payoff/reaction (keep the laugh or reaction, cut the aftermath).
- Remove dead air, rambling, filler and off-topic talk by splitting into several segments (jump cuts). Each segment at least 1.2 s. Segments chronological, non-overlapping, inside the raw clip.
  Never cut the second before the punchline or the silence right after an impact: they are part of the joke.
- Total length 12-50 s (sweet spot 18-35 s). Shorter is better if it still makes sense.
- All timestamps below are raw clip seconds and must fall inside the kept segments.
- zooms: punch-in zooms tied to meaning: on the punchline word or the impact, never at random. Roughly one every 8-12 s
  (4-5 per 30 s in "reaction" style). Each zoom has t (the exact second), kind ("snap" = instant punch-in on a word,
  "smooth" = slow push-in while tension builds, "crash" = violent zoom on a big impact or scream, rare), amount (1.10-1.30,
  never more: 1.12 subtle, 1.20 normal, 1.30 only for a crash) and hold (seconds it stays in, 0.3-2.0).
  List the zoom on the main payoff FIRST (it is also used for the thumbnail), then the others.
- end_after_peak: the second of the peak of the reaction (the laugh, the scream). The clip ends 0.3-0.8 s after it.
  loop: true only when the last frame can join back to the first one (same place or the same line), so the video replays seamlessly.
- framing: how the game is shown, decided from the frames. "wide" = the action spreads across the screen (driving, chases,
  shootouts, groups, a big scene): the whole game is scaled down in the middle with the streamer on top of it, so nothing is lost.
  "close" = the action sits on one or two characters in the middle (dialogue, a cutscene, a close interaction): the game fills
  the screen and the streamer sits over its bottom. When unsure, "wide".
- cold_open: start and end of 0.8-1.5 s of the REACTION (the face, the scream), shown before the setup and joined to it
  with a whoosh. Never the cause (the crash, the punchline itself): the payoff must still surprise. USE IT whenever the payoff
  comes later than ~4 s into the clip (most clips): the first second must already show the strongest emotion. Skip it only when
  the clip already starts on the moment.
- replay (optional, at most 1): start and end (0.5-1.5 s, just the impact) of a PHYSICAL gag (a crash, someone run over, a fall), replayed at speed
  0.4-0.5 right after it. Never for verbal jokes.
- freeze (optional): t = the frame just BEFORE the impact (a 0.4-0.8 s freeze; silent unless the sound library has a record scratch), text = 0-3 words in {lang}.
- shake: t of real impacts only (hits, crashes, explosions); never on speech alone.
- Big effects (cold open, replay, freeze, crash zoom) are few: at most 3 per 30 s in total, the cold open first. Fewer is better: if an effect does not add, leave it out.
- context (optional, mostly for RP): one line in {lang}, max 7 words, telling the situation (who is who, what is going on),
  never the punchline; shown in the first 2.5 s. Only when a viewer who never saw the stream would otherwise be lost.
- names (optional, RP dialogue with several characters): a name tag on each character's first line: speaker = the character's
  name as said or shown, label = the tag text (1-3 words, usually the character name, optionally a role like "Officer Kim"),
  t = the second where that character's first kept line starts. Only names you actually hear or see; never invent them.
  In RP the characters are roleplayed: talk about the characters, not the players, and do not call friendly banter insults.
- emoji (optional): at most 1 every 5 s, only on an emphasis word (t = when that word is said), one emoji that adds to the emotion.
  Most clips need none.
- title: on-screen hook shown on top of the video, max 8 words, curiosity gap, never spoil the punchline, no hashtags, no emojis. Write it in {lang}.
- caption: post caption in {lang}, 1-2 short lines that tease the moment and invite comments, then 4-7 hashtags (always {tags}, plus the streamer name as a hashtag).
- viral_score: apply the viral score rubric in the system prompt to the EDITED short (your cuts and hook), not the raw clip. First cut it to reach 7+ honestly (hook in 1-2 s, end on the peak); if it still cannot, score it as it is. keep=false if the moment is boring, unclear without context, or not funny/intense enough.
- This is NOT a raw re-upload: a narrator (the channel's voice) adds original commentary, which is what makes it acceptable on YouTube.
  hook_voice: the narrator SAYS the hook over the first ~2 s, in {lang}, max 8 words (short!), punchy and conversational (for example
  "He got promoted to manager... but there's a catch"). The on-screen title is the written version of this same line and disappears
  once the narrator has said it, so write title and hook_voice as the same idea (title may be shorter). Do not open with a
  silent text card: the hook is narrated.
  outro_voice: short call to action, max 6 words (usually not spoken: the narrator talks only at the start so the streamer is heard).
- labels: 0-2 tiny ironic captions shown for 2 s at key beats, 1-3 words each, in {lang}, like "Therapy..." or "Revenge...".
- style: pick the edit style that fits the moment.
  "story": title box on top, narrator hook and outro, karaoke captions. Best for moments that need context (RP drama, chases, plans gone wrong).
  "reaction": the streamer's face/body fills the whole vertical frame, NO title box, one big word at a time in rotating colours,
  action captions in asterisks for what happens visually (labels like "*GETS FAT*", "*SKINNY*", "*CRASH*"), colour flashes on the beats.
  Best for short, visual, self-explanatory moments where the streamer's face or body IS the joke (like a 14 s clip of a streamer
  joking "look how fat I got" that got 20M views). Keep reaction edits short (12-20 s) and loopable; hook_voice may be empty.
- sfx: 0-2 meme sound effects (fewer is better: never over speech) at exact beats, each tied to something visible or said, the way meme edits do: "impact" (vine boom / bass hit) right on
  a punchline or a stare, "fail" (sad violin, spongebob fail, error) when something goes wrong, "meme" (bruh, huh, emotional damage,
  anime wow, airhorn, laugh) as a reaction to an absurd line, "win" (ding, cash register) for a success or money, "fart" only for
  genuinely silly moments, "censor" over a swear word, "camera" for a "caught in 4K" moment, "riser" before a big reveal,
  "glitch" for a brain-freeze moment. Never cover the key line itself; place them right after it. Only a soft pop on each label
  and an impact on the first zoom (when you give no sfx) are added automatically; a whoosh is added only on the cold-open join.
- emphasis: 3-6 punch words taken verbatim from the transcript (single words, the ones that carry the joke or the shock,
  like "SEATBELT", "FIRED", "NEVER"). They are drawn bigger in an accent colour in the captions. Never filler words.
- zoom_target: "face" if the punch-in should land on the streamer's face (reactions), "action" for the gameplay (crash, chase).
  zoom_intensity: 0.5 subtle, 1.0 normal, 1.4 for a huge payoff.
- flashes: 0-3 timestamps of the exact visual beats for a short colour flash (used mostly in "reaction" style).
- mood: background music mood: "tense" (chase, standoff, danger), "funny" (silly, awkward, fails), "epic" (big win, stunt, hype),
  "chill" (calm talk, cruising), "sad" (loss, betrayal, sad irony).
- Never guess anyone's gender: never write he/she/him/her/his (or lui/lei/gli/le referring to a person); use the streamer's name
  ({streamer}), "the streamer", or neutral wording ("this guy" is also a guess: avoid it).
Timestamps are in seconds of the raw clip. Snap cuts to the word timings given."""

# solo se c'e' una libreria di meme: senza, il prompt non li offre
MEME_RULES = """- meme (optional, at most 1): a reaction cutaway from the meme library below, shown for dur seconds (0.8-2.0, at most
  its usable length) at t, right after the line or event it reacts to, never over the key line. Use one only when it really adds
  (it matches the emotion and makes the moment funnier); most clips need none. Only ids from the list.
Meme library (id | tags | emotion | text | usable seconds):
{memes}"""

SHEET_FRAMES = 8
SHEET_PX = 320


def load_memes(data):
    """Libreria dei meme importati dall'utente (<data>/memes/index.json): [{id, tags, emozione, testo, durata_utile}].
    Accetta una lista, {"memes": [...]} o {id: {...}}; [] se manca o non si legge."""
    if not data:
        return []
    try:
        raw = json.loads((Path(data) / "memes" / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("memes") if isinstance(raw.get("memes"), list) else [{"id": k, **v} for k, v in raw.items()
                                                                              if isinstance(v, dict)]
    out = []
    for m in raw if isinstance(raw, list) else []:
        if not isinstance(m, dict) or not str(m.get("id") or "").strip():
            continue
        tags = m.get("tags") or []
        out.append({"id": str(m["id"]).strip(), "tags": [str(t) for t in (tags if isinstance(tags, list) else [tags])][:8],
                    "emozione": str(m.get("emozione") or ""), "testo": str(m.get("testo") or ""),
                    "durata_utile": _num(m.get("durata_utile"))})
    return out


def _meme_lines(memes):
    rows = []
    for m in memes:
        dur = f"{m['durata_utile']:.1f}" if _num(m.get("durata_utile")) else "-"
        rows.append(f"{m['id']} | {', '.join(m.get('tags') or []) or '-'} | {m.get('emozione') or '-'} | "
                    f"{(m.get('testo') or '-')[:80]} | {dur}")
    return "\n".join(rows)


def plan_sheet(video, out, n=SHEET_FRAMES, px=SHEET_PX):
    """Foglio di n fotogrammi equidistanti del raw (griglia 4 colonne), ognuno col suo secondo del raw scritto sopra.
    -> (out, [secondi]) o (None, []) se non riesce (il piano si fa lo stesso, solo col testo)."""
    try:
        frames, _ = _sample_frames(video, n, px)
        k = len(frames)
        if not k:
            return None, []
        info = probe(video)
        dur, fr = max(0.1, info["duration"] or 0.1), 1.0 / (info.get("fps") or 30.0)
        # misurato: il filtro fps di _sample_frames da' l'ultimo fotogramma di ogni intervallo, non quello a meta'
        times = [max(0.0, min(dur, dur / n * (i + 1)) - fr) for i in range(k)]
        h, w = frames.shape[1], frames.shape[2]
        cols = min(4, k)
        rows = (k + cols - 1) // cols
        sheet = Image.new("RGB", (cols * w, rows * h), (0, 0, 0))
        d = ImageDraw.Draw(sheet)
        font = _font(max(14, h // 7))
        for i, (fr, t) in enumerate(zip(frames, times)):
            x, y = (i % cols) * w, (i // cols) * h
            sheet.paste(Image.fromarray(fr[:, :, ::-1].copy()), (x, y))
            d.text((x + 6, y + 4), f"{t:.1f}s", font=font, fill=(255, 230, 0), stroke_width=3, stroke_fill=(0, 0, 0))
        sheet.save(out, quality=82)
        return out, times
    except Exception as e:
        log.warning("frame sheet for the plan failed (%s): planning from the text only", e)
        return None, []


# piano scartato (keep=false): niente piano intero da scrivere (lo scarto avviene prima di sanitize_plan)
PLAN_EARLY_EXIT = """- If keep is false, stop there: segments, zooms, labels, sfx and flashes are empty lists; title, caption, hook_voice and
  outro_voice are empty strings; style "story"; why is one short line saying why it is not strong enough."""


def plan_clip(tx, ctx, cfg, video=None, memes=None):
    """Piano di montaggio da Claude. video: il raw (manda anche un foglio di fotogrammi con i secondi); memes: libreria
    di load_memes (vuota: niente meme nello schema ne' nel prompt)."""
    lines = "\n".join(f"[{s['s']:.1f}-{s['e']:.1f}] {s['text']}" for s in tx["segments"]) or "(no speech)"
    chat = "\n".join(f"[{t:.0f}s] {m}" for t, m in ctx.get("chat", [])) or "(no chat data)"
    _, lang = content_lang(cfg, tx)
    game = game_name(cfg)
    memes = [m for m in memes or [] if m.get("id")]
    # regole fisse (gioco/lingua/soglia) nel prompt di sistema: prefisso in cache letto a 0.05x invece di riscritto a 2x
    rules = EDITOR_RULES.format(lang=lang, streamer="given in the request", min_score=int(cfg.get("min_viral_score", 7)) - 1,
                                game=game, tags=game_hashtags(cfg))
    extra = MEME_RULES.format(memes=_meme_lines(memes)) if memes else ""
    if not ctx.get("idea"):       # un'idea non si scarta per keep=false come una live: li' il piano resta intero
        extra = (extra + "\n" if extra else "") + PLAN_EARLY_EXIT
    tmp = Path(tempfile.mkdtemp(prefix="plan_")) if video else None
    sheet, times = plan_sheet(video, tmp / "frames.jpg") if video else (None, [])
    seen = (f"\nThe image is a contact sheet of {len(times)} frames of the raw clip, left to right and top to bottom, each "
            f"labelled with its raw clip second ({', '.join(f'{t:.1f}' for t in times)}). Decide zooms, shakes, replay, freeze "
            "and cold open on what is actually on screen, not only on the words.\n") if sheet else ""
    prompt = extra + f"""

Streamer: {ctx['streamer']}  (game: {game})
Raw clip length: {ctx['duration']:.1f} s
Detected peak: around {ctx['peak']:.1f} s ({', '.join(ctx.get('reasons', []))})
{('Why this moment was picked: ' + ctx['why']) if ctx.get('why') else ''}
{seen}
Transcript (raw clip seconds):
{lines}

Chat reactions (raw clip seconds):
{chat}

Return the edit plan as JSON."""
    try:
        return ask_claude(prompt, plan_schema(memes), cfg, step="plan", images=[str(sheet)] if sheet else None,
                          system=rules)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _num(v, default=None):
    """float(v) se e' un numero finito, altrimenti default."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if f == f and abs(f) != float("inf") else default


def _seg_at(t, segs):
    return next(((a, b) for a, b in segs if a <= t <= b), None)


def _words_text(s, n):
    """Al massimo n parole (testo pulito)."""
    return " ".join(str(s or "").split()[:n])


def _snap_start(t, words, lo):
    """Inizio spostato prima della parola che taglierebbe a meta' (mai sotto lo)."""
    w = next((w for w in words if w["s"] < t < w["e"]), None)
    return max(lo, w["s"] - 0.08) if w else t


def _clamp_length(segs, words, duration, anchor=None, keep_end=False):
    """Durata del montaggio tra CLIP_MIN e CLIP_MAX (mezzo secondo di tolleranza per l'aggancio alle parole).
    Troppo lungo: prima la coda oltre il momento chiave (anchor + 3 s), poi l'inizio. Troppo corto: piu' preparazione
    prima del primo taglio, poi piu' coda (finche' il raw lo permette)."""
    total = sum(b - a for a, b in segs)
    if total > CLIP_MAX + 0.5:
        extra = total - CLIP_MAX
        if anchor is not None:
            while extra > 0 and segs:
                a, b = segs[-1]
                lo = max(a, anchor + 3.0)
                cut = min(extra, b - lo)
                if cut <= 0:
                    break
                if b - cut - a < 0.8:
                    segs.pop()
                    extra -= b - a
                else:
                    nb = b - cut
                    w = next((w for w in words if w["s"] < nb < w["e"]), None)    # mai a meta' di una parola
                    nb = w["s"] - 0.02 if w and w["s"] - 0.02 > a + 0.8 else nb
                    segs[-1] = [a, nb]
                    extra -= b - nb
        while extra > 0 and segs:
            a, b = segs[0]
            if b - a - extra < 0.8:
                segs.pop(0)
                extra -= b - a
            else:
                na = a + extra
                w = next((w for w in words if na <= w["s"] < b - 0.8), None)     # si riparte su una parola
                segs[0] = [w["s"] - 0.08 if w and w["s"] - na < 0.6 else na, b]
                extra = 0
    elif total < CLIP_MIN and segs:
        need = CLIP_MIN - total
        a0 = segs[0][0]
        na = _snap_start(max(0.0, a0 - need), words, 0.0)
        segs[0][0] = na
        need -= a0 - na
        if need > 0 and not keep_end:       # la fine dopo il picco (end_after_peak) vince sulla durata minima
            segs[-1][1] = min(duration, segs[-1][1] + need)
    return segs


def _end_after_peak(segs, words, p, duration):
    """Il montaggio finisce 0.3-0.8 s dopo il picco della reazione p (secondi del raw); False se p non e' tenuto."""
    i = next((k for k, (a, b) in enumerate(segs) if a <= p <= b), None)
    if i is None:
        return False
    del segs[i + 1:]
    a, b = segs[i]
    end = min(b, p + 0.8)
    if end < p + 0.3:
        end = min(duration, p + 0.3)
    w = next((w for w in words if w["s"] < end < w["e"]), None)
    if w and w["e"] <= p + 1.2:           # non a meta' di una parola (una risata lunga si puo' tagliare)
        end = min(duration, w["e"] + 0.05)
    segs[i] = [a, max(end, a + 0.8)]
    return True


def _span(v, segs, lo, hi):
    """{start, end} dentro un solo segmento, lungo lo-hi s (troppo lungo: si tiene la fine). None se non sta."""
    if not isinstance(v, dict):
        return None
    a, b = _num(v.get("start")), _num(v.get("end"))
    if a is None or b is None or b <= a:
        return None
    seg = _seg_at(a, segs)
    if not seg:
        return None
    b = min(b, seg[1])
    if b - a > hi:
        a = b - hi
    if b - a < lo:
        b = min(seg[1], a + lo)
        a = max(seg[0], b - lo)
    return {"start": round(a, 3), "end": round(b, 3)} if b - a >= lo - 1e-6 else None


def sanitize_plan(plan, tx, duration, memes=None):
    """Piano di Claude -> piano rendibile: tagli sulle parole, durata 12-50 s, ogni effetto dentro i tagli e nei limiti.
    memes: libreria (lista di {id,...} o di id) da cui puo' venire plan['meme']; vuota -> niente meme."""
    words = tx["words"]
    segs = []
    for s in sorted(plan.get("segments", []), key=lambda x: x["start"]):
        a, b = max(0.0, float(s["start"])), min(duration, float(s["end"]))
        # aggancia ai confini di parola (inizio un filo prima, fine un filo dopo)
        inside = [w for w in words if w["e"] > a and w["s"] < b]
        if inside:
            a = max(0.0, min(a, inside[0]["s"]) - 0.08)
            b = min(duration, max(b, inside[-1]["e"]) + 0.15)
        if segs and a < segs[-1][1]:
            a = segs[-1][1]
        if b - a >= 0.8:
            segs.append([a, b])
    if not segs:
        segs = [[0.0, min(duration, 45.0)]]
    # fine dopo il picco della reazione, poi durata nei limiti; gli effetti si filtrano sui tagli finali
    peak = _num(plan.get("end_after_peak"))
    if peak is not None and _end_after_peak(segs, words, peak, duration):
        plan["end_after_peak"] = round(peak, 3)
    else:
        plan.pop("end_after_peak", None)
    zin = plan.get("zooms") or []
    rich = any(isinstance(z, dict) for z in zin)
    times = [_num(z.get("t") if isinstance(z, dict) else z) for z in zin]
    anchor = max([t for t in times if t is not None and _seg_at(t, segs)] + ([peak] if "end_after_peak" in plan else []),
                 default=None)
    segs = _clamp_length(segs, words, duration, anchor, keep_end="end_after_peak" in plan)
    total = sum(b - a for a, b in segs)
    plan["segments"] = segs
    inseg = lambda t: t is not None and any(a <= t <= b for a, b in segs)      # noqa: E731
    style = plan.get("style") if plan.get("style") in ("story", "reaction") else "story"
    if not rich:      # piano vecchio (zooms = secondi): come prima
        plan["zooms"] = [z for z in zin if any(a <= z <= b for a, b in segs)][:3]
        plan.pop("zoom_fx", None)
    else:
        fx, cap = [], max(3, -(-int(total) // (6 if style == "reaction" else 10)))
        for z, t in zip(zin, times):        # ordine di Claude: il primo zoom e' il momento chiave (miniatura, impact)
            if not inseg(t) or any(abs(t - f["t"]) < 1.5 for f in fx) or len(fx) >= cap:
                continue
            z = z if isinstance(z, dict) else {}
            kind = z.get("kind") if z.get("kind") in ZOOM_KINDS else "snap"
            amount = min(1.3, max(1.1, _num(z.get("amount"), ZOOM_AMOUNT[kind])))
            hold = min(2.0, max(0.3, _num(z.get("hold"), 0.8)))
            fx.append({"t": round(t, 3), "kind": kind, "amount": round(amount, 3), "hold": round(hold, 3)})
        plan["zoom_fx"] = fx
        plan["zooms"] = [f["t"] for f in fx]      # i lettori di prima (render, miniatura) vedono solo i secondi
    plan["style"] = style
    nl = 5 if plan["style"] == "reaction" else 2
    plan["labels"] = [l for l in plan.get("labels", []) if l.get("text") and any(a <= l["t"] <= b for a, b in segs)][:nl]
    plan["flashes"] = [z for z in plan.get("flashes", []) if any(a <= z <= b for a, b in segs)][:3]
    plan["sfx"] = [x for x in plan.get("sfx", []) if x.get("kind") and any(a <= x["t"] <= b for a, b in segs)][:3]
    plan["emphasis"] = [str(w).split()[0] for w in plan.get("emphasis", []) if str(w).strip()][:6]   # una parola per voce
    if plan.get("mood") not in MUSIC_MOODS:
        plan.pop("mood", None)
    if plan.get("zoom_target") not in ("face", "action"):
        plan.pop("zoom_target", None)
    _sanitize_new_fields(plan, words, segs, total, memes)
    return plan


def _sanitize_new_fields(plan, words, segs, total, memes):
    """Campi nuovi del piano (cold open, replay, freeze, shake, contesto, nomi, meme, emoji): validi o tolti.
    Un piano che non li ha resta identico."""
    inseg = lambda t: t is not None and any(a <= t <= b for a, b in segs)      # noqa: E731
    co = _span(plan.get("cold_open"), segs, 0.8, 1.5)
    if co and co["start"] < segs[0][0] + 1.0:     # e' gia' l'inizio del video: ripeterlo non serve
        co = None
    rp = _span(plan.get("replay"), segs, 0.5, 1.5)
    if rp:
        rp["speed"] = round(min(0.5, max(0.4, _num((plan.get("replay") or {}).get("speed"), 0.45))), 3)
    fr = plan.get("freeze") if isinstance(plan.get("freeze"), dict) else None
    if fr:
        t = _num(fr.get("t"))
        fr = {"t": round(t, 3), "text": _words_text(fr.get("text"), 3),
              "dur": round(min(0.8, max(0.4, _num(fr.get("dur"), 0.6))), 3)} if inseg(t) else None
    ids = {(m.get("id") if isinstance(m, dict) else m): m for m in memes or []}
    ids.pop(None, None)
    mm = plan.get("meme") if isinstance(plan.get("meme"), dict) else None
    if mm:
        t, mid = _num(mm.get("t")), str(mm.get("id") or "").strip()
        if inseg(t) and mid in ids:
            m = ids[mid] if isinstance(ids[mid], dict) else {}
            hi = min(2.0, max(0.8, _num(m.get("durata_utile"), 2.0)))
            mm = {"t": round(t, 3), "id": mid, "dur": round(min(hi, max(0.8, _num(mm.get("dur"), 1.2))), 3)}
        else:
            mm = None
    # effetti grossi: al massimo 3 ogni 30 s; si tengono nell'ordine cold open, replay, freeze, meme, zoom crash
    budget = max(1, int(total / 10 + 0.5))
    for k, v in (("cold_open", co), ("replay", rp), ("freeze", fr), ("meme", mm)):
        if v and budget > 0:
            plan[k] = v
            budget -= 1
        else:
            plan.pop(k, None)
    for z in plan.get("zoom_fx") or []:
        if z["kind"] == "crash":
            if budget > 0:
                budget -= 1
            else:                                   # oltre il limite resta uno zoom normale
                z["kind"], z["amount"] = "snap", min(z["amount"], ZOOM_AMOUNT["snap"])
    if "shake" in plan:
        sh = []
        for x in sorted((_num(x.get("t") if isinstance(x, dict) else x) for x in plan.get("shake") or []),
                        key=lambda t: (t is None, t or 0)):
            if inseg(x) and not any(abs(x - s["t"]) < 1.0 for s in sh) and len(sh) < 4:
                sh.append({"t": round(x, 3)})
        plan["shake"] = sh
    if "loop" in plan:
        plan["loop"] = bool(plan.get("loop"))
    if "framing" in plan and plan.get("framing") not in ("wide", "close"):
        plan.pop("framing")
    ctx = plan.get("context")
    ctx = _words_text(ctx.get("text") if isinstance(ctx, dict) else ctx if isinstance(ctx, str) else "", 7)
    if ctx:
        plan["context"] = {"text": ctx}
    else:
        plan.pop("context", None)
    if "names" in plan:
        names, seen = [], set()
        for n in plan.get("names") or []:
            if not isinstance(n, dict):
                continue
            t, spk = _num(n.get("t")), " ".join(str(n.get("speaker") or "").split())
            label = _words_text(n.get("label") or spk, 3)
            if not label or not inseg(t) or (spk or label).lower() in seen or len(names) >= 4:
                continue
            seen.add((spk or label).lower())
            names.append({"speaker": spk or label, "label": label, "t": round(t, 3)})
        plan["names"] = sorted(names, key=lambda n: n["t"])
    if "emoji" in plan:
        keys = {k for k in (_emph_key(e) for e in plan.get("emphasis") or []) if k}
        hits = [w["s"] for w in words if _emph_key(w["w"]) in keys]
        em = []
        for x in sorted((x for x in plan.get("emoji") or [] if isinstance(x, dict)), key=lambda x: _num(x.get("t"), 0)):
            t, e = _num(x.get("t")), str(x.get("emoji") or "").strip()
            if (not e or len(e) > 8 or e.isascii() or not inseg(t) or not any(abs(t - h) <= 0.6 for h in hits)
                    or any(t - p["t"] < 5.0 for p in em) or len(em) >= max(1, int(total // 5))):
                continue
            em.append({"t": round(t, 3), "emoji": e})
        plan["emoji"] = em


def map_time(t, segs, kinds=("seg",)):
    """Secondo del raw -> secondo del video finale (prima occorrenza), None se il tratto non e' tenuto.
    segs: tratti [a, b] nell'ordine di visione, oppure i pezzi della timeline (build_timeline): li' conta solo la prima
    occorrenza nei pezzi di tipo `kinds` (di base i tratti normali: l'apertura sul momento e il replay non contano)."""
    if t is None:
        return None
    if segs and isinstance(segs[0], dict):
        got = map_times(t, segs, kinds)
        return got[0] if got else None
    out = 0.0
    for a, b in segs:
        if a <= t <= b:
            return out + (t - a)
        out += b - a
    return None

# ---------------------------------------------------------------- timeline del montaggio (ordine di visione)
# Ogni pezzo e' {"a", "b", "speed", "kind", "dur"} sul tempo del raw; dur = durata nel video finale.
#   seg     tratto normale del piano (velocita' 1)
#   cold    apertura sul momento: 0.8-1.5 s della reazione mostrati prima di tutto, poi di nuovo al loro posto
#   replay  ralenti (0.4-0.5x) di un tratto appena visto, subito dopo di lui
#   freeze  fermo immagine sul fotogramma a (b == a) per dur secondi, prima del colpo
# Senza i campi nuovi del piano la timeline e' esattamente plan["segments"]: il render resta quello di prima.

AUDIO_FADE = 0.03            # dissolvenza audio su ogni stacco (niente "clic")
TL_KINDS = ("seg", "cold", "replay", "freeze")


def _tl_q(x, sf):
    return round(float(x) * sf) / sf if sf else float(x)


def build_timeline(plan, segs, sf=None, fps=FPS):
    """Timeline dei pezzi dal piano: segs (tratti gia' sulla griglia dei fotogrammi) + cold_open/replay/freeze.
    Un campo fuori dai tratti tenuti (es. dopo tagli fatti a mano nell'editor) si salta, non rompe il render."""
    tl = [{"a": float(a), "b": float(b), "speed": 1.0, "kind": "seg", "dur": float(b) - float(a)} for a, b in segs]
    step = 1.0 / (sf or fps)

    def inside(t0, t1):
        """indice del tratto che contiene [t0, t1] (con mezzo fotogramma di tolleranza), se no None."""
        for i, p in enumerate(tl):
            if p["kind"] == "seg" and p["a"] - step / 2 <= t0 and t1 <= p["b"] + step / 2:
                return i
        return None

    def split(i, t):
        """spezza il tratto i in t (se cade dentro): -> indice del pezzo che finisce in t."""
        p = tl[i]
        if p["a"] + step / 2 < t < p["b"] - step / 2:
            tl[i:i + 1] = [{**p, "b": t, "dur": t - p["a"]}, {**p, "a": t, "dur": p["b"] - t}]
        return i

    fr = plan.get("freeze") if isinstance(plan.get("freeze"), dict) else None
    if fr and isinstance(fr.get("t"), (int, float)):
        t = _tl_q(fr["t"], sf)
        i = inside(t, t)
        if i is not None and tl[i]["a"] + step / 2 < t < tl[i]["b"] - step / 2:
            d = max(0.4, min(0.8, float(fr.get("dur") or 0.6)))
            d = max(1, round(d * fps)) / fps
            i = split(i, t)
            tl.insert(i + 1, {"a": t, "b": t, "speed": 0.0, "kind": "freeze", "dur": d,
                              "text": str(fr.get("text") or "").strip()})
    rp = plan.get("replay") if isinstance(plan.get("replay"), dict) else None
    if rp and isinstance(rp.get("start"), (int, float)) and isinstance(rp.get("end"), (int, float)):
        s, e = _tl_q(rp["start"], sf), _tl_q(rp["end"], sf)
        sp = max(0.4, min(0.5, float(rp.get("speed") or 0.45)))
        # il replay puo' scavalcare il fermo immagine: conta il tratto dove finisce
        i = next((k for k, p in enumerate(tl) if p["kind"] == "seg" and p["a"] + step / 2 < e <= p["b"] + step / 2), None)
        if e - s >= 0.3 and i is not None and inside(s, s) is not None:
            i = split(i, e)
            tl.insert(i + 1, {"a": s, "b": e, "speed": sp, "kind": "replay",
                              "dur": max(1, round((e - s) / sp * fps)) / fps})
    co = plan.get("cold_open") if isinstance(plan.get("cold_open"), dict) else None
    if co and isinstance(co.get("start"), (int, float)) and isinstance(co.get("end"), (int, float)):
        s, e = _tl_q(co["start"], sf), _tl_q(co["end"], sf)
        # controllo sui tratti del piano (il fermo immagine o il replay possono averne spezzato uno)
        if e - s >= 0.3 and any(a - step / 2 <= s and e <= b + step / 2 for a, b in segs):
            tl.insert(0, {"a": s, "b": e, "speed": 1.0, "kind": "cold", "dur": e - s})
    return tl


def tl_trivial(tl):
    """Solo tratti normali: il render usa i tratti [a, b] come prima (stesso grafo, stesso risultato)."""
    return all(p["kind"] == "seg" for p in tl)


def tl_total(tl):
    return sum(p["dur"] for p in tl)


def tl_spans(tl):
    """[(inizio, fine, pezzo)] sul tempo del video finale."""
    out, acc = [], 0.0
    for p in tl:
        out.append((acc, acc + p["dur"], p))
        acc += p["dur"]
    return out


def map_times(t, tl, kinds=("seg", "cold")):
    """Tutte le occorrenze di un secondo del raw nel video finale (l'apertura ripete un tratto), nei pezzi `kinds`."""
    if t is None:
        return []
    if tl and not isinstance(tl[0], dict):
        m = map_time(t, tl)
        return [] if m is None else [m]
    out = []
    for o0, o1, p in tl_spans(tl):
        if p["kind"] in kinds and p["kind"] != "freeze" and p["a"] <= t <= p["b"]:
            out.append(o0 + (t - p["a"]) / (p["speed"] or 1.0))
    return out


def _joined(p, q):
    """q continua p senza stacco (stesso tratto del raw di seguito, stessa velocita')."""
    return (p["kind"] != "freeze" and q["kind"] != "freeze" and p["speed"] == q["speed"]
            and abs(p["b"] - q["a"]) < 1e-6)


def tl_shots(tl):
    """Inquadrature sul tempo del video finale [(inizio, fine)]: il fermo immagine non e' uno stacco (resta nella stessa
    inquadratura del tratto che spezza). Per i tratti normali coincide con i segs_out di prima."""
    shots = []
    prev = None
    for o0, o1, p in tl_spans(tl):
        cont = prev is not None and (p["kind"] == "freeze" or prev["kind"] == "freeze") and abs(prev["b"] - p["a"]) < 1e-6
        if cont and shots:
            shots[-1] = (shots[-1][0], o1)
        else:
            shots.append((o0, o1))
        prev = p
    return shots


def tl_cuts(tl):
    """Istanti (video finale) degli stacchi veri tra un pezzo e l'altro."""
    sp = tl_spans(tl)
    return [o1 for (o0, o1, p), (_, _, q) in zip(sp, sp[1:]) if not _joined(p, q) and p["kind"] != "freeze"
            and q["kind"] != "freeze"]


def tl_flat(tl):
    """Tratti del raw da analizzare (movimento, reframe, sottotitoli del gioco, miniatura) in ordine di visione, a
    velocita' 1 e senza fermi immagine: i tempi che ne escono si riportano sul video finale con tl_warp."""
    return [(p["a"], p["b"]) for p in tl if p["kind"] != "freeze"]


def tl_warp(tl, c):
    """Tempo 'piatto' (tl_flat montato a velocita' 1) -> tempo del video finale."""
    acc_f = acc_o = 0.0
    for p in tl:
        if p["kind"] == "freeze":
            acc_o += p["dur"]
            continue
        ln = p["b"] - p["a"]
        if c < acc_f + ln:
            return acc_o + max(0.0, c - acc_f) / (p["speed"] or 1.0)
        acc_f += ln
        acc_o += p["dur"]
    return acc_o + (c - acc_f)


def tl_video(src, tl, vtrim, fps, frame, pre, out, with_fps=True):
    """Filtri ffmpeg che montano lo stream video `src` secondo la timeline -> [out].
    frame: durata di un fotogramma di `src` (per prendere il fotogramma del fermo immagine)."""
    f = []
    fp = f",fps={fps}" if with_fps else ""
    src0 = src
    for i, p in enumerate(tl):
        src = src0.format(i=i)         # "cs{i}": uno stream gia' diviso per pezzo
        a, b = p["a"], p["b"]
        if p["kind"] == "freeze":
            n = max(1, round(p["dur"] * fps))
            # primo fotogramma da a - mezzo fotogramma in poi (niente end=: con una base dei tempi grossolana, es. 1/fps
            # dopo il filtro fps della webcam scontornata, start ed end si arrotondano sullo stesso fotogramma e il
            # pezzo restava vuoto)
            f.append(f"[{src}]trim=start={max(0.0, a - vtrim):.6f},"
                     f"setpts=PTS-STARTPTS,trim=end_frame=1{fp},tpad=stop_mode=clone:stop_duration={p['dur'] + 1:.3f},"
                     f"trim=end_frame={n},setpts=N/({fps}*TB)[{pre}{i}]")
        elif p["speed"] != 1.0:
            n = max(1, round(p["dur"] * fps))
            f.append(f"[{src}]trim=start={max(0.0, a - vtrim):.6f}:end={b - vtrim:.6f},"
                     f"setpts=(PTS-STARTPTS)/{p['speed']:.4f},fps={fps},tpad=stop_mode=clone:stop_duration=0.5,"
                     f"trim=end_frame={n},setpts=N/({fps}*TB)[{pre}{i}]")
        else:
            f.append(f"[{src}]trim=start={max(0.0, a - vtrim):.6f}:end={b - vtrim:.6f},setpts=PTS-STARTPTS{fp}[{pre}{i}]")
    f.append("".join(f"[{pre}{i}]" for i in range(len(tl))) + f"concat=n={len(tl)}:v=1:a=0[{out}]")
    return f


def _atempo(speed):
    """atempo accetta 0.5-100: sotto 0.5 due passi."""
    if speed >= 0.5:
        return f"atempo={speed:.4f}"
    return f"atempo=0.5,atempo={speed / 0.5:.4f}"


def tl_audio(src, tl, sr=48000):
    """Filtri ffmpeg che montano l'audio `src` secondo la timeline -> etichette [a{i}] (da concatenare).
    Ogni pezzo e' lungo esattamente la sua durata (il ralenti con atempo non e' preciso al campione), fermo immagine in
    silenzio, e dissolvenza di AUDIO_FADE su ogni stacco vero (non tra due pezzi che si continuano)."""
    f = []
    n = len(tl)
    for i, p in enumerate(tl):
        d = p["dur"]
        if p["kind"] == "freeze":
            f.append(f"aevalsrc=0|0:s={sr}:d={d:.6f},aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
            continue
        ch = (f"[{src}]atrim=start={p['a']:.3f}:end={p['b']:.3f},asetpts=PTS-STARTPTS,aresample={sr},"
              f"aformat=channel_layouts=stereo")
        if p["speed"] != 1.0:
            ch += f",{_atempo(p['speed'])},apad,atrim=end_sample={round(d * sr)}"
        fd = min(AUDIO_FADE, d / 3)
        if i > 0 and not _joined(tl[i - 1], p):
            ch += f",afade=t=in:d={fd:.3f}"
        if i < n - 1 and not _joined(p, tl[i + 1]):
            ch += f",afade=t=out:st={max(0.0, d - fd):.4f}:d={fd:.3f}"
        f.append(ch + f"[a{i}]")
    return f

# ---------------------------------------------------------------- facecam

YUNET = Path(__file__).parent / "models" / "face_detection_yunet_2023mar.onnx"
_face_cache = {}
_frame_cache = {}


def _file_key(path):
    p = Path(path)
    try:
        return f"{p.resolve()}:{p.stat().st_mtime:.0f}"
    except OSError:
        return str(p)


def _sample_frames(path, n, size=None, gray=False):
    """n fotogrammi equidistanti (a meta' di ogni intervallo) con un solo passaggio di ffmpeg, senza salti con seek.
    size: (w, h) | larghezza (altezza in proporzione, pari) | None = dimensione originale.
    -> (array uint8 [k, h, w] se gray, altrimenti [k, h, w, 3] BGR; (fw, fh) della sorgente)"""
    import numpy as np
    key = (_file_key(path), n, size, gray)
    if key in _frame_cache:
        return _frame_cache[key]
    info = probe(path)
    fw, fh, dur = int(info["w"]), int(info["h"]), max(0.1, info["duration"] or 0.1)
    if size is None:
        w, h = fw, fh
    elif isinstance(size, (int, float)):
        w = int(size) // 2 * 2
        h = max(2, int(round(fh * w / fw / 2)) * 2)
    else:
        w, h = int(size[0]), int(size[1])
    vf = f"fps={n / dur:.4f}" + (f",scale={w}:{h}:flags=area" if (w, h) != (fw, fh) else "")
    c = 1 if gray else 3
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur / n / 2:.3f}", "-i", str(path), "-an", "-sn", "-vf", vf,
                          "-frames:v", str(n), "-pix_fmt", "gray" if gray else "bgr24", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    k = len(raw) // (w * h * c)
    a = np.frombuffer(raw[:k * w * h * c], np.uint8).reshape((k, h, w) if gray else (k, h, w, 3))
    res = (a, (fw, fh))
    if a.nbytes <= 64_000_000:           # i fotogrammi piccoli restano in memoria (li usano piu' rilevatori)
        while len(_frame_cache) >= 12:
            _frame_cache.pop(next(iter(_frame_cache)))
        _frame_cache[key] = res
    return res


def _face_hits(path, samples=24):
    """Volti trovati su `samples` fotogrammi: [(x, y, w, h, score, i_frame)], (fw, fh).
    YuNet (OpenCV, engine/models) se c'e', altrimenti i classificatori Haar."""
    key = (str(path), samples)
    if key in _face_cache:
        return _face_cache[key]
    import cv2
    frames, (fw, fh) = _sample_frames(path, samples)
    det, cascades = None, None
    if YUNET.exists() and hasattr(cv2, "FaceDetectorYN"):
        try:
            det = cv2.FaceDetectorYN.create(str(YUNET), "", (fw, fh), 0.5, 0.3, 50)
        except Exception as e:
            log.warning("YuNet not available (%s): using Haar", e)
    if det is None:
        cascades = [cv2.CascadeClassifier(cv2.data.haarcascades + f) for f in
                    ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml")]
    up = 1.5 if fw <= 1280 else 1.0          # le webcam piccole su 720p sono 40-60 px: si ingrandisce un po'
    hits = []
    for i, frame in enumerate(frames):
        if det is not None:
            f2 = cv2.resize(frame, None, fx=up, fy=up) if up != 1.0 else frame
            det.setInputSize((f2.shape[1], f2.shape[0]))
            _, faces = det.detect(f2)
            for r in (faces if faces is not None else []):
                x, y, w, h = (float(v) / up for v in r[:4])
                hits.append((x, y, w, h, float(r[14]), i))
        else:
            g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            for c in cascades:
                for (x, y, w, h) in c.detectMultiScale(g, 1.1, 5, minSize=(int(fh * 0.05), int(fh * 0.05))):
                    hits.append((float(x), float(y), float(w), float(h), 0.8, i))
    _face_cache[key] = (hits, (fw, fh), samples)
    return _face_cache[key]


def _stable_face(path, small_only):
    """Il volto che resta nello stesso punto (una webcam) per almeno il 25% dei fotogrammi."""
    hits, (fw, fh), samples = _face_hits(path)
    def corner(h):
        cx, cy = (h[0] + h[2] / 2) / fw, (h[1] + h[3] / 2) / fh
        return min(cx, 1 - cx) < 0.3 or min(cy, 1 - cy) < 0.3
    # al centro del quadro servono volti molto sicuri (i personaggi del gioco hanno facce anche loro)
    hits = [h for h in hits if h[4] >= (0.5 if corner(h) else 0.75)]
    if small_only:
        hits = [h for h in hits if h[2] * h[3] < 0.06 * fw * fh]
    hits = [h for h in hits if h[2] >= fh * 0.035]
    best, best_frames = [], 0
    for h0 in hits:
        c0 = (h0[0] + h0[2] / 2, h0[1] + h0[3] / 2)
        group = [h for h in hits if abs(h[0] + h[2] / 2 - c0[0]) < max(0.06 * fw, h0[2] * 0.6)
                 and abs(h[1] + h[3] / 2 - c0[1]) < max(0.06 * fh, h0[3] * 0.6) and 0.6 < h[2] / h0[2] < 1.6]
        frames = len({h[5] for h in group})
        if frames > best_frames:
            best, best_frames = group, frames
    if best_frames < max(2, samples * 0.25):
        return None
    cx = sum(h[0] + h[2] / 2 for h in best) / len(best)
    cy = sum(h[1] + h[3] / 2 for h in best) / len(best)
    fs = sorted(max(h[2], h[3] * 0.8) for h in best)[len(best) // 2]
    med = sorted(h[4] for h in best)[len(best) // 2]      # avatar disegnati: 0.65-0.69, volti veri: 0.90+
    return cx, cy, fs, fw, fh, best_frames / samples, med


CAM_SCHEMA = {
    "type": "object",
    "properties": {
        "has_cam": {"type": "boolean"},
        "kind": {"type": "string", "enum": ["face", "avatar", "none"]},
        "x": {"type": "number"}, "y": {"type": "number"}, "w": {"type": "number"}, "h": {"type": "number"},
        "overlays": {"type": "array", "maxItems": 6, "items": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["sub_goal", "alert", "chat", "logo", "watermark", "other"]},
            "x": {"type": "number"}, "y": {"type": "number"}, "w": {"type": "number"}, "h": {"type": "number"}},
            "required": ["kind", "x", "y", "w", "h"]}},
    },
    "required": ["has_cam", "kind", "x", "y", "w", "h"],
}
_cam_cache = {}
_dims_cache = {}
CAM_SIDECAR_V = 2            # i .cam.json vecchi (volto senza riquadro, avatar presi per volti) si ricalcolano
CAM_CACHE_TTL = 7 * 86400


def _dims(path):
    k = _file_key(path)
    if k not in _dims_cache:
        i = probe(path)
        _dims_cache[k] = (int(i["w"]), int(i["h"]))
    return _dims_cache[k]


def _clamp_box(box, fw, fh, min_side=32):
    """Riquadro [x,y,w,h] tutto dentro al fotogramma, lati pari: niente bande nere nei ritagli."""
    x, y, w, h = (float(v) for v in box)
    w, h = max(min_side, min(w, fw)), max(min_side, min(h, fh))
    x, y = min(max(0.0, x), fw - w), min(max(0.0, y), fh - h)
    return [int(x) // 2 * 2, int(y) // 2 * 2, int(w) // 2 * 2, int(h) // 2 * 2]


def _static_overlay(path, samples=24):
    """Riserva senza volti umani (es. avatar PNG-tuber): la zona che resta quasi ferma nello stesso punto mentre il gioco
    si muove dietro. Ritorna (x, y, w, h) in pixel della sorgente o None."""
    import cv2
    import numpy as np
    frames, (fw, fh) = _sample_frames(path, samples, (160, 90), gray=True)
    if len(frames) < 8:
        return None
    st = np.stack(frames).astype(np.float32)
    sd = st.std(axis=0)
    low = (sd < 7).astype(np.uint8)
    if low.mean() > 0.5:            # scena quasi ferma: non si capisce cosa sia sovrapposto
        return None
    low = cv2.morphologyEx(low, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    k, lab, stats, _ = cv2.connectedComponentsWithStats(low, 8)
    best = None
    for j in range(1, k):
        x, y, w, h, area = stats[j]
        frac = area / (160 * 90)
        if not 0.03 <= frac <= 0.3 or w > 160 * 0.6 or h > 90 * 0.9 or w < 12 or h < 12:
            continue
        fill = area / float(w * h)
        inner = sd[y:y + h, x:x + w][lab[y:y + h, x:x + w] == j]
        # un avatar/cam ha un po' di movimento (bocca, occhi); un logo o una scritta e' del tutto fermo
        if fill < 0.45 or inner.mean() < 1.0:
            continue
        edge = x <= 2 or y <= 2 or x + w >= 158 or y + h >= 88
        score = area * (1.5 if edge else 1.0)
        if best is None or score > best[0]:
            best = (score, x, y, w, h)
    if not best:
        return None
    _, x, y, w, h = best
    sx, sy = fw / 160, fh / 90
    return (x * sx, y * sy, w * sx, h * sy)


def _claude_cam(path, cfg):
    """Chiede a Claude (guardando 4 fotogrammi) dove sono la webcam o l'avatar dello streamer. Riquadro 0-1 o None."""
    """-> {'kind', 'box': [x,y,w,h] 0-1 o None, 'overlays': [{'kind', 'box' 0-1}]} o None."""
    import cv2
    tmpd = Path(tempfile.mkdtemp(prefix="cam_"))
    try:
        frames, _ = _sample_frames(path, 4, 640)       # 4 immagini separate da 640 px (mai un mosaico)
        imgs = []
        for i, fr in enumerate(frames):
            p = tmpd / f"frame_{i}.jpg"
            cv2.imwrite(str(p), fr, [cv2.IMWRITE_JPEG_QUALITY, 85])
            imgs.append(p)
        if not imgs:
            return None
        prompt = ("These are frames from a livestream of a video game. Many streamers overlay a webcam of their face, or an "
                  "animated avatar (VTuber / PNG-tuber: a cartoon character that talks), in a fixed place on top of the game. "
                  "Find that overlay. Return has_cam=false and zeros if there is none (in-game characters do not count; "
                  "chat boxes, alerts, sub goals, logos and the minimap do not count). Otherwise return its bounding box "
                  "normalized 0-1 (x, y = top-left corner, w, h = size) covering the whole webcam frame or the whole avatar "
                  "(head and body as shown), the same in every frame, and kind='face' for a real webcam or 'avatar'. "
                  "Also list in overlays the other stream graphics fixed on top of the game (sub goals, alerts, chat, logos, "
                  "watermarks; not the minimap or game HUD), normalized the same way, or an empty list.")
        r = ask_claude(prompt, CAM_SCHEMA, cfg, timeout=180, images=imgs, step="cam")
        ovs = [{"kind": o.get("kind", "other"), "box": [o["x"], o["y"], o["w"], o["h"]]} for o in (r.get("overlays") or [])
               if o.get("w", 0) > 0.01 and o.get("h", 0) > 0.01]
        if not r.get("has_cam") or r.get("w", 0) <= 0.03 or r.get("h", 0) <= 0.03:
            return {"kind": "none", "box": None, "overlays": ovs}
        return {"kind": r.get("kind", "face"), "box": [r["x"], r["y"], r["w"], r["h"]], "overlays": ovs}
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


def _cam_extent(path, sf, cfg=None, secs=4, fps=10):
    """Estensione vera di webcam/avatar attorno al volto `sf` (da _stable_face) con la maschera RVM su 4 s a meta' clip.
    -> (box [x,y,w,h], tocca_il_bordo_della_zona, altezza/lato_volto) o None (niente modello o maschera vuota)."""
    import matting
    import numpy as np
    if not matting.available(cfg):
        return None
    cx, cy, fs, fw, fh = sf[:5]
    x0, x1 = max(0.0, cx - 3.2 * fs), min(fw, cx + 3.2 * fs)
    y0, y1 = max(0.0, cy - 2.4 * fs), min(fh, cy + 5.5 * fs)
    sbox = _clamp_box([x0, y0, x1 - x0, y1 - y0], fw, fh)
    dur = probe(path)["duration"] or secs
    try:
        al = list(matting.iter_matte(path, sbox, fps, cfg, ss=max(0.0, dur / 2 - secs / 2), t=secs))[10:]
    except Exception as e:
        log.warning("extending the webcam with RVM failed (%s)", e)
        return None
    if len(al) < 5:
        return None
    a = np.stack(al)
    m = (a > 128).mean(axis=0) > 0.3
    ys, xs = np.nonzero(m)
    if len(xs) < 20:
        return None
    mh, mw = m.shape
    sx, sy = sbox[2] / mw, sbox[3] / mh
    touches = xs.min() <= 1 or ys.min() <= 1 or xs.max() >= mw - 2 or ys.max() >= mh - 2
    bx0, bx1 = sbox[0] + xs.min() * sx, sbox[0] + (xs.max() + 1) * sx
    by0, by1 = sbox[1] + ys.min() * sy, sbox[1] + (ys.max() + 1) * sy
    pw, ph = (bx1 - bx0) * 0.04, (by1 - by0) * 0.04              # +8% in tutto
    bx0, bx1, by0, by1 = max(0.0, bx0 - pw), min(fw, bx1 + pw), max(0.0, by0 - ph), min(fh, by1 + ph)
    return _clamp_box([bx0, by0, bx1 - bx0, by1 - by0], fw, fh), bool(touches), (by1 - by0) / max(1.0, fs)


def _box_thumb(path, box, size=24):
    """Miniatura grigia (mediana di 4 fotogrammi) del riquadro: serve a riconoscere lo stesso avatar in un'altra clip."""
    import cv2
    import numpy as np
    frames, (fw, fh) = _sample_frames(path, 4, 640)
    if not len(frames):
        return None
    s = frames.shape[2] / fw
    x, y, w, h = (int(round(v * s)) for v in box)
    crops = [cv2.resize(cv2.cvtColor(f[y:y + max(2, h), x:x + max(2, w)], cv2.COLOR_BGR2GRAY), (size, size),
                        interpolation=cv2.INTER_AREA) for f in frames]
    return np.median(np.stack(crops), axis=0).astype(np.uint8)


def _iou_frac(a, b):
    """Frazione di `a` coperta da `b` (riquadri [x,y,w,h])."""
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return ix * iy / max(1, a[2] * a[3])


def _iou(a, b):
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    return inter / max(1, a[2] * a[3] + b[2] * b[3] - inter)


def _cam_cache_file(path, streamer, cfg, fw, fh):
    """<workspace>/cache/cam_<streamer>_<w>x<h>.json; workspace = cfg['cam_cache_dir'] o la cartella sopra 'clips/'."""
    if not streamer:
        return None
    d = (cfg or {}).get("cam_cache_dir")
    if d:
        d = Path(d)
    else:
        anc = [a for a in Path(os.path.abspath(path)).parents if a.name == "clips"]
        if not anc:
            return None
        d = anc[0].parent / "cache"
    s = re.sub(r"[^a-z0-9_-]+", "_", str(streamer).lower()).strip("._-")[:40] or "streamer"
    return d / f"cam_{s}_{fw}x{fh}.json"


def _cam_cache_valid(path, ent):
    """Il riquadro salvato per lo streamer va bene anche per questa clip? (controlli veloci, senza Claude)"""
    import numpy as np
    cam = ent.get("cam") or {}
    if cam.get("fc"):                    # volto/avatar visto da YuNet: deve esserci ancora li' (8 fotogrammi)
        cx, cy, fs = cam["fc"]
        hits, _, _ = _face_hits(path, 8)
        frames = {h[5] for h in hits if abs(h[0] + h[2] / 2 - cx) < 0.5 * fs and abs(h[1] + h[3] / 2 - cy) < 0.5 * fs}
        return len(frames) >= 3
    box = cam.get("box")
    if not box:
        return False
    if ent.get("thumb"):
        t = _box_thumb(path, box)
        if t is not None and float(np.abs(t.astype(np.float32) - np.array(ent["thumb"], np.float32)).mean()) < 22:
            return True
    b = _static_overlay(path)
    return bool(b) and _iou_frac(box, b) > 0.5


def forget_cam(streamer, path, cfg=None, keep=None):
    """Toglie il riquadro salvato per lo streamer (es. l'utente ha impostato a mano la webcam).
    keep: riquadro passato al render; se e' lo stesso della cache (es. il rimontaggio dopo il critico) la cache resta."""
    try:
        fw, fh = _dims(path)
        cf = _cam_cache_file(path, streamer, cfg, fw, fh)
        if cf and cf.exists():
            if keep is not None:
                try:
                    box = json.loads(cf.read_text()).get("box")
                    if box and [round(float(v)) for v in box] == [round(float(v)) for v in keep]:
                        return
                except (ValueError, TypeError, AttributeError):
                    pass
            cf.unlink()
            log.info("webcam cache of %s deleted (box set by hand)", streamer)
    except OSError:
        pass


def _side_read(path):
    p = Path(path)
    try:
        d = json.loads(p.with_name(p.name + ".cam.json").read_text(encoding="utf-8"))
        if d.get("key") == _file_key(path) and d.get("v") == CAM_SIDECAR_V:
            return d
    except (OSError, ValueError):
        pass
    return {}


def _side_write(path, **fields):
    p = Path(path)
    d = _side_read(path) or {"key": _file_key(path), "v": CAM_SIDECAR_V}
    d.update(fields)
    try:
        p.with_name(p.name + ".cam.json").write_text(json.dumps(d), encoding="utf-8")
    except OSError:
        pass


def _detect_cam(path, cfg):
    fw, fh = _dims(path)
    cam = None
    use_claude = cfg is not None and cfg.get("cam_detect_claude", True)
    face = _stable_face(path, small_only=True)
    if face:
        cx, cy, fs, _, _, _, med = face
        ext = _cam_extent(path, face, cfg)
        avatar = med < 0.8 and ext is not None and (ext[1] or ext[2] > 3.3)
        fc = [round(cx, 1), round(cy, 1), round(fs, 1)]
        if med < 0.8 and ext is None and use_claude:     # sembra disegnato ma la forma non si puo' misurare
            try:
                r = _claude_cam(path, cfg)
                if r and r.get("box") and r.get("kind") == "avatar":
                    x, y, w, h = r["box"]
                    cam = {"kind": "avatar", "face": False, "box": _clamp_box([x * fw, y * fh, w * fw, h * fh], fw, fh),
                           "score": round(med, 3), "fc": fc, "overlays": r.get("overlays") or []}
            except Exception as e:
                log.warning("webcam search with Claude failed (%s)", e)
        if cam is None:
            if ext:
                box = ext[0]
            else:
                bw, bh = min(fs * 3.0, fw), min(fs * 3.0 * 640 / 1080, fh)
                box = _clamp_box([cx - bw / 2, cy - bh * 0.45, bw, bh], fw, fh)
            cam = {"kind": "avatar" if avatar else "face", "face": not avatar, "box": box, "score": round(med, 3), "fc": fc}
        log.info("webcam: %s score=%.2f box=%s%s", cam["kind"], med, cam["box"],
                 f" (RVM extension, edge={ext[1]}, h/face={ext[2]:.1f})" if ext else "")
    elif use_claude:
        try:
            r = _claude_cam(path, cfg)
            if r and r.get("box"):
                x, y, w, h = r["box"]
                cam = {"kind": r["kind"], "face": False, "box": _clamp_box([x * fw, y * fh, w * fw, h * fh], fw, fh),
                       "overlays": r.get("overlays") or []}
            elif r and r.get("overlays"):
                _side_write(path, claude_overlays=r["overlays"])
        except Exception as e:
            log.warning("webcam search with Claude failed (%s)", e)
    if cam is None:
        b = _static_overlay(path)
        if b:
            cam = {"kind": "avatar", "face": False, "box": _clamp_box(b, fw, fh)}
    return cam


def find_cam(path, cfg=None, streamer=None):
    """Riquadro della webcam/avatar sulla sorgente:
    {'kind': 'face'|'avatar', 'box': [x,y,w,h] pixel, 'face': bool, 'score': YuNet, 'fc': [cx,cy,lato volto]} o None.
    Ordine: volto fisso (YuNet) + estensione RVM (avatar se il punteggio e' basso e la forma e' alta) -> Claude sui
    fotogrammi (se cfg lo permette) -> zona ferma sovrapposta al gioco.
    Cache: <video>.cam.json accanto al video e, con `streamer`, una per streamer+risoluzione (7 giorni, verificata)."""
    key = _file_key(path)
    if key in _cam_cache:
        return _cam_cache[key]
    d = _side_read(path)
    if "cam" in d:
        _cam_cache[key] = d["cam"]
        return d["cam"]
    fw, fh = _dims(path)
    cf = _cam_cache_file(path, streamer, cfg, fw, fh)
    cam, hit = None, False
    if cf:
        try:
            ent = json.loads(cf.read_text(encoding="utf-8"))
            if time.time() - float(ent.get("ts", 0)) < CAM_CACHE_TTL and ent.get("cam"):
                if _cam_cache_valid(path, ent):
                    cam, hit = ent["cam"], True
                    log.info("webcam of %s from the cache (%s %s)", streamer, cam.get("kind"), cam.get("box"))
                else:
                    log.info("webcam of %s: the cache no longer matches, looking for it again", streamer)
        except (OSError, ValueError):
            pass
    if not hit:
        cam = _detect_cam(path, cfg)
        if cf and cam and cam.get("box"):
            try:
                t = _box_thumb(path, cam["box"])
                cf.parent.mkdir(parents=True, exist_ok=True)
                cf.write_text(json.dumps({"box": cam["box"], "kind": cam["kind"], "score": cam.get("score"), "ts": time.time(),
                                          "cam": cam, "thumb": t.tolist() if t is not None else None}), encoding="utf-8")
            except OSError:
                pass
    _cam_cache[key] = cam
    _side_write(path, cam=cam)
    return cam


def _box_around(box, fw, fh, aspect, pad=0.06):
    """Riquadro con proporzioni `aspect` (w/h) che contiene `box` (con un po' di margine), dentro al fotogramma."""
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    w, h = w * (1 + pad), h * (1 + pad)
    if w / h > aspect:
        h = w / aspect
    else:
        w = h * aspect
    if w > fw:
        w, h = fw, fw / aspect
    if h > fh:
        h, w = fh, fh * aspect
    return _clamp_box([cx - w / 2, cy - h / 2, w, h], fw, fh)


def detect_facecam(path, info=None, big=False, cfg=None, streamer=None):
    """Cerca la webcam dello streamer (volto umano fisso o avatar). Ritorna (x,y,w,h) o None.
    big=True: accetta anche volti grandi e restituisce un riquadro 9:16 attorno al volto/avatar (stile reaction).
    cfg: se dato, quando non c'e' un volto umano chiede a Claude sui fotogrammi (risultato in cache per sorgente).
    streamer: abilita la cache del riquadro per streamer+risoluzione."""
    fw, fh = _dims(path)
    cam = None
    if big:
        face = _stable_face(path, small_only=False)
        if face and not _stable_face(path, small_only=True):
            cam = {"kind": "face"}                    # volto grande (IRL): niente webcam sopra al gioco da cercare
        else:
            cam = find_cam(path, cfg, streamer)
        if face and (cam is None or cam.get("kind") == "face"):
            cx, cy, fs = face[:3]
            # riquadro verticale 9:16 attorno al volto: testa e busto
            small = fs * fs < 0.06 * fw * fh      # webcam piccola sopra al gameplay: ritaglio stretto sulla testa
            bh = min(fh, fs * (3.2 if small else 6.5))
            bw = bh * 9 / 16
            if bw > fw:
                bw, bh = fw, fw * 16 / 9
            return _clamp_box([cx - bw / 2, cy - bh * 0.3, bw, bh], fw, fh)
    else:
        cam = find_cam(path, cfg, streamer)
        if cam and cam.get("kind") == "face" and cam.get("face", True):
            if cam.get("box"):
                return _clamp_box(cam["box"], fw, fh)      # webcam umana con spalle e cuffie (estensione RVM)
            face = _stable_face(path, small_only=True)
            if not face:
                return None
            cx, cy, fs = face[:3]
            bw, bh = min(fs * 3.0, fw), min(fs * 3.0 * 640 / 1080, fh)
            return _clamp_box([cx - bw / 2, cy - bh * 0.45, bw, bh], fw, fh)
    if not cam or not cam.get("box"):
        return None
    x, y, w, h = cam["box"]
    if big:
        if w * h < (0.01 if cam.get("kind") == "avatar" else 0.03) * fw * fh:
            return None
        return _box_around(cam["box"], fw, fh, 9 / 16)
    if w * h > 0.35 * fw * fh:           # troppo grande per essere una webcam sopra al gioco
        return None
    return _clamp_box(cam["box"], fw, fh)


def face_point(path, box):
    """Centro del volto dentro il riquadro `box` (coordinate 0-1 del riquadro), per mirare lo zoom."""
    face = _stable_face(path, small_only=False) or _stable_face(path, small_only=True)
    if not face or not box:
        return 0.5, 0.4
    cx, cy = face[0], face[1]
    x, y, w, h = box
    return min(0.8, max(0.2, (cx - x) / max(1, w))), min(0.8, max(0.2, (cy - y) / max(1, h)))

# ---------------------------------------------------------------- grafiche della diretta (sub goal, alert, loghi)

OV_W, OV_H = 480, 270


def find_overlays(path, cam_box=None, samples=32):
    """Grafiche fisse sopra al gioco (sub goal, alert, loghi, scritte): bordi che restano nello stesso pixel su quasi tutti
    i fotogrammi mentre il gioco si muove. -> [{'box': [x,y,w,h] pixel sorgente, 'edge', 'std'}] (vuota se la scena e'
    quasi ferma e non si distingue cosa e' sovrapposto)."""
    import cv2
    import numpy as np
    g8, (fw, fh) = _sample_frames(path, samples, (OV_W, OV_H), gray=True)
    if len(g8) < 8:
        return []
    g = g8.astype(np.float32)
    sd = g.std(axis=0)
    static = sd < 6
    if static.mean() > 0.5:
        return []
    k3 = np.ones((3, 3), np.uint8)
    persist = np.mean([cv2.dilate((cv2.Canny(x, 60, 160) > 0).astype(np.uint8), k3) for x in g8], axis=0)
    mean = g.mean(axis=0)
    seed = (persist > 0.9) & static                   # testo/bordi di una grafica
    panel = static & (mean > 40)                      # sfondo chiaro e fermo del riquadro (es. barra del sub goal)
    near = cv2.dilate(seed.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    m = (seed | (panel & near)).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 7)))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, k3)
    k, lab, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    sx, sy = fw / OV_W, fh / OV_H
    out = []
    for j in range(1, k):
        x, y, w, h, area = stats[j]
        if w < 12 or h < 6 or area < 60 or w * h > 0.25 * OV_W * OV_H:
            continue
        sel = lab == j
        edens = float(seed[sel].mean())
        if edens < 0.08:
            continue
        b = [int(x * sx), int(y * sy), int(w * sx), int(h * sy)]
        if cam_box and _iou_frac(b, cam_box) > 0.5:
            continue
        out.append({"box": b, "edge": round(edens, 2), "std": round(float(sd[sel].mean()), 2)})
    return out


def get_overlays(path, cam=None):
    """find_overlays con cache nel .cam.json, unite alle grafiche viste da Claude nella ricerca della webcam (se c'e' stata).
    cam: il dizionario di find_cam (o None)."""
    d = _side_read(path)
    if "overlays" in d:
        return d["overlays"]
    fw, fh = _dims(path)
    cam_box = (cam or {}).get("box")
    try:
        res = [dict(o, kind="other", src="cv") for o in find_overlays(path, cam_box)]
    except Exception as e:
        log.warning("search for stream graphics failed (%s)", e)
        return []
    for o in ((cam or {}).get("overlays") or d.get("claude_overlays") or []):
        x, y, w, h = o["box"]
        b = _clamp_box([x * fw, y * fh, w * fw, h * fh], fw, fh, min_side=8)
        if cam_box and _iou_frac(b, cam_box) > 0.5:
            continue
        m = next((r for r in res if _iou(r["box"], b) > 0.3), None)
        if m:
            m["kind"] = o.get("kind", "other")
        elif o.get("kind") in ("sub_goal", "logo", "watermark"):     # grafiche fisse: Claude da solo basta
            res.append({"box": b, "kind": o["kind"], "src": "claude"})
    _side_write(path, overlays=res)
    if res:
        log.info("stream graphics: %s", [(r["kind"], r["box"]) for r in res])
    return res


def overlay_trim(overlays, iw, ih, view_w, x_range=None, cam=None, band=0.25, max_trim=0.2, pad=6):
    """Righe da tagliare in alto/in basso perche' le grafiche nelle fasce `band` non entrino nella finestra mostrata.
    view_w: larghezza della finestra sulla sorgente prima del taglio; x_range: (min, max) del bordo sinistro se la finestra
    si sposta (default centrata). Se servirebbe piu' di `max_trim` dell'altezza tiene solo il taglio maggiore.
    -> (top, bot, rest): rest = grafiche che restano visibili a meta' altezza (o non tagliate)."""
    x0 = (iw - view_w) / 2
    lo, hi = x_range or (x0, x0)
    tops, bots, rest = [], [], []
    for o in overlays or []:
        b = o["box"] if isinstance(o, dict) else o
        x, y, w, h = b
        if cam and _iou_frac(b, cam) > 0.5:
            continue
        if x + w <= lo or x >= hi + view_w:          # mai dentro alla finestra
            continue
        if y + h <= ih * band:
            tops.append(b)
        elif y >= ih * (1 - band):
            bots.append(b)
        else:
            rest.append(b)
    top = max((b[1] + b[3] + pad for b in tops), default=0)
    bot = max((ih - b[1] + pad for b in bots), default=0)
    if top + bot > ih * max_trim:
        if max(top, bot) > ih * max_trim:
            return 0, 0, rest + tops + bots
        if top >= bot:
            rest, bot = rest + bots, 0
        else:
            rest, top = rest + tops, 0
    return int(top) // 2 * 2, int(bot) // 2 * 2, rest


def detect_burned_subs(path, samples=12):
    """Sottotitoli gia' impressi nel video sorgente: tanti bordi orizzontali nella fascia in basso al centro."""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(str(path))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    votes = tot = 0
    for i in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * (i + 0.5) / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        g = cv2.cvtColor(cv2.resize(frame, (640, 360)), cv2.COLOR_BGR2GRAY)
        e = cv2.Canny(g, 120, 240) > 0
        low = e[int(360 * 0.80):int(360 * 0.95), int(640 * 0.2):int(640 * 0.8)].mean()
        mid = e[int(360 * 0.40):int(360 * 0.55), int(640 * 0.2):int(640 * 0.8)].mean()
        tot += 1
        votes += low > 0.07 and low > 2.0 * mid
    cap.release()
    return bool(tot > 0 and votes >= tot * 0.5)


def motion_track(path, segs, step=0.25):
    """Centro orizzontale del movimento (0-1) campionato ogni `step` s sul tempo del video montato, smussato.
    Serve a far seguire l'azione al ritaglio verticale e a mirare gli zoom sul gameplay."""
    import numpy as np
    sw, sh = 160, 90
    out = []
    t_out = 0.0
    for a, b in segs:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.3f}", "-i", str(path), "-t", f"{b - a:.3f}",
                              "-vf", f"fps={1 / step},scale={sw}:{sh},format=gray", "-f", "rawvideo", "-"],
                             capture_output=True).stdout
        fr = np.frombuffer(raw, np.uint8)[: len(raw) // (sw * sh) * sw * sh].reshape(-1, sh, sw).astype(np.int16)
        prev = None
        for k in range(len(fr)):
            cx = None
            if prev is not None:
                d = np.abs(fr[k] - prev)
                d[: int(sh * 0.1)] = 0                         # bussola / nomi in alto
                d[int(sh * 0.7):, : int(sw * 0.25)] = 0          # minimappa in basso a sinistra
                d[int(sh * 0.75):, int(sw * 0.8):] = 0           # telefono / tachimetro in basso a destra
                m = (d > 22).astype(np.float32)
                if m.mean() > 0.004:
                    col = m.sum(axis=0)
                    cx = float((col * np.arange(sw)).sum() / col.sum()) / sw
            prev = fr[k]
            out.append([t_out + k * step, cx])
        t_out += b - a
    if not out:
        return [[0.0, 0.5]]
    last = 0.5
    for p in out:                      # buchi (niente movimento): tiene l'ultimo valore
        p[1] = last = p[1] if p[1] is not None else last
    xs = np.array([p[1] for p in out])
    k = max(1, int(1.6 / step))        # media mobile di ~1.6 s, poi limite di velocita'
    xs = np.convolve(np.pad(xs, (k, k), mode="edge"), np.ones(2 * k + 1) / (2 * k + 1), mode="same")[k:-k]
    xs = 0.5 + np.clip(xs - 0.5, -0.3, 0.3)
    for i in range(1, len(xs)):
        xs[i] = xs[i - 1] + max(-0.03, min(0.03, xs[i] - xs[i - 1]))
    return [[p[0], float(x)] for p, x in zip(out, xs)]


def _track_at(track, t):
    for (t0, x0), (t1, x1) in zip(track, track[1:]):
        if t0 <= t <= t1:
            return x0 + (x1 - x0) * (t - t0) / max(1e-6, t1 - t0)
    return track[-1][1] if t > track[-1][0] else track[0][1]


def _pw_linear(points, var="t"):
    """Espressione ffmpeg lineare a tratti dai punti [(t, valore)] (somma di tratti, niente if annidati)."""
    pts = [(round(t, 2), round(v, 1)) for t, v in points]
    pts = [p for i, p in enumerate(pts) if i == 0 or p[0] > pts[i - 1][0]]
    if len(pts) == 1:
        return f"{pts[0][1]}"
    terms = [f"lt({var},{pts[1][0]})*{pts[0][1]}"]
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        terms.append(f"between({var},{t0},{t1 - 0.0001:.4f})*({v0}+{(v1 - v0) / (t1 - t0):.3f}*({var}-{t0}))")
    terms.append(f"gte({var},{pts[-1][0]})*{pts[-1][1]}")
    return "+".join(terms)

# ---------------------------------------------------------------- grafica (titolo e sottotitoli)

def _font(size):
    local = os.environ.get("LOCALAPPDATA", "")
    for p in (str(Path(__file__).parent / "fonts" / "Montserrat-Black.ttf"),
              "~/Library/Fonts/Montserrat-Black.ttf", "/System/Library/Fonts/Supplemental/Arial Black.ttf",
              os.path.join(local, "Microsoft/Windows/Fonts/Montserrat-Black.ttf"),
              "C:/Windows/Fonts/Montserrat-Black.ttf", "C:/Windows/Fonts/ariblk.ttf"):
        p = os.path.expanduser(p)
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def _strip_emoji(s):
    return "".join(ch for ch in s if ord(ch) < 0x2190 or 0x2E80 <= ord(ch) < 0x1F000).strip()


def _wrap(draw, text, font, maxw):
    lines, cur = [], ""
    for word in text.split():
        t = (cur + " " + word).strip()
        if draw.textlength(t, font=font) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


# parole "deboli": non chiudono un gruppo di sottotitoli ne' una riga del titolo, e non si evidenziano
WEAK = {"THE", "A", "AN", "AND", "OR", "BUT", "OF", "TO", "IN", "ON", "AT", "FOR", "WITH", "FROM", "MY", "YOUR", "HIS",
        "HER", "THEIR", "OUR", "IF", "IL", "LA", "LO", "LE", "GLI", "UN", "UNA", "UNO", "DI", "DA", "CON", "PER", "SU",
        "MA", "CHE", "E", "È", "DEL", "DELLA", "AL", "ALLA", "NEL"}


def _weak(word):
    return re.sub(r"[^\w]", "", str(word)).upper() in WEAK


def _balanced(words, width_fn, maxw, nlines):
    """Righe bilanciate: il numero di righe e' quello del ritorno a capo normale, poi si prova ogni punto di taglio
    e vince quello con la riga piu' larga piu' stretta (a parita', riga sopra piu' lunga). Una riga che finisce
    su una parola debole costa il 15% in piu'. words: lista di elementi; width_fn(lista) -> larghezza."""
    n = len(words)
    if nlines <= 1 or n < 2:
        return [list(words)]
    nlines = min(nlines, n, 3)

    def cost(lines):
        c = 0.0
        for k, ln in enumerate(lines):
            w = width_fn(ln)
            if w > maxw and len(ln) > 1:
                return None
            if k < len(lines) - 1 and _weak(ln[-1] if isinstance(ln[-1], str) else ln[-1][0]):
                w *= 1.15
            c = max(c, w)
        return c, -width_fn(lines[0])
    best = None
    cuts = ([(i,) for i in range(1, n)] if nlines == 2 else
            [(i, j) for i in range(1, n - 1) for j in range(i + 1, n)])
    for cut in cuts:
        b = (0, *cut, n)
        lines = [list(words[b[k]:b[k + 1]]) for k in range(len(b) - 1)]
        c = cost(lines)
        if c is not None and (best is None or c < best[0]):
            best = (c, lines)
    return best[1] if best else [list(words)]


TITLE_MAXW = COL_W - 70         # testo del riquadro del titolo: col margine del box (70) resta nella colonna sicura


def title_layout(d, title, maxw=TITLE_MAXW, size=68, min_size=20, max_lines=2):
    """(size, font, righe) del titolo: si rimpicciolisce finche' sta in `max_lines` righe bilanciate larghe al piu'
    `maxw` (anche una parola sola lunghissima), senza mai spezzare parole. Sotto `min_size` tiene le righe che servono."""
    words = title.split()
    while True:
        font = _font(size)
        n = len(_wrap(d, title, font, maxw))
        lines = ([" ".join(l) for l in _balanced(words, lambda ws: d.textlength(" ".join(ws), font=font), maxw, n)]
                 if n > 1 else [title])
        if (len(lines) <= max_lines and max(d.textlength(l, font=font) for l in lines) <= maxw) or size <= min_size:
            return size, font, lines
        size -= 2


def make_title_png(title, out):
    title = " ".join(_strip_emoji(title).split())
    if not title:                         # niente titolo: nessun riquadro bianco vuoto
        Image.new("RGBA", (W, 2), (0, 0, 0, 0)).save(out)
        return 2
    img = Image.new("RGBA", (W, 420), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size, font, lines = title_layout(d, title)
    lh = int(size * 1.18)
    bw = max(d.textlength(l, font=font) for l in lines) + 70
    bh = lh * len(lines) + 46
    x0, y0 = COL_CX - bw / 2, 10          # sull'asse della colonna sicura, come webcam, gioco e sottotitoli
    d.rounded_rectangle([x0, y0, x0 + bw, y0 + bh], radius=26, fill=(255, 255, 255, 255))
    for i, l in enumerate(lines):
        tw = d.textlength(l, font=font)
        d.text((COL_CX - tw / 2, y0 + 20 + i * lh), l, font=font, fill=(10, 10, 10, 255))
    img = img.crop((0, 0, W, int(y0 + bh + 10)))
    img.save(out)
    return img.size[1]


def _caption_groups(words):
    """Gruppi di 1-3 parole: sul parlato veloce al massimo 2. Un gruppo non mescola narratore e streamer ne' due voci
    diverse, e non finisce su una parola debole ('JUST RELAX AND') se puo' passarla al gruppo dopo."""
    groups, cur = [], []
    for w in words:
        txt = " ".join(x["w"] for x in cur + [w])
        fast = len(cur) >= 1 and (w["e"] - cur[0]["s"]) / (len(cur) + 1) < 0.24
        if cur and (len(cur) >= (2 if fast else 3) or len(txt) > 18 or w["s"] - cur[-1]["e"] > 0.3
                    or re.search(r"[.!?,]$", cur[-1]["w"]) or bool(w.get("voice")) != bool(cur[-1].get("voice"))
                    or w.get("spk", 0) != cur[-1].get("spk", 0)):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    for g, nxt in zip(groups, groups[1:]):
        if (len(g) > 1 and _weak(g[-1]["w"]) and nxt[0]["s"] - g[-1]["e"] < 0.3 and len(nxt) < 3
                and len(" ".join(x["w"] for x in [g[-1]] + nxt)) <= 18
                and bool(g[-1].get("voice")) == bool(nxt[0].get("voice")) and g[-1].get("spk", 0) == nxt[0].get("spk", 0)):
            nxt.insert(0, g.pop())
    return groups


def _clean_word(w):
    return re.sub(r"[^\w'’!?%$#-]", "", w).strip("'’-").upper() or w.upper()


def _emph_key(w):
    return re.sub(r"[^\w]", "", str(w)).upper()


def emphasis_set(plan, words):
    """Parole chiave da evidenziare: quelle del piano, altrimenti numeri/soldi ed esclamazioni (al massimo 1 ogni ~6 s)."""
    keys = {k for k in (_emph_key(x) for e in (plan.get("emphasis") or []) for x in str(e).split())
            if len(k) >= 3 and k not in WEAK}
    if keys:
        return keys
    auto, last = set(), -9.0
    for w in words:
        raw = w["w"]
        k = _emph_key(raw)
        if len(k) >= 2 and (re.search(r"\d|\$|%", raw) or raw.endswith("!")) and w["s"] - last > 6:
            auto.add(k)
            last = w["s"]
    return auto


def output_words(words, segs, voice_windows):
    """Parole del parlato originale riportate sul tempo del video montato, tolte quelle coperte dalla voce narrante.
    Con la timeline (pezzi) una parola compare in ogni pezzo che la mostra a velocita' normale (apertura e tratto),
    non nel ralenti."""
    out = []
    if segs and isinstance(segs[0], dict):
        for o0, o1, p in tl_spans(segs):
            if p["kind"] not in ("seg", "cold"):
                continue
            for w in words:
                if not p["a"] <= w["s"] <= p["b"]:
                    continue
                # parola proprio sul punto in cui un tratto e' spezzato (fermo immagine, replay): una volta sola, nel
                # pezzo che comincia li' (prima compariva due volte, la prima sopra il fermo immagine)
                if w["s"] >= p["b"] and any(q is not p and q["kind"] == "seg" and q["a"] <= w["s"] < q["b"] for q in segs):
                    continue
                s = o0 + w["s"] - p["a"]
                e = o0 + min(w["e"], w["s"] + 1.2, p["b"]) - p["a"]
                e = e if e > s else s + 0.25
                if any(a - 0.1 <= s <= b for a, b in voice_windows):
                    continue
                out.append({"w": _clean_word(w["w"]), "s": s, "e": e, "voice": False, "spk": int(w.get("spk", 0) or 0)})
        return sorted(out, key=lambda w: w["s"])
    for w in words:
        s, e = map_time(w["s"], segs), map_time(min(w["e"], w["s"] + 1.2), segs)
        if s is None:
            continue
        e = e if e is not None and e > s else s + 0.25
        if any(a - 0.1 <= s <= b for a, b in voice_windows):
            continue
        out.append({"w": _clean_word(w["w"]), "s": s, "e": e, "voice": False, "spk": int(w.get("spk", 0) or 0)})
    return out


def _key(w):
    return re.sub(r"[^\w]", "", str(w)).lower()


def clean_caption_words(words, stutter_gap=0.5):
    """Parole intere per i sottotitoli, su copie: i pezzi di parola di whisper si riattaccano ("d" + "'ao" -> "d'ao",
    "short" + "-time"), la punteggiatura sola va sulla parola prima, e le ripetizioni di balbettio ("è è",
    "no no no no") restano una parola sola che dura quanto tutte. Idempotente."""
    out = []
    for w in words:
        t = str(w.get("w", "")).strip()
        if not t:
            continue
        if out:
            prev = out[-1]
            close = w["s"] - prev["e"] < 0.3
            if close and (t[0] in "'’-" or not re.search(r"\w", t) or prev["w"][-1] in "'’-"):
                prev["w"] += t
                prev["e"] = max(prev["e"], w["e"])
                continue
            k = _key(t)
            if k and k == _key(prev["w"]) and w["s"] - prev["e"] < stutter_gap:
                prev["e"] = max(prev["e"], w["e"])
                if re.search(r"[.!?,]$", t) and not re.search(r"[.!?,]$", prev["w"]):
                    prev["w"] += t[-1]
                continue
        out.append({**w, "w": t})
    return out


# ---------------------------------------------------------------- chi parla (streamer contro gli altri personaggi)

VOICE_VENV = Path(__file__).resolve().parent.parent / ".venv-voice"


def _voice_python():
    for p in (VOICE_VENV / "bin" / "python", VOICE_VENV / "Scripts" / "python.exe"):
        if p.exists():
            return p
    return None


def speech_runs(words, gap=0.35, maxlen=2.5):
    """Indici [(i0, i1)] di tratti di parlato continuo: si spezza a pause >= gap s, su punteggiatura o oltre maxlen s.
    Tratti corti (2.5 s): whisper.cpp da' parole attaccate senza pause, e un cambio di voce a meta' tratto si perderebbe."""
    out, i0 = [], 0
    for i in range(1, len(words) + 1):
        if i == len(words) or (words[i]["s"] - words[i - 1]["e"] >= gap or re.search(r"[.!?,;:]$", words[i - 1]["w"])
                               or words[i]["e"] - words[i0]["s"] > maxlen):
            out.append((i0, i))
            i0 = i
    return [r for r in out if r[1] > r[0]]


SPK_VERSION = 2                 # cache .spk.json: le vecchie (fino a 4 voci, senza controllo di affidabilita') si rifanno


def _spk_profile_file(raw, streamer, cfg):
    """<workspace>/cache/voice_<streamer>.json: impronta vocale dello streamer, accumulata clip dopo clip."""
    if not streamer:
        return None
    d = (cfg or {}).get("cam_cache_dir")
    if d:
        d = Path(d)
    else:
        anc = [a for a in Path(os.path.abspath(raw)).parents if a.name == "clips"]
        if not anc:
            return None
        d = anc[0].parent / "cache"
    s = re.sub(r"[^a-z0-9_-]+", "_", str(streamer).lower()).strip("._-")[:40] or "streamer"
    return d / f"voice_{s}.json"


def _spk_profile_update(pf, res):
    """Media pesata (per secondi di parlato, al massimo 120 s di storia) dell'impronta dello streamer."""
    import numpy as np
    emb, m = res.get("streamer_emb"), float(res.get("streamer_mass") or 0)
    if not pf or not emb or m < 4.0:
        return
    try:
        old = json.loads(pf.read_text(encoding="utf-8"))
        w0 = min(120.0, float(old.get("secs", 0)))
        v = np.asarray(old["emb"], dtype=np.float64) * w0 + np.asarray(emb, dtype=np.float64) * m
    except (OSError, ValueError, KeyError, TypeError):
        w0, v = 0.0, np.asarray(emb, dtype=np.float64) * m
    v = v / (np.linalg.norm(v) + 1e-9)
    try:
        pf.parent.mkdir(parents=True, exist_ok=True)
        pf.write_text(json.dumps({"emb": [round(float(x), 5) for x in v], "secs": round(w0 + m, 1),
                                  "updated": int(time.time())}), encoding="utf-8")
    except OSError:
        pass


def subtitle_runs(raw, times, thr=8e-4, keep_always=False):
    """Per ogni istante: c'e' un sottotitolo del gioco sullo schermo (testo bianco con bordo scuro nella fascia bassa)?
    Le scritte fisse (HUD, loghi: bianche in >80% dei fotogrammi) non contano. Se il testo c'e' quasi sempre (>90%,
    es. sottotitoli automatici dello streamer stesso) il segnale non serve: None. Misurato su GTA 6 (peanut 279/1008):
    battute sottotitolate 8-70 x1e-4, senza 0-2. keep_always=True: la lista anche se il testo c'e' quasi sempre."""
    import cv2
    import numpy as np
    if len(times) < 3:
        return None
    cap = cv2.VideoCapture(str(raw))
    ms = []
    for t in times:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000)
        ok, f = cap.read()
        if not ok:
            ms.append(None)
            continue
        f = cv2.resize(f, (1280, 720))
        band = f[int(720 * 0.76):int(720 * 0.97), int(1280 * 0.15):int(1280 * 0.85)]
        hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
        white = (hsv[..., 2] > 200) & (hsv[..., 1] < 50)
        dark = cv2.dilate((cv2.cvtColor(band, cv2.COLOR_BGR2GRAY) < 90).astype(np.uint8), np.ones((3, 3))) > 0
        ms.append(white & dark)
    cap.release()
    ok_ = [m for m in ms if m is not None]
    if len(ok_) < 3:
        return None
    static = np.mean(ok_, axis=0) > 0.8
    on = [m is not None and float((m & ~static).mean()) >= thr for m in ms]
    return None if sum(on) > 0.9 * len(on) and not keep_always else on


def speaker_tags(raw, words, cfg=None, timeout=240, streamer=None):
    """Chi parla, per ogni parola del parlato: 0 = streamer, 1 = un'altra voce (altri giocatori/personaggi).
    Impronte vocali di Chatterbox nel venv .venv-voice (engine/diarize.py), due gruppi: lo streamer e' quello simile
    alla sua impronta salvata (cache/voice_<streamer>.json), se no il piu' forte (microfono) o chi parla di piu'.
    Le battute con un sottotitolo del gioco sullo schermo sono sempre "altre voci" (giochi con storia, es. GTA 6).
    Risultato in cache accanto al raw (raw.mp4.spk.json). Venv mancante, errore o separazione poco affidabile:
    tutti 0 (un solo colore)."""
    words = [w for w in words if w.get("w")]
    if not words or (cfg or {}).get("diarize", True) is False:
        return [0] * len(words)
    runs = speech_runs(words)
    segs = [[round(words[a]["s"], 3), round(words[b - 1]["e"], 3)] for a, b in runs]

    def expand(labels):
        return [int(labels[k]) for k, (a, b) in enumerate(runs) for _ in range(a, b)]
    cache = Path(str(raw) + ".spk.json")
    try:
        c = json.loads(cache.read_text(encoding="utf-8"))
        if c.get("v") == SPK_VERSION and c.get("segs") == segs and len(c.get("labels", [])) == len(segs):
            return expand(c["labels"])
    except (OSError, ValueError, AttributeError):
        pass
    py = _voice_python()
    if not py:
        log.info("who is speaking: .venv-voice not found, a single colour for the captions")
        return [0] * len(words)
    pf = _spk_profile_file(raw, streamer, cfg)
    ref = None
    try:
        ref = json.loads(pf.read_text(encoding="utf-8"))["emb"] if pf else None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    subs = None
    if (cfg or {}).get("diarize_subs", True):
        try:
            subs = subtitle_runs(raw, [(a + b) / 2 for a, b in segs])
        except Exception as e:
            log.warning("who is speaking: caption check failed (%s)", e)
    tmp = Path(tempfile.mkdtemp(prefix="spk_"))
    try:
        wav = tmp / "a.wav"
        run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}     # CREATE_NO_WINDOW
        t0 = time.time()
        r = subprocess.run([str(py), str(Path(__file__).parent / "diarize.py")],
                           input=json.dumps({"wav": str(wav), "segs": segs, "ref": ref, "subs": subs}),
                           capture_output=True, text=True, timeout=timeout, **kw)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-400:])
        res = json.loads(r.stdout.strip().splitlines()[-1])
        labels = [1 if int(x) > 0 else 0 for x in res["labels"]]
        if len(labels) != len(segs):
            raise RuntimeError("wrong number of labels")
        why = res.get("uncertain")
        log.info("who is speaking: %d groups over %d segments, streamer by %s, other voices %.1f s%s (%.1f s)",
                 res.get("n_spk", 1), len(segs), res.get("how"),
                 sum(e - s for (s, e), l in zip(segs, labels) if l), f", a single colour: {why}" if why else "",
                 time.time() - t0)
        if why:
            labels = [0] * len(segs)
        # l'impronta si aggiorna solo se lo streamer e' stato riconosciuto da lei, o se non c'era ancora
        if (ref is None or str(res.get("how")).startswith("ref")) and why in (None, "altre voci quasi assenti"):
            _spk_profile_update(pf, res)
        try:
            cache.write_text(json.dumps({"v": SPK_VERSION, "segs": segs, "labels": labels, "n_spk": res.get("n_spk"),
                                         "how": res.get("how"), "uncertain": why}), encoding="utf-8")
        except OSError:
            pass
        return expand(labels)
    except Exception as e:
        log.warning("who is speaking: voice separation failed (%s), a single colour", e)
        return [0] * len(words)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


ACCENT = (255, 214, 0)          # parole chiave
POP_STEPS = (1.25, 1.1)         # fotogrammi di "pop" prima della dimensione normale
FRAME = 1.0 / FPS
CAP_MAXW = TEXT_W               # larghezza massima delle scritte: fuori dalla colonna di pulsanti a destra
CAP_CX = COL_CX                 # sull'asse della colonna sicura, un po' a sinistra, per lo stesso motivo
# colore di chi parla: giallo lo streamer, ciano tutte le altre voci (altri giocatori/personaggi); narratore bianco
SPK_COLORS = [(255, 230, 0), (0, 229, 255)]
VOICE_COLOR = (255, 255, 255)
WORD_SIZE = 124                 # una parola alla volta: enorme, contorno spesso e tondo
WORD_STROKE = 13


def _spk_color(w):
    return VOICE_COLOR if w.get("voice") else SPK_COLORS[1 if int(w.get("spk", 0) or 0) > 0 else 0]


def _mark_emphasis(words, emphasis, max_hits=2):
    """em=True solo sulle prime `max_hits` occorrenze di ogni parola chiave (niente muri di parole evidenziate)."""
    seen = {}
    for w in words:
        k = _emph_key(w["w"])
        hit = bool(emphasis) and k in emphasis and seen.get(k, 0) < max_hits
        if hit:
            seen[k] = seen.get(k, 0) + 1
        w["em"] = hit
    return words


CAPTION_ANIMS = ("pop", "none")    # cfg/overrides "caption_anim": "pop" (predefinito, come sempre) o "none" (senza pop)


def make_caption_track(out_words, total, tmp, style="story", emphasis=None, mode="word", anim="pop"):
    """Immagini trasparenti + file ffconcat con le durate. out_words e' gia' sul tempo del video finale.
    mode 'word' (predefinito, entrambi gli stili): una parola alla volta, enorme, colorata secondo chi parla, entra con
    un 'pop' (2 fotogrammi piu' grandi). mode 'group': gruppi di 1-3 parole, la parola attiva colorata e col pop.
    anim 'none': niente fotogrammi del pop, ogni parola compare gia' alla sua dimensione (stesse posizioni e tempi).
    Le parole chiave (prime 2 occorrenze) sono un po' piu' grandi, sempre nel colore di chi parla."""
    emphasis = emphasis or set()
    out_words = _mark_emphasis([dict(w) for w in sorted(out_words, key=lambda w: w["s"])], emphasis)
    blank = tmp / "blank.png"
    Image.new("RGBA", (W, 260), (0, 0, 0, 0)).save(blank)
    entries, t, n = [], 0.0, 0
    word_mode = mode != "group" or style == "reaction"
    groups = [[w] for w in out_words] if word_mode else _caption_groups(out_words)
    flat = [w for g in groups for w in g]
    k_flat = 0
    for gi, g in enumerate(groups):
        for i, w in enumerate(g):
            nxt = flat[k_flat + 1] if k_flat + 1 < len(flat) else None
            k_flat += 1
            start = max(w["s"], t)
            if word_mode:
                end = max(w["e"], w["s"] + 0.2)
                if nxt is not None:
                    if nxt["s"] - end < 0.25:          # pausa minima: la parola resta fino alla prossima, niente sfarfallio
                        end = nxt["s"]
                    end = min(end, max(nxt["s"], start + 0.12))
            else:
                end = g[i + 1]["s"] if i + 1 < len(g) else max(w["e"], w["s"] + 0.2)
            if end - start < 0.04:
                continue
            if start > t + 0.01:
                entries.append((blank, start - t))
            pops = POP_STEPS if word_mode else (1.08, 1.03)   # nel gruppo il pop e' piu' piccolo: non tocca le vicine
            if anim == "none":
                pops = ()
            steps = [s for s in pops if end - start > (len(pops) + 1.5) * FRAME]
            for k, sc in enumerate(steps + [1.0]):
                n += 1
                p = tmp / f"cap_{n:05d}.png"
                if word_mode:
                    _draw_word(w["w"], _spk_color(w), p, size=int(WORD_SIZE * (1.15 if w.get("em") else 1.0)), scale=sc)
                else:
                    _draw_caption(g, i, p, scale=sc, emphasis=emphasis)
                dur = FRAME if sc != 1.0 else end - start - FRAME * len(steps)
                entries.append((p, dur))
            t = end
    if t < total or not entries:
        entries.append((blank, max(0.1, total - t)))
    lst = tmp / "captions.ffconcat"
    with open(lst, "w", encoding="utf-8") as f:
        f.write("ffconcat version 1.0\n")
        for p, dur in entries:
            f.write(f"file '{Path(p).as_posix()}'\nduration {dur:.4f}\n")
        f.write(f"file '{Path(entries[-1][0]).as_posix()}'\n")
    return lst


def _draw_caption(group, active, out, scale=1.0, emphasis=()):
    """Gruppo di parole: la parola attiva ha il colore di chi parla (bianco pieno se e' il narratore) e fa il 'pop',
    le altre sono bianche (grigio chiaro per il narratore); le parole chiave sono un po' piu' grandi e restano nel
    colore di chi parla. Le posizioni restano quelle a dimensione normale."""
    img = Image.new("RGBA", (W, 260), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = 88
    while True:
        sizes = [int(size * (1.15 if w.get("em") else 1.0)) for w in group]
        fonts = [_font(s) for s in sizes]
        space = d.textlength(" ", font=_font(size)) * 1.6
        widths = [d.textlength(w["w"], font=f) for w, f in zip(group, fonts)]
        total = sum(widths) + space * (len(group) - 1)
        if total <= CAP_MAXW or size <= 48:
            break
        size -= 4
    stroke = 12
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    x = CAP_CX - total / 2
    for i, w in enumerate(group):
        if i == active or w.get("em"):
            color = (*_spk_color(w), 255)
        else:
            color = (215, 215, 215, 255) if w.get("voice") else (255, 255, 255, 255)
        fs = sizes[i]
        cxw = x + widths[i] / 2
        sc = scale if i == active else 1.0
        f = _font(int(fs * sc)) if sc != 1.0 else fonts[i]
        pos = (cxw, 130 - (6 if i == active else 0))
        sw_ = int(round(stroke * sc))
        sd.text((pos[0], pos[1] + 7), w["w"], font=f, anchor="mm", fill=(0, 0, 0, 150), stroke_width=sw_,
                stroke_fill=(0, 0, 0, 150))
        d.text(pos, w["w"], font=f, anchor="mm", fill=color, stroke_width=sw_, stroke_fill=(0, 0, 0, 255))
        x += widths[i] + space
    _with_shadow(img, shadow).save(out)


def _with_shadow(img, shadow):
    from PIL import ImageFilter
    base = shadow.filter(ImageFilter.GaussianBlur(5))
    base.alpha_composite(img)
    return base


def _word_box(d, text, size, sw):
    l, t, r, b = d.textbbox((0, 0), text, font=_font(size), anchor="mm", stroke_width=sw)
    return r - l, b - t


def _fit_word(d, text, size, stroke, maxw, maxh):
    """(dimensione, contorno) piu' grandi, fino a `size`, con cui la parola col contorno sta in maxw x maxh."""
    size = max(12, int(size))
    ratio = stroke / size
    while True:
        sw = max(3, int(round(size * ratio)))
        w, h = _word_box(d, text, size, sw)
        if (w <= maxw and h <= maxh) or size <= 12:
            return size, sw
        size = max(12, min(size - 2, int(size * min(maxw / max(1, w), maxh / max(1, h)))))


def _draw_word(text, color, out, size=WORD_SIZE, scale=1.0, stroke=WORD_STROKE):
    """Una parola enorme al centro: Montserrat Black, contorno nero spesso e tondo, ombra morbida sotto.
    scale > 1 = fotogrammi del 'pop' (si ingrandisce anche il contorno)."""
    img = Image.new("RGBA", (W, 260), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # parola lunga: si rimpicciolisce (anche il contorno) finche' il disegno vero, contorno compreso, sta in
    # CAP_MAXW x 240; il pop si ingrandisce solo fin dove resta dentro
    size, sw_ = _fit_word(d, text, int(size * max(1.0, scale)), stroke * max(1.0, scale), CAP_MAXW, 240)
    font = _font(size)
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).text((CAP_CX, 130 + 8), text, font=font, anchor="mm", fill=(0, 0, 0, 160),
                                stroke_width=sw_, stroke_fill=(0, 0, 0, 160))
    d.text((CAP_CX, 130), text, font=font, anchor="mm", fill=(*color, 255), stroke_width=sw_,
           stroke_fill=(0, 0, 0, 255))
    _with_shadow(img, shadow).save(out)


def _draw_pop(text, color, out, size=96, scale=1.0):
    _draw_word(text, color, out, size=size, scale=scale, stroke=10)


def make_header_png(text, out):
    """Intestazione fissa in stile classifica: maiuscolo, contorno nero, parole tra *asterischi* colorate."""
    img = Image.new("RGBA", (W, 300), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    words = [(w.strip("*"), w.startswith("*") or w.endswith("*")) for w in _strip_emoji(text).upper().split()]
    size = 66
    while True:
        font = _font(size)
        lines, cur, cw = [], [], 0
        for w, hl in words:
            ww = d.textlength(w + " ", font=font)
            if cur and cw + ww > W - 120:
                lines.append(cur)
                cur, cw = [], 0
            cur.append((w, hl))
            cw += ww
        if cur:
            lines.append(cur)
        if len(lines) <= 2 or size <= 44:
            break
        size -= 4
    if len(lines) > 1:       # righe bilanciate: 'IL MERCENARIO / DI LOS SANTOS', non 'IL MERCENARIO DI LOS / SANTOS'
        sp = d.textlength(" ", font=font)
        lines = _balanced(words, lambda ln: sum(d.textlength(w, font=font) for w, _ in ln) + sp * (len(ln) - 1),
                          W - 120, len(lines))
    y = 10
    for line in lines:
        lw = sum(d.textlength(w + " ", font=font) for w, _ in line) - d.textlength(" ", font=font)
        x = (W - lw) / 2
        for w, hl in line:
            d.text((x, y), w, font=font, fill=(255, 214, 0, 255) if hl else (255, 255, 255, 255),
                   stroke_width=8, stroke_fill=(0, 0, 0, 255))
            x += d.textlength(w + " ", font=font)
        y += int(size * 1.12)
    img = img.crop((0, 0, W, y + 14))
    img.save(out)
    return img.size[1]


def make_list_png(labels, revealed, current, out):
    """Lista 1..N a sinistra: solo le etichette gia' rivelate e il numero in corso, su una pillola scura leggibile."""
    n = len(labels)
    row = 96
    img = Image.new("RGBA", (620, row * n + 20), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fn = _font(60)
    for i in range(n):
        rank = i + 1
        if rank not in revealed and rank != current:
            continue
        y = 10 + i * row
        col = (*ACCENT, 255) if rank == current else (255, 255, 255, 255)
        text = _strip_emoji(labels[i])[:26] if rank in revealed else ""
        size = 44
        fl = _font(size)
        while text and d.textlength(text, font=fl) > 480 and size > 28:
            size -= 2
            fl = _font(size)
        right = 96 + (d.textlength(text, font=fl) if text else 0) + 22
        d.rounded_rectangle([0, y - 4, right, y + row - 14], radius=18, fill=(0, 0, 0, 140))
        d.text((12, y), f"{rank}.", font=fn, fill=col, stroke_width=7, stroke_fill=(0, 0, 0, 255))
        if text:
            d.text((96, y + (row - 14) / 2 - 4), text, font=fl, anchor="lm", fill=col, stroke_width=6,
                   stroke_fill=(0, 0, 0, 255))
    img.save(out)
    return img.size[1]


def make_label_png(text, out):
    img = Image.new("RGBA", (W, 110), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    font = _font(64)
    t = _strip_emoji(text).replace("*", "").strip()
    while d.textlength(t, font=font) > CAP_MAXW and font.size > 36:
        font = _font(font.size - 4)
    tw = d.textlength(t, font=font)
    d.text((COL_CX - tw / 2, 20), t, font=font, fill=(*ACCENT, 255), stroke_width=8, stroke_fill=(0, 0, 0, 255))
    img.save(out)


def make_context_png(text, out, maxw=TEXT_W):
    """Scheda del contesto (RP: la situazione in <= 7 parole): testo bianco su riquadro scuro arrotondato. -> altezza"""
    t = _strip_emoji(text).replace("*", "").strip().upper()
    if not t:               # solo emoji o asterischi: niente scheda (prima max() di una lista vuota rompeva il render)
        return None
    font = _font(46)
    tmp_d = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    lines = _wrap(tmp_d, t, font, maxw - 60)
    while len(lines) > 2 and font.size > 30:
        font = _font(font.size - 4)
        lines = _wrap(tmp_d, t, font, maxw - 60)
    lines = lines[:2]
    lh = font.size + 12
    bw = int(max(tmp_d.textlength(x, font=font) for x in lines)) + 60
    bh = lh * len(lines) + 34
    img = Image.new("RGBA", (W, bh + 8), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    x0 = COL_CX - bw // 2
    d.rounded_rectangle([x0, 4, x0 + bw, 4 + bh], radius=22, fill=(12, 12, 16, 215))
    for k, ln in enumerate(lines):
        d.text((COL_CX, 4 + 17 + lh * k + lh // 2), ln, font=font, anchor="mm", fill=(255, 255, 255, 255))
    img.save(out)
    return img.height


def make_name_png(text, color, out):
    """Nome del personaggio (RP) sopra la sua prima battuta, nel colore dei suoi sottotitoli."""
    t = _strip_emoji(text).replace("*", "").strip().upper()
    img = Image.new("RGBA", (W, 90), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size, sw_ = _fit_word(d, t, 54, 7, CAP_MAXW, 80)
    font = _font(size)
    d.text((CAP_CX, 45), t, font=font, anchor="mm", fill=(*color, 255), stroke_width=sw_, stroke_fill=(0, 0, 0, 255))
    img.save(out)


EMOJI_FONTS = ("/System/Library/Fonts/Apple Color Emoji.ttc", "C:/Windows/Fonts/seguiemj.ttf",
               "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", "/usr/share/fonts/noto/NotoColorEmoji.ttf")
_emoji_font = []


def emoji_font():
    """(font, dimensione) per le emoji a colori, o None. I font bitmap (Apple Color Emoji, Noto) hanno solo alcune
    misure (160, 109...): si prova la prima che disegna davvero un glifo colorato."""
    if _emoji_font:
        return _emoji_font[0]
    got = None
    for p in EMOJI_FONTS:
        if not os.path.exists(p):
            continue
        for size in (160, 137, 109, 96, 64):
            try:
                font = ImageFont.truetype(p, size)
                img = Image.new("RGBA", (size * 2, size * 2), (0, 0, 0, 0))
                ImageDraw.Draw(img).text((size, size), "\U0001F602", font=font, anchor="mm", embedded_color=True)
                px = [c for c in img.getdata() if c[3] > 128]
                if len(px) > size * size * 0.15 and any(abs(c[0] - c[2]) > 40 for c in px):
                    got = (p, size)
                    break
            except Exception:
                continue
        if got:
            break
    _emoji_font.append(got)
    if not got:
        log.info("emoji: no colour font found, no emoji in the captions")
    return got


def make_emoji_png(emoji, out, px=150):
    """Emoji a colori grande px, centrata su CAP_CX (larga W). -> True se disegnata (glifo vero, non un quadratino)."""
    ef = emoji_font()
    if not ef:
        return False
    path, size = ef
    try:
        font = ImageFont.truetype(path, size)
        g = Image.new("RGBA", (size * 3, size * 2), (0, 0, 0, 0))
        ImageDraw.Draw(g).text((size * 3 // 2, size), emoji, font=font, anchor="mm", embedded_color=True)
        bb = g.getbbox()
        if not bb or (bb[2] - bb[0]) * (bb[3] - bb[1]) < size * size * 0.2:
            return False
        g = g.crop(bb)
        sc = px / max(g.width, g.height)
        g = g.resize((max(1, int(g.width * sc)), max(1, int(g.height * sc))), Image.LANCZOS)
        img = Image.new("RGBA", (W, px + 20), (0, 0, 0, 0))
        img.alpha_composite(g, (CAP_CX - g.width // 2, 10 + (px - g.height) // 2))
        img.save(out)
        return True
    except Exception as e:
        log.info("emoji %r not drawn (%s)", emoji, e)
        return False

# ---------------------------------------------------------------- audio

# Profili di mix. Tutto e' relativo allo streamer, normalizzato a stream_lufs prima del mix:
#   voice_rel  narratore rispetto allo streamer (LU): sotto, mai sopra
#   duck_ratio quanto il gioco/streamer si abbassa mentre parla il narratore (sidechain)
#   sfx_db     spostamento di tutti gli effetti rispetto alla tabella per categoria (sfx.CAT_REL_DB)
#   music_rel  letto musicale rispetto allo streamer (LU)
AUDIO_PROFILES = {
    "leggero": {"stream_lufs": -16.0, "voice_rel": -2.0, "duck_ratio": 4, "sfx_db": -2.0, "music_rel": -20.0,
                "target_lufs": -14.0, "tp": -1.5},
    "normale": {"stream_lufs": -16.0, "voice_rel": -0.5, "duck_ratio": 6, "sfx_db": 0.0, "music_rel": -18.0,
                "target_lufs": -14.0, "tp": -1.5},
}
# catena per capire lo streamer: via i bassi, poco rumore, compressione da voce, presenza a 3 kHz
#   niente afftdn (sulla musica del gioco fa artefatti), passa-alto a 70 Hz (resta il basso del gioco), e un
#   livellatore lento (loudnorm dinamico a LRA 7) che porta su i tratti sottovoce dello streamer
DIALOG_CHAIN = ("highpass=f=70,"
                "acompressor=threshold=-26dB:ratio=3:attack=8:release=180:makeup=2:knee=4,"
                "equalizer=f=3200:t=q:w=1.0:g=3,loudnorm=I=-18:LRA=7:TP=-2,aresample=48000")


def loud_stats(path, start=None, dur=None, af=None):
    """Statistiche loudnorm (input_i, input_tp, input_lra, input_thresh, target_offset) di un file o di un suo tratto."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats"]
    if start is not None:
        cmd += ["-ss", f"{max(0.0, start):.3f}"]
    cmd += ["-i", str(path)]
    if dur is not None:
        cmd += ["-t", f"{max(0.1, dur):.3f}"]
    chain = (af + "," if af else "") + "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json"
    r = subprocess.run(cmd + ["-vn", "-af", chain, "-f", "null", "-"], capture_output=True, text=True)
    m = re.findall(r"\{[^{}]*\}", r.stderr, re.S)
    if not m:
        raise RuntimeError(f"loudness measurement failed: {r.stderr[-400:]}")
    d = json.loads(m[-1])
    out = {}
    for k, v in d.items():
        try:
            out[k] = max(-99.0, float(v))
        except (TypeError, ValueError):
            out[k] = v
    return out


def _ab(cmd):
    run(["ffmpeg", "-y", "-v", "error", *cmd])


def _place_sfx(fx, speech, total, budget):
    """fx: [(t, kind, vol_db, priority, free)] -> effetti spostati nella pausa di parlato piu' vicina (>= 0.3 s, entro 0.6 s).
    free=True: non va spostato (censura, stacchi). priority >= 3 = effetto chiesto dal piano (o dal chiamante): se non
    c'e' una pausa vicina resta al suo posto, non conta nel budget e basta 1 s da un altro effetto. Gli automatici
    (pop sulle scritte, impatto sul primo zoom) si spostano nelle pause o si scartano, almeno 2.5 s tra uno e l'altro e
    al massimo `budget`. Ogni effetto scartato finisce nel log (prima sparivano in silenzio)."""
    merged = []
    for s, e in sorted(speech):
        if merged and s - merged[-1][1] < 0.3:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    gaps, cur = [], 0.0
    for s, e in merged:
        if s - cur >= 0.3:
            gaps.append((cur, s))
        cur = max(cur, e)
    if total - cur >= 0.3:
        gaps.append((cur, total))
    placed, n_auto = [], 0
    # effetti fuori dai tagli (es. tagli fatti a mano nell'editor) hanno t None: via prima di ordinare (None < float)
    for x in fx:
        if x[0] is None:
            log.info("effect %s dropped: outside the kept segments", x[1])
    fx = [x for x in fx if x[0] is not None]
    for t, kind, vol, prio, free in sorted(fx, key=lambda x: (-x[3], x[0])):
        planned = prio >= 3
        if t >= total - 0.2:
            log.info("effect %s at %.2f s dropped: too close to the end", kind, t)
            continue
        t = max(0.0, t)
        if not free:
            best = None
            for g0, g1 in gaps:
                p = min(max(t, g0 + 0.03), g1 - 0.25)
                if p < g0:
                    continue
                if best is None or abs(p - t) < abs(best - t):
                    best = p
            if best is not None and abs(best - t) <= 0.6:
                t = best
            elif not planned:
                log.info("automatic effect %s at %.2f s dropped: no pause in the speech nearby", kind, t)
                continue
        near = 1.0 if (planned or kind == "whoosh") else 2.5
        if any(abs(t - p[0]) < near for p in placed):
            log.info("effect %s at %.2f s dropped: too close to another one", kind, t)
            continue
        if not planned and not free:
            if n_auto >= budget:
                log.info("automatic effect %s at %.2f s dropped: budget of %d reached", kind, t, budget)
                continue
            n_auto += 1
        placed.append((t, kind, vol))
    return sorted(placed)


def mix_audio(raw, info, segs, total, voices, sfx_list, music, prof, gains, tmp, memes=None):
    """Mix in tre passi: (1) streamer tagliato + catena voce e misurato, (2) mix con guadagni calcolati e sidechain,
    (3) loudnorm a due passate. Ritorna (wav finale, statistiche).
    segs: tratti [a, b] o pezzi della timeline (build_timeline: apertura, ralenti, fermo immagine).
    memes: [(t, file, dur)] spezzoni meme sul tempo del video finale: il loro audio sopra lo streamer abbassato."""
    st_wav = tmp / "stream.wav"
    tl = segs if segs and isinstance(segs[0], dict) else [{"a": a, "b": b, "speed": 1.0, "kind": "seg", "dur": b - a}
                                                            for a, b in segs]
    if info["audio"]:
        f = tl_audio("0:a", tl)
        f.append("".join(f"[a{i}]" for i in range(len(tl))) + f"concat=n={len(tl)}:v=0:a=1,{DIALOG_CHAIN}[out]")
        _ab(["-i", str(raw), "-filter_complex", ";".join(f), "-map", "[out]", "-c:a", "pcm_f32le", str(st_wav)])
    else:
        _ab(["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo", "-t", f"{total:.3f}", "-c:a", "pcm_f32le", str(st_wav)])
    st = loud_stats(st_wav)
    st_in = st["input_i"]
    st_gain = max(-12.0, min(18.0, prof["stream_lufs"] - st_in)) if st_in > -70 else 0.0
    stream_lufs = st_in + st_gain

    inputs = ["-i", str(st_wav)]
    f = [f"[0:a]volume={st_gain:.2f}dB[st]"]
    idx = 1
    stats = {"stream_in_lufs": round(st_in, 1), "stream_gain_db": round(st_gain, 1)}
    # narratore
    vlabels, vlev = [], []
    for k, (t, wav, d, _) in enumerate(voices):
        vi = loud_stats(wav)["input_i"]
        g = max(-20.0, min(20.0, stream_lufs + prof["voice_rel"] + gains["voice"] - vi))
        vlev.append(round(vi + g, 1))
        ms = int(t * 1000)
        inputs += ["-i", str(wav)]
        f.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume={g:.2f}dB,adelay={ms}|{ms},apad[vo{k}]")
        vlabels.append(f"[vo{k}]")
        idx += 1
    stats["voice_target_lufs"] = vlev
    # effetti
    import sfx as sfxlib
    fxl, fx_stats = [], []
    for k, (t, item, vol) in enumerate(sfx_list):
        kind = item["cat"]
        onset = item.get("onset")
        dmax = min(max(0.2, item.get("dur", 2.0) - (onset or 0.0)), sfxlib.MAX_DUR.get(kind, 1.2))
        fade = min(0.25, dmax * 0.4)
        loud = item.get("loud", -14.0)
        # riferimento: il parlato attorno all'effetto (non la media del clip), entro -6/+4 LU dalla media
        try:
            loc = loud_stats(st_wav, t - 1.0, 2.0)["input_i"] + st_gain
        except Exception:
            loc = -99.0
        loc = stream_lufs if loc < -60 else max(stream_lufs - 6.0, min(stream_lufs + 4.0, loc))
        g = loc + sfxlib.CAT_REL_DB.get(kind, -8.0) + prof["sfx_db"] + gains["sfx"] + vol - loud
        g = max(-40.0, min(12.0, g))
        t_in = max(0.0, t - dmax) if kind == "riser" else t       # la salita finisce sul colpo, non parte da li'
        ms = int(t_in * 1000)
        inputs += ["-i", item["path"]]
        # via il silenzio iniziale del file: il colpo cade esattamente su t
        head = (f"atrim=start={onset:.3f}:end={onset + dmax:.3f},asetpts=PTS-STARTPTS" if onset is not None else
                f"silenceremove=start_periods=1:start_threshold=-40dB:start_mode=all,atrim=0:{dmax:.2f}")
        f.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,{head},"
                 f"afade=t=out:st={dmax - fade:.2f}:d={fade:.2f},volume={g:.2f}dB,adelay={ms}|{ms},apad[fx{k}]")
        fxl.append(f"[fx{k}]")
        fx_stats.append({"t": round(t_in, 2), "kind": kind, "gain_db": round(g, 1), "ref_lufs": round(loc, 1)})
        idx += 1
    if fx_stats:
        stats["sfx_levels"] = fx_stats
    # musica
    mus = None
    if music:
        mfile, moff = music
        from sfx import catalog, DIR
        it = next((x for x in catalog() if str((DIR / x["file"]).resolve()) == str(Path(mfile).resolve())), {})
        ml = it.get("lufs") or -16.0
        g = max(-40.0, min(6.0, stream_lufs + prof["music_rel"] + gains["music"] - ml))
        inputs += ["-stream_loop", "-1", "-ss", f"{moff:.2f}", "-i", str(mfile)]
        f.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total:.3f},volume={g:.2f}dB,"
                 f"afade=t=in:d=0.5,afade=t=out:st={max(0, total - 1.2):.2f}:d=1.2[mus]")
        mus = "[mus]"
        idx += 1
        stats["music_gain_db"] = round(g, 1)

    # meme: lo streamer (e il gioco) scende di ~10 dB mentre si vede lo spezzone, con rampe da 40 ms; il meme sopra,
    # poco sotto il livello dello streamer
    mlabels, ducks = [], []
    for k, (t0, mfile, md) in enumerate(memes or []):
        try:
            ml = loud_stats(mfile, 0, md)["input_i"]
        except Exception:
            ml = -16.0
        g = max(-30.0, min(12.0, stream_lufs - 1.0 + gains["sfx"] - (ml if ml > -70 else -16.0)))
        ms = int(t0 * 1000)
        inputs += ["-i", str(mfile)]
        f.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{md:.3f},asetpts=PTS-STARTPTS,"
                 f"afade=t=in:d=0.02,afade=t=out:st={max(0.0, md - 0.04):.3f}:d=0.04,volume={g:.2f}dB,"
                 f"adelay={ms}|{ms},apad[mm{k}]")
        mlabels.append(f"[mm{k}]")
        ducks.append(f"(1-0.68*clip((t-{t0 - 0.04:.3f})/0.04,0,1)*clip(({t0 + md + 0.04:.3f}-t)/0.04,0,1))")
        idx += 1
        stats.setdefault("memes", []).append({"t": round(t0, 2), "gain_db": round(g, 1)})
    if ducks:
        f[0] = f[0][:-4] + f",volume='{'*'.join(ducks)}':eval=frame[st]"
    # sidechain: lo streamer/gioco si abbassa sotto il narratore; la musica sotto tutto il parlato; gli effetti solo
    # sotto il narratore (se la chiave fosse anche lo streamer, gli effetti piazzati tra le sue frasi sparirebbero)
    src = "[st]"
    if vlabels:
        vouts = ["[vsum]", "[vkey0]"] + (["[vkfx]"] if fxl else []) + (["[vkmus]"] if mus else [])
        f.append("".join(vlabels) + f"amix=inputs={len(vlabels)}:duration=longest:normalize=0,atrim=0:{total:.3f},"
                 f"asplit={len(vouts)}" + "".join(vouts))
        f.append(f"[st][vkey0]sidechaincompress=threshold=0.02:ratio={prof['duck_ratio']}:attack=15:release=350:knee=4[std]")
        src = "[std]"
    if mus:
        f.append(f"{src}asplit=2[stm][skmus]")
        f.append("[skmus][vkmus]amix=inputs=2:duration=first:normalize=0[kmus]" if vlabels else "[skmus]anull[kmus]")
        f.append("[mus][kmus]sidechaincompress=threshold=0.02:ratio=4:attack=30:release=500[musd]")
    else:
        f.append(f"{src}anull[stm]")
    final = ["[stm]"] + (["[vsum]"] if vlabels else [])
    if fxl:
        f.append("".join(fxl) + f"amix=inputs={len(fxl)}:duration=longest:normalize=0,atrim=0:{total:.3f}[fxs]")
        if vlabels:
            f.append("[fxs][vkfx]sidechaincompress=threshold=0.05:ratio=2:attack=10:release=200[fxd]")
            final.append("[fxd]")
        else:
            final.append("[fxs]")
    if mus:
        final.append("[musd]")
    final += mlabels
    f.append("".join(final) + f"amix=inputs={len(final)}:duration=first:normalize=0,atrim=0:{total:.3f}[mix]")
    mix_wav = tmp / "mix.wav"
    _ab([*inputs, "-filter_complex", ";".join(f), "-map", "[mix]", "-c:a", "pcm_f32le", "-ar", "48000", str(mix_wav)])

    # loudness finale: guadagno lineare + limitatore true-peak (4x sovracampionato), non loudnorm (che con picchi
    # alti passa sempre alla modalita' dinamica e "pompa" ogni 3 s schiacciando la dinamica)
    m = loud_stats(mix_wav)
    ceil_db = prof["tp"] - 0.6                       # margine per la codifica AAC
    g = prof["target_lufs"] - m["input_i"]
    over = m["input_tp"] + g - ceil_db               # dB che il limitatore deve togliere sui picchi
    if over > 8.0:                                    # mix molto "a picchi" (PLR alto): niente limitazione esagerata
        g -= over - 8.0
        over = 8.0
    lim = 10 ** (ceil_db / 20)
    chain = (f"volume={g + 0.3:.2f}dB,aresample=192000,alimiter=limit={lim:.3f}:attack=0.5:release=40:level=false,"
             f"aresample=48000")
    out_wav = tmp / "final_audio.wav"
    _ab(["-i", str(mix_wav), "-af", chain, "-c:a", "pcm_s16le", "-ar", "48000", str(out_wav)])
    fin = loud_stats(out_wav)
    stats.update({"integrated_lufs": round(fin["input_i"], 1), "true_peak_db": round(fin["input_tp"], 1),
                  "lra": round(fin["input_lra"], 1), "final_gain_db": round(g + 0.3, 1),
                  "limiter_peak_reduction_db": round(max(0.0, over + 0.3), 1)})
    log.info("final loudness: %+.1f dB, limiter up to %.1f dB on the peaks (PLR %.1f dB)", g + 0.3,
             max(0.0, over + 0.3), m["input_tp"] - m["input_i"])
    # quanto si sente il narratore rispetto allo streamer, misurato sul mix finale
    if voices:
        v0, v1 = voices[0][0], voices[-1][0] + voices[-1][2]
        try:
            vl = loud_stats(out_wav, voices[0][0], voices[0][2])["input_i"]
            rest = [(v1 + 0.3, total)] if total - v1 > 3 else [(0, v0)]
            sl = loud_stats(out_wav, rest[0][0], rest[0][1] - rest[0][0])["input_i"]
            gf = fin["input_i"] - m["input_i"]          # guadagno della normalizzazione finale (lineare)
            stats.update({"voice_lu": round(max(vlev) + gf, 1), "streamer_lu": round(stream_lufs + gf, 1),
                          "voice_minus_streamer_lu": round(max(vlev) - stream_lufs, 1),
                          "mix_during_voice_lu": round(vl, 1), "mix_after_voice_lu": round(sl, 1)})
        except Exception as e:
            log.warning("voice/streamer measurement failed (%s)", e)
    return out_wav, stats

# ---------------------------------------------------------------- musica: battito sul momento, niente doppioni

def _pcm(path, sr, start=None, dur=None):
    """Audio mono float32 (numpy) di un file o di un suo tratto, via ffmpeg."""
    import numpy as np
    cmd = ["ffmpeg", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{max(0.0, start):.3f}"]
    cmd += ["-i", str(path)]
    if dur is not None:
        cmd += ["-t", f"{max(0.05, dur):.3f}"]
    raw = subprocess.run(cmd + ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.float32)


def onset_times(x, sr, hop=512, win=1024):
    """Attacchi (battiti, colpi) di un segnale mono: flusso spettrale positivo, picchi locali sopra media + 1 dev. std.
    -> ([(t, forza 0-1)], inviluppo, fotogrammi al secondo dell'inviluppo)"""
    import numpy as np
    if len(x) < win * 4:
        return [], np.zeros(0), sr / hop
    n = 1 + (len(x) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    mag = np.abs(np.fft.rfft(x[idx] * np.hanning(win)[None, :], axis=1))
    mag = np.log1p(10 * mag)
    flux = np.maximum(0.0, np.diff(mag, axis=0)).sum(axis=1)
    flux = np.concatenate([[0.0], flux])
    flux = flux - np.convolve(flux, np.ones(16) / 16, mode="same")       # via l'andamento lento
    flux = np.maximum(0.0, flux)
    thr = flux.mean() + flux.std()
    top = float(flux.max()) or 1.0
    out = []
    for k in range(2, len(flux) - 2):
        if flux[k] > thr and flux[k] == flux[k - 2:k + 3].max():
            out.append((k * hop / sr, float(flux[k] / top)))
    return out, flux, sr / hop


def beat_offset(mfile, payoff, total, rng, sr=22050, span=120.0):
    """Offset (s) della traccia musicale perche' un battito forte cada sul momento clou (payoff, tempo del video
    finale). Tra i 6 attacchi piu' forti utili ne sceglie uno a caso (stesso rng: i video non suonano tutti uguali).
    None = traccia illeggibile o senza attacchi: il chiamante tiene l'offset a caso."""
    if payoff is None or payoff < 0.6:
        return None
    try:
        x = _pcm(mfile, sr, 0, span)
    except Exception as e:
        log.warning("music: beat analysis failed (%s)", e)
        return None
    dur = len(x) / sr
    if dur < 2.0:
        return None
    ons, _, _ = onset_times(x, sr)
    # la traccia gira in loop (-stream_loop): l'offset sta in [0, durata); meglio se il clip ci sta senza ricominciare
    lim = dur - total if dur > total + 1.0 else dur
    good = [(t - payoff, st) for t, st in ons if 0.0 <= t - payoff < lim]
    if not good:
        return None
    good.sort(key=lambda g: -g[1])
    return round(rng.choice(good[:6])[0], 3)


def stream_has_music(raw, segs, words, sr=16000):
    """Euristica (non c'e' un rilevatore vero): lo streamer ha gia' musica sotto (radio del gioco, musica in diretta)?
    Si guardano le pause del parlato nei tratti tenuti: musica = livello alto anche senza voce, spettro tonale
    (piattezza bassa) e attacchi regolari (autocorrelazione con un periodo da 0.3-1.0 s). Nel dubbio False: la musica
    del montaggio resta come prima. -> (bool, misure)"""
    import numpy as np
    flat = tl_flat(segs) if segs and isinstance(segs[0], dict) else [tuple(s) for s in segs]
    sp = [(w["s"], w["e"]) for w in words if w.get("w")]
    gap_x, voice_x = [], []
    for a, b in flat:
        x = _pcm(raw, sr, a, b - a)
        if not len(x):
            continue
        hop = int(sr * 0.05)
        for k in range(0, len(x) - hop, hop):
            t = a + k / sr
            seg = x[k:k + hop]
            (voice_x if any(s - 0.15 <= t <= e + 0.15 for s, e in sp) else gap_x).append(seg)
    info = {"gap_s": round(len(gap_x) * 0.05, 1)}
    if len(gap_x) < 40:                      # meno di 2 s senza voce: non si puo' dire
        return False, info
    g = np.concatenate(gap_x)
    rms = lambda v: 20 * np.log10(np.sqrt(np.mean(v.astype(np.float64) ** 2)) + 1e-9)
    gl = rms(g)
    vl = rms(np.concatenate(voice_x)) if voice_x else gl
    # piattezza spettrale media (0 = toni puri, 1 = rumore) su finestre da 2048
    win = 2048
    fr = [g[i:i + win] for i in range(0, len(g) - win, win)]
    if not fr:
        return False, info
    m = np.abs(np.fft.rfft(np.array(fr) * np.hanning(win)[None, :], axis=1))[:, 4:] + 1e-9
    flatness = float(np.median(np.exp(np.mean(np.log(m), axis=1)) / np.mean(m, axis=1)))
    # regolarita' degli attacchi
    _, env, efps = onset_times(g, sr)
    beat = 0.0
    if len(env) > efps * 3:
        e = env - env.mean()
        ac = np.correlate(e, e, mode="full")[len(e) - 1:]
        ac = ac / (ac[0] or 1.0)
        lo, hi = int(0.3 * efps), int(1.0 * efps)
        if hi < len(ac):
            beat = float(ac[lo:hi].max())
    info.update({"gap_db": round(float(gl), 1), "voice_db": round(float(vl), 1), "flatness": round(flatness, 3),
                 "beat": round(beat, 2)})
    music = gl > -42 and gl > vl - 14 and flatness < 0.12 and beat > 0.3
    return bool(music), info


def _scratch_item(rng):
    """Effetto 'disco graffiato' per il fermo immagine, se il catalogo ne ha uno (id o nome con scratch/vinyl/record).
    Le cassette che si riavvolgono (glitch/*rewind*) non sono la stessa cosa: niente effetto piuttosto che quello sbagliato."""
    import sfx as sfxlib
    opts = [x for x in sfxlib.catalog() if re.search(r"scratch|vinyl|record", f"{x['id']} {x.get('name', '')}", re.I)
            and x.get("safe", True)]
    if not opts:
        return None
    x = rng.choice(opts)
    return {**x, "onset": float(x.get("onset") or 0.0), "path": str(sfxlib.DIR / x["file"])}

# ---------------------------------------------------------------- zoom


def zoom_filter(segs_out, zooms, size, intensity=1.0, aim=None, punch=True, fps=FPS):
    """zoompan con: leggera spinta 1.00->1.04 in ogni segmento, base alternata 1.00/1.08 a ogni stacco (ogni taglio diventa
    un piccolo cambio d'inquadratura), e sui picchi un punch-in con entrata ease-out da 0.12 s e ritorno da 0.3 s.
    aim(t) -> (x, y) 0-1 nel livello: dove mira il punch-in."""
    base_terms = []
    for i, (s, e) in enumerate(segs_out):
        b = 1.0 if i % 2 == 0 or len(segs_out) < 2 else 1.08
        push = 0.04 / max(0.5, e - s)
        cond = f"between(it,{s:.3f},{e - 0.0005:.4f})" if i < len(segs_out) - 1 else f"gte(it,{s:.3f})"
        base_terms.append(f"{cond}*({b}+{push:.4f}*(it-{s:.3f}))")
    base = "+".join(base_terms) or "1"
    amp = 0.20 * intensity
    zl = list(zooms if punch else [])
    if any(isinstance(z, dict) for z in zl):
        return _zoom_fx_filter(segs_out, zl, size, base, intensity, aim, fps)
    env_terms, aims = [], []
    for z in zl:
        a0, a1, h1, r1 = z - 0.12, z, z + 0.9, z + 1.2
        env_terms.append(f"between(it,{a0:.3f},{a1:.3f})*(1-pow(1-(it-{a0:.3f})/0.12,3))"
                         f"+between(it,{a1 + 0.0001:.4f},{h1:.3f})"
                         f"+between(it,{h1 + 0.0001:.4f},{r1:.3f})*(0.5+0.5*cos(PI*(it-{h1:.3f})/0.3))")
        aims.append((z, aim(z) if aim else (0.5, 0.5)))
    env = f"min(1,{'+'.join(env_terms)})" if env_terms else "0"
    zexpr = f"({base})*(1+{amp:.3f}*{env})"
    # mira: centro (con una piccola deriva alternata a ogni stacco) che durante il punch si sposta sul bersaglio
    drift = "+".join(f"between(it,{s:.3f},{e:.3f})*{(0.012 if i % 2 else -0.012):.3f}" for i, (s, e) in enumerate(segs_out)) or "0"
    if aims:
        ax = "+".join(f"between(it,{z - 0.12:.3f},{z + 1.2:.3f})*{x - 0.5:.3f}" for z, (x, _) in aims)
        ay = "+".join(f"between(it,{z - 0.12:.3f},{z + 1.2:.3f})*{y - 0.5:.3f}" for z, (_, y) in aims)
        ax, ay = f"(0.5+{drift}+({ax})*{env})", f"(0.5+({ay})*{env})"
    else:
        ax, ay = f"(0.5+{drift})", "0.5"
    w, h = size
    return (f"zoompan=z='{zexpr}':x='max(0,min(iw-iw/zoom,{ax}*iw-iw/zoom/2))':"
            f"y='max(0,min(ih-ih/zoom,{ay}*ih-ih/zoom/2))':d=1:fps={fps}:s={w}x{h}")

# forma dello zoom per tipo: (entrata s, curva d'entrata, uscita s). snap = scatto ease-out (quello di sempre),
# smooth = spinta morbida ease-in-out, crash = colpo secco in 2 fotogrammi
ZOOM_SHAPES = {"snap": (0.12, "out", 0.3), "smooth": (0.5, "inout", 0.6), "crash": (0.05, "lin", 0.25)}


def _zoom_fx_filter(segs_out, zooms, size, base, intensity, aim, fps):
    """zoom_filter con zoom ricchi [{t, kind, amount, hold}] (zoom_fx del piano): ognuno col suo ingrandimento
    (amount 1.10-1.30), la sua tenuta e la sua forma (ZOOM_SHAPES). Float misti = snap da 1.20 come prima."""
    terms, spans = [], []
    for z in zooms:
        if not isinstance(z, dict):
            z = {"t": float(z), "kind": "snap", "amount": 1.20, "hold": 0.9}
        t = float(z["t"])
        att, curve, rel = ZOOM_SHAPES.get(z.get("kind"), ZOOM_SHAPES["snap"])
        amt = max(0.0, min(0.30, (float(z.get("amount") or 1.15) - 1.0))) * intensity
        hold = max(0.3, min(2.0, float(z.get("hold") or 0.8)))
        a0, h1, r1 = t - att, t + hold, t + hold + rel
        x = f"(it-{a0:.3f})/{att:.3f}"
        up = {"out": f"(1-pow(1-{x},3))", "inout": f"(0.5-0.5*cos(PI*{x}))", "lin": f"({x})"}[curve]
        env = (f"between(it,{a0:.3f},{t:.3f})*{up}+between(it,{t + 0.0001:.4f},{h1:.3f})"
               f"+between(it,{h1 + 0.0001:.4f},{r1:.3f})*(0.5+0.5*cos(PI*(it-{h1:.3f})/{rel:.3f}))")
        terms.append(f"{amt:.3f}*({env})")
        spans.append((a0, r1, aim(t) if aim else (0.5, 0.5), amt))
    top = max((s[3] for s in spans), default=0.0)
    envz = f"min({top:.3f},{'+'.join(terms)})" if terms else "0"
    zexpr = f"({base})*(1+{envz})"
    drift = "+".join(f"between(it,{s:.3f},{e:.3f})*{(0.012 if i % 2 else -0.012):.3f}" for i, (s, e) in enumerate(segs_out)) or "0"
    # mira: durante ogni zoom il centro va verso il bersaglio in proporzione a quanto e' ingrandito
    k = f"({envz})/{max(top, 0.01):.3f}"
    ax = "+".join(f"between(it,{s:.3f},{e:.3f})*{x - 0.5:.3f}" for s, e, (x, _), _ in spans) or "0"
    ay = "+".join(f"between(it,{s:.3f},{e:.3f})*{y - 0.5:.3f}" for s, e, (_, y), _ in spans) or "0"
    ax, ay = f"(0.5+{drift}+({ax})*{k})", f"(0.5+({ay})*{k})"
    w, h = size
    return (f"zoompan=z='{zexpr}':x='max(0,min(iw-iw/zoom,{ax}*iw-iw/zoom/2))':"
            f"y='max(0,min(ih-ih/zoom,{ay}*ih-ih/zoom/2))':d=1:fps={fps}:s={w}x{h}")


def plan_zooms(plan, tl):
    """Zoom del piano sul tempo del video finale. Senza zoom_fx: lista di float (come prima); con zoom_fx: dict
    {t, kind, amount, hold} (cercati per t; uno zoom senza voce in zoom_fx resta uno snap normale)."""
    fx = plan.get("zoom_fx") if isinstance(plan.get("zoom_fx"), list) else None
    out = []
    for z in plan.get("zooms", []):
        try:
            t = map_time(float(z), tl)
        except (TypeError, ValueError):
            continue
        if t is None:
            continue
        if fx is None:
            out.append(t)
            continue
        e = next((x for x in fx if isinstance(x, dict) and isinstance(x.get("t"), (int, float))
                  and abs(float(x["t"]) - float(z)) < 0.01), None)
        out.append({"t": t, "kind": (e or {}).get("kind", "snap"), "amount": (e or {}).get("amount", 1.20),
                    "hold": (e or {}).get("hold", 0.9)})
    return out

# ---------------------------------------------------------------- render


def voice_track(lines, total, tmp, lang, cfg):
    """lines = [(tempo_desiderato, testo, 'start'|'end')] -> [(t, wav, dur, testo)] posizionati senza sovrapporsi."""
    import tts
    out = []
    for i, (t, text, anchor) in enumerate(lines):
        if not text or not text.strip():
            continue
        wav = tmp / f"voice_{i}.wav"
        try:
            dur = tts.speak(text.strip(), lang, wav, cfg)
        except Exception as e:
            log.warning("narrator voice not generated (%s)", e)
            return []
        if anchor == "end":
            t = max(0.0, total - dur - 0.25)
        if out and t < out[-1][0] + out[-1][2] + 0.2:
            t = out[-1][0] + out[-1][2] + 0.2
        if t + dur <= total + 0.05:
            out.append((t, wav, dur, text.strip()))
    return out


def _choose_layout(raw, info, style, want, facecam, cfg, streamer=None, framing=None):
    """-> (layout, cam_box, cam_h). want: auto|cutout|split|face|full|blur. framing: wide|close (dal piano).
    Solo due inquadrature: Diviso (webcam a tutta larghezza in alto, gioco sotto) per l'azione larga o quando non si
    sa; Sagoma (gioco a tutto schermo, streamer scontornato in basso) per l'azione stretta su uno o due personaggi.
    Senza webcam: il gioco a tutto schermo. Le scelte vecchie (blur, face, full) valgono auto."""
    import matting
    iw, ih = info["w"], info["h"]
    cam_max = STACK_CAM_MAX.get(style, STACK_CAM_MAX["story"])

    def small_cam():
        if facecam is False:
            return None
        if facecam not in (None, "auto"):
            if streamer:
                forget_cam(streamer, raw, cfg, keep=facecam)
            return _clamp_box(facecam, iw, ih)
        return detect_facecam(raw, info, cfg=cfg, streamer=streamer)
    if want not in ("cutout", "split"):
        want = "auto"                     # Sfocato, Volto e Pieno non si scelgono piu': decide l'azione
    cam = small_cam()
    if not cam:
        return "full", None, cam_max      # senza webcam: solo il gioco a tutto schermo
    if (want == "cutout" or (want == "auto" and framing == "close")) and matting.available(cfg):
        return "cutout", cam, cam_max     # gioco a tutto schermo, streamer scontornato in basso
    return "split", cam, cam_max         # webcam/avatar intero in alto, gioco a meta' schermo sotto

def _game_crop(raw, info, cam, view_w, cfg=None, x_range=None):
    """Taglio in alto/in basso del gioco per nascondere le grafiche della diretta (sub goal, loghi) che cadrebbero nella
    finestra larga `view_w` pixel della sorgente. -> (top, h_) con h_ = altezza della sorgente da usare."""
    ih = info["h"]
    if not (cfg or {}).get("overlay_hide", True):
        return 0, ih
    try:
        c = _cam_cache.get(_file_key(raw))
        ovs = get_overlays(raw, c)
        top, bot, _ = overlay_trim(ovs, info["w"], ih, min(info["w"], view_w), x_range=x_range, cam=cam)
    except Exception as e:
        log.warning("cropping the graphics failed (%s)", e)
        return 0, ih
    if top or bot:
        log.info("overlay trim top=%d bot=%d", top, bot)
    return top, ih - top - bot


def _matte_cover(path):
    """Frazione media del riquadro coperta dallo streamer nella maschera (0 = vuota, 1 = piena)."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "fps=2,scale=64:64,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, np.uint8)
    return float(a.mean() / 255.0) if len(a) else 0.0


# ---------------------------------------------------------------- sottotitoli del gioco, miniatura

GSUB_BAND = (0.745, 0.975)      # fascia dei sottotitoli del gioco sulla sorgente (subtitle_runs misura 0.76-0.97)


def sub_windows(on, times, segs, step, pad=0.3, gap=1.2):
    """Campioni on/off di subtitle_runs -> intervalli sul tempo del video finale [(a, b)]. Contano solo i tratti di
    almeno 2 campioni di fila (un campione isolato e' rumore); intervalli vicini (< gap s) si uniscono."""
    out = []
    pieces = bool(segs) and isinstance(segs[0], dict)
    for k, (t, v) in enumerate(zip(times, on or [])):
        if not v or not ((k > 0 and on[k - 1]) or (k + 1 < len(on) and on[k + 1])):
            continue
        if pieces:
            # timeline: il campione vale per ogni occorrenza (apertura, tratto, ralenti) e per il fermo immagine
            for o0, o1, p in tl_spans(segs):
                if p["kind"] == "freeze":
                    if abs(t - p["a"]) <= step / 2 + 1e-6:
                        out.append([max(0.0, o0 - pad), o1 + pad])
                elif p["a"] <= t <= p["b"]:
                    to, half = o0 + (t - p["a"]) / p["speed"], step / 2 / p["speed"]
                    out.append([max(0.0, to - half - pad), to + half + pad])
            continue
        to = map_time(t, segs)
        if to is not None:
            out.append([max(0.0, to - step / 2 - pad), to + step / 2 + pad])
    out.sort()
    merged = []
    for a, b in out:
        if merged and a - merged[-1][1] < gap:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(round(a, 2), round(b, 2)) for a, b in merged]


def game_sub_windows(raw, segs, step=0.6):
    """Quando il gioco mostra i suoi sottotitoli (tempo del video finale) -> ([(a, b)], frazione di campioni accesi)."""
    if segs and isinstance(segs[0], dict):       # timeline: ogni istante del raw una volta sola, in ordine
        times = sorted({a + step / 2 + step * k for a, b in tl_flat(segs) for k in range(max(1, int((b - a) / step)))})
    else:
        times = [a + step / 2 + step * k for a, b in segs for k in range(max(1, int((b - a) / step)))]
    on = subtitle_runs(raw, times, keep_always=True)
    if not on:
        return [], 0.0, None
    win = sub_windows(on, times, segs, step)
    return win, sum(on) / len(on), (sub_text_halfwidth(raw, [t for t, v in zip(times, on) if v]) if win else None)


def sub_text_halfwidth(raw, times, gap=0.035, k=12):
    """Mezza larghezza (frazione della larghezza) delle righe dei sottotitoli del gioco, centrate: per ogni campione,
    il tratto di colonne con testo bianco bordato di scuro che contiene il centro (o il piu' vicino), interrotto da
    buchi > gap. Cosi' webcam/avatar/minimappa ai lati della fascia restano fuori dalla copertura. None = non misurata."""
    import cv2
    import numpy as np
    if not times:
        return None
    pick = [times[int(i * len(times) / min(k, len(times)))] for i in range(min(k, len(times)))]
    cap = cv2.VideoCapture(str(raw))
    halves = []
    for t in pick:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000)
        ok, fr = cap.read()
        if not ok:
            continue
        band = cv2.resize(fr, (1280, 720))[int(720 * 0.76):int(720 * 0.97)]
        hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
        white = (hsv[..., 2] > 200) & (hsv[..., 1] < 50)
        dark = cv2.dilate((cv2.cvtColor(band, cv2.COLOR_BGR2GRAY) < 90).astype(np.uint8), np.ones((3, 3))) > 0
        cols = np.where((white & dark).sum(axis=0) >= 2)[0]
        if not len(cols):
            continue
        runs = np.split(cols, np.where(np.diff(cols) > gap * 1280)[0] + 1)
        r = min(runs, key=lambda r: 0 if r[0] <= 640 <= r[-1] else min(abs(r[0] - 640), abs(r[-1] - 640)))
        if r[0] <= 640 + 0.15 * 1280 and r[-1] >= 640 - 0.15 * 1280:      # testo centrato, non una scritta di lato
            halves.append(max(640 - r[0], r[-1] - 640) / 1280)
    cap.release()
    return float(min(0.45, np.percentile(halves, 90))) if halves else None


def _band_mask(w, h, ramp, ramp_x=0, holes=()):
    """Maschera (L) della striscia sfocata: sale da 0 a 255 nelle prime `ramp` righe (e nelle prime/ultime `ramp_x`
    colonne), poi piena; zero (sfumato) nei riquadri `holes` [(x, y, w, h)] in coordinate della striscia."""
    import cv2
    import numpy as np

    def ss(n, r):
        a = np.clip(np.arange(n, dtype=np.float32) / max(1, r), 0, 1) if r else np.ones(n, np.float32)
        return a * a * (3 - 2 * a)                        # smoothstep
    m = ss(h, ramp)[:, None] * np.minimum(ss(w, ramp_x), ss(w, ramp_x)[::-1])[None, :]
    if holes:
        hole = np.zeros((h, w), np.float32)
        pad = max(8, w // 60)
        for x, y, bw, bh in holes:
            xa, ya, xb, yb = int(max(0, x - pad)), int(max(0, y - pad)), int(min(w, x + bw + pad)), int(min(h, y + bh + pad))
            if xb > xa and yb > ya:
                hole[ya:yb, xa:xb] = 1.0
        if hole.any():
            k = 2 * pad + 1
            m *= 1.0 - np.clip(cv2.GaussianBlur(cv2.dilate(hole, np.ones((k, k), np.uint8)), (k, k), 0), 0, 1)
    return Image.fromarray((m * 255).astype(np.uint8), "L")


def sub_band_rows(ih, gt, gh_, out_h):
    """Righe (y0, y1) della fascia dei sottotitoli del gioco nel livello del gioco alto out_h, ricavato dalle righe
    gt..gt+gh_ della sorgente. None se la fascia non entra nell'inquadratura."""
    s = out_h / max(1, gh_)
    y0 = max(0, int((GSUB_BAND[0] * ih - gt) * s) // 2 * 2)
    y1 = min(out_h, int((GSUB_BAND[1] * ih - gt) * s + 1) // 2 * 2)
    return (y0, y1) if y1 - y0 >= 24 else None


def _thumb_peak(plan, out_mp4):
    """Istante (secondi del raw) del picco della clip: plan funny_peak/peak/signals.peak, poi il clip.json accanto al
    video (peak - source_start, scritto dal motore prima del render), poi il primo zoom. -> (t, fonte) o (None, None)."""
    sig = plan.get("signals") if isinstance(plan.get("signals"), dict) else {}
    for src, v in (("funny_peak", plan.get("funny_peak")), ("peak", plan.get("peak")), ("signals", sig.get("peak"))):
        if isinstance(v, (int, float)):
            return float(v), src
    try:
        rec = json.loads((Path(out_mp4).parent / "clip.json").read_text(encoding="utf-8"))
        if "parts_spec" not in rec and isinstance(rec.get("peak"), (int, float)):
            return float(rec["peak"]) - float(rec.get("source_start") or 0.0), "clip.json"
    except (OSError, ValueError, TypeError):
        pass
    if plan.get("zooms"):
        return float(plan["zooms"][0]), "zoom"
    return None, None


def thumb_scores(frames):
    """Punteggio 0-1 per fotogramma (BGR) da miniatura: nitidezza del gioco (fuori dalla fascia dei sottotitoli e dalle
    grafiche in alto), luminosita' media giusta, volto espressivo (YuNet: bocca larga rispetto agli occhi)."""
    import cv2
    import numpy as np
    if not len(frames):
        return []
    fh, fw = frames[0].shape[:2]
    det = None
    if YUNET.exists() and hasattr(cv2, "FaceDetectorYN"):
        try:
            det = cv2.FaceDetectorYN.create(str(YUNET), "", (fw, fh), 0.6, 0.3, 20)
        except Exception:
            det = None
    sharp, bright, face = [], [], []
    for f in frames:
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
        roi = g[int(fh * 0.12):int(fh * GSUB_BAND[0]), int(fw * 0.2):int(fw * 0.8)]
        sharp.append(float(np.log1p(cv2.Laplacian(roi, cv2.CV_64F).var())))
        bright.append(1.0 - min(1.0, abs(float(g.mean()) / 255.0 - 0.45) / 0.35))
        best = 0.0
        if det is not None:
            _, faces = det.detect(f)
            for r in (faces if faces is not None else []):
                eye = max(1.0, float(np.hypot(r[4] - r[6], r[5] - r[7])))
                mouth = float(np.hypot(r[10] - r[12], r[11] - r[13]))
                expr = min(1.0, max(0.0, (mouth / eye - 0.7) / 0.4))
                size = min(1.0, float(r[3]) / fh * 5)
                best = max(best, float(r[14]) * (0.5 + 0.5 * expr) * (0.5 + 0.5 * size))
        face.append(best)
    top = max(sharp) or 1.0
    return [round(0.45 * s / top + 0.25 * b + 0.30 * fc, 4) for s, b, fc in zip(sharp, bright, face)]


def pick_thumb_time(raw, plan, segs, total, out_mp4, avoid=(), n=8):
    """Istante (tempo del video finale) della miniatura: vicino al picco se c'e', se no il migliore di n fotogrammi
    equidistanti (_sample_frames). -> (t, info)"""
    import cv2
    peak, src = _thumb_peak(plan, out_mp4)
    lo, hi = min(0.4, total / 3), max(0.0, total - 0.15)

    def ok(t):
        to = map_time(t, segs)
        return to is not None and lo <= to <= hi and not any(a - 0.05 <= to <= b for a, b in avoid)
    cands, frames = [], []
    if peak is not None and map_time(peak, segs) is not None:
        cands = [peak + d for d in (-0.6, -0.3, 0.0, 0.3, 0.6, 0.9, 1.2) if ok(peak + d)]
    if cands:
        cap = cv2.VideoCapture(str(raw))
        keep = []
        for t in cands:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            got, fr = cap.read()
            if got:
                keep.append(t)
                frames.append(cv2.resize(fr, (640, int(round(fr.shape[0] * 640 / fr.shape[1])))))
        cap.release()
        cands = keep
    if not cands:
        src = "frames"
        dur = max(0.1, probe(raw)["duration"] or 0.1)
        k_all = int(min(24, max(6, n * dur / max(0.1, total) + 1)))     # ~n candidati dentro ai tratti tenuti
        arr, _ = _sample_frames(raw, k_all, 640)
        step = dur / k_all
        pairs = [(step / 2 + k * step, arr[k]) for k in range(len(arr)) if ok(step / 2 + k * step)]
        cands, frames = [t for t, _ in pairs], [fr for _, fr in pairs]
    if not cands:
        return min(1.5, total / 2), {"src": "fallback"}
    sc = thumb_scores(frames)
    k = max(range(len(cands)), key=lambda i: sc[i])
    return map_time(cands[k], segs), {"src": src, "raw_t": round(cands[k], 2), "score": sc[k], "n": len(cands)}


def make_thumb(frame_png, title, out_jpg, emphasis=()):
    """Miniatura 1080x1920: il fotogramma pulito (senza titolo ne' sottotitoli) col titolo nello stile dei sottotitoli
    (Montserrat Black maiuscolo, contorno nero, ombra; parole chiave e *parole* in giallo), dentro al ritaglio 3:4
    centrale che TikTok/Shorts mostrano nella griglia del profilo."""
    from PIL import ImageFilter
    img = Image.open(frame_png).convert("RGB")
    if img.size != (W, H):
        img = img.resize((W, H), Image.LANCZOS)
    raw_words = _strip_emoji(title or "").split()
    caps = not all(w.isupper() for w in raw_words if any(c.isalpha() for c in w))    # 'until THIS happens'
    words = [(_clean_word(w.strip("*")) or w.upper(), w.startswith("*") or w.endswith("*") or
              (caps and w.isupper() and len(w) > 3) or _emph_key(w) in emphasis) for w in raw_words]
    if words:
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        size = 124
        while True:
            font = _font(size)
            sw = max(6, size // 9)
            sp = d.textlength(" ", font=font)

            def width(ln):
                return sum(d.textlength(w, font=font) for w, _ in ln) + sp * (len(ln) - 1) + 2 * sw
            n, cur = 1, []                    # righe del ritorno a capo normale
            for wd in words:
                if cur and width(cur + [wd]) > CAP_MAXW:
                    n, cur = n + 1, []
                cur.append(wd)
            lines = _balanced(words, width, CAP_MAXW, n)
            fits = max(width(ln) for ln in lines) <= CAP_MAXW
            if (fits and len(lines) <= (2 if size > 84 else 3)) or size <= 56:     # meglio 2 righe grandi che 3
                break
            size -= 6
        lh = int(size * 1.08)
        y = 330                           # in alto nel ritaglio 3:4 (da y 240), lontano dal centro dell'azione
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        for ln in lines:
            x = W / 2 - (width(ln) - 2 * sw) / 2
            for w, hl in ln:
                sd.text((x, y + 9), w, font=font, fill=(0, 0, 0, 170), stroke_width=sw, stroke_fill=(0, 0, 0, 170))
                d.text((x, y), w, font=font, fill=(*ACCENT, 255) if hl else (255, 255, 255, 255), stroke_width=sw,
                       stroke_fill=(0, 0, 0, 255))
                x += d.textlength(w, font=font) + sp
            y += lh
        base = shadow.filter(ImageFilter.GaussianBlur(6))
        base.alpha_composite(layer)
        img = Image.alpha_composite(img.convert("RGBA"), base).convert("RGB")
    img.save(out_jpg, quality=90)
    return out_jpg


def _meme_file(mid, out_mp4, cfg, memes_dir=None):
    """<memes>/<id>.mp4 del meme scelto dal piano, o None. memes: memes_dir, cfg['memes_dir'], o la prima cartella
    'memes' risalendo da out_mp4 (<data>/clips/<id>/final.mp4 -> <data>/memes)."""
    if not mid or not re.fullmatch(r"[\w.-]{1,80}", str(mid)) or ".." in str(mid):
        return None
    dirs = [memes_dir, (cfg or {}).get("memes_dir")]
    dirs += [p / "memes" for p in Path(os.path.abspath(out_mp4)).parents]
    for d in dirs:
        if d and Path(d).is_dir():
            f = Path(d) / f"{mid}.mp4"
            return f if f.is_file() else None
    return None


# interruttori del pannello Montaggio (overrides) -> campi del piano che spengono; False toglie il campo dal piano
PLAN_SWITCHES = {"cold_open": ("cold_open",), "replay": ("replay",), "names": ("names",)}


def plan_switches(plan, ov, cfg=None):
    """Copia del piano senza gli effetti spenti dagli interruttori (overrides, poi cfg): apertura sul momento, replay al
    rallentatore, etichette dei personaggi. Il piano salvato resta com'e'; meme ed emoji si spengono dentro render."""
    off = [f for k, fields in PLAN_SWITCHES.items()
           if (ov or {}).get(k, (cfg or {}).get(k, True)) is False for f in fields]
    if not off or not any(f in plan for f in off):
        return plan
    return {k: v for k, v in plan.items() if k not in off}


def render(raw, plan, tx, cfg, out_mp4, facecam="auto", header=None, rank_list=None, voice_lines=None, lang=None,
           extra_sfx=None, music=None, overrides=None, streamer=None, memes_dir=None):
    """Rende il video verticale finito.
    streamer: nome dello streamer, per la cache del riquadro webcam/avatar (una ricerca per streamer+risoluzione).
    facecam: "auto"/None = cerca la webcam, False = nessuna webcam, [x,y,w,h] = riquadro gia' noto
    header: testo dell'intestazione in stile classifica (al posto del titolo nel riquadro bianco)
    rank_list: (labels, revealed, current) per la lista numerata a sinistra
    voice_lines: [(t, testo, 'start'|'end')] voce narrante; se None usa hook_voice/outro_voice del piano.
    extra_sfx: [(t_video_finale, tipo)] effetti aggiunti dal chiamante (es. whoosh a inizio parte)
    music: None = decide la configurazione, False = niente musica, (file, offset) = traccia sotto.
    overrides: {style, layout, narration, mix, voice_gain_db, sfx_gain_db, music_gain_db, sfx} - vincono su cfg e piano;
      cold_open/replay/names/memes/emoji = False spengono quell'effetto (interruttori del pannello Montaggio).
    memes_dir: cartella dei meme (<data>/memes); None = cfg["memes_dir"] o la cartella 'memes' sopra out_mp4.
    Timeline (build_timeline): apertura sul momento, replay al rallentatore e fermo immagine del piano cambiano l'ordine
    e la durata dei pezzi; sottotitoli, effetti, zoom e scritte si calcolano sul tempo del video finale."""
    ov = dict(overrides or {})
    plan = plan_switches(plan, ov, cfg)
    try:
        align_av(raw)          # sorgenti tagliati prima della correzione: audio e video sfasati di ~1 s
    except Exception as e:
        log.warning("audio/video realignment failed (%s)", e)
    info = probe(raw)
    fps = out_fps(info)

    def zfil(*a, **k):
        return zoom_filter(*a, fps=fps, **k)
    # tagli sulla griglia dei fotogrammi della sorgente: audio e video tagliati negli stessi punti (niente deriva A/V
    # che si accumula a ogni stacco); il trim video e' spostato di mezzo fotogramma per prendere i fotogrammi giusti
    sf = info.get("fps") or fps
    segs = [[round(a * sf) / sf, round(b * sf) / sf] for a, b in plan["segments"]]
    segs = [s for s in segs if s[1] > s[0]] or [list(plan["segments"][0])]
    vtrim = 0.5 / sf
    tl = build_timeline(plan, segs, sf, fps)
    trivial = tl_trivial(tl)
    # senza campi nuovi tutto resta sui tratti [a, b] (stesso grafo di prima); se no sui pezzi della timeline
    tsegs = segs if trivial else tl
    flat = segs if trivial else tl_flat(tl)          # tratti da analizzare: tempi riportati sul video finale con warp
    flat_total = sum(b - a for a, b in flat)

    def warp(c):
        return c if trivial else tl_warp(tl, c)
    total = tl_total(tl)
    cold_end = next((p["dur"] for p in tl[:1] if p["kind"] == "cold"), None)      # fine dell'apertura sul momento
    if not trivial:
        log.info("timeline: %s", ", ".join(f"{p['kind']} {p['a']:.2f}-{p['b']:.2f}"
                                           + (f" x{p['speed']:.2f}" if p['speed'] not in (0.0, 1.0) else "")
                                           + (f" {p['dur']:.2f}s" if p['kind'] == 'freeze' else "") for p in tl))
    tmp = Path(tempfile.mkdtemp(prefix="clip_"))
    try:
        style = ov.get("style") or plan.get("style", "story")
        style = style if style in ("story", "reaction") else "story"
        if header:
            style = "story"
        want = ov.get("layout") or cfg.get("layout") or "auto"
        want = want if want in ("auto", "cutout", "split", "scene") else "auto"
        # scena Libera: quella del video, se no quella predefinita delle impostazioni
        scene = clean_scene(ov.get("scene") or cfg.get("scene")) if want == "scene" else None
        scene_asked = json.loads(json.dumps(scene)) if scene else None    # la scena chiesta (scene si modifica sotto)
        scene_cut_failed = False
        if want == "scene":           # la webcam (scelta a mano o trovata) come nel Diviso; poi la scena la mette dove vuoi
            want = "split" if scene else "auto"
        layout, cam, cam_h = (manual_layout(want, style, ov, info)       # webcam/volto scelti a mano nell'editor
                              or _choose_layout(raw, info, style, want, facecam, cfg, streamer,
                                                plan.get("framing") or "wide"))
        scene_plan_cam = None
        if scene:
            layout = "scene"
            scene_plan_cam = scene.get("cam")      # riquadro della webcam scelto nella scena (anche se qui non c'e')
            if not cam:
                scene["cam"] = None
        # in parallelo al resto della preparazione: sottotitoli del gioco (da coprire) e istante della miniatura
        from concurrent.futures import ThreadPoolExecutor
        pool = ThreadPoolExecutor(2)
        fl_out = [(z, z + 0.28) for z in (map_time(x, flat) for x in plan.get("flashes", [])) if z is not None]
        fut_thumb = pool.submit(pick_thumb_time, raw, plan, flat, flat_total, out_mp4, fl_out)
        fut_gsub = (pool.submit(game_sub_windows, raw, tsegs)
                    if layout != "face" and cfg.get("game_subs_cover", True) else None)
        pool.shutdown(wait=False)
        narration = ov.get("narration") or cfg.get("narration", "intro")
        mix_name = ov.get("mix") or cfg.get("mix", "leggero")
        prof = AUDIO_PROFILES.get(mix_name) or AUDIO_PROFILES["leggero"]
        gains = {k: float(ov.get(f"{k}_gain_db") if ov.get(f"{k}_gain_db") is not None else (ov.get(f"{k}_db") or 0.0))
                 for k in ("voice", "sfx", "music")}
        sfx_on = ov["sfx"] if "sfx" in ov else cfg.get("sfx", True)

        # voce narrante: di default solo il gancio all'inizio
        code = lang or content_lang(cfg, tx)[0]
        import tts
        if narration == "off":
            voice_lines = []
        elif voice_lines is None:
            # con l'apertura sul momento il gancio parte dopo l'aggancio: la reazione resta senza voce sopra
            voice_lines = [((cold_end or 0.0) + 0.15, plan.get("hook_voice", ""), "start")]
            if narration == "full":
                voice_lines.append((0, plan.get("outro_voice", ""), "end"))
        voices = voice_track(voice_lines, total, tmp, code, cfg) if voice_lines and tts.available(cfg, code) else []
        windows = [(t, t + d) for t, _, d, _ in voices]

        # chi parla: ogni parola del parlato originale prende l'etichetta della voce (0 = streamer), su copie
        src_words = clean_caption_words([w for w in tx["words"] if w.get("w")])     # parole intere, niente balbettii
        cap_mode = cfg.get("captions", "word") if cfg.get("captions", "word") in ("word", "group") else "word"
        spk = speaker_tags(raw, src_words, cfg, streamer=streamer)
        src_words = [{**w, "spk": s} for w, s in zip(src_words, spk)]
        src_words = apply_caption_edits(src_words, ov.get("captions"))     # parole/colori corretti a mano
        words = output_words(src_words, tsegs, windows)
        speech = [(w["s"], w["e"]) for w in words] + windows
        for t, _, d, text in voices:
            words += [{**w, "w": _clean_word(w["w"]), "voice": True} for w in tts.word_times(text, t, d)]
        emph = emphasis_set(plan, [w for w in tx["words"] if map_time(w["s"], segs) is not None])
        cap_anim = ov.get("caption_anim") or cfg.get("caption_anim") or "pop"
        caps = make_caption_track(words, total, tmp, style, emph, mode=cap_mode,
                                  anim=cap_anim if cap_anim in CAPTION_ANIMS else "pop")

        top_png = tmp / "top.png"
        if header:
            top_h = make_header_png(header, top_png)
        elif style == "reaction":
            Image.new("RGBA", (W, 2), (0, 0, 0, 0)).save(top_png)   # nessun titolo in sovrimpressione
            top_h = 2
        else:
            top_h = make_title_png(plan["title"], top_png)

        inputs = [*_input_color(info), "-i", str(raw), "-loop", "1", "-t", f"{total:.3f}", "-i", str(top_png),
                  "-f", "concat", "-safe", "0", "-i", str(caps)]
        idx = 3
        list_idx = None
        if rank_list:
            lp = tmp / "list.png"
            list_h = make_list_png(*rank_list, lp)
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(lp)]
            list_idx, idx = idx, idx + 1
        label_inputs = []
        for i, lab in enumerate(plan.get("labels", [])):
            t0 = map_time(lab["t"], tsegs)
            if t0 is None:
                continue
            p = tmp / f"label_{i}.png"
            if style == "reaction":
                t_ = lab["text"].strip().strip("*").upper()
                _draw_pop(f"*{t_}*", (255, 120, 200), p, size=84)
            else:
                make_label_png(lab["text"], p)
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(p)]
            label_inputs.append((idx, t0))
            idx += 1
        matte_idx = fade_idx = None
        scene_cut = layout == "scene" and cam and scene.get("cut") and scene.get("cam")
        if layout == "cutout" or scene_cut:
            try:
                import matting
                if not matting.available(cfg):
                    raise RuntimeError("cutout not available")
                matting.make_matte(raw, cam, fps, tmp / "matte.mp4", cfg)
                cover = _matte_cover(tmp / "matte.mp4")
                if not 0.04 <= cover <= 0.85:
                    raise RuntimeError(f"mask {'vuota' if cover < 0.04 else 'piena'} ({cover:.2f})")
                inputs += ["-i", str(tmp / "matte.mp4")]
                matte_idx, idx = idx, idx + 1
                # sfumatura in basso: il bordo dritto della webcam non resta tagliato a meta' dello schermo
                if scene_cut:            # Libera: lo streamer intero dentro la sua fonte, appoggiato in basso
                    s_ = min(scene["cam"][2] / cam[2], scene["cam"][3] / cam[3])
                    cut_w, cut_h = max(2, _even(cam[2] * s_)), max(2, _even(cam[3] * s_))
                else:
                    _, _, cut_w, cut_h, _ = cutout_geometry(cam[2], cam[3])
                # sfumatura in basso: il bordo dritto della webcam non resta tagliato a meta' dello schermo
                fade = Image.new("L", (cut_w, cut_h), 255)
                fd, f0 = ImageDraw.Draw(fade), int(cut_h * 0.8)
                for y_ in range(f0, cut_h):
                    fd.line([(0, y_), (cut_w, y_)], fill=int(255 * (cut_h - 1 - y_) / max(1, cut_h - 1 - f0)))
                fade.save(tmp / "cut_fade.png")
                inputs += ["-loop", "1", "-i", str(tmp / "cut_fade.png")]
                fade_idx, idx = idx, idx + 1
            except Exception as e:
                if scene_cut:
                    log.warning("cutout failed (%s): webcam in its box, without cutout", e)
                    scene["cut"], matte_idx, scene_cut_failed = False, None, True
                else:
                    log.warning("cutout failed (%s): webcam on top and game below (Split)", e)
                    layout, matte_idx = "split", None

        # effetti sonori: quelli del piano + automatici, spostati nelle pause del parlato, pochi e corti
        import sfx as sfxlib
        rng, used = sfxlib.rng_for(ov.get("rng_seed") or out_mp4), set()     # rerender su file temporaneo: stessa musica
        sfx_items = []
        spans = tl_spans(tl)
        if sfx_on:
            fx = []
            cuts = tl_cuts(tl)
            for x in plan.get("sfx", []):
                t_ = map_time(x["t"], tsegs)
                if x["kind"] == "whoosh" and t_ is not None:
                    # il whoosh solo su uno stacco vero (smash cut): spostato sullo stacco vicino o tolto
                    near = min(cuts, key=lambda c: abs(c - t_), default=None)
                    if near is None or abs(near - t_) > 0.6:
                        log.info("whoosh of the plan at %.2f s removed: no cut nearby", t_)
                        continue
                    fx.append((max(0.0, near - 0.1), "whoosh", 0.0, 3, True))
                    continue
                fx.append((t_, x["kind"], 0.0, 3, x["kind"] == "censor"))
            fx += [(t, k, -3.0, 4, True) for t, k in (extra_sfx or [])]
            if cold_end is not None and not any(k == "whoosh" and abs(t - cold_end) < 0.5 for t, k, *_ in fx
                                                if t is not None):
                fx.append((max(0.0, cold_end - 0.1), "whoosh", -3.0, 4, True))     # unico whoosh: l'aggancio dell'apertura
            for lab in plan.get("labels", []):
                t_ = map_time(lab["t"], tsegs)
                if t_ is not None and not any(t is not None and abs(t - t_) < 1.0 for t, *_ in fx):
                    fx.append((t_, "pop", -2.0, 1, False))
            z0 = next((map_time(z, tsegs) for z in plan.get("zooms", [])), None)
            if z0 is not None and not plan.get("sfx") and not any(t is not None and abs(t - z0) < 1.2 for t, *_ in fx):
                fx.append((z0, "impact", -2.0, 2, False))
            budget = max(1, int(total / 7))
            for t, kind, vol in _place_sfx(fx, speech, total, budget):
                item = sfxlib.pick_item(kind, rng, used, allow_unsafe=bool(cfg.get("allow_unlicensed_sfx")))
                if item:
                    sfx_items.append((max(0.0, t), item, vol))
            fz = next(((o0, p) for o0, o1, p in spans if p["kind"] == "freeze"), None)
            if fz:            # disco graffiato sul fermo immagine, solo se il catalogo ne ha uno
                it = _scratch_item(rng)
                if it:
                    sfx_items.append((fz[0], it, 0.0))
                else:
                    log.info("freeze frame without effect: the catalog has no 'record scratch'")
        mood = None
        music_info = None
        if music is None and cfg.get("music", "auto") != "off" and style != "reaction":
            try:
                has, music_info = stream_has_music(raw, tsegs, tx.get("words") or [])
            except Exception as e:
                has, music_info = False, {"errore": str(e)}
            if has:
                log.info("music: the stream already has music under it (%s), no track", music_info)
                music = False
        if music is None and cfg.get("music", "auto") != "off" and style != "reaction":
            mood = plan_mood(plan)       # a caso tra le tracce del mood giusto: i video non suonano tutti uguali
            got = sfxlib.pick_item("music", rng, mood=mood)
            music = (got["path"], rng.uniform(0, 30)) if got else False
            if got:
                # un battito forte sul momento clou: lo zoom principale (il primo), se no la fine dopo il picco
                pay = next((z if not isinstance(z, dict) else z["t"] for z in plan_zooms(plan, tsegs)), None)
                if pay is None and isinstance(plan.get("end_after_peak"), (int, float)):
                    pay = map_time(plan["end_after_peak"], tsegs)
                off = beat_offset(got["path"], pay, total, rng)
                if off is not None:
                    music = (got["path"], off)
                log.info("music: %s (mood %s), offset %.2f s%s", got["id"], mood or "qualsiasi", music[1],
                         f" (beat on the moment at {pay:.2f} s)" if off is not None else "")

        # meme (spezzone di reazione a tutto schermo): file <memes>/<id>.mp4, taglio secco dentro e fuori
        meme = None
        mp = plan.get("meme") if isinstance(plan.get("meme"), dict) else None
        if mp and ov.get("memes", cfg.get("memes", True)) is not False:
            mfile = _meme_file(mp.get("id"), out_mp4, cfg, memes_dir)
            t0 = map_time(mp.get("t"), tsegs) if isinstance(mp.get("t"), (int, float)) else None
            if mfile and t0 is not None:
                try:
                    mi_ = probe(mfile)
                    md = min(max(0.5, float(mp.get("dur") or 1.2)), 2.0, (mi_.get("duration") or 2.0), total - t0 - 0.1)
                    if md >= 0.5:
                        meme = (t0, mfile, md, bool(mi_.get("audio")))
                except Exception as e:
                    log.warning("meme %s not readable (%s)", mp.get("id"), e)
            elif mp.get("id"):
                log.info("meme %s skipped: %s", mp.get("id"), "missing file" if not mfile else "outside the segments")

        # audio: mix separato, poi entra nel render video come traccia gia' pronta
        audio_wav, astats = mix_audio(raw, info, tsegs, total, voices, sfx_items, music, prof, gains, tmp,
                                      memes=[meme[:3]] if meme and meme[3] else None)
        if music_info:
            astats["stream_music"] = music_info
        astats["profile"] = mix_name if mix_name in AUDIO_PROFILES else "leggero"
        astats["narration"] = narration
        if gains["voice"] or gains["sfx"] or gains["music"]:
            astats["offsets_db"] = gains
        log.info("audio %s: streamer %s LUFS (+%s dB), voice-streamer %s LU, final %s LUFS / TP %s", astats["profile"],
                 astats["stream_in_lufs"], astats["stream_gain_db"], astats.get("voice_minus_streamer_lu"),
                 astats["integrated_lufs"], astats["true_peak_db"])
        inputs += ["-i", str(audio_wav)]
        audio_idx, idx = idx, idx + 1

        f = tl_video("0:v", tl, vtrim, fps, 1.0 / sf, "v", "vc")

        # stacchi e zoom sul tempo del video finale (il fermo immagine non e' uno stacco)
        segs_out = tl_shots(tl)
        zooms = plan_zooms(plan, tsegs)
        flashes = [x for x in (map_time(z, tsegs) for z in plan.get("flashes", [])) if x is not None]
        target = plan.get("zoom_target") or ("face" if style == "reaction" else "action")
        intensity = max(0.3, min(1.5, float(plan.get("zoom_intensity") or 1.0)))
        track = None
        if layout != "full" and target == "action" and zooms:      # mira degli zoom; il 'full' usa reframe_path
            try:
                track = motion_track(raw, flat)
                if not trivial:
                    track = [[warp(t), x] for t, x in track]
            except Exception as e:
                log.warning("motion analysis failed (%s)", e)

        def action_aim(crop_frac):
            """mira sul centro del movimento, nel livello che mostra la fascia centrale `crop_frac` della larghezza."""
            def aim(t):
                if not track:
                    return 0.5, 0.5
                sx = _track_at(track, t)
                return min(0.75, max(0.25, 0.5 + (sx - 0.5) / crop_frac)), 0.5
            return aim

        def window_aim(x0, w):
            """mira sul centro del movimento in un livello che mostra la finestra x0..x0+w della sorgente (anche non
            centrata: ritaglio a mano o scena Libera)."""
            def aim(t):
                if not track:
                    return 0.5, 0.5
                return min(0.75, max(0.25, (_track_at(track, t) * iw - x0) / max(1, w))), 0.5
            return aim

        def face_aim(box):
            fx_, fy_ = face_point(raw, box)
            return lambda t: (fx_, fy_)

        iw, ih = info["w"], info["h"]
        # sottotitoli del gioco sotto ai nostri (giochi con storia, es. GTA 6): fascia sfocata nel livello del gioco,
        # prima dello zoom (che se la porta dietro) e solo mentre ci sono
        gsub, covered = [], []
        if fut_gsub is not None and any(not w.get("voice") for w in words):
            try:
                gsub, frac, half = fut_gsub.result()
                if gsub:
                    log.info("game subtitles in %.0f%% of the samples (half line %s): band covered in %s",
                             frac * 100, half, gsub)
            except Exception as e:
                log.warning("game subtitle check failed (%s)", e)
                gsub = []
        k_vc = next((i for i in range(len(f) - 1, -1, -1) if f[i].endswith("[vc]")), None) if gsub else None
        if gsub and k_vc is None:
            log.warning("game subtitles: graph without [vc], no cover")
            gsub = []
        if gsub:
            # copertura sulla sorgente, prima di ritagli/zoom (che se la portano dietro in ogni layout): solo la riga
            # del testo (centrata, misurata) piu' un margine, mai sulla webcam/avatar o su grafiche note della diretta
            y0, y1 = int(GSUB_BAND[0] * ih) // 2 * 2, min(ih, int(GSUB_BAND[1] * ih + 1) // 2 * 2)
            ys = max(0, y0 - (y1 - y0) // 3 // 2 * 2)
            hw = (half if half is not None else 0.32) + 0.035
            x0, x1 = max(0, int(iw * (0.5 - hw)) // 2 * 2), min(iw, int(iw * (0.5 + hw) + 1) // 2 * 2)
            keep_out = [cam] if cam else []
            try:
                keep_out += [o["box"] for o in get_overlays(raw, _cam_cache.get(_file_key(raw)))]
            except Exception:
                pass
            mp = tmp / "gsub_mask.png"
            _band_mask(x1 - x0, y1 - ys, y0 - ys, ramp_x=max(2, int(0.03 * iw)),
                       holes=[(bx - x0, by - ys, bw, bh) for bx, by, bw, bh in keep_out]).save(mp)
            inputs.extend(["-loop", "1", "-t", f"{total:.3f}", "-i", str(mp)])
            mi, idx = idx, idx + 1
            f[k_vc] = f[k_vc][:-4] + "[vc_raw]"
            bw_, bh_b = x1 - x0, y1 - ys
            en = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in gsub)
            f.append("[vc_raw]split=2[vc_a][vc_b]")
            # sfocatura a 1/2 della risoluzione e ritorno: come sigma ~13 sulla sorgente, una frazione del costo
            f.append(f"[vc_b]crop={bw_}:{bh_b}:{x0}:{ys},scale={bw_ // 2 // 2 * 2}:{bh_b // 2 // 2 * 2}:flags=area,"
                     f"gblur=sigma=6.5:steps=2,scale={bw_}:{bh_b}:flags=bilinear,eq=brightness=-0.08[vc_s]")
            f.append(f"[{mi}:v]format=gray[vc_m];[vc_s][vc_m]alphamerge[vc_sa]")
            f.append(f"[vc_a][vc_sa]overlay={x0}:{ys}:enable='{en}'[vc]")
            covered.append((x0, ys, x1, y1))

        def sub_cover(lab, w_, h_, gt_, gh_s):
            """La fascia dei sottotitoli e' gia' coperta sulla sorgente ([vc]): qui non resta niente da fare."""
            return lab
        title_on, title_end = "", None
        if not header and style == "story" and voices and voices[0][0] < (cold_end or 0.0) + 1.0:
            title_end = voices[0][0] + voices[0][2] + 0.35
            title_on = f":enable='lte(t,{title_end:.2f})'"
        top_y0 = TITLE_Y                 # titolo/intestazione: subito sotto la fascia coperta in alto
        def blurred_bg(src, bt_, bh_s):
            """Sfondo: la stessa scena sfocata e scurita a tutto schermo (anche sotto le grafiche delle piattaforme).
            Sfocata a 1/4 della risoluzione e riportata su: stesso aspetto di gblur a sigma ~30, una frazione del costo."""
            f.append(f"[{src}]crop=iw:{bh_s}:0:{bt_},scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase:"
                     f"flags=bilinear,crop={W // 4}:{H // 4},gblur=sigma=8,eq=brightness=-0.16:saturation=0.9,"
                     f"scale={W}:{H}:flags=bicubic,setsar=1[bg]")

        def card(lab, w_, h_, out):
            """Bordino chiaro attorno a un riquadro (webcam o gioco) sopra allo sfondo sfocato."""
            b = CARD_BORDER
            f.append(f"[{lab}]pad={w_ + 2 * b}:{h_ + 2 * b}:{b}:{b}:color=0xF2F2F2[{out}]")

        def cam_fill(src, cam_, kw, kh, zc, out, bg_src):
            """Webcam nella sua fonte kw x kh: la riempie sempre da bordo a bordo (si taglia quel che avanza, la testa
            resta in alto); niente gioco sfocato ai lati. bg_src (un'altra copia di [vc]) si consuma e basta."""
            cx_, cy_, cw_, ch_ = cam_
            cc = cover_crop(cx_, cy_, cw_, ch_, kw / kh, up=0.35)
            if True:
                f.append(f"[{src}]crop={cc[2]}:{cc[3]}:{cc[0]}:{cc[1]},scale={kw}:{kh}:flags=lanczos,setsar=1"
                         f"{_sharp(kw / cc[2])}{zc}[{out}]")
                f.append(f"[{bg_src}]nullsink")
                return
            s_ = min(kw / cw_, kh / ch_)
            fw, fh = max(2, _even(cw_ * s_)), max(2, _even(ch_ * s_))
            qw, qh = max(2, _even(kw / 4)), max(2, _even(kh / 4))
            f.append(f"[{bg_src}]scale={qw}:{qh}:force_original_aspect_ratio=increase,crop={qw}:{qh},gblur=sigma=6,"
                     f"eq=brightness=-0.3:saturation=0.85,scale={kw}:{kh}:flags=bicubic,setsar=1[{out}_bg]")
            f.append(f"[{src}]crop={cw_}:{ch_}:{cx_}:{cy_},scale={fw}:{fh}:flags=lanczos,setsar=1"
                     f"{_sharp(fw / cw_)}[{out}_fg]")
            f.append(f"[{out}_bg][{out}_fg]overlay={(kw - fw) // 2}:{(kh - fh) // 2}{zc}[{out}]")

        # scritte fuori da volto e streamer: ogni layout dice dove le vorrebbe (top_pref, cap_pref) e cosa non coprire
        # (keep, riquadri keep_box nel video finale); la posizione vera la sceglie place_texts dopo i layout
        keep, top_pref, cap_pref, top_fixed = [], TITLE_Y, SAFE_CAP_Y, False
        keep_body = []           # streamer scontornato intero (anche il 20% che sfuma): le scritte piccole lo evitano
        _face = None
        if cam and layout in ("split", "scene"):
            try:
                _face = _stable_face(raw, False) or _stable_face(raw, True)       # in cache (_face_hits)
            except Exception as e:
                log.warning("face for the text not found (%s): using the estimated head area", e)
        try:
            _tb = Image.open(top_png).getchannel("A").getbbox()
            title_x = (_tb[0], _tb[2]) if _tb else None
        except Exception:
            title_x = None
        if layout == "cutout":
            cx, cy, cw, ch = cam
            n = len(tl)
            zf = zfil(segs_out, zooms, (W, H), intensity, action_aim(min(1, ih * W / H / iw)))
            # webcam e maschera scalate subito alla misura finale e fuse in YUV (yuva420p): niente giro RGB su tutto
            # il fotogramma e niente scalino di crominanza sulla webcam. Misura limitata (CUT_MAX): non copre il gioco
            ox, oy, cut_w, cut_h, cap_y = cutout_geometry(cw, ch)
            f.append(f"[0:v]fps={fps},crop={cw}:{ch}:{cx}:{cy},scale={cut_w}:{cut_h}:flags=lanczos[ccrop]")
            f.append(f"[{matte_idx}:v]fps={fps},scale={cut_w}:{cut_h}:flags=lanczos,format=gray[cmat0]")
            f.append(f"[{fade_idx}:v]fps={fps},format=gray[cfade]")
            f.append("[cmat0][cfade]blend=all_mode=multiply:shortest=1[cmat]")
            f.append(f"[ccrop][cmat]alphamerge,split={n}" + "".join(f"[cs{i}]" for i in range(n)))
            f += tl_video("cs{i}", tl, vtrim, fps, 1.0 / fps, "ct", "cutv", with_fps=False)
            gt, gh_ = _game_crop(raw, info, cam, ih * W / H, cfg)     # niente sub goal/loghi in alto o in basso
            f.append(f"[vc]crop='min(iw,{gh_}*{W}/{H})':{gh_}:(iw-ow)/2:{gt},scale={W}:{H}:flags=lanczos,setsar=1"
                     f"{_sharp(H / gh_)}[g0]")
            f.append(f"[{sub_cover('g0', W, H, gt, gh_)}]{zf}[g]")
            f.append(f"[g][cutv]overlay={ox}:{oy}:format=yuv420[base]")
            game_top, game_h = 0, H                        # titolo in alto, streamer a sinistra a meta' altezza
            top_pref, cap_pref = TITLE_Y, cap_y
            keep.append(keep_box(ox, oy, cut_w, int(cut_h * 0.8), "hard"))     # il 20% basso sfuma: si puo' coprire
            keep_body.append(keep_box(ox, oy, cut_w, cut_h, "hard"))
        elif layout == "face":
            cx, cy, cw, ch = cam
            zf = zfil(segs_out, zooms, (W, H), intensity,
                             face_aim(cam) if target == "face" else action_aim(cw / iw))
            f.append(f"[vc]crop={cw}:{ch}:{cx}:{cy},scale={W}:{H}:flags=lanczos,setsar=1{_sharp(W / cw)},{zf}[base]")
            game_top, game_h = 0, H                        # il volto e' tutto lo schermo: niente da evitare
            top_pref, cap_pref = TITLE_Y, min(1020, SAFE_CAP_Y)
        elif layout == "split":
            # Diviso: webcam a tutta larghezza in alto (ritagliata per riempire la sua fascia), gioco a tutta larghezza
            # sotto fino in fondo, titolo a cavallo del confine. Misure: split_geometry
            cx, cy, cw, ch = cam
            geo = split_geometry(style, top=(top_y0 + top_h + 12) if header else 0)
            kx, ky, kw, kh = geo["cam"]
            gx0, gy0, gw_o, gh_o = geo["game"]
            r = kw / kh                                    # la webcam riempie la fascia: si taglia quel che avanza
            if cw / ch > r:
                nw, nh = min(cw, _even(ch * r)), ch
                ccx, ccy = cx + (cw - nw) // 2, cy
            else:
                nw, nh = cw, min(ch, _even(cw / r))
                ccx, ccy = cx, cy + int((ch - nh) * 0.35)  # un po' piu' in alto del centro: la testa resta dentro
            ccam = (ccx, ccy, nw, nh)
            if style == "reaction":       # il punch-in va sulla faccia; il gioco cambia solo inquadratura agli stacchi
                zc = "," + zfil(segs_out, zooms, (kw, kh), intensity, face_aim(ccam))
                zg = zfil(segs_out, [], (gw_o, gh_o), punch=False)
            else:
                zc = ""
                zg = zfil(segs_out, zooms, (gw_o, gh_o), intensity, action_aim(min(1, ih * gw_o / gh_o / iw)))
            f.append("[vc]split=3[camsrc][gsrc][cbgsrc]")
            cam_fill("camsrc", cam, kw, kh, zc, "cam", "cbgsrc")
            view0 = ih * gw_o / gh_o                       # larghezza della sorgente mostrata a tutta altezza
            gt, gh_ = _game_crop(raw, info, cam, view0, cfg)
            gw_s = min(iw, _even(gh_ * gw_o / gh_o))
            gx, gex, gx_num = f"{(iw - gw_s) // 2}", "", (iw - gw_s) // 2
            mg = manual_game_crop(ov, gh_o, iw, ih, out_w=gw_o)     # ritaglio del gioco scelto a mano nell'editor
            if mg:
                gx_num, gt, gw_s, gh_ = mg
                gx = f"{gx_num}"
                if style != "reaction":                    # finestra non centrata: lo zoom mira nella finestra vera
                    zg = zfil(segs_out, zooms, (gw_o, gh_o), intensity, window_aim(gx_num, gw_s))
            elif view0 < iw - 2:                           # sorgente piu' larga della fascia: la finestra segue il soggetto
                gw0 = _even(view0)
                spts = reframe_path(raw, flat, info, gw0, cfg, ov, facecam, cam)
                if spts and not trivial:
                    spts = [(warp(t), x) for t, x in spts]
                if spts:
                    gt, gh_ = _game_crop(raw, info, cam, gw0, cfg, x_range=reframe_range(spts))
                    gw_s = min(iw, _even(gh_ * gw_o / gh_o))
                    gx, gex, gx_num = f"'{reframe_expr(spts, gw0, gw_s, iw, _reframe_cams(raw, cam, facecam))}'", ":exact=1", None
                    if style != "reaction":                # la finestra segue gia' l'azione: zoom al centro
                        zg = zfil(segs_out, zooms, (gw_o, gh_o), intensity, lambda t: (0.5, 0.5))
            f.append(f"[gsrc]crop={gw_s}:{gh_}:{gx}:{gt}{gex},scale={gw_o}:{gh_o}:flags=lanczos,setsar=1"
                     f"{_sharp(gh_o / gh_)}[g0]")
            gl = "g0"
            if gx_num is not None:
                # la webcam compare gia' qui sopra: nel gioco la sua copia piccola si sfoca (niente doppione)
                sc = gw_o / gw_s
                bx0, by0 = max(0, (cx - gx_num) * sc), max(0, (cy - gt) * sc)
                bx1, by1 = min(gw_o, (cx + cw - gx_num) * sc), min(gh_o, (cy + ch - gt) * sc)
                if bx1 - bx0 > 8 and by1 - by0 > 8 and (bx1 - bx0) * (by1 - by0) < 0.25 * gw_o * gh_o:
                    px, py = _even(bx0), _even(by0)
                    pw, ph = _even(min(gw_o - px, bx1 - px)), _even(min(gh_o - py, by1 - py))
                    f.append(f"[g0]split=2[g0a][g0b];[g0b]crop={pw}:{ph}:{px}:{py},gblur=sigma=14,"
                             f"eq=brightness=-0.06[g0p];[g0a][g0p]overlay={px}:{py}[g0c]")
                    gl = "g0c"
            f.append(f"[{sub_cover(gl, gw_o, gh_o, gt, gh_)}]{zg}[g]")
            f.append(f"[cam][g]vstack=inputs=2,pad={W}:{H}:0:{ky}:color=black,setsar=1[base]")
            # titolo (gancio) a cavallo del confine tra webcam e gioco, se li' non copre il volto (mento basso: scende
            # sotto il confine); l'intestazione fissa resta in alto
            top_pref = top_y0 if header else max(0, gy0 - top_h // 2)
            top_fixed = bool(header)
            game_top, game_h = gy0, gh_o
            cap_pref = geo["cap_y"]
            keep.append(face_keep(_face, cam, cam_view(cam, geo["cam"])))   # solo il volto: il titolo a cavallo resta
        elif layout == "scene":
            # Libera (editor stile OBS): gioco e webcam dove li hai messi tu, sopra lo stesso gioco sfocato
            gx0, gy0, gw_o, gh_o = scene["game"]
            kb = scene["cam"] if cam else None
            if not kb and scene_plan_cam and gy0 > 0 and gw_o >= W - 4 and gy0 + gh_o >= H - 4:
                gy0, gh_o = 0, gy0 + gh_o          # parte senza webcam: il gioco sale nella fascia vuota della webcam
            cut_on = bool(kb and scene.get("cut") and matte_idx is not None)
            f.append(f"[vc]split={4 if kb and not cut_on else 2}[gsrc][bgsrc]" + ("[camsrc][cbgsrc]" if kb and not cut_on else ""))
            bt, bh_ = _game_crop(raw, info, cam, ih * W / H, cfg)
            blurred_bg("bgsrc", bt, bh_)
            gt, gh_ = _game_crop(raw, info, cam, ih * gw_o / gh_o, cfg)
            mg = manual_game_crop(ov, gh_o, iw, ih, out_w=gw_o)
            sx, sy, sw, sh = mg or cover_crop(0, gt, iw, gh_, gw_o / gh_o)
            # reaction: il punch-in va sulla webcam (cam_fill); scontornata non si zooma, quindi resta sul gioco
            zg = zfil(segs_out, zooms if not kb or cut_on or style != "reaction" else [], (gw_o, gh_o), intensity,
                      window_aim(sx, sw))
            f.append(f"[gsrc]crop={sw}:{sh}:{sx}:{sy},scale={gw_o}:{gh_o}:flags=lanczos,setsar=1"
                     f"{_sharp(gh_o / sh)},{zg}[g]")
            layers = [("g", gx0, gy0)]
            if kb:
                kx, ky, kw, kh = kb
                cx, cy, cw, ch = cam
                ccam = cover_crop(cx, cy, cw, ch, kw / kh, up=0.35)
                zc = ("," + zfil(segs_out, zooms, (kw, kh), intensity, face_aim(ccam))
                      if style == "reaction" and not cut_on else "")
                if cut_on:          # scontornata: intera dentro la fonte, appoggiata in basso, sul tempo del montaggio
                    s_ = min(kw / cw, kh / ch)
                    cut_w, cut_h = max(2, _even(cw * s_)), max(2, _even(ch * s_))
                    n = len(tl)
                    f.append(f"[0:v]fps={fps},crop={cw}:{ch}:{cx}:{cy},scale={cut_w}:{cut_h}:flags=lanczos[ccrop]")
                    f.append(f"[{matte_idx}:v]fps={fps},scale={cut_w}:{cut_h}:flags=lanczos,format=gray[cmat0]")
                    if fade_idx is not None and ky + kh < H - 4:     # sul bordo del video il taglio dritto non si vede
                        f.append(f"[{fade_idx}:v]fps={fps},format=gray[cfade]")
                        f.append("[cmat0][cfade]blend=all_mode=multiply:shortest=1[cmat]")
                    else:
                        if fade_idx is not None:
                            f.append(f"[{fade_idx}:v]nullsink")
                        f.append("[cmat0]null[cmat]")
                    f.append(f"[ccrop][cmat]alphamerge,split={n}" + "".join(f"[cs{i}]" for i in range(n)))
                    f += tl_video("cs{i}", tl, vtrim, fps, 1.0 / fps, "ct", "cam", with_fps=False)
                    layers.append(("cam", kx + (kw - cut_w) // 2, ky + kh - cut_h))
                else:
                    cam_fill("camsrc", cam, kw, kh, zc, "cam", "cbgsrc")
                    layers.append(("cam", kx, ky))
                if scene["front"] == "game":
                    layers.reverse()
            cur_ = "bg"
            for k, (lab, x_, y_) in enumerate(layers):
                out_ = "base" if k == len(layers) - 1 else f"sc{k}"
                ovfmt = ":format=yuv420" if lab == "cam" and cut_on else ""     # non 'fmt': coprirebbe fmt() del modulo
                f.append(f"[{cur_}][{lab}]overlay={x_}:{y_}{ovfmt}[{out_}]")
                cur_ = out_
            game_top, game_h = max(0, gy0), min(H, gy0 + gh_o) - max(0, gy0)
            top_pref, cap_pref = top_y0, SAFE_CAP_Y
            keep += scene_keep({**scene, "cam": kb}, cam, cut=cut_on, face=_face)
            if cut_on:
                v_ = cam_view(cam, kb, cut=True)
                keep_body.append(keep_box(v_[3], v_[4], v_[5], v_[6], "hard"))
            if header and scene_plan_cam:
                # intestazione delle parti: stessa posizione in ogni parte (dal riquadro della scena, non dal volto
                # trovato in quella parte), fuori dalla zona della testa
                hk = scene_keep({**scene, "cam": scene_plan_cam}, [0, 0, scene_plan_cam[2], scene_plan_cam[3]],
                                cut=bool(scene.get("cut")))
                top_pref = place_texts(hk, top_h, top_pref=top_y0, title_x=title_x, title_soft=False)["top_y"]
                top_fixed = True
            elif header:
                top_fixed = True
        elif layout == "full":
            # gioco a tutta altezza, ritaglio 9:16 fisso al centro o che segue il soggetto (reframe_path)
            cw = min(iw, int(ih * W / H) // 2 * 2)
            tpts = reframe_path(raw, flat, info, cw, cfg, ov, facecam, cam)
            if tpts and not trivial:
                tpts = [(warp(t), x) for t, x in tpts]
            gt, gh_ = _game_crop(raw, info, cam, cw, cfg, x_range=reframe_range(tpts))
            cw0, cw = cw, min(iw, int(gh_ * W / H) // 2 * 2)
            if tpts and cw < iw:
                xexpr = reframe_expr(tpts, cw0, cw, iw, _reframe_cams(raw, cam, facecam)) + "':exact='1"      # passi di 1 px, non 2 (yuv420)
            else:
                xexpr = f"{(iw - cw) // 2}"
            zf = zfil(segs_out, zooms, (W, H), intensity,
                             (lambda t: (0.5, 0.45)) if target == "action" else (lambda t: (0.5, 0.4)))
            f.append(f"[vc]crop={cw}:{gh_}:x='{xexpr}':y={gt},scale={W}:{H}:flags=lanczos,setsar=1{_sharp(H / gh_)}[g0]")
            f.append(f"[{sub_cover('g0', W, H, gt, gh_)}]{zf}[base]")
            game_top, game_h = 0, H
            top_pref, cap_pref = TITLE_Y, SAFE_CAP_Y
            if cam and not (tpts and cw < iw):       # ritaglio fisso: la webcam della diretta nel ritaglio va lasciata libera
                fx0_, fs_ = (iw - cw) // 2, H / gh_
                keep.append(keep_box((cam[0] - fx0_) * fs_, (cam[1] - gt) * fs_, cam[2] * fs_, cam[3] * fs_, "soft"))
        else:
            # Sfocato: gioco scalato largo quanto il video al centro, scena sfocata sopra e sotto, sottotitoli subito
            # sotto; lo streamer resta sopra al gioco (la sua webcam nella scena, o rimessa in basso a sinistra)
            bx_, fg_y, fg_w, fg_h, cap_y = blur_geometry()
            if header:
                fg_y = max(fg_y, top_y0 + top_h + 12)
                cap_y = max(cap_y, min(SAFE_CAP_Y + 60, fg_y + fg_h - 110))
            zf = zfil(segs_out, zooms, (fg_w, fg_h), intensity, action_aim(min(1, ih * fg_w / fg_h / iw)))
            gt, gh_ = _game_crop(raw, info, cam, ih * fg_w / fg_h, cfg)
            kb = blur_cam_box(cam, iw, ih, gt, gh_, fg_w, fg_h)
            f.append(f"[vc]split={3 if kb else 2}[bgsrc][fgsrc]" + ("[bcsrc]" if kb else ""))
            # lo sfondo sfocato e' un'altra finestra sulla sorgente (piu' stretta, tutta l'altezza): stesso taglio delle
            # grafiche della diretta (sub goal, loghi), calcolato sulla sua finestra; se li' non serve, quello del gioco
            bt, bh_ = _game_crop(raw, info, cam, ih * W / H, cfg)
            bt, bh_ = (bt, bh_) if bh_ < ih else (gt, gh_)
            if gsub:                 # sottotitoli del gioco: lo sfondo (ingrandito ~2.7x) si ferma sopra alla loro fascia
                bh_ = max(2, min(bh_, int(GSUB_BAND[0] * ih - bt) // 2 * 2))
            blurred_bg("bgsrc", bt, bh_)
            f.append(f"[fgsrc]crop='min(iw,{gh_}*{fg_w}/{fg_h})':{gh_}:(iw-ow)/2:{gt},scale={fg_w}:{fg_h}:flags=lanczos,"
                     f"setsar=1{_sharp(fg_h / gh_)}[fg0]")
            f.append(f"[{sub_cover('fg0', fg_w, fg_h, gt, gh_)}]{zf}[fg1]")
            if kb:                   # webcam fuori dalla finestra del gioco: rimessa in basso a sinistra sul gioco
                kx, _, kw, kh = kb
                cx, cy, cw, ch = cam
                f.append(f"[bcsrc]crop={cw}:{ch}:{cx}:{cy},scale={kw}:{kh}:flags=lanczos,setsar=1{_sharp(kw / cw)}[bk0]")
                card("bk0", kw, kh, "bk")
                f.append(f"[fg1][bk]overlay={kx}:{fg_h - kh - 2 * CARD_BORDER}[fg3]")
                fg_lab = "fg3"
            else:
                fg_lab = "fg1"
            if fg_w >= W:            # largo quanto il video: niente bordino
                f.append(f"[bg][{fg_lab}]overlay=0:{fg_y}[base]")
            else:
                card(fg_lab, fg_w, fg_h, "fg")
                f.append(f"[bg][fg]overlay={bx_ - CARD_BORDER}:{fg_y - CARD_BORDER}[base]")
            top_pref, cap_pref, top_fixed = top_y0, cap_y, bool(header)
            game_top, game_h = fg_y, fg_h
            if kb:
                keep.append(keep_box(kx, fg_y + fg_h - kh - 2 * CARD_BORDER, kw + 2 * CARD_BORDER,
                                     kh + 2 * CARD_BORDER, "soft"))
        # sottotitoli gia' impressi nel video: i nostri salgono sopra
        subs = False
        if layout != "face":
            try:
                subs = detect_burned_subs(raw)
            except Exception as e:
                log.warning("caption check failed (%s)", e)
            if subs and not covered:          # fascia dei sottotitoli impressi (non coperta): le nostre scritte sopra
                subs_top = game_top + int(game_h * 0.78)
                keep.append(keep_box(0, subs_top, W, game_top + game_h - subs_top, "hard", pad=10))
        keep = [r for r in keep if r]
        # con i nomi dei personaggi l'inchiostro dei sottotitoli parte piu' in alto (NAME_INK): niente nomi sul titolo
        cap_ink_ = (NAME_INK, CAP_INK[1]) if plan.get("names") else CAP_INK
        pl = place_texts(keep, top_h, top_pref=top_pref, cap_pref=cap_pref, title_x=title_x, title_soft=not header,
                         cap_ink=cap_ink_, cap_range=(SAFE_TOP - CAP_INK[0], SAFE_CAP_Y),
                         top_range=(top_pref, top_pref) if top_fixed else None)
        top_y, cap_y = pl["top_y"], min(pl["cap_y"], SAFE_CAP_Y)   # mai nella fascia bassa coperta dalle piattaforme
        if pl["moved"]:
            log.info("text moved off the face/streamer: title %d (was %d), captions %d (was %d)",
                     top_y, top_pref, cap_y, cap_pref)
        tx0, tx1 = _text_x()
        title_box = ((title_x or (COL_X0, SAFE_RIGHT))[0], top_y + TITLE_INK[0],
                     (title_x or (COL_X0, SAFE_RIGHT))[1], top_y + top_h - TITLE_INK[1]) if top_h > 4 else None
        # scritte piccole (etichette, contesto, fermo immagine, lista): evitano anche il corpo intero dello streamer
        # scontornato e lasciano libera la parola ferma (non il suo pop di 2 fotogrammi), cosi' trovano posto tra
        # titolo e sottotitoli anche quando lo spazio e' poco
        keep_small = keep + [r for r in keep_body if r]
        word_box = (tx0, cap_y + (NAME_INK if plan.get("names") else CAP_WORD_INK[0]), tx1, cap_y + CAP_WORD_INK[1])
        # emoji: solo volto/streamer veri, senza l'aria attorno (resta dietro la parola come sempre, se ci sta)
        keep_emoji = unpad(keep)
        cur = "base"
        # scossa sui colpi: il fotogramma rimesso sopra se stesso spostato di 4-8 px per ~200 ms (niente ridimensionamento
        # del video intero; il bordino scoperto mostra lo stesso fotogramma, non si vede)
        shakes = sorted({round(t_, 3) for t_ in (map_time(x.get("t"), tsegs) for x in (plan.get("shake") or [])
                                                 if isinstance(x, dict) and isinstance(x.get("t"), (int, float)))
                         if t_ is not None and t_ < total - 0.1})
        if shakes:
            dx = "+".join(f"between(t,{t_:.3f},{t_ + 0.2:.3f})*7*(1-(t-{t_:.3f})/0.2)*sin(2*PI*27*(t-{t_:.3f}))"
                          for t_ in shakes)
            dy = "+".join(f"between(t,{t_:.3f},{t_ + 0.2:.3f})*5*(1-(t-{t_:.3f})/0.2)*cos(2*PI*21*(t-{t_:.3f}))"
                          for t_ in shakes)
            en = "+".join(f"between(t,{t_:.3f},{t_ + 0.2:.3f})" for t_ in shakes)
            f.append(f"[{cur}]split=2[shk_a][shk_b];[shk_a][shk_b]overlay=x='round({dx})':y='round({dy})':"
                     f"eval=frame:enable='{en}'[shk]")
            cur = "shk"
        for k, z in enumerate(flashes):
            # flash di colore (verde acido / magenta alternati) sul colpo, in YUV: fuori dal flash il fotogramma
            # resta identico (colorchannelmixer faceva un giro RGB su tutto il clip)
            lut = ("y='val*1.05':u='128+(val-128)*0.4-48':v='128+(val-128)*0.4-52'" if k % 2 == 0 else
                   "y='val*0.9':u='128+(val-128)*0.6+38':v='128+(val-128)*0.6+44'")
            f.append(f"[{cur}]lutyuv={lut}:enable='between(t,{z:.2f},{z + 0.28:.2f})'[fl{k}]")
            cur = f"fl{k}"
        # miniatura: un fotogramma del video senza titolo ne' sottotitoli, preso dallo stesso grafo (seconda uscita)
        try:
            th_t, th_info = fut_thumb.result()
        except Exception as e:
            log.warning("thumbnail choice failed (%s)", e)
            th_t, th_info = min(1.5, total / 2), {"src": "fallback"}
        if not trivial and th_info.get("src") != "fallback":
            th_t = warp(float(th_t))          # pick_thumb_time lavora sui tratti piatti (tl_flat)
        th_t = min(max(0.0, float(th_t)), max(0.0, total - 0.1))
        f.append(f"[{cur}]split=2[th_main][th_src]")
        f.append(f"[th_src]trim=start={th_t:.3f}:end={th_t + 0.5:.3f},setpts=PTS-STARTPTS,format=rgb24[thv]")
        cur = "th_main"
        f.append(f"[{cur}][1:v]overlay=0:{top_y}:shortest=0{title_on}[o_top]")
        cur = "o_top"
        if list_idx is not None:
            if layout in ("split", "blur"):        # sul gioco (i sottotitoli sono fuori), mai sotto SAFE_BOTTOM
                list_y = max(top_y + top_h + 24, min(game_top + 10, SAFE_BOTTOM - list_h))
            else:
                list_y = min(max(game_top + 30, top_y + top_h + 24), cap_y - list_h, SAFE_BOTTOM - list_h)
            list_y = free_y(keep_small, list_y, (0, list_h), top_y + top_h + 12, SAFE_BOTTOM - list_h, x=LIST_X,
                            avoid=[b for b in (title_box, word_box) if b])      # mai sopra al volto o alle scritte
            f.append(f"[{cur}][{list_idx}:v]overlay=20:{max(0, list_y)}[o_list]")
            cur = "o_list"
        for k, (li, t0) in enumerate(label_inputs):
            if style == "reaction":
                ly, ld, ink_ = cap_y - 190, 1.0, POP_LABEL_INK
            else:          # sotto il titolo/intestazione; dove c'era il titolo, una volta sparito
                ly, ld, ink_ = (top_y if title_end is not None and t0 > title_end else top_y + top_h + 12), 2.0, LABEL_INK
            t_vis = title_box and not (title_end is not None and t0 > title_end)      # titolo ancora sullo schermo?
            ly = free_y(keep_small, ly, ink_, SAFE_TOP - ink_[0], SAFE_BOTTOM - ink_[1],
                        avoid=[b for b in (word_box, title_box if t_vis else None) if b])   # mai sul volto/streamer
            f.append(f"[{cur}][{li}:v]overlay=0:{ly}:enable='between(t,{t0:.2f},{t0 + ld:.2f})'[o_lab{k}]")
            cur = f"o_lab{k}"
        # scritte dei campi nuovi del piano, tutte sul tempo del video finale
        ov_items = []          # (png, y, t0, t1)

        def add_png(png, y, t0, t1):
            nonlocal idx
            inputs.extend(["-loop", "1", "-t", f"{total:.3f}", "-i", str(png)])
            ov_items.append((idx, int(y), t0, min(total, t1)))
            idx += 1
        ctx = (plan.get("context") or {}).get("text") if isinstance(plan.get("context"), dict) else None
        if ctx:            # contesto RP (la situazione, mai la battuta): dopo l'apertura, per 2.5 s
            c0 = cold_end or 0.0
            p_ = tmp / "context.png"
            try:
                h_ = make_context_png(ctx, p_)
                if h_:
                    add_png(p_, free_y(keep_small, top_y + top_h + 12, (4, h_ - 4), SAFE_TOP - 4, SAFE_BOTTOM - h_ + 4,
                                       avoid=[b for b in (title_box, word_box) if b]), c0, c0 + 2.5)
            except Exception as e:      # una scritta che non si disegna non deve far fallire il video
                log.warning("context card not drawn (%s)", e)
        for o0, o1, p in spans:          # testo del fermo immagine (<= 3 parole), grande al centro del gioco
            if p["kind"] == "freeze" and p.get("text"):
                p_ = tmp / "freeze.png"
                try:
                    _draw_pop(p["text"].upper(), ACCENT, p_, size=110)
                except Exception as e:
                    log.warning("freeze frame text not drawn (%s)", e)
                    continue
                fy = max(0, min(SAFE_BOTTOM - 260, game_top + game_h // 2 - 130))
                fy = free_y(keep_small, fy, FREEZE_INK, SAFE_TOP - FREEZE_INK[0], SAFE_BOTTOM - FREEZE_INK[1],
                            avoid=[b for b in (title_box, word_box) if b])
                add_png(p_, fy, o0, o1)
        for k, nm in enumerate(plan.get("names") or []):
            if not isinstance(nm, dict) or not nm.get("label") or not isinstance(nm.get("t"), (int, float)):
                continue
            t0 = map_time(nm["t"], tsegs)
            if t0 is None:
                continue
            # colore: la voce che parla a quell'istante (speaker_tags), come i suoi sottotitoli
            near = min(src_words, key=lambda w: abs(w["s"] - nm["t"]), default=None)
            col = _spk_color(near) if near is not None and abs(near["s"] - nm["t"]) < 0.8 else SPK_COLORS[0]
            p_ = tmp / f"name_{k}.png"
            if not _strip_emoji(nm["label"]).replace("*", "").strip():
                continue
            try:
                make_name_png(nm["label"], col, p_)
            except Exception as e:
                log.warning("name %r not drawn (%s)", nm["label"], e)
                continue
            add_png(p_, cap_y - 5, t0, t0 + 1.8)          # subito sopra la parola (al centro a cap_y + 130)
        emo_on = ov.get("emoji", cfg.get("emoji", True)) is not False
        for k, em in enumerate(plan.get("emoji") or [] if emo_on else []):
            if not isinstance(em, dict) or not em.get("emoji") or not isinstance(em.get("t"), (int, float)):
                continue
            t0 = map_time(em["t"], tsegs)
            if t0 is None:
                continue
            p_ = tmp / f"emoji_{k}.png"
            if not make_emoji_png(em["emoji"], p_):
                continue
            t0 = max(0.0, t0 - 0.05)
            # sotto la parola (sopra c'e' spesso la webcam nel Diviso), mai nella fascia bassa coperta dalle piattaforme
            # (dietro la parola come sempre, se serve: si evitano solo volto e streamer)
            add_png(p_, free_y(keep_emoji, min(cap_y + 215, SAFE_BOTTOM - 170), EMOJI_INK, SAFE_TOP - EMOJI_INK[0],
                               SAFE_BOTTOM - EMOJI_INK[1], x=(CAP_CX - EMOJI_HALF_W, CAP_CX + EMOJI_HALF_W), soft=False),
                    t0, t0 + 1.0)
        for k, (li, y, t0, t1) in enumerate(ov_items):
            f.append(f"[{cur}][{li}:v]overlay=0:{y}:enable='between(t,{t0:.3f},{t1:.3f})'[o_new{k}]")
            cur = f"o_new{k}"
        if meme:
            # meme a tutto schermo sopra a gioco, titolo e scritte (i sottotitoli restano sopra): taglio secco
            t0, mfile, md, _ = meme
            inputs.extend(["-i", str(mfile)])
            f.append(f"[{idx}:v]fps={fps},scale={W}:{H}:force_original_aspect_ratio=increase:flags=bicubic,crop={W}:{H},"
                     f"setsar=1,trim=duration={md:.3f},setpts=PTS-STARTPTS+{t0:.3f}/TB[meme_v]")
            f.append(f"[{cur}][meme_v]overlay=0:0:eof_action=pass:enable='between(t,{t0:.3f},{t0 + md:.3f})'[o_meme]")
            cur = "o_meme"
            idx += 1
        f.append(f"[2:v]format=rgba[capv];[{cur}][capv]overlay=0:{cap_y}:eof_action=pass,format=yuv420p,"
                 "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv[vout]")

        t_enc = time.time()
        run(["ffmpeg", "-y", "-v", "error", *inputs,
             "-filter_complex", "sws_flags=lanczos+accurate_rnd+full_chroma_int+full_chroma_inp;" + ";".join(f),
             "-map", "[vout]", "-map", f"{audio_idx}:a",
             "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", str(cfg.get("x264_preset", "medium")), "-crf", "17",
             "-profile:v", "high", "-pix_fmt", "yuv420p", "-maxrate", "16M", "-bufsize", "32M", "-r", str(fps),
             *BT709_TAGS, "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-movflags", "+faststart", str(out_mp4),
             "-map", "[thv]", "-frames:v", "1", "-update", "1", str(tmp / "thumb.png")])
        log.info("final encode: %.1f s", time.time() - t_enc)
        thumb = Path(out_mp4).with_suffix(".jpg")
        try:
            make_thumb(tmp / "thumb.png", header or plan.get("title") or "", thumb, emph)
            log.info("thumbnail at %.2f s (%s)", th_t, th_info)
        except Exception as e:
            log.warning("thumbnail with title failed (%s): using a video frame", e)
            run(["ffmpeg", "-y", "-v", "error", "-ss", f"{th_t:.2f}", "-i", str(out_mp4),
                 "-frames:v", "1", "-vf", f"scale={W}:-2:flags=lanczos", str(thumb)])
        return {"file": str(out_mp4), "thumb": str(thumb), "duration": total, "layout": layout, "facecam": cam, "style": style,
                "voice": [{"t": t, "text": tx_} for t, _, _, tx_ in voices], "language": code,
                "sfx": [{"t": round(t, 2), "kind": it["cat"], "id": it["id"]} for t, it, _ in sfx_items],
                "audio": astats, "zoom_target": target, "burned_subs": subs, "emphasis": sorted(emph),
                "thumb_t": round(th_t, 2), "game_subs": gsub, "music_mood": mood,
                "cap_y": int(cap_y),     # dove stanno i sottotitoli (il critico controlla che non coprano un volto)
                "top_y": int(top_y),     # dove sta il titolo (PNG alto top_h)
                "top_h": int(top_h),
                "keep_clear": [[*map(int, r[:4]), r[4]] for r in keep],    # zone lasciate libere dalle scritte
                "scene": scene_asked if layout == "scene" else None,         # scena Libera di questo video
                "scene_cut_failed": bool(scene_cut_failed),  # scontorno chiesto ma non riuscito (si azzera se riesce)
                **({} if trivial else {"timeline": [{k: (round(v, 3) if isinstance(v, float) else v)
                                                     for k, v in p.items()} for p in tl]}),
                **({"meme": {"t": round(meme[0], 2), "dur": round(meme[2], 2)}} if meme else {})}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- ritocchi a mano dall'editor dell'app (overrides)
# Funzioni pure, usate da render: overrides["captions"], overrides["cam_box"], overrides["game_box"], overrides["rng_seed"].

def apply_caption_edits(words, edits):
    """Correzioni a mano dei sottotitoli, su copie: edits = [{s, from?, i?, w?, spk?}] riferite alle parole gia' pulite
    (clean_caption_words). Si trova la parola con lo stesso inizio (s, +-0.02 s) e, se c'e' `from`, lo stesso testo;
    a parita' vince la piu' vicina all'indice `i`. w cambia solo il testo (i tempi restano), w vuoto toglie la parola,
    spk 0/1 cambia il colore (0 = streamer giallo, 1 = altra voce ciano)."""
    if not edits:
        return words
    out = [dict(w) for w in words]
    drop = set()
    for e in edits:
        if not isinstance(e, dict) or not isinstance(e.get("s"), (int, float)):
            continue
        cand = [k for k, w in enumerate(out) if abs(float(w["s"]) - float(e["s"])) <= 0.02]
        if e.get("from") is not None:
            cand = [k for k in cand if _key(out[k]["w"]) == _key(e["from"])] or cand
        if not cand:
            continue
        i = e.get("i") if isinstance(e.get("i"), int) else cand[0]
        k = min(cand, key=lambda c: abs(c - i))
        if isinstance(e.get("w"), str):
            t = e["w"].strip()
            if t:
                out[k]["w"] = t
            else:
                drop.add(k)
        if e.get("spk") in (0, 1):
            out[k]["spk"] = int(e["spk"])
    return [w for k, w in enumerate(out) if k not in drop]


def fit_box(box, aspect, iw, ih):
    """Riquadro [x,y,w,h] scelto a mano -> stesso centro, rapporto w/h = aspect, dentro al fotogramma, misure pari.
    None se il riquadro non e' valido."""
    try:
        x, y, w, h = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    if w < 16 or h < 16:
        return None
    cx, cy = x + w / 2, y + h / 2
    if w / h > aspect:
        w = h * aspect
    else:
        h = w / aspect
    s = min(1.0, iw / w, ih / h)          # piu' grande della sorgente: si rimpicciolisce tenendo il rapporto
    w, h = max(16, int(w * s) // 2 * 2), max(16, int(h * s) // 2 * 2)
    x = int(min(max(0, cx - w / 2), iw - w)) // 2 * 2
    y = int(min(max(0, cy - h / 2), ih - h)) // 2 * 2
    return [x, y, w, h]


def manual_layout(want, style, ov, info):
    """Inquadratura con la webcam/volto scelti a mano (overrides["cam_box"]) per 'split' e 'face':
    -> (layout, cam_box, cam_h) come _choose_layout, oppure None se non c'e' un riquadro a mano per questo layout.
    Nel Diviso la webcam si mostra intera col rapporto del riquadro scelto (tra 2:5 e 5:2), dentro STACK_CAM_MAX."""
    box = (ov or {}).get("cam_box")
    if not box or want != "split":
        return None
    iw, ih = info["w"], info["h"]
    cam_max = STACK_CAM_MAX.get(style, STACK_CAM_MAX["story"])
    if want == "face":
        cam = fit_box(box, W / H, iw, ih)
        return ("face", cam, cam_max) if cam else None
    try:
        aspect = min(2.5, max(0.4, float(box[2]) / float(box[3])))
    except (TypeError, ValueError, ZeroDivisionError, IndexError):
        return None
    cam = fit_box(box, aspect, iw, ih)
    return ("split", cam, cam_max) if cam else None


def manual_game_crop(ov, out_h, iw, ih, out_w=W):
    """Ritaglio del gioco scelto a mano (overrides["game_box"]) per il riquadro del gioco out_w x out_h nel layout
    'split' (16:9 nel Diviso). -> (x, top, w, h) in pixel della sorgente, col rapporto del riquadro, oppure None."""
    box = (ov or {}).get("game_box")
    if not box:
        return None
    b = fit_box(box, out_w / out_h, iw, ih)
    return tuple(b) if b else None

# ---------------------------------------------------------------- reframe che segue il soggetto (engine/reframe.py)
# Usate da render nei layout 'full' e 'split' (fascia del gioco). cfg['reframe_track'] = auto|on|off|cinematic,
# per clip overrides['track'] (stessi valori); un ritaglio scelto a mano (overrides['game_box']) vince sempre.

def reframe_path(raw, segs, info, cw, cfg, ov, facecam=None, cam=None):
    """Percorso del bordo sinistro della finestra larga `cw` che segue il soggetto: [(t_video_finale, x)] o None (fissa)."""
    import reframe
    if (ov or {}).get("game_box"):
        return None
    mode = reframe.track_mode(cfg, ov)
    if mode == "off" or cw >= info["w"]:
        return None
    known = _cam_cache.get(_file_key(raw)) or _side_read(raw).get("cam") or {}
    cams = _reframe_cams(raw, cam, facecam, known)
    boxes = list(cams)
    try:
        boxes += [o["box"] for o in get_overlays(raw, known or None)]
    except Exception as e:
        log.warning("reframe: stream graphics not read (%s)", e)
    t0 = time.time()
    try:
        pts, st = reframe.track_path(raw, segs, info["w"], info["h"], cw, mode, boxes)
    except Exception as e:
        log.warning("reframe: analysis failed (%s), fixed crop", e)
        return None
    if pts and cams:
        # la finestra non mostra della webcam/avatar sopra al gioco piu' del ritaglio fisso (non ci scivola sopra)
        n0 = (min(x for _, x in pts), max(x for _, x in pts))
        pts = reframe.clamp_path(pts, info["w"], cw, cams)
        st["cam_clamp"] = None if pts is None else (round(min(x for _, x in pts)), round(max(x for _, x in pts)))
        st["range_before"] = (round(n0[0]), round(n0[1]))
    log.info("reframe %s: %s in %.1fs", mode, st, time.time() - t0)
    return pts


def _reframe_cams(raw, cam=None, facecam=None, known=None):
    """Riquadri della webcam/avatar sopra al gioco (scelti, passati o in cache) per il reframe."""
    if known is None:
        known = _cam_cache.get(_file_key(raw)) or _side_read(raw).get("cam") or {}
    out = []
    for b in (cam, facecam if isinstance(facecam, (list, tuple)) else None, (known or {}).get("box")):
        if isinstance(b, (list, tuple)) and len(b) == 4 and list(b) not in [list(x) for x in out]:
            out.append(b)
    return out


def reframe_range(pts):
    """(min, max) del bordo sinistro lungo il percorso, per overlay_trim; None se il ritaglio e' fisso."""
    return (min(x for _, x in pts), max(x for _, x in pts)) if pts else None


def reframe_expr(pts, cw_from, cw, iw, cams=()):
    """Espressione ffmpeg per crop x, col percorso calcolato per `cw_from` adattato alla larghezza finale `cw`
    (e di nuovo tenuto lontano dalle webcam `cams` con la larghezza finale)."""
    import reframe
    pts = reframe.shift_path(pts, (cw_from - cw) / 2, iw, cw)
    lim = reframe.cam_limits(iw, cw, cams) if cams else None
    if lim:
        pts = [(t, float(min(lim[1], max(lim[0], x)))) for t, x in pts]
    return reframe.crop_expr(pts)
