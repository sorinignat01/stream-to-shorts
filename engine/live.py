"""Rilevamento live, registrazione a blocchi e log della chat Twitch."""
import json
import logging
import os
import random
import re
import socket
import subprocess
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlparse

from streamlink import Streamlink
from streamlink.exceptions import NoPluginError, PluginError

log = logging.getLogger("live")
_session = Streamlink()
_lock = threading.Lock()
_VENV = Path(__file__).resolve().parent.parent / ".venv"
STREAMLINK_BIN = str(_VENV / "Scripts" / "streamlink.exe") if os.name == "nt" else str(_VENV / "bin" / "streamlink")
# su Windows ogni processo figlio aprirebbe una finestra di console
NOWIN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def slug(name, maxlen=40):
    """Nome sicuro per la cartella della registrazione (il nome vero resta in meta.json)."""
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("._-")
    return s[:maxlen] or "streamer"


def platform_of(url):
    host = urlparse(url).netloc.lower()
    for p in ("twitch", "kick", "youtube"):
        if p in host or (p == "youtube" and "youtu.be" in host):
            return p
    return "other"


def is_live(url):
    """True se il canale e' in diretta adesso. Usa i plugin di Streamlink (niente chiavi API)."""
    with _lock:
        try:
            return bool(_session.streams(url))
        except NoPluginError:
            log.error("URL not supported by Streamlink: %s", url)
        except PluginError as e:
            log.debug("Live check failed for %s: %s", url, e)
        except Exception as e:  # rete, Cloudflare, ecc.
            log.warning("Live check error %s: %s", url, e)
    return False


class Recording:
    """Una diretta in registrazione: streamlink -> ffmpeg (segmenti da N minuti) + chat."""

    def __init__(self, streamer, cfg, root):
        self.name = streamer["name"]
        self.url = streamer["url"]
        self.platform = platform_of(self.url)
        self.cfg = cfg
        self.dir = Path(root) / "recordings" / slug(self.name) / time.strftime("%Y%m%d-%H%M%S")
        self.dir.mkdir(parents=True, exist_ok=True)
        # serve per recuperare la live se il monitor si ferma prima della fine
        (self.dir / "meta.json").write_text(json.dumps({"streamer": self.name, "url": self.url, "started": time.time()},
                                                       ensure_ascii=False), encoding="utf-8")
        self.chat_path = self.dir / "chat.jsonl"
        self._stop = threading.Event()
        self.sl = self.ff = None

    def start(self):
        seg = int(float(self.cfg["chunk_minutes"]) * 60)
        errlog = open(self.dir / "recorder.log", "ab")
        self.sl = subprocess.Popen(
            [STREAMLINK_BIN, "--stdout", "--retry-open", "3", self.url, self.cfg["quality"]],
            stdout=subprocess.PIPE, stderr=errlog, **NOWIN)
        self.ff = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
             "-f", "segment", "-segment_time", str(seg), "-reset_timestamps", "1",
             "-segment_list", str(self.dir / "chunks.csv"), "-segment_list_type", "csv",
             str(self.dir / "chunk_%04d.ts")],
            stdin=self.sl.stdout, stderr=errlog, **NOWIN)
        self.sl.stdout.close()
        if self.platform == "twitch":
            channel = urlparse(self.url).path.strip("/").split("/")[0].lower()
            threading.Thread(target=self._twitch_chat, args=(channel,), daemon=True).start()
        else:
            log.info("%s: chat not read on %s (only audio for the strong moments)", self.name, self.platform)
        log.info("%s: recording started in %s", self.name, self.dir)

    def alive(self):
        return self.ff is not None and self.ff.poll() is None

    def stop(self):
        self._stop.set()
        for p in (self.sl, self.ff):
            if p and p.poll() is None:
                p.terminate()

    def _twitch_chat(self, channel):
        """Legge la chat Twitch in anonimo (IRC, nessun login) e salva ogni messaggio con l'orario."""
        while not self._stop.is_set() and self.alive():
            try:
                s = socket.create_connection(("irc.chat.twitch.tv", 6667), timeout=30)
                s.sendall(f"NICK justinfan{random.randint(10000, 99999)}\r\nJOIN #{channel}\r\n".encode())
                buf = b""
                with open(self.chat_path, "a", encoding="utf-8") as out:
                    while not self._stop.is_set() and self.alive():
                        try:
                            data = s.recv(8192)
                        except socket.timeout:
                            continue
                        if not data:
                            break
                        buf += data
                        *lines, buf = buf.split(b"\r\n")
                        for raw in lines:
                            line = raw.decode("utf-8", "replace")
                            if line.startswith("PING"):
                                s.sendall(line.replace("PING", "PONG", 1).encode() + b"\r\n")
                            elif " PRIVMSG " in line:
                                msg = line.split(" PRIVMSG ", 1)[1].split(" :", 1)[-1]
                                out.write(json.dumps({"t": time.time(), "m": msg}, ensure_ascii=False) + "\n")
                        out.flush()
                s.close()
            except OSError as e:
                log.warning("%s: chat disconnected (%s), trying again", self.name, e)
                time.sleep(5)
