"""Cerca nella libreria con una frase ("trova quando lo arrestano", "tutti gli inseguimenti").

Uso:  python engine/search.py --config C --data D --q "..." [--limit 10]
1. filtro locale, gratis: trascrizioni (sources/<sid>/transcript.json) a finestre di ~30 s + riassunti/tag dei momenti;
   parole della domanda (senza accenti, radici, sinonimi italiano/inglese fissi, somiglianza approssimata).
2. una sola chiamata a Claude (passo "rank", modello economico) sulle ~40 finestre migliori: sceglie i tratti giusti.
Eventi: log, claude_usage, e per ultimo {"event": "search_results", "q", "results": [{sid, streamer, start, end, why,
score, title, moment, thumb?}], "cost", "candidates"}."""
import argparse
import difflib
import json
import logging
import math
import os
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def emit(event, **kw):
    sys.stdout.write(json.dumps({"event": event, "ts": time.time(), **kw}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


class _EmitHandler(logging.Handler):
    def emit(self, record):
        emit("log", level=record.levelname.lower(), msg=record.getMessage(), src=record.name)


logging.basicConfig(level=logging.INFO, handlers=[_EmitHandler()])
log = logging.getLogger("search")
_NOWIN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}   # niente console su Windows

WINDOW = 30.0
MAX_CAND = 40
WIN_CHARS = 240          # testo per finestra nel prompt (tiene basso il costo)

STOP = set("""
il lo la i gli le un uno una di a da in con su per tra fra e o ma che chi cui non si mi ti ci vi ne del dello della dei degli
delle al allo alla ai agli alle dal dallo dalla dai dagli dalle nel nello nella nei negli nelle sul sullo sulla sui sugli sulle
quando dove come cosa tutti tutte tutto tutta trova trovami cerca cercami mostra mostrami fammi vedere momento momenti volta
volte quello quella quelli quelle questo questa sono sei era fa fanno hanno ha ho video clip clips parte pezzo pezzi ogni
the a an of to in on at for with and or but is are was were be it its he she they them his her their when where how what
who all every find show me moment moments time times that this those these clip video do does did get gets got
""".split())

# gruppi di sinonimi (italiano / inglese / gergo dei giochi): una parola della domanda attiva tutto il gruppo.
# Si confrontano le radici (prime lettere), quindi "arrest" copre arresto, arrestano, arrested...
SYN = [
    "arrest arresta arresto arrestano arrestato manette cuffs cuffed handcuff jail prigione carcere galera cella prison booked",
    "polizia poliziotto poliziotti police cop cops pd sbirri sbirro agente officer sheriff trooper lspd bcso",
    "insegui inseguimento inseguimenti chase chasing pursuit fuga scappa scappare scappano fugge escape runner run away flee getaway",
    "spara sparatoria spari sparano shoot shooting shootout gun guns pistola fucile arma armi bullets proiettili",
    "incidente schianto crash crashed schianta wreck sbatte botto collision",
    "rapina rapinare heist robbery rob robbing banca bank colpo furto ruba rubare steal stole",
    "macchina macchine auto car cars veicolo vehicle moto bike guida drive driving driver",
    "ride ridere risata risate laugh laughing lol funny divertente comico joke battuta",
    "ostaggio ostaggi hostage hostages rapito kidnap kidnapped sequestro",
    "litiga litigio lite rissa fight fighting argument arguing pugni punch beef discussione",
    "muore morto morte uccide ucciso ammazza kill killed killing dead death dies died",
    "soldi denaro money cash cash pagare paga pay paid prezzo price",
    "urla urlare grida scream screaming yell yelling rage arrabbiato angry",
    "esplode esplosione explosion explode boom bomba bomb",
    "ospedale hospital medico doctor ems ambulanza ambulance",
    "droga drugs weed cocaina spaccio dealer",
    "elicottero helicopter heli aereo plane",
    "barca boat yacht nave",
    "festa party club discoteca",
    "tribunale court giudice judge avvocato lawyer processo trial",
]


def fold(s):
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def tokens(s):
    return re.findall(r"[a-z0-9]+", fold(s))


def stem(w):
    return w[:5] if len(w) > 5 else w


SYN_GROUPS = [{stem(w) for w in g.split()} for g in SYN]


def query_terms(q):
    """[set di radici] per ogni parola utile della domanda (la parola + i sinonimi del suo gruppo)."""
    out = []
    for w in tokens(q):
        if w in STOP or len(w) < 3:
            continue
        st = stem(w)
        grp = {st}
        for g in SYN_GROUPS:
            if st in g or any(len(x) >= 4 and (st.startswith(x) or x.startswith(st)) for x in g):
                grp |= g
        out.append((w, grp))
    return out


def fuzzy_expand(grp, vocab):
    """Radici della libreria simili a quelle del gruppo (errori di trascrizione: "arestato", "polizzia")."""
    extra = set()
    for g in grp:
        if len(g) >= 4:
            extra.update(difflib.get_close_matches(g, vocab, n=3, cutoff=0.85))
    return extra - grp


def _load(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def build_windows(data):
    """Finestre di ricerca: [{id, sid, streamer, start, end, text, kind, moment?, mscore?}]."""
    wins = []
    for f in sorted((Path(data) / "library" / "sources").glob("*/source.json")):
        s = _load(f)
        if not isinstance(s, dict) or not s.get("sid"):
            continue
        sid, who, dur = s["sid"], s.get("streamer") or "streamer", float(s.get("duration") or 0)
        tx = _load(f.parent / "transcript.json") or {}
        segs = [x for x in (tx.get("segments") or []) if isinstance(x, dict) and x.get("text")]
        if segs:
            end = max(dur, max(float(x.get("e") or 0) for x in segs))
            t = 0.0
            while t < end:
                a, b = t, min(end, t + WINDOW)
                txt = " ".join(x["text"].strip() for x in segs if x["e"] > a and x["s"] < b)
                if txt.strip():
                    wins.append({"sid": sid, "streamer": who, "start": a, "end": b, "text": txt, "kind": "tx"})
                t += WINDOW
        for m in s.get("moments") or []:
            if not isinstance(m, dict):
                continue
            desc = " | ".join(x for x in (m.get("summary"), ", ".join(m.get("tags") or []), m.get("context"),
                                          f'gag: {m["gag"]}' if m.get("gag") else "", m.get("why")) if x)
            wins.append({"sid": sid, "streamer": who, "start": float(m.get("start") or 0), "end": float(m.get("end") or 0),
                         "text": desc, "kind": "moment", "moment": m.get("id"), "mscore": m.get("score") or 0,
                         "lang": s.get("language")})
    for i, w in enumerate(wins):
        w["id"] = i
    return wins


def prefilter(q, wins, n=MAX_CAND):
    """Le n finestre migliori per la domanda: prima quelle con parole in comune (idf), poi i momenti migliori."""
    terms = query_terms(q)
    docs = []
    for w in wins:
        tk = tokens(w["text"])
        docs.append({stem(t) for t in tk})
    N = len(wins) or 1
    vocab = sorted(set().union(*docs)) if docs else []
    groups = [(grp, fuzzy_expand(grp, vocab)) for _, grp in terms]
    df = [sum(1 for d in docs if (g | fz) & d) or 1 for g, fz in groups]
    scored = []
    for w, ds in zip(wins, docs):
        sc = 0.0
        for (grp, fz), n_df in zip(groups, df):
            h = 1.0 if grp & ds else 0.7 if fz & ds else 0.0
            if h:
                sc += h * (1.0 + math.log(N / n_df))
        if w["kind"] == "moment" and sc:
            sc *= 1.3            # riassunto verificato: piu' affidabile della trascrizione automatica
        w["local"] = round(sc, 3)
        scored.append(w)
    hits = sorted([w for w in scored if w["local"] > 0], key=lambda w: (-w["local"], w["sid"], w["start"]))
    picked = hits[:n]
    if len(picked) < n:
        # niente o poche parole in comune (domanda "di concetto"): i riassunti dei momenti bastano a Claude per capire
        seen = {w["id"] for w in picked}
        rest = sorted([w for w in scored if w["kind"] == "moment" and w["id"] not in seen],
                      key=lambda w: (-w.get("mscore", 0), w["sid"], w["start"]))
        picked += rest[:n - len(picked)]
    return picked, terms


RANK_SCHEMA = {
    "type": "object",
    "properties": {"matches": {"type": "array", "items": {"type": "object", "properties": {
        "window": {"type": "integer"}, "start": {"type": "number"}, "end": {"type": "number"},
        "why": {"type": "string"}, "title": {"type": "string"},
        "score": {"type": "integer", "minimum": 1, "maximum": 10}},
        "required": ["window", "start", "end", "why", "title", "score"]}}},
    "required": ["matches"],
}


def rank_prompt(q, cands, limit):
    lines = []
    for w in sorted(cands, key=lambda w: (w["sid"], w["start"])):
        t = " ".join(w["text"].split())
        t = t[:WIN_CHARS] + ("…" if len(t) > WIN_CHARS else "")
        tag = "verified moment" if w["kind"] == "moment" else "transcript"
        lines.append(f'#{w["id"]} {w["streamer"]} {w["start"]:.0f}-{w["end"]:.0f}s [{tag}] {t}')
    return f"""A user searches a library of GTA livestream recordings for: "{q}"
Below are candidate windows (#id, streamer, absolute seconds in that stream, then a verified summary or the automatic
transcript, which can contain errors; the stream may be in another language than the query).
Return only windows that really show what the user asked for, best first, at most {limit}. An empty list is fine.
For each match: window = its #id; start/end = the tight range in absolute seconds (inside the window give or take 15 s,
10-60 s long); why = one short line in English saying what happens; title = a short English video title (max 50 chars);
score = 1-10 how well it matches the request.

{chr(10).join(lines)}"""


def make_thumb(src_path, t, out):
    try:
        import editor
        ff = editor.find_bin("ffmpeg")
    except Exception:
        ff = "ffmpeg"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        if not out.exists():
            subprocess.run([ff, "-y", "-loglevel", "error", "-ss", f"{max(0, t):.2f}", "-i", str(src_path), "-frames:v", "1",
                            "-vf", "scale=320:-2", "-q:v", "5", str(out)], capture_output=True, timeout=20, **_NOWIN)
        return str(out) if out.exists() else None
    except Exception:
        return None


def search(q, cfg, data, limit=10, ask=None):
    """Risultati ordinati per punteggio. ask(prompt, schema, cfg) -> dict (iniettabile nei test)."""
    wins = build_windows(data)
    if not wins:
        return [], {"candidates": 0}
    cands, terms = prefilter(q, wins)
    log.info("Search \"%s\": %d windows, %d candidates (%d with words in common; terms: %s)", q, len(wins), len(cands),
             sum(1 for w in cands if w["local"] > 0), ", ".join(t for t, _ in terms) or "-")
    if ask is None:
        import editor
        scfg = {**cfg, "rank_claude_model": cfg.get("search_claude_model") or "sonnet",
                "rank_effort": cfg.get("search_effort") or "low"}

        def ask(p, s, c):
            return editor.ask_claude(p, s, scfg, timeout=240, step="rank")
    res = ask(rank_prompt(q, cands, limit), RANK_SCHEMA, cfg) or {}
    by_id = {w["id"]: w for w in cands}
    srcs = {}
    for f in (Path(data) / "library" / "sources").glob("*/source.json"):
        s = _load(f)
        if isinstance(s, dict) and s.get("sid"):
            srcs[s["sid"]] = s
    out, seen = [], set()
    for m in res.get("matches") or []:
        w = by_id.get(m.get("window"))
        if not w:
            continue
        dur = float(srcs.get(w["sid"], {}).get("duration") or w["end"])
        a = max(0.0, max(w["start"] - 15, min(float(m.get("start", w["start"])), w["end"])))
        b = min(dur, min(w["end"] + 15, max(float(m.get("end", w["end"])), a + 5)))
        if b - a > 60:
            b = a + 60
        key = (w["sid"], round(a / 10))
        if key in seen:
            continue
        seen.add(key)
        # momento della libreria che si sovrappone di piu' (cosi' "Crea video" lo segna come usato)
        best, ov = None, 0.0
        for mm in srcs.get(w["sid"], {}).get("moments") or []:
            o = min(b, float(mm.get("end") or 0)) - max(a, float(mm.get("start") or 0))
            if o > ov:
                best, ov = mm.get("id"), o
        out.append({"sid": w["sid"], "streamer": w["streamer"], "start": round(a, 1), "end": round(b, 1),
                    "why": str(m.get("why") or "")[:200], "title": str(m.get("title") or "")[:80],
                    "score": int(m.get("score") or 0), "moment": best,
                    "language": srcs.get(w["sid"], {}).get("language")})
    out = [r for r in out if r["score"] >= int(cfg.get("search_min_score", 4))]
    out.sort(key=lambda r: -r["score"])
    out = out[:limit]
    for r in out:
        s = srcs.get(r["sid"]) or {}
        p = s.get("path")
        if p and Path(p).exists():
            r["thumb"] = make_thumb(p, (r["start"] + r["end"]) / 2,
                                    Path(data).resolve() / "cache" / "search" / f'{r["sid"]}_{int(r["start"])}.jpg')
    return out, {"candidates": len(cands)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--q", required=True)
    ap.add_argument("--limit", type=int, default=10)
    a, _ = ap.parse_known_args()
    q = " ".join(str(a.q).split())[:200]
    usage = []
    try:
        cfg = _load(a.config) or {}
        import editor
        editor.on_event = lambda ev, **kw: (usage.append(kw) if ev == "claude_usage" else None, emit(ev, **kw))
        if not q:
            raise RuntimeError("write what to look for")
        results, info = search(q, cfg, a.data, max(1, min(30, a.limit)))
    except Exception as e:
        log.exception("search failed")
        emit("error", msg=f"search: {e}")
        emit("search_results", q=q, results=[], error=str(e))
        sys.exit(1)
    cost = round(sum(float(u.get("cost") or 0) for u in usage), 4)
    log.info("Search \"%s\": %d results, Claude cost $%.4f", q, len(results), cost)
    emit("search_results", q=q, results=results, cost=cost, **info)


if __name__ == "__main__":
    main()
