"""Catalogo effetti sonori (engine/sfx/catalog.json, generato da scripts/build_sfx.py)."""
import json
import random
from pathlib import Path

DIR = Path(__file__).parent / "sfx"
KINDS = ["meme", "fail", "win", "impact", "whoosh", "pop", "fart", "censor", "camera", "riser", "glitch"]
_cat = None

# durata massima con cui un effetto entra nel montaggio (s): corti, non devono coprire il parlato
MAX_DUR = {"impact": 2.0, "riser": 2.0, "whoosh": 0.8, "pop": 0.5, "camera": 0.7, "censor": 1.2, "fart": 1.2,
           "meme": 1.2, "fail": 1.2, "win": 1.0, "glitch": 1.0}
# livello di ogni categoria rispetto al parlato (dB sul picco a breve termine): un pop si sente appena,
# un impatto sul colpo si sente bene ma resta sotto la voce dello streamer
# (alzati di ~4 dB: il livello di riferimento e' quello locale del parlato attorno all'effetto, vedi editor.mix_audio)
CAT_REL_DB = {"impact": 0.0, "meme": -1.0, "fail": -2.0, "censor": 1.0, "fart": -2.0, "win": -4.0, "riser": -5.0,
              "glitch": -5.0, "camera": -6.0, "whoosh": -7.0, "pop": -9.0}


def catalog():
    global _cat
    if _cat is None:
        f = DIR / "catalog.json"
        _cat = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    return _cat


MOODS = ("tense", "funny", "epic", "chill", "sad")
# mood del catalogo (scripts/build_sfx.py) -> mood della musica, per le tracce senza etichette in music_moods.json
_LEGACY_MOODS = {"hype": ["epic", "funny"], "tense": ["tense"], "chill": ["chill"]}
_tags = None


def moods_of(x):
    """Mood di un elemento del catalogo: etichette di sfx/music_moods.json (id -> lista), se no il suo 'mood'."""
    global _tags
    if _tags is None:
        try:
            _tags = json.loads((DIR / "music_moods.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _tags = {}
    got = _tags.get(x.get("id"))
    if isinstance(got, list):
        return got
    m = x.get("mood")
    return _LEGACY_MOODS.get(m, [m] if m else [])


def pick_item(kind, rng, used=None, allow_unsafe=False, mood=None):
    """Un suono a caso della categoria (dict del catalogo + 'path'), evitando quelli gia' usati nello stesso video.
    Salta i suoni segnati safe=False (marchi, TV, rip da YouTube) se non e' permesso esplicitamente."""
    opts = [x for x in catalog() if x["cat"] == kind and (allow_unsafe or x.get("safe", True))]
    if mood:
        opts = [x for x in opts if mood in moods_of(x)] or opts
    fresh = [x for x in opts if not used or x["id"] not in used]
    x = rng.choice(fresh or opts) if opts else None
    if x and used is not None:
        used.add(x["id"])
    # onset: secondi di silenzio/coda davanti al colpo (catalog.json, scripts/build_sfx.py); 0 se il catalogo e' vecchio
    return {**x, "onset": float(x.get("onset") or 0.0), "path": str(DIR / x["file"])} if x else None


def onset(item_or_id):
    """Onset (s) di un effetto del catalogo, dato il dict di pick_item o il suo id."""
    if isinstance(item_or_id, dict):
        return float(item_or_id.get("onset") or 0.0)
    x = next((x for x in catalog() if x["id"] == item_or_id), None)
    return float(x.get("onset") or 0.0) if x else 0.0


def pick(kind, rng, used=None, allow_unsafe=False):
    """Compatibilita': (file, durata, id)."""
    x = pick_item(kind, rng, used, allow_unsafe)
    return (x["path"], x["dur"], x["id"]) if x else None


def rng_for(seed):
    return random.Random(str(seed))
