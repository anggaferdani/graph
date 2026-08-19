"""Turning a model's answer into a :class:`~app.commands.Command`.

Both readers — the local model in :mod:`app.brain` and Claude in
:mod:`app.cloud` — answer with the same small JSON object. This is where that
answer is checked before it is allowed to touch a note: a title that does not
exist is dropped, and a title nobody actually said is not opened. A model that
guesses well is still guessing, and a wrong note is worse than no answer.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from .commands import Command, SPENDING_NOTE, _normalise, _phonetic

# A note counts as named when a run of words sounds close enough to it. This is
# looser than the rules dare to be on their own, because here a model has
# already said which note it means; this only checks it was not made up.
SOUNDS_LIKE = 0.55
SHORTEST_FUZZY = 4   # two- and three-letter titles resemble far too much
_WORD_COUNT = re.compile(r"[^\W_]+", re.UNICODE)

# Without a note, an amount or a mention to anchor it, only these words make a
# sentence worth writing down.
WRITE_WORDS = {
    "tulis", "tuliskan", "catat", "catet", "catatan", "ingetin", "ingatkan",
    "ingat", "note", "simpan", "tambah", "tambahin", "todo",
}

# The shape both models are asked to answer in, so the guards below always know
# what they are looking at.
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "heard": {
            "type": "string",
            "description": (
                "The sentence as it was most likely meant, with mis-heard note "
                "names spelled the way they appear in the note list."
            ),
        },
        "action": {"type": "string", "enum": ["write", "open", "none"]},
        "note": {
            "type": "string",
            "description": "Exact title of the note to write into or open, or \"\".",
        },
        "text": {"type": "string", "description": "What to write, without the amount."},
        "mentions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Exact titles of other notes this entry links to.",
        },
        "amount": {
            "anyOf": [{"type": "integer"}, {"type": "null"}],
            "description": "Money in the sentence, in rupiah, or null.",
        },
    },
    "required": ["heard", "action", "note", "text", "mentions", "amount"],
    "additionalProperties": False,
}


def known_title(notes, name) -> str | None:
    """Only titles that really exist may come back from a model."""
    if not isinstance(name, str) or not name.strip():
        return None
    note = notes.name_for_title(name.strip())
    return notes.title_of(note) if note else None


def grounded(title: str, *sentences: str) -> bool:
    """Was this note actually named in one of these sentences, however it sounded?

    Either the title is in there plainly — which is how a name the model has
    corrected is recognised — or some run of words still sounds like it, which
    is how the mis-heard original is recognised. A note that is in neither was
    never mentioned, and the model is not allowed to act on it.
    """
    sounded = _phonetic(title)
    for sentence in sentences:
        if not sentence:
            continue
        if sounded in _phonetic(sentence) or _normalise(title) in _normalise(sentence):
            return True
    if len(sounded) < SHORTEST_FUZZY:
        return False
    words = " ".join(sentences).split()
    span = min(len(_WORD_COUNT.findall(title)) + 1, 4)
    for size in range(1, span + 1):
        for start in range(len(words) - size + 1):
            run = _phonetic("".join(words[start:start + size]))
            if run and SequenceMatcher(None, run, sounded).ratio() >= SOUNDS_LIKE:
                return True
    return False


def shape(
    raw,
    notes,
    sentence: str,
    fallback_note: str | None = None,
    spoken: str | None = None,
) -> Command | None:
    """One model answer in, one Command out, or None when it may not be trusted.

    ``spoken`` is the model's own reading of the sentence. A note counts as
    named if it appears in either that reading or the words as they were heard,
    which is how a mis-heard title can still be corrected without opening the
    door to notes nobody mentioned.
    """
    if not isinstance(raw, dict):
        return None

    action = str(raw.get("action") or "none").lower()
    if action not in ("write", "open"):
        return None

    said = (sentence, spoken or "")
    named = known_title(notes, raw.get("note"))
    if named and not (grounded(named, *said) or named == SPENDING_NOTE):
        named = None  # a note nobody named is a guess, not an answer

    if action == "open":
        # There is nothing to open unless a real note was actually named.
        if not named:
            return None
        return Command(target=named, text="", sentence=sentence, kind="open")

    amount = raw.get("amount")
    amount = int(amount) if isinstance(amount, (int, float)) else None

    note = named or (SPENDING_NOTE if amount else fallback_note)
    if not note:
        return None

    mentions: list[str] = []
    for name in raw.get("mentions") or []:
        title = known_title(notes, name)
        if not title or title == note or title in mentions:
            continue
        if not grounded(title, *said):
            continue  # the model linked a note that was never mentioned
        mentions.append(title)

    text = " ".join(str(raw.get("text") or "").split())
    if not text and not mentions and amount is None:
        return None
    if named is None and amount is None and not mentions:
        # Nothing to hang it on: only write when clearly told to.
        words = f"{sentence} {spoken or ''}".split()
        if not any(_normalise(word) in WRITE_WORDS for word in words):
            return None
    return Command(
        target=note,
        text=text,
        mentions=mentions,
        amount=amount,
        sentence=sentence,
    )
