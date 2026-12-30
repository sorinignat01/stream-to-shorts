#!/bin/bash
# Downloads TwitchDownloaderCLI (github.com/lay295/TwitchDownloader, MIT) into engine/bin/.
# funny.py needs it for the chat replay of Twitch VODs.  Usage: ./scripts/get_twitch_downloader.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$ROOT/engine/bin"
VER="${TWITCH_DOWNLOADER_VERSION:-1.56.5}"
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64)  ASSET="MacOSArm64" ;;
  Darwin-x86_64) ASSET="MacOS-x64" ;;
  Linux-x86_64)  ASSET="Linux-x64" ;;
  Linux-aarch64) ASSET="LinuxArm64" ;;
  *) echo "Platform not supported: $(uname -s)-$(uname -m)"; exit 1 ;;
esac
if [ -x "$BIN/TwitchDownloaderCLI" ]; then
  echo "    TwitchDownloaderCLI already there"; exit 0
fi
mkdir -p "$BIN"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
URL="https://github.com/lay295/TwitchDownloader/releases/download/$VER/TwitchDownloaderCLI-$VER-$ASSET.zip"
echo "    downloading $URL"
curl -L --fail -s -o "$TMP/td.zip" "$URL"
unzip -q -o "$TMP/td.zip" -d "$TMP/x"
mv "$TMP/x/TwitchDownloaderCLI" "$BIN/TwitchDownloaderCLI"
chmod +x "$BIN/TwitchDownloaderCLI"
xattr -d com.apple.quarantine "$BIN/TwitchDownloaderCLI" 2>/dev/null || true
echo "    installed in $BIN/TwitchDownloaderCLI"
