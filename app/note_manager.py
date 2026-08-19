"""Filesystem + Markdown layer.

Everything that touches notes on disk lives here: scanning the notes folder,
resolving ``@mention`` links and saving changes back to ``.md``.

The first line of a file declares the note's title::

    @Angga

    Software developer, kerja di @Project Website.

That first line is the note's identity: it is what other notes point at with
``@Angga`` and what the graph shows as a node. Remove the line and the note
drops out of the graph; everything below it is plain text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# A mention starts at an "@" that is not glued to a previous word (so emails
# like dev@spero.id are never treated as links).
_MENTION_START = re.compile(r"(?<![\w@./\\-])@(?=[^\s@])")

# The "@Title" declaration on the first non-empty line of a file.
_TITLE_LINE = re.compile(r"^\s*@(?!\s)(.+?)\s*$")

# Longest title we are willing to look for after an "@".
_MAX_MENTION_LEN = 120

# Deleted notes wait here. A folder, so scan()'s "*.md" never sees them: they
# are out of the graph the moment they move, without being gone.
TRASH = ".trash"


@dataclass
class Note:
    name: str  # file stem, used internally to address the file
    path: Path
    content: str = ""
    title: str = ""  # from the "@Title" first line, "" when it is missing
    mentions: set[str] = field(default_factory=set)


class NoteManager:
    """Owns the ``notes/`` folder and the in-memory note cache."""

    def __init__(self, notes_dir: Path):
        self.notes_dir = Path(notes_dir)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self._notes: dict[str, Note] = {}
        # lowercase title -> note name; the first file claiming a title wins
        self._index: dict[str, str] = {}
        # titles sorted longest first, so "@Project Website" beats "@Project"
        self._ordered_titles: list[str] = []

    # ------------------------------------------------------------------ scan

    def scan(self) -> None:
        """Re-read the whole folder: picks up new, changed and deleted notes."""
        notes: dict[str, Note] = {}
        for path in sorted(self.notes_dir.glob("*.md")):
            if not path.is_file():
                continue
            name = path.stem
            if not name:
                continue
            content = self._read(path)
            notes[name] = Note(
                name=name,
                path=path,
                content=content,
                title=self.parse_title(content),
            )

        self._notes = notes
        self._rebuild_index()
        for note in self._notes.values():
            note.mentions = self._mentions_of(note)

    def _rebuild_index(self) -> None:
        self._index = {}
        for name in sorted(self._notes, key=str.lower):
            title = self._notes[name].title
            if title:
                self._index.setdefault(title.lower(), name)
        self._ordered_titles = sorted(
            (self._notes[name].title for name in self._index.values()),
            key=lambda t: (-len(t), t.lower()),
        )

    def _mentions_of(self, note: Note) -> set[str]:
        # The declaration line is the note's own name, never a link.
        return self.resolve_mentions(self.body(note.content), exclude=note.title)

    @staticmethod
    def _read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    # ---------------------------------------------------------------- titles

    @staticmethod
    def parse_title(content: str) -> str:
        """Read the ``@Title`` declaration, or "" when the note has none."""
        for line in content.splitlines():
            if not line.strip():
                continue
            match = _TITLE_LINE.match(line)
            return match.group(1).strip() if match else ""
        return ""

    @staticmethod
    def body(content: str) -> str:
        """The content without its ``@Title`` declaration line."""
        lines = content.splitlines(keepends=True)
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            if _TITLE_LINE.match(line):
                return "".join(lines[:i] + lines[i + 1:])
            return content
        return content

    # ------------------------------------------------------------- accessors

    def names(self) -> list[str]:
        return sorted(self._notes, key=str.lower)

    def titles(self) -> list[str]:
        """Every declared title, the list the @mention autocomplete offers."""
        return sorted(self._ordered_titles, key=str.lower)

    def has(self, name: str) -> bool:
        return name in self._notes

    def get(self, name: str) -> Note | None:
        return self._notes.get(name)

    def name_for_title(self, title: str) -> str | None:
        """Map a title (any casing) to the note that declares it."""
        return self._index.get(title.strip().lower())

    def names_for_title(self, title: str) -> list[str]:
        """Every note declaring this title, not just the one that won it.

        Nothing stops two files from opening with the same ``@Title`` — the
        graph shows one node and the index keeps the first. Anything removing
        that node has to remove all of them, or the node comes straight back
        the moment the folder is read again.
        """
        wanted = title.strip().lower()
        return [
            name for name in self.names()
            if self._notes[name].title.strip().lower() == wanted
        ]

    def title_of(self, name: str) -> str:
        note = self._notes.get(name)
        return note.title if note else ""

    def content(self, name: str) -> str:
        note = self._notes.get(name)
        return note.content if note else ""

    def all_notes(self) -> list[Note]:
        return [self._notes[name] for name in self.names()]

    def graph_notes(self) -> list[Note]:
        """Notes that declared a title, i.e. the ones that become nodes."""
        return [self._notes[name] for name in sorted(self._index.values(), key=str.lower)]

    def first_name(self) -> str | None:
        names = self.names()
        return names[0] if names else None

    # -------------------------------------------------------------- mentions

    def resolve_mentions(self, content: str, exclude: str | None = None) -> set[str]:
        """Return the titles mentioned with ``@`` inside ``content``.

        Only mentions matching a title declared by some note are kept, so a
        dangling ``@Marketing`` stays plain text and never creates a node.
        """
        found: set[str] = set()
        if not self._ordered_titles:
            return found

        for match in _MENTION_START.finditer(content):
            start = match.end()
            window = content[start:start + _MAX_MENTION_LEN]
            # A mention never spans lines.
            newline = window.find("\n")
            if newline != -1:
                window = window[:newline]
            lowered = window.lower()
            for title in self._ordered_titles:
                if not lowered.startswith(title.lower()):
                    continue
                after = window[len(title):len(title) + 1]
                if after and (after.isalnum() or after == "_"):
                    continue  # "@Ideas" must not match inside "@Ideasland"
                if title != exclude:
                    found.add(title)
                break
        return found

    # ----------------------------------------------------------------- write

    @staticmethod
    def sanitize_name(name: str) -> str:
        """Turn user input into a usable file stem."""
        cleaned = "".join(" " if ch in '<>:"/\\|?*' else ch for ch in name)
        cleaned = " ".join(cleaned.split()).strip(". ")
        return cleaned[:80]

    def create(self, title: str = "") -> str | None:
        """Create a note and return its note name.

        With no title the file only holds a bare ``@`` line, ready for the
        title to be typed straight into the editor. The file name never
        collides with an existing one.
        """
        clean = self.sanitize_name(title)
        if clean:
            existing = self.name_for_title(clean)
            if existing:
                return existing

        stem = clean or "Untitled"
        path = self.notes_dir / f"{stem}.md"
        counter = 2
        while path.exists():
            stem = f"{clean or 'Untitled'} {counter}"
            path = self.notes_dir / f"{stem}.md"
            counter += 1
        try:
            path.write_text(f"@{clean}\n\n", encoding="utf-8", newline="")
        except OSError:
            return None
        self.scan()
        return stem if stem in self._notes else None

    def delete(self, name: str) -> bool:
        """Take a note out of the folder. The links to it become plain text.

        Nothing is really unlinked. Deleting is a sentence away now, and one
        sentence can sweep every note there is, so the file is moved into
        ``notes/.trash`` instead — out of the folder, out of the graph, but
        still there when it turns out that was not what was meant.
        """
        note = self._notes.get(name)
        if note is None:
            return False
        try:
            trash = self.notes_dir / TRASH
            trash.mkdir(exist_ok=True)
            note.path.replace(self._free_name(trash, name))
        except OSError:
            return False
        self.scan()
        return True

    def is_draft(self, name: str) -> bool:
        """A note that is still nothing but the bare "@" it was created with."""
        note = self._notes.get(name)
        return note is not None and note.content.strip() == "@"

    def discard(self, name: str) -> bool:
        """Remove a note that was never written in — really remove it.

        The rule everywhere else is that nothing is unlinked, only moved to
        the trash. This is the one exception, and it is safe because it only
        applies to a file whose entire content is "@": there is nothing in it
        to come back for, and a trash full of empty drafts helps nobody.
        """
        if not self.is_draft(name):
            return False
        note = self._notes[name]
        try:
            note.path.unlink()
        except OSError:
            return False
        self.scan()
        return True

    def trashed(self) -> list[str]:
        """What is in the trash, newest last."""
        trash = self.notes_dir / TRASH
        if not trash.is_dir():
            return []
        return sorted(
            (path.stem for path in trash.glob("*.md")),
            key=lambda stem: (trash / f"{stem}.md").stat().st_mtime,
        )

    def restore(self, stem: str) -> str | None:
        """Bring a note back out of the trash. Returns its note name."""
        path = self.notes_dir / TRASH / f"{stem}.md"
        if not path.is_file():
            return None
        try:
            back = self._free_name(self.notes_dir, stem)
            path.replace(back)
        except OSError:
            return None
        self.scan()
        return back.stem if back.stem in self._notes else None

    @staticmethod
    def _free_name(folder: Path, stem: str) -> Path:
        """A path in ``folder`` that nothing occupies yet."""
        path = folder / f"{stem}.md"
        counter = 2
        while path.exists():
            path = folder / f"{stem} {counter}.md"
            counter += 1
        return path

    def save(self, name: str, content: str) -> bool:
        """Write a note to disk and refresh its cached title and mentions.

        Titles can appear and disappear while typing, so the whole index is
        rebuilt: another note's ``@mention`` may start or stop resolving.
        """
        note = self._notes.get(name)
        if note is None:
            return False
        try:
            note.path.write_text(content, encoding="utf-8", newline="")
        except OSError:
            return False
        note.content = content
        note.title = self.parse_title(content)
        self._rebuild_index()
        for other in self._notes.values():
            other.mentions = self._mentions_of(other)
        return True
