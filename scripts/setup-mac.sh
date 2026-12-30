#!/bin/bash
# Sets up Stream to Shorts on a Mac: Python environment, app dependencies, interface build.
# Usage:  ./scripts/setup-mac.sh        then:  cd app && npm run dev
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

need() { command -v "$1" >/dev/null || { echo "$1 is missing. $2"; exit 1; }; }
need ffmpeg  "Install it with: brew install ffmpeg"
need node    "Install it with: brew install node"
need claude  "Install Claude Code: https://claude.com/claude-code"
PY="$(command -v python3.12 || command -v python3.13 || true)"
[ -n "$PY" ] || { echo "Python 3.12 or 3.13 is needed (brew install python@3.12)"; exit 1; }

echo "==> Python environment (.venv)"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

echo "==> Narrator voice (Kokoro model)"
mkdir -p engine/models
BASE="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
for f in kokoro-v1.0.onnx voices-v1.0.bin; do
  [ -f "engine/models/$f" ] || curl -L --fail -o "engine/models/$f" "$BASE/$f"
done

echo "==> Local cloned voice (Chatterbox, separate environment .venv-voice)"
[ -d .venv-voice ] || "$PY" -m venv .venv-voice
.venv-voice/bin/pip install -q --upgrade pip
.venv-voice/bin/pip install -q chatterbox-tts "setuptools<81"
echo "    put a sample of your own voice in voices/mine/ref.wav (20-60 s of clean speech)"

echo "==> Streamer cutout (Robust Video Matting, ~15 MB)"
mkdir -p engine/models
[ -f engine/models/rvm_mobilenetv3_fp32.onnx ] || curl -L --fail -o engine/models/rvm_mobilenetv3_fp32.onnx \
  https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp32.onnx

echo "==> Laughs: PANNs audio model (~310 MB) and chat replay of Twitch VODs"
mkdir -p engine/models
[ -f engine/models/class_labels_indices.csv ] || curl -L --fail -s -o engine/models/class_labels_indices.csv \
  http://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv \
  || echo "    AudioSet labels not downloaded: laugh detection in the audio stays off"
LM="engine/models/Cnn14_DecisionLevelMax.pth"
if [ -f "$LM" ]; then
  echo "    laugh model already there"
elif [ "${SKIP_LAUGH_MODEL:-0}" = "1" ]; then
  echo "    skipped (SKIP_LAUGH_MODEL=1)"
else
  curl -L --fail -o "$LM.part" "https://zenodo.org/record/3987831/files/Cnn14_DecisionLevelMax_mAP%3D0.385.pth?download=1" \
    && mv "$LM.part" "$LM" || { rm -f "$LM.part"; echo "    download failed: only the chat is used for laughs"; }
fi
./scripts/get_twitch_downloader.sh || echo "    TwitchDownloaderCLI not installed: no chat for Twitch VODs"

echo "==> Fast transcription (whisper.cpp, only if already installed)"
if command -v whisper-cli >/dev/null || command -v whisper-cpp >/dev/null; then
  WM="engine/models/ggml-large-v3-turbo-q5_0.bin"
  if ls engine/models/ggml-*.bin >/dev/null 2>&1; then
    echo "    ggml model already there"
  elif [ "${SKIP_WHISPER_MODEL:-0}" = "1" ]; then
    echo "    skipped (SKIP_WHISPER_MODEL=1)"
  else
    echo "    downloading the model (~550 MB, only the first time)"
    curl -L --fail -o "$WM.part" https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin \
      && mv "$WM.part" "$WM" || { rm -f "$WM.part"; echo "    download failed: openai-whisper is used (slower)"; }
  fi
else
  echo "    whisper-cli not found: using openai-whisper (to go faster: brew install whisper-cpp and run this again)"
fi

echo "==> Interface (Electron + React)"
cd app
npm install --no-audit --no-fund
npm run build

echo
echo "Done. Start the app with:  cd app && npm run dev"
