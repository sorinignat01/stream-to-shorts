"""Scontorno dello streamer con Robust Video Matting (github.com/PeterL1n/RobustVideoMatting, licenza GPL-3.0).
Il modello ONNX (rvm_mobilenetv3_fp32.onnx, ~15 MB) gira su CPU con onnxruntime; e' ricorrente, quindi il bordo resta stabile."""
import os
import subprocess
from pathlib import Path

import numpy as np

MODEL_URL = "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp32.onnx"


def model_path(cfg=None):
    for p in ((cfg or {}).get("matting_model"), Path(__file__).parent / "models" / "rvm_mobilenetv3_fp32.onnx"):
        if p and os.path.exists(p):
            return str(p)
    return None


def available(cfg=None):
    return model_path(cfg) is not None


def _matte_size(w, h):
    # il modello vuole lati multipli di 16 (meglio piccoli: piu' veloce)
    scale = min(1.0, 512 / max(w, h))
    return max(16, int(w * scale) // 16 * 16), max(16, int(h * scale) // 16 * 16)


def iter_matte(src, box, fps, cfg=None, ss=None, t=None):
    """Maschere (uint8 mh x mw, 255 = streamer) del riquadro `box` di `src`, fotogramma per fotogramma.
    ss/t: solo un tratto (secondi) invece di tutto il video."""
    import onnxruntime as ort
    x, y, w, h = box
    mw, mh = _matte_size(w, h)
    sess = ort.InferenceSession(model_path(cfg), providers=["CPUExecutionProvider"])
    seek = (["-ss", f"{ss:.3f}"] if ss else []) + (["-t", f"{t:.3f}"] if t else [])
    dec = subprocess.Popen(["ffmpeg", "-v", "error", *seek, "-i", str(src), "-an", "-vf",
                            f"fps={fps},crop={w}:{h}:{x}:{y},scale={mw}:{mh}",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    rec = [np.zeros((1, 1, 1, 1), np.float32)] * 4
    ratio = np.array([1.0 if max(mw, mh) <= 512 else 0.5], np.float32)
    n = mw * mh * 3
    try:
        while True:
            buf = dec.stdout.read(n)
            if len(buf) < n:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(mh, mw, 3).astype(np.float32).transpose(2, 0, 1)[None] / 255.0
            fgr, pha, *rec = sess.run(None, {"src": frame, "r1i": rec[0], "r2i": rec[1], "r3i": rec[2], "r4i": rec[3],
                                             "downsample_ratio": ratio})
            yield (np.clip(pha[0, 0], 0, 1) * 255).astype(np.uint8)
    finally:
        dec.stdout.close()
        dec.kill()
        dec.wait()


def make_matte(src, box, fps, out, cfg=None):
    """Scrive in `out` un video in scala di grigi (bianco = streamer) grande quanto il riquadro `box` di `src`."""
    mw, mh = _matte_size(box[2], box[3])
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{mw}x{mh}", "-r", str(fps),
                            "-i", "-", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(out)], stdin=subprocess.PIPE)
    try:
        for a in iter_matte(src, box, fps, cfg):
            enc.stdin.write(a.tobytes())
    finally:
        enc.stdin.close()
        enc.wait()
    return out
