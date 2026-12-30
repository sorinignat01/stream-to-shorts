"""Spazio su disco: quanto occupa ogni cosa, pulizia sicura e spostamento della cartella dei dati (anche su un SSD).

Categorie (chiave -> cosa si cancella):
  junk       pezzi di registrazione vuoti o minuscoli, file full.mp4 lasciati a meta' da un recupero fallito,
             registrazioni gia' entrate in libreria, file temporanei dei render (final.next.mp4, *.tmp).
             Sempre sicuro: si fa anche da solo quando lo spazio scende sotto la soglia.
  raw        raw.mp4 delle clip piu' vecchie di `raw_keep_days` (servono solo per modificarle nell'editor):
             il video finito resta, la clip non si puo' piu' modificare.
  library    fonti in libreria non usate nelle ultime `library_keep_hours` ore (si cancellerebbero comunque
             dopo library_ttl_hours).
  failed     live registrate il cui recupero e' fallito piu' volte (non entreranno mai in libreria da sole).
  pending    live interrotte che aspettano di entrare in libreria (al prossimo avvio del live automatico).
  rejected   video scartati (cartella intera). Gli id arrivano dall'app, che poi toglie le righe dal database.
Le registrazioni in corso (file scritti negli ultimi ACTIVE_SECS secondi) non si toccano mai.
"""
import json
import os
import shutil
import time
from pathlib import Path

GB = 1024 ** 3
ACTIVE_SECS = 10 * 60          # una cartella di registrazione scritta da meno di 10 minuti e' in corso
FRAGMENT_BYTES = 30 * 1024 ** 2  # registrazione con meno di 30 MB di video: e' un pezzo inutile
RETRY_MAX = 3                  # tentativi di recupero dopo un errore di spazio
# errori del recupero dovuti al disco pieno: si riprova quando lo spazio torna
DISK_ERRORS = ("No space left", "Errno 28", "ENOSPC", "Error submitting a packet", "Disk quota")


MOVING = ".stream-to-shorts-moving"   # segno dentro la cartella nuova finche' la copia non e' finita


class DiskFull(RuntimeError):
    pass


def existing_parent(p):
    p = Path(p).expanduser()
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def free_bytes(path):
    try:
        return shutil.disk_usage(existing_parent(path)).free
    except OSError:
        return 0


def disk_total(path):
    try:
        return shutil.disk_usage(existing_parent(path)).total
    except OSError:
        return 0


def file_size(p):
    try:
        return Path(p).stat().st_size
    except OSError:
        return 0


def dir_size(p):
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def last_write(p):
    """Ultima modifica di una cartella o dei file che contiene (un livello)."""
    p = Path(p)
    try:
        times = [f.stat().st_mtime for f in p.iterdir()]
        return max(times + [p.stat().st_mtime])
    except OSError:
        return 0


def _inside(p, root):
    try:
        p, r = Path(p).resolve(), Path(root).resolve()
    except OSError:
        return False
    return p != r and p.is_relative_to(r)


def _rm(p, root):
    """Cancella un file o una cartella solo se sta dentro `root`. -> byte liberati."""
    p = Path(p)
    if not p.exists() or not _inside(p, root):
        return 0
    n = dir_size(p) if p.is_dir() else file_size(p)
    try:
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    except OSError:
        return 0
    return n


def min_free(cfg):
    return float(cfg.get("min_free_gb", 20)) * GB


def critical_free(cfg):
    return float(cfg.get("critical_free_gb", 5)) * GB


# ---------------------------------------------------------------- registrazioni del live automatico

def recording_state(rdir, now=None):
    now = now or time.time()
    chunks = list(rdir.glob("chunk_*.ts"))
    video = sum(file_size(c) for c in chunks)
    st = {"dir": str(rdir), "streamer": rdir.parent.name, "name": rdir.name, "chunks": len(chunks),
          "video": video, "size": dir_size(rdir), "age": now - last_write(rdir)}
    failed = rdir / ".recover_failed"
    ing = rdir / ".ingesting"      # la live sta entrando in libreria (unione, ascolto, regista): non si tocca
    if (rdir / ".ingested").exists():
        st["state"] = "ingested"
    elif st["age"] < ACTIVE_SECS or (ing.exists() and now - ing.stat().st_mtime < 12 * 3600):
        st["state"] = "active"
    elif video < FRAGMENT_BYTES:
        st["state"] = "fragment"
    elif failed.exists():
        st["state"] = "failed"
        try:
            st["error"] = failed.read_text(encoding="utf-8", errors="replace")[:300]
        except OSError:
            st["error"] = ""
    else:
        st["state"] = "pending"
    full = rdir / "full.mp4"
    # full.mp4 di una live in attesa puo' essere un'unione finita che aspetta il suo turno: e' da buttare solo se il
    # recupero e' fallito (si rifa' da capo dai blocchi)
    st["partial"] = file_size(full) if st["state"] == "failed" and full.exists() else 0
    return st


def recordings(data):
    root = Path(data) / "recordings"
    now = time.time()
    return [recording_state(d, now) for d in sorted(root.glob("*/*")) if d.is_dir()]


def retry_disk_failures(data):
    """Recuperi falliti per il disco pieno: tolgono il segno di errore (fino a RETRY_MAX volte) cosi' la live
    si riprova al prossimo avvio del live automatico, adesso che lo spazio c'e'. -> quante."""
    n = 0
    for r in recordings(data):
        if r["state"] != "failed" or not any(k in r.get("error", "") for k in DISK_ERRORS):
            continue
        d = Path(r["dir"])
        tries_f = d / ".recover_tries"
        try:
            tries = int(tries_f.read_text() or 0) if tries_f.exists() else 0
        except (OSError, ValueError):
            tries = 0
        if tries >= RETRY_MAX:
            continue
        try:
            tries_f.write_text(str(tries + 1))
            (d / ".recover_failed").unlink(missing_ok=True)
            (d / "full.mp4").unlink(missing_ok=True)
            n += 1
        except OSError:
            pass
    return n


# ---------------------------------------------------------------- clip e libreria

def clips(data, now=None):
    now = now or time.time()
    out = []
    root = Path(data) / "clips"
    for d in sorted(root.glob("*")):
        if not d.is_dir():
            continue
        raw = d / "raw.mp4"
        temp = [f for f in d.iterdir() if f.is_file() and (f.name.startswith("final.next") or f.suffix == ".tmp")
                and now - f.stat().st_mtime > 3600]
        try:
            created = (d / "clip.json").stat().st_mtime if (d / "clip.json").exists() else d.stat().st_mtime
        except OSError:
            created = now
        out.append({"id": d.name, "dir": str(d), "size": dir_size(d), "raw": file_size(raw),
                    "final": file_size(d / "final.mp4"), "temp": [str(f) for f in temp],
                    "temp_size": sum(file_size(f) for f in temp), "age": now - created})
    return out


def sources(data, now=None):
    now = now or time.time()
    out = []
    root = Path(data) / "library" / "sources"
    for d in sorted(root.glob("*")):
        f = d / "source.json"
        if not f.exists():
            continue
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        last = max(float(s.get("added") or 0), float(s.get("last_used") or 0))
        busy = s.get("status") not in ("pronta", "errore", None)
        out.append({"sid": d.name, "streamer": s.get("streamer"), "size": dir_size(d), "idle": now - last,
                    "busy": busy, "downloaded": s.get("downloaded", True)})
    return out


def busy_sources(data):
    """Fonti usate da idee in lavorazione: non si cancellano."""
    try:
        ideas = json.loads((Path(data) / "library" / "ideas.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    out = set()
    for i in ideas:
        if i.get("status") in ("making", "proposed"):
            for it in i.get("items") or []:
                m = str((it or {}).get("moment") or "")
                if ":" in m:
                    out.add(m.rsplit(":", 1)[0])
    return out


# ---------------------------------------------------------------- resoconto

def report(data, cfg):
    data = Path(data)
    now = time.time()
    recs, cls, srcs = recordings(data), clips(data, now), sources(data, now)
    raw_days = float(cfg.get("raw_keep_days", 3))
    keep_h = float(cfg.get("library_keep_hours", 6))
    busy = busy_sources(data)

    def total(xs, key="size"):
        return sum(x[key] for x in xs)

    junk_recs = [r for r in recs if r["state"] in ("fragment", "ingested")]
    cats = {
        "junk": {"bytes": total(junk_recs) + sum(r["partial"] for r in recs) + sum(c["temp_size"] for c in cls),
                 "count": len(junk_recs) + sum(1 for r in recs if r["partial"]) + sum(len(c["temp"]) for c in cls)},
        "raw": {"bytes": sum(c["raw"] for c in cls if c["age"] > raw_days * 86400),
                "count": sum(1 for c in cls if c["raw"] and c["age"] > raw_days * 86400), "days": raw_days},
        "library": {"bytes": total([s for s in srcs if s["idle"] > keep_h * 3600 and not s["busy"]
                                    and s["sid"] not in busy and s["downloaded"]]),
                    "count": sum(1 for s in srcs if s["idle"] > keep_h * 3600 and not s["busy"]
                                 and s["sid"] not in busy and s["downloaded"]), "hours": keep_h},
        "failed": {"bytes": total([r for r in recs if r["state"] == "failed"]),
                   "count": sum(1 for r in recs if r["state"] == "failed")},
        "pending": {"bytes": total([r for r in recs if r["state"] == "pending"]),
                    "count": sum(1 for r in recs if r["state"] == "pending")},
    }
    groups = {
        "recordings": total(recs), "recording_now": total([r for r in recs if r["state"] == "active"]),
        "library": total(srcs), "clips": total(cls), "clips_raw": sum(c["raw"] for c in cls),
        "clips_final": sum(c["final"] for c in cls),
        "other": sum(dir_size(data / n) for n in ("cache", "incoming", "logs") if (data / n).exists()),
    }
    free = free_bytes(data)
    return {"data": str(data), "free": free, "total": disk_total(data), "min_free": min_free(cfg),
            "critical_free": critical_free(cfg), "low": free < min_free(cfg), "critical": free < critical_free(cfg),
            "groups": groups, "cats": cats,
            "recordings": [{k: r[k] for k in ("streamer", "name", "state", "size", "chunks", "age")} for r in recs],
            "sources": srcs, "checked": now}


# ---------------------------------------------------------------- pulizia

def clean(data, cfg, what, ids=None, log=None):
    """Cancella una categoria (vedi in cima). -> {"freed": byte, "count": n}"""
    data = Path(data)
    now = time.time()
    freed = count = 0
    say = log or (lambda *_: None)
    rroot, croot, lroot = data / "recordings", data / "clips", data / "library" / "sources"
    if what == "junk":
        for r in recordings(data):
            if r["state"] in ("fragment", "ingested"):
                freed += _rm(r["dir"], rroot); count += 1
            elif r["partial"]:
                freed += _rm(Path(r["dir"]) / "full.mp4", rroot); count += 1
        for c in clips(data, now):
            for f in c["temp"]:
                freed += _rm(f, croot); count += 1
        inc = data / "incoming"
        if inc.exists():       # download a meta' rimasti da una ricerca interrotta (piu' vecchi di 6 ore)
            for f in inc.iterdir():
                if now - last_write(f) > 6 * 3600:
                    freed += _rm(f, inc); count += 1
    elif what == "raw":
        days = float(cfg.get("raw_keep_days", 3))
        for c in clips(data, now):
            if c["raw"] and c["age"] > days * 86400:
                freed += _drop_raw(Path(c["dir"]), croot); count += 1
    elif what == "library":
        keep = float(cfg.get("library_keep_hours", 6)) * 3600
        busy = busy_sources(data)
        for s in sources(data, now):
            if s["idle"] > keep and not s["busy"] and s["sid"] not in busy and s["downloaded"]:
                freed += _rm(lroot / s["sid"], lroot); count += 1
    elif what in ("failed", "pending"):
        for r in recordings(data):
            if r["state"] == what:
                freed += _rm(r["dir"], rroot); count += 1
    elif what == "rejected":
        for cid in ids or []:
            d = croot / str(cid)
            if "/" in str(cid) or "\\" in str(cid) or ".." in str(cid):
                continue
            freed += _rm(d, croot); count += 1
    else:
        raise ValueError(f"unknown category: {what}")
    say(what, freed, count)
    return {"freed": freed, "count": count}


def _drop_raw(d, root):
    """Toglie il video sorgente di una clip (serve solo all'editor) e lo segna in clip.json."""
    n = _rm(d / "raw.mp4", root)
    for f in d.glob("raw.mp4.*"):          # cache di webcam/voci legate al raw
        n += _rm(f, root)
    try:
        f = d / "clip.json"
        rec = json.loads(f.read_text(encoding="utf-8"))
        rec["raw_removed"] = time.time()
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, f)
    except (OSError, ValueError):
        pass
    return n


def guard(data, cfg, need=0, log=None, floor="min"):
    """Controllo prima di un lavoro che scrive tanto.
    floor="min": registrazioni nuove e download (riempiono il disco per ore) -> serve min_free_gb + need.
    floor="critical": montaggi e unione delle live gia' registrate (liberano o usano poco) -> critical_free_gb + need.
    Sotto la soglia libera spazio da solo (make_room) invece di fermarsi.
    -> {"free", "ok", "critical", "freed", "want"}: ok=False vuol dire non iniziare il lavoro."""
    want = (critical_free(cfg) if floor == "critical" else min_free(cfg)) + float(need or 0)
    free = free_bytes(data)
    freed = 0
    if free < want and cfg.get("auto_clean", True):
        freed = make_room(data, cfg, want, log=log)
        free = free_bytes(data)
    return {"free": free, "ok": free >= want, "critical": free < critical_free(cfg), "freed": freed, "want": want}


def make_room(data, cfg, want, log=None):
    """Libera spazio finche' i byte liberi arrivano a `want`, dal piu' inutile al meno: il programma non si ferma.
    1) file inutili (pezzi gia' uniti, download a meta', file temporanei)
    2) live in libreria non usate da library_keep_hours e video sorgente delle clip piu' vecchi di raw_keep_days
    3) le altre live in libreria non usate da almeno un'ora, dalla meno usata di recente (mai quelle in lavorazione
       o usate da un'idea proposta)
    4) i video sorgente delle clip finite da almeno un giorno, dal piu' vecchio (il video finito resta: si perde solo
       la possibilita' di rimontarla)
    5) live registrate e ferme da almeno mezz'ora (non entrate in libreria), dalla piu' vecchia
    Non tocca mai: video finiti, registrazioni in corso o in unione, live usate da idee proposte. -> byte liberati"""
    data = Path(data)
    say = log or (lambda *_: None)
    freed = 0

    def short():
        return free_bytes(data) < want

    for what in ("junk", "library", "raw"):
        if not short():
            return freed
        freed += clean(data, cfg, what, log=log)["freed"]
    now = time.time()
    lroot, croot = data / "library" / "sources", data / "clips"
    busy = busy_sources(data)
    n = got = 0
    for s in sorted(sources(data, now), key=lambda s: -s["idle"]):
        if not short():
            break
        if s["idle"] > 3600 and not s["busy"] and s["sid"] not in busy and s["downloaded"]:
            got += _rm(lroot / s["sid"], lroot); n += 1
    if n:
        say("library-old", got, n)
        freed += got
    n = got = 0
    for c in sorted(clips(data, now), key=lambda c: -c["age"]):
        if not short():
            break
        if c["raw"] and c["age"] > 86400:
            got += _drop_raw(Path(c["dir"]), croot); n += 1
    if n:
        say("raw-old", got, n)
        freed += got
    # 5) ultima risorsa: live registrate ferme sul disco (finite, non in unione), dalla piu' vecchia. I momenti forti
    # si montano mentre la live va: senza questo passo un disco pieno di live ferme bloccherebbe le registrazioni nuove
    n = got = 0
    rroot = data / "recordings"
    for r in sorted(recordings(data), key=lambda r: -r["age"]):
        if not short():
            break
        if r["state"] in ("pending", "failed", "fragment") and r["age"] > 1800:
            got += _rm(Path(r["dir"]), rroot); n += 1
    if n:
        say("recordings-old", got, n)
        freed += got
    return freed


# ---------------------------------------------------------------- spostamento della cartella dei dati

def _rewrite_paths(obj, old, new):
    if isinstance(obj, str):
        if obj == old or obj.startswith(old + os.sep):
            return new + obj[len(old):]
        return obj
    if isinstance(obj, list):
        return [_rewrite_paths(x, old, new) for x in obj]
    if isinstance(obj, dict):
        return {k: _rewrite_paths(v, old, new) for k, v in obj.items()}
    return obj


def rewrite_json_paths(root, old, new):
    """I .json dei dati (source.json, clip.json, ideas.json, ...) contengono percorsi assoluti: li aggiorna."""
    n = 0
    for f in Path(root).rglob("*.json"):
        try:
            txt = f.read_text(encoding="utf-8")
            if old not in txt:
                continue
            obj = json.loads(txt)
            f.write_text(json.dumps(_rewrite_paths(obj, old, new), ensure_ascii=False, indent=1), encoding="utf-8")
            n += 1
        except (OSError, ValueError):
            pass
    return n


def _copy_file(a, b):
    shutil.copyfile(a, b)
    try:
        shutil.copystat(a, b)       # su exFAT/NTFS i permessi possono non passare: non e' un problema
    except OSError:
        pass


def move_data(src, dst, emit=None, force_copy=False):
    """Sposta tutta la cartella dei dati in `dst` (creata se manca; deve essere vuota).
    Stesso disco: rinomina. Disco diverso: copia con avanzamento, controlla le dimensioni, poi cancella l'originale.
    -> percorso nuovo."""
    emit = emit or (lambda **_: None)
    given = str(Path(src).expanduser().absolute())
    src, dst = Path(src).resolve(), Path(os.path.abspath(Path(dst).expanduser()))
    if not src.exists():
        raise RuntimeError(f"the data folder does not exist: {src}")
    par = existing_parent(dst)
    dst = par.resolve() / dst.relative_to(par)      # come src: percorso reale (es. /var -> /private/var)
    if dst == src or dst.is_relative_to(src) or src.is_relative_to(dst):
        raise RuntimeError("the new folder cannot be inside the old one (or the other way round)")
    if (dst / MOVING).exists():
        raise RuntimeError(f"in {dst} there is a move left halfway: delete that folder and try again")
    if dst.exists() and any(p.name != ".DS_Store" for p in dst.iterdir()):
        raise RuntimeError(f"the folder {dst} is not empty: choose an empty one")
    parent = existing_parent(dst)
    if not os.access(parent, os.W_OK):
        raise RuntimeError(f"cannot write to {parent}")
    files = []
    for root, dirs, names in os.walk(src):
        for nm in names:
            p = Path(root) / nm
            files.append((p, file_size(p)))
    total = sum(s for _, s in files)
    emit(stage="prepare", total=total, files=len(files))
    same_disk = not force_copy and os.stat(src).st_dev == os.stat(parent).st_dev
    if same_disk:
        if dst.exists():                         # vuota (al massimo un .DS_Store): rename vuole che non ci sia
            (dst / ".DS_Store").unlink(missing_ok=True)
            dst.rmdir()
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)
    else:
        if free_bytes(parent) < total + GB:
            raise RuntimeError(f"not enough space on the new disk: needed {(total + GB) / GB:.1f} GB, "
                               f"free {free_bytes(parent) / GB:.1f} GB")
        dst.mkdir(parents=True, exist_ok=True)
        (dst / MOVING).write_text(str(src), encoding="utf-8")   # se l'app si chiude a meta' la cartella si riconosce
        done, last = 0, -1
        try:
            for p, size in files:
                q = dst / p.relative_to(src)
                q.parent.mkdir(parents=True, exist_ok=True)
                _copy_file(p, q)
                if file_size(q) != size:
                    raise RuntimeError(f"copy failed: {p.name}")
                done += size
                pct = int(done * 100 / total) if total else 100
                if pct != last:
                    last = pct
                    emit(stage="copy", progress=pct, done=done, total=total)
        except Exception:
            shutil.rmtree(dst, ignore_errors=True)    # la copia a meta' si toglie, l'originale resta com'era
            raise
        for root, dirs, _ in os.walk(src):           # cartelle vuote (es. recordings/<streamer>)
            for d in dirs:
                (dst / Path(root).relative_to(src) / d).mkdir(parents=True, exist_ok=True)
    (dst / MOVING).unlink(missing_ok=True)
    n = rewrite_json_paths(dst, str(src), str(dst))
    if given != str(src):
        n += rewrite_json_paths(dst, given, str(dst))
    emit(stage="paths", rewritten=n)
    if not same_disk:
        emit(stage="cleanup")
        shutil.rmtree(src, ignore_errors=True)
    emit(stage="done", path=str(dst))
    return str(dst)
