"""Spoken-style commands: one sentence in, one note entry out.

    mira tadi saya beli jelly latte fm 16000
        -> @Pengeluaran gets "[0] jelly latte @Family Mart 16000"

The sentence is parsed with rules rather than a language model: the grammar is
small, the note titles are known up front, and this way it answers instantly,
offline, and always the same way. The voice layer will hand its transcript to
exactly this parser.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher

from .note_manager import NoteManager

WAKE_WORDS = ("mira",)
WAKE_SIMILARITY = 0.7  # only used for speech, never for typed lines
# After "buka", the next words can only be a note, so a rough likeness is
# enough — but only a rough likeness to *one* note. "buka pengeluaran" came
# back as "Open Pungging" once and landed on @Running, which is worse than
# admitting it was not understood: a model gets that sentence instead.
OPEN_SIMILARITY = 0.78
OPEN_MARGIN = 0.06      # how far ahead of the next-best note the winner must be
# Skipped when they come before the wake word: "hi mira", "halo mira".
GREETINGS = {"hi", "hai", "hei", "hey", "halo", "hallo", "hello", "oi", "woi", "ok", "oke"}

# Where an entry goes when the sentence looks like a purchase.
SPENDING_NOTE = "Pengeluaran"
SPENDING_WORDS = {
    "beli", "belanja", "bayar", "jajan", "beliin", "checkout", "top", "topup",
    "isi", "keluar", "pengeluaran", "abis", "habis",
}

# Verbs that ask for a note to be opened instead of written to.
OPEN_WORDS = {
    "buka", "bukakan", "open", "lihat", "liat", "tampilkan", "tampil", "show",
    "pergi", "goto", "masuk", "pindah",
}

# "buat baru @Roblox" makes a note. "buat" alone is ambiguous — it is also the
# preposition "for" ("buat besok...") — so a bare verb only counts when the
# name is written as @Name; otherwise a marker word must follow the verb.
CREATE_WORDS = {"buat", "buatkan", "buatin", "bikin", "bikinin", "create", "add"}
CREATE_MARKERS = {"note", "notenya", "nota", "catatan", "node", "baru", "new"}
# Nothing in this app can be typed with punctuation, so a conjunction is the
# only sentence boundary there is: "buat note javascript *terus* masukan
# penjelasannya" is two requests, and the title is only the first one.
CONJUNCTIONS = {"terus", "lalu", "kemudian", "dan", "serta", "abis", "habis"}

# A sentence that starts with one of these is a question, and questions are
# not for the rules: they go straight to a model, and the answer goes to the
# chat — never into a note.
QUESTION_WORDS = {
    "cari", "carikan", "search", "jelaskan", "apa", "apakah", "siapa",
    "kenapa", "mengapa", "gimana", "bagaimana", "kapan", "dimana", "berapa",
}

# "di note laravel kasi penjelasan" asks a model to write the content itself.
COMPOSE_WORDS = {
    "penjelasan", "jelaskan", "jelasin", "explain", "ringkasan", "rangkuman",
    "rangkum", "deskripsi", "definisi",
}
# Helper verbs swallowed when they only introduced the request.
_COMPOSE_VERBS = {
    "kasi", "kasih", "beri", "berikan", "minta", "tolong", "tulis",
    "tuliskan", "buat", "buatkan", "bikin", "tambah", "tambahkan",
}

# "hapus note @Angga" removes the note; the verb must come first, and the note
# has to be named clearly — deleting is not something to guess about.
DELETE_WORDS = {"hapus", "delete", "remove", "buang"}

# "link note @Angga ke @Family Mart" writes an @mention of the second into the
# first, which is what an edge in the graph is.
LINK_WORDS = {"link", "linkkan", "hubungkan", "sambungkan", "kaitkan"}

# The clock. The app has always known the time — every entry it writes ends
# with one — but nobody had ever told mira, so she said she had no access to
# it. This is answered by the rules, from the machine's own clock: no model,
# no internet, and never wrong.
CLOCK_WORDS = {"jam", "pukul", "waktu", "time", "clock"}
# A sentence that asks to be told something later. It is neither a note nor an
# entry, and reading it as either is how "buat reminder jam 10.35" became a
# note titled after the whole sentence.
REMIND_WORDS = {
    "reminder", "ingetin", "ingatin", "ingatkan", "pengingat", "remind",
    "alarm", "ingatkanku",
}
# "ada meeting apa" asks what is coming up; the reminders themselves are the
# honest answer, and a model asked instead will invent a meeting whole.
AGENDA_WORDS = {"meeting", "jadwal", "agenda", "acara", "janji"}

# Music. "putar" opens it, the marks say it was music and not a note.
PLAY_WORDS = {"putar", "puterin", "play", "setel", "mainkan", "playin"}
MUSIC_MARKS = {"lagu", "musik", "music", "song", "lagunya", "musiknya"}
_NEXT_WORDS = {"next", "skip", "berikutnya"}
_PREV_WORDS = {"previous", "prev", "sebelumnya"}
_PAUSE_WORDS = {"pause", "jeda"}
# With the misspellings the owner actually typed: a download that fails on
# one swapped letter is a download that mostly fails.
_DOWNLOAD_WORDS = {"download", "downloadin", "unduh", "unduhin", "donwload",
                   "donlod", "dowload", "downlod"}
DATE_WORDS = {"tanggal", "date", "hari", "bulan", "tahun", "sekarang", "ini"}
DAY_NAMES = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
MONTH_NAMES = (
    "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus",
    "September", "Oktober", "November", "Desember",
)

# The app itself can be steered by sentences too.
VOICE_THINGS = {"voice", "mic", "mikrofon", "microphone", "suara"}
# What mira says back, as opposed to what she hears. "suara" alone has always
# meant the microphone, so this needs words of its own — and "suara mira" is
# read as this one, since nobody calls their own microphone by her name.
SPEAK_THINGS = {"tts", "ngomong", "bicara", "speaker", "jawaban"}
SPEAK_OWNERS = {"mira", "asisten", "assistant", "lu", "kamu", "lo"}
# Whether a question may be looked up on the web. Off is fully offline again.
WEB_THINGS = {"internet", "web", "online", "browser", "searching"}
OFF_WORDS = {"stop", "off", "mati", "matiin", "matikan", "berhenti", "diam"}
ON_WORDS = {"on", "nyalain", "nyalakan", "hidupkan", "start", "aktifkan"}
SWITCH_WORDS = {"pake", "pakai", "ganti", "gunakan", "switch", "use"}
_SMALL_WORDS = {"small", "kecil", "cepat"}
_LARGE_WORDS = {"turbo", "besar", "akurat", "large"}
# Which voice does the talking. Kept in step with speech.py by ttstest.
_FEMALE_WORDS = {"cewe", "cewek", "perempuan", "wanita", "female", "gadis", "zira"}
_MALE_WORDS = {"cowo", "cowok", "pria", "laki", "male", "david", "mark", "andika"}
_SELF_WORDS = {"gue", "saya", "aku", "gw", "ku"}
# Words that carry no meaning of their own in speech. Left in, "gue siapa sih"
# would have "sih" taken for a name.
PARTICLES = {
    "sih", "dong", "nih", "tuh", "deh", "kok", "ya", "yah", "emang", "memang",
    "kan", "aja", "saja", "coba", "please", "tolong",
}


def read_when(value: str, now: datetime | None = None) -> datetime | None:
    """A time said in the app's own writing, turned into a moment.

    "14.00" is the next 14.00 there is — today if it has not passed, tomorrow
    if it has, because a reminder set for a time already gone is a reminder
    for tomorrow and never for a moment ago. A whole date may be given too:
    "17.08.2026 09.30".
    """
    now = now or datetime.now()
    parts = plain_text(value).split()
    parts = [part for part in parts if part]
    if not parts:
        return None
    tomorrow = any(_normalise(part) in ("besok", "tomorrow") for part in parts)
    date = next((part for part in parts if _DATE_TOKEN.match(part)), "")
    clock = next((part for part in reversed(parts) if _TIME_TOKEN.match(part)), "")
    if not clock:
        return None
    hour, minute = (int(piece) for piece in clock.split("."))
    if hour > 23 or minute > 59:
        return None
    if date:
        day, month, year = (int(piece) for piece in date.split("."))
        try:
            return datetime(year, month, day, hour, minute)
        except ValueError:
            return None
    when = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if tomorrow or when <= now:
        when += timedelta(days=1)
    return when


def _hears_model(spoken: set, shapes: tuple) -> bool:
    """Was one of these ways of hearing a model's name said?

    A glued "ke" is peeled off first: whisper writes "ubah ke qwen" as
    "ubah Kekuen" often enough that the reader switch has to survive it.
    """
    for word in spoken:
        bare = word[2:] if word.startswith("ke") and len(word) > 4 else word
        if word in shapes or bare in shapes:
            return True
    return False


def clock_now(what: str = "both", when: datetime | None = None) -> str:
    """The time, the date, or both — said the way a person would say it."""
    when = when or datetime.now()
    day = DAY_NAMES[when.weekday()]
    date = f"{day} {when.day} {MONTH_NAMES[when.month - 1]} {when.year}"
    clock = when.strftime("%H.%M")
    if what == "time":
        return f"sekarang jam {clock}"
    if what == "date":
        return f"hari ini {date}"
    return f"sekarang jam {clock} {date}"


def plain_text(text: str) -> str:
    """Only what the editor itself accepts: letters, digits, ".", "@", spaces.

    Whisper writes commas and models write hyphens; neither belongs in a note,
    so anything else becomes a space and the spaces are collapsed.
    """
    kept = "".join(
        ch if ch.isalnum() or ch in ".@" or ch.isspace() else " " for ch in text
    )
    return " ".join(kept.split())

# "buat checkbox beli telur di @Roblox" appends "[0] beli telur" there — the
# spoken cousin of typing @checkbox in the editor. Saying any of these words
# is intent enough; the verb in front is optional.
CHECKBOX_WORDS = {"checkbox", "cekbox", "ceklis", "checklist", "todo"}
# Verbs swallowed when they only introduced the checkbox ("tambah checkbox").
_CHECKBOX_VERBS = CREATE_WORDS | {"tambah", "tambahkan", "tambahin"}

# Words that carry no content once the entry is written down.
FILLER = {
    "node", "nodenya", "note", "notenya", "catatan", "halaman", "titik",
    "tadi", "barusan", "baru", "saja", "aja", "saya", "aku", "gue", "gw", "ku",
    "sudah", "udah", "telah", "sama", "dengan", "dari", "di", "ke", "buat",
    "untuk", "yang", "itu", "ini", "harga", "seharga", "sebesar", "total",
    "senilai", "rp", "rupiah", "tolong", "catat", "catet", "note", "noteka",
    "dong", "ya", "nih", "sih",
} | SPENDING_WORDS

MULTIPLIERS = {
    "rb": 1_000, "ribu": 1_000, "k": 1_000,
    "jt": 1_000_000, "juta": 1_000_000, "m": 1_000_000,
}

_AMOUNT = re.compile(
    r"^(\d[\d.,]*)\s*(rb|ribu|k|jt|juta)?$", re.IGNORECASE
)

# Spoken numbers. Whisper writes what it hears, and what it hears is
# "lima puluh ribu" — never "50000". Reading those here means an expense said
# out loud costs nothing to understand: no model, no wait, no bill.
_ONES = {
    "nol": 0, "kosong": 0, "satu": 1, "dua": 2, "tiga": 3, "empat": 4,
    "lima": 5, "enam": 6, "tujuh": 7, "delapan": 8, "sembilan": 9,
    "sepuluh": 10, "sebelas": 11,
}
# "se-" is "one of": seratus is a hundred, seribu is a thousand.
_SHORTHAND = {
    "seratus": ("satu", "ratus"), "seribu": ("satu", "ribu"),
    "sejuta": ("satu", "juta"),
}
_SCALES = {"puluh": 10, "ratus": 100}
_BIG = {"ribu": 1_000, "juta": 1_000_000}
NUMBER_WORDS = (
    set(_ONES) | set(_SHORTHAND) | set(_SCALES) | set(_BIG) | {"belas"}
)


def spoken_amount(tokens: list[str], start: int) -> tuple[int | None, int]:
    """Read a number written out in words. Returns the value and how many
    tokens it took.

    Indonesian counts the way it is spoken: "dua ratus lima puluh ribu" is
    (2*100 + 5*10) * 1000. Nothing is guessed — a run that holds no scale word
    is left alone, so "beli tiga galon" stays three galon and not three rupiah.
    """
    total, group, current, taken, scaled = 0, 0, 0, 0, False
    index = start
    while index < len(tokens):
        word = _normalise(tokens[index])
        if word in _SHORTHAND:
            first, second = _SHORTHAND[word]
            current = _ONES[first]
            word = second
        if word in _ONES:
            if current:
                break      # "lima lima" is not a number, it is two of them
            current = _ONES[word]
        elif word == "belas":
            group += 10 + current
            current = 0
            scaled = True
        elif word in _SCALES:
            # "dua ratus" closes the hundreds and leaves the tens to follow.
            group += (current or 1) * _SCALES[word]
            current = 0
            scaled = True
        elif word in _BIG:
            total += ((group + current) or 1) * _BIG[word]
            group = current = 0
            scaled = True
        else:
            break
        index += 1
        taken = index - start
    value = total + group + current
    if not taken or not scaled or not value:
        return None, 0
    return value, taken
_WORD = re.compile(r"[^\W_]+", re.UNICODE)

# Every entry ends with "14.08.2026 18.30", and a note that holds amounts keeps
# a "total" line at the bottom.
STAMP_FORMAT = "%d.%m.%Y %H.%M"
_ENTRY = re.compile(r"^\s*(?:[-*+]\s+)?\[[01]\]\s*(.*)$")
# The box itself, so a line can be ticked without its words being touched.
TASK_MARK = _TASK_MARK = re.compile(r"\[([01])\]")
_DATE_TOKEN = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
_TIME_TOKEN = re.compile(r"^\d{1,2}\.\d{2}$")
_TOTAL_LINE = re.compile(r"^\s*total\s+\d+\s*$", re.IGNORECASE)


def entry_amount(line: str) -> int | None:
    """The money on an entry line, ignoring the date and any counts in the text."""
    match = _ENTRY.match(line)
    if not match:
        return None
    tokens = match.group(1).split()
    while tokens and (_DATE_TOKEN.match(tokens[-1]) or _TIME_TOKEN.match(tokens[-1])):
        tokens.pop()
    for token in reversed(tokens):
        if token.isdigit():
            return int(token)
    return None


def entry_date(line: str) -> date | None:
    """The day an entry was filed, from the stamp the app itself wrote.

    Every entry ends with "15.08.2026 10.44", so "berapa pengeluaran bulan
    ini" is arithmetic over the note and not a guess. A line without a stamp
    has no date — it was typed by hand, and it is left out of a period rather
    than counted into the wrong one.
    """
    match = _ENTRY.match(line)
    if not match:
        return None
    tokens = match.group(1).split()
    if tokens and _TIME_TOKEN.match(tokens[-1]):
        tokens.pop()
    if not tokens or not _DATE_TOKEN.match(tokens[-1]):
        return None
    try:
        return datetime.strptime(tokens[-1], "%d.%m.%Y").date()
    except ValueError:
        return None


def entry_text(line: str) -> str:
    """What an entry line says, without its box and without its timestamp."""
    match = _ENTRY.match(line)
    if not match:
        return ""
    tokens = match.group(1).split()
    while tokens and (_DATE_TOKEN.match(tokens[-1]) or _TIME_TOKEN.match(tokens[-1])):
        tokens.pop()
    return " ".join(tokens)


def is_entry(line: str) -> bool:
    return _ENTRY.match(line) is not None


def is_ticked(line: str) -> bool:
    match = _TASK_MARK.search(line)
    return bool(match) and match.group(1) == "1"


def total_of(content: str) -> int:
    return sum(
        amount
        for amount in (entry_amount(line) for line in content.splitlines())
        if amount is not None
    )


@dataclass
class Command:
    """What a sentence asked for."""

    target: str                       # title of the note to write into or open
    text: str                         # the entry itself
    mentions: list[str] = field(default_factory=list)
    amount: int | None = None
    sentence: str = ""
    # "write", "open", "create", "checkbox", "ask", "compose", "delete",
    # "link", "voice", "name" or "setting"
    kind: str = "write"

    def line(self, stamp: datetime | None = None) -> str:
        """The Markdown line appended to the note.

        Dots, not slashes or colons: those are the characters a note may hold,
        so the line can still be edited by hand afterwards. The text is washed
        through the same rule — a transcript's commas never reach a note.
        """
        parts = [f"[0] {plain_text(self.text)}".rstrip()]
        parts.extend(f"@{name}" for name in self.mentions)
        if self.amount is not None:
            parts.append(str(self.amount))
        if stamp is not None:
            parts.append(stamp.strftime(STAMP_FORMAT))
        return " ".join(parts)


# Sentences the rules carry out on their own, with no model asked at all.
# Deliberately narrow: the one time the rules were trusted with the doubtful
# traffic they filed "total pengeluaran berapa" as a checkbox. What is left
# here is the traffic where nothing was guessed — the note is named with a
# literal @, the sentence holds one request and not two, and none of these
# kinds can destroy anything by being wrong.
# "write" is deliberately not in here. It is the rules' catch-all: a sentence
# they do not recognise becomes an entry whose text is the sentence itself, so
# every word is "accounted for" and the check below would wave it through.
# That is how "ganti nama @Project jadi Project Website" got filed as
# "[0] ganti nama jadi Website" instead of renaming anything. A kind only
# belongs here when a verb the rules know put it there.
INSTANT_KINDS = {"open", "create", "checkbox", "link"}


# Answers to "maksud kamu buat?". "ok" is left out on purpose: it is already a
# greeting, and greetings are stripped before a sentence is even read.
YES_WORDS = {"ya", "iya", "yes", "yoi", "yup", "betul", "bener", "benar", "lanjut"}
NO_WORDS = {"tidak", "gak", "ga", "nggak", "engga", "bukan", "no", "batal"}
# Every verb a sentence may start with. A first word that is one slip away
# from one of these is worth asking about instead of throwing away.
_VERBS = (
    CREATE_WORDS | DELETE_WORDS | OPEN_WORDS | LINK_WORDS | CHECKBOX_WORDS
    | {"ingetin", "ingatkan", "reminder", "catat", "tulis", "ganti", "centang"}
)
NEAR_VERB = 0.75      # "buar" is 0.86 of "buat"; "bagus" is 0.4 of it


def answered_yes(sentence: str) -> bool | None:
    """Is this whole sentence a yes, a no, or something else entirely?"""
    body = strip_wake_word(sentence, heard=True)
    words = [_normalise(word) for word in (body or sentence).split()]
    words = [word for word in words if word and word not in PARTICLES] or words
    if len(words) > 2:
        return None
    if any(word in YES_WORDS for word in words):
        return True
    if any(word in NO_WORDS for word in words):
        return False
    return None


def near_verb(sentence: str) -> tuple[str, str] | None:
    """A first word that is nearly a verb: what was typed, and what it fits.

    "buar reminder besok" is not a command and never will be, but it is one
    letter from being one. Guessing would be wrong — a note could be written
    that nobody asked for — so the sentence comes back as a question instead.
    """
    body = strip_wake_word(sentence, heard=True) or sentence
    words = body.split()
    if not words:
        return None
    first = _normalise(words[0])
    if not first or first in _VERBS:
        return None
    def shared(verb: str) -> int:
        """How far the two words agree before they part."""
        together = 0
        for mine, theirs in zip(first, verb):
            if mine != theirs:
                break
            together += 1
        return together

    # "buar" is exactly as close to "buat" as it is to "buka" by ratio alone,
    # and the one that agrees for longer before it parts is the one that was
    # meant. Sorted, so the same word always gets the same answer.
    best, score, prefix = "", 0.0, -1
    for verb in sorted(_VERBS):
        ratio = SequenceMatcher(None, first, verb).ratio()
        together = shared(verb)
        if (ratio, together) > (score, prefix):
            best, score, prefix = verb, ratio, together
    if score < NEAR_VERB:
        return None
    return words[0], best


def is_instant(command: Command | None, sentence: str) -> bool:
    """Can this be carried out without asking a model?

    Every "no" here costs a Claude call and a second or two; every wrong "yes"
    costs a wrong note. The bar is set for the second one.
    """
    if command is None or not command.target:
        return False
    body = strip_wake_word(sentence, heard=True) or sentence
    words = {_normalise(word) for word in body.split()}
    if command.kind == "write":
        # The catch-all kind, with one exception it cannot get wrong: money.
        # "beli coffee sb 50 ribu" carries a spending word and a number, and
        # that is a purchase in any wording. "ganti nama @Project jadi X" has
        # neither, so it still goes to the planner.
        if command.amount is None or not words & SPENDING_WORDS:
            return False
    elif command.kind not in INSTANT_KINDS:
        return False
    if words & CONJUNCTIONS or words & COMPOSE_WORDS:
        # "buat note X terus isi penjelasannya" is two requests, and the second
        # one needs a model to write it. Both halves belong to the planner.
        return False
    if (
        command.kind != "write"
        and f"@{command.target}".lower() not in body.lower()
    ):
        # Matched by ear rather than named. A near-miss belongs to the planner,
        # which can see the notes and ask when two of them fit. A purchase is
        # spared this: nobody says "@" out loud, and an entry in the wrong note
        # is one line to take back — a wrong note deleted is not.
        return False
    return _covered(command, body)


# The words a command is allowed to leave behind: what asked for it, and what
# carries no content of its own.
_SPARE = (
    FILLER | PARTICLES | GREETINGS | CONJUNCTIONS | OPEN_WORDS | CREATE_WORDS
    | CREATE_MARKERS | CHECKBOX_WORDS | _CHECKBOX_VERBS | LINK_WORDS
    | set(MULTIPLIERS) | NUMBER_WORDS
)


def _covered(command: Command, body: str) -> bool:
    """Is every word of the sentence accounted for by what was parsed?

    "open @Pengeluaran tadi beli jelly latte 16.000" parses as an open, and the
    purchase in its tail is quietly dropped — it happened, and the entry was
    lost. So a command only runs without a model when nothing in the sentence
    was left over: the words are the note, the entry, or the ask itself.
    """
    held = " ".join([command.target, command.text, " ".join(command.mentions),
                     str(command.amount or "")])
    used = {_normalise(word) for word in held.split()}
    used |= {word.replace(".", "").replace(",", "") for word in held.split()}
    for word in body.split():
        plain = _normalise(word.lstrip("@"))
        if not plain or plain in used or plain in _SPARE:
            continue
        if word.replace(".", "").replace(",", "") in used:
            continue      # "16.000" is the amount 16000
        if plain.isdigit() and command.amount is not None:
            continue      # "50" of "50 ribu": the amount reads it, not the text
        return False
    return True


def strip_wake_word(sentence: str, heard: bool = False) -> str | None:
    """Return the sentence without its wake word, or None if it has none.

    ``heard`` loosens the match for speech, where "mira tadi" easily comes back
    as "Mirata" or "Myra". Typed commands stay strict so an ordinary line that
    happens to start with a similar word is never swallowed.
    """
    words = sentence.strip().split()
    while words and _normalise(words[0]) in GREETINGS:
        words = words[1:]  # "hi mira ..." is still addressed to mira
    if not words:
        return None
    first = _normalise(words[0])
    rest = words[1:]

    for wake in WAKE_WORDS:
        if first == wake:
            return " ".join(rest)
        if not heard or not first.startswith(wake[0]):
            # Sharing the first letter keeps common words like "minta" out.
            continue
        if SequenceMatcher(None, first, wake).ratio() >= WAKE_SIMILARITY:
            return " ".join(rest)
        head, tail = first[: len(wake)], first[len(wake):]
        if SequenceMatcher(None, head, wake).ratio() >= WAKE_SIMILARITY:
            # "mirata saya ..." is "mira" with the next word glued on; a scrap
            # of two or three letters is transcription noise, not a word.
            return " ".join(([tail] if len(tail) >= 4 else []) + rest)
    return None


def _normalise(word: str) -> str:
    plain = unicodedata.normalize("NFKD", word.lower())
    return "".join(ch for ch in plain if ch.isalnum())


# Clitics that ride on the end of an Indonesian word without changing which
# word it is: "penjelasannya" is still "penjelasan".
_CLITICS = ("nya", "ku", "mu")


def _root(word: str) -> str:
    """The word without its clitic, when dropping one still leaves a word."""
    key = _normalise(word)
    for clitic in _CLITICS:
        if key.endswith(clitic) and len(key) - len(clitic) >= 4:
            return key[: -len(clitic)]
    return key


# Letters that sound the same in Indonesian, so a note called "Project" is
# still found when it comes back as "projek" or "proyek".
_SOUNDS = str.maketrans({"c": "k", "q": "k", "y": "i", "j": "i", "v": "f", "z": "s"})


def _phonetic(word: str) -> str:
    key = _normalise(word).replace("ph", "f").replace("x", "ks")
    key = key.translate(_SOUNDS)
    collapsed = []
    for letter in key:
        if not collapsed or collapsed[-1] != letter:
            collapsed.append(letter)  # "angga" and "anga" are one word
    key = "".join(collapsed)
    if key.endswith("kt"):
        key = key[:-1]  # project / produkt / kontakt
    return key


def _is_money(value: int, has_unit: bool, last: bool) -> bool:
    """Is this number a price, or part of what was bought?

    "beli kopi 250 ml 12000": the 250 belongs to the text, the 12000 does not.
    A price either carries a unit ("16 ribu"), is at least a thousand, or ends
    the sentence ("beli permen 500").
    """
    return has_unit or value >= 1000 or last


def _read_amount(token: str, following: str | None) -> int | None:
    if _TIME_TOKEN.match(token):
        # "10.35" is a clock, not 1035 rupiah. Money in this app is written
        # 10.000 or 16250 — the tail after a dot is three digits or none, and
        # exactly two means somebody said a time. Reading it as money is how
        # "buat reminder jam 10.35" ended up as an entry in @Pengeluaran.
        return None
    match = _AMOUNT.match(token)
    if not match:
        return None
    digits = match.group(1).replace(".", "").replace(",", "")
    if not digits.isdigit():
        return None
    value = int(digits)
    unit = (match.group(2) or "").lower()
    if not unit and following:
        candidate = _normalise(following)
        if candidate in MULTIPLIERS:
            unit = candidate
    if unit:
        value *= MULTIPLIERS[unit]
    return value


class CommandParser:
    """Turns a sentence into a :class:`Command` using the notes that exist."""

    FUZZY_PHRASE = 0.86   # "family mard" still finds "Family Mart"
    FUZZY_WORD = 0.92     # a single word has to be a much closer match
    # Speech is noisier than typing, so heard sentences get more slack.
    FUZZY_PHRASE_HEARD = 0.78
    FUZZY_WORD_HEARD = 0.84

    def __init__(self, notes: NoteManager):
        self.notes = notes

    # ------------------------------------------------------------ aliases

    def _aliases(self) -> dict[str, str]:
        """Short forms that may stand in for a title, e.g. "fm" -> Family Mart."""
        aliases: dict[str, str] = {}
        for title in self.notes.titles():
            words = _WORD.findall(title)
            if not words:
                continue
            aliases.setdefault(_normalise(title), title)
            aliases.setdefault(_phonetic(title), title)
            if len(words) > 1:
                initials = "".join(word[0] for word in words).lower()
                aliases.setdefault(initials, title)
        return aliases

    # ------------------------------------------------------------- parsing

    def parse(
        self,
        sentence: str,
        fallback_note: str | None = None,
        heard: bool = False,
        needs_wake_word: bool = True,
    ) -> Command | None:
        """Read one sentence. ``needs_wake_word`` is False in a reply, where
        "mira" was already said in the sentence before."""
        body = strip_wake_word(sentence, heard=heard)
        if body is None:
            if needs_wake_word:
                return None
            body = sentence.strip()
        if not body:
            return None

        tokens = body.split()
        words = [_normalise(token) for token in tokens]

        special = self._app_request(tokens, words, sentence)
        if special is not None:
            return special

        wanted = self._create_request(tokens)
        if wanted is not None:
            title, follows = wanted
            return Command(target=title, text=follows, sentence=sentence, kind="create")

        if self._is_question(tokens, words, body):
            # "total pengeluaran berapa" is a question wherever the question
            # word sits. Reading it as an instruction is how "[0] berapa" was
            # born, so anything that asks goes to a model instead.
            return Command(target="", text=body, sentence=sentence, kind="ask")

        aliases = self._aliases()
        titles = self.notes.titles()

        phrase_threshold = self.FUZZY_PHRASE_HEARD if heard else self.FUZZY_PHRASE
        word_threshold = self.FUZZY_WORD_HEARD if heard else self.FUZZY_WORD

        if words and words[0] in DELETE_WORDS:
            # Either the note is named clearly, or nothing is deleted at all.
            named = self._delete_request(tokens, aliases, titles, heard)
            if named is None:
                return None
            return Command(target=named, text="", sentence=sentence, kind="delete")

        mentions: list[str] = []
        leftovers: list[str] = []
        amount: int | None = None
        explicit_target: str | None = None
        wants_open = False
        wants_checkbox = False
        wants_link = False
        wants_compose = False

        index = 0
        aims_at_target = False  # set by "di" / "ke" right before a note name
        while index < len(tokens):
            token = tokens[index]

            if _normalise(token) in OPEN_WORDS:
                wants_open = True
                index += 1
                continue

            if _normalise(token) in CHECKBOX_WORDS:
                wants_checkbox = True
                if leftovers and _normalise(leftovers[-1]) in _CHECKBOX_VERBS:
                    leftovers.pop()  # "buatkan checkbox": the verb said nothing
                index += 1
                continue

            if _normalise(token) in LINK_WORDS:
                wants_link = True
                index += 1
                continue

            if _root(token) in COMPOSE_WORDS:
                wants_compose = True
                if leftovers and _normalise(leftovers[-1]) in _COMPOSE_VERBS:
                    leftovers.pop()  # "kasi penjelasan": kasi carries nothing
                index += 1
                continue

            if _normalise(token) in ("di", "ke") and index + 1 < len(tokens):
                aims_at_target = True
                index += 1
                continue

            # "@Judul" spoken or typed verbatim wins over everything else
            if token.startswith("@"):
                resolved = self._match([token[1:]], aliases, titles, word_threshold)
                if resolved:
                    self._add(mentions, resolved)
                    index += 1
                    continue

            following = tokens[index + 1] if index + 1 < len(tokens) else None
            value = _read_amount(token, following)
            has_unit = bool(following and _normalise(following) in MULTIPLIERS)
            if value is not None and _is_money(value, has_unit, last=following is None):
                amount = value
                index += 2 if has_unit else 1
                continue

            # The same number said out loud: "lima puluh ribu".
            said, taken = spoken_amount(tokens, index)
            if said is not None and _is_money(said, said >= 1000, last=False):
                amount = said
                index += taken
                continue

            # longest run of words that names a note
            matched = None
            for size in (4, 3, 2, 1):
                if index + size > len(tokens):
                    continue
                threshold = phrase_threshold if size > 1 else word_threshold
                matched = self._match(tokens[index:index + size], aliases, titles, threshold)
                if matched:
                    if aims_at_target and explicit_target is None:
                        explicit_target = matched
                    else:
                        self._add(mentions, matched)
                    aims_at_target = False
                    index += size
                    break
            if matched:
                continue

            aims_at_target = False
            if _normalise(token) not in FILLER:
                leftovers.append(token)
            index += 1

        if wants_link:
            # "link @Angga ke @Family Mart": an @mention of the second is
            # written into the first — that is what an edge is.
            into = mentions[0] if mentions else None
            other = explicit_target or (mentions[1] if len(mentions) > 1 else None)
            if not into or not other or into == other:
                return None
            return Command(
                target=into, text="", mentions=[other], sentence=sentence, kind="link"
            )

        if wants_compose:
            # The model writes the content; the rules only decide where.
            target = explicit_target or (mentions[0] if mentions else fallback_note)
            if not target:
                return None
            return Command(target=target, text=body, sentence=sentence, kind="compose")

        if wants_open:
            destination = explicit_target or (mentions[0] if mentions else None)
            if destination is not None and (amount is not None or leftovers):
                # "open @pengeluaran beli kopi 16000" both moves and writes.
                # Filing the entry opens the note anyway, so the open verb
                # only tells us where the entry goes.
                explicit_target = destination
            else:
                # "mira buka @Badar" only moves; it never writes anything.
                if destination is None and leftovers:
                    # After "buka", whatever follows is meant to be a note
                    # name, so a rough likeness is enough.
                    destination = self._closest_of(
                        leftovers, aliases, titles, OPEN_SIMILARITY
                    )
                if destination is None:
                    return None
                return Command(
                    target=destination, text="", sentence=sentence, kind="open"
                )

        if wants_checkbox:
            # The box goes where it was aimed, or into the open note. Never to
            # a guessed note: an empty checkbox in the wrong place is invisible.
            target = explicit_target or (mentions[0] if mentions else fallback_note)
            if not target:
                return None
            return Command(
                target=target,
                text=" ".join(leftovers).strip(),
                mentions=[name for name in mentions if name != target],
                amount=amount,
                sentence=sentence,
                kind="checkbox",
            )

        if heard and amount is None and not mentions and explicit_target is None:
            # Nothing recognisable was said. With the microphone always on,
            # writing a stray sentence into the open note does more harm than
            # admitting it was not understood.
            return None

        text = " ".join(leftovers).strip()
        target = explicit_target or self._guess_target(body, amount, mentions, fallback_note)
        if not target:
            return None
        mentions = [name for name in mentions if name != target]
        return Command(
            target=target, text=text, mentions=mentions, amount=amount, sentence=sentence
        )

    @staticmethod
    def _is_question(tokens: list[str], words: list[str], body: str) -> bool:
        """Is this asking rather than telling?

        A question word anywhere is enough — a question mark cannot be typed
        in this app, so the words are all there is to go by. Sentences that
        open with a doing verb are spared: "buat checkbox berapa galon" is an
        instruction that happens to contain "berapa".
        """
        if not words:
            return False
        doing = (
            CREATE_WORDS | DELETE_WORDS | LINK_WORDS | CHECKBOX_WORDS
            | OPEN_WORDS | _COMPOSE_VERBS
        )
        if words[0] in doing:
            return False
        if any(word in QUESTION_WORDS for word in words):
            return True
        # "total pengeluaran" on its own reads as a request for the number.
        return words[0] == "total" and len(tokens) > 1

    @staticmethod
    def _name_request(tokens: list[str], words: list[str]) -> tuple[str, str] | None:
        """Is this about the person's name — and is it telling or asking?

        "nama gue siapa" and "namaku Angga" have the same shape; what tells
        them apart is whether anything is left over once the question words
        are taken out. Getting this wrong is how "siapa" ends up saved as
        someone's name.
        """
        if not ({"nama", "namaku", "namanya", "panggil", "panggilan"} & set(words)):
            return None
        if not (set(words) & _SELF_WORDS or "namaku" in words):
            return None
        leading = {
            "nama", "namaku", "namanya", "panggil", "panggilan", "ingat",
            "inget", "remember", "masih", "kamu", "lu", "kau", "mira",
            "itu", "adalah", "is", "my", "name",
        } | _SELF_WORDS | PARTICLES
        rest = [
            token for token, word in zip(tokens, words)
            if word not in leading and word not in QUESTION_WORDS
        ]
        name = plain_text(" ".join(rest))
        return ("write", name) if name else ("read", "")

    def _app_request(
        self, tokens: list[str], words: list[str], sentence: str
    ) -> Command | None:
        """Sentences that steer the app itself: the microphone, the models,
        and what mira should call the person talking to her."""
        if not tokens:
            return None

        asked = self._name_request(tokens, words)
        if asked is not None:
            what, name = asked
            if what == "read":
                return Command(target="", text="name", sentence=sentence, kind="recall")
            return Command(target="", text=name, sentence=sentence, kind="name")

        spoken = set(words)
        # What is waiting to be said, asked for by name: answered from the
        # list itself, never from a model that would invent a meeting.
        if spoken & QUESTION_WORDS and spoken & (REMIND_WORDS | AGENDA_WORDS):
            return Command(target="", text="", sentence=sentence, kind="agenda")

        # Music, before anything can mistake a song for a note. "putar lagu X"
        # carries the query in target; the bare controls carry none.
        # Renaming comes first: "rename lagu X jadi apa aja" holds a question
        # word without being a question.
        renaming = bool(words) and words[0] in ("rename", "ganti")
        if spoken & QUESTION_WORDS and spoken & MUSIC_MARKS and not renaming:
            return Command(target="", text="list", sentence=sentence, kind="music")
        if words and words[0] in PLAY_WORDS:
            rest = [
                token for token, word in zip(tokens[1:], words[1:])
                if word not in MUSIC_MARKS and word not in FILLER
                and word not in PARTICLES
            ]
            return Command(target=plain_text(" ".join(rest)), text="play",
                           sentence=sentence, kind="music")
        if spoken & _PAUSE_WORDS and len(words) <= 3:
            return Command(target="", text="pause", sentence=sentence, kind="music")
        if "resume" in spoken or (spoken & {"lanjut", "lanjutin"} and spoken & MUSIC_MARKS):
            return Command(target="", text="resume", sentence=sentence, kind="music")
        if spoken & _NEXT_WORDS and (spoken & MUSIC_MARKS or len(words) <= 2):
            return Command(target="", text="next", sentence=sentence, kind="music")
        if spoken & _PREV_WORDS and (spoken & MUSIC_MARKS or len(words) <= 2):
            return Command(target="", text="previous", sentence=sentence, kind="music")
        if spoken & OFF_WORDS and spoken & MUSIC_MARKS:
            return Command(target="", text="stop", sentence=sentence, kind="music")
        # "rename happy jadi happy skinnyfabs" — the song, then its new name.
        if words and words[0] in ("rename", "ganti") and spoken & MUSIC_MARKS:
            body = [
                token for token, word in zip(tokens[1:], words[1:])
                if word not in MUSIC_MARKS and word not in ("nama", "namanya")
            ]
            joined = " ".join(body)
            for splitter in (" jadi ", " ke ", " menjadi "):
                if splitter in f" {joined} ":
                    old, _, fresh = joined.partition(splitter.strip())
                    return Command(
                        target=f"{plain_text(old).strip()}|{plain_text(fresh).strip()}",
                        text="rename", sentence=sentence, kind="music",
                    )

        linked = next(
            (token.rstrip(".") for token in tokens
             if token.lower().startswith(("http://", "https://"))), "")
        if spoken & _DOWNLOAD_WORDS and (
            spoken & MUSIC_MARKS or "clipboard" in spoken or linked
        ):
            # The link rides in target when the sentence carries one; the
            # clipboard stays the fallback for a link that was only copied.
            return Command(target=linked, text="download", sentence=sentence,
                           kind="music")

        # "ingetin jam 10.35 meeting onelito" — before anything else, because
        # every other reading of it writes something nobody asked for. But
        # only when it really is one: "open @reminder" merely says the word,
        # and hijacking that is how "open nya" became a reminder for 11.21.
        if spoken & REMIND_WORDS and not spoken & QUESTION_WORDS:
            has_clock = any(_TIME_TOKEN.match(token) for token in tokens)
            asks_for_one = words[0] in (CREATE_WORDS | REMIND_WORDS)
            if has_clock or asks_for_one:
                return self._remind_request(tokens, words, sentence)

        # "jam berapa sekarang" — the machine's own clock, before anything is
        # asked of a model that has none.
        if spoken & CLOCK_WORDS and not spoken & (CREATE_WORDS | DELETE_WORDS):
            wants_date = bool(spoken & {"tanggal", "hari", "bulan", "tahun"})
            return Command(target="", text="both" if wants_date else "time",
                           sentence=sentence, kind="clock")
        if spoken & {"tanggal", "date"} and not spoken & (CREATE_WORDS | DELETE_WORDS):
            return Command(target="", text="date", sentence=sentence, kind="clock")

        if spoken & SWITCH_WORDS or {"ubah", "ganti"} & spoken:
            # The model names as the microphone actually delivers them:
            # "ubah Kekuen" is "ubah ke qwen" glued together, "clot" is claude.
            if _hears_model(spoken, ("claude", "klaud", "klot", "clot", "cloud")):
                return Command(target="", text="reader claude", sentence=sentence, kind="setting")
            if _hears_model(spoken, ("qwen", "kuen", "kwen", "quen", "kekuen", "kequen")):
                return Command(target="", text="reader qwen", sentence=sentence, kind="setting")
            if "auto" in spoken:
                return Command(target="", text="reader auto", sentence=sentence, kind="setting")
            if spoken & ({"whisper"} | VOICE_THINGS):
                if spoken & _SMALL_WORDS:
                    return Command(target="", text="whisper small", sentence=sentence, kind="setting")
                if spoken & _LARGE_WORDS:
                    return Command(
                        target="", text="whisper large-v3-turbo", sentence=sentence, kind="setting"
                    )
                # "ganti suara ke cewe" — which voice does the talking. The
                # gender word or the name rides along in the setting.
                wanted = spoken & (_FEMALE_WORDS | _MALE_WORDS)
                if wanted:
                    return Command(target="", text=f"tts {sorted(wanted)[0]}",
                                   sentence=sentence, kind="setting")

        if spoken & WEB_THINGS and spoken & (OFF_WORDS | ON_WORDS):
            want = "off" if spoken & OFF_WORDS else "on"
            return Command(target="", text=f"web {want}", sentence=sentence,
                           kind="setting")

        # "matiin suara mira" is her voice; "matiin suara" on its own is the
        # microphone, the way it has always been.
        hers = spoken & SPEAK_THINGS or (spoken & VOICE_THINGS and spoken & SPEAK_OWNERS)
        if hers:
            if spoken & OFF_WORDS:
                return Command(target="", text="off", sentence=sentence, kind="speak")
            if spoken & ON_WORDS:
                return Command(target="", text="on", sentence=sentence, kind="speak")
            if spoken & VOICE_THINGS and "mic" in spoken:
                return Command(target="", text="mic", sentence=sentence, kind="speak")
        if spoken & VOICE_THINGS:
            if spoken & OFF_WORDS:
                return Command(target="", text="off", sentence=sentence, kind="voice")
            if spoken & ON_WORDS:
                return Command(target="", text="on", sentence=sentence, kind="voice")
        return None

    @staticmethod
    def _remind_request(tokens: list[str], words: list[str], sentence: str) -> Command:
        """"ingetin jam 10.35 meeting onelito" pulled apart.

        ``target`` carries the clock as it was written, ``text`` what is to be
        said then, and ``mentions`` a note asked for by name: "buat @reminder
        jam 11.21 ..." wrote an @ on purpose, and @ has always meant a note in
        this app — so that one gets the note *and* the alarm. A reminder with
        no time comes back with an empty target, and the app asks for the hour
        rather than writing anything.
        """
        when: list[str] = []
        said: list[str] = []
        wants_note: list[str] = []
        for token, word in zip(tokens, words):
            if _TIME_TOKEN.match(token) or _DATE_TOKEN.match(token):
                when.append(token)
                continue
            if word in ("besok", "tomorrow"):
                when.append(word)
                continue
            if token.startswith("@"):
                wants_note.append(plain_text(token[1:]).strip())
                continue
            if (
                word in REMIND_WORDS or word in CLOCK_WORDS
                or word in CREATE_WORDS or word in CREATE_MARKERS
                or word in FILLER or word in PARTICLES
                or word in ("ada", "nanti")
            ):
                continue
            said.append(token)
        return Command(
            target=" ".join(when), text=plain_text(" ".join(said)),
            mentions=[name for name in wants_note if name],
            sentence=sentence, kind="remind",
        )

    def _delete_request(
        self, tokens: list[str], aliases: dict[str, str], titles: list[str], heard: bool
    ) -> str | None:
        """The note "hapus ..." points at, or None when it is not clear."""
        rest = [token for token in tokens[1:] if _normalise(token) not in CREATE_MARKERS]
        if not rest:
            return None
        best, score = self._score([word.lstrip("@") for word in rest], aliases, titles)
        threshold = self.FUZZY_WORD_HEARD if heard else self.FUZZY_WORD
        return best if best and score >= threshold else None

    def _create_request(self, tokens: list[str]) -> tuple[str, str] | None:
        """What "buat baru @X" / "bikin note X terus ..." asked for.

        Returns the title and whatever was asked *after* it, or None when this
        is not a create at all. The title is "" for "buat note baru" with no
        name: that is the add-new button said out loud.
        """
        if not tokens or _normalise(tokens[0]) not in CREATE_WORDS:
            return None
        rest = list(tokens[1:])
        marked = False
        while rest and _normalise(rest[0]) in CREATE_MARKERS:
            marked = True
            rest.pop(0)
        if not rest:
            return ("", "") if marked else None

        # A second request after a conjunction ends the title — but only when
        # it really is a second request. "buat note Tom dan Jerry" is a name.
        follows = ""
        for index, word in enumerate(rest):
            if _normalise(word) not in CONJUNCTIONS:
                continue
            tail = rest[index + 1:]
            if any(_root(part) in COMPOSE_WORDS for part in tail):
                rest, follows = rest[:index], " ".join(tail)
            break
        if not rest:
            return ("", follows) if marked else None
        if _normalise(rest[0]) in CHECKBOX_WORDS:
            return None  # "buat baru checkbox" wants a box, not a note named so
        if not marked:
            if not rest[0].startswith("@"):
                return None  # "buat besok ..." means "for tomorrow", not a note
            if len(rest) > 1 and self.notes.name_for_title(rest[0][1:]) is not None:
                # "buat @Angga besok meeting" talks *about* an existing note;
                # only "buat baru @Angga ..." would insist on making one.
                return None
        title = plain_text(" ".join(word.lstrip("@") for word in rest))
        if title:
            return title, follows
        return ("", follows) if marked else None

    def _guess_target(
        self,
        body: str,
        amount: int | None,
        mentions: list[str],
        fallback_note: str | None,
    ) -> str | None:
        words = {_normalise(word) for word in body.split()}
        if amount is not None or words & SPENDING_WORDS:
            return SPENDING_NOTE
        if mentions:
            # "tadi gue meeting onelito koi" belongs under @Meeting, with
            # @Onelito Koi linked from it.
            return mentions[0]
        return fallback_note

    @staticmethod
    def _add(mentions: list[str], title: str) -> None:
        if title not in mentions:
            mentions.append(title)

    def _score(
        self, words: list[str], aliases: dict[str, str], titles: list[str]
    ) -> tuple[str | None, float]:
        """Closest note to these words, by spelling or by sound."""
        phrase = _normalise("".join(words))
        if not phrase:
            return None, 0.0
        if phrase in aliases:
            return aliases[phrase], 1.0
        sounded = _phonetic("".join(words))
        if sounded in aliases:
            return aliases[sounded], 1.0
        best, score = None, 0.0
        for title in titles:
            ratio = max(
                SequenceMatcher(None, phrase, _normalise(title)).ratio(),
                SequenceMatcher(None, sounded, _phonetic(title)).ratio(),
            )
            if ratio > score:
                best, score = title, ratio
        return best, score

    def _match(
        self, words: list[str], aliases: dict[str, str], titles: list[str], threshold: float
    ) -> str | None:
        best, score = self._score(words, aliases, titles)
        return best if score >= threshold else None

    def _closest_of(
        self,
        words: list[str],
        aliases: dict[str, str],
        titles: list[str],
        threshold: float,
    ) -> str | None:
        """Best note named by any run of these words, if one clearly stands out."""
        scores: dict[str, float] = {}
        for size in (3, 2, 1):
            for start in range(len(words) - size + 1):
                candidate, ratio = self._score(words[start:start + size], aliases, titles)
                if candidate:
                    scores[candidate] = max(scores.get(candidate, 0.0), ratio)
        if not scores:
            return None
        ranked = sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
        best, score = ranked[0]
        if score < threshold:
            return None
        if len(ranked) > 1 and score - ranked[1][1] < OPEN_MARGIN:
            return None  # two notes sound alike: guessing picks the wrong one
        return best

    # ------------------------------------------------------------- writing

    def apply(self, command: Command) -> str | None:
        """Append the entry to its note, creating the note if needed.

        Returns the note's file name, or None when it could not be written.
        """
        name = self.notes.name_for_title(command.target)
        if name is None:
            name = self.notes.create(command.target)
            if name is None:
                return None

        # A checkbox is the editor's @checkbox said out loud: a bare box to
        # tick later, so it carries no timestamp the way an entry does.
        stamp = None if command.kind == "checkbox" else datetime.now()
        entry = command.line(stamp)
        if entry == "[0]":
            entry = "[0] "  # room to type into, like @checkbox leaves behind
        if not self.append_line(name, entry):
            return None
        return name

    def append_line(self, name: str, line: str) -> bool:
        """Append one line to a note, keeping the total at the bottom true."""
        content = self.notes.content(name)
        if not content.strip():
            content = f"@{self.notes.title_of(name)}\n"
        # The old total is dropped and written again once the line is in, so
        # it always matches the lines above it.
        kept = [old for old in content.splitlines() if not _TOTAL_LINE.match(old)]
        body = "\n".join(kept).rstrip("\n")
        # A note that is still only its title gets a blank line first: the
        # title is a heading, and nothing should be glued underneath it.
        written = [old for old in body.splitlines() if old.strip()]
        bare = len(written) == 1 and written[0].lstrip().startswith("@")
        body = f"{body}\n\n{line}" if bare else f"{body}\n{line}"
        total = total_of(body)
        if total:
            body = f"{body}\n\ntotal {total}"
        return self.notes.save(name, body + "\n")
