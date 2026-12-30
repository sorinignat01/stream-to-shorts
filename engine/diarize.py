"""Chi parla: separa le voci di un clip (streamer contro gli altri personaggi/giocatori).

Gira nel venv separato .venv-voice (torch + chatterbox-tts), chiamato da editor.render come sottoprocesso.
stdin:  {"wav": "audio.wav", "segs": [[s, e], ...], "ref": [256 float] | null}   (secondi; wav letto mono 16 kHz;
        ref = impronta salvata dello streamer, se c'e')
stdout: {"labels": [0, 1, 0, ...], "uncertain": null | "motivo", "how": "ref"|"loud"|"dominant",
         "streamer_emb": [...], "streamer_mass": s, ...}      0 = streamer, 1 = tutti gli altri (due colori)

Ogni tratto diventa un'impronta vocale (VoiceEncoder di Chatterbox, ve.pt); i tratti corti si allungano ripetendoli
fino a 1.6 s. Raggruppamento avido per somiglianza del coseno contro i centroidi, poi due giri di riassegnazione;
i gruppi piccolissimi e i tratti troppo corti per un'impronta affidabile prendono l'etichetta del vicino.
Lo streamer: i gruppi simili all'impronta salvata; senza impronta il gruppo piu' forte (microfono vicino) tra quelli
con abbastanza parlato, altrimenti chi parla di piu'. Se la separazione non convince, "uncertain" dice perche'.
"""
import json
import sys
import warnings

warnings.filterwarnings("ignore")

SR = 16000
MIN_LEN = 1.6          # s: durata minima di un'impronta (i tratti corti si ripetono)
SHORT = 0.45           # s: sotto questa durata il tratto eredita l'etichetta del vicino
FOUND = 1.0            # s: solo i tratti almeno cosi' lunghi possono aprire un nuovo gruppo (una nuova voce)
THR = 0.74             # somiglianza minima per entrare in un gruppo esistente
MERGE = 0.80          # due gruppi con centroidi cosi' simili sono la stessa voce
MAX_SPK = 4
# Misure su clip veri (audio di gioco + microfono): voci diverse hanno centroidi a 0.69-0.77, i tratti lunghi
# di una stessa voce stanno a 0.85-0.95 dal proprio centroide.


def _load_wav(path):
    import numpy as np
    import soundfile as sf
    a, sr = sf.read(path, dtype="float32", always_2d=True)
    a = a.mean(axis=1)
    if sr != SR:
        import librosa
        a = librosa.resample(a, orig_sr=sr, target_sr=SR, res_type="kaiser_fast")
    return np.ascontiguousarray(a, dtype=np.float32)


def _encoder():
    import torch
    from huggingface_hub import hf_hub_download
    from chatterbox.models.voice_encoder import VoiceEncoder
    try:
        p = hf_hub_download("ResembleAI/chatterbox", "ve.pt", local_files_only=True)
    except Exception:
        p = hf_hub_download("ResembleAI/chatterbox", "ve.pt")
    ve = VoiceEncoder()
    ve.load_state_dict(torch.load(p, map_location="cpu", weights_only=True))
    return ve.eval()


def embed(audio, segs):
    """Impronte L2-normalizzate dei tratti (None per quelli quasi muti)."""
    import numpy as np
    import librosa
    wavs, ok = [], []
    for s, e in segs:
        x = audio[max(0, int(s * SR)):max(0, int(e * SR))]
        if len(x) > SR * 0.2:
            x = librosa.effects.trim(x, top_db=30)[0]
        if len(x) < SR * 0.15 or float(np.abs(x).max(initial=0)) < 1e-3:
            ok.append(False)
            continue
        x = x / (np.abs(x).max() + 1e-6) * 0.9
        if len(x) < MIN_LEN * SR:
            x = np.tile(x, int(np.ceil(MIN_LEN * SR / len(x))))[: int(MIN_LEN * SR)]
        wavs.append(x)
        ok.append(True)
    out = [None] * len(segs)
    if wavs:
        ve = _encoder()
        em = ve.embeds_from_wavs(wavs, SR, trim_top_db=None)
        it = iter(em)
        for i, g in enumerate(ok):
            if g:
                v = next(it)
                out[i] = v / (np.linalg.norm(v) + 1e-9)
    return out


def cluster(embs, durs, thr=THR):
    import numpy as np
    idx = [i for i, v in enumerate(embs) if v is not None and durs[i] >= SHORT]
    labels = [-1] * len(embs)
    if not idx:
        return [0] * len(embs), []
    # i tratti lunghi per primi: fondano i gruppi con impronte affidabili
    order = sorted(idx, key=lambda i: -durs[i])
    cents, mass = [], []
    for i in order:
        v = embs[i]
        sims = [float(c @ v) for c in cents]
        j = int(np.argmax(sims)) if sims else -1
        # i tratti corti (ripetuti per arrivare a 1.6 s) si somigliano tra loro per artificio: non fondano gruppi
        if j >= 0 and (sims[j] >= thr or durs[i] < FOUND):
            labels[i] = j
        else:
            labels[i] = len(cents)
            cents.append(None)
            mass.append(0.0)
        j = labels[i]
        w = durs[i]
        c = v * w if cents[j] is None else cents[j] * mass[j] + v * w
        mass[j] += w
        cents[j] = c / (np.linalg.norm(c) + 1e-9)
    # due giri di riassegnazione al centroide piu' vicino
    for _ in range(2):
        for i in idx:
            sims = [float(c @ embs[i]) for c in cents]
            labels[i] = int(np.argmax(sims))
        cents, mass, remap = [], [], {}
        for j in sorted(set(labels[i] for i in idx)):
            members = [i for i in idx if labels[i] == j]
            c = sum(embs[i] * durs[i] for i in members)
            remap[j] = len(cents)
            cents.append(c / (np.linalg.norm(c) + 1e-9))
            mass.append(sum(durs[i] for i in members))
        for i in idx:
            labels[i] = remap[labels[i]]
    # gruppi gemelli (centroidi molto simili) si fondono; gruppi con meno di 0.8 s di parlato vanno al piu' vicino
    changed = True
    while changed and len(cents) > 1:
        changed = False
        best = None
        for a in range(len(cents)):
            for b in range(a + 1, len(cents)):
                s = float(cents[a] @ cents[b])
                if best is None or s > best[0]:
                    best = (s, a, b)
        # gruppo debole: poco parlato, oppure un solo tratto non lunghissimo (spesso e' rumore o una risata)
        count = [sum(1 for i in idx if labels[i] == j) for j in range(len(cents))]
        weak = [mass[j] < 0.8 or (count[j] == 1 and mass[j] < 2.0) for j in range(len(cents))]
        small = min(range(len(cents)), key=lambda j: (not weak[j], mass[j]))
        if best[0] >= MERGE or weak[small] or len(cents) > MAX_SPK:
            if weak[small] or len(cents) > MAX_SPK:
                a = small
                b = max((j for j in range(len(cents)) if j != a), key=lambda j: float(cents[j] @ cents[a]))
            else:
                _, a, b = best
            for i in idx:
                if labels[i] == a:
                    labels[i] = b
            members = [i for i in idx if labels[i] == b]
            c = sum(embs[i] * durs[i] for i in members)
            cents[b] = c / (np.linalg.norm(c) + 1e-9)
            mass[b] = sum(durs[i] for i in members)
            del cents[a], mass[a]
            for i in idx:
                if labels[i] > a:
                    labels[i] -= 1
            changed = True
    # 0 = chi parla di piu'
    rank = sorted(range(len(cents)), key=lambda j: -mass[j])
    new = {j: r for r, j in enumerate(rank)}
    for i in idx:
        labels[i] = new[labels[i]]
    cents = [cents[j] for j in rank]
    return labels, cents


def fill_short(labels, segs):
    """I tratti senza etichetta prendono quella del vicino piu' prossimo nel tempo."""
    known = [i for i, l in enumerate(labels) if l >= 0]
    if not known:
        return [0] * len(labels)
    out = list(labels)
    for i, l in enumerate(labels):
        if l >= 0:
            continue
        j = min(known, key=lambda k: min(abs(segs[k][0] - segs[i][1]), abs(segs[i][0] - segs[k][1])))
        out[i] = labels[j]
    return out


REF_THR = 0.80         # un gruppo e' lo streamer se somiglia cosi' all'impronta salvata dello streamer
CAND = 0.4             # senza impronta: candidati streamer i gruppi con almeno il 40% del parlato del gruppo maggiore
LOUD_DB = 1.5          # ... e tra i candidati vince il piu' forte (microfono vicino) se stacca di tanto gli altri
TIE = 0.02             # un tratto passa agli "altri" solo se e' piu' vicino al loro centroide di cosi'
VERSION = 2


def _level(audio, s, e):
    import numpy as np
    x = audio[max(0, int(s * SR)):max(0, int(e * SR))]
    return float(20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)) if len(x) > SR * 0.1 else None


def pick_streamer(cents, mass, level, ref=None):
    """Gruppi che sono lo streamer. Con l'impronta salvata: quelli che le somigliano (>= REF_THR). Altrimenti (o se
    nessuno somiglia): tra i gruppi con abbastanza parlato il piu' forte, se stacca di LOUD_DB, se no il maggiore."""
    import numpy as np
    if ref is not None and len(cents):
        r = np.asarray(ref, dtype=np.float32)
        r = r / (np.linalg.norm(r) + 1e-9)
        sims = [float(c @ r) for c in cents]
        hit = {j for j, v in enumerate(sims) if v >= REF_THR}
        if hit:
            return hit, "ref", sims
    big = max(range(len(cents)), key=lambda j: mass[j])
    cand = [j for j in range(len(cents)) if mass[j] >= CAND * mass[big] and level[j] is not None]
    loud = max(cand, key=lambda j: level[j]) if cand else big
    if loud != big and level[big] is not None and level[loud] - level[big] >= LOUD_DB:
        return {loud}, "loud", None
    return {big}, "dominant", None


def two_way(embs, durs, segs, labels, cents, streamer):
    """0 = streamer, 1 = tutti gli altri. Un tratto va agli altri solo se e' chiaramente piu' vicino a loro; un tratto
    corto isolato tra due vicini uguali prende la loro etichetta (niente colore che salta a meta' frase)."""
    import numpy as np
    sc = sum(cents[j] * 1.0 for j in streamer)
    sc = sc / (np.linalg.norm(sc) + 1e-9)
    others = [c for j, c in enumerate(cents) if j not in streamer]
    out = []
    for i, l in enumerate(labels):
        lab = 0 if l in streamer else 1
        v = embs[i]
        if lab == 1 and v is not None and others:
            if float(sc @ v) >= max(float(c @ v) for c in others) - TIE:
                lab = 0
        out.append(lab)
    for i in range(1, len(out) - 1):
        a, b = out[i - 1], out[i + 1]
        if a == b != out[i] and durs[i] < 1.0 and segs[i][0] - segs[i - 1][1] < 0.4 and segs[i + 1][0] - segs[i][1] < 0.4:
            out[i] = a
    return out, sc


def gate(lab2, durs, csim):
    """Motivo per cui la separazione non e' affidabile (-> un solo colore), oppure None."""
    other = sum(d for d, l in zip(durs, lab2) if l == 1)
    tot = sum(durs) or 1.0
    if other < 1.0 or other / tot < 0.05:
        return "altre voci quasi assenti"
    if csim is not None and csim >= 0.82:
        return "voices too similar"
    n = len(lab2)
    flips = sum(1 for a, b in zip(lab2, lab2[1:]) if a != b)
    if n >= 6 and flips / (n - 1) > 0.5:
        return "etichette instabili"
    return None


def diarize(wav, segs, thr=THR, ref=None, subs=None):
    """subs: per tratto, True se sullo schermo c'e' un sottotitolo del gioco (la voce e' del gioco, non dello streamer)."""
    import numpy as np
    audio = _load_wav(wav)
    segs = [(float(s), float(e)) for s, e in segs]
    durs = [max(0.0, e - s) for s, e in segs]
    embs = embed(audio, segs)
    labels, cents = cluster(embs, durs, thr)
    labels = fill_short(labels, segs)
    subs = [bool(x) for x in subs] if subs and len(subs) == len(segs) else [False] * len(segs)
    res = {"v": VERSION, "n_spk": len(cents) or 1, "labels": [0] * len(segs), "uncertain": None, "how": None,
           "streamer_emb": None, "streamer_mass": 0.0}
    if not cents:
        res["uncertain"] = "no voiceprint"
        return res
    # le battute sottotitolate sono del gioco: non votano per lo streamer (a meno che non ci sia altro)
    vote = [not x for x in subs] if not all(subs) else [True] * len(segs)
    mass = [sum(d for d, l, v in zip(durs, labels, vote) if l == j and v) for j in range(len(cents))]
    if not any(mass):
        mass = [sum(d for d, l in zip(durs, labels) if l == j) for j in range(len(cents))]
    lv = []
    for j in range(len(cents)):
        xs = [(_level(audio, s, e), d) for (s, e), d, l, v in zip(segs, durs, labels, vote) if l == j and d >= 0.3 and v]
        xs = [(v, d) for v, d in xs if v is not None]
        lv.append(sum(v * d for v, d in xs) / sum(d for _, d in xs) if xs else None)
    streamer, how, rsims = pick_streamer(cents, mass, lv, ref)
    lab2, sc = two_way(embs, durs, segs, labels, cents, streamer)
    others = [c for j, c in enumerate(cents) if j not in streamer]
    csim = max(float(sc @ c) for c in others) if others else None
    lab2 = [1 if x else l for l, x in zip(lab2, subs)]
    why = gate(lab2, durs, csim)
    if why and any(subs) and gate([int(x) for x in subs], durs, None) is None:
        lab2, why, how = [int(x) for x in subs], None, how + "+subs-only"   # voci simili: restano i sottotitoli
    elif any(subs):
        how += "+subs"
    # impronta dello streamer per le clip successive: solo dai tratti lunghi
    good = [(embs[i], durs[i]) for i, l in enumerate(lab2)
            if l == 0 and not subs[i] and embs[i] is not None and durs[i] >= 1.0]
    if good:
        e = sum(v * d for v, d in good)
        res["streamer_emb"] = [round(float(x), 5) for x in e / (np.linalg.norm(e) + 1e-9)]
        res["streamer_mass"] = round(sum(d for _, d in good), 2)
    res.update({"labels": lab2, "how": how, "uncertain": why, "subs": sum(subs),
                "levels": [None if v is None else round(v, 1) for v in lv], "mass": [round(m, 2) for m in mass],
                "streamer_clusters": sorted(streamer), "streamer_other_sim": None if csim is None else round(csim, 3),
                "ref_sims": None if rsims is None else [round(v, 3) for v in rsims],
                "centroid_sims": [[round(float(a @ b), 2) for b in cents] for a in cents]})
    return res


def main():
    req = json.loads(sys.stdin.read())
    res = diarize(req["wav"], req.get("segs") or [], float(req.get("thr") or THR), req.get("ref"), req.get("subs"))
    sys.stdout.write(json.dumps(res))


if __name__ == "__main__":
    main()
