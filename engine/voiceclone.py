"""Voce clonata in locale (Chatterbox multilingua, gratis, gira sul Mac).
Gira nel suo ambiente (.venv-voice) come processo che resta acceso: legge richieste JSON da stdin,
scrive il wav e risponde con una riga JSON. Cosi' il modello si carica una volta sola per video.

Richiesta:  {"text": "...", "lang": "it", "ref": "voices/mine/ref.wav", "out": "/tmp/x.wav", "exaggeration": 0.5}
Risposta:   {"ok": true, "dur": 2.31}  oppure  {"ok": false, "error": "..."}"""
import json
import sys


def main():
    import torch
    import torchaudio as ta
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS

    dev = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    try:
        model = ChatterboxMultilingualTTS.from_pretrained(device=dev)
    except Exception:
        dev = "cpu"
        model = ChatterboxMultilingualTTS.from_pretrained(device=dev)
    print(json.dumps({"ready": True, "device": dev}), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
            wav = model.generate(r["text"], language_id=r.get("lang") or "it", audio_prompt_path=r["ref"],
                                 exaggeration=float(r.get("exaggeration", 0.5)), cfg_weight=float(r.get("cfg_weight", 0.5)))
            ta.save(r["out"], wav.cpu(), model.sr)
            print(json.dumps({"ok": True, "dur": wav.shape[-1] / model.sr}), flush=True)
        except Exception as e:
            print(json.dumps({"ok": False, "error": str(e)[:300]}), flush=True)


if __name__ == "__main__":
    main()
