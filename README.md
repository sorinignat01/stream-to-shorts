# Stream to Shorts

A desktop app (Mac and Windows) that turns long live streams into edited vertical videos for TikTok, Shorts and Reels.
It does more than cut: it listens to every moment, lets Claude choose the hook, the cuts, the title and the post text, then renders
the video with a 9:16 reframe, zooms on the key moments and animated captions.

It was built for GTA streams (GTA RP and GTA 6), so the default labels, hashtags and game notes are about those games. You can change
the game in the settings and add your own notes in `engine/knowledge/`.

## What it does

**Sources.** You give it one or more streams (Twitch, YouTube or Kick links, or files), also from different streamers. For each one it:
1. downloads it (yt-dlp) and transcribes all of it (Whisper, the language is detected automatically);
2. measures volume peaks, laughs in the audio and laughs in the chat;
3. lets Claude read it in 10-minute blocks and mark every useful moment, then look at the frames of each moment to correct the summary.

A stream that is not used in any video for 24 hours is deleted from the library (you can change this). A file is deleted only if the app
downloaded it.

**Ideas.** Claude looks at the whole library and suggests videos: single clips, "Top N" rankings, "Every time…" compilations with a counter,
versus, stories and characters. The strongest ideas are made right away, the others wait for a click.

**Automatic live clipping.** It checks who is live every 2 minutes (Streamlink, no API keys), records in blocks, reads the Twitch chat
anonymously and edits the strongest moments while the stream is still running.

**Editing.** Narrated hook (ElevenLabs with your key, or Kokoro on your computer), streamer cut out over the full-screen game or webcam on top
and game below, word-by-word captions, sound effects, audio at -14 LUFS, and a viral score that rejects weak videos. You can change cuts,
captions, layout and volumes by hand, then publish through [Post for Me](https://www.postforme.dev) or receive the videos on Telegram.

## Setup

You need **ffmpeg**, **Node.js**, **Python 3.12** and **Claude Code** (signed in: `claude` must work in your terminal).

Mac:
```bash
brew install ffmpeg node python@3.12
./scripts/setup-mac.sh
cd app && npm run dev
```

Windows (PowerShell):
```powershell
winget install Gyan.FFmpeg OpenJS.NodeJS.LTS Python.Python.3.12
powershell -ExecutionPolicy Bypass -File scripts\setup-win.ps1
cd app ; npm run dev
```

The Mac script downloads about 1 GB of models, plus the Python packages. For long streams install whisper.cpp first
(`brew install whisper-cpp`): transcription is many times faster.

Videos are saved in `~/Movies/Stream to Shorts` (Mac) or `Videos\Stream to Shorts` (Windows). You can change the folder in Storage.

### Sound effects and music
No sounds are included. Without them the videos still work, just with no effects or music. To add your own:
```bash
.venv/bin/python scripts/build_sfx.py "/path/to/your/sounds"
```
The script sorts files by name: adapt the rules at the top of it to your own file names.

## Structure
```
engine/            Python engine (started by the app, sends JSON events on stdout)
  engine.py        commands: ingest, ideas, make, monitor, compile, rerender, publish, ...
  editor.py        transcription, Claude's plan, webcam detection, 9:16 render
  virality.py      viral score      review.py   check of the finished video
  funny.py         laughs in the audio and chat      live.py   live detection, recording, Twitch chat
  knowledge/       notes about the games and the editing taste, given to Claude
app/               Electron + React app
scripts/           setup for Mac and Windows, sound catalog
```
Tests: `for t in engine/tests/test_*.py; do .venv/bin/python "$t"; done`

Code comments, and some internal names, are in Italian.

## Status
This is a cleaned-up, translated copy of a personal tool. The automatic tests pass and the app starts on a Mac. The setup scripts and a
full run from a real stream have not been tried again on this version, so expect small problems and open an issue if you find one.

## Good to know
- Only publish clips of streamers who allow it (a clipping programme or their permission). Otherwise you risk copyright strikes.
- Clone only your own voice, or a voice you have permission to use.
- Claude is called several times for each stream and each video, on your own Claude Code plan.
- Chat replays work for Twitch and YouTube. Live chat is read only on Twitch.
- The API keys and the Telegram token you enter are stored unencrypted on your computer, in the app's data folder.

## Third-party parts
- `engine/fonts/`: Montserrat, SIL Open Font License.
- Downloaded by the setup scripts, not included here, each with its own license: Kokoro (voice), Robust Video Matting (cutout, GPL-3.0),
  PANNs (laugh detection), Whisper / whisper.cpp (transcription), Chatterbox (cloned voice), TwitchDownloader (chat, MIT).

## License
MIT, see [LICENSE](LICENSE). It covers the code in this repository, not the parts listed above.
