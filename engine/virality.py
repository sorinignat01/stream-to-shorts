"""Punteggio di viralita' (0-100) per idee e video, con i motivi in italiano.

Uso:  python engine/virality.py --data D [--config C]
      -> {"event": "virality", "ideas": {id: {score, parts, why}}, "clips": {id: {score, parts, why}}}

Funzione pura: viral_score(idea_o_clip, moments) -> {"score": 0-100, "parts": {...}, "why": [...]}
- idea: un elemento di library/ideas.json (score del regista 1-10, items con "moment" = id del momento)
- clip: un clip.json (plan.viral_score 1-10, idea = id dell'idea, items/source_start/source_end, duration)
- moments: tutti i momenti della libreria (lista o dict id -> momento): servono anche per contare le gag ricorrenti.
score = 10 x voto 1-10 (Claude/regista, tenuto vicino ai momenti) + aggiustamenti; 70 = 7/10 = soglia (BAR).
I pezzi che mancano (niente segnali chat/risate, niente momenti) non contano ne' a favore ne' contro. Nessuna dipendenza da engine.py / editor.py: legge solo i file JSON."""
import argparse
import json
import sys
from pathlib import Path

# Calibrato sui video veri (11-19/11): il voto di Claude sul video separa da solo quello che l'utente pubblica (8)
# da quello che scarta (6, 8 su 8). Il punteggio 0-100 e' quindi 10 x quel voto (tenuto vicino ai momenti) piu'
# pochi aggiustamenti: cosi' 70 = 7/10 = la stessa soglia del motore, della creazione automatica e del colore.
MIN_SCORE = 7          # voto minimo 1-10: sotto non si crea nulla in automatico
BAR = 10 * MIN_SCORE   # 70
ADJ = {
    "hook_none": -5,   # nessun gancio: i primi 2 s decidono se si scorre via
    "hook_title": -2,  # solo titolo, niente voce
    "length": -3,      # fuori da 12-60 s
    "unverified": -3,  # momenti non guardati sul video
    "chat": 3,         # chat esplosa (>= 0.8): il segnale che segue di piu' il voto vero
    "chat_dead": -3,   # c'era la chat ma non ha reagito (< 0.15)
    "laugh": 2,        # risate nell'audio (prob >= 0.25)
    "gag": 2,          # gag ricorrente (2+ volte)
}
ADJ_RANGE = (-10, 5)   # gli aggiustamenti non spostano piu' di un punto di voto in su
PART_ORDER = ("chat", "hook", "duration", "laugh", "verified", "gag")
LENGTH_OK = (12.0, 60.0)
# vecchi pesi (prima della calibrazione), lasciati solo come riferimento: non si usano piu'
WEIGHTS = {"claude": 40, "chat": 16, "hook": 10, "duration": 10, "laugh": 8, "verified": 6, "gag": 6, "loud": 4}
SWEET = (20.0, 45.0)


def _num(x, default=None):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v if v == v else default    # NaN -> default


def _clip01(x):
    return max(0.0, min(1.0, x))


def _score10(x):
    """Voto 1-10 -> 0..1 (None se manca): 3 o meno = 0, 9 o piu' = 1 (la scala di Claude sta quasi tutta tra 4 e 8)."""
    v = _num(x)
    return None if v is None else _clip01((v - 3.0) / 6.0)


def _gag_key(g):
    g = " ".join(str(g or "").lower().split()).strip(" .,'\"")
    return "" if g in ("", "none", "n/a", "-", "no") else g


def _as_list(moments):
    if not moments:
        return []
    if isinstance(moments, dict):
        return [m for m in moments.values() if isinstance(m, dict)]
    return [m for m in moments if isinstance(m, dict)]


def duration_fit(sec):
    """1 tra 20 e 45 s; scende a 0 a 8 s (troppo corto) e a 90 s (troppo lungo)."""
    lo, hi = SWEET
    if sec <= 0:
        return 0.0
    if sec < lo:
        return _clip01((sec - 8.0) / (lo - 8.0))
    if sec <= hi:
        return 1.0
    return _clip01(1.0 - (sec - hi) / (90.0 - hi))


def _overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def resolve_moments(obj, moments):
    """Momenti usati da un'idea o da un video: per id (items[].moment), altrimenti per sovrapposizione di
    tempi sulla stessa sorgente (clip senza idea: source/source_start/source_end, o items con source/start/end)."""
    pool = _as_list(moments)
    by_id = {m.get("id"): m for m in pool if m.get("id")}
    out, seen = [], set()
    items = obj.get("items") if isinstance(obj.get("items"), list) else []
    for it in items:
        mid = it.get("moment") if isinstance(it, dict) else None
        if mid in by_id and mid not in seen:
            out.append(by_id[mid])
            seen.add(mid)
    if out:
        return out
    ranges = []
    for it in items:
        if isinstance(it, dict) and it.get("source") and _num(it.get("start")) is not None:
            ranges.append((it["source"], _num(it["start"]), _num(it.get("end"), _num(it["start"]) + 10)))
    if not ranges and obj.get("source") and _num(obj.get("source_start")) is not None:
        ranges.append((obj["source"], _num(obj["source_start"]), _num(obj.get("source_end"), _num(obj["source_start"]) + 30)))
    for src, a, b in ranges:
        best, ov = None, 0.0
        for m in pool:
            if m.get("_path") and str(m["_path"]) != str(src) and Path(str(m["_path"])).name != Path(str(src)).name:
                continue
            if not m.get("_path"):
                continue
            o = _overlap(a, b, _num(m.get("start"), 0), _num(m.get("end"), 0))
            if o > ov:
                best, ov = m, o
        if best is not None and id(best) not in seen:
            out.append(best)
            seen.add(id(best))
    return out


def _length(obj):
    """Durata del video (s): quella vera del clip, altrimenti stimata dagli items dell'idea."""
    d = _num(obj.get("duration"))
    if d and d > 0:
        return d
    items = [it for it in (obj.get("items") or []) if isinstance(it, dict)]
    tot = sum(max(0.0, _num(it.get("end"), 0) - _num(it.get("start"), 0)) for it in items)
    if not tot:
        return None
    fmt = obj.get("format") or obj.get("kind") or "single"
    # singolo: il montaggio tiene circa il tratto scelto; formati a piu' parti: intro + 1 s di stacco per item
    return tot if fmt in ("single", "clip") else tot + 3.0 + len(items)


def _hook(obj):
    plan = obj.get("plan") if isinstance(obj.get("plan"), dict) else {}
    voice = (obj.get("intro_voice") or plan.get("hook_voice") or plan.get("intro_voice") or "").strip()
    head = (obj.get("header") or plan.get("header") or plan.get("title") or "").replace("*", "").strip()
    if voice:
        return 1.0, voice
    if plan.get("style") == "reaction":      # reaction: niente gancio parlato per scelta (EDITOR_RULES)
        return 1.0, head
    if head:
        return 0.5, head
    return 0.0, ""


def _gag_stem(k):
    return frozenset(w[:-3] if w.endswith("ing") and len(w) > 5 else w[:-1] if w.endswith("s") and len(w) > 3 else w
                     for w in k.split())


def gag_clusters(keys):
    """Chiave gag normalizzata -> chiave rappresentante: unisce le varianti in cui le parole di una stanno tutte
    nell'altra ("feng shui" e "cal feng shui", "pizza" e "pizzas"). Prudente: la piu' corta deve avere almeno 2
    parole (una parola sola, es. "lucia", non si mangia "lucia money" e "lucia car"), salvo singolare/plurale."""
    ks = sorted({_gag_key(k) for k in keys if _gag_key(k)}, key=lambda k: (len(k.split()), k))
    rep = {}

    def same(a, b):
        sa, sb = _gag_stem(a), _gag_stem(b)
        if sa == sb:
            return True
        small, big = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
        return len(small) >= 2 and small <= big
    for k in ks:
        rep[k] = next((r for r in dict.fromkeys(rep.values()) if same(r, k)), k)
    return rep


def _gag_counts(pool):
    rep = gag_clusters(m.get("gag") for m in pool)
    counts = {}
    for m in pool:
        k = _gag_key(m.get("gag"))
        if k:
            counts[rep[k]] = counts.get(rep[k], 0) + 1
    return rep, counts


def _is_single(obj, n_scores):
    fmt = str(obj.get("format") or obj.get("kind") or "single").lower()
    return fmt in ("single", "clip") or n_scores <= 1


def _base10(obj, ms, gag_counts=None, rep=None):
    """Voto 1-10 su cui si basa il punteggio: quello di Claude sul video (plan.viral_score) o del regista (score),
    tenuto vicino a quello che i momenti valgono davvero:
    - singolo: al massimo 1 sopra il momento migliore;
    - piu' parti (classifica, compilation, storytime...): al massimo 1 sopra 0.5*migliore + 0.5*media + 0.5,
      e al massimo 6 se un pezzo vale meno di 5 (tranne le occorrenze di una gag ricorrente).
    None se non c'e' nessun voto."""
    plan = obj.get("plan") if isinstance(obj.get("plan"), dict) else None
    d = _num(plan.get("viral_score"), _num(obj.get("score"))) if plan is not None else _num(obj.get("score"))
    s = [x for x in (_num(m.get("score")) for m in ms) if x is not None]
    if not s:
        return d
    cap = 10.0
    if _is_single(obj, len(s)):
        mat = max(s)
    else:
        mat = 0.5 * max(s) + 0.5 * sum(s) / len(s) + 0.5
        gag_counts, rep = gag_counts or {}, rep or {}

        def recurring(m):
            k = _gag_key(m.get("gag"))
            return bool(k) and gag_counts.get(rep.get(k, k), 0) >= 2
        if any(_num(m.get("score")) is not None and _num(m.get("score")) < 5 and not recurring(m) for m in ms):
            cap = 6.0
    cap = min(cap, mat + 1.0)
    return min(d, cap) if d is not None else min(mat, cap)


def viral_score(obj, moments, bar=None):
    """{"score": int 0-100, "parts": {pezzo: punti}, "why": [motivi], "level": hi|mid|lo, "below_bar": bool}.
    score = 10 x voto di base (vedi _base10) + aggiustamenti (gancio, durata, verifica, chat, risate, gag) tenuti
    tra -10 e +5: un 7 onesto con gancio parlato vale 70, cioe' il 7/10 della soglia. Deterministica."""
    obj = obj if isinstance(obj, dict) else {}
    bar = BAR if bar is None else bar
    pool = _as_list(moments)
    ms = resolve_moments(obj, pool)
    plan = obj.get("plan") if isinstance(obj.get("plan"), dict) else {}
    rep, gags = _gag_counts(pool)
    adj, why = {}, []

    base = _base10(obj, ms, gags, rep)
    if base is not None:
        raw = [_num(m.get("score")) for m in ms if _num(m.get("score")) is not None]
        d_raw = _num(obj.get("score")) if "plan" not in obj else _num(plan.get("viral_score"), _num(obj.get("score")))
        bits = ([f"moments {sum(raw) / len(raw):.0f}" if len(raw) > 1 else f"moment {raw[0]:.0f}"] if raw else []) + \
               ([f"video {d_raw:.0f}"] if d_raw is not None else [])
        best = ", ".join(bits)
        if base >= 7:
            why.append(f"Claude rates it high ({best} out of 10)")
        elif base < 6:
            why.append(f"Claude's rating is low ({best} out of 10)")
        else:
            why.append(f"Claude's rating is below 7 ({best} out of 10)")
        if d_raw is not None and base < d_raw - 0.25:
            why.append(f"Rating capped by the moments: worth {base:.1f} out of 10")

    if ms:
        ver = sum(1 for m in ms if m.get("verified")) / len(ms)
        adj["verified"] = 0 if ver >= 1 else ADJ["unverified"]
        if ver >= 1:
            why.append("Moments checked on the video" if len(ms) > 1 else "Moment checked on the video")
        elif ver == 0:
            why.append("Moment not checked on the video")
        else:
            why.append("Not all the moments are checked")

    sigs = [m.get("signals") for m in ms if isinstance(m.get("signals"), dict)]
    chat = [v for v in (_num(s.get("chat")) for s in sigs) if v is not None]
    laugh = [v for v in (_num(s.get("laugh")) for s in sigs) if v is not None]
    if chat:     # chat assente (live senza chat): neutra; chat presente ma ferma: conta contro
        c = _clip01(max(chat))
        adj["chat"] = ADJ["chat"] if c >= 0.8 else ADJ["chat_dead"] if c < 0.15 else 0
        if c >= 0.8:
            why.append("The chat exploded with laughter")
        elif c >= 0.4:
            why.append("The chat laughed")
        elif c < 0.15:
            why.append("The chat did not react")
    if laugh:
        adj["laugh"] = ADJ["laugh"] if max(laugh) >= 0.25 else 0
        if max(laugh) >= 0.25:
            why.append("Laughs can be heard in the audio")
    # il volume non conta: sui momenti veri non dice nulla (forte non vuol dire divertente)

    h, _ = _hook(obj)
    adj["hook"] = 0 if h >= 1 else ADJ["hook_title"] if h > 0 else ADJ["hook_none"]
    if h >= 1:
        why.append("Spoken hook in the first seconds")
    elif h > 0:
        why.append("Title only, no spoken hook")
    else:
        why.append("No opening hook")

    mine = sorted({rep.get(_gag_key(m.get("gag"))) for m in ms if _gag_key(m.get("gag"))}, key=lambda g: (-gags.get(g, 0), g))
    if mine:
        n = gags.get(mine[0], 1)
        adj["gag"] = ADJ["gag"] if n >= 2 else 0
        if n >= 2:
            why.append(f"Running gag: {mine[0]} ({n} times)")

    ln = _length(obj)
    if ln:
        lo, hi = LENGTH_OK
        est = not (_num(obj.get("duration")) or 0) > 0      # durata stimata dagli items: conta solo se molto fuori
        adj["duration"] = 0 if (lo <= ln <= hi or (est and 10 <= ln <= 75)) else ADJ["length"]
        if ln < lo:
            why.append(f"Too short ({ln:.0f} s)")
        elif ln < SWEET[0]:
            why.append(f"A bit short but fine ({ln:.0f} s)")
        elif ln <= SWEET[1]:
            why.append(f"Ideal length ({ln:.0f} s)")
        elif ln <= hi:
            why.append(f"A bit long ({ln:.0f} s)")
        else:
            why.append(f"Too long ({ln:.0f} s)")

    order = {"Claude": 0, "Rating": 0, "The chat": 1, "Spoken": 2, "Title only": 2, "No opening": 2, "Ideal": 3, "A bit": 3,
             "Too": 3, "Laughs": 4, "Moment": 5, "Moments": 5, "Not all": 5, "Running": 6}
    why.sort(key=lambda w: next((v for k, v in order.items() if w.startswith(k)), 9))
    if base is None:
        return {"score": 0, "parts": {}, "why": why[:6], "level": level(0, bar), "below_bar": True}
    tot = sum(adj.values())
    capped = max(ADJ_RANGE[0], min(ADJ_RANGE[1], tot))
    parts = {"claude": round(10.0 * base, 1), **{k: float(adj[k]) for k in PART_ORDER if k in adj}}
    if capped != tot:
        parts["tetto"] = float(capped - tot)
    score = max(0, min(100, int(round(10.0 * base + capped))))
    if 10.0 * base < bar and score >= bar:      # i bonus non portano sopra il 7 un voto che vale meno di 7
        parts["tetto"] = parts.get("tetto", 0.0) + float(bar - 1 - score)
        score = bar - 1
    return {"score": score, "parts": parts, "why": why[:6], "level": level(score, bar), "below_bar": score < bar}


def level(score, bar=None):
    """'hi' (>= soglia, 70 = 7/10: verde, si puo' fare), 'mid' (fino a 10 sotto: giallo, sotto il 7), 'lo' (grigio)."""
    bar = BAR if bar is None else bar
    return "hi" if score >= bar else "mid" if score >= bar - 10 else "lo"


def bar_for(cfg=None):
    """Soglia 0-100 da cfg.min_viral_score (1-10), mai sotto il 7: 70."""
    try:
        v = int((cfg or {}).get("min_viral_score", MIN_SCORE))
    except (TypeError, ValueError):
        v = MIN_SCORE
    return 10 * max(MIN_SCORE, v)


def passes(obj, moments, cfg=None):
    """True se l'idea / il video arriva alla soglia (70 = 7/10). Per il regista e la creazione automatica."""
    return viral_score(obj, moments, bar_for(cfg))["score"] >= bar_for(cfg)


def gate_ideas(ideas, moments, cfg=None):
    """(tenute, scartate) tra le idee proposte dal regista: una resta solo se il voto del regista e' almeno il
    minimo (mai sotto 7) e il punteggio 0-100 (che lo tiene vicino a quanto valgono i momenti) arriva alla soglia.
    Alle tenute aggiunge 'viral' (il punteggio 0-100); alle scartate anche 'drop_why'."""
    bar = bar_for(cfg)
    keep, drop = [], []
    for i in ideas or []:
        if not isinstance(i, dict):
            continue
        r = viral_score(i, moments, bar)
        own = _num(i.get("score"), 0)
        if own * 10 >= bar and r["score"] >= bar:
            keep.append({**i, "viral": r["score"]})
        else:
            why = f"rating {own:.0f}/10" if own * 10 < bar else f"worth {r['score']}/100 with the moments it uses"
            drop.append({**i, "viral": r["score"], "drop_why": f"below {bar // 10}: {why}"})
    return keep, drop


def plan_score(plan, duration=None, moments=None, idea=None):
    """Punteggio 0-100 di un piano di montaggio appena fatto (prima del rendering). duration: durata stimata del
    taglio (se manca, la somma dei segments del piano). idea: l'idea da cui viene (per i suoi momenti e la voce)."""
    plan = plan if isinstance(plan, dict) else {}
    if duration is None:
        tot = 0.0
        for s in plan.get("segments") or []:
            if isinstance(s, (list, tuple)) and len(s) >= 2:
                tot += max(0.0, (_num(s[1], 0) - _num(s[0], 0)))
            elif isinstance(s, dict):
                tot += max(0.0, _num(s.get("end"), 0) - _num(s.get("start"), 0))
        duration = min(max(tot, 12.0), 50.0) if tot else None   # come editor.sanitize_plan (CLIP_MIN/CLIP_MAX)
    obj = {"plan": plan, "duration": duration}
    if isinstance(idea, dict):
        obj.update({k: idea[k] for k in ("items", "format", "intro_voice") if k in idea})
    return viral_score(obj, moments or [])


# ---------------------------------------------------------------- libreria

def _read(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def library_moments(data):
    """Tutti i momenti di library/sources/*/source.json, con _sid e _path (per legare i clip senza idea)."""
    out = []
    for f in sorted((Path(data) / "library" / "sources").glob("*/source.json")):
        s = _read(f)
        if not isinstance(s, dict):
            continue
        for m in s.get("moments") or []:
            if isinstance(m, dict):
                out.append({**m, "_sid": s.get("sid"), "_path": s.get("path"), "_streamer": s.get("streamer")})
    return out


def score_library(data, bar=None):
    """{"ideas": {id: risultato}, "clips": {id: risultato}, "bar": soglia} per tutta la cartella dati."""
    bar = BAR if bar is None else bar
    moments = library_moments(data)
    ideas = _read(Path(data) / "library" / "ideas.json")
    ideas = ideas if isinstance(ideas, list) else []
    by_idea = {i.get("id"): i for i in ideas if isinstance(i, dict)}
    out = {"ideas": {}, "clips": {}, "bar": bar}
    for i in by_idea.values():
        if i.get("id"):
            out["ideas"][i["id"]] = viral_score(i, moments, bar)
    for f in sorted((Path(data) / "clips").glob("*/clip.json")):
        c = _read(f)
        if not isinstance(c, dict):
            continue
        cid = c.get("id") or f.parent.name
        idea = by_idea.get(c.get("idea")) if isinstance(c.get("idea"), str) else None
        obj = dict(c)
        if idea and idea.get("items"):
            # momenti per id dall'idea; il resto (durata vera, voto del montaggio, gancio) resta quello del clip
            obj["items"] = idea["items"]
            if not (obj.get("plan") or {}).get("hook_voice") and idea.get("intro_voice"):
                obj["intro_voice"] = idea["intro_voice"]
        out["clips"][cid] = viral_score(obj, moments, bar)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--config")       # runEngine lo passa sempre: serve solo per min_viral_score (mai sotto 7)
    a, _ = ap.parse_known_args()
    cfg = _read(a.config) if a.config else None
    try:
        res = score_library(a.data, bar_for(cfg if isinstance(cfg, dict) else None))
    except Exception as e:
        print(json.dumps({"event": "error", "msg": f"viral score: {e}"}, ensure_ascii=False), flush=True)
        sys.exit(1)
    print(json.dumps({"event": "virality", **res}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
