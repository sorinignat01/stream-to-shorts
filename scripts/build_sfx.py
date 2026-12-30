"""Builds engine/sfx/ (sounds by type, shortened and compressed) and catalog.json from a folder of sound effects.
Usage: python scripts/build_sfx.py "/path/to/sound effects" [another folder ...]
       python scripts/build_sfx.py --annotate      (measures the files already in engine/sfx again, updates only the catalog)
No sounds come with the project: use sounds you are allowed to use. RULES below matches file names to types and was
written for the author's own collection, so adapt it to your file names.

Each catalog entry has:
  loud   short-term loudness peak (highest RMS over 400 ms, dBFS): the edit sets the gain of each effect from it
  peak   sample peak (dBFS)
  onset  seconds to the first sample within -20 dB of the peak: the edit starts the effect there
  lufs   integrated loudness (music only)
  mood   music only: chill / hype / tense
  source, license, safe   safe=False for sounds taken from brands, TV, games or songs: the edit skips them
         (Content ID risk) unless the configuration has allow_unlicensed_sfx."""
import json, re, subprocess, sys
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent.parent / "engine" / "sfx"

# categoria, regex sul nome, durata massima (s)
RULES = [
    ("music", r"mixkit-(21|purple-js|trap|zay-zay|driving-ambition|we-own-the-night|eyes-in-the-puddle)|Podcast Background", 90),
    ("fart", r"fart", 1.5),
    ("fail", r"sad-violin|spongebob-fail|dun-dun-dun", 2.5),
    ("impact", r"vine-boom|metal-pipe|capcut-explosion|punch-gaming|bone-crack|Brassy Drop|geomorphism", 2),
    ("meme", r"bruh|emotional-damage|oh-no-no|huh-cat|fahh|faaah|anime-wow|rizz|among-us|dexter|shocked|anime-ahh|cat-laugh|"
             r"formula-1|airhorn|aplausos|screaming-and-clapping|undertaker|BOXING BELL", 2),
    ("meme", r"Goofy|Bloop|Splat|toy-whistle|party horn|awww|crowd shocked|kids yeyy|hmmm|bone-breaking|dog-barking|bottle cork|"
             r"person-blows|Angel|Applause|Minecraft Hurt|Discord_(Join|Leave)", 2),
    ("fail", r"Wrong Answer|Windows XP Error|Access Denied|Reboot Failure|Disconnected|Struck Down|Erased Data", 2),
    ("censor", r"Censor|censorship", 1.5),
    ("win", r"\bDing\b|correct sfx|quick-win|good-idea|New Idea|Mario Coin|Cash Register|cash ting|cash-register|Racks|Access Granted", 1.5),
    ("whoosh", r"whoosh|swoosh|Swish|Swoosh|Lens flare|Short Transition|arrow|Rake Swing|warping-slide|Swing A|"
               r"in-and-out-zoom|WHOOSH FIRE", 1.2),
    ("impact", r"boom sound effect|01 Boom|Grand Hit|05 Impact|big-cinematic-impact|space-impact|Metal Slam|Hit 1|punch|"
               r"Heavy object|bass drop|Drop Disto|Universe Boom|Evolve_Boom|Dark Drop|Glass Shatter", 2),
    ("pop", r"Pop|pop|Suction Pop|click|Click|keyboard press|Menu Select|Apple Notification|Iphone|Message sound", 0.8),
    ("camera", r"camera|Shutter|shot flash", 1.0),
    ("riser", r"BUILD-UP|Ascending|Riser|suspense|Drum Roll|Clock Ticking Sound Effect|Spooky Wind|Upset Pulses|Brassy Swell|"
              r"woosh-building", 2),
    ("glitch", r"Glitch|glitch|Hacking|Data Transfer|Rewind|rewind|Fast Forward|power-up|Dial-up|Portal Hop|Restart Switch|"
               r"Processing|Line Break|Disc Read|Download|Network Connect|Access", 1.5),
]
SKIP = r"All type of sound|Cinematic Sounds|sound\+effects\+pack|Sci ?Fi|Paper Sound Effects|Whoosh Sound Effects _|swipes|" \
       r"Swish Swoosh Cutscene|Clock Tick\.mp3|keyboard-typing|Writing on keyboard|GEARS|projector|bike-wheel|01 Beating|Incoming Crash|" \
       r"Animal Crossing|UI Data Loading|Clock ticking fast|Digital counting|Display Digits|Long whoosh|^\d{3}\.wav|^SOUND \d+|" \
       r"Typewriter|Writing|WRITING|Paper|paper|pencil|Intermodulation|Subsonic|Deep\.wav|Low Quick|RF Switcher|futuristic|Termainal|" \
       r"shot light|^-camera"

# suoni di marchi / TV / videogiochi / canzoni: rischio Content ID
UNSAFE_BRAND = r"spongebob|windows-?xp|among-us|mario|minecraft|discord|apple|iphone|undertaker|formula-1|dexter|" \
               r"emotional-damage|oh-no-no|huh-cat|cat-laugh|rizz|anime-wow|bruh"
# rippati da YouTube / convertitori (il nome del file lo tradisce)
UNSAFE_RIP = r"onlymp3|podcast-background|-\(hd\)|\(hd\)|-hd-|most viewed video|\b[0-9a-z_-]{11}-(128|192)k"
MOODS = {"mixkit-21": "hype", "mixkit-driving-ambition": "hype", "mixkit-eyes-in-the-puddle": "tense", "mixkit-purple-js": "chill",
         "mixkit-trap": "hype", "mixkit-we-own-the-night": "hype", "mixkit-zay-zay": "chill"}
# riferimento di normalizzazione per i suoni corti (RMS massimo su 400 ms)
SHORT_TARGET_DB = -14.0


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40]


def decode(path, sr=48000):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                         capture_output=True).stdout
    return np.frombuffer(raw, np.float32), sr


def measure(path):
    """(loud, peak): RMS massimo su finestre di 400 ms e picco campione, in dBFS."""
    a, sr = decode(path)
    if len(a) == 0:
        return -90.0, -90.0
    win, hop = int(sr * 0.4), int(sr * 0.1)
    if len(a) < win:
        a = np.pad(a, (0, win - len(a)))
    sq = np.concatenate([[0.0], np.cumsum(a.astype(np.float64) ** 2)])
    starts = np.arange(0, len(a) - win + 1, hop)
    rms = np.sqrt((sq[starts + win] - sq[starts]) / win).max()
    return round(float(20 * np.log10(rms + 1e-9)), 1), round(float(20 * np.log10(np.abs(a).max() + 1e-9)), 1)


def onset(path, rel_db=-20.0):
    """Secondi fino al primo campione che arriva entro rel_db dal picco campione."""
    a, sr = decode(path)
    if len(a) == 0:
        return 0.0
    x = np.abs(a)
    i = int(np.argmax(x >= x.max() * 10 ** (rel_db / 20)))
    return round(i / sr, 3)


def integrated_lufs(path):
    r = subprocess.run(["ffmpeg", "-v", "info", "-nostats", "-i", str(path), "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True).stderr
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", r)
    return float(m[-1]) if m else None


def provenance(cat, name, file):
    n = f"{name} {file}".lower()
    if "mixkit" in n:
        src, lic = "mixkit.co", "Mixkit Free License"
    elif n.startswith("es_") or " es_" in n:
        src, lic = "Epidemic Sound (raccolta personale)", "Epidemic Sound subscription"
    elif re.search(UNSAFE_RIP, n):
        src, lic = "YouTube rip", "unknown"
    elif cat == "meme" or re.search(r"vine-boom|metal-pipe|capcut|punch-gaming|bone-crack|sad-violin|dun-dun|airhorn|fahh|faaah", n):
        src, lic = "myinstants.com", "unknown"
    else:
        src, lic = "raccolta personale", "unknown"
    safe = not re.search(UNSAFE_BRAND, n) and not re.search(UNSAFE_RIP, n)
    return {"source": src, "license": lic, "safe": bool(safe)}


def annotate(item):
    f = OUT / item["file"]
    item["loud"], item["peak"] = measure(f)
    item["onset"] = onset(f)
    if item["cat"] == "music":
        item["lufs"] = integrated_lufs(f)
        item["mood"] = next((m for k, m in MOODS.items() if Path(item["file"]).stem.startswith(slug(k))), "chill")
    item.update(provenance(item["cat"], item["name"], item["file"]))
    return item


def report(cat):
    by = {}
    for x in cat:
        by.setdefault(x["cat"], []).append(x)
    for c, xs in by.items():
        ok = [x for x in xs if x.get("safe", True)]
        print(f"{c:8s} {len(xs):3d} ({len(ok)} safe)  " + ", ".join(x["name"] for x in ok[:5]) + ("..." if len(ok) > 5 else ""))


def build(srcs):
    import shutil
    cat = []
    shutil.rmtree(OUT, ignore_errors=True)
    for f in sorted(x for s in srcs for x in s.iterdir()):
        if f.name.startswith(".") or not f.is_file() or re.search(SKIP, f.name):
            continue
        rule = next(((c, mx) for c, rx, mx in RULES if re.search(rx, f.name, re.I)), None)
        if not rule:
            print("  ? no category:", f.name)
            continue
        c, mx = rule
        d = OUT / c
        d.mkdir(parents=True, exist_ok=True)
        out = d / f"{slug(f.stem)}.m4a"
        fade = max(0.05, min(0.4, mx * 0.15))
        if c == "music":
            af = f"atrim=0:{mx},afade=t=in:d=0.5,afade=t=out:st={max(0, mx - fade)}:d={fade},loudnorm=I=-16:TP=-1.5"
        else:
            # i suoni corti si normalizzano sul picco a breve termine, non sulla loudness integrata
            tmp = d / f".{out.stem}.wav"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(f), "-vn", "-t", "60", "-af",
                            f"silenceremove=start_periods=1:start_threshold=-45dB,atrim=0:{mx}", "-ac", "2", "-ar", "48000",
                            str(tmp)], check=True)
            loud, peak = measure(tmp)
            gain = min(SHORT_TARGET_DB - loud, -1.0 - peak)
            tmp.unlink()
            af = (f"silenceremove=start_periods=1:start_threshold=-45dB,atrim=0:{mx},"
                  f"afade=t=out:st={max(0, mx - fade)}:d={fade},volume={gain:.1f}dB")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(f), "-vn", "-t", str(mx + 2) if c == "music" else "60",
                        "-af", af, "-ac", "2", "-ar", "48000", "-c:a", "aac", "-b:a", "96k" if c == "music" else "128k", str(out)],
                       check=True)
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                                   capture_output=True, text=True).stdout.strip() or 0)
        if dur < 0.08:
            out.unlink()
            continue
        cat.append(annotate({"id": f"{c}/{out.stem}", "cat": c, "name": f.stem, "file": f"{c}/{out.name}", "dur": round(dur, 2)}))
    return cat


if __name__ == "__main__":
    if sys.argv[1:2] == ["--annotate"]:
        cat = [annotate(x) for x in json.loads((OUT / "catalog.json").read_text(encoding="utf-8"))
               if (OUT / x["file"]).exists()]
    else:
        cat = build([Path(a) for a in sys.argv[1:]])
    (OUT / "catalog.json").write_text(json.dumps(cat, ensure_ascii=False, indent=1), encoding="utf-8")
    report(cat)
