"""Saying things out loud, and deciding what is worth saying.

Two halves, kept apart on purpose:

* **The words.** A spoken answer is not a chat line. The chat says "ok
  @Pengeluaran" because the note is right there to look at; an ear has nothing
  to look at, so it gets a sentence. Both come from the same verified result —
  what is spoken is never a claim the tools did not make.
* **The voice.** Qt speaks through whatever the machine already has (SAPI on
  Windows), so this costs no dependency, no key, and no internet. If there is
  no engine, :class:`Silent` takes over and the app carries on writing.

Nothing here ever runs before verification. The speaker is handed an Outcome
that has already been checked against the disk.
"""

from __future__ import annotations

import os
import re

from .commands import DAY_NAMES, MONTH_NAMES, entry_amount, entry_text

# Numbers, spelled the way they are said. An English voice reading "23.00"
# says "twenty three zero zero"; reading "dua puluh tiga nol nol" it says
# something close enough to Indonesian to follow. Until a language pack is
# installed this is the whole difference between understandable and not.
_SAID = ("nol", "satu", "dua", "tiga", "empat", "lima", "enam", "tujuh",
         "delapan", "sembilan")
_DIGITS = re.compile(r"\d+")


def say_number(value: int) -> str:
    """An integer in Indonesian words."""
    if value < 0:
        return "minus " + say_number(-value)
    if value < 10:
        return _SAID[value]
    if value < 12:
        return "sepuluh" if value == 10 else "sebelas"
    if value < 20:
        return f"{_SAID[value - 10]} belas"
    if value < 100:
        tens, ones = divmod(value, 10)
        return f"{_SAID[tens]} puluh" + (f" {_SAID[ones]}" if ones else "")
    if value < 1_000:
        hundreds, rest = divmod(value, 100)
        head = "seratus" if hundreds == 1 else f"{_SAID[hundreds]} ratus"
        return head + (f" {say_number(rest)}" if rest else "")
    for scale, name in ((1_000_000_000, "miliar"), (1_000_000, "juta"),
                        (1_000, "ribu")):
        if value >= scale:
            whole, rest = divmod(value, scale)
            head = f"se{name}" if whole == 1 and scale == 1_000 else \
                f"{say_number(whole)} {name}"
            return head + (f" {say_number(rest)}" if rest else "")
    return str(value)


def in_words(text: str) -> str:
    """Every plain number in a sentence, spelled out for the voice."""
    return _DIGITS.sub(
        lambda hit: say_number(int(hit.group())) if len(hit.group()) <= 12
        else hit.group(),
        text,
    )


def say_clock(what: str = "both", when=None) -> str:
    """The time and date for an ear, with nothing left as digits."""
    from datetime import datetime

    when = when or datetime.now()
    hour = say_number(when.hour)
    minute = when.minute
    clock = f"jam {hour}" + (f" lewat {say_number(minute)}" if minute else " tepat")
    date = (f"{DAY_NAMES[when.weekday()]} {say_number(when.day)} "
            f"{MONTH_NAMES[when.month - 1]} {say_number(when.year)}")
    if what == "time":
        return f"sekarang {clock}"
    if what == "date":
        return f"hari ini {date}"
    return f"sekarang {clock} hari {date}"

# Rounded shapes of money, for an ear: 50000 is "50 ribu", not "lima nol nol".
_THOUSAND = 1_000
_MILLION = 1_000_000


def money_words(amount: int) -> str:
    """How a price is said, not how it is written: 50000 is "lima puluh ribu"."""
    if amount >= _MILLION and amount % 100_000 == 0 and amount % _MILLION:
        whole, rest = divmod(amount, _MILLION)
        return f"{say_number(whole)} koma {say_number(rest // 100_000)} juta"
    return say_number(amount)


def say_entry(note: str, line: str) -> str:
    """The sentence for one entry that was really written into a note."""
    amount = entry_amount(line)
    # "@Coffee SB" is a link on the page and an "at" in the ear; the name is
    # the part that was meant.
    text = entry_text(line).replace("@", "")
    if amount is not None:
        # The amount is in the words too; take it off so it is not said twice.
        text = " ".join(
            word for word in text.split() if word != str(amount)
        ).strip()
        return (
            f"sudah saya catat {text} sebesar {money_words(amount)} di {note}"
            if text else
            f"sudah saya catat {money_words(amount)} di {note}"
        )
    return f"sudah saya catat {text} di {note}" if text else f"sudah saya tulis di {note}"


# What a finished step sounds like. Only the deterministic ones are here; a
# tool that is not in this table falls back to the line the app already wrote,
# which is always something that really happened.
def say_step(step) -> str:
    tool, note = step.tool, step.note
    if not step.ok:
        return ""
    if tool == "create_note":
        return f"note {note} sudah dibuat"
    if tool == "delete_note":
        return f"{note} sudah dihapus"
    if tool in ("restore_note", "undo_last"):
        return " ".join(step.lines) or f"{note} sudah dipulihkan"
    if tool == "append_checkbox":
        return f"checkbox sudah ditambahkan di {note}"
    if tool == "append_entry":
        return say_entry(note, step.lines[0]) if step.lines else ""
    if tool == "link_notes":
        return f"{note} sudah dihubungkan"
    if tool == "open_note":
        return f"{note} sudah dibuka"
    return ""


def say_outcome(state, outcome) -> str:
    """One spoken sentence for a whole turn, or nothing worth saying.

    Failure is spoken as failure. The rule the whole app is built on holds
    here too: the voice may not be more confident than the tools were.
    """
    if outcome.failed:
        broken = [step for step in state.steps if not step.ok]
        where = broken[0].note if broken and broken[0].note else ""
        return (
            f"maaf, saya belum berhasil di {where}" if where
            else "maaf, saya belum berhasil"
        )
    spoken = [say_step(step) for step in state.steps]
    spoken = [line for line in spoken if line]
    if spoken:
        return ". ".join(dict.fromkeys(spoken))
    # Nothing with a sentence of its own: read back what the chat was told,
    # which is the verified result in the app's own words.
    return ". ".join(outcome.lines[:2])


# The words a voice's gender is asked for by. Whisper writes them all.
FEMALE_WORDS = {"cewe", "cewek", "perempuan", "wanita", "female", "gadis"}
MALE_WORDS = {"cowo", "cowok", "pria", "laki", "male"}


def _normalise_gender(word: str):
    from PySide6.QtTextToSpeech import QVoice

    plain = word.strip().lower()
    if plain in FEMALE_WORDS:
        return QVoice.Gender.Female
    if plain in MALE_WORDS:
        return QVoice.Gender.Male
    return None


class Silent:
    """No engine on this machine. Everything still works, quietly."""

    name = "none"

    def available(self) -> bool:
        return False

    def speak(self, text: str) -> bool:
        return False

    def repick(self, prefer: str) -> str:
        return ""

    def stop(self) -> None:
        pass


class QtVoice:
    """The machine's own voice, through Qt. Offline, and already installed.

    Windows keeps its speech voices in two places and shows them through two
    engines: "sapi" reads the old registry, "winrt" reads the modern one. An
    Indonesian voice installed from Settings lands in the modern one, so both
    are looked through before settling for English.
    """

    name = "qt"
    # Modern first: that is where a language pack puts its voices.
    ENGINES = ("winrt", "sapi")

    def __init__(self, log=None, prefer: str = ""):
        self._log = log
        self._tts = None
        self.voice_name = ""
        self.locale_name = ""
        self.indonesian = False
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
        except Exception as bad:
            if log:
                log(f"tts unavailable: {bad}")
            return

        engines = [name for name in self.ENGINES
                   if name in QTextToSpeech.availableEngines()]
        engines += [name for name in QTextToSpeech.availableEngines()
                    if name not in engines and name != "mock"]
        spare = None
        for engine in engines:
            try:
                tts = QTextToSpeech(engine)
            except Exception:
                continue
            if self._take_indonesian(tts, prefer):
                self._tts = tts
                self.indonesian = True
                self._describe(engine)
                return
            spare = spare or (tts, engine)
        if spare:
            # No Indonesian voice on this machine. An English one still reads
            # the words — the vowels are close enough to follow — and that is
            # better than silence while a language pack is not installed.
            self._tts, engine = spare
            self._settle(prefer)
            self._describe(engine)

    def _take_indonesian(self, tts, prefer: str) -> bool:
        """Point this engine at an Indonesian voice, if it has one."""
        try:
            from PySide6.QtCore import QLocale

            for locale in tts.availableLocales():
                if locale.language() != QLocale.Language.Indonesian:
                    continue
                tts.setLocale(locale)
                voices = tts.availableVoices()
                if not voices:
                    continue
                wanted = [v for v in voices if prefer and prefer.lower() in v.name().lower()]
                tts.setVoice((wanted or voices)[0])
                return True
        except Exception:
            pass
        return False

    def _settle(self, prefer: str) -> None:
        """Pick a voice: the pinned one, else a woman's — mira is a she.

        Windows starts on "Microsoft David", who is a man. Nobody asked for
        that; it is only what the machine happened to list first.
        """
        try:
            from PySide6.QtTextToSpeech import QVoice

            voices = self._tts.availableVoices()
            if prefer:
                for voice in voices:
                    if prefer.lower() in voice.name().lower():
                        self._tts.setVoice(voice)
                        return
            for voice in voices:
                if voice.gender() == QVoice.Gender.Female:
                    self._tts.setVoice(voice)
                    return
        except Exception:
            pass

    def _describe(self, engine: str) -> None:
        try:
            self.voice_name = self._tts.voice().name()
            self.locale_name = self._tts.locale().name()
        except Exception:
            pass
        self.name = f"qt/{engine}"
        if self._log:
            self._log(
                f"tts voice: {self.voice_name or '(default)'} "
                f"[{self.locale_name or '?'}]"
                + ("" if self.indonesian else " — no Indonesian voice installed")
            )

    def repick(self, prefer: str) -> str:
        """Change voices without restarting: by gender word or by name.

        "cewe" finds a female voice, "cowo" a male one, anything else is
        matched against the names. Returns the name now speaking, or ""
        when nothing fits — an honest miss, never a silent keep.
        """
        if self._tts is None:
            return ""
        try:
            from PySide6.QtTextToSpeech import QVoice

            want = _normalise_gender(prefer)
            for voice in self._tts.availableVoices():
                if want is not None and voice.gender() == want:
                    self._tts.setVoice(voice)
                    self.voice_name = voice.name()
                    return voice.name()
                if want is None and prefer.lower() in voice.name().lower():
                    self._tts.setVoice(voice)
                    self.voice_name = voice.name()
                    return voice.name()
        except Exception:
            pass
        return ""

    def available(self) -> bool:
        return self._tts is not None

    def speak(self, text: str) -> bool:
        if not text or self._tts is None:
            return False
        try:
            self._tts.stop()
            self._tts.say(text)
            return True
        except Exception as bad:
            if self._log:
                self._log(f"tts failed: {bad}")
            return False

    def stop(self) -> None:
        if self._tts is None:
            return
        try:
            self._tts.stop()
        except Exception:
            pass


def make_speaker(log=None, prefer: str = ""):
    """The best local voice this machine has, or a quiet one that never fails.

    ``prefer`` is a voice name to pin — "Andika", "Gadis" — for a machine that
    has more than one. ``MIRA_TTS=off`` keeps it quiet on purpose: the test
    runner sets it, so a full run does not read thirty sentences out loud at
    whoever is watching.
    """
    if os.environ.get("MIRA_TTS", "").lower() in ("off", "0", "no"):
        return Silent()
    voice = QtVoice(log, prefer or os.environ.get("MIRA_TTS_VOICE", ""))
    return voice if voice.available() else Silent()
