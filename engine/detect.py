"""Trova i momenti forti in un blocco di registrazione: picchi di volume, chat che esplode, parole chiave."""
import json
import subprocess
from pathlib import Path

import numpy as np

SR = 8000


def audio_db_per_second(path):
    """Volume (dB RMS) secondo per secondo."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
        capture_output=True).stdout
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    n = len(a) // SR
    if n == 0:
        return np.zeros(0)
    a = a[: n * SR].reshape(n, SR)
    rms = np.sqrt((a ** 2).mean(axis=1)) + 1e-3
    return 20 * np.log10(rms / 32768.0)


def load_chat(chat_path):
    out = []
    p = Path(chat_path)
    if p.exists():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def _robust_z(x, floor):
    if len(x) == 0:
        return x
    med = np.median(x)
    mad = 1.4826 * np.median(np.abs(x - med))
    return np.clip((x - med) / max(mad, floor), 0, None)


def _smooth(x, w):
    if len(x) == 0 or w <= 1:
        return x
    # bordi replicati: con mode="same" gli zeri fuori dal segnale (-inf dB -> 0) creavano un falso picco a t=0
    xp = np.pad(np.asarray(x, dtype=float), (w // 2, w - 1 - w // 2), mode="edge")
    return np.convolve(xp, np.ones(w) / w, mode="valid")


def chat_reason(r5_now, hist):
    """Motivo "chat xN" per il piano: messaggi nei 5 s del picco diviso la mediana della diretta sulla stessa
    finestra di 5 s. Prima si divideva per max(mediana al secondo del solo blocco * 5, 1): con la mediana a 0 usciva
    il numero grezzo di messaggi ("chat x310") e il piano leggeva "la chat esplode x310". Se la diretta non ha
    ancora una media (mediana sotto 1 messaggio ogni 5 s) si dice il numero di messaggi, non un multiplo finto."""
    h = np.asarray(hist if hist is not None else [], dtype=float)
    base = float(np.median(h)) if h.size else 0.0
    if base < 1.0:
        return f"chat {int(round(float(r5_now)))} msg in 5 s"
    return f"chat x{float(r5_now) / base:.1f}"


class StreamScorer:
    """Tiene la storia della diretta (per avere una media di riferimento della chat) e valuta ogni blocco."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.chat_hist = []  # messaggi al secondo, tutta la diretta

    def score_chunk(self, chunk_path, chunk_start, t0_wall, chat):
        """chunk_start = secondi dall'inizio della registrazione; t0_wall = orario reale dell'inizio."""
        cfg = self.cfg
        db = audio_db_per_second(chunk_path)
        n = len(db)
        if n < 10:
            return []
        za = _robust_z(_smooth(db, 2), 1.5)

        lag = float(cfg.get("chat_lag_seconds", 5))
        kws = [k.upper() for k in cfg.get("chat_keywords", [])]
        rate = np.zeros(n)
        kw = np.zeros(n)
        has_chat = bool(chat)
        for m in chat:
            sec = int(m["t"] - t0_wall - chunk_start - lag)
            if 0 <= sec < n:
                rate[sec] += 1
                words = m["m"].upper().split()
                text = m["m"].upper()
                if any((k in words) if " " not in k and k.isalnum() else (k in text) for k in kws):
                    kw[sec] += 1
        zc = zk = np.zeros(n)
        if has_chat:
            r5 = _smooth(rate, 5) * 5
            self.chat_hist.extend(r5.tolist())
            hist = np.array(self.chat_hist[-3600:])
            med = np.median(hist)
            mad = max(1.4826 * np.median(np.abs(hist - med)), 1.0)
            zc = np.clip((r5 - med) / mad, 0, None)
            k5 = _smooth(kw, 5) * 5
            zk = np.clip(k5 / max(np.median(r5) * 0.2, 1.0), 0, None)

        w = cfg.get("weights", {})
        score = w.get("audio", 1.0) * za + w.get("chat", 1.2) * zc + w.get("keywords", 1.0) * zk
        # senza chat il volume pesa da solo: alziamo un po' la scala per non perdere tutto
        if not has_chat:
            score = score * 1.3

        picks = []
        gap = float(cfg.get("min_gap_seconds", 90))
        for i in np.argsort(-score):
            if score[i] < float(cfg.get("score_threshold", 4.0)) or len(picks) >= int(cfg.get("max_clips_per_chunk", 3)):
                break
            t = chunk_start + int(i)
            if all(abs(t - p["t"]) >= gap for p in picks):
                reasons = []
                if za[i] >= 2: reasons.append(f"volume +{za[i]:.1f}")
                if has_chat and zc[i] >= 2: reasons.append(chat_reason(r5[i], hist))
                if has_chat and zk[i] >= 1: reasons.append("chat reactions")
                picks.append({"t": float(t), "score": float(score[i]), "reasons": reasons or ["peak"]})
        return picks


def chat_near(chat, t0_wall, t_from, t_to, limit=40):
    """Messaggi di chat tra due istanti della registrazione (per dare contesto a Claude)."""
    out = [(m["t"] - t0_wall, m["m"]) for m in chat if t_from <= m["t"] - t0_wall <= t_to]
    if len(out) > limit:
        step = len(out) / limit
        out = [out[int(i * step)] for i in range(limit)]
    return out
