"""Engine of Stream to Shorts. L'app lo avvia e legge eventi JSON (una riga per evento) dallo stdout.

Comandi:
  monitor   --config C --data D                  controlla gli streamer, registra e crea clip in automatico
  vod       --config C --data D --src FILE|URL --streamer NOME   aggiunge una live alla libreria e crea i video migliori
  ingest    --sources '[{"src":..., "streamer":...}]' [--no-auto]  aggiunge piu' live alla libreria
  ideas     il regista guarda tutta la libreria e propone nuove idee di video
  make      --idea ID                            crea il video di un'idea
  library   elenca la libreria (ed elimina i contenuti non usati da 24 ore)
  rerender  --config C --clip CARTELLA|ID [--overrides JSON] [--title T] [--segments JSON]
            rimonta il video dai file salvati (niente Claude); eventi: job, clip, rerender_done
  editinfo  --config C --clip CARTELLA|ID   dati per l'editor dell'app (tagli, parole, riquadri); evento: editinfo
  publish   --config C --clip CARTELLA [--caption T]
  accounts  --config C                          elenca gli account social collegati a Post for Me
  check     --config C                          chi e' in diretta adesso
  meme-add  --config C --data D --file F        importa un meme (video max 10 s) in <data>/memes e lo etichetta;
            eventi: meme_added, memes
  meme-list --data D                            elenca i meme; evento: memes
  meme-remove --data D --id ID                  toglie un meme; eventi: meme_removed, memes
Ogni clip nuova finisce con la critica del montaggio (evento 'critique', chiave 'critique' in clip.json; cfg
'critic': false la spegne) e il costo delle chiamate Claude ('cost_usd' in clip.json).
"""
import argparse
import csv
import inspect
import json
import logging
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Windows: lo stdout di default e' cp1252 e un titolo con emoji farebbe cadere il motore
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).parent))
import numpy as np  # noqa: E402

import detect  # noqa: E402
import editor  # noqa: E402
import funny  # noqa: E402
import memes as memelib  # noqa: E402
import review  # noqa: E402
import storage  # noqa: E402
import virality  # noqa: E402

_out_lock = threading.Lock()
# su Windows ogni processo figlio aprirebbe una finestra di console
NOWIN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def slug(name, maxlen=40):
    """Nome sicuro per una cartella (il nome vero resta nei JSON): niente '/', '..', spazi o caratteri strani."""
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("._-")
    return s[:maxlen] or "streamer"


def concat_line(path):
    """Riga di una lista per il concat di ffmpeg; un apostrofo nel percorso (l'evento.mp4) si scrive '\\''."""
    p = Path(path).resolve().as_posix().replace("'", "'\\''")
    return f"file '{p}'\n"


def safe_rmtree(path, root):
    """rmtree solo se `path` sta davvero dentro `root` (mai fuori dalla cartella dei dati)."""
    try:
        p, r = Path(path).resolve(), Path(root).resolve()
    except OSError:
        return False
    if p == r or not p.is_relative_to(r):
        log.error("refused to delete %s: outside %s", p, r)
        return False
    shutil.rmtree(p, ignore_errors=True)
    return True


def game_label(cfg):
    """Nome del gioco nei prompt, coerente con cfg 'game' (gta6 | gta5_rp | auto): vedi editor.game_name."""
    if hasattr(editor, "game_name"):
        return editor.game_name(cfg)
    return str(cfg.get("game_label") or "GTA RP").strip()


def is_rp(cfg):
    """True se il gioco configurato e' GTA V roleplay (server tipo NoPixel), False per GTA 6 / gioco normale."""
    if hasattr(editor, "game_key"):
        return editor.game_key(cfg) == "gta5_rp"
    return "rp" in game_label(cfg).lower().split()


def stream_kind(cfg):
    """'GTA RP livestream (roleplay server)' o 'GTA 6 livestream': come chiamare la live nei prompt."""
    lab = game_label(cfg)
    if not is_rp(cfg):
        return f"{lab} livestream"
    return f"{lab} livestream (roleplay server)" if "rp" in lab.lower().split() else f"{lab} roleplay livestream"


def game_tags(cfg):
    """Hashtag del gioco: GTA V RP -> #gtarp #gta5 #gta, GTA VI -> #gta6 #gtavi #gta."""
    if hasattr(editor, "game_hashtags"):
        return editor.game_hashtags(cfg)
    g = game_label(cfg).lower().replace(" ", "")
    tags = ["#gta"]
    if "gta6" in g or "gtavi" in g:
        tags.append("#gta6")
    if "rp" in g:
        tags.append("#gtarp")
    if "gta5" in g or "gtav" in g:
        tags.append("#gta5")
    return " ".join(tags)


GAME_KEYS = ("gta6", "gta5_rp")


def streamer_game(cfg, name):
    """Gioco scelto per lo streamer nell'app (cfg streamers[].game, stesso nome senza maiuscole), o None."""
    key = str(name or "").strip().lower()
    for st in (cfg or {}).get("streamers") or []:
        if isinstance(st, dict) and str(st.get("name") or "").strip().lower() == key and st.get("game") in GAME_KEYS:
            return st["game"]
    return None


def cfg_for(cfg, streamers):
    """cfg col gioco degli streamer (cfg streamers[].game) se tutti ne hanno uno e lo stesso; se no cfg com'e'
    (vale il 'game' generale)."""
    names = [streamers] if isinstance(streamers, str) else list(streamers or [])
    games = {streamer_game(cfg, n) for n in names}
    if len(games) == 1 and None not in games:
        g = games.pop()
        if g != (cfg or {}).get("game"):
            return {**cfg, "game": g}
    return cfg


def credit_handle(streamers):
    names = [streamers] if isinstance(streamers, str) else list(streamers)
    return " ".join("@" + re.sub(r"\s+", "", n) for n in names if n)


def add_credit(caption, streamers, cfg):
    """'Credit: @streamer' prima degli hashtag della didascalia (se l'impostazione credit e' attiva)."""
    if not cfg.get("credit", True) or not caption:
        return caption
    h = credit_handle(streamers)
    if not h or "credit:" in caption.lower():
        return caption
    i = caption.find("#")
    if i < 0:
        return f"{caption.rstrip()}\nCredit: {h}"
    return f"{caption[:i].rstrip()}\nCredit: {h}\n{caption[i:]}"


def credit_overrides(streamers, cfg, overrides=None):
    """La scritta '@streamer' sul video passa all'editor in overrides['credit_text'] (la disegna se lo supporta)."""
    o = dict(overrides or {})
    if cfg.get("credit", True) and "credit_text" not in o:
        h = credit_handle(streamers)
        if h:
            o["credit_text"] = h
    return o


def _accepts(fn, name):
    """True se fn accetta l'argomento `name` (o **kw): cosi' il motore funziona con editor vecchi e nuovi."""
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind == p.VAR_KEYWORD for p in ps.values())


def do_render(*args, overrides=None, streamer=None, **kw):
    """editor.render passando overrides/streamer solo se la versione dell'editor li accetta."""
    if overrides and _accepts(editor.render, "overrides"):
        kw["overrides"] = overrides
    if streamer and _accepts(editor.render, "streamer"):
        kw["streamer"] = streamer      # chiave della cache della webcam per streamer
    return editor.render(*args, **kw)


def ask(prompt, schema, cfg, step, **kw):
    """editor.ask_claude con step= (modello ed effort per passo: scout, verify, director, rank...)
    se l'editor lo supporta; con un editor vecchio la chiamata resta quella di prima."""
    if _accepts(editor.ask_claude, "step"):
        kw["step"] = step
    for k in ("effort", "system"):
        if k in kw and not _accepts(editor.ask_claude, k):
            kw.pop(k)
    return editor.ask_claude(prompt, schema, cfg, **kw)


def detect_cam(raw, cfg, streamer=None):
    """Webcam di un taglio: con cfg (cosi' parte anche il ripiego con Claude) e lo streamer per la cache."""
    kw = {"cfg": cfg}
    if streamer and _accepts(editor.detect_facecam, "streamer"):
        kw["streamer"] = streamer
    return editor.detect_facecam(raw, editor.probe(raw), **kw)


_REP = re.compile(r"\b(\w+)([,.!?]?\s+\1\b[,.!?]?){2,}", re.I)


def _clean_line(t):
    """Spazi compattati e 3+ parole ripetute scritte una volta sola ('no no no no' -> 'no x4')."""
    t = re.sub(r"\s+", " ", t or "").strip()
    return _REP.sub(lambda m: f"{m.group(1)} x{len(re.findall(re.escape(m.group(1)), m.group(0), re.I))}", t)


def tx_lines(segs, a=None, b=None, gap=1.5, maxlen=160, nd=0):
    """Trascrizione compatta '[123] testo' (una riga dura fino alla successiva). Usa editor.tx_lines se c'e';
    altrimenti la stessa logica qui: frasi vuote e doppioni consecutivi via, ripetizioni compresse, frasi vicine unite."""
    if hasattr(editor, "tx_lines"):
        return editor.tx_lines(segs, a, b, gap=gap, maxlen=maxlen, nd=nd)
    out, prev = [], None
    for s in segs:
        if (a is not None and s["e"] < a) or (b is not None and s["s"] > b):     # segmenti che toccano [a, b]
            continue
        t = _clean_line(s["text"])
        if not t or t.lower() == prev:
            continue
        prev = t.lower()
        if out and s["s"] - out[-1][1] < gap and len(out[-1][2]) + len(t) < maxlen:
            out[-1][1] = s["e"]
            out[-1][2] += " " + t
        else:
            out.append([s["s"], s["e"], t])
    return "\n".join(f"[{x:.{nd}f}] {t}" for x, _, t in out)


def cut_words(text, n, tail=False):
    """Al massimo n caratteri senza spezzare parole (tail=True: gli ultimi n, con '…' davanti)."""
    text = (text or "").strip()
    if len(text) <= n:
        return text
    if tail:
        t = text[-n:]
        return "…" + (t.split(" ", 1)[-1] if " " in t else t)
    t = text[:n]
    return (t.rsplit(" ", 1)[0] if " " in t else t) + "…"

# ---------------------------------------------------------------- niente pronomi di genere nei testi del video

_PRON = {
    "en": {"subj": ["he", "she"], "obj": ["him"], "poss": ["his", "hers"], "refl": ["himself", "herself"], "amb": ["her"]},
    "it": {"subj": ["lui", "lei"], "obj": [], "poss": [], "refl": [], "amb": []},
    "es": {"subj": ["él", "ella"], "obj": [], "poss": [], "refl": [], "amb": []},
    "pt": {"subj": ["ele", "ela"], "obj": [], "poss": [], "refl": [], "amb": []},
    "fr": {"subj": ["elle"], "obj": [], "poss": [], "refl": [], "amb": []},
}


_NOT_NOUN = ("the|a|an|to|that|this|these|those|and|or|but|so|in|on|at|for|with|from|up|out|off|down|back|again|about|"
             "away|over|is|was|if|when|because|no|not|what|how|why|all|too|one|some")


def _pron_words(code):
    """Pronomi da evitare: sempre quelli inglesi (non sono parole italiane/spagnole) + quelli della lingua del video."""
    out = {}
    for c in {"en", code or "en"}:
        for k, ws in _PRON.get(c, {}).items():
            out.setdefault(k, []).extend(ws)
    return out


def has_gender(text, code="en"):
    if not text:
        return False
    ws = [w for v in _pron_words(code).values() for w in v]
    return bool(re.search(r"(?<![\w'’])(" + "|".join(map(re.escape, ws)) + r")(?![\w])", text, re.I))


def degender(text, name, code="en"):
    """Sostituisce i pronomi di genere con il nome dello streamer (he/lui -> Esfand, his -> Esfand's)."""
    if not text or not has_gender(text, code):
        return text
    name = name or "the streamer"
    pw = _pron_words(code)

    def caseit(orig, rep):
        return rep.upper() if orig.isupper() and len(orig) > 1 else rep

    def sub(words, rep_fn, t):
        if not words:
            return t
        rx = re.compile(r"(?<![\w'’])(" + "|".join(map(re.escape, words)) + r")(['’](s|ll|d|re|ve))?(?![\w])", re.I)
        return rx.sub(lambda m: caseit(m.group(1), rep_fn(m)), t)

    poss = f"{name}'s"
    t = sub(pw["refl"], lambda m: name, text)
    t = sub(pw["poss"], lambda m: poss, t)
    # "her" + parola = possessivo (her car), altrimenti oggetto (told her)
    t = re.sub(r"(?<![\w'’])(her)(?=\s+(?!(?:" + _NOT_NOUN + r")\b)[A-Za-z])", lambda m: caseit(m.group(1), poss), t, flags=re.I)
    t = sub(pw["amb"] + pw["obj"], lambda m: name, t)
    t = sub(pw["subj"], lambda m: name + (m.group(2) or ""), t)
    return t


def degender_plan(plan, name, code="en", fallback=None):
    """Controllo dopo Claude: titolo, voce, etichette e didascalia senza he/she/lui/lei.
    Se un testo ha un pronome usa quello dell'idea (se pulito), altrimenti lo riscrive col nome."""
    fallback = fallback or {}
    fixed = []
    for k in ("title", "hook_voice", "outro_voice", "caption"):
        v = plan.get(k)
        if isinstance(v, str) and has_gender(v, code):
            fb = fallback.get(k)
            plan[k] = fb if fb and not has_gender(fb, code) else degender(v, name, code)
            fixed.append(k)
    for lab in plan.get("labels") or []:
        if isinstance(lab, dict) and has_gender(lab.get("text", ""), code):
            lab["text"] = degender(lab["text"], name, code)
            fixed.append("label")
    for k in ("freeze", "context"):            # scritte nuove del piano: stessa regola
        v = plan.get(k)
        if isinstance(v, dict) and isinstance(v.get("text"), str) and has_gender(v["text"], code):
            v["text"] = degender(v["text"], name, code)
            fixed.append(k)
    if fixed:
        log.info("Removed gendered pronouns from: %s", ", ".join(fixed))
    return plan


def emit(event, **kw):
    with _out_lock:
        sys.stdout.write(json.dumps({"event": event, "ts": time.time(), **kw}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


class EmitHandler(logging.Handler):
    def emit(self, record):
        emit("log", level=record.levelname.lower(), msg=record.getMessage(), src=record.name)


logging.basicConfig(level=logging.INFO, handlers=[EmitHandler()])
log = logging.getLogger("engine")

# ---------------------------------------------------------------- creazione di una clip

def subset_tx(tx, a, b):
    words = [{"w": w["w"], "s": w["s"] - a, "e": w["e"] - a} for w in tx["words"] if a <= w["s"] < b]
    segs = [{"s": max(0, s["s"] - a), "e": min(b, s["e"]) - a, "text": s["text"]} for s in tx["segments"]
            if s["e"] > a and s["s"] < b]
    return {"segments": segs, "words": words, "language": tx.get("language")}


def disk_check(data, cfg, need=0, what="the job", floor="critical"):
    """Prima di scrivere file grandi: pulisce da solo i file inutili se lo spazio scende sotto min_free_gb;
    se non basta ancora si ferma con un messaggio chiaro invece di riempire il disco."""
    g = storage.guard(data, cfg, need, floor=floor, log=lambda w, freed, n: freed and log.info(
        "Storage: freed %.1f GB (%s, %d items)", freed / storage.GB, w, n))
    if g["freed"]:
        emit("disk", state="cleaned", freed=g["freed"], free=g["free"])
    if not g["ok"]:
        emit("disk", state="critical" if g["critical"] else "low", free=g["free"], need=g["want"])
        raise storage.DiskFull(f"not enough disk space to {what}: {g['free'] / storage.GB:.1f} GB free, "
                               f"at least {g['want'] / storage.GB:.0f} needed. "
                               "Free up space in Storage or move the data to another disk.")
    return g


# ---------------------------------------------------------------- costo per clip (somma degli eventi claude_usage)

_cost_local = threading.local()
_cost_active = {}
_cost_lock = threading.Lock()


def _on_claude_event(event, **kw):
    """editor.on_event: somma il costo delle chiamate Claude alla clip in corso (nel thread che la fa; una chiamata
    da un altro thread va alla clip in corso solo se ce n'e' una sola), poi manda l'evento come prima."""
    if event == "claude_usage":
        b = getattr(_cost_local, "bucket", None)
        with _cost_lock:
            if b is None and len(_cost_active) == 1:
                b = next(iter(_cost_active.values()))
            if b is not None:
                b["usd"] += float(kw.get("cost") or 0)
                b["calls"] += 1
    emit(event, **kw)


class cost_meter:
    """with cost_meter() as m: ... -> m["usd"], m["calls"] delle chiamate Claude fatte nel frattempo."""
    def __enter__(self):
        if editor.on_event is None:
            editor.on_event = _on_claude_event
        self.b = {"usd": 0.0, "calls": 0}
        self.prev = getattr(_cost_local, "bucket", None)
        _cost_local.bucket = self.b
        with _cost_lock:
            _cost_active[id(self.b)] = self.b
        return self.b

    def __exit__(self, *exc):
        _cost_local.bucket = self.prev
        with _cost_lock:
            _cost_active.pop(id(self.b), None)
        return False

# ---------------------------------------------------------------- critica finale (review.py)


def critic_on(cfg):
    return (cfg or {}).get("critic", True) is not False


def run_critic(rec, cfg, rerender=None, duration=None, parts=None):
    """Critica del video finito (review.py) salvata in rec["critique"] ed evento 'critique' per l'app.
    rerender(piano) -> risultato del render: se il critico propone una correzione applicabile si rimonta UNA volta
    (mai una seconda critica). Qualsiasi errore qui resta un avviso: la clip non fallisce mai per il critico."""
    if not critic_on(cfg):
        return None
    try:
        emit("job", id=rec["id"], stage="critica")
        if callable(parts):
            parts = parts()
        crit = review.review_video(rec["file"], rec.get("plan") or {}, rec.get("tx"), cfg, res=rec,
                                   patchable=rerender is not None, parts=parts)
    except Exception as e:
        log.warning("edit review failed (%s): the clip stays as it is", e)
        return None
    crit["corretto"] = []
    if rerender and crit.get("patch"):
        try:
            plan2, done = review.apply_patch(rec["plan"], crit["patch"], rec.get("tx"), duration or 1e9)
            if plan2:
                emit("job", id=rec["id"], stage="render (correzione)")
                res = rerender(plan2)
                rec["plan"] = plan2
                for k in ("timeline", "meme"):       # chiavi che il render mette solo quando servono: niente avanzi
                    rec.pop(k, None)
                rec.update(res)
                crit["corretto"] = done
                try:            # solo i controlli automatici (niente seconda chiamata a Claude)
                    crit["controlli_dopo"] = review.run_checks(rec["file"], rec).get("problemi", [])
                except Exception as e:
                    log.warning("checks after the fix failed (%s)", e)
                log.info("review: fixed (%s)", "; ".join(done))
        except Exception as e:
            log.warning("review fix not applied (%s): keeping the first video", e)
            crit["errore_correzione"] = str(e)[:300]
    crit["t"] = time.time()
    rec["critique"] = crit
    emit("critique", id=rec["id"], critique=crit)
    return crit


class ClaudeDown(RuntimeError):
    """Claude non ha risposto (limite d'uso, rete, Mac bloccato): il momento live si riprova piu' tardi invece di
    finire in un montaggio di riserva da 5/10 che si scarta da solo."""


def process_moment(sources, a, b, ctx, cfg, data, tx_full=None):
    """Taglia, ascolta, fa pianificare il montaggio a Claude e rende il video verticale finito."""
    with cost_meter() as cost:
        return _process_moment(sources, a, b, ctx, cfg, data, tx_full, cost)


def _process_moment(sources, a, b, ctx, cfg, data, tx_full, cost):
    streamer = ctx["streamer"]
    cfg = cfg_for(cfg, [streamer])
    disk_check(data, cfg, 1 * storage.GB, "the edit")
    cid = f"{time.strftime('%Y%m%d-%H%M%S')}_{slug(streamer)}_{int(a)}"
    clips_root = Path(data).resolve() / "clips"
    d = clips_root / cid
    d.mkdir(parents=True, exist_ok=True)
    emit("job", id=cid, streamer=streamer, stage="taglio", source=ctx.get("source"), at=ctx.get("peak_abs"))
    idea = ctx.get("idea") or {}
    try:
        raw = d / "raw.mp4"
        a, b = editor.cut_raw(sources, a, b, raw)
        emit("job", id=cid, stage="ascolto")
        tx = subset_tx(tx_full, a, b) if tx_full else transcribe(raw, cfg)
        ctx = {**ctx, "duration": b - a, "peak": ctx["peak_abs"] - a,
               "chat": [(t - a, m) for t, m in ctx.get("chat_abs", [])], "game": game_label(cfg)}
        pcfg = cfg
        if ctx.get("language"):       # la lingua dell'idea approvata e' fissa: non si ricalcola dalla trascrizione
            pcfg = {**cfg, "content_language": ctx["language"]}
        code = ctx.get("language") or editor.content_lang(cfg, tx)[0]
        emit("job", id=cid, stage="montaggio (Claude)")
        # meme importati dall'utente (<data>/memes): solo se l'interruttore "Meme" non e' spento
        # (solo quelli col file ancora al suo posto: un meme che il render non trova non si propone a Claude)
        memes = ([m for m in editor.load_memes(data) if (Path(data) / "memes" / f"{m['id']}.mp4").is_file()]
                 if cfg.get("memes", True) is not False else [])
        try:
            plan = editor.plan_clip(tx, ctx, pcfg, video=raw, memes=memes)
        except Exception as e:
            if not idea:
                raise ClaudeDown(str(e)[:300])
            log.warning("Claude did not answer (%s): using a simple edit", e)
            p = ctx["peak"]
            plan = {"keep": True, "viral_score": 5, "why": "automatic fallback edit",
                    "title": f"{streamer} did not believe in it", "caption": f"{streamer} 💀 {game_tags(cfg)}",
                    "segments": [{"start": max(0, p - 20), "end": min(b - a, p + 10)}], "zooms": [p]}
        if idea:
            plan = apply_idea(plan, idea)
        # sotto il 7 non si crea: live e idee automatiche si scartano; un'idea chiesta dall'utente si fa, con avviso
        vr = virality.plan_score(plan, idea=idea or None)
        plan["viral_100"] = vr["score"]
        low = not plan.get("keep") or vr["score"] < virality.bar_for(cfg)
        if low and idea and not ctx.get("auto"):
            plan["below_bar"] = True
            emit("warning", id=cid, idea=idea.get("id"), score=plan.get("viral_score"), viral=vr["score"],
                 msg=f"Edit rated {plan.get('viral_score')}/10 ({vr['score']}/100), below 7: made because you asked for it")
        if low and (not idea or ctx.get("auto")):
            emit("discarded", id=cid, streamer=streamer, score=plan.get("viral_score"), why=plan.get("why"),
                 at=ctx.get("peak_abs"), source=ctx.get("source"), cost_usd=round(cost["usd"], 4))
            safe_rmtree(d, clips_root)
            return None
        plan = editor.sanitize_plan(plan, tx, b - a, memes=memes)
        try:            # pause morte tra le parole (dopo sanitize, prima di salvare: il rimontaggio vede gli stessi tagli)
            paced = pace_plan(plan, tx, raw, cfg)
        except Exception as e:
            log.warning("pacing not applied (%s)", e)
            paced = 0.0
        plan = degender_plan(plan, streamer, code, fallback=idea_texts(idea))
        plan["caption"] = add_credit(plan.get("caption", ""), [streamer], cfg)
        rec = {"id": cid, "dir": str(d), "streamer": streamer, "source": ctx.get("source"),
               "source_start": a, "source_end": b, "peak": ctx["peak_abs"], "reasons": ctx.get("reasons", []),
               "plan": plan, "tx": tx, "language": code, "idea": idea.get("id"), "created": time.time(),
               "paced_s": paced}
        # il piano si salva prima del render: se il render fallisce, "rerender" riparte da qui senza richiamare Claude
        write_json(d / "clip.json", rec)
        emit("job", id=cid, stage="render")
        rec.update(do_render(raw, plan, tx, cfg, d / "final.mp4", lang=code,
                             overrides=credit_overrides([streamer], cfg), streamer=streamer))
        write_json(d / "clip.json", rec)

        def again(p):       # rimontaggio dopo la correzione del critico: su un file a parte, sostituito solo alla fine
            tmp = d / "final.next.mp4"
            try:
                res = do_render(raw, p, tx, cfg, tmp, facecam=rec.get("facecam"), lang=code,
                                overrides={**credit_overrides([streamer], cfg), "rng_seed": str(d / "final.mp4")},
                                streamer=streamer)
            except BaseException:
                for f in (tmp, tmp.with_suffix(".jpg")):
                    f.unlink(missing_ok=True)
                raise
            final, thumb = _swap_render(tmp, d)
            return {**res, "file": str(final), "thumb": str(thumb)}

        run_critic(rec, cfg, rerender=again, duration=b - a)
        rec["cost_usd"] = round(cost["usd"], 4)
        rec["claude_calls"] = cost["calls"]
        write_json(d / "clip.json", rec)
        emit("clip", **{k: v for k, v in rec.items() if k != "tx"})
        return rec
    except ClaudeDown:
        safe_rmtree(d, clips_root)
        raise
    except Exception as e:
        log.exception("Clip %s failed", cid)
        emit("job", id=cid, stage="errore", error=str(e))
        return None


def idea_texts(idea):
    """Testi dell'idea approvata dal regista, nella forma del piano di montaggio."""
    if not idea:
        return {}
    hook = (idea.get("intro_voice") or "").strip()
    head = (idea.get("header") or "").replace("*", "").strip()
    return {k: v for k, v in {"title": hook or head, "hook_voice": hook, "caption": (idea.get("caption") or "").strip(),
                              "outro_voice": (idea.get("outro_voice") or "").strip()}.items() if v}


def apply_idea(plan, idea):
    """Il montaggio rispetta l'idea verificata: stesso gancio parlato e titolo (una sola frase nei primi 2 s), stessa didascalia.
    Claude sceglie i tagli, lo stile e le scritte; titolo, voce e post restano quelli approvati."""
    plan.update(idea_texts(idea))
    plan["idea_title"] = idea.get("title")
    return plan

# ---------------------------------------------------------------- progetto: piu' live -> video pensati da un "regista"

MOMENTS_SCHEMA = {
    "type": "object",
    "properties": {"moments": {"type": "array", "items": {"type": "object", "properties": {
        "start": {"type": "number"}, "end": {"type": "number"},
        "score": {"type": "integer", "minimum": 1, "maximum": 10}, "why": {"type": "string"},
        "summary": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}},
        "gag": {"type": "string"}},
        "required": ["start", "end", "score", "why", "summary", "tags", "gag"]}}},
    "required": ["moments"],
}

# stessa scala per scout e verifica: senza, i voti si schiacciano tutti su 5
SCORE_RUBRIC = ("Score scale: 9-10 could go viral alone (huge reaction, chaos, perfect punchline); 7-8 strong single clip; "
                "5-6 good inside a compilation/ranking, works for fans; 3-4 filler, only as a running-gag occurrence; "
                "1-2 unusable.")


def _gag_key(g):
    g = re.sub(r"\s+", " ", str(g or "").lower()).strip(" .,'\"")
    return "" if g in ("none", "n/a", "-", "no") else g


def _peaks_text(za, s0, s1):
    """Picchi audio del blocco come intervalli ('412-415s'); se nessun secondo arriva a z>=3, i 5 piu' forti con z>=2."""
    idx = range(int(s0), min(int(s1), len(za)))
    hi = [i for i in idx if za[i] >= 3]
    label = ""
    if not hi:
        hi = sorted(sorted((i for i in idx if za[i] >= 2), key=lambda i: -za[i])[:5])
        label = " (relatively loud, no real spike)"
    if not hi:
        return "none"
    rng = [[hi[0], hi[0]]]
    for i in hi[1:]:
        if i == rng[-1][1] + 1:
            rng[-1][1] = i
        else:
            rng.append([i, i])
    return ", ".join(f"{x}-{y}s" if y > x else f"{x}s" for x, y in rng[:40]) + label


FUNNY_THR = 0.6


def _funny_peaks(fz, thr=FUNNY_THR):
    """Finestre (a, b, v) di funny.peaks sul punteggio, calcolate una volta e tenute in fz."""
    if not fz:
        return []
    key = f"_peaks_{thr}"
    if key not in fz:
        fz[key] = funny.peaks(fz.get("score"), thr=thr)
    return fz[key]


def _funny_text(fz, s0, s1, thr=FUNNY_THR):
    """Risate nel blocco [s0, s1) come '412-430s (chat laughs x6.2 usual), ...'; '' se nessuna.
    Etichetta 'chat laughs' se la live ha la chat, altrimenti 'audio laughter' (indizio debole)."""
    if not fz:
        return ""
    out = []
    for a, b, v in _funny_peaks(fz, thr):
        if b <= s0 or a >= s1:
            continue
        if fz.get("has_chat"):
            # il punteggio satura a 0.6 con la sola chat: si mostra quante volte la norma ha riso la chat
            seg = np.asarray(fz.get("chat"), np.float32)[a:b]
            tag = f"chat laughs x{float(np.expm1(seg.max())):.1f} usual" if len(seg) else f"chat laughs {v:.2f}"
        else:
            seg = np.asarray(fz.get("laugh_prob"), np.float32)[a:b]
            tag = f"audio laughter p={float(seg.max()):.2f}" if len(seg) else f"audio laughter {v:.2f}"
        out.append(f"{a}-{b}s ({tag})" if b - a > 1 else f"{a}s ({tag})")
    return ", ".join(out[:20])


def _chat01(chat):
    """Punteggio chat (log1p del rapporto con la norma) in 0..1: 0 = come al solito o meno, 1 = 5x la norma."""
    return np.clip((np.asarray(chat, np.float32) - np.log1p(1.0)) / (np.log1p(6.0) - np.log1p(1.0)), 0, 1)


def moment_signals(fz, za, a, b):
    """{"chat": 0..1 (solo con chat), "laugh": probabilita' di risata nell'audio (solo col modello), "loud": z del volume}
    massimi nell'intervallo [a, b]."""
    lo, hi = max(0, int(a)), int(np.ceil(b)) + 1
    sig = {}

    def mx(arr):
        arr = np.asarray(arr if arr is not None else [], np.float32)[lo:hi]
        return round(float(arr.max()), 2) if len(arr) else 0.0
    if fz and fz.get("has_chat"):
        sig["chat"] = mx(_chat01(fz["chat"]))
    if fz and fz.get("has_laugh_model"):
        sig["laugh"] = mx(fz.get("laugh_prob"))
    if za is not None and len(za):
        sig["loud"] = mx(za)
    return sig


def signals_text(sig):
    """'signals: chat 0.82 · laugh 0.03 · loud 1.9' (vuoto se non c'e' niente)."""
    if not sig:
        return ""
    parts = [f"{k} {sig[k]:.2f}" if k != "loud" else f"loud {sig[k]:.1f}" for k in ("chat", "laugh", "loud") if k in sig]
    return "signals: " + " · ".join(parts) if parts else ""


def chat_rescue(fz, moments, dur, cap=6, thr=FUNNY_THR, pre=20.0, post=6.0):
    """Picchi di risate della chat che nessun momento trovato dallo scout copre: diventano candidati da verificare
    (origin 'chat_peak'), i piu' forti per primi, al massimo `cap`. Solo se la live ha la chat."""
    if not fz or not fz.get("has_chat") or cap <= 0:
        return []
    out = []
    for a, b, v in sorted(_funny_peaks(fz, thr), key=lambda p: -p[2]):
        if any(min(b, m["end"]) > max(a, m["start"]) for m in moments):
            continue
        s, e = max(0.0, a - pre), min(float(dur), b + post)   # la chat ride dopo: serve la preparazione prima
        if e - s > 90:
            s = max(0.0, e - 90)
        if e - s < 8:
            continue
        out.append({"start": round(s, 1), "end": round(e, 1), "score": 5, "summary": "(no scout guess: the chat laughed here)",
                    "why": f"chat laughter burst ({v:.2f})", "tags": [], "gag": "", "origin": "chat_peak"})
        if len(out) >= cap:
            break
    return sorted(out, key=lambda m: m["start"])


def download(src, streamer, data, ctx=None, out_dir=None):
    out_dir = Path(out_dir or Path(data) / "vods")
    out_dir.mkdir(parents=True, exist_ok=True)
    tmpl = str(out_dir / "video.%(ext)s")
    emit("vod", stage="download", progress=0, **(ctx or {}))
    p = subprocess.Popen([editor.find_bin("yt-dlp"), "-f", "bv*[height<=1080][height>=720]+ba/b[height<=1080][height>=720]/bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
                          "--merge-output-format", "mp4", "--newline", "-o", tmpl, "--print", "after_move:filepath", src],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", **NOWIN)
    path = None
    for line in p.stdout:
        line = line.strip()
        if "[download]" in line and "%" in line:
            try:
                emit("vod", stage="download", progress=float(line.split("%")[0].split()[-1]), **(ctx or {}))
            except ValueError:
                pass
        elif line.startswith(str(out_dir)):
            path = line
    if p.wait() != 0 or not path:
        raise RuntimeError(f"stream download failed: {src}")
    return path


# ---------------------------------------------------------------- libreria dei contenuti
# data/library/sources/<sid>/source.json  (+ transcript.json, + video scaricato)
# data/library/ideas.json                 idee di video proposte dal regista
# Un contenuto che non viene usato in nessun video per `library_ttl_hours` (24 h) viene eliminato.

def lib_dir(data):
    d = Path(data) / "library"
    (d / "sources").mkdir(parents=True, exist_ok=True)
    return d


def _save(path, obj):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def load_sources(data):
    out = []
    for f in sorted((lib_dir(data) / "sources").glob("*/source.json")):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            pass
    return out


def save_source(data, s):
    _save(lib_dir(data) / "sources" / s["sid"] / "source.json", s)


def load_ideas(data):
    f = lib_dir(data) / "ideas.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def save_ideas(data, ideas):
    _save(lib_dir(data) / "ideas.json", ideas)


def emit_library(data, cfg):
    ttl = float(cfg.get("library_ttl_hours", 24)) * 3600
    srcs = []
    for s in load_sources(data):
        last = max(s["added"], s.get("last_used") or 0)
        srcs.append({k: v for k, v in s.items() if k != "moments"} | {
            "moments": len(s["moments"]), "used": sum(1 for m in s["moments"] if m.get("used")),
            "expires": last + ttl})
    emit("library", sources=srcs, ideas=load_ideas(data))


def prune_library(data, cfg):
    """Elimina i contenuti non usati per nessun video nelle ultime N ore (default 24)."""
    ttl = float(cfg.get("library_ttl_hours", 24)) * 3600
    if ttl <= 0:
        return 0
    now, gone = time.time(), []
    root = lib_dir(data) / "sources"
    for s in load_sources(data):
        last = max(s["added"], s.get("last_used") or 0)
        if now - last < ttl:
            continue
        # il video si cancella solo se l'ha scaricato l'app (i file scelti dall'utente restano dove sono)
        safe_rmtree(root / s["sid"], root)
        gone.append(s["sid"])
        log.info("Library: deleted %s (%s), not used for %.0f hours", s["streamer"], s["sid"], (now - last) / 3600)
    # registrazioni del live automatico: una live interrotta (monitor fermato) NON si cancella, la recupera
    # recover_recordings() al prossimo avvio del monitor. Si eliminano solo le cartelle senza blocchi video,
    # quelle gia' in libreria e quelle il cui recupero e' fallito da oltre 7 volte la durata della libreria.
    rroot = Path(data) / "recordings"
    for rdir in rroot.glob("*/*"):
        try:
            if not rdir.is_dir():
                continue
            age = now - max([f.stat().st_mtime for f in rdir.iterdir()] or [rdir.stat().st_mtime])
            has_chunks = any(rdir.glob("chunk_*.ts"))
            failed = (rdir / ".recover_failed").exists()
            if age > ttl and (not has_chunks or (rdir / ".ingested").exists() or (failed and age > 7 * ttl)):
                safe_rmtree(rdir, rroot)
                log.info("Deleted the recording %s", rdir.name)
        except OSError as e:
            log.warning("recording %s: %s", rdir, e)
    if gone:
        ideas = [i for i in load_ideas(data)
                 if i["status"] != "proposed" or not any(it["moment"].split(":")[0] in gone for it in i["items"])]
        save_ideas(data, ideas)
    return len(gone)


def _pid_alive(pid):
    if not pid:
        return False
    if os.name == "nt":       # os.kill(pid, 0) su Windows manderebbe CTRL+C
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259     # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reset_stuck_ideas(data):
    """Idee rimaste 'making' perche' il processo che le montava e' morto: tornano 'proposed' (si possono rifare)."""
    if not (lib_dir(data) / "ideas.json").exists():
        return 0
    ideas, n = load_ideas(data), 0
    for i in ideas:
        if i.get("status") != "making":
            continue
        pid = i.get("making_pid")
        if pid == os.getpid():
            continue
        if pid and _pid_alive(pid) and time.time() - i.get("making_since", 0) < 6 * 3600:
            continue
        i["status"] = "proposed"
        i.pop("making_pid", None)
        i.pop("making_since", None)
        n += 1
    if n:
        save_ideas(data, ideas)
        log.info("%d ideas stuck in editing went back to the suggestions", n)
    return n


def fetch_chat(url, out, start=None, end=None):
    """Chat replay di un VOD (Twitch / YouTube) in out (JSONL di funny). Non blocca mai: None se manca o fallisce."""
    try:
        got = funny.download_chat(url, str(out), start=start, end=end)
        if got:
            log.info("Stream chat downloaded (%s)", Path(got).name)
        else:
            log.info("Chat not available for %s: only audio for the laughs", url)
        return got
    except Exception as e:
        log.warning("Chat of %s not downloaded: %s", url, e)
        return None


def ingest_source(src, streamer, cfg, data, move=False, chat_path=None):
    """Aggiunge una live alla libreria: scarica (se link), ascolta tutta la live, trova e descrive i momenti.
    move=True: il file (es. una live registrata dal monitor) viene spostato dentro la libreria e scade con lei.
    chat_path: chat della live (JSONL di funny: t relativo al video), copiata (o spostata con move) in sources/<sid>/chat.jsonl."""
    cfg = cfg_for(cfg, [streamer])          # gioco scelto per questo streamer nell'app (scout e verifica)
    if not move:   # un file da copiare o scaricare: ci vuole spazio (quello spostato dal live c'e' gia')
        need = 0 if src.startswith(("http://", "https://")) else storage.file_size(src)
        disk_check(data, cfg, need, "add the stream")
    sid = f"{time.strftime('%Y%m%d-%H%M%S')}_{slug(streamer)}"
    sdir = lib_dir(data) / "sources" / sid
    sdir.mkdir(parents=True, exist_ok=True)
    ctx = {"sid": sid, "streamer": streamer, "src": src}
    downloaded = src.startswith(("http://", "https://"))
    chat_dst = sdir / "chat.jsonl"
    if chat_path and Path(chat_path).exists():
        try:
            (shutil.move if move else shutil.copy2)(str(chat_path), str(chat_dst))
        except OSError as e:
            log.warning("Chat %s not copied to the library: %s", chat_path, e)
    if downloaded:
        path = download(src, streamer, data, ctx, out_dir=sdir)
        if not chat_dst.exists() and cfg.get("funny_signal", True) and cfg.get("chat_download", True):
            fetch_chat(src, chat_dst)
    elif move:
        path = str(sdir / ("video" + Path(src).suffix))
        shutil.move(src, path)
        side = Path(src).with_suffix(".transcript.json")      # trascrizione gia' fatta (blocchi della live)
        if side.exists():
            shutil.move(str(side), str(sdir / "video.transcript.json"))
        downloaded = True
    else:
        path = src
    dur = editor.probe(path)["duration"]
    s = {"sid": sid, "streamer": streamer, "url": src if downloaded else None, "path": str(path), "downloaded": downloaded,
         "duration": dur, "added": time.time(), "last_used": None, "language": None, "moments": [], "status": "analisi",
         "chat": str(chat_dst) if chat_dst.exists() else None}
    save_source(data, s)
    try:
        return _analyse_source(s, sdir, path, dur, streamer, cfg, data, ctx)
    except BaseException as e:
        s["status"], s["error"] = "errore", str(e) or type(e).__name__   # resta in libreria (scade come le altre)
        save_source(data, s)
        raise


def _analyse_source(s, sdir, path, dur, streamer, cfg, data, ctx):
    sid = s["sid"]
    emit("vod", stage="ascolto", progress=0, duration=dur, file=str(path), **ctx)
    old = Path(path).with_suffix(".transcript.json")          # trascrizione gia' fatta in passato
    if old.exists():
        tx = json.loads(old.read_text(encoding="utf-8"))
        log.info("Transcript of %s reused (%s)", streamer, old.name)
    else:
        log.info("Transcribing %s (%s): this takes time", streamer, editor.fmt(dur))
        tx = transcribe(path, cfg)
    _save(sdir / "transcript.json", tx)
    s["language"] = tx.get("language")
    chat = sdir / "chat.jsonl"
    moments = scout_moments(path, dur, tx, streamer, cfg, ctx, sdir=sdir, chat_path=str(chat) if chat.exists() else None)
    s["moments"] = [{**m, "id": f"{sid}:{i}", "used": []} for i, m in enumerate(moments)]
    s["streamer_detected"] = detected_streamer(moments)
    s["status"] = "pronta"
    save_source(data, s)
    emit("vod", stage="momenti", found=len(moments), **ctx)
    log.info("%s: %d moments in the library", streamer, len(moments))
    return s


def _parallel(fn, items, cfg):
    """Esegue fn(item) per piu' chiamate a Claude insieme (cfg claude_parallel, default 4, tra 1 e 6), risultati nello stesso ordine."""
    try:
        par = int(cfg.get("claude_parallel", 4))
    except (TypeError, ValueError):
        par = 4
    n = max(1, min(max(1, min(par, 6)), len(items) or 1))
    if n == 1:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(max_workers=n) as ex:
        return list(ex.map(fn, items))


def _short_err(e, n=160):
    t = re.sub(r"\s+", " ", str(e) or type(e).__name__).strip()
    return t if len(t) <= n else t[:n - 1] + "…"


def funny_signal(path, dur, chat_path, cfg, sdir=None):
    """funny.funny_per_second protetto (cfg funny_signal, default acceso). None se spento o fallito.
    La cache delle risate audio va in sdir/laugh.npy (mai accanto a un file dell'utente fuori dalla libreria)."""
    if not cfg.get("funny_signal", True):
        return None
    try:
        fcfg = {**cfg, "laugh_cache": str(Path(sdir) / "laugh.npy")} if sdir and not cfg.get("laugh_cache") else cfg
        fz = funny.funny_per_second(path, dur, chat_path, fcfg)
        log.info("Laughs: chat=%s audio model=%s, %d peaks", fz.get("has_chat"), fz.get("has_laugh_model"),
                 len(_funny_peaks(fz)))
        return fz
    except Exception as e:
        log.warning("Laugh signal not computed: %s", e)
        return None


def scout_moments(path, dur, tx, streamer, cfg, ctx, sdir=None, chat_path=None):
    db = detect.audio_db_per_second(path)
    za = detect._robust_z(detect._smooth(db, 2), 1.5) if len(db) else np.zeros(0)
    fz = funny_signal(path, dur, chat_path, cfg, sdir)
    emit("quality", funny_chat=bool(fz and fz.get("has_chat")), funny_audio=bool(fz and fz.get("has_laugh_model")), **ctx)
    block, overlap = 600, 60
    starts = list(range(0, max(1, int(dur)), block - overlap))
    game = game_label(cfg)
    done = [0]
    lock = threading.Lock()
    errors = []
    if fz and fz.get("has_chat"):
        laugh_intro = ("Audience laughter (chat KEKW/LUL/😂 bursts, shifted back to the moment they react to) at: {f} — this is "
                       "the strongest evidence that something was funny; check these windows first and cover the build-up before them.")
    else:
        laugh_intro = ("Laughter heard in the audio (automatic detector, often misses; a hint, not proof) at: {f}")

    def scout_block(s0):
        s1 = min(dur, s0 + block)
        lines = tx_lines(tx["segments"], s0, s1)
        peaks = _peaks_text(za, s0, s1)
        try:
            ftxt = _funny_text(fz, s0, s1)
        except Exception as e:          # segnale delle risate rotto: il blocco va avanti senza
            log.warning("laughs in block %s not read: %s", editor.fmt(s0), e)
            ftxt = ""
        found = []
        if lines or peaks != "none" or ftxt:
            laugh_line = ("\n" + laugh_intro.format(f=ftxt)) if ftxt else ""
            prompt = f"""You are scouting a {stream_kind(cfg)} by {streamer} for EVERY moment that could be used in viral short videos.
Good moments: funny lines or situations, chaos, crashes, police chases gone wrong, clutch plays, fails, rage, screaming, big reactions,
absurd NPC interactions, roasts, wholesome or shocking moments, good storytelling, a streamer doing something visual with their own
face/body on camera, a recurring catchphrase or running gag. Also note smaller funny bits (score 4-5): they can still work inside a
themed compilation or ranking.
RUNNING GAGS: if the same joke, mistake, catchphrase or situation happens more than once, return EVERY occurrence as its own
moment, even short (6-15 s) and even if each alone is only a 3-4, with the same gag key (2-4 lowercase words); otherwise gag = "".
Skip: menus, loading, quiet driving, reading chat, talk that needs too much context.
Section {editor.fmt(s0)}-{editor.fmt(s1)} (absolute seconds).{laugh_line}
Loudness spikes (screams, explosions, music, engine noise; loud is not the same as funny) at: {peaks}

Transcript ([start s] text; a line lasts until the next starts):
{lines or '(no speech)'}

Return all usable moments (0 to 10): start/end in absolute seconds covering build-up + payoff + reaction (8-90 s; 6-15 s is fine
for a running-gag occurrence), score, why (one line), summary (one line: what happens, neutral, no gender guesses: use the
streamer's name), tags (2-4 short lowercase English themes like "police", "fail", "car crash", "roast", "rage", "npc", "money",
"prison", "funny line", "facecam", "catchphrase", "story"), gag (running-gag key or "").
{SCORE_RUBRIC}"""
            try:
                found = [m for m in ask(prompt, MOMENTS_SCHEMA, cfg, "scout")["moments"] if m["end"] > m["start"]]
                for m in found:
                    m["gag"] = _gag_key(m.get("gag"))
            except Exception as e:
                # prima l'evento strutturato, poi il log: l'app non conta due volte il primo blocco saltato
                emit("block_error", stage="scelta momenti", block=f"{editor.fmt(s0)}-{editor.fmt(s1)}",
                     error=_short_err(e), **ctx)
                log.warning("%s: block %s skipped: %s", streamer, editor.fmt(s0), e)
                with lock:
                    errors.append(_short_err(e))
        with lock:
            done[0] += 1
            emit("vod", stage="scelta momenti", progress=100 * done[0] / len(starts),
                 block=f"{editor.fmt(s0)}-{editor.fmt(s1)}", **ctx)
        return found

    emit("vod", stage="scelta momenti", progress=0, **ctx)
    moments = [m for found in _parallel(scout_block, starts, cfg) for m in found]
    if errors:
        emit("blocks_failed", stage="scout", failed=len(errors), total=len(starts), reason=errors[0], **ctx)
    moments.sort(key=lambda m: -m["score"])
    kept = []
    for m in moments:     # toglie i doppioni dei blocchi sovrapposti (la chiave della gag resta)
        dup = next((c for c in kept if min(m["end"], c["end"]) - max(m["start"], c["start"]) >= 0.5 * (m["end"] - m["start"])),
                   None)
        if dup is None:
            kept.append(m)
        elif m.get("gag") and not dup.get("gag"):
            dup["gag"] = m["gag"]
    # risate della chat dove lo scout non ha visto niente: candidati in piu' per la verifica (che li guarda davvero)
    if cfg.get("verify_moments", True):
        try:
            extra = chat_rescue(fz, kept, dur, cap=int(cfg.get("funny_rescue_max", 6)))
        except Exception as e:
            log.warning("chat peaks not recovered: %s", e)
            extra = []
        if extra:
            log.info("%s: %d chat laugh peaks without a moment: sending them to the check", streamer, len(extra))
            kept += extra
    for m in kept:
        try:
            m["signals"] = moment_signals(fz, za, m["start"], m["end"])
        except Exception as e:
            log.warning("signals of the moment at %.0f s not computed: %s", m["start"], e)
            m["signals"] = {}
    kept = sorted(kept, key=lambda m: m["start"])
    if sdir:
        _save(Path(sdir) / "moments_scouted.json", kept)
    return verify_moments(path, kept, tx, streamer, cfg, ctx, sdir=sdir)


VERIFY_SCHEMA = {
    "type": "object",
    "properties": {"moments": {"type": "array", "items": {"type": "object", "properties": {
        "index": {"type": "integer"}, "keep": {"type": "boolean"}, "score": {"type": "integer", "minimum": 1, "maximum": 10},
        "summary": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}}, "why": {"type": "string"},
        "context": {"type": "string"}, "streamer_name": {"type": "string"},
        "people": {"type": "array", "items": {"type": "string"}},
        "standalone": {"type": "boolean"},
        "usable_in": {"type": "string", "enum": ["single", "compilation_only", "none"]}},
        "required": ["index", "keep", "score", "summary", "tags", "why", "context", "streamer_name", "people",
                     "standalone", "usable_in"]}}},
    "required": ["moments"],
}


def _sheet(path, a, b, out, px=480):
    """4 fotogrammi del momento in un'unica immagine 2x2 (px di larghezza per fotogramma: 480 -> foglio 960x540)."""
    ts = [a + (b - a) * k for k in (0.1, 0.4, 0.65, 0.9)]
    sel = "+".join(f"between(t,{t:.2f},{t + 0.05:.2f})" for t in ts)
    editor.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0, a - 1):.2f}", "-t", f"{b - a + 2:.2f}", "-i", str(path),
                "-vf", f"setpts=PTS+{max(0, a - 1):.2f}/TB,select='{sel}',scale={int(px)}:-2:flags=area,tile=2x2",
                "-frames:v", "1", "-q:v", "4", "-fps_mode", "passthrough", str(out)])
    return out


def detected_streamer(moments):
    """Il nome dello streamer piu' votato nella verifica (quello che si legge su overlay/webcam/chat), o None."""
    from collections import Counter
    votes = Counter((m.get("streamer_seen") or "").strip() for m in moments)
    votes.pop("", None)
    for k in list(votes):
        if k.lower() in ("unknown", "n/a", "none", "?", "sconosciuto"):
            votes.pop(k)
    if not votes:
        return None
    name, n = votes.most_common(1)[0]
    return name if n >= max(1, len(moments) // 3) else None


def _verify_context(segs, a, b):
    """Contesto per la verifica: la coda dei 45 s prima (max ~350 caratteri, a parole intere) e il parlato durante
    (se lungo: inizio e fine, cosi' la battuta finale resta)."""
    before = tx_lines(segs, a - 45, a - 0.01).replace("\n", " ")
    before = cut_words(before, 350, tail=True)
    during = tx_lines(segs, a, b)
    if len(during) > 900:
        during = cut_words(during, 450).rstrip("…") + " … " + cut_words(during, 450, tail=True).lstrip("…")
    return before, during


def verify_moments(path, moments, tx, streamer, cfg, ctx, sdir=None):
    """Claude guarda i fotogrammi e il contesto di ogni momento e corregge riassunto, temi e voto (niente temi inventati).
    Scarta solo cio' che non e' usabile; un momento che funziona solo accanto ad altri simili (gag ricorrente,
    tormentone) resta come compilation_only. Scartati e verdetti si salvano in sdir per tarare i prompt offline."""
    if not moments or not cfg.get("verify_moments", True):
        return moments
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="verify_"))
    game = game_label(cfg)
    groups = list(range(0, len(moments), 6))
    done = [0]
    lock = threading.Lock()
    px = int(cfg.get("verify_sheet_px", 480))
    verdicts, rejected = [], []
    errors = []
    gag_n = {}
    for m in moments:
        if m.get("gag"):
            gag_n[m["gag"]] = gag_n.get(m["gag"], 0) + 1

    if is_rp(cfg):
        banter = ("It is roleplay among friends: teasing, banter, jokes and in-character\nlines are NOT real insults or fights "
                  "unless it is clearly that.")
        server_note = "An RP server name such as NoPixel is NOT a person"
    else:
        banter = ("Streamers and their friends tease and joke: banter and trash talk\nare NOT real insults or fights unless "
                  "it is clearly that.")
        server_note = "A game, crew or server name is NOT a person"
    sig_help = ""
    if any(m.get("signals") for m in moments):
        sig_help = ("signals (0-1 unless noted): chat = how hard the stream chat laughed (1 = 5x its usual rate; strong evidence "
                    "something was funny), laugh = laughter heard in the audio (weak), loud = loudness z-score (loud is not funny).\n")

    def verify_group(g):
        group = moments[g:g + 6]
        imgs, blocks = [], []
        for k, m in enumerate(group):
            try:
                imgs.append(_sheet(path, m["start"], m["end"], tmp / f"m{g + k}.jpg", px))
            except Exception as e:
                log.warning("frames not extracted (%s)", e)
            before, said = _verify_context(tx["segments"], m["start"], m["end"])
            gag = f' | running gag "{m["gag"]}" ({gag_n[m["gag"]]} occurrences)' if m.get("gag") else ""
            sig = signals_text(m.get("signals"))
            sig = f" | {sig}" if sig else ""
            guess = ("none: the chat burst out laughing here, find out why (it may be off screen or not funny)"
                     if m.get("origin") == "chat_peak" else f"{m.get('summary', '')} | tags {m.get('tags', [])}")
            blocks.append(f"### moment {k} ({m['start']:.0f}-{m['end']:.0f}s), frames: m{g + k}.jpg\n"
                          f"first guess: {guess}{gag}{sig}\n"
                          f"before: {before or '(no speech)'}\nduring:\n{said or '(no speech)'}")
        prompt = f"""You are checking moments found in a {stream_kind(cfg)} (saved under the name "{streamer}") before they are used in short videos.
For each moment you have: a first guess written from an automatic transcript (it can be wrong: speech-to-text errors, misheard words),
what was said just before (context), what is said during ([start s] text), and 4 frames (2x2 grid, in time order).
{sig_help}Understand the situation the way a viewer of the stream would. {banter} Do not invent drama, conflict or themes that the frames and words
do not show. If you cannot tell what happens, say so and lower the score.
For each moment return: index,
keep: false ONLY if nothing usable happens (menu, loading, silence, unintelligible talk); a weak but real bit is keep: true with a
low score,
score (see the scale), summary (one line, what REALLY happens, neutral, no gender guesses, use the streamer's name), tags (2-4 short
lowercase English themes that truly fit), why (why it works or not), context (one line: what the viewer must know for it to land),
standalone: true if a newcomer who never saw the stream understands it alone,
usable_in: "single" if it can carry a video or a ranking slot on its own; "compilation_only" when it only works next to similar
moments (running-gag occurrence, repeated catchphrase, setup for a later payoff); "none" if not usable at all,
streamer_name (the real streamer/channel name if you can read it on screen: overlay, webcam frame, alerts, chat, or hear it; "" if
not sure. {server_note}), people (names of other streamers/characters you can identify, may be empty).
{SCORE_RUBRIC}

{chr(10).join(blocks)}"""
        res = None
        try:
            res = ask(prompt, VERIFY_SCHEMA, cfg, "verify", timeout=600, images=imgs)["moments"]
        except Exception as e:
            a0, b0 = group[0]["start"], group[-1]["end"]
            emit("block_error", stage="verifica", block=f"{editor.fmt(a0)}-{editor.fmt(b0)}", error=_short_err(e), **ctx)
            log.warning("moment check skipped (%s)", e)
            with lock:
                errors.append(_short_err(e))
        with lock:
            done[0] += 1
            emit("vod", stage="verifica", progress=100 * done[0] / len(groups), **ctx)
        if res is None:     # verifica fallita: i momenti dello scout restano, i picchi della chat senza descrizione no
            return [m for m in group if m.get("origin") != "chat_peak"]
        byi = {r["index"]: r for r in res}
        out = []
        for k, m in enumerate(group):
            r = byi.get(k)
            if r is None:
                if m.get("origin") != "chat_peak":
                    out.append(m)
                continue
            with lock:
                verdicts.append({"start": m["start"], "end": m["end"], "gag": m.get("gag", ""), "scout_score": m["score"],
                                 **{x: y for x, y in r.items() if x != "index"}})
            usable = r.get("usable_in") or ("single" if r["keep"] else "none")
            vm = {**m, "score": r["score"], "summary": r["summary"], "tags": r["tags"], "why": r["why"],
                  "context": r["context"], "streamer_seen": r.get("streamer_name", ""),
                  "people": r.get("people", []), "verified": True,
                  "standalone": bool(r.get("standalone", r["keep"])), "usable_in": usable}
            if r["keep"] and usable != "none":
                out.append(vm)
            elif gag_n.get(m.get("gag"), 0) >= 2:
                # occorrenza di una gag ricorrente: da sola non regge, in una compilation si'
                out.append({**vm, "usable_in": "compilation_only", "standalone": False, "rescued": True})
                log.info("%s: %d-%ds kept only for compilations (gag \"%s\")", streamer, m["start"], m["end"], m["gag"])
            else:
                with lock:
                    rejected.append({**m, "rejected_why": r["why"]})
                log.info("%s: dropped %d-%ds (%s)", streamer, m["start"], m["end"], r["why"])
        return out

    try:
        emit("vod", stage="verifica", progress=0, **ctx)
        out = [m for part in _parallel(verify_group, groups, cfg) for m in part]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if errors:
        emit("blocks_failed", stage="verifica", failed=len(errors), total=len(groups), reason=errors[0], **ctx)
    if sdir:
        _save(Path(sdir) / "moments_verified.json", sorted(verdicts, key=lambda v: v["start"]))
        _save(Path(sdir) / "moments_rejected.json", sorted(rejected, key=lambda v: v["start"]))
    log.info("%s: %d moments confirmed out of %d", streamer, len(out), len(moments))
    return out


FORMATS_GUIDE = """Formats you can produce (use only when the material supports it; vary formats across the channel):
- single: one moment strong enough alone (score >= 7). Two edit styles are chosen later by the editor: "story" (narrator, title box)
  or "reaction" (face fills the screen, one big coloured word at a time, action captions like *GETS FAT*; this style made a 14 s
  streamer clip hit 20M views). 8-45 s.
- ranking: "Top N" (3-5 items) of the funniest/wildest/most X moments, can mix streamers and streams. Fixed header, numbered list that
  fills from N to 1; the narrator only says the intro and "Number 3", "Number 2"... Each item 7-12 s (setup + payoff + reaction),
  total 30-50 s. Strong on YouTube.
- compilation: "Every time X ..." 2-6 occurrences (2 only if the second escalates) of the SAME thing (same streamer crashing, same catchphrase, getting arrested).
  Each item 6-10 s, label counts them ("#1", "#2"...), the last is the most extreme. Narrator builds a running joke
  ("Attempt number six. Nobody learned anything."). Total 20-40 s.
- versus: two streamers compared on the same theme ("pacianca vs youney: who drives worse?"), alternate them, 4-6 items,
  narrator keeps score; end with a question to make people comment. Total 25-45 s.
- storytime: 2-5 moments from the SAME stream in order that form a mini story; open with the outcome ("He lost everything in 40
  seconds"), narrator links the beats ("Ten minutes later..."), last line loops back to the start. Total 35-60 s.
- character: one streamer's or character's 4-5 best bits ("The most unhinged cop in the city"), narrator introduces them with a
  joke stat line ("Arrests: zero. Lawsuits: forty-seven."), end on their signature line. Total 25-40 s.
General: EVERY item must make sense on its own to someone who never saw the stream: keep the line that sets it up, the punchline and
the reaction; if a moment needs context the viewer does not have, do not use it. Weak material = fewer videos, not forced ones.
The narrator speaks ONLY at the start (intro_voice, max 8 words, a hook with opinion or a joke), then lets the streamers talk; the
edit (header, list, labels, zooms, sound effects) carries the rest. Never spoil the punchline, never guess gender (use the streamer's name). Titles under 60 characters; vary the structure and the
opening words across videos so the channel does not look mass-produced (no fixed formula). The game is {game}: call it that, never
claim another game or version, and do not make claims about the game's physics or features."""

DIRECTOR_SCHEMA = {
    "type": "object",
    "properties": {"videos": {"type": "array", "items": {"type": "object", "properties": {
        "format": {"type": "string", "enum": ["single", "ranking", "compilation", "versus", "storytime", "character"]},
        "title": {"type": "string"}, "header": {"type": "string"}, "caption": {"type": "string"},
        "score": {"type": "integer", "minimum": 1, "maximum": 10}, "why": {"type": "string"},
        "intro_voice": {"type": "string"}, "outro_voice": {"type": "string"},
        "mood": {"type": "string", "enum": ["tense", "funny", "epic", "chill", "sad"]},
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "moment": {"type": "string"}, "start": {"type": "number"}, "end": {"type": "number"},
            "zoom": {"type": "number"}, "label": {"type": "string"}, "voice": {"type": "string"}},
            "required": ["moment", "start", "end", "zoom", "label", "voice"]}}},
        "required": ["format", "title", "header", "caption", "score", "why", "intro_voice", "outro_voice", "items"]}}},
    "required": ["videos"],
}


def run_ideas(cfg, data, force=False):
    """Il regista guarda tutta la libreria e propone idee di video nuove (non gia' proposte o fatte)."""
    sources = [s for s in load_sources(data) if s.get("status") == "pronta" and s["moments"]]
    if not sources:
        emit("ideas", ideas=load_ideas(data), new=0)
        return []
    cfg = cfg_for(cfg, [s["streamer"] for s in sources])     # un solo gioco per tutta la libreria, se c'e'
    tx0 = {"language": next((s["language"] for s in sources if s.get("language")), None)}
    code, lang = editor.content_lang(cfg, tx0)
    txs = {s["sid"]: read_json(lib_dir(data) / "sources" / s["sid"] / "transcript.json") for s in sources}
    pool, cand = {}, []
    gag_n = {}
    for s in sources:
        for m in s["moments"]:
            pool[m["id"]] = (s, m)
            if m.get("gag"):
                gag_n[m["gag"]] = gag_n.get(m["gag"], 0) + 1
    for s in sources:
        for m in s["moments"]:
            # sotto 4 non si manda, tranne le occorrenze di una gag ricorrente (servono alla compilation)
            if m["score"] >= 4 or gag_n.get(m.get("gag"), 0) >= 2:
                cand.append((s, m))
    # prima i momenti non ancora usati, poi i voti piu' alti; tetto fisso (il pool degli id resta completo)
    cand.sort(key=lambda sm: (bool(sm[1].get("used")), -sm[1]["score"]))
    cand = cand[:int(cfg.get("director_max_moments", 60))]
    cand.sort(key=lambda sm: (sm[0]["sid"], sm[1]["start"]))
    # regista automatico: si richiama solo se la libreria e' cambiata davvero (stessi momenti -> stesse idee, costo pieno)
    last_p = lib_dir(data) / "director_last.json"
    cand_ids = sorted(m["id"] for _, m in cand)
    try:
        seen_ids = set(read_json(last_p).get("ids") or [])
    except Exception:
        seen_ids = set()
    fresh = set(cand_ids) - seen_ids
    strong = any(pool[i][1]["score"] >= int(cfg.get("min_viral_score", 7)) for i in fresh)
    if not force and seen_ids and not strong and len(fresh) < int(cfg.get("director_min_new", 6)):
        log.info("Director skipped: %d new moments, none good for a single video (%d needed)", len(fresh),
                 int(cfg.get("director_min_new", 6)))
        emit("ideas", ideas=load_ideas(data), new=0)
        return []
    lines = []
    for s, m in cand:
        segs = txs[s["sid"]]["segments"]
        if m.get("verified"):
            c = float(m.get("zoom") or (m["start"] + m["end"]) / 2)
            near = [x for x in segs if x["e"] > c - 6 and x["s"] < c + 6]
            said = cut_words(tx_lines(near).replace("\n", " "), 240)
        else:
            said = cut_words(tx_lines(segs, m["start"] - 2, m["end"]).replace("\n", " "), 500)
        seen = f' (on screen: {s["streamer_detected"]})' if s.get("streamer_detected") and s["streamer_detected"] != s["streamer"] else ""
        use = {"single": " | standalone" if m.get("standalone") else "", "compilation_only": " | compilation-only"}.get(
            m.get("usable_in"), "")
        gag = f' | gag: {m["gag"]} ({gag_n[m["gag"]]} occurrences)' if m.get("gag") else ""
        sig = signals_text(m.get("signals"))
        sig = f" | {sig}" if sig else ""
        lines.append(f'### moment {m["id"]} | streamer {s["streamer"]}{seen} | {m["start"]:.0f}-{m["end"]:.0f}s | score {m["score"]}'
                     f'{use}{gag}{sig} | used in {len(m.get("used", []))} videos | tags: {", ".join(m.get("tags", []))}\n'
                     f'summary (checked on the video): {m.get("summary", "")}\ncontext: {m.get("context", "")}\n'
                     f'why: {m["why"]}\nquote (automatic transcript, may contain errors): {said}')
    n_ok = sum(1 for _, m in pool.values() if m["score"] >= 5)
    gags = sorted((g for g, n in gag_n.items() if n >= 2), key=lambda g: -gag_n[g])
    log.info("Director: %d moments sent out of %d in the library", len(lines), len(pool))
    ideas = load_ideas(data)
    done = "\n".join(f'- [{i["status"]}] {i["format"]}: {i["title"]}' for i in ideas[-40:]) or "(none yet)"
    maxv = int(cfg.get("max_ideas_per_run", 8))
    game = game_label(cfg)
    prompt = f"""You are the creative director of a YouTube Shorts / TikTok channel that turns {game} livestreams into viral videos.
You have a library of {len(sources)} stream(s) by: {", ".join(sorted({s["streamer"] for s in sources}))}.
The summaries were checked by watching the video: build on them and do NOT invent themes, conflicts or insults that the
summaries do not describe (this is {"friendly roleplay" if is_rp(cfg) else "friends joking around"}: banter is not insults). A title must be true to what the viewer will see.
Look for angles on your own: a theme that repeats across streams, a running gag, a character, a story, a rivalry, the single funniest
moment, a ranking. Propose up to {maxv} NEW video ideas that have a real chance to go viral; only ideas you honestly score 7+ by the viral score rubric (an empty list is better than a weaker idea). Prefer moments not used yet; a moment may
appear in more than one idea. Skip ideas you would not bet on. Write all on-screen text, captions and narrator lines in {lang}.
Library size: {n_ok} moments scored 5+, running gags: {", ".join(f"{g} ({gag_n[g]}x)" for g in gags) or "none"}.
With few moments, prefer 2-3 item compilations or character videos on a running gag and a ranking of the 3 best moments over a
single weak video; never pad an idea with moments that do not fit it.
Moments marked compilation-only go only inside compilation, versus or character items, never as a single.
{"signals: chat = how hard the stream chat laughed (0-1, 1 = 5x its usual rate: the audience found it funny), laugh = laughter heard in the audio, loud = loudness (loud is not funny)." if any("signals: " in x for x in lines) else ""}
{SCORE_RUBRIC} A single needs a moment scored 7+.

{FORMATS_GUIDE.replace("{game}", game)}

Ideas already proposed or made (do not repeat them, vary the formats, and do not reuse their title openings):
{done}

For every video give:
- format, title (the post title, curiosity gap, max 60 chars), header (on-screen header, 3-6 words ALL CAPS, wrap 1-2 key words
  in *asterisks*; for single it is the hook title), caption (post text + 4-7 hashtags incl. {game_tags(cfg)} and streamer names),
  score (1-10 by the viral score rubric in the system prompt; ideas under 7 are dropped), why (one line: the angle and why it can work),
- intro_voice (narrator hook for the first seconds, max 8 words; for single it is ALSO the on-screen title, so the title box and
  the voice say the same sentence), outro_voice (a question that makes people comment, max 6 words; shown, rarely spoken),
  mood (background music: "tense", "funny", "epic", "chill" or "sad"),
- items in play order: moment id, start/end in absolute seconds of that stream (tight cut on the payoff, inside the moment's range
  give or take 10 s, 7-12 s long so the item is understandable), zoom = absolute second of the climax, label (1-3 words: list entry for rankings, counter or tag otherwise),
  voice = "" (leave empty: the narrator only speaks the intro).

Moments:
{chr(10).join(lines)}"""
    emit("ideas", stage="thinking", moments=len(lines))
    plan = ask(prompt, DIRECTOR_SCHEMA, cfg, "director", timeout=600)
    _save(last_p, {"ids": cand_ids, "t": time.time()})
    new = []
    for v in plan["videos"]:
        if v["format"] == "single" and any(pool.get(it["moment"], (None, {}))[1].get("usable_in") == "compilation_only"
                                           for it in v["items"][:1]):
            log.info("Idea dropped: '%s' is a single on one compilation-only moment", v.get("title"))
            continue
        items = []
        for it in v["items"]:
            if it["moment"] not in pool:
                continue
            s, m = pool[it["moment"]]
            a = max(0.0, min(float(it["start"]), m["end"]))
            b = min(s["duration"], max(float(it["end"]), a + 3))
            if v["format"] != "single":
                b = min(b, a + 20)
            items.append({**it, "start": a, "end": b, "streamer": s["streamer"]})
        if not items:
            continue
        names = sorted({it["streamer"] for it in items})
        for k in ("title", "header", "caption", "intro_voice", "outro_voice"):
            v[k] = degender(v.get(k, ""), names[0] if len(names) == 1 else "the streamers", code)
        new.append({**v, "items": items, "id": f"idea_{int(time.time() * 1000)}_{len(new)}", "status": "proposed",
                    "created": time.time(), "language": code})
    new, low = virality.gate_ideas(new, [m for _, m in pool.values()], cfg)
    for i in low:
        log.info("Idea not suggested: '%s' (%s)", i.get("title"), i["drop_why"])
    ideas = load_ideas(data) + new
    save_ideas(data, ideas)
    emit("ideas", ideas=ideas, new=len(new))
    log.info("The director suggested %d ideas", len(new))
    return new


def run_make(idea_id, cfg, data, auto=False):
    """Crea il video di un'idea e segna come usati i contenuti (cosi' non scadono)."""
    ideas = load_ideas(data)
    idea = next((i for i in ideas if i["id"] == idea_id), None)
    if not idea:
        raise RuntimeError(f"idea {idea_id} not found")
    disk_check(data, cfg, 1 * storage.GB, "the edit")
    srcs = {s["sid"]: s for s in load_sources(data)}
    items = []
    for it in idea["items"]:
        sid = it["moment"].split(":")[0]
        s = srcs.get(sid)
        if not s or not os.path.exists(s["path"]):
            log.warning("content %s is no longer in the library: skipping", sid)
            continue
        tx = read_json(lib_dir(data) / "sources" / sid / "transcript.json")
        items.append({**it, "src": {"path": s["path"], "duration": s["duration"], "tx": tx, "streamer": s["streamer"], "sid": sid}})
    if not items:
        raise RuntimeError("the content of this idea was deleted")
    _set_idea(data, idea_id, status="making", making_pid=os.getpid(), making_since=time.time())
    cfg = cfg_for(cfg, [it["src"]["streamer"] for it in items])
    code = idea.get("language") or editor.content_lang(cfg, items[0]["src"]["tx"])[0]
    try:
        if idea["format"] == "single":
            it = items[0]
            s = it["src"]
            m = next((m for m in srcs[s["sid"]]["moments"] if m["id"] == it["moment"]), {})
            hook = (idea.get("intro_voice") or "").strip()
            why = (f'The director already approved this video; the summary below was checked by watching the video.\n'
                   f'Approved post title: "{idea.get("title", "")}". Summary: {m.get("summary", "")}. '
                   f'Context: {m.get("context", "")}. Angle: {idea.get("why", "")}.\n'
                   f'Keep title and hook_voice exactly as given: hook_voice = title = "{hook or idea.get("header", "").replace("*", "")}". '
                   f'Do not add themes, conflicts or claims that the summary does not describe. Write everything in '
                   f'{editor.LANG_NAMES.get(code, code)}.')
            ctx = {"streamer": s["streamer"], "source": s["path"], "peak_abs": it["zoom"], "reasons": m.get("tags", []),
                   "why": why, "idea": idea, "language": code, "summary": m.get("summary", ""),
                   "context": m.get("context", ""), "title": idea.get("title"), "header": idea.get("header"),
                   "hook_voice": hook, "outro_voice": idea.get("outro_voice"), "caption": idea.get("caption"), "auto": auto}
            rec = process_moment([(s["path"], 0, s["duration"])], max(0, it["start"] - 4), min(s["duration"], it["end"] + 4),
                                 ctx, cfg, data, tx_full=s["tx"])
        else:
            moms = [m for s in srcs.values() for m in s["moments"]]
            if not virality.passes(idea, moms, cfg):
                if auto:
                    _set_idea(data, idea_id, status="proposed", error="below 7: not made automatically")
                    return None
                emit("warning", idea=idea_id, msg=f"Idea below 7 ({virality.viral_score(idea, moms)['score']}/100): making it because you asked for it")
            rec = render_multi({**idea, "items": items}, cfg, data, code)
    except Exception as e:
        _set_idea(data, idea_id, status="proposed", error=str(e))
        emit("make_error", idea=idea_id, error=str(e))
        raise
    if not rec and auto:
        _set_idea(data, idea_id, status="proposed", error="not made automatically: below 7 after editing (or edit failed)")
        return None
    if not rec:
        # process_moment ha gia' mandato l'evento job/errore: l'idea torna tra le proposte (si puo' riprovare)
        _set_idea(data, idea_id, status="proposed", error="montaggio fallito (vedi Attivita')")
        emit("make_error", idea=idea_id, error="edit failed")
        raise RuntimeError("video edit failed")
    _set_idea(data, idea_id, status="made", clip=rec["id"], error=None)
    now = time.time()
    for s in load_sources(data):
        touched = False
        for m in s["moments"]:
            if any(it["moment"] == m["id"] for it in items):
                m.setdefault("used", []).append(rec["id"])
                touched = True
        if touched:
            s["last_used"] = now
            save_source(data, s)
    return rec


def _set_idea(data, idea_id, **kw):
    ideas = load_ideas(data)
    for i in ideas:
        if i["id"] == idea_id:
            i.update(kw)
    save_ideas(data, ideas)
    emit("ideas", ideas=ideas)


def run_ingest(srcs, cfg, data, auto=True):
    """Aggiunge le live alla libreria, poi (auto) il regista pensa le idee e crea subito le migliori."""
    prune_library(data, cfg)
    for x in srcs:
        try:
            ingest_source(x["src"], x.get("streamer") or "streamer", cfg, data)
        except Exception as e:
            log.exception("Content %s not added", x["src"])
            emit("vod", stage="errore", error=str(e), src=x["src"])
        emit_library(data, cfg)
    if auto:
        think_and_make(cfg, data)
    emit("vod", stage="fatto")
    emit_library(data, cfg)


_think_lock = threading.Lock()


def think_and_make(cfg, data):
    """Il regista propone nuove idee sulla libreria e crea subito quelle col voto piu' alto."""
    with _think_lock:
        new = run_ideas(cfg, data)
    thr = max(virality.MIN_SCORE, int(cfg.get("min_viral_score", 7)), int(cfg.get("auto_make_score", 8)))
    best = sorted([i for i in new if i["score"] >= thr and i.get("viral", 0) >= virality.bar_for(cfg)],
                  key=lambda i: (-i.get("viral", 0), -i["score"]))
    for i in best[:int(cfg.get("auto_make_max", 3))]:
        try:
            run_make(i["id"], cfg, data, auto=True)
        except Exception:
            log.exception("Idea %s not made", i["id"])



def _speech_edges(tx):
    """Frasi con i confini esatti delle parole: [(inizio, fine)] in ordine."""
    words = sorted(tx.get("words") or [], key=lambda w: w["s"])
    out = []
    for sg in sorted(tx.get("segments") or [], key=lambda x: x["s"]):
        ws = [w for w in words if w["e"] > sg["s"] - 0.05 and w["s"] < sg["e"] + 0.05]
        out.append((ws[0]["s"], ws[-1]["e"]) if ws else (sg["s"], sg["e"]))
    return out


def snap_item(tx, st, en, zoom, dur, lo=5.0, hi=14.0):
    """Confini di un pezzo agganciati alle frasi (tempi assoluti della live): si parte all'inizio della frase che
    prepara la battuta e si chiude a fine frase, tenendo la risata/reazione subito dopo. Lunghezza lo..hi secondi."""
    sents = _speech_edges(tx)
    words = sorted(tx.get("words") or [], key=lambda w: w["s"])
    zoom = min(max(zoom, st), en) if en > st else zoom
    # inizio: la frase che contiene st (se non torna indietro piu' di 3 s), altrimenti la prossima entro 1.5 s
    a = st
    cont = [x for x in sents if x[0] <= st < x[1] + 0.2]
    nxt = [x for x in sents if st <= x[0] <= st + 1.5]
    if cont and st - cont[0][0] <= 3.0:
        a = cont[0][0]
    elif nxt:
        a = nxt[0][0]
    elif cont:      # frase troppo lunga: si parte da una parola vicina dopo una pausa
        ws = [w for w in words if st - 1.0 <= w["s"] <= st + 1.0]
        a = ws[0]["s"] if ws else st
    # fine: la frase che contiene en (se non va oltre 3 s), altrimenti l'ultima parola prima di en
    b = en
    cont = [x for x in sents if x[0] - 0.2 < en <= x[1]]
    if cont and cont[-1][1] - en <= 3.0:
        b = cont[-1][1]
    elif cont:
        ws = [w for w in words if en - 1.5 <= w["e"] <= en + 0.5]
        b = ws[-1]["e"] if ws else en
    # coda di reazione (risata, urlo senza parole): fino a 0.9 s se non riparte subito un'altra frase
    after = [x[0] for x in sents if x[0] > b + 0.05]
    b = min(b + 0.9, (after[0] - 0.1) if after else b + 0.9)
    a, b = a - 0.12, b + 0.1
    if zoom > b - 1.0:                      # il momento clou deve stare dentro, con un attimo dopo
        b = zoom + 1.5
    if zoom < a + 0.5:
        a = zoom - 1.0
    if b - a > hi:                          # troppo lungo: si tiene la finestra attorno al clou
        a = max(a, zoom - hi * 0.65)
        b = a + hi
        ends = [x[1] for x in sents if zoom + 1.0 <= x[1] <= b] or [w["e"] for w in words if zoom + 1.0 <= w["e"] <= b]
        if ends:
            b = ends[-1] + 0.3
        starts = [x[0] for x in sents if a <= x[0] <= zoom - 1.0]
        if starts:
            a = starts[0] - 0.12
    if b - a < lo:                          # troppo corto per capirsi: prima contesto, poi reazione
        need = lo - (b - a)
        a, b = a - need * 0.6, b + need * 0.4
    a, b = max(0.0, a), min(dur, b)
    return round(a, 3), round(b, 3)


def trim_dead_air(tx, length, zoom, max_gap=1.1):
    """Segmenti [inizio, fine] (secondi del pezzo) senza i silenzi lunghi; il clou e la reazione restano interi."""
    words = sorted(tx.get("words") or [], key=lambda w: w["s"])
    if not words:
        return [[0.0, length]]
    keep_a, keep_b = zoom - 0.6, zoom + 1.6
    cuts = []
    for w0, w1 in zip(words, words[1:]):
        g0, g1 = w0["e"] + 0.25, w1["s"] - 0.15
        if w1["s"] - w0["e"] > max_gap and g1 - g0 > 0.4 and (g1 < keep_a or g0 > keep_b):
            cuts.append((g0, g1))
    lead = words[0]["s"] - 0.3
    segs, cur = [], (lead if 0.6 < lead < keep_a else 0.0)     # silenzio iniziale via
    for g0, g1 in cuts:
        if g0 < cur:
            continue
        if g0 - cur >= 1.2:          # un pezzo troppo corto non si stacca: il silenzio dopo resta
            segs.append([cur, g0])
            cur = g1
    if length - cur >= 0.8 or not segs:
        segs.append([cur, length])
    else:
        segs[-1][1] = length
    return [[round(x, 3), round(y, 3)] for x, y in segs]


# ---------------------------------------------------------------- ritmo delle clip singole (silenzi tra le parole)

DEAD_AIR_GAP = 0.35        # pausa tra due parole oltre la quale si taglia
PAD_IN, PAD_OUT = 0.12, 0.2    # margine prima della parola che riparte / dopo quella che finisce
MIN_CUT, MIN_PIECE = 0.15, 0.8  # taglio piu' corto che vale la pena fare; pezzo tenuto piu' corto (sanitize: 0.8)
QUIET_DB = 10.0            # una pausa e' "morta" solo se l'audio e' almeno 10 dB sotto la voce (risate, urla, botti no)


def audio_energy(path, hop=0.05):
    """Livello dell'audio (dB, finestre da hop s) del raw, mono 16 kHz. None se non c'e' audio o non si legge."""
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                            "-f", "f32le", "-"], capture_output=True, timeout=300, **NOWIN)
        x = np.frombuffer(r.stdout, np.float32)
        n = int(16000 * hop)
        if r.returncode != 0 or len(x) < n * 4:
            return None
        x = x[:len(x) // n * n].reshape(-1, n)
        return 20 * np.log10(np.sqrt((x.astype(np.float64) ** 2).mean(axis=1)) + 1e-7), hop
    except Exception as e:
        log.warning("audio level for the pacing not read (%s)", e)
        return None


def protect_spans(plan):
    """Tratti (secondi del raw) dove i silenzi non si tagliano: fanno parte della battuta.
    1 s prima di ogni zoom (la battuta) e la sua tenuta; il silenzio dopo un colpo (shake, crash, freeze, sfx);
    cold open, replay, meme; dal picco della reazione in poi."""
    fx = {f.get("t"): f for f in plan.get("zoom_fx") or []}
    out = []
    for i, z in enumerate(plan.get("zooms") or []):
        f = fx.get(z) or {}
        out.append((z - 1.0, z + max(1.5 if i == 0 else 0.8, f.get("hold") or 0) + (1.0 if f.get("kind") == "crash" else 0)))
    for s in plan.get("shake") or []:
        out.append((s["t"] - 0.3, s["t"] + 1.2))
    for x in plan.get("sfx") or []:
        out.append((x["t"] - 0.3, x["t"] + 1.0))
    for t in plan.get("flashes") or []:
        out.append((t - 0.3, t + 1.0))
    fr = plan.get("freeze")
    if isinstance(fr, dict):
        out.append((fr["t"] - 1.0, fr["t"] + 1.2))
    for k in ("cold_open", "replay"):
        v = plan.get(k)
        if isinstance(v, dict):
            out.append((v["start"] - 0.2, v["end"] + 0.2))
    mm = plan.get("meme")
    if isinstance(mm, dict):
        out.append((mm["t"] - 0.5, mm["t"] + 1.0))
    for k in ("labels", "names", "emoji"):
        for x in plan.get(k) or []:
            if isinstance(x, dict) and x.get("t") is not None:
                out.append((x["t"] - 0.2, x["t"] + 0.5))
    p = plan.get("end_after_peak")
    if p is not None:
        out.append((p - 1.0, float("inf")))
    return out


def pace_segments(segs, words, protect, energy, min_total=None, gap=DEAD_AIR_GAP, quiet_db=QUIET_DB):
    """Tagli [inizio, fine] (secondi del raw) senza le pause morte tra le parole: pausa > gap, margini PAD_OUT dopo la
    parola e PAD_IN prima della successiva, audio davvero quieto (energy), mai nei tratti protetti, mai sotto min_total
    secondi in tutto e mai pezzi sotto MIN_PIECE. Senza energy (niente audio) i tagli restano come sono."""
    segs = [[float(a), float(b)] for a, b in segs]
    if energy is None or not words:
        return segs
    db, hop = energy
    words = sorted(words, key=lambda w: w["s"])
    speech = [db[int(w["s"] / hop):max(int(w["s"] / hop) + 1, int(w["e"] / hop))] for w in words]
    speech = np.concatenate([s for s in speech if len(s)]) if any(len(s) for s in speech) else np.array([])
    if not len(speech):
        return segs
    thr = float(np.median(speech)) - quiet_db

    def quiet(a, b):
        w = db[int(a / hop):int(math.ceil(b / hop))]
        return len(w) > 0 and float(np.percentile(w, 90)) < thr

    cands = []
    for k, (a, b) in enumerate(segs):
        inside = [w for w in words if w["s"] >= a - 0.05 and w["e"] <= b + 0.05]
        for w0, w1 in zip(inside, inside[1:]):
            g = w1["s"] - w0["e"]
            if g <= gap:
                continue
            po = PAD_OUT if g - PAD_IN - PAD_OUT >= MIN_CUT else PAD_IN
            c0, c1 = max(a, w0["e"] + po), min(b, w1["s"] - PAD_IN)
            if c1 - c0 < MIN_CUT or any(c0 < y and c1 > x for x, y in protect) or not quiet(c0, c1):
                continue
            cands.append((c1 - c0, k, c0, c1))
    total = sum(b - a for a, b in segs)
    cuts = {k: [] for k in range(len(segs))}
    for ln, k, c0, c1 in sorted(cands, reverse=True):     # prima le pause piu' lunghe
        if min_total is not None and total - ln < min_total:
            continue
        trial = sorted(cuts[k] + [(c0, c1)])
        a, b = segs[k]
        edges = [a] + [x for c in trial for x in c] + [b]
        if all(edges[i + 1] - edges[i] >= MIN_PIECE for i in range(0, len(edges), 2)):
            cuts[k] = trial
            total -= ln
    out = []
    for k, (a, b) in enumerate(segs):
        cur = a
        for c0, c1 in cuts[k]:
            out.append([round(cur, 3), round(c0, 3)])
            cur = c1
        out.append([round(cur, 3), round(b, 3)])
    return out


def pace_plan(plan, tx, raw, cfg, energy=None):
    """Toglie le pause morte da una clip singola gia' passata da sanitize_plan (mai rifare sanitize: gli zoom sono gia'
    secondi). energy: livello audio gia' letto (test); se no si legge dal raw. -> secondi tolti."""
    if cfg.get("pacing", True) is False or not (tx or {}).get("words"):
        return 0.0
    if energy is None:
        energy = audio_energy(raw)
    before, n0 = sum(b - a for a, b in plan["segments"]), len(plan["segments"])
    segs = pace_segments(plan["segments"], tx["words"], protect_spans(plan), energy,
                         min_total=editor.CLIP_MIN, gap=float(cfg.get("dead_air_gap", DEAD_AIR_GAP)),
                         quiet_db=float(cfg.get("dead_air_db", QUIET_DB)))
    cut = before - sum(b - a for a, b in segs)
    if cut > 0.01:
        plan["segments"] = segs
        review.prune_to_segments(plan)
        log.info("pacing: removed %.1f s of pauses (%d cuts)", cut, len(segs) - n0)
    return round(max(0.0, cut), 2)


def _loudnorm_json(stderr):
    m = re.findall(r"\{[^{}]*\}", stderr or "", re.S)
    return json.loads(m[-1]) if m else None


def _gain_limit_chain(ms, target_i=-14.0, tp=-1.5):
    """Guadagno lineare verso target_i + limitatore sovracampionato 4x (come il mix dei singoli): niente loudnorm,
    che in pratica lavora sempre in modalita' dinamica (AGC). Con PLR > 20 dB il guadagno si limita a ~6 dB di limiting."""
    i, t = float(ms["input_i"]), float(ms["input_tp"])
    g = target_i - i
    if t - i > 20:
        g = min(g, tp + 6.0 - t)
    lim = 10 ** ((tp - 0.6) / 20)
    log.info("join: %.1f LUFS / TP %.1f -> gain %+.1f dB, limiter at %.1f dBFS (estimated reduction %.1f dB)",
             i, t, g, tp - 0.6, max(0.0, t + g + 0.3 - (tp - 0.6)))
    return (f"volume={g + 0.3:.2f}dB,aresample=192000,alimiter=limit={lim:.3f}:attack=0.5:release=40:level=false,"
            f"aresample=48000")


def _video_dur(path):
    """Durata della traccia video (non del contenitore). -> secondi o None."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip().splitlines()[0])
    except Exception:
        return None


def join_parts(files, durs, out):
    """Unisce le parti: video copiato, audio con 30 ms di dissolvenza a ogni giunta e UNA sola regolazione del volume
    (misura + guadagno lineare + limitatore) su tutto il video, cosi' non ci sono salti di volume tra una parte e l'altra."""
    lst = Path(out).with_name("parts.txt")
    lst.write_text("".join(concat_line(f) for f in files), encoding="utf-8")
    ins = ["-f", "concat", "-safe", "0", "-i", str(lst)]
    for f in files:
        ins += ["-i", str(f)]
    fl = []
    for k, f in enumerate(files):
        # l'audio di ogni parte lungo ESATTAMENTE quanto il suo video: il video si unisce copiato (concat), l'audio
        # col filtro concat; qualche centesimo di differenza per parte si sommava a ogni giunta (audio fuori sync)
        d = _video_dur(f) or durs[k]
        fl.append(f"[{k + 1}:a]aresample=48000,aformat=channel_layouts=stereo,apad,atrim=0:{d:.6f},asetpts=PTS-STARTPTS,"
                  f"afade=t=in:d=0.03,afade=t=out:st={max(0.0, d - 0.03):.3f}:d=0.03[a{k}]")
    fl.append("".join(f"[a{k}]" for k in range(len(files))) + f"concat=n={len(files)}:v=0:a=1[acat]")
    target = "I=-14:TP=-1.5:LRA=11"
    try:
        r = editor.run(["ffmpeg", "-hide_banner", "-nostats", "-v", "info", "-y", *ins, "-filter_complex",
                        ";".join(fl) + f";[acat]loudnorm={target}:print_format=json[ln]", "-map", "[ln]", "-f", "null", "-"])
        ms = _loudnorm_json(r.stderr)
        if ms and float(ms["input_i"]) > -70:
            norm = _gain_limit_chain(ms)
        else:
            norm = f"loudnorm={target}"
    except Exception as e:
        log.warning("volume measurement failed (%s): one-pass loudnorm", e)
        norm = f"loudnorm={target}"
    editor.run(["ffmpeg", "-y", "-v", "error", *ins, "-filter_complex", ";".join(fl) + f";[acat]{norm},aresample=48000[aout]",
                "-map", "0:v", "-map", "[aout]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart", str(out)])
    lst.unlink(missing_ok=True)


def _spec_kw(kw):
    """Argomenti di render salvati in JSON -> forma che render si aspetta."""
    kw = dict(kw)
    if kw.get("rank_list"):
        labels, revealed, cur = kw["rank_list"]
        kw["rank_list"] = (labels, set(revealed), cur)
    if isinstance(kw.get("music"), list):
        kw["music"] = tuple(kw["music"])
    if kw.get("voice_lines") is not None:
        kw["voice_lines"] = [tuple(x) for x in kw["voice_lines"]]
    if kw.get("extra_sfx"):
        kw["extra_sfx"] = [tuple(x) for x in kw["extra_sfx"]]
    return kw


def render_parts(d, specs, cfg, overrides=None, credit=None, out=None):
    """Rende ogni parte salvata in clip.json["parts_spec"] e le unisce in `out` (final.mp4); la miniatura e' accanto
    (stesso nome, .jpg). Ritorna (risultati delle parti, miniatura)."""
    out = Path(out) if out else d / "final.mp4"
    parts = []
    for i, sp in enumerate(specs):
        raw = Path(sp["raw"]) if Path(sp["raw"]).is_absolute() else d / sp["raw"]
        emit("job", id=d.name, stage=f"{sp.get('stage', 'parte')} {i + 1}/{len(specs)}")
        o = dict(overrides or {})
        if i == 0 and credit:
            o = credit_overrides(credit, cfg, o)       # credito "@streamer" solo nei primi secondi
        else:
            o.setdefault("credit_text", "")
        res = do_render(raw, sp["plan"], sp["tx"], cfg, d / f"part_{i}.mp4", overrides=o, **_spec_kw(sp["kw"]))
        parts.append(res)
    join_parts([p["file"] for p in parts], [p["duration"] for p in parts], out)
    thumb = out.with_suffix(".jpg")
    # miniatura: quella della parte col colpo migliore (anteprima del #1 se c'e', se no l'ultima parte, il gran
    # finale), scelta e titolata da editor.render come per i video singoli
    k = next((i for i, sp in enumerate(specs) if str(sp.get("stage", "")).startswith("anteprima")), len(parts) - 1)
    best = Path(parts[k]["thumb"]) if parts else None
    try:
        if not best or not best.exists():
            raise OSError("thumbnail of the missing part")
        os.replace(best, thumb)
    except OSError:
        editor.run(["ffmpeg", "-y", "-v", "error", "-ss", "1.0", "-i", str(out), "-frames:v", "1",
                    "-vf", "scale=360:-2", str(thumb)])
    for p in parts:
        Path(p["file"]).unlink(missing_ok=True)
        if Path(p["thumb"]) != thumb:
            Path(p["thumb"]).unlink(missing_ok=True)
    return parts, thumb


def render_multi(v, cfg, data, code):
    """Monta un video a piu' momenti (classifica, compilation, versus, storytime)."""
    cid = f"{time.strftime('%Y%m%d-%H%M%S')}_{slug(v['format'])}"
    d = Path(data).resolve() / "clips" / cid
    streamers = sorted({it["src"]["streamer"] for it in v["items"]})
    emit("job", id=cid, streamer=", ".join(streamers), stage=v["format"])
    try:
        with cost_meter() as cost:
            rec = _render_multi(v, cfg, d, cid, code, streamers)
        rec["cost_usd"], rec["claude_calls"] = round(cost["usd"], 4), cost["calls"]
        write_json(d / "clip.json", rec)
        return rec
    except Exception as e:
        log.exception("Video %s failed", cid)
        emit("job", id=cid, stage="errore", error=str(e))
        raise


def _render_multi(v, cfg, d, cid, code, streamers):
    (d / "items").mkdir(parents=True, exist_ok=True)
    items = v["items"]
    ranking = v["format"] == "ranking"
    labels = []
    if ranking:
        n = len(items)
        for i, it in enumerate(items):
            it["rank"] = n - i  # si mostrano dal numero piu' alto all'1
        labels = [it["label"] for it in sorted(items, key=lambda x: x["rank"])]
    import sfx as sfxlib
    mus = None
    if cfg.get("music", "auto") != "off":
        # mood scelto dal regista (stesse tracce per mood del render singolo); una traccia sola per tutte le parti
        mood = v.get("mood") if v.get("mood") in editor.MUSIC_MOODS else None
        got = sfxlib.pick_item("music", sfxlib.rng_for(cid), mood=mood)
        mus = (got["path"], got["dur"], got["id"]) if got else None
        if got:
            log.info("music: %s (mood %s)", got["id"], mood or "any")
    mus_off = 5.0
    cams, specs, revealed = {}, [], set()
    num = {"it": "Numero", "en": "Number", "es": "Número", "fr": "Numéro", "pt": "Número", "de": "Platz"}.get(code, "Number")
    want_sfx = cfg.get("sfx", True)

    def music_at(length):
        nonlocal mus_off
        m = [mus[0], mus_off % max(1.0, mus[1] - 2)] if mus else False
        mus_off += length
        return m

    def cut(it, a, b, name):
        s = it["src"]
        raw = d / "items" / name
        ra, rb = editor.cut_raw([(s["path"], 0, s["duration"])], a, b, raw)
        if s["path"] not in cams:
            cams[s["path"]] = detect_cam(raw, cfg, s["streamer"])
        return raw, ra, rb, subset_tx(s["tx"], ra, rb)

    # cold open: 1 s del numero 1 (il colpo, senza la risposta) prima di tutto
    if ranking and cfg.get("ranking_tease", True) and len(items) >= 3:
        top = items[-1]
        z = float(top["zoom"])
        raw, ra, rb, tx = cut(top, max(0.0, z - 0.5), min(top["src"]["duration"], z + 0.6), "tease.mp4")
        ln = rb - ra
        plan = {"segments": [[0.0, ln]], "zooms": [min(max(z - ra, 0.1), ln - 0.1)], "title": "", "sfx": [], "labels": []}
        specs.append({"raw": "items/tease.mp4", "plan": plan, "tx": tx, "stage": "teaser #1",
                      "kw": {"facecam": cams[top["src"]["path"]], "header": v["header"], "rank_list": None,
                             "streamer": top["src"]["streamer"],
                             "voice_lines": [], "lang": code, "music": music_at(ln),
                             "extra_sfx": [[max(0.0, ln - 0.35), "whoosh"]] if want_sfx and ln > 0.7 else None}})
    for i, it in enumerate(items):
        s = it["src"]
        a, b = snap_item(s["tx"], float(it["start"]), float(it["end"]), float(it["zoom"]), s["duration"],
                         lo=float(cfg.get("item_min_s", 5)), hi=float(cfg.get("item_max_s", 14)))
        last = i == len(items) - 1
        if last:
            b = min(s["duration"], b + 0.6)
        raw, ra, rb, tx = cut(it, a, b, f"item_{i}.mp4")
        ln = rb - ra
        z = min(max(float(it["zoom"]) - ra, 0.5), ln - 0.5)
        segs = trim_dead_air(tx, ln, z)
        # narratore breve: gancio all'inizio, nelle classifiche solo "Numero N"
        line = f'{num} {it["rank"]}.' if ranking else ""
        if cfg.get("narration", "intro") == "full":
            line = (line + " " + it.get("voice", "")).strip()
        if i == 0:
            line = (degender(v["intro_voice"].strip(), streamers[0] if len(streamers) == 1 else "", code) + " " + line).strip()
        voice = [[0.1, line, "start"]] if line else []
        if last and v.get("outro_voice") and cfg.get("narration", "intro") == "full":
            voice.append([0, v["outro_voice"], "end"])
        plan = {"segments": segs, "zooms": [z], "title": "", "sfx": [],
                "labels": [] if ranking else [{"t": segs[0][0] + 0.05, "text": it["label"]}]}
        rank_list = None
        if ranking:
            revealed.add(it["rank"])
            rank_list = [labels, sorted(revealed), it["rank"]]
        total = sum(y - x for x, y in segs)
        # il whoosh si sente alla fine della parte prima, cosi' non copre "Numero N"
        whoosh = [[max(0.0, total - 0.35), "whoosh"]] if want_sfx and not last and total > 1.0 else None
        specs.append({"raw": f"items/item_{i}.mp4", "plan": plan, "tx": tx, "stage": v["format"],
                      "kw": {"facecam": cams[s["path"]], "header": v["header"], "rank_list": rank_list, "streamer": s["streamer"],
                             "voice_lines": voice, "lang": code, "music": music_at(total), "extra_sfx": whoosh}})
        it["cut"] = [ra, rb]
    parts, thumb = render_parts(d, specs, cfg, credit=streamers)
    caption = add_credit(v.get("caption", ""), streamers, cfg)
    rec = {"id": cid, "kind": v["format"], "dir": str(d), "streamer": ", ".join(streamers), "source": "progetto",
           "items": [{"streamer": it["src"]["streamer"], "source": it["src"]["path"], "start": it["start"], "end": it["end"],
                      "cut": it.get("cut"), "label": it["label"], "voice": it.get("voice", ""), "rank": it.get("rank")}
                     for it in items],
           "plan": {"title": v["title"], "header": v["header"], "caption": caption, "viral_score": v["score"],
                    "why": v["why"], "intro_voice": v["intro_voice"], "outro_voice": v["outro_voice"], "segments": []},
           "tx": {"words": [], "segments": []}, "file": str(d / "final.mp4"), "thumb": str(thumb),
           "duration": sum(p["duration"] for p in parts), "layout": parts[-1]["layout"], "language": code,
           "scene": parts[-1].get("scene"),
           "idea": v.get("id"), "parts_spec": specs, "credit": streamers, "created": time.time()}
    write_json(d / "clip.json", rec)
    # critica del video intero: solo giudizio e controlli, niente correzione automatica (piu' parti, piu' piani)
    run_critic(rec, cfg, parts=lambda: _parts_text(specs, parts, items))
    write_json(d / "clip.json", rec)
    emit("clip", **{k: v_ for k, v_ in rec.items() if k not in ("tx", "parts_spec")})
    return rec


def _parts_text(specs, parts, items=None):
    """Le parti di un video a piu' momenti, per il critico: fase, durata, etichetta."""
    labels = [it.get("label", "") for it in items or []]
    out, k = [], 0
    for sp, p in zip(specs, parts):
        lab = ""
        if not str(sp.get("stage", "")).startswith("anteprima") and k < len(labels):
            lab, k = labels[k], k + 1
        out.append(f"{sp.get('stage', 'parte')} {p.get('duration', 0):.1f} s" + (f" \"{lab}\"" if lab else ""))
    return out



# ---------------------------------------------------------------- classifica (formato YouTube)

RANK_SCHEMA = {
    "type": "object",
    "properties": {
        "header": {"type": "string"},
        "intro_voice": {"type": "string"},
        "outro_voice": {"type": "string"},
        "caption": {"type": "string"},
        "entries": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "rank": {"type": "integer"}, "label": {"type": "string"}, "voice": {"type": "string"}},
            "required": ["id", "rank", "label", "voice"]}},
    },
    "required": ["header", "intro_voice", "outro_voice", "caption", "entries"],
}


def _payoff_window(rec):
    """Il pezzo piu' forte di una clip: attorno al primo zoom (il momento clou)."""
    dur = editor.probe(Path(rec["dir"]) / "raw.mp4")["duration"]
    segs = rec["plan"]["segments"]
    z = (rec["plan"].get("zooms") or [segs[-1][1] - 3])[0]
    a, b = max(0.0, z - 5.0), min(dur, z + 3.5)
    if b - a < 7:
        a, b = max(0.0, b - 7), min(dur, max(b, a + 7))
    return a, b, z, dur


def run_compile(clip_dirs, cfg, data, max_items=5):
    recs = [read_json(Path(d) / "clip.json") for d in clip_dirs]
    recs = [r for r in recs if r.get("kind") != "classifica" and (Path(r["dir"]) / "raw.mp4").exists()]
    if len(recs) < 2:
        raise RuntimeError("at least 2 videos are needed for a ranking")
    code, lang = editor.content_lang(cfg, recs[0].get("tx"))
    streamers = sorted({r["streamer"] for r in recs})
    cfg = cfg_for(cfg, streamers)
    items = []
    for r in recs:
        a, b, z, _ = _payoff_window(r)
        said = " ".join(w["w"] for w in r["tx"]["words"] if a <= w["s"] <= b)
        items.append(f'- id "{r["id"]}" | streamer {r["streamer"]} | score {r["plan"]["viral_score"]} | {r["plan"]["title"]} | '
                     f'why: {r["plan"]["why"][:220]} | said at the climax: "{said[:200]}"')
    n = min(max_items, len(recs))
    prompt = f"""You are writing a ranking-format YouTube Short ("Top {n}") from {game_label(cfg)} stream moments, like the viral "TOP 5" shorts:
a fixed header on top, a numbered list on the left that fills in, and a narrator who introduces each clip with a witty one-liner.
The narrator's original commentary is what makes this transformative (not a reupload). Write everything in {lang}.

Pick the best {n} moments below and rank them (rank 1 = best, it is shown last).
- header: 3-6 words, ALL CAPS, wrap 1-2 key words in *asterisks* to color them (e.g. "MOST *INSANE* MOMENTS IN {game_label(cfg).upper()}").
- intro_voice: narrator hook for the very first second, max 10 words, a question or bold claim.
- for each entry: label = 1-3 words shown in the list next to the number; voice = narrator line said as the clip starts, max 10 words,
  funny and relatable ("When your dad sees you play football"-style), never spoil the punchline, never guess gender (use the streamer name).
- outro_voice: max 8 words call to action (like / follow).
- caption: post text in {lang} with 4-7 hashtags ({game_tags(cfg)} + streamer names).
Use only the ids given.

Moments:
{chr(10).join(items)}"""
    rk = ask(prompt, RANK_SCHEMA, cfg, "rank")
    by_id = {r["id"]: r for r in recs}
    entries = [e for e in rk["entries"] if e["id"] in by_id]
    entries = sorted({e["id"]: e for e in entries}.values(), key=lambda e: e["rank"])[:n]
    for i, e in enumerate(entries):
        e["rank"] = i + 1
    if len(entries) < 2:
        raise RuntimeError("Claude did not choose enough moments")
    labels = [e["label"] for e in entries]
    order = sorted(entries, key=lambda e: -e["rank"])  # dal numero piu' alto all'1

    cid = f"{time.strftime('%Y%m%d-%H%M%S')}_classifica"
    d = Path(data).resolve() / "clips" / cid
    d.mkdir(parents=True, exist_ok=True)
    emit("job", id=cid, streamer=", ".join(streamers), stage="classifica")
    try:
        specs, revealed = [], set()
        for i, e in enumerate(order):
            rec = by_id[e["id"]]
            a, b, z, dur = _payoff_window(rec)
            if i == len(order) - 1:
                b = min(dur, b + 3)
            revealed.add(e["rank"])
            who = rec["streamer"]
            voice = [[0.1, degender((rk["intro_voice"] + " " if i == 0 else "") + e["voice"], who, code), "start"]]
            if i == len(order) - 1:
                voice.append([0, degender(rk["outro_voice"], who, code), "end"])
            plan = {"segments": [[a, b]], "zooms": [z], "labels": [], "title": ""}
            specs.append({"raw": str(Path(rec["dir"]) / "raw.mp4"), "plan": plan, "tx": rec["tx"], "stage": "classifica",
                          "kw": {"facecam": rec.get("facecam"), "header": rk["header"], "streamer": rec["streamer"],
                                 "rank_list": [labels, sorted(revealed), e["rank"]], "voice_lines": voice, "lang": code}})
        parts, thumb = render_parts(d, specs, cfg, credit=streamers)
    except Exception as ex:
        log.exception("Ranking %s failed", cid)
        emit("job", id=cid, stage="errore", error=str(ex))
        raise
    total = sum(p["duration"] for p in parts)
    rec = {"id": cid, "kind": "classifica", "dir": str(d), "streamer": ", ".join(streamers), "source": "classifica",
           "items": [{"id": e["id"], "rank": e["rank"], "label": e["label"], "voice": e["voice"]} for e in entries],
           "plan": {"title": rk["header"].replace("*", ""), "caption": add_credit(rk["caption"], streamers, cfg),
                    "viral_score": min(max(sc := [by_id[e["id"]]["plan"]["viral_score"] for e in entries]), round(sum(sc) / len(sc)) + 1),
                    "header": rk["header"],
                    "why": f"Ranking of {len(entries)} moments with a narrator", "segments": []},
           "tx": {"words": [], "segments": []}, "file": str(d / "final.mp4"), "thumb": str(thumb),
           "duration": total, "layout": parts[0]["layout"], "scene": parts[0].get("scene"), "language": code,
           "parts_spec": specs, "credit": streamers,
           "created": time.time()}
    write_json(d / "clip.json", rec)
    run_critic(rec, cfg, parts=lambda: _parts_text(specs, parts, [{"label": e["label"]} for e in order]))
    write_json(d / "clip.json", rec)
    emit("clip", **{k: v for k, v in rec.items() if k not in ("tx", "parts_spec")})
    return rec

# ---------------------------------------------------------------- monitor live

# trascrizione: un modello whisper per processo, una trascrizione alla volta (blocchi live, clip, libreria)
_tx_lock = threading.Lock()
_chunk_q = queue.Queue()
_chunk_worker = []
_lock_worker = threading.Lock()


def transcribe(path, cfg):
    with _tx_lock:
        return editor.transcribe(path, cfg)


def chunk_tx_path(chunk):
    return Path(chunk).with_suffix(".transcript.json")


def chunk_transcript(chunk, start, cfg):
    """Trascrizione di un blocco della live, fatta UNA volta e salvata accanto (<blocco>.transcript.json) con i tempi
    della registrazione (spostati di `start`). La usano le clip della live e poi la libreria."""
    f = chunk_tx_path(chunk)
    with _tx_lock:
        if f.exists():
            try:
                return read_json(f)
            except Exception:
                pass
        if not os.path.exists(chunk):
            return None
        t0 = time.time()
        tx = editor.transcribe(chunk, cfg)
        out = {"segments": [{**s, "s": s["s"] + start, "e": s["e"] + start} for s in tx["segments"]],
               "words": [{**w, "s": w["s"] + start, "e": w["e"] + start} for w in tx["words"]],
               "language": tx.get("language"), "offset": start}
        _save(f, out)
    log.info("Transcribed block %s in %.0f s", Path(chunk).name, time.time() - t0)
    return out


def _chunk_tx_loop(cfg):
    while True:
        chunk, start = _chunk_q.get()
        try:
            chunk_transcript(chunk, start, cfg)
        except Exception as e:
            log.warning("transcription of block %s failed (%s): it is done again later", Path(chunk).name, e)


def queue_chunk_tx(chunk, start, cfg):
    """Accoda un blocco finito al trascrittore in sottofondo (un solo thread per tutte le live)."""
    with _lock_worker:
        if not _chunk_worker:
            t = threading.Thread(target=_chunk_tx_loop, args=(cfg,), daemon=True)
            t.start()
            _chunk_worker.append(t)
    _chunk_q.put((chunk, start))


def _majority_lang(txs):
    votes = {}
    for t in txs:
        if t.get("language"):
            votes[t["language"]] = votes.get(t["language"], 0) + len(t.get("words") or []) + 1
    return max(votes, key=votes.get) if votes else None


def live_tx(chunks, a, b):
    """Trascrizione di [a, b] dai blocchi gia' trascritti, o None se manca anche un solo blocco (si trascrive il taglio)."""
    parts = [c for c in chunks if c[2] > a and c[1] < b]
    if not parts or not all(chunk_tx_path(c[0]).exists() for c in parts):
        return None
    try:
        txs = [read_json(chunk_tx_path(c[0])) for c in parts]
    except Exception:
        return None
    return {"segments": [s for t in txs for s in t["segments"]], "words": [w for t in txs for w in t["words"]],
            "language": _majority_lang(txs)}


def merge_chunk_transcripts(rdir, parts, cfg):
    """Trascrizione di full.mp4 (i blocchi uniti) dai blocchi: quelli che mancano si trascrivono adesso, gli altri si
    riusano. I tempi seguono la durata vera di ogni blocco nel file unito. Ritorna il percorso o None."""
    rdir = Path(rdir)
    starts = {}
    f = rdir / "chunks.csv"
    if f.exists():
        for r in csv.reader(f.read_text(encoding="utf-8", errors="replace").splitlines()):
            if len(r) >= 3:
                try:
                    starts[Path(r[0]).name] = float(r[1])
                except ValueError:
                    pass
    segs, words, txs, cum = [], [], [], 0.0
    try:
        for p in parts:
            st = starts.get(Path(p).name, cum)
            tx = chunk_transcript(p, st, cfg)
            if tx is None:
                return None
            sh = cum - float(tx.get("offset", st))
            segs += [{**s, "s": s["s"] + sh, "e": s["e"] + sh} for s in tx["segments"]]
            words += [{**w, "s": w["s"] + sh, "e": w["e"] + sh} for w in tx["words"]]
            txs.append(tx)
            cum += editor.probe(p)["duration"]
    except Exception as e:
        log.warning("block transcripts not joined (%s): the library transcribes the whole stream", e)
        return None
    out = rdir / "full.transcript.json"
    _save(out, {"segments": segs, "words": words, "language": _majority_lang(txs)})
    return out


# momenti accodati o in attesa di riprovo, per cartella della live: i blocchi che servono a loro non si cancellano
_held, _held_lock = {}, threading.Lock()


def _hold(src, a):
    with _held_lock:
        _held.setdefault(str(src), []).append(float(a))


def _release(src, a):
    with _held_lock:
        xs = _held.get(str(src), [])
        if float(a) in xs:
            xs.remove(float(a))


def _held_from(src):
    """Primo secondo della live ancora necessario a un momento in coda (inf se nessuno)."""
    with _held_lock:
        return min(_held.get(str(src), []), default=math.inf)


class Watcher(threading.Thread):
    """Segue una registrazione: analizza ogni blocco finito e accoda i momenti forti."""

    def __init__(self, rec, cfg, data, jobs):
        super().__init__(daemon=True)
        self.rec, self.cfg, self.data, self.jobs = rec, cfg, data, jobs
        self.scorer = detect.StreamScorer(cfg)
        self.chunks = []      # (path, start, end)
        self.pending = []     # picchi in attesa che arrivi il blocco successivo
        self.no_library = False
        self._disk_at = 0

    def _low_disk(self):
        """Sotto min_free_gb: ogni minuto al massimo (free_bytes non costa niente, ma non serve di piu')."""
        if time.time() - self._disk_at < 60:
            return False
        self._disk_at = time.time()
        try:
            return storage.free_bytes(self.data) < storage.min_free(self.cfg)
        except OSError:
            return False

    def _read_chunks(self):
        f = self.rec.dir / "chunks.csv"
        if not f.exists():
            return []
        rows = list(csv.reader(f.read_text(encoding="utf-8", errors="replace").splitlines()))
        return [(str(self.rec.dir / r[0]), float(r[1]), float(r[2])) for r in rows[len(self.chunks):] if len(r) >= 3]

    def to_library(self):
        """A live finita: unisce i blocchi in un file, lo mette in libreria (scade dopo 24 h se non usato) e fa pensare il regista."""
        while _held_from(self.rec.dir) < math.inf:   # prima finiscono le clip di questa live (anche quelle da riprovare)
            time.sleep(10)
        parts = [p for p, _, _ in self.chunks if os.path.exists(p)]
        if not parts:
            return
        recording_to_library(self.rec.dir, self.rec.name, self.cfg, self.data, parts)

    def run(self):
        while True:
            try:
                return self._loop()
            except Exception as e:      # un errore non deve fermare la registrazione: si riprova
                log.exception("%s: error in the stream analysis", self.rec.name)
                emit("recording", streamer=self.rec.name, state="error", error=str(e))
                time.sleep(15)

    def _loop(self):
        pre, post = float(self.cfg["pre_roll_seconds"]), float(self.cfg["post_roll_seconds"])
        t0 = getattr(self, "_t0", None)
        while True:
            alive = self.rec.alive()
            first = self.rec.dir / "chunk_0000.ts"
            if t0 is None and first.exists():
                st = first.stat()
                t0 = self._t0 = getattr(st, "st_birthtime", st.st_ctime)
            for c in self._read_chunks():
                self.chunks.append(c)
                if self.cfg.get("live_transcribe_chunks", self.cfg.get("live_to_library", True)):
                    queue_chunk_tx(c[0], c[1], self.cfg)
                chat = detect.load_chat(self.rec.chat_path)
                for p in self.scorer.score_chunk(c[0], c[1], t0 or time.time(), chat):
                    emit("candidate", streamer=self.rec.name, at=p["t"], score=p["score"], reasons=p["reasons"])
                    self.pending.append(p)
            last_end = self.chunks[-1][2] if self.chunks else 0
            ready = [p for p in self.pending if p["t"] + post <= last_end or not alive]
            for p in ready:
                self.pending.remove(p)
                chat = detect.load_chat(self.rec.chat_path)
                ctx = {"streamer": self.rec.name, "source": str(self.rec.dir), "peak_abs": p["t"], "reasons": p["reasons"],
                       "chat_abs": detect.chat_near(chat, t0 or 0, p["t"] - pre, p["t"] + post)}
                _hold(self.rec.dir, p["t"] - pre)
                self.jobs.put((list(self.chunks), p["t"] - pre, p["t"] + post, ctx))
            if not self.no_library and self.cfg.get("live_to_library", True) and self._low_disk():
                self.no_library = True
                try:
                    (self.rec.dir / ".no_library").write_text("disco quasi pieno: blocchi analizzati cancellati", encoding="utf-8")
                except OSError:
                    pass
                log.warning("%s: disk almost full, keeping only the last blocks (the stream does not enter the library)", self.rec.name)
                emit("disk", state="rolling", streamer=self.rec.name, free=storage.free_bytes(self.data))
            if (not self.cfg.get("live_to_library", True) or self.no_library) and self.cfg.get("delete_old_chunks", True) and len(self.chunks) > 3:
                keep_from = last_end - float(self.cfg["chunk_minutes"]) * 60 - pre - 30
                # niente attesa della coda vuota (con 6 live non si svuota mai): si tiene da dove serve il primo momento
                # in coda o in attesa, e dal primo picco non ancora accodato
                need_from = min([_held_from(self.rec.dir)] + [q["t"] - pre for q in self.pending])
                for path, s, e in self.chunks:
                    if e < keep_from and e < need_from - 5 and os.path.exists(path):
                        os.remove(path)
                        chunk_tx_path(path).unlink(missing_ok=True)
            if not alive:
                # ultimo giro: legge l'eventuale blocco finale e chiude
                if not self._read_chunks() and not self.pending:
                    emit("recording", streamer=self.rec.name, state="ended")
                    if self.cfg.get("live_to_library", True):
                        self.to_library()
                    return
            time.sleep(5)


_ingest_lock = threading.Lock()


def _chunk_starts(rdir):
    starts = {}
    f = Path(rdir) / "chunks.csv"
    if f.exists():
        for r in csv.reader(f.read_text(encoding="utf-8", errors="replace").splitlines()):
            if len(r) >= 3:
                try:
                    starts[Path(r[0]).name] = float(r[1])
                except ValueError:
                    pass
    return starts


def _recording_t0(rdir):
    """Orario (epoch) del secondo 0 della registrazione: nascita di chunk_0000.ts, altrimenti meta.json 'started'."""
    first = Path(rdir) / "chunk_0000.ts"
    if first.exists():
        st = first.stat()
        return getattr(st, "st_birthtime", st.st_ctime)
    try:
        return float(read_json(Path(rdir) / "meta.json")["started"])
    except Exception:
        return None


def live_chat_to_jsonl(rdir, parts, out=None):
    """chat.jsonl del monitor ({"t": epoch, "m": testo}) -> JSONL di funny ({"t", "user", "text", "emotes"}, t in secondi
    dall'inizio di full.mp4, cioe' dal primo blocco unito). Ritorna il percorso o None (niente chat / orario ignoto)."""
    rdir = Path(rdir)
    src = rdir / "chat.jsonl"
    if not src.exists() or not parts:
        return None
    t0 = _recording_t0(rdir)
    if t0 is None:
        return None
    off = t0 + _chunk_starts(rdir).get(Path(parts[0]).name, 0.0)    # blocchi iniziali gia' cancellati: si parte dal primo rimasto
    out = Path(out or rdir / "chat.lib.jsonl")
    n = 0
    try:
        with open(src, encoding="utf-8", errors="replace") as f, open(out, "w", encoding="utf-8") as w:
            for line in f:
                try:
                    m = json.loads(line)
                    t = float(m["t"]) - off
                except (ValueError, KeyError, TypeError):
                    continue
                if t < 0:
                    continue
                text = m.get("text", m.get("m", ""))
                w.write(json.dumps({"t": round(t, 3), "user": m.get("user", ""), "text": text,
                                    "emotes": m.get("emotes", [])}, ensure_ascii=False) + "\n")
                n += 1
    except OSError as e:
        log.warning("Stream chat not converted: %s", e)
        return None
    log.info("Stream chat: %d messages in the library", n)
    return str(out) if n else None


def recording_to_library(rdir, streamer, cfg, data, parts=None):
    """Unisce i blocchi di una registrazione in un file, lo mette in libreria (scade dopo 24 h se non usato) e fa pensare
    il regista. Se qualcosa va storto la cartella resta (con .recover_failed) invece di essere persa."""
    rdir = Path(rdir)
    if (rdir / ".no_library").exists():     # blocchi cancellati per spazio: i momenti sono gia' stati montati dal vivo
        safe_rmtree(rdir, Path(data) / "recordings")
        return False
    parts = parts or [str(p) for p in sorted(rdir.glob("chunk_*.ts")) if p.stat().st_size > 0]
    if not parts:
        return False
    try:
        # unire i blocchi raddoppia per un momento lo spazio della live
        disk_check(data, cfg, sum(storage.file_size(p) for p in parts), f"join the stream of {streamer}")
        (rdir / ".ingesting").write_text(str(time.time()), encoding="utf-8")
        lst = rdir / "all.txt"
        lst.write_text("".join(concat_line(p) for p in parts), encoding="utf-8")
        full = rdir / "full.mp4"
        editor.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                    "-movflags", "+faststart", str(full)])
        if cfg.get("live_transcribe_chunks", True) and merge_chunk_transcripts(rdir, parts, cfg):
            log.info("%s: stream transcript ready from the blocks (no second transcription)", streamer)
        chat = live_chat_to_jsonl(rdir, parts)
        with _ingest_lock:
            ingest_source(str(full), streamer, cfg, data, move=True, chat_path=chat)
            (rdir / ".ingested").write_text(str(time.time()), encoding="utf-8")
            emit_library(data, cfg)
            think_and_make(cfg, data)
            emit_library(data, cfg)
        safe_rmtree(rdir, Path(data) / "recordings")
        return True
    except storage.DiskFull as e:
        (rdir / ".ingesting").unlink(missing_ok=True)
        (rdir / "full.mp4").unlink(missing_ok=True)
        # la live non ci sta in libreria (unirla raddoppia lo spazio): i momenti forti sono gia' stati montati dal vivo,
        # quindi si cancella invece di restare ferma sul disco e bloccare le registrazioni nuove
        log.warning("%s: stream did not enter the library (%s): deleted to free space", streamer, e)
        emit("recording", streamer=streamer, state="dropped", dir=str(rdir), error=str(e))
        safe_rmtree(rdir, Path(data) / "recordings")
        return False
    except Exception as e:
        log.exception("%s: the recorded stream did not enter the library", streamer)
        emit("recording", streamer=streamer, state="error", dir=str(rdir), error=f"did not enter the library: {e}")
        try:
            (rdir / ".ingesting").unlink(missing_ok=True)
            (rdir / ".recover_failed").write_text(str(e), encoding="utf-8")
        except OSError:
            pass
        return False


def recover_recordings(cfg, data, only=None):
    """Registrazioni rimaste a meta' (monitor fermato o app chiusa durante una live): entrano in libreria adesso."""
    n = 0
    dirs = [Path(p) for p in only] if only is not None else sorted((Path(data) / "recordings").glob("*/*"))
    for rdir in dirs:
        if not rdir.is_dir() or (rdir / ".ingested").exists() or (rdir / ".recover_failed").exists():
            continue
        if not any(rdir.glob("chunk_*.ts")):
            continue
        name = rdir.parent.name
        try:
            name = read_json(rdir / "meta.json").get("streamer") or name
        except Exception:
            pass
        log.info("Recovering the interrupted stream of %s (%s)", name, rdir.name)
        emit("recording", streamer=name, state="recovering", dir=str(rdir))
        n += recording_to_library(rdir, name, cfg, data)
    return n


def run_monitor(cfg, data):
    import live
    jobs = queue.Queue()
    recs = {}

    def worker():
        while True:
            sources, a, b, ctx = jobs.get()
            src = ctx.get("source")
            keep = False
            # i blocchi gia' trascritti in sottofondo evitano di ritrascrivere il taglio
            try:
                process_moment(sources, a, b, ctx, cfg, data, tx_full=live_tx(sources, a, b))
            except storage.DiskFull as e:     # momento saltato, la registrazione va avanti
                log.warning("%s: moment skipped, %s", ctx.get("streamer"), e)
                emit("candidate_skipped", streamer=ctx.get("streamer"), reason=str(e))
            except ClaudeDown as e:           # si riprova tra 10 minuti (fino a 2 ore), il momento non si perde
                n = int(ctx.get("claude_tries", 0)) + 1
                if n <= 12:
                    log.warning("%s: Claude is not answering (%s), trying the moment again in 10 minutes", ctx.get("streamer"), e)
                    emit("candidate_retry", streamer=ctx.get("streamer"), tries=n, reason=str(e))
                    t = threading.Timer(600, jobs.put, args=((sources, a, b, {**ctx, "claude_tries": n}),))
                    t.daemon = True
                    t.start()
                    keep = True         # i blocchi del momento restano finche' non si riprova
                else:
                    emit("candidate_skipped", streamer=ctx.get("streamer"), reason=f"Claude is not answering: {e}")
            except Exception:
                log.exception("%s: moment not edited", ctx.get("streamer"))
            finally:
                if not keep and src:
                    _release(src, a)

    threading.Thread(target=worker, daemon=True).start()

    def shutdown(*_):
        for r in recs.values():
            r.stop()
        emit("monitor", state="stopped")
        os._exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    emit("monitor", state="running", streamers=[s["name"] for s in cfg["streamers"]])
    reset_stuck_ideas(data)
    if storage.free_bytes(data) > storage.min_free(cfg):
        n = storage.retry_disk_failures(data)
        if n:
            log.info("Trying again %d streams that did not enter the library because the disk was full", n)
    if cfg.get("live_to_library", True):
        # le live interrotte dall'ultima chiusura (prima di avviare nuove registrazioni, quindi tutte vecchie)
        old = [str(p) for p in (Path(data) / "recordings").glob("*/*")]
        if old:
            threading.Thread(target=recover_recordings, args=(cfg, data, old), daemon=True).start()

    disk_warned = 0
    while True:
        status = {}
        # spazio: sotto la soglia critica si fermano le registrazioni (i blocchi restano e si recuperano dopo),
        # sotto la soglia minima non se ne iniziano di nuove
        try:
            g = storage.guard(data, cfg)
        except Exception as e:
            log.warning("space check: %s", e)
            g = {"ok": True, "critical": False, "free": 0, "freed": 0}
        if g["freed"]:
            emit("disk", state="cleaned", freed=g["freed"], free=g["free"])
        if g["critical"]:
            for r in recs.values():
                if r.alive():
                    log.warning("%s: recording stopped, disk almost full (%.1f GB free)", r.name, g["free"] / storage.GB)
                    r.stop()
        if not g["ok"] and time.time() - disk_warned > 1800:
            disk_warned = time.time()
            emit("disk", state="critical" if g["critical"] else "low", free=g["free"], need=storage.min_free(cfg))
        max_rec = int(cfg.get("max_recordings", 0) or 0)
        for s in cfg["streamers"]:
            name = s["name"]
            r = recs.get(name)
            if r and r.alive():
                status[name] = {"live": True, "recording": True}
                continue
            if not g["ok"] or (max_rec and sum(1 for x in recs.values() if x.alive()) >= max_rec):
                status[name] = {"live": None, "recording": False, "paused": "disk" if not g["ok"] else "max"}
                continue
            is_on = live.is_live(s["url"])
            status[name] = {"live": is_on, "recording": False}
            if is_on:
                rec = live.Recording(s, cfg, data)
                rec.start()
                recs[name] = rec
                Watcher(rec, cfg, data, jobs).start()
                status[name]["recording"] = True
                emit("recording", streamer=name, state="started", dir=str(rec.dir))
        emit("status", streamers=status, queue=jobs.qsize(), checked=time.time())
        try:
            prune_library(data, cfg)
        except Exception as e:
            log.warning("library cleanup: %s", e)
        time.sleep(float(cfg.get("poll_minutes", 2)) * 60)

# ---------------------------------------------------------------- rerender e pubblicazione

def resolve_clip(clip, data):
    """--clip accetta la cartella della clip o il suo id (cercato in <data>/clips)."""
    p = Path(clip)
    if (p / "clip.json").exists():
        return p.resolve()
    root = (Path(data) / "clips").resolve()
    q = (root / clip).resolve()
    if q.is_relative_to(root) and (q / "clip.json").exists():
        return q
    raise RuntimeError(f"clip not found: {clip}")


# chiavi degli overrides che valgono per un solo video sorgente (raw.mp4): non si applicano ai video a piu' parti
EDIT_KEYS = ("segments", "captions", "cam_box", "game_box", "track")


def clean_segments(segs, duration=None, min_len=0.3):
    """Tagli scelti a mano [[a, b], ...] (secondi del raw, nell'ordine in cui si vedono) -> lista valida.
    Ogni tratto dura almeno min_len, sta dentro [0, duration] e non si sovrappone agli altri (map_time prende il primo
    tratto che contiene un istante: con tratti sovrapposti parole ed effetti finirebbero nel posto sbagliato)."""
    if not isinstance(segs, (list, tuple)) or not segs:
        raise ValueError("no cuts")
    out = []
    for x in segs:
        a, b = float(x[0]), float(x[1])
        if duration:
            a, b = max(0.0, min(a, duration)), max(0.0, min(b, duration))
        a = max(0.0, a)
        if b - a < min_len:
            raise ValueError(f"segment too short: {a:.2f}-{b:.2f}")
        out.append([round(a, 3), round(b, 3)])
    srt = sorted(out)
    for (a0, b0), (a1, b1) in zip(srt, srt[1:]):
        if a1 < b0 - 1e-3:
            raise ValueError(f"overlapping segments: {a0:.2f}-{b0:.2f} e {a1:.2f}-{b1:.2f}")
    return out


def merge_overrides(old, new):
    """Overrides salvati + quelli nuovi; una chiave a None torna al valore automatico (si toglie)."""
    ov = {**(old or {}), **(new or {})}
    return {k: v for k, v in ov.items() if v is not None}


def plan_with_overrides(plan, ov, duration=None):
    """Copia del piano con i tagli scelti a mano nell'editor (overrides["segments"]): il piano salvato resta com'e'."""
    plan = dict(plan)
    if (ov or {}).get("segments"):
        plan["segments"] = clean_segments(ov["segments"], duration)
    return plan


def edit_words(rec, raw):
    """Parole dei sottotitoli come le vede il render (clean_caption_words), con chi parla dalla cache .spk.json se e'
    valida (niente separazione delle voci qui: e' lenta). -> [{i, s, e, w, spk}] tutte con spk 0 se manca la cache."""
    words = editor.clean_caption_words([w for w in (rec.get("tx") or {}).get("words", []) if w.get("w")])
    spk = [0] * len(words)
    try:
        runs = editor.speech_runs(words)
        segs = [[round(words[a]["s"], 3), round(words[b - 1]["e"], 3)] for a, b in runs]
        c = read_json(Path(str(raw) + ".spk.json"))
        if c.get("v") == editor.SPK_VERSION and c.get("segs") == segs and len(c.get("labels", [])) == len(segs):
            spk = [1 if int(c["labels"][k]) > 0 else 0 for k, (a, b) in enumerate(runs) for _ in range(a, b)]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return [{"i": i, "s": round(float(w["s"]), 3), "e": round(float(w["e"]), 3), "w": w["w"], "spk": s}
            for i, (w, s) in enumerate(zip(words, spk))]


def run_editinfo(clip, data):
    """Dati per l'editor dell'app: video sorgente, tagli, parole dei sottotitoli con chi parla, riquadri."""
    d = resolve_clip(clip, data)
    rec = read_json(d / "clip.json")
    raw = d / "raw.mp4"
    ok = not rec.get("parts_spec") and not rec.get("kind") and raw.exists()
    out = {"id": rec["id"], "editable": ok, "raw_removed": bool(rec.get("raw_removed")) and not raw.exists(),
           "overrides": rec.get("overrides") or {}, "layout": rec.get("layout"),
           "facecam": rec.get("facecam"), "plan_segments": (rec.get("plan") or {}).get("segments") or []}
    if ok:
        info = editor.probe(raw)
        out.update({"raw": str(raw), "w": info["w"], "h": info["h"], "fps": info.get("fps"),
                    "raw_duration": info.get("duration"), "words": edit_words(rec, raw),
                    "voice": rec.get("voice") or []})
    emit("editinfo", **out)
    return out


def _swap_render(tmp_mp4, d):
    """Il video nuovo sostituisce final.mp4 (e la miniatura final.jpg) solo a render finito: un rimontaggio annullato
    o fallito lascia il video di prima intatto."""
    final = d / "final.mp4"
    for src, dst in ((Path(tmp_mp4), final), (Path(tmp_mp4).with_suffix(".jpg"), d / "final.jpg")):
        if not src.exists():
            continue
        try:
            os.replace(src, dst)
        except OSError:          # Windows: il video aperto nel player non si puo' sostituire, si riscrive sopra
            shutil.copyfile(src, dst)
            src.unlink(missing_ok=True)
    return final, d / "final.jpg"


def run_rerender(clip, cfg, data, title=None, segments=None, overrides=None):
    """Rimonta un video gia' fatto dai file salvati (taglio grezzo, piano, trascrizione), senza richiamare Claude.
    overrides (stile, layout, narrazione, volumi, effetti, tagli/sottotitoli/riquadri dell'editor...) passa a
    editor.render e resta salvato nella clip. Il render va su final.next.mp4 e prende il posto di final.mp4 solo alla
    fine: annullarlo a meta' non rovina il video."""
    d = resolve_clip(clip, data)
    rec = read_json(d / "clip.json")
    if isinstance(overrides, str):
        overrides = json.loads(overrides) if overrides.strip() else {}
    old = rec.get("overrides") or {}
    ov = merge_overrides(old, overrides)
    cid = rec["id"]
    tmp_mp4 = d / "final.next.mp4"
    for f in (tmp_mp4, tmp_mp4.with_suffix(".jpg")):         # avanzi di un rimontaggio interrotto
        f.unlink(missing_ok=True)
    emit("job", id=cid, streamer=rec.get("streamer"), stage="render", expected=rec.get("render_secs"))
    t0 = time.time()
    try:
        if rec.get("parts_spec"):
            ov = {k: v for k, v in ov.items() if k not in EDIT_KEYS}      # i ritocchi dell'editor valgono per un solo raw
            parts, _ = render_parts(d, rec["parts_spec"], cfg, overrides=ov, credit=rec.get("credit"), out=tmp_mp4)
            final, thumb = _swap_render(tmp_mp4, d)
            rec.update({"file": str(final), "thumb": str(thumb), "duration": sum(p["duration"] for p in parts),
                        "layout": parts[-1]["layout"], "scene": parts[-1].get("scene")})
        elif rec.get("raw_removed") and not (d / "raw.mp4").exists():
            raise RuntimeError("the source video of this clip was deleted to free space: it can no longer be re-edited (the finished video is still there)")
        elif rec.get("kind") or not (d / "raw.mp4").exists():
            raise RuntimeError("this video was made with an earlier version and cannot be re-edited: make a new one from the idea")
        else:
            raw = d / "raw.mp4"
            if title:
                rec["plan"]["title"] = title
            if segments:
                rec["plan"]["segments"] = [[float(a), float(b)] for a, b in json.loads(segments)]
            plan = plan_with_overrides(rec["plan"], ov, editor.probe(raw).get("duration"))
            rov = {**credit_overrides([rec["streamer"]], cfg, ov), "rng_seed": str(d / "final.mp4")}
            res = do_render(raw, plan, rec["tx"], cfg, tmp_mp4,
                            facecam="auto" if ov else rec.get("facecam"), lang=rec.get("language"),
                            overrides=rov, streamer=rec.get("streamer"))
            final, thumb = _swap_render(tmp_mp4, d)
            for k in ("timeline", "meme"):        # il render le mette solo quando servono: niente avanzi del video prima
                rec.pop(k, None)
            rec.update({**res, "file": str(final), "thumb": str(thumb)})
            if ov.get("cam_box") and ov.get("cam_box") != old.get("cam_box") and rec.get("streamer"):
                try:        # il video e' gia' stato sostituito: un errore qui non deve far fallire il rimontaggio
                    editor.forget_cam(rec["streamer"], raw, cfg)       # webcam sbagliata: la cache dello streamer si rifa'
                except Exception as e:
                    log.warning("webcam cache not deleted: %s", e)

        rec["overrides"] = ov
        rec["rerendered"] = time.time()
        rec["render_secs"] = round(time.time() - t0, 1)
        write_json(d / "clip.json", rec)
    except Exception as e:
        for f in (tmp_mp4, tmp_mp4.with_suffix(".jpg")):
            f.unlink(missing_ok=True)
        log.exception("Re-edit of %s failed", cid)
        emit("job", id=cid, stage="errore", error=str(e))
        raise
    emit("clip", **{k: v for k, v in rec.items() if k not in ("tx", "parts_spec")})
    emit("rerender_done", id=cid, file=rec["file"])
    return rec


def run_publish(clip_dir, cfg, caption=None):
    import publish
    rec = read_json(Path(clip_dir) / "clip.json")
    res = publish.post_video(cfg, rec["file"], caption or rec["plan"]["caption"])
    emit("published", id=rec["id"], result=res)


WHISPER_PREF = ("large-v3-turbo-q5_0", "large-v3-turbo", "medium", "small", "base")


def auto_whisper_cpp(cfg):
    """Usa whisper.cpp (Metal sul Mac, molto piu' veloce) solo se e' gia' installato e c'e' un modello ggml in engine/models."""
    if cfg.get("whisper_cpp_model") or cfg.get("whisper_cpp", "auto") == "off":
        return
    if not any(shutil.which(b) or os.path.exists(editor.find_bin(b)) for b in ("whisper-cli", "whisper-cpp")):
        return
    models = sorted((Path(__file__).parent / "models").glob("ggml-*.bin"))
    models = [m for m in models if m.stat().st_size > 10_000_000]
    if not models:
        log.info("whisper.cpp is installed but the model is missing in engine/models: transcribing with openai-whisper (slower). "
                 "In the app: 'Download the fast transcription model' (ggml-large-v3-turbo-q5_0, ~550 MB)")
        return
    rank = lambda m: next((i for i, k in enumerate(WHISPER_PREF) if k in m.name), len(WHISPER_PREF))  # noqa: E731
    cfg["whisper_cpp_model"] = str(min(models, key=rank))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("--config", help="required, except for meme-list / meme-remove")
    ap.add_argument("--data", default=str(Path(__file__).parent.parent / "data"))
    ap.add_argument("--src")
    ap.add_argument("--streamer", default="streamer")
    ap.add_argument("--clip")
    ap.add_argument("--title")
    ap.add_argument("--segments")
    ap.add_argument("--caption")
    ap.add_argument("--clips", help="JSON list of clip folders (for compile)")
    ap.add_argument("--sources", help="JSON list [{\"src\": ..., \"streamer\": ...}] (for ingest)")
    ap.add_argument("--idea")
    ap.add_argument("--no-auto", action="store_true")
    ap.add_argument("--auto", action="store_true", help="make: automatic creation (below 7 the video is rejected)")
    ap.add_argument("--overrides", help="JSON for rerender: style, layout, narration, mix, voice_gain_db, sfx_gain_db, ...")
    ap.add_argument("--what", help="clean: junk | raw | library | failed | pending | rejected")
    ap.add_argument("--ids", help="clean rejected: JSON list of clip ids")
    ap.add_argument("--to", help="move-data: new data folder")
    ap.add_argument("--file", help="meme-add: video files to import (max 10 s)")
    ap.add_argument("--id", help="meme-remove: id of the meme")
    a = ap.parse_args()
    try:
        if not a.config and a.cmd not in ("meme-list", "meme-remove"):
            raise RuntimeError("--config is missing")
        cfg = read_json(a.config) if a.config else {}
        Path(a.data).mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("CLAUDE_USAGE_LOG", str(Path(a.data).resolve() / "claude_usage.jsonl"))
        # webcam/voce per streamer anche per i file in libreria (non stanno sotto clips/)
        cfg.setdefault("cam_cache_dir", str(Path(a.data).resolve() / "cache"))
        auto_whisper_cpp(cfg)
        if a.cmd in ("library", "ideas", "make"):
            reset_stuck_ideas(a.data)
    except Exception as e:
        emit("error", msg=f"engine start: {e}")
        sys.exit(1)
    try:
        if a.cmd == "monitor":
            run_monitor(cfg, a.data)
        elif a.cmd == "vod":
            run_ingest([{"src": a.src, "streamer": a.streamer}], cfg, a.data, auto=not a.no_auto)
        elif a.cmd == "ingest":
            run_ingest(json.loads(a.sources), cfg, a.data, auto=not a.no_auto)
        elif a.cmd == "ideas":
            prune_library(a.data, cfg)
            run_ideas(cfg, a.data, force=True)       # il pulsante "idee" gira sempre
        elif a.cmd == "make":
            run_make(a.idea, cfg, a.data, auto=a.auto)
        elif a.cmd == "library":
            prune_library(a.data, cfg)
            emit_library(a.data, cfg)
        elif a.cmd == "rerender":
            if not a.clip:
                raise RuntimeError("rerender: --clip is missing")
            run_rerender(a.clip, cfg, a.data, a.title, a.segments, a.overrides)
        elif a.cmd == "editinfo":
            if not a.clip:
                raise RuntimeError("editinfo: --clip is missing")
            run_editinfo(a.clip, a.data)
        elif a.cmd == "storage":
            emit("storage", **storage.report(a.data, cfg))
        elif a.cmd == "clean":
            r = storage.clean(a.data, cfg, a.what, json.loads(a.ids) if a.ids else None)
            if a.what in ("library", "rejected"):
                emit_library(a.data, cfg)
            emit("storage", **storage.report(a.data, cfg))
            emit("cleaned", what=a.what, **r)          # ultimo: e' quello che legge l'app (byte liberati)
        elif a.cmd == "move-data":
            if not a.to:
                raise RuntimeError("move-data: --to is missing")
            path = storage.move_data(a.data, a.to, emit=lambda **k: emit("move", **k))
            emit("moved", path=path)
        elif a.cmd == "recover":
            emit("recovered", count=recover_recordings(cfg, a.data))
        elif a.cmd == "compile":
            run_compile(json.loads(a.clips), cfg, a.data)
        elif a.cmd == "publish":
            run_publish(a.clip, cfg, a.caption)
        elif a.cmd == "voices":
            import tts
            emit("voices", voices=tts.list_voices(cfg))
        elif a.cmd == "accounts":
            import publish
            emit("accounts", accounts=publish.list_accounts(cfg))
        elif a.cmd == "meme-add":
            if not a.file:
                raise RuntimeError("meme-add: --file is missing")
            try:
                m = memelib.add_meme(a.file, a.data, cfg, transcribe=lambda pth: transcribe(pth, cfg))
            except ValueError as e:         # file non adatto: messaggio chiaro per l'app
                raise RuntimeError(f"meme not imported: {e}")
            emit("meme_added", meme=m)
            emit("memes", memes=memelib.list_memes(a.data))
        elif a.cmd == "meme-list":
            emit("memes", memes=memelib.list_memes(a.data))
        elif a.cmd == "meme-remove":
            if not a.id:
                raise RuntimeError("meme-remove: --id is missing")
            emit("meme_removed", id=a.id, ok=memelib.remove_meme(a.data, a.id))
            emit("memes", memes=memelib.list_memes(a.data))
        elif a.cmd == "check":
            import live
            emit("check", live={s["name"]: live.is_live(s["url"]) for s in cfg["streamers"]})
        else:
            raise SystemExit(f"unknown command: {a.cmd}")
    except Exception as e:
        log.exception("errore")
        emit("error", msg=str(e) or type(e).__name__, cmd=a.cmd, id=a.clip or a.idea)
        sys.exit(1)


if __name__ == "__main__":
    main()
