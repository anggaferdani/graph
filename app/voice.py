"""Always-on listening: microphone in, one sentence out.

The microphone is read with Qt's own audio input, cut into utterances by a
simple loudness gate, and each utterance is transcribed by Whisper running
locally on the CPU. Nothing leaves the machine.

Only the transcript is emitted; deciding whether it was meant as a command is
left to :mod:`app.commands`.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
from time import monotonic

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices

SAMPLE_RATE = 16_000
FRAME = 480                  # 30 ms at 16 kHz
SILENCE_TO_END = 0.7         # seconds of quiet that close an utterance
PRE_ROLL = 0.3               # seconds kept from before speech was noticed
MIN_UTTERANCE = 0.6
MAX_UTTERANCE = 15.0
NOISE_MARGIN = 4.0           # how far above the noise floor counts as speech
NOISE_FLOOR_MIN = 250.0

# Measured on this machine with the same clip: small 3.1s, large-v3-turbo 8.7s,
# large-v3 12.0s. Turbo hears names best, so it is the default when the app is
# on its own; with Claude connected the window passes FAST_MODEL_SIZE instead,
# because Claude repairs mis-heard names and the wait matters more.
MODEL_SIZE = "large-v3-turbo"
FAST_MODEL_SIZE = "small"
LANGUAGE = "id"
BEAM_SIZE = 5                # 1 is faster, 5 picks the better wording

# Windows hands out an invalid device when the default input changes under us
# (headset unplugged, driver reset). The stream then goes quiet for good, so it
# is watched and opened again rather than waiting to be switched off and on.
WATCHDOG_MS = 3_000
SILENT_FOR = 6.0             # seconds without a single sample = a dead stream


class Segmenter:
    """Cuts a stream of PCM frames into utterances using loudness alone."""

    def __init__(self, sample_rate: int = SAMPLE_RATE):
        self.sample_rate = sample_rate
        self.noise_floor = NOISE_FLOOR_MIN
        self._speech: list[np.ndarray] = []
        self._pre_roll: list[np.ndarray] = []
        self._quiet_frames = 0
        self._voiced_frames = 0
        self._speaking = False

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def _frames_of_silence(self) -> int:
        return int(SILENCE_TO_END * self.sample_rate / FRAME)

    @property
    def _frames_of_pre_roll(self) -> int:
        return int(PRE_ROLL * self.sample_rate / FRAME)

    def feed(self, frame: np.ndarray) -> np.ndarray | None:
        """Add one frame; returns an utterance once it has ended."""
        level = float(np.sqrt(np.mean(np.square(frame.astype(np.float32)))))
        loud = level > max(self.noise_floor * NOISE_MARGIN, NOISE_FLOOR_MIN)
        if not loud:
            # follow the quiet parts, slowly, so the gate adapts to the room
            self.noise_floor = min(
                max(self.noise_floor * 0.95 + level * 0.05, NOISE_FLOOR_MIN), 4000.0
            )

        if not self._speaking:
            self._pre_roll.append(frame)
            del self._pre_roll[: max(0, len(self._pre_roll) - self._frames_of_pre_roll)]
            if loud:
                self._speaking = True
                self._speech = list(self._pre_roll)
                self._pre_roll.clear()
                self._quiet_frames = 0
                self._voiced_frames = 1
            return None

        self._speech.append(frame)
        if loud:
            self._quiet_frames = 0
            self._voiced_frames += 1
        else:
            self._quiet_frames += 1
        spoken = len(self._speech) * FRAME / self.sample_rate
        if self._quiet_frames >= self._frames_of_silence or spoken >= MAX_UTTERANCE:
            return self._close()
        return None

    def _close(self) -> np.ndarray | None:
        frames = self._speech
        voiced = self._voiced_frames
        quiet_tail = self._quiet_frames
        self._speech = []
        self._speaking = False
        self._quiet_frames = 0
        self._voiced_frames = 0

        # Only the parts that were actually loud decide whether this was
        # speech: a door slam followed by silence is not an utterance.
        if not frames or voiced * FRAME / self.sample_rate < MIN_UTTERANCE:
            return None
        keep = int(0.2 * self.sample_rate / FRAME)  # a little tail for Whisper
        if quiet_tail > keep:
            frames = frames[: len(frames) - (quiet_tail - keep)]
        return np.concatenate(frames) if frames else None

    def flush(self) -> np.ndarray | None:
        return self._close() if self._speaking else None


class Transcriber(threading.Thread):
    """Loads Whisper once, then turns queued audio into text."""

    def __init__(self, on_text, on_state, model_size: str = MODEL_SIZE):
        super().__init__(daemon=True)
        self.queue: queue.Queue = queue.Queue()
        self.hotwords = ""   # note titles, so Whisper spells them our way
        self.model_size = model_size
        self._on_text = on_text
        self._on_state = on_state
        self._model = None

    def run(self) -> None:
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            self._on_state("missing")
            return
        self._on_state("loading")
        try:
            self._model = WhisperModel(
                self.model_size,
                device="cpu",
                compute_type="int8",
                cpu_threads=os.cpu_count() or 4,
            )
        except Exception as error:  # model download or disk trouble
            print(f"voice: could not load Whisper ({error})", file=sys.stderr)
            self._on_state("missing")
            return
        self._on_state("listening")

        while True:
            audio = self.queue.get()
            if audio is None:
                return
            self._on_state("thinking")
            try:
                segments, _ = self._model.transcribe(
                    audio,
                    language=LANGUAGE,
                    beam_size=BEAM_SIZE,
                    vad_filter=False,
                    temperature=0.0,
                    condition_on_previous_text=False,
                    hotwords=self.hotwords or None,
                )
                text = " ".join(segment.text.strip() for segment in segments).strip()
            except Exception as error:
                print(f"voice: transcription failed ({error})", file=sys.stderr)
                text = ""
            self._on_state("listening")
            if text:
                self._on_text(text)


class VoiceListener(QObject):
    """Keeps the microphone open and reports whatever was said."""

    transcribed = Signal(str)
    stateChanged = Signal(str)  # off | loading | listening | thinking | missing
    speaking = Signal(bool)     # someone is talking right now
    notice = Signal(str)        # anything worth a line in the log

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._source: QAudioSource | None = None
        self._device = None
        self._segmenter = Segmenter()
        self._transcriber: Transcriber | None = None
        self._tail = b""
        self._state = "off"
        self._vocabulary = ""
        self._last_audio = 0.0
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(WATCHDOG_MS)
        self._watchdog.timeout.connect(self._check_microphone)

    @property
    def state(self) -> str:
        return self._state

    @property
    def running(self) -> bool:
        return self._source is not None

    def set_vocabulary(self, words: list[str]) -> None:
        """Tell Whisper which names to expect: the note titles and the wake word."""
        self._vocabulary = ", ".join(["mira", *words])
        if self._transcriber is not None:
            self._transcriber.hotwords = self._vocabulary

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.stateChanged.emit(state)

    # ------------------------------------------------------------- control

    def start(self, model_size: str | None = None) -> bool:
        """Open the microphone. ``model_size`` picks the Whisper model for this
        run; when it changes, the old transcriber is retired for a new one."""
        if self._source is not None:
            return True

        wanted = model_size or MODEL_SIZE
        if self._transcriber is not None and self._transcriber.model_size != wanted:
            self._transcriber.queue.put(None)
            self._transcriber = None
        if self._transcriber is None:
            self._transcriber = Transcriber(
                on_text=self.transcribed.emit,
                on_state=self._set_state,
                model_size=wanted,
            )
            self._transcriber.hotwords = self._vocabulary
            self._transcriber.start()

        if not self._open():
            self._set_state("missing")
            return False
        if self._state == "off":
            self._set_state("loading")
        self._watchdog.start()
        return True

    def _open(self) -> bool:
        """Take the current default input and start reading from it."""
        microphone = QMediaDevices.defaultAudioInput()
        if microphone.isNull():
            return False

        audio_format = QAudioFormat()
        audio_format.setSampleRate(SAMPLE_RATE)
        audio_format.setChannelCount(1)
        audio_format.setSampleFormat(QAudioFormat.SampleFormat.Int16)

        source = QAudioSource(microphone, audio_format, self)
        device = source.start()
        if device is None:
            return False
        self._source = source
        self._device = device
        device.readyRead.connect(self._on_audio)
        self._segmenter = Segmenter()
        self._tail = b""
        self._last_audio = monotonic()
        return True

    def _close(self) -> None:
        if self._source is not None:
            self._source.stop()
            self._source.deleteLater()
        self._source = None
        self._device = None

    def _check_microphone(self) -> None:
        """Open the microphone again when the one we hold has gone silent.

        The enums are compared by name on purpose: PySide hands back a member
        of a different registration of QAudio.Error than the one imported here,
        so `error() == QAudio.Error.NoError` is False even on a healthy stream.
        """
        if self._source is None:
            return
        error = self._source.error().name
        stopped = self._source.state().name == "StoppedState"
        quiet = monotonic() - self._last_audio
        # IdleState and an underrun are ordinary: they only mean the buffer is
        # empty because everything in it has already been read.
        if error == "NoError" and not stopped and quiet < SILENT_FOR:
            return

        if error != "NoError":
            reason = f"the microphone reported {error}"
        elif stopped:
            reason = "the stream stopped"
        else:
            reason = f"no sound for {quiet:.0f}s"
        self._close()
        if self._open():
            self.notice.emit(f"microphone reopened ({reason})")
        else:
            self.notice.emit(f"microphone lost ({reason}), trying again")

    def stop(self) -> None:
        self._watchdog.stop()
        self._close()
        self._set_state("off")

    def shutdown(self) -> None:
        self.stop()
        if self._transcriber is not None:
            self._transcriber.queue.put(None)
            self._transcriber = None

    # --------------------------------------------------------------- audio

    def _on_audio(self) -> None:
        if self._device is None:
            return
        data = self._tail + bytes(self._device.readAll().data())
        usable = len(data) - (len(data) % (FRAME * 2))
        self._tail = data[usable:]
        if usable == 0:
            return
        self._last_audio = monotonic()
        samples = np.frombuffer(data[:usable], dtype=np.int16)
        for start in range(0, len(samples), FRAME):
            was_speaking = self._segmenter.speaking
            utterance = self._segmenter.feed(samples[start:start + FRAME])
            if self._segmenter.speaking != was_speaking:
                self.speaking.emit(self._segmenter.speaking)
            if utterance is not None and self._transcriber is not None:
                self._transcriber.queue.put(
                    utterance.astype(np.float32) / 32768.0
                )
