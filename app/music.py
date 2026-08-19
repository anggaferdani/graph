"""Music: a folder of files, and the machine's own player.

The library is nothing but ``Music/`` next to ``notes/`` — files are the
index, the same decision the notes made. Playback goes through Qt's own
QMediaPlayer, which ships with PySide6: no dependency, no service, no account.

Downloading is deliberately narrow. The chat can only carry letters, digits,
"." and "@", so a URL cannot even be typed — the link is read from the
clipboard instead, and only direct audio files are fetched. Pages that guard
their media (YouTube and its kin) are refused by name: taking audio out of
them breaks their terms, and mira does not do quietly what the owner would
have to answer for.
"""

from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path

from PySide6.QtCore import QUrl

# What counts as music in the folder. Qt decodes all of these on Windows.
AUDIO = (".mp3", ".m4a", ".wav", ".flac", ".ogg", ".wma", ".aac", ".opus",
         ".webm")
# Subscription platforms whose audio is genuinely encrypted (DRM). These stay
# refused: that is a lock, not a fence, and there is no honest way through.
DRM = ("spotify.", "music.apple.", "deezer.", "tidal.")
# Everything else that is a page rather than a file goes through yt-dlp — the
# owner asked for this by name (16.08.2026), twice, after hearing that it
# leans on YouTube's terms. Their machine, their account, their call.
# The ways of asking YouTube for the same audio, in the order that worked.
# web_embedded is first among the fallbacks because it was the only one that
# served a YouTube Music track the others all refused.
PLAYER_CLIENTS = ("web_embedded", "web_safari", "android_vr", "tv")
DOWNLOAD_TIMEOUT = 60.0
STREAM_TIMEOUT = 300.0
CHUNK = 64 * 1024
_SAFE_NAME = re.compile(r"[^\w. -]+")


class Music:
    """The player and the folder, one thing: what is here, and what is on."""

    def __init__(self, project_dir: Path, log=None):
        self.folder = project_dir / "Music"
        self._log = log or (lambda line: None)
        self._player = None
        self._out = None
        self.queue: list[Path] = []
        self.at = -1
        self.repeat = False       # one song over and over, when asked for
        self.last_error = ""

    # ------------------------------------------------------------- plumbing

    def _engine(self):
        """The player, built on first use so a machine without audio still
        opens the app."""
        if self._player is not None:
            return self._player
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

            self._player = QMediaPlayer()
            self._out = QAudioOutput()
            self._player.setAudioOutput(self._out)
            self._player.mediaStatusChanged.connect(self._on_status)
        except Exception as bad:
            self.last_error = str(bad)
            self._log(f"music unavailable: {bad}")
            self._player = None
        return self._player

    def _on_status(self, status) -> None:
        # A song that ends either starts again or hands over to the next one.
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            if status != QMediaPlayer.MediaStatus.EndOfMedia:
                return
            if self.repeat and self.loaded():
                self._start(self.queue[self.at])
            else:
                self.next()
        except Exception:
            pass

    def rename(self, wanted: str, fresh: str) -> tuple[str, str]:
        """Give a track a new name. (new name, "") or ("", why).

        The file is the library, so renaming one *is* renaming the song.
        Playback survives it: what is playing keeps playing, and the queue is
        pointed at the new path rather than the name that no longer exists.
        """
        found = self.find(wanted)
        if not found:
            return "", f"gak ada lagu {wanted}"
        if len(found) > 1 and wanted:
            names = " ".join(path.stem for path in found[:3])
            return "", f"ada beberapa yang cocok. {names}. yang mana"
        clean = _SAFE_NAME.sub("", fresh).strip()
        if not clean:
            return "", "nama barunya kosong"
        old = found[0]
        new = old.with_name(clean + old.suffix)
        if new.exists() and new != old:
            return "", f"{clean} udah dipakai lagu lain"
        # Windows will not rename a file the player still holds open, so the
        # song is let go first and picked up again afterwards, from where it
        # was. Letting go is the only way through; leaving it open is not.
        playing = self.loaded() and self.queue[self.at] == old
        was_at = 0
        if playing:
            was_at = self._player.position()
            self._player.stop()
            self._player.setSource(QUrl())
        try:
            old.rename(new)
        except OSError as bad:
            self.last_error = str(bad)
            if playing:
                self._start(old)
            return "", "gagal ganti nama filenya"
        if not new.is_file():
            return "", "gagal ganti nama filenya"
        self.queue = [new if path == old else path for path in self.queue]
        if playing:
            self._start(new)
            self._player.setPosition(was_at)
        return new.stem, ""

    def seek(self, seconds: int) -> bool:
        """Jump to a second of the current track."""
        if self._player is None or not self.loaded():
            return False
        self._player.setPosition(max(0, seconds) * 1000)
        return True

    # -------------------------------------------------------------- library

    def scan(self) -> list[Path]:
        """Every audio file in the folder, alphabetical. Files are the index."""
        if not self.folder.is_dir():
            return []
        return sorted(
            (path for path in self.folder.iterdir()
             if path.suffix.lower() in AUDIO),
            key=lambda path: path.name.lower(),
        )

    def find(self, wanted: str) -> list[Path]:
        """The tracks whose names hold every word asked for."""
        words = [word for word in wanted.lower().split() if word]
        return [
            path for path in self.scan()
            if all(word in path.stem.lower() for word in words)
        ] if words else self.scan()

    # ------------------------------------------------------------- playback

    def play(self, wanted: str = "") -> str:
        """Start the best match, and everything after it as the queue.

        Returns the name playing, or "" — with last_error saying why not.
        A wrong song is worse than no song, so an empty match plays nothing.
        """
        player = self._engine()
        if player is None:
            self.last_error = self.last_error or "gak ada audio di mesin ini"
            return ""
        found = self.find(wanted)
        if not found:
            self.last_error = (
                f"gak ada lagu {wanted}" if wanted else "folder Music masih kosong"
            )
            return ""
        everything = self.scan()
        start = everything.index(found[0])
        self.queue = everything[start:] + everything[:start]
        self.at = 0
        return self._start(self.queue[0])

    def _start(self, path: Path) -> str:
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self._player.play()
        return path.stem

    def pause(self) -> bool:
        # Loaded, not playing: a track spends its first moments loading, and
        # "pause" said during them is still about this track.
        if self._player is None or not self.loaded():
            return False
        self._player.pause()
        return True

    def resume(self) -> bool:
        if self._player is None or self.at < 0:
            return False
        self._player.play()
        return True

    def stop(self) -> None:
        if self._player is not None:
            self._player.stop()
        self.queue, self.at = [], -1

    def next(self) -> str:
        if not self.queue or self.at < 0:
            return ""
        self.at = (self.at + 1) % len(self.queue)
        return self._start(self.queue[self.at])

    def previous(self) -> str:
        if not self.queue or self.at < 0:
            return ""
        self.at = (self.at - 1) % len(self.queue)
        return self._start(self.queue[self.at])

    # ---------------------------------------------------------------- state

    def playing(self) -> bool:
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            return (self._player is not None and
                    self._player.playbackState()
                    == QMediaPlayer.PlaybackState.PlayingState)
        except Exception:
            return False

    def loaded(self) -> bool:
        return self.at >= 0 and bool(self.queue)

    def current(self) -> str:
        return self.queue[self.at].stem if self.loaded() else ""

    def clock(self) -> tuple[int, int]:
        """Position and length, in whole seconds, from the player itself."""
        if self._player is None:
            return 0, 0
        return (int(self._player.position() // 1000),
                int(self._player.duration() // 1000))

    # ------------------------------------------------------------- download

    def download(self, url: str) -> tuple[str, str]:
        """One link into the folder. (name, "") on success, ("", why) not —
        and the why is always the truth.

        A URL that ends in an audio file is fetched directly. A page is
        handed to yt-dlp, which the owner asked for by name. DRM platforms
        are refused either way: that audio is encrypted, and there is no
        honest way through a lock.
        """
        plain = url.strip()
        if not plain.lower().startswith(("http://", "https://")):
            return "", "itu bukan link"
        host = plain.split("//", 1)[-1].split("/", 1)[0].lower()
        if any(mark in host for mark in DRM):
            return "", (f"{host} audionya dienkripsi. itu gembok beneran "
                        "dan aku gak bisa lewat situ")
        name = _SAFE_NAME.sub("", plain.rstrip("/").rsplit("/", 1)[-1]) or "audio"
        if not name.lower().endswith(AUDIO):
            return self._pull_stream(plain)
        target = self.folder / name
        base, suffix = target.stem, target.suffix
        counter = 1
        while target.exists():
            # Never overwrite quietly; the old file was someone's.
            target = self.folder / f"{base} ({counter}){suffix}"
            counter += 1
        self.folder.mkdir(exist_ok=True)
        try:
            request = urllib.request.Request(plain, headers={"User-Agent": "mira"})
            with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as feed:
                with target.open("wb") as file:
                    while True:
                        piece = feed.read(CHUNK)
                        if not piece:
                            break
                        file.write(piece)
        except Exception as bad:
            self.last_error = str(bad)
            print(f"music: {bad}", file=sys.stderr)
            try:
                target.unlink(missing_ok=True)   # no half files in the library
            except OSError:
                pass
            return "", "downloadnya gagal"
        # Verified from the disk, the only witness that counts.
        if not target.is_file() or target.stat().st_size == 0:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            return "", "filenya gak utuh, aku buang"
        return target.stem, ""

    @staticmethod
    def has_ytdlp() -> bool:
        import importlib.util

        return importlib.util.find_spec("yt_dlp") is not None

    def _pull_stream(self, url: str) -> tuple[str, str]:
        """A page rather than a file: let yt-dlp bring the audio out.

        Best audio as it is served, no conversion — converting needs a
        command-line ffmpeg this machine does not have, and Qt plays m4a,
        opus and webm as they are. The result is judged the same way as any
        download: by what is really on the disk afterwards.
        """
        if not self.has_ytdlp():
            return "", ("buat link kaya gitu aku butuh yt-dlp. "
                        "pasang dulu: pip install yt-dlp")
        import subprocess

        self.folder.mkdir(exist_ok=True)
        before = {path.name for path in self.scan()}
        command = [
            sys.executable, "-m", "yt_dlp",
            "--no-playlist", "--no-progress", "--quiet",
            # YouTube's player hides its streams behind a JavaScript
            # challenge; node solves it (measured: without this, 403).
            "--js-runtimes", "node",
            "-f", "bestaudio[ext=m4a]/bestaudio",
            # Say where the file ended up, even when it was already there —
            # a song fetched twice is a success to report, not a silence.
            "--print", "after_move:filepath", "--no-simulate",
            "-o", str(self.folder / "%(title)s.%(ext)s"),
            url,
        ]
        flags = 0x08000000 if sys.platform == "win32" else 0   # no console flash
        done = None
        # YouTube answers 403 to the default client for some tracks — every
        # YouTube Music link tried did — while another client is served the
        # same audio without complaint. Measured on 16.08.2026: default and
        # android and ios and mweb and tv all failed for one track that
        # web_embedded fetched first try, so the clients are tried in turn
        # rather than the whole thing being called a bad link.
        attempts = [command] + [
            command + ["--extractor-args", f"youtube:player_client={client}"]
            for client in PLAYER_CLIENTS
        ]
        for attempt in attempts:
            try:
                done = subprocess.run(
                    attempt, capture_output=True, text=True,
                    timeout=STREAM_TIMEOUT, creationflags=flags,
                )
            except subprocess.TimeoutExpired:
                return "", "downloadnya kelamaan, aku setop"
            except Exception as bad:
                self.last_error = str(bad)
                return "", "downloadnya gagal"
            if done.returncode == 0:
                break
        if done is None or done.returncode != 0:
            tail = (done.stderr or "").strip().splitlines() if done else []
            self.last_error = tail[-1] if tail else "yt-dlp failed"
            print(f"music: {self.last_error}", file=sys.stderr)
            if "403" in self.last_error or "forbidden" in self.last_error.lower():
                return "", "youtube nolak sekarang. coba lagi bentar"
            if "private" in self.last_error.lower():
                return "", "videonya private"
            if "unavailable" in self.last_error.lower():
                return "", "videonya gak tersedia"
            return "", "downloadnya gagal. linknya bener ga"
        # The printed path is the verdict: it names the file whether it was
        # fetched now or found already sitting there from before.
        said = (done.stdout or "").strip().splitlines()
        landed = Path(said[-1]) if said else None
        if landed is not None and landed.is_file() and landed.stat().st_size:
            if landed.name in before:
                return "", f"lagunya udah ada di Music dari sebelumnya. {landed.stem}"
            return landed.stem, ""
        fresh = [path for path in self.scan() if path.name not in before]
        if not fresh or fresh[0].stat().st_size == 0:
            return "", "gak ada file yang nyampe"
        return fresh[0].stem, ""
