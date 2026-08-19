"""The single window: title, markdown editor, 3D graph, refresh icon."""

from __future__ import annotations

import json
import re
import socket
import sys
import threading
from math import ceil
from pathlib import Path
from datetime import datetime
from time import localtime, monotonic, strftime

from PySide6.QtCore import (
    QEvent,
    QFile,
    QIODevice,
    QRectF,
    QStringListModel,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QShortcut,
    QSyntaxHighlighter,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWebChannel import QWebChannel  # also registers :/qtwebchannel/*
from PySide6.QtWebEngineCore import QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedLayout,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import AUTHOR
from .agent import Agent, AgentState, Outcome, plan_with
from .brain import Brain
from .cloud import Cloud
from .bridge import Bridge
from .commands import (
    STAMP_FORMAT,
    CommandParser,
    _normalise,
    answered_yes,
    clock_now,
    is_entry,
    is_instant,
    near_verb,
    plain_text,
    read_when,
    strip_wake_word,
)
from .graph_manager import GraphManager
from .music import Music
from .note_manager import NoteManager
from .speech import in_words, make_speaker, say_clock, say_entry, say_outcome
from .voice import FAST_MODEL_SIZE, MODEL_SIZE, VoiceListener

# Window title. The author line rides along with it so a running copy of
# this app always says whose it is; AUTHOR lives in app/__init__.py.
TITLE = f"3d-notes · {AUTHOR}"
AUTOSAVE_MS = 700
REPLY_MS = 4000       # how long a spoken reply stays on screen
ARMED_SECONDS = 20.0  # after "mira", the next sentence needs no wake word
STATUS_PROBE_MS = 15_000  # how often the online / model indicator is refreshed
# How much of what was done is handed to the planner, and how much of the log
# is read to find it. Six actions is about one exchange's worth of work; 16 KB
# is far more than that, and is read from the end so the file may grow forever.
RECENT_ACTIONS = 6
LOG_TAIL_BYTES = 16_384
# Mira's own screen. Three dots while she has nothing to say, a word when
# something has just happened, and the reminder itself when one comes due.
RESPONSE_IDLE = "•••"
RESPONSE_MS = 12_000      # how long a "done" stays before the dots come back
REMINDER_MS = 15_000      # how often the reminders are looked at
# What the rules did, named after the tool that would have done the same. The
# action log is read back by undo and by the planner, and neither should have
# to care whether a model was involved.
RULES_TOOLS = {
    "create": "create_note", "open": "open_note",
    "checkbox": "append_checkbox", "link": "link_notes",
}
PENDING_MS = 900          # how often the held chat line is redrawn while waiting

# One spacing value for the whole window: outer padding, the gap under the
# navbar, and the gap between the note and the graph.
PAD = 26
NAV_GAP = 10  # between the navbar buttons

# "[0] beli kopi" is unticked, "[1] beli kopi" is done. A list marker in front
# is tolerated when reading, but never written.
_TASK_LINE = re.compile(r"^(\s*(?:[-*+]\s+)?)\[([01])\]")
_UNTICKED, _TICKED = "0", "1"
# A list item — numbered, bulleted or a checkbox — used to carry the list on
# to the next line. Groups: indent, number, "." or ")", bullet, box, content.
_LIST_LINE = re.compile(
    r"^(\s*)(?:(\d+)([.)])\s+|([-*+]\s+))?(\[[01]\]\s*)?(.*)$"
)
# Nothing but indentation, optionally with a list marker already typed.
_LINE_START = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?$")
# Typing and pasting are limited to these: letters, digits, "." and "@".
# Whitespace is allowed too, otherwise no sentence could be written at all.
def is_allowed(char: str) -> bool:
    return char.isalnum() or char in ".@" or char.isspace()


def keep_allowed(text: str) -> str:
    return "".join(char for char in text if is_allowed(char))


def tidy_spaces(text: str) -> str:
    """One space between words, never a tab. Line breaks are left alone."""
    return re.sub(r"[ ]{2,}", " ", text.replace("\t", " "))


def _shorten(sentence: str, limit: int = 34) -> str:
    """Keep a heard sentence short enough for the navbar."""
    sentence = " ".join(sentence.split())
    if len(sentence) <= limit:
        return sentence
    return sentence[: limit - 1].rstrip() + "…"


def _read_stamp(text: str) -> datetime | None:
    """One of the app's own timestamps, back into a moment."""
    try:
        return datetime.strptime(text, STAMP_FORMAT)
    except (ValueError, TypeError):
        return None


def _short_word(outcome, state) -> str:
    """One word for mira's screen: what a turn amounts to, not what it said.

    The chat already holds the sentences. This is the thing you glance at
    from across the desk, so it is a word and never a paragraph.
    """
    if not state.steps:
        return ""
    if outcome.failed:
        return "gagal"
    for step in state.steps:
        if step.tool == "remind":
            # The one result worth keeping on screen: what was promised.
            return " ".join(step.lines[0].split()[1:]) if step.lines else "done"
    return "done"


# Commands expanded as soon as they are typed.
_COMMANDS = {"@checkbox": f"[{_UNTICKED}] ", "@list": "1. "}

# Inter ships with the app, so the interface looks the same everywhere.
FONT_FAMILY = "Inter"
_FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"


def load_fonts() -> None:
    """Register the bundled font faces. Safe to call more than once."""
    if FONT_FAMILY in QFontDatabase.families():
        return
    for path in sorted(_FONT_DIR.glob("*.ttf")):
        if QFontDatabase.addApplicationFont(str(path)) == -1:
            print(f"warning: could not load {path.name}", file=sys.stderr)


# One stroke weight for every border and outline in the app: the chat box, and
# the single lines that separate the four screens.
BORDER_PX = 1.0
BORDER_COLOR = "#303036"
# Inside each screen. The screens themselves have no margin around them — the
# lines between them are the whole separation, so this is the only space.
SECTION_PAD = 10
# How far the graph is grown past what is shown of it, so the black edge the
# web engine leaves on its own surface is clipped away instead of covered.
WEB_BLEED = 2
# The chat box needs breathing room inside its border. Both numbers are used
# twice — in the stylesheet and in the height it is given — so they must not
# drift apart.
CHAT_PAD_Y = 6
CHAT_PAD_X = 8
# One text size and colour for the whole app: the note's. The response screen
# is the one exception — it is meant to be read from across the room.
FONT_PX = 15
RESPONSE_PX = 22
TEXT_COLOR = "#c4c4cc"
LOGO_PX = 34  # the "graph" wordmark on the empty pane


# The checkbox is drawn in place of the "- [ ] " source text, which stays plain
# Markdown in the file.
EDITOR_BG = "#18181b"
BOX_LINE = "#55555f"
BOX_FILL = "#a1a1aa"
BOX_TICK = "#18181b"

_STYLE = """
QWidget#root, QWidget#navbar, QWidget#graphHolder { background: #18181b; }
QFrame#panel { background: transparent; border: none; }
/* The only thing between two screens is one line, the same weight and colour
   as the chat box's own. */
QSplitter#splitter::handle { background: %LINE%; }
QLabel#response {
    background: transparent;
    color: %TEXT%;
    font-family: %FAMILY%;
    font-size: %BIG%;
    padding: 0px;
}
QSlider#seek::groove:horizontal {
    background: %LINE%;
    height: %BORDER%;
}
QSlider#seek::handle:horizontal {
    background: %TEXT%;
    width: 10px;
    height: 10px;
    margin: -5px 0;
    border-radius: 5px;
}
QSlider#seek::sub-page:horizontal { background: %TEXT%; }
QPlainTextEdit#editor {
    background: transparent;
    border: none;
    color: %TEXT%;
    font-family: %FAMILY%;
    font-size: %FONT%;
    selection-background-color: #3f3f46;
    selection-color: #fafafa;
}
QToolButton#action {
    background: transparent;
    border: none;
    color: %TEXT%;
    font-family: %FAMILY%;
    font-size: %FONT%;
    /* No padding of its own: the gap between two buttons is the layout's
       NAV_GAP and nothing else, so every gap in the window measures the
       same. Padding here used to add 2px to some gaps and not others. */
    padding: 0px;
}
QToolButton#action:hover { color: #e4e4e7; }
QToolButton#action:pressed { color: #a1a1aa; }
QSplitter::handle { background: #18181b; }
QScrollBar:vertical {
    background: transparent; width: 8px; margin: 0px;
}
QScrollBar::handle:vertical { background: #2f2f35; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #3f3f46; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QListView#mentionPopup {
    background: #202024;
    border: %BORDER% solid #303036;
    color: %TEXT%;
    font-family: %FAMILY%;
    font-size: %FONT%;
    outline: none;
    padding: 2px;
}
QLabel#voiceStatus, QLabel#modelStatus {
    background: transparent;
    color: %TEXT%;
    font-family: %FAMILY%;
    font-size: %FONT%;
}
QTextEdit#chat {
    background: transparent;
    border: none;
    color: %TEXT%;
    font-family: %FAMILY%;
    font-size: %FONT%;
    selection-background-color: #3f3f46;
    selection-color: #fafafa;
}
QPlainTextEdit#chatInput {
    background: transparent;
    border: %BORDER% solid %LINE%;
    color: %TEXT%;
    font-family: %FAMILY%;
    font-size: %FONT%;
    padding: %PADY%px %PADX%px;
    selection-background-color: #3f3f46;
    selection-color: #fafafa;
}
QPlainTextEdit#chatInput:focus { border-color: #46464e; }
QLabel#emptyState {
    background: transparent;
    color: %TEXT%;
    font-family: %FAMILY%;
    font-size: %FONT%;
    margin: 0px;
    padding: 0px;
}
QListView#mentionPopup::item { padding: 3px 8px; }
QListView#mentionPopup::item:selected { background: #34343c; color: #fafafa; }
"""

STYLE = (
    _STYLE.replace("%PADY%", str(CHAT_PAD_Y))
    .replace("%PADX%", str(CHAT_PAD_X))
    .replace("%BORDER%", f"{BORDER_PX:g}px")
    .replace("%LINE%", BORDER_COLOR)
    .replace("%BIG%", f"{RESPONSE_PX}px")
    .replace("%FONT%", f"{FONT_PX}px")
    .replace("%TEXT%", TEXT_COLOR)
    .replace("%FAMILY%", f'"{FONT_FAMILY}", "Segoe UI", sans-serif')
)

# Shown in place of the editor when no note is open. Line height and paragraph
# gaps are filled in from the editor's own metrics, so it reads exactly like a
# note: same size, same colour, same rhythm.
_EMPTY_STATE = """
<div style="font-size:%LOGO%; font-weight:600; margin:0;">graph</div>
<div style="margin:0;"><br>
Every note is a dot. Click one to open it, click it again to close it.
Drag to rotate the graph, scroll to zoom, right-drag to pan.<br><br>
The first line of a note is its title, written as @Title. Mention that title
anywhere in another note and a line is drawn between the two. Delete the first
line and the note leaves the graph.<br><br>
add new makes a note and refresh rescans the folder. Inside the text,
@checkbox drops a checkbox and @list starts a numbered list; Enter carries
either one on to the next item.
</div>
"""

EMPTY_STATE = _EMPTY_STATE.replace("%LOGO%", f"{LOGO_PX}px")


class TaskMarkupHider(QSyntaxHighlighter):
    """Hides the "[0]" source text so the drawn box can take its place.

    The run is rendered transparent and in a monospace font: its width has to
    stay put when "[0]" becomes "[1]", and it has to leave room for the box.
    """

    def __init__(self, document):
        super().__init__(document)
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPixelSize(13)
        self._format = QTextCharFormat()
        self._format.setFont(font)
        self._format.setForeground(QColor(0, 0, 0, 0))

    def highlightBlock(self, text: str) -> None:
        match = _TASK_LINE.match(text)
        if not match:
            return
        start = len(text) - len(text.lstrip())
        self.setFormat(start, match.end() - start, self._format)


class MentionEditor(QPlainTextEdit):
    """Plain markdown editor with a small `@mention` autocomplete popup."""

    MAX_PREFIX = 48

    # A line that starts with the wake word, entered with Enter.
    commandEntered = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("editor")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setTabChangesFocus(False)
        self.document().setDocumentMargin(0)
        # No scrollbar at all; the wheel and the keyboard still scroll.
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._task_markup = TaskMarkupHider(self.document())
        # Needed for the hand cursor over a checkbox: without tracking, move
        # events only arrive while a button is held down.
        self.viewport().setMouseTracking(True)
        self._last_caret = 0
        self._snapping = False
        self.cursorPositionChanged.connect(self._keep_caret_outside_markup)

        self._model = QStringListModel([], self)
        self._completer = QCompleter(self._model, self)
        self._completer.setWidget(self)
        self._completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._completer.popup().setObjectName("mentionPopup")
        self._completer.activated[str].connect(self._insert_completion)
        # True once the user picked an entry with the arrow keys.
        self._navigated = False
        # The visible popup grabs the keyboard, so Enter has to be caught there
        # too, not only in keyPressEvent. Installed after QCompleter's own
        # filter, which means this one is consulted first.
        self._completer.popup().installEventFilter(self)

    # ------------------------------------------------------------- API

    def set_note_names(self, names: list[str]) -> None:
        self._model.setStringList(names)

    def move_to_end(self) -> None:
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.setTextCursor(cursor)

    # -------------------------------------------------------- completion

    def _on_title_line(self) -> bool:
        """True when the cursor sits on the note's own "@Title" first line."""
        block = self.document().firstBlock()
        while block.isValid() and not block.text().strip():
            block = block.next()
        return block.isValid() and block.blockNumber() == self.textCursor().blockNumber()

    def _mention_prefix(self) -> str | None:
        """Text typed after the "@" that the cursor currently sits in."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            return None
        line = cursor.block().text()[: cursor.positionInBlock()]
        at = line.rfind("@")
        if at == -1:
            return None
        if at > 0:
            before = line[at - 1]
            if before.isalnum() or before in "_@":
                return None
        # The declaration line names this note; it is not a link to another one,
        # so no popup gets in the way while typing (or leaving) the title.
        if not line[:at].strip() and self._on_title_line():
            return None
        prefix = line[at + 1:]
        if len(prefix) > self.MAX_PREFIX or "  " in prefix or "\t" in prefix:
            return None
        return prefix

    def _insert_completion(self, text: str) -> None:
        prefix = self._mention_prefix()
        if prefix is None:
            return
        cursor = self.textCursor()
        if prefix:
            cursor.movePosition(
                QTextCursor.MoveOperation.Left,
                QTextCursor.MoveMode.KeepAnchor,
                len(prefix),
            )
        cursor.insertText(text)
        self.setTextCursor(cursor)
        self._completer.popup().hide()

    def _move_selection(self, delta: int) -> None:
        popup = self._completer.popup()
        model = self._completer.completionModel()
        count = model.rowCount()
        if count == 0:
            return
        row = popup.currentIndex().row()
        row = (row + delta) % count if row >= 0 else (0 if delta > 0 else count - 1)
        popup.setCurrentIndex(model.index(row, 0))

    def _update_completion(self) -> None:
        popup = self._completer.popup()
        prefix = self._mention_prefix()
        self._navigated = False
        if prefix is None:
            popup.hide()
            return
        self._completer.setCompletionPrefix(prefix)
        if self._completer.completionCount() == 0:
            popup.hide()
            return
        popup.setCurrentIndex(self._completer.completionModel().index(0, 0))
        rect = self.cursorRect()
        rect.setWidth(
            popup.sizeHintForColumn(0)
            + popup.verticalScrollBar().sizeHint().width()
            + 16
        )
        self._completer.complete(rect)

    def _completion_for(self, key: int) -> str:
        """The entry Enter/Tab should insert, or "" to let the key through.

        Completing to exactly what is already typed would change nothing on
        screen and eat the key, which reads as a stuck Enter.
        """
        index = self._completer.popup().currentIndex()
        if not index.isValid():
            return ""
        choice = index.data(Qt.ItemDataRole.DisplayRole) or ""
        prefix = self._mention_prefix() or ""
        if key != Qt.Key.Key_Tab and not self._navigated and choice.lower() == prefix.lower():
            return ""
        return choice

    def eventFilter(self, obj, event) -> bool:
        if obj is self._completer.popup() and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self._navigated = True
            elif key in (Qt.Key.Key_Enter, Qt.Key.Key_Return, Qt.Key.Key_Tab):
                choice = self._completion_for(key)
                if not choice:
                    # Hand the key back to the editor: Enter breaks the line.
                    self._completer.popup().hide()
                    self.keyPressEvent(event)
                    return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:
        popup = self._completer.popup()
        if popup.isVisible():
            key = event.key()
            if key in (Qt.Key.Key_Enter, Qt.Key.Key_Return, Qt.Key.Key_Tab):
                choice = self._completion_for(key)
                popup.hide()
                if choice:
                    self._insert_completion(choice)
                    event.accept()
                    return
            if key == Qt.Key.Key_Escape:
                popup.hide()
                event.accept()
                return
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self._navigated = True
                self._move_selection(-1 if key == Qt.Key.Key_Up else 1)
                event.accept()
                return

        typed = event.text()
        if len(typed) == 1 and typed.isprintable() and not is_allowed(typed):
            event.accept()  # swallow it: not a character notes may contain
            return

        if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            event.accept()  # no tabs in a note
            return

        if typed == " " and self._next_to_a_space():
            event.accept()  # one space between words is enough
            return

        modifiers = event.modifiers()
        if event.key() == Qt.Key.Key_Backspace and self._remove_task_markup(True):
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete and self._remove_task_markup(False):
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if modifiers & Qt.KeyboardModifier.ControlModifier:
                self.toggle_task_at_cursor()
                event.accept()
                return
            plain = not (
                modifiers
                & (
                    Qt.KeyboardModifier.ShiftModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.MetaModifier
                )
            )
            if plain and self._command_on_this_line():
                event.accept()
                return
            if plain and self._continue_list():
                event.accept()
                return
        super().keyPressEvent(event)

        if self._expand_command():
            return
        ctrl_or_alt = modifiers & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        )
        if ctrl_or_alt and not event.text():
            return
        self._update_completion()

    def insertFromMimeData(self, source) -> None:
        """Paste and drop keep only the characters a note may contain."""
        text = tidy_spaces(keep_allowed(source.text()))
        if text:
            self.insertPlainText(text)

    def canInsertFromMimeData(self, source) -> bool:
        return source.hasText()

    def focusOutEvent(self, event) -> None:
        self._completer.popup().hide()
        super().focusOutEvent(event)

    # ------------------------------------------------------------- checkbox

    @staticmethod
    def _task_span(block, match) -> tuple[int, int]:
        """Character range of "- [ ]", the part replaced by the drawn box."""
        text = block.text()
        return len(text) - len(text.lstrip()), match.end()

    @staticmethod
    def _task_text_start(block, match) -> int:
        """Column where the item's own text begins, after "- [ ] "."""
        text = block.text()
        rest = text[match.end():]
        return match.end() + len(rest) - len(rest.lstrip(" "))

    def _task_bounds(self) -> tuple:
        """(start, text_start) of the task line the cursor is on, if any."""
        block = self.textCursor().block()
        match = _TASK_LINE.match(block.text())
        if not match:
            return ()
        start, _ = self._task_span(block, match)
        return (start, self._task_text_start(block, match))

    def _keep_caret_outside_markup(self) -> None:
        """The "- [ ] " markup is invisible, so the caret must never sit in it.

        Otherwise typing or deleting there quietly breaks the checkbox and
        leaves stray brackets next to the drawn box.
        """
        if self._snapping:
            return
        cursor = self.textCursor()
        if not cursor.hasSelection():
            bounds = self._task_bounds()
            if bounds:
                start, text_start = bounds
                column = cursor.positionInBlock()
                if start < column < text_start:
                    going_left = cursor.position() < self._last_caret
                    self._snapping = True
                    cursor.setPosition(
                        cursor.block().position() + (start if going_left else text_start)
                    )
                    self.setTextCursor(cursor)
                    self._snapping = False
        self._last_caret = self.textCursor().position()

    def _remove_task_markup(self, backspace: bool) -> bool:
        """Backspace/Delete at the edge of a checkbox removes the whole marker."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False
        bounds = self._task_bounds()
        if not bounds:
            return False
        start, text_start = bounds
        edge = text_start if backspace else start
        if cursor.positionInBlock() != edge:
            return False
        block = cursor.block()
        cursor.setPosition(block.position() + start)
        cursor.setPosition(block.position() + text_start, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
        self.setTextCursor(cursor)
        return True

    def _task_at(self, point) -> tuple:
        """The (block, match) of the checkbox under a viewport point, if any."""
        cursor = self.cursorForPosition(point)
        block = cursor.block()
        match = _TASK_LINE.match(block.text())
        if not match:
            return ()
        start, end = self._task_span(block, match)
        if start <= cursor.positionInBlock() <= end:
            return (block, match)
        return ()

    def _toggle_task(self, block, match) -> None:
        checked = match.group(2) == _TICKED
        cursor = QTextCursor(block)
        start = block.position() + match.end(1) + 1
        cursor.setPosition(start)
        cursor.setPosition(start + 1, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(_UNTICKED if checked else _TICKED)

    def toggle_task_at_cursor(self) -> None:
        """Ctrl+Enter: tick the current line, or turn it into a task."""
        block = self.textCursor().block()
        match = _TASK_LINE.match(block.text())
        if match:
            self._toggle_task(block, match)
            return
        text = block.text()
        indent = len(text) - len(text.lstrip())
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + indent)
        cursor.insertText(f"[{_UNTICKED}] ")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._task_at(event.position().toPoint())
            if hit:
                self._toggle_task(*hit)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        over_box = bool(self._task_at(event.position().toPoint()))
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor if over_box else Qt.CursorShape.IBeamCursor
        )

    # ---------------------------------------------------------- box drawing

    @staticmethod
    def _line_x(line, position: int) -> float:
        x = line.cursorToX(position)
        return float(x[0] if isinstance(x, (tuple, list)) else x)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        block = self.firstVisibleBlock()
        if not block.isValid():
            return
        offset = self.contentOffset()
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        while block.isValid():
            geometry = self.blockBoundingGeometry(block).translated(offset)
            if geometry.top() > event.rect().bottom():
                break
            if block.isVisible() and geometry.bottom() >= event.rect().top():
                match = _TASK_LINE.match(block.text())
                if match:
                    self._paint_box(painter, block, match, geometry)
            block = block.next()
        painter.end()

    def _paint_box(self, painter, block, match, geometry) -> None:
        start, _ = self._task_span(block, match)
        line = block.layout().lineForTextPosition(start)
        if not line.isValid():
            return
        left = geometry.left() + self._line_x(line, start)
        # Cover up to where the item's text begins, trailing space included.
        right = geometry.left() + self._line_x(line, self._task_text_start(block, match))
        top = geometry.top() + line.y()
        height = line.height()

        # Always plain background: the markup is transparent, but a selection
        # repaints it in the highlight colour, and the box should never look
        # selected. The Markdown behind it is still copied normally.
        painter.fillRect(QRectF(left, top, right - left, height), QColor(EDITOR_BG))

        size = max(10.0, min(height - 5.0, 14.0))
        box = QRectF(left + 1.0, top + (height - size) / 2.0, size, size)

        if match.group(2) == _TICKED:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(BOX_FILL))
            painter.drawRoundedRect(box, 3.0, 3.0)
            tick = QPainterPath()
            tick.moveTo(box.left() + size * 0.24, box.top() + size * 0.52)
            tick.lineTo(box.left() + size * 0.42, box.top() + size * 0.71)
            tick.lineTo(box.left() + size * 0.77, box.top() + size * 0.29)
            pen = QPen(QColor(BOX_TICK), BORDER_PX)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(tick)
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(BOX_LINE), BORDER_PX))
            painter.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 3.0, 3.0)

    # -------------------------------------------------------- text commands

    def _next_to_a_space(self) -> bool:
        """Is the caret already touching a space, on either side?"""
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False
        line = cursor.block().text()
        column = cursor.positionInBlock()
        before = line[column - 1: column] if column else ""
        after = line[column: column + 1]
        return before == " " or after == " "

    def _command_on_this_line(self) -> bool:
        """Enter on a "mira ..." line hands it over as a command."""
        cursor = self.textCursor()
        if cursor.hasSelection() or not cursor.atBlockEnd():
            return False
        line = cursor.block().text().strip()
        if strip_wake_word(line):
            self.commandEntered.emit(line)
            return True
        return False

    def _continue_list(self) -> bool:
        """Enter at the end of a list item starts the next one.

        Numbers count up, bullets and checkboxes repeat. An item with nothing
        on it ends the list: the marker goes away *and* the line still breaks,
        so every Enter visibly moves down.
        """
        cursor = self.textCursor()
        if cursor.hasSelection() or not cursor.atBlockEnd():
            return False
        match = _LIST_LINE.match(cursor.block().text())
        if not match:
            return False
        indent, number, separator, bullet, box, content = match.groups()
        if not number and not bullet and not box:
            return False  # an ordinary paragraph
        if not content.strip():
            cursor.movePosition(
                QTextCursor.MoveOperation.StartOfBlock,
                QTextCursor.MoveMode.KeepAnchor,
            )
            cursor.removeSelectedText()
            cursor.insertText("\n")
            return True

        if number:
            marker = f"{int(number) + 1}{separator} "
        else:
            marker = bullet or ""
        cursor.insertText(
            "\n" + indent + marker + (f"[{_UNTICKED}] " if box else "")
        )
        return True

    def _expand_command(self) -> bool:
        """Turn "@checkbox" into a real checkbox the moment it is typed."""
        cursor = self.textCursor()
        if self._on_title_line():
            return False  # the first line declares the note title, not commands
        typed = cursor.block().text()[: cursor.positionInBlock()]
        for command, replacement in _COMMANDS.items():
            if not typed.endswith(command):
                continue
            before = typed[: -len(command)]
            if not _LINE_START.match(before):
                continue
            cursor.movePosition(
                QTextCursor.MoveOperation.Left,
                QTextCursor.MoveMode.KeepAnchor,
                len(command),
            )
            cursor.insertText(replacement)
            self.setTextCursor(cursor)
            self._completer.popup().hide()
            return True
        return False


class ChatInput(QPlainTextEdit):
    """The line at the bottom of the chat pane. Everything typed here is for
    mira, so Enter sends instead of breaking the line, and the character rules
    are the note editor's: letters, digits, ".", "@" and spaces."""

    submitted = Signal(str)

    # It grows with what is typed instead of scrolling, up to this many lines;
    # past that the pane would be all input and no conversation.
    MAX_LINES = 8
    # ...and never more than this much of the pane it sits in, whichever is
    # smaller. The chat shares its column with the graph now, so eight lines
    # of typing could otherwise leave the conversation two lines to live in.
    MOST_OF_PANE = 0.35
    # What the text layout wants beyond the lines themselves. Measured: at 15px
    # Inter the widget still asked for one more pixel with an exact fit.
    SLACK = 2

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("chatInput")
        self.setPlaceholderText("talk to mira")
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        # Without this the document keeps a margin of its own, and the text
        # ends up taller than the box that was measured to hold it.
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self._fit)

    def showEvent(self, event) -> None:
        # The border and the padding are only known once the style has been
        # applied, so the first measurement waits for that.
        super().showEvent(event)
        self._fit()

    def _fit(self) -> None:
        """One line to start with, more as the text wraps onto more lines.

        The room the border and the padding take is taken from the constants
        the stylesheet is built from, not from the widget's own height — that
        height is what this method sets, and measuring it here would make the
        box chase its own tail down to nothing.
        """
        chrome = 2 * ceil(BORDER_PX + CHAT_PAD_Y)
        lines = max(1, min(self.MAX_LINES, self.document().lineCount()))
        # The layout puts each line on a whole pixel and then wants a little
        # more for the cursor at the end; without that last sliver the widget
        # decides the text does not fit and a scrollbar comes back. (Its
        # documentSize() counts lines, not pixels, so it cannot answer this.)
        wanted = self.fontMetrics().lineSpacing() * lines + chrome + self.SLACK
        pane = self.parentWidget()
        if pane is not None and pane.height():
            # Eight lines is a lot in a chat pane that now shares its side of
            # the window with the graph. Whichever limit bites first wins, so
            # the conversation always keeps most of its own pane.
            wanted = min(wanted, int(pane.height() * self.MOST_OF_PANE))
        wanted = max(wanted, self.fontMetrics().lineSpacing() + chrome + self.SLACK)
        if wanted != self.height():
            self.setFixedHeight(wanted)

    # The chat also carries links — "download music dari <url>" — and a link
    # without ":" and "/" is rubble. Notes never loosen: everything written
    # into one still goes through plain_text() on the way.
    # Only what a link genuinely needs. "#" and "!" stay out: they read as
    # punctuation in a sentence, and the editor's rule is still the rule.
    URL_CHARS = ":/?=&-_%~"

    def _may_type(self, char: str) -> bool:
        return is_allowed(char) or char in self.URL_CHARS

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            sentence = " ".join(self.toPlainText().split())
            if sentence:
                self.clear()
                self.submitted.emit(sentence)
            return
        if event.key() == Qt.Key.Key_Tab:
            return
        typed = event.text()
        if typed and typed.isprintable():
            if not all(self._may_type(char) for char in typed):
                return
            if typed == " ":
                cursor = self.textCursor()
                before = cursor.position() - 1
                if before < 0 or self.toPlainText()[before:before + 1] == " ":
                    return  # no leading and no double spaces, like the editor
        super().keyPressEvent(event)

    def insertFromMimeData(self, source) -> None:
        kept = "".join(
            char for char in source.text() if self._may_type(char)
        )
        self.insertPlainText(tidy_spaces(kept).replace("\n", " "))


class MainWindow(QMainWindow):
    # A model answers on its own thread; this carries the answer back here.
    modelAnswered = Signal(object, str, str)
    # Same for "cari tau ..." questions: the text of the answer, the sentence.
    questionAnswered = Signal(str, str)
    # And for "kasi penjelasan di @X": the content, the note title, the sentence.
    composed = Signal(str, str, str)
    # A whole plan came back from a model: the plan, the sentence, who made it.
    planReady = Signal(object, str, str)
    # A download finishing on its worker thread: the track's name, or why not.
    musicDownloaded = Signal(str, str)
    # The line-out check runs on its own thread too: is there internet, and is
    # the local model's server answering?
    statusProbed = Signal(bool, bool)

    def __init__(self, project_dir: Path):
        super().__init__()
        load_fonts()
        self.setWindowTitle(TITLE)
        self.resize(1180, 800)
        # Low enough that the window can be dragged down to a narrow strip.
        self.setMinimumSize(360, 260)
        self.setStyleSheet(STYLE)

        self.project_dir = Path(project_dir)
        self.notes = NoteManager(self.project_dir / "notes")
        self.graph = GraphManager(self.notes)
        self.commands = CommandParser(self.notes)
        self.brain = Brain(self.notes)
        self.cloud = Cloud(self.notes, self.project_dir)
        self.notes.scan()
        # The agent plans with a model and acts through tools; the rules stay
        # as the instant, offline path underneath it.
        self.agent = Agent(self.notes, self.commands, self)

        self._current: str | None = None
        # The note "add new" just made, while it is still untouched, and what
        # was open before it — so cancelling can put things back.
        self._drafting: str | None = None
        self._before_draft: str | None = None
        self._loading = False
        self._dirty = False
        self._last_graph_json = ""

        self._build_ui()
        self._build_web()

        self._autosave = QTimer(self)
        self._autosave.setSingleShot(True)
        self._autosave.setInterval(AUTOSAVE_MS)
        self._autosave.timeout.connect(self.save_current)

        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.commandEntered.connect(self.run_command)

        self._armed_until = 0.0
        self._reply_token = 0
        self._thinking = 0
        self._plan_ms = 0        # how long the last plan took to come back
        # One request may take more than one turn; these carry it across the
        # signal that brings the next plan back from the worker thread.
        self._agent_state: AgentState | None = None
        self._agent_outcome: Outcome | None = None
        self._heard_it = False   # the sentence being worked on came from the mic
        self._response_token = 0
        # A sentence waiting on "maksud kamu buat?" being answered, and a
        # reminder waiting on the hour it never carried.
        self._pending_fix = ""
        self._pending_time = ""
        # Reminders are checked on a slow timer: a minute's worth of lateness
        # is nothing, and a fast timer would wake the machine for nothing.
        self._reminder_timer = QTimer(self)
        self._reminder_timer.setInterval(REMINDER_MS)
        self._reminder_timer.timeout.connect(self._check_reminders)
        self._reminder_timer.start()
        # The music clock on mira's screen, only ticking while something is on.
        self.music = Music(project_dir, self.log)
        self.musicDownloaded.connect(self._on_music_downloaded)
        self._music_timer = QTimer(self)
        self._music_timer.setInterval(1000)
        self._music_timer.setSingleShot(True)
        self._music_timer.timeout.connect(self._show_music)
        self._chat_last_who = ""
        # The chat line held while mira works: "thinking", then the wait in
        # seconds once it has been long enough to be worth saying.
        self._pending_block: int | None = None
        self._pending_since: float | None = None
        self._pending_timer = QTimer(self)
        self._pending_timer.setInterval(PENDING_MS)
        self._pending_timer.timeout.connect(self._tick_pending)
        # What was said, so "yang tadi" has something to point at.
        self._history: list[tuple[str, str]] = []
        # What mira remembers between runs: for now, what to call the person.
        self._memory = self._load_memory()
        # "pake claude" / "pake qwen" pins a reader; auto tries claude first.
        # Both choices are remembered: they were asked for out loud, so they
        # should still hold tomorrow.
        self._reader = self._memory.get("reader", "auto")
        # "ganti whisper small" pins the speech model; None picks by claude.
        self._whisper: str | None = self._memory.get("whisper") or None
        self.modelAnswered.connect(self._on_model_answer)
        self.questionAnswered.connect(self._on_question_answered)
        self.composed.connect(self._on_composed)
        self.planReady.connect(self._on_plan)
        # Optimistic until the first probe answers: a wrong "online" only costs
        # one slow request, a wrong "offline" would silence Claude for nothing.
        self._online = True
        self._brain_ready = False
        self.statusProbed.connect(self._on_status_probed)
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(STATUS_PROBE_MS)
        self._status_timer.timeout.connect(self._probe_status)
        self._status_timer.start()
        self._probe_status()
        # The machine's own voice. Built after the log exists, so a machine
        # with no speech engine says so once and is never mentioned again.
        self.speaker = make_speaker(self.log, self._memory.get("tts_voice", ""))
        self.log(f"tts: {self.speaker.name}")
        self._show_speak()

        self.voice = VoiceListener(self)
        self.voice.set_vocabulary(self.notes.titles())
        self.voice.stateChanged.connect(self._on_voice_state)
        self.voice.transcribed.connect(self._on_transcript)
        self.voice.speaking.connect(self._on_speaking)
        self.voice.notice.connect(self.log)
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.save_current)

        # The music library gets its node before the first note opens, so the
        # graph is complete from the first frame.
        self._mirror_music()

        self.editor.set_note_names(self.notes.titles())
        first = self.notes.first_name()
        if first:
            self.open_note(first)
        else:
            self.close_note()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("root")
        self.setCentralWidget(root)

        root_layout = QVBoxLayout(root)
        # No margin around the screens: each one carries its own padding, and
        # the lines between them are the only separation there is.
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Four screens, separated by single lines and nothing else: the note
        # down the left, the graph above, and under it the chat with mira's
        # own screen beside it.
        note_panel = self._section(root)
        graph_panel = self._section(root)
        chat_panel = self._section(root)
        response_panel = self._section(root)

        self.response = QLabel(RESPONSE_IDLE, response_panel)
        self.response.setObjectName("response")
        self.response.setWordWrap(True)
        self.response.setAlignment(Qt.AlignmentFlag.AlignCenter)
        response_panel.layout().addWidget(self.response, 1)

        # The player's hands: a seek bar that really seeks, and the three
        # buttons under it. All of it hides when no music is loaded, so the
        # screen goes back to being mira's own.
        # Wide enough for its four buttons and the gaps between them, so the
        # player is never the thing that gets crushed.
        response_panel.setMinimumWidth(240)
        self.seek = QSlider(Qt.Orientation.Horizontal, response_panel)
        self.seek.setObjectName("seek")
        self.seek.sliderReleased.connect(self._on_seek)
        control_row = QWidget(response_panel)
        controls = QHBoxLayout(control_row)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(NAV_GAP)
        controls.addStretch(1)
        self.prev_button = self._action_button(control_row, "prev",
                                               lambda: self._music_button("previous"))
        self.play_button = self._action_button(control_row, "pause",
                                               lambda: self._music_button("toggle"))
        self.next_button = self._action_button(control_row, "next",
                                               lambda: self._music_button("next"))
        self.repeat_button = self._action_button(control_row, "repeat off",
                                                 lambda: self._music_button("repeat"))
        for button in (self.prev_button, self.play_button, self.next_button,
                       self.repeat_button):
            controls.addWidget(button)
        controls.addStretch(1)
        response_panel.layout().addWidget(self.seek)
        response_panel.layout().addWidget(control_row)
        self._music_controls = (self.seek, control_row)
        for widget in self._music_controls:
            widget.hide()

        # The chat pane: mira's log on top, the input under it, and under that
        # one line of indicators — which reader is on duty, and the microphone.
        chat_pane = chat_panel
        chat_pane.setMinimumWidth(180)
        chat_column = chat_panel.layout()

        line = self.fontMetrics().lineSpacing()
        # A QTextEdit rather than a QPlainTextEdit: the plain widget ignores
        # block alignment, and the chat tells its speakers apart by side.
        self.chat_log = QTextEdit(chat_pane)
        self.chat_log.setObjectName("chat")
        self.chat_log.setReadOnly(True)
        self.chat_log.setAcceptRichText(False)
        self.chat_log.setFrameShape(QFrame.Shape.NoFrame)
        self.chat_log.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        # No bar down the side of the conversation; the wheel still scrolls.
        self.chat_log.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.chat_log.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        chat_column.addWidget(self.chat_log, 1)

        self.chat_input = ChatInput(chat_pane)
        self.chat_input.submitted.connect(self._on_chat)
        chat_column.addWidget(self.chat_input)

        # One indicator line: who would read an unknown sentence on the left,
        # mira's own state and the microphone button on the right.
        status_bar = QWidget(chat_pane)
        status_bar.setObjectName("navbar")
        status_bar.setFixedHeight(line)
        status_row = QHBoxLayout(status_bar)
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(NAV_GAP)
        self.model_status = QLabel("", status_bar)
        self.model_status.setObjectName("modelStatus")
        # Never squeezed: when a long reply shares the row, the transient
        # reply is the one that gives way, not the standing indicator.
        self.model_status.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred
        )
        status_row.addWidget(self.model_status)
        status_row.addStretch(1)
        self.voice_status = QLabel("", status_bar)
        self.voice_status.setObjectName("voiceStatus")
        status_row.addWidget(self.voice_status)
        # Two buttons, two directions: one is what mira hears, the other is
        # what she says back. They sit together because they are the same
        # question asked twice.
        self.speak_button = self._action_button(status_bar, "say", self.toggle_speak)
        status_row.addWidget(self.speak_button)
        self.voice_button = self._action_button(status_bar, "voice", self.toggle_voice)
        status_row.addWidget(self.voice_button)
        chat_column.addWidget(status_bar)

        note_pane = QWidget(note_panel)
        self._pane = QStackedLayout(note_pane)
        self._pane.setContentsMargins(0, 0, 0, 0)

        self.editor = MentionEditor(note_pane)
        # No frame anywhere: the columns are separated by space, never lines.
        self.editor.setFrameShape(QFrame.Shape.NoFrame)
        self.empty_state = QLabel(EMPTY_STATE, note_pane)
        self.empty_state.setObjectName("emptyState")
        self.empty_state.setWordWrap(True)
        self.empty_state.setTextFormat(Qt.TextFormat.RichText)
        self.empty_state.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        )
        self._pane.addWidget(self.editor)
        self._pane.addWidget(self.empty_state)

        # The buttons that make and reload notes live with the note, above it,
        # lined up with its first line.
        navbar = QWidget(note_panel)
        navbar.setObjectName("navbar")
        navbar.setFixedHeight(self.editor.fontMetrics().lineSpacing())
        nav_row = QHBoxLayout(navbar)
        nav_row.setContentsMargins(0, 0, 0, 0)
        nav_row.setSpacing(NAV_GAP)
        nav_row.addStretch(1)
        self.add_button = self._action_button(navbar, "add new", self._add_or_cancel)
        self.refresh_button = self._action_button(navbar, "refresh", self.refresh)
        nav_row.addWidget(self.add_button)
        nav_row.addWidget(self.refresh_button)
        note_panel.layout().addWidget(navbar)
        note_panel.layout().addWidget(note_pane, 1)

        graph_pane = graph_panel
        graph_column = graph_panel.layout()
        # The web engine leaves the outermost pixels of its own surface
        # unpainted, and what shows through them is black — a hairline along
        # the edge of the graph. It is the compositor's surface, not a Qt
        # frame, so no background setting reaches it. The view is grown a
        # couple of pixels past its holder instead, and the holder clips them
        # off: the black edge is still drawn, just never on screen.
        holder = QWidget(graph_pane)
        holder.setObjectName("graphHolder")
        self.web = QWebEngineView(holder)
        self.web.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        holder.installEventFilter(self)
        self._holder = holder
        graph_column.addWidget(holder, 1)

        # The chat and mira's screen share the bottom of the right side.
        bottom = QSplitter(Qt.Orientation.Horizontal, root)
        bottom.setObjectName("splitter")
        bottom.setHandleWidth(int(BORDER_PX))
        bottom.setChildrenCollapsible(False)
        bottom.addWidget(chat_panel)
        bottom.addWidget(response_panel)
        bottom.setStretchFactor(0, 62)
        bottom.setStretchFactor(1, 38)
        bottom.setSizes([460, 300])

        # The graph above them, the note down the whole left.
        right = QSplitter(Qt.Orientation.Vertical, root)
        right.setObjectName("splitter")
        right.setHandleWidth(int(BORDER_PX))
        right.setChildrenCollapsible(False)
        right.addWidget(graph_panel)
        right.addWidget(bottom)
        right.setStretchFactor(0, 58)
        right.setStretchFactor(1, 42)
        right.setSizes([460, 340])

        splitter = QSplitter(Qt.Orientation.Horizontal, root)
        splitter.setObjectName("splitter")
        splitter.setHandleWidth(int(BORDER_PX))
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(note_panel)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 34)
        splitter.setStretchFactor(1, 66)
        # Wide enough that "qwen2.5:3b online", "thinking" and both buttons
        # share the status row without anyone giving way.
        splitter.setSizes([420, 780])
        root_layout.addWidget(splitter, 1)

    def _section(self, parent: QWidget) -> QFrame:
        """One framed part of the window, with its own padding inside it.

        The window used to be padded once, around everything; now each part
        carries its own, so the border and the space inside it belong to the
        same thing and cannot drift apart when the layout changes.
        """
        panel = QFrame(parent)
        panel.setObjectName("panel")
        panel.setFrameShape(QFrame.Shape.NoFrame)   # the border is drawn by QSS
        column = QVBoxLayout(panel)
        column.setContentsMargins(SECTION_PAD, SECTION_PAD, SECTION_PAD, SECTION_PAD)
        column.setSpacing(PAD)
        return panel

    def _action_button(self, parent: QWidget, text: str, handler) -> QToolButton:
        button = QToolButton(parent)
        button.setObjectName("action")
        button.setText(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        # Never squeezed narrower than its own word: a row that runs out of
        # room used to clip "say" down to "sav".
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        button.clicked.connect(handler)
        return button

    def _build_web(self) -> None:
        page = self.web.page()
        page.setBackgroundColor(QColor("#18181b"))
        settings = page.settings()
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True
        )
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.ShowScrollBars, False
        )

        self._inject_webchannel_script(page)

        self.bridge = Bridge(self._graph_json, self)
        self.bridge.openNoteRequested.connect(self.open_note)
        self.bridge.selectionCleared.connect(self._on_selection_cleared)
        self.bridge.frontendLoaded.connect(self._on_frontend_ready)

        self.channel = QWebChannel(page)
        self.channel.registerObject("bridge", self.bridge)
        page.setWebChannel(self.channel)

        index = self.project_dir / "frontend" / "index.html"
        self.web.setUrl(QUrl.fromLocalFile(str(index)))

    @staticmethod
    def _inject_webchannel_script(page) -> None:
        """Ship Qt's own qwebchannel.js into the page before it loads."""
        source = QFile(":/qtwebchannel/qwebchannel.js")
        if not source.open(QIODevice.OpenModeFlag.ReadOnly):
            print("warning: qwebchannel.js resource not found", file=sys.stderr)
            return
        code = bytes(source.readAll().data()).decode("utf-8")
        source.close()

        script = QWebEngineScript()
        script.setName("qwebchannel.js")
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setRunsOnSubFrames(False)
        script.setSourceCode(code)
        page.scripts().insert(script)

    # --------------------------------------------------------------- notes

    def open_note(self, key: str) -> None:
        """Open a note by its file name or by the title a graph node carries."""
        target = key if self.notes.has(key) else self.notes.name_for_title(key)
        if not target:
            return
        self._leave_draft(going_to=target)
        if target == self._current:
            # Already open — but a command may just have appended to it on
            # disk, and an editor showing yesterday's text would quietly save
            # it back over the new entry. Reload whenever the file moved on.
            content = self.notes.content(target)
            if content != self.editor.toPlainText():
                self._loading = True
                self.editor.setPlainText(content)
                self.editor.move_to_end()
                self._loading = False
                self._dirty = False
            self._push_selection()
            return

        self.save_current()

        self._loading = True
        self._current = target
        self._pane.setCurrentWidget(self.editor)
        self.editor.setPlainText(self.notes.content(target))
        self.editor.move_to_end()
        self._loading = False
        self._dirty = False

        self._update_window_title()
        self._push_selection()
        self.editor.setFocus()

    def _add_or_cancel(self) -> None:
        """One button: it makes a note, and while that note is new it undoes it."""
        if self._drafting:
            self.cancel_draft()
        else:
            self.new_note()

    def new_note(self) -> None:
        """Open a fresh, empty note. The title is typed after the "@"."""
        self.save_current()
        created = self.notes.create()
        if not created:
            return
        self._before_draft = self._current
        self.editor.set_note_names(self.notes.titles())
        self._sync_graph(force=True)
        self.open_note(created)
        # From here the same button backs out of what it just made.
        self._drafting = created
        self.add_button.setText("cancel")
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfLine)
        self.editor.setTextCursor(cursor)
        self.editor.setFocus()

    def cancel_draft(self) -> None:
        """Throw away the note that was just made and go back."""
        name, self._drafting = self._drafting, None
        self.add_button.setText("add new")
        if name is None:
            return
        # Let go of it first: saving now would only write it back.
        self._loading = True
        self.editor.setPlainText("")
        self._loading = False
        self._dirty = False
        self._current = None
        # Untouched drafts are removed outright; anything typed into it is
        # kept in the trash, because that is someone's writing.
        if not self.notes.discard(name):
            self.notes.delete(name)
        self.after_notes_changed()
        self.log(f"cancelled the new note ({name})")
        back = self._before_draft
        self._before_draft = None
        if back and self.notes.has(back):
            self.open_note(back)
        else:
            self.close_note()

    def _leave_draft(self, going_to: str | None = None) -> None:
        """Walking away from an untouched draft leaves nothing behind.

        Clicking add new and then clicking a node used to strand an empty
        Untitled note in the folder — that is where they came from.
        """
        name = self._drafting
        if name is None or name == going_to:
            return
        self._drafting = None
        self.add_button.setText("add new")
        if self.notes.discard(name):
            self.after_notes_changed()

    # ------------------------------------------------------------- logging

    def log(self, message: str) -> None:
        """One line per event, on the console and in voice.log next to main.py."""
        stamp = strftime("%H:%M:%S")
        print(f"[{stamp}] {message}", flush=True)
        try:
            with (self.project_dir / "voice.log").open("a", encoding="utf-8") as file:
                file.write(f"{strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
        except OSError:
            pass

    # ---------------------------------------------------------------- chat

    def _on_chat(self, sentence: str) -> None:
        """A sentence typed into the chat pane. It is already for mira, so no
        wake word is needed, and the note pane follows whatever it does.

        Chat lines are read like spoken ones (``heard=True``): a sentence with
        nothing recognisable in it goes to a model instead of being dumped into
        the open note, so chatting cannot dirty a note by accident.
        """
        self._chat_append("you", sentence)
        self._heard_it = False      # typed, so the answer stays on the screen
        body = strip_wake_word(sentence, heard=True)
        if body is not None and not body.strip():
            # Just "mira": answer the way a person would, name and all.
            self._armed_until = monotonic() + ARMED_SECONDS
            self._say(self._greet(), hold=False)
            return
        thinking = self._thinking
        done = self.run_command(
            sentence, heard=True, needs_wake_word=False, in_note=False
        )
        if done is None and self._thinking > thinking:
            return  # a model is reading it; _on_model_answer has the last word
        if done is None:
            self._say(f'heard "{_shorten(sentence)}"', hold=False)

    def _chat_append(self, who: str, text: str, remember: bool = True) -> None:
        """One line per turn. Sides tell the speakers apart, not name tags:
        what you said sits on the right, what mira answered on the left, and a
        little air opens up wherever the speaker changes.

        This is also where the conversation is remembered — whatever appears
        here *is* the conversation, whichever path put it there. Only the held
        waiting line is left out; "thinking 6s" is not something anyone said.
        """
        if remember:
            self._remember(who, text)
        if self._pending_block is not None and who == "mira":
            # The line was already held for this answer: fill it, don't add.
            self._set_pending(text)
            self._pending_block = None
            return
        cursor = self.chat_log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        follows = self.chat_log.document().characterCount() > 1
        if follows:
            cursor.insertBlock()
        block = QTextBlockFormat()
        block.setAlignment(
            Qt.AlignmentFlag.AlignRight if who == "you" else Qt.AlignmentFlag.AlignLeft
        )
        if follows and who != self._chat_last_who:
            block.setTopMargin(NAV_GAP)
        cursor.setBlockFormat(block)
        cursor.insertText(text)
        self.chat_log.setTextCursor(cursor)
        self._chat_last_who = who
        scrollbar = self.chat_log.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    # -------------------------------------------------------------- memory

    def _load_memory(self) -> dict:
        try:
            data = json.loads((self.project_dir / "mira.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_memory(self) -> None:
        try:
            (self.project_dir / "mira.json").write_text(
                json.dumps(self._memory, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _greet(self) -> str:
        """What "mira" alone gets back. With a name remembered, the greeting
        follows the clock; without one it stays a plain yes."""
        name = self._memory.get("name", "")
        if not name:
            return "yes"
        hour = localtime().tm_hour
        period = (
            "pagi" if 4 <= hour < 11
            else "siang" if hour < 15
            else "sore" if hour < 19
            else "malam"
        )
        return f"{period} {name}"

    def _start_thinking(self) -> None:
        """A model is working: hold the line mira's answer will take, and
        close the doors so a second sentence cannot pile onto an unfinished
        one."""
        self._thinking += 1
        self.chat_input.setEnabled(False)
        if self._pending_since is None:
            self._pending_since = monotonic()
            self._set_pending("thinking")
        self._pending_timer.start()

    def _stop_thinking(self) -> None:
        self._thinking = max(0, self._thinking - 1)
        if self._thinking:
            return
        self._pending_timer.stop()
        self._pending_since = None
        self.chat_input.setEnabled(True)
        self.chat_input.setFocus()
        # The answer replaces the held line as it is appended. Anything still
        # holding once this turn of the loop is over had no answer coming.
        QTimer.singleShot(0, self._clear_pending)

    def _tick_pending(self) -> None:
        """"thinking", then the wait said out loud once it is long enough."""
        if self._pending_since is None:
            return
        waited = monotonic() - self._pending_since
        if waited < 4.0:
            self._set_pending("thinking")
        else:
            self._set_pending(f"thinking {int(waited)}s")

    def _set_pending(self, text: str) -> None:
        """Write the held line, making it the first time round."""
        if self._pending_block is None:
            self._chat_append("mira", text, remember=False)
            self._pending_block = self.chat_log.document().blockCount() - 1
            return
        block = self.chat_log.document().findBlockByNumber(self._pending_block)
        if not block.isValid():
            self._pending_block = None
            return
        cursor = QTextCursor(block)
        cursor.movePosition(
            QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor
        )
        cursor.insertText(text)
        scrollbar = self.chat_log.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _clear_pending(self) -> None:
        """Take the held line away when nothing came to fill it."""
        if self._pending_block is None:
            return
        block = self.chat_log.document().findBlockByNumber(self._pending_block)
        self._pending_block = None
        if not block.isValid():
            return
        cursor = QTextCursor(block)
        cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
        cursor.removeSelectedText()

    def _probe_status(self) -> None:
        """Find out, off the UI thread, who could answer right now."""

        def probe() -> None:
            online = False
            try:
                socket.create_connection(("api.anthropic.com", 443), timeout=3).close()
                online = True
            except OSError:
                pass
            try:
                self.statusProbed.emit(online, self.brain.available())
            except Exception:
                # The window closed while we were out probing. Qt reports a
                # half-destroyed signal in more than one way, so catch them
                # all: this thread has nothing left to report to.
                pass

        threading.Thread(target=probe, daemon=True).start()

    def _on_status_probed(self, online: bool, brain_ready: bool) -> None:
        self._online = online
        self._brain_ready = brain_ready
        self.model_status.setText(self._reader_label(online, brain_ready))

    def _reader_label(self, online: bool, brain_ready: bool) -> str:
        """Who reads the next sentence, said in two words.

        A chosen reader wins over an available one: after "pake qwen" the row
        has to say qwen, or the answer and the label disagree about what the
        app is doing.
        """
        claude = online and self.cloud.available()
        if self._reader == "claude":
            reading = "claude online" if claude else ""
        elif self._reader == "qwen":
            reading = f"{self.brain.model} lokal" if brain_ready else ""
        elif claude:
            reading = "claude online"
        elif brain_ready:
            reading = f"{self.brain.model} lokal"
        else:
            reading = ""
        if reading:
            return reading
        # Nobody is reading: say so, and say whether the line is even up.
        return "rules only" if online else "rules only offline"
        # The layout may not shrink this below its text: the reply next to it
        # is the one that gets elided when the row runs out of room.
        self.model_status.setMinimumWidth(self.model_status.sizeHint().width())

    # --------------------------------------------------------------- voice

    def log_action(self, record: dict) -> None:
        """One line per tool run, as JSON, in actions.log next to main.py.

        voice.log tells the story in sentences; this is the same events in a
        shape a script can read back — which tool ran, what it was aimed at,
        what it answered, and whether it worked.
        """
        record = {"at": strftime("%Y-%m-%d %H:%M:%S"), **record}
        try:
            with (self.project_dir / "actions.log").open("a", encoding="utf-8") as file:
                file.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def last_action(self, tools: tuple[str, ...]) -> dict | None:
        """The newest logged action done by one of these tools, if it worked.

        Undo reads this rather than the conversation: what was said and what
        was done are not the same thing, and only one of them is a fact.
        """
        for record in reversed(self._log_records()):
            if record.get("tool") in tools and record.get("success"):
                return record
        return None

    def _log_records(self) -> list[dict]:
        """The tail of actions.log, parsed. Empty when there is none yet."""
        path = self.project_dir / "actions.log"
        try:
            with path.open("rb") as file:
                file.seek(0, 2)
                # The log only grows; reading its tail keeps this cheap no
                # matter how long the app has been in use.
                file.seek(max(0, file.tell() - LOG_TAIL_BYTES))
                raw = file.read().decode("utf-8", "ignore")
        except OSError:
            return []
        found: list[dict] = []
        for line in raw.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue      # a half-written line at the tail edge
            if isinstance(record, dict):
                found.append(record)
        return found

    def recent_actions(self, limit: int = RECENT_ACTIONS) -> list[str]:
        """The last few things that really happened, for the planner to read.

        "balikin yang tadi gue hapus" needs to know what that was. The chat
        history holds what was *said*; this holds what was *done*, and the two
        are not the same — a sentence can be answered by a tool that aimed
        somewhere else than the words suggest.
        """
        said: list[str] = []
        for record in self._log_records()[-limit * 2:]:
            what = record.get("tool", "")
            if what == "rules":
                # The rules carried it out themselves, so there is no tool
                # name — but opening or linking a note is still something
                # that happened, and "yang tadi" may well mean that one.
                what = record.get("intent", "")
            if not what:
                continue
            aimed = record.get("note") or " ".join(record.get("mentions") or [])
            result = (record.get("result") or [""])[0]
            said.append(
                f"{what} {aimed}".strip()
                + (f" -> {result}" if result else "")
                + ("" if record.get("success", True) else " (gagal)")
            )
        return said[-limit:]

    def toggle_voice(self) -> None:
        """Switch the microphone on or off. Off is the state at startup."""
        if self.voice.running:
            self.voice.stop()
            self.log("microphone off")
        else:
            self.log("microphone on")
            # With Claude on call, mis-heard names get repaired after the fact,
            # so the small, fast Whisper wins; alone, accuracy has to come
            # first and the large model earns its wait.
            with_claude = self._online and self.cloud.available()
            size = self._whisper or (FAST_MODEL_SIZE if with_claude else MODEL_SIZE)
            self.voice.start(size)
            # Wake the local model too, so it is warm if the rules give up.
            self.brain.start_server()
            readers = [name for name, ready in (
                ("claude", with_claude),
                (self.brain.model, self.brain.available()),
            ) if ready]
            self.log(f"whisper {size}; rules first, then "
                     f"{' then '.join(readers) or 'nothing else'}")
            self._probe_status()  # the server may still be waking up

    def _on_voice_state(self, state: str) -> None:
        self.voice_button.setText(
            {
                "off": "voice",
                "loading": "starting",
                "listening": "listening",
                "thinking": "thinking",
                "missing": "no mic",
            }.get(state, "voice")
        )
        if state in ("off", "missing"):
            self._say("")

    def _on_speaking(self, speaking: bool) -> None:
        """While someone is talking, mira's screen shows it is listening.

        The status row used to carry these dots, squeezed beside the buttons;
        the screen is what that row never had room to be.
        """
        if speaking:
            self.show_response("listening", hold=False)
        elif self.response.text() == "listening":
            self.show_response("")

    # The row next to the voice button only ever answers "mira?" with yes;
    # everything else about the microphone lives on mira's own screen.
    _BLIPS = ("yes",)

    def _say(self, message: str, hold: bool = True) -> None:
        """Answer in the chat; keep only the microphone's blips on the row."""
        if message and message != "•••":
            self._chat_append("mira", message)
        self.voice_status.setText(message if message in self._BLIPS else "")
        self._reply_token += 1
        token = self._reply_token
        if message and hold:
            QTimer.singleShot(
                REPLY_MS, lambda: self._clear_reply(token)
            )

    def _clear_reply(self, token: int) -> None:
        if token == self._reply_token and not self._awaiting_command():
            self.voice_status.setText("")

    def _awaiting_command(self) -> bool:
        return monotonic() < self._armed_until

    def speak(self, text: str) -> bool:
        """Say something out loud, after the tools have been verified.

        Three settings, because both answers are reasonable and only the owner
        knows which one they want: "on" reads every answer, "mic" reads only
        what was asked out loud, "off" reads nothing.
        """
        want = self._memory.get("speak", "on")
        if not text or want == "off" or not self.speaker.available():
            return False
        if want == "mic" and not self._heard_it:
            return False
        # Numbers last: "16000" out of a note reads as English digits from an
        # English voice, "enam belas ribu" reads as Indonesian from any voice.
        text = in_words(text)
        self.log(f"say: {text}")
        try:
            return self.speaker.speak(text)
        except Exception as bad:
            # A missing audio device must not take a note down with it. The
            # work is already done and already on the screen; the voice is the
            # least important part of this.
            self.log(f"tts failed: {bad}")
            return False

    def set_speak(self, value: str) -> None:
        """How much is read out loud: "on", "mic" or "off".

        A setting, not a memory: it lives in the same file but it is the app's
        business, so it stays out of what mira thinks she was told.
        """
        if value in ("on", "nyala", "hidup"):
            want = "on"
        elif value in ("mic", "suara", "voice"):
            want = "mic"
        else:
            want = "off"
        self._memory["speak"] = want
        self._save_memory()
        if want != "on":
            self.speaker.stop()
        self._show_speak()

    # ---------------------------------------------------------------- music

    def _music_command(self, action: str, query: str, sentence: str) -> str | None:
        """One music verb from the rules: run it, then answer for it."""
        said = self.run_music(action, query)
        if said is None:
            return None
        self.log(f'heard "{sentence}" -> music {action}: {said}')
        self._say(said)
        self.speak(said)
        return "music"

    def run_music(self, action: str, query: str = "") -> str | None:
        """The player, one verb at a time, answered from what really happened.

        Every claim here is the player's or the disk's, never the parser's:
        "play" answers with the track that really started, "download" with
        the file that really landed.
        """
        if action == "play":
            if not query and self.music.loaded() and self.music.resume():
                self._show_music()
                return f"lanjut {self.music.current()}"
            name = self.music.play(query)
            if not name:
                return self.music.last_error
            self._show_music()
            return f"muter {name}"
        if action == "pause":
            paused = self.music.pause()
            self._show_music()
            return "ok pause" if paused else "gak ada yang muter"
        if action == "resume":
            went = self.music.resume()
            self._show_music()
            return "lanjut" if went else "gak ada yang bisa dilanjut"
        if action == "stop":
            self.music.stop()
            self.show_response("")
            return "ok stop"
        if action in ("next", "previous"):
            name = self.music.next() if action == "next" else self.music.previous()
            self._show_music()
            return f"muter {name}" if name else "gak ada lagu lain"
        if action == "list":
            found = [path.stem for path in self.music.scan()]
            return (f"{len(found)} lagu. " + ". ".join(found[:8]) if found
                    else "folder Music masih kosong")
        if action == "rename":
            wanted, _, fresh = query.partition("|")
            name, why = self.music.rename(wanted.strip(), fresh.strip())
            if not name:
                return why
            self._mirror_music()
            self._show_music()
            return f"ok jadi {name}"
        if action == "download":
            # The link from the sentence when it carried one, else from the
            # clipboard. The fetch itself runs on its own thread: a stream
            # download takes long enough that a frozen window looks broken.
            url = query or QApplication.clipboard().text().strip()

            def fetch() -> None:
                name, why = self.music.download(url)
                self.musicDownloaded.emit(name, why)

            threading.Thread(target=fetch, daemon=True).start()
            self.show_response("downloading", hold=False)
            return "ok lagi download. nanti aku kabarin"
        return None

    def _on_music_downloaded(self, name: str, why: str) -> None:
        """The worker came back: say what really landed, or really did not."""
        if self.response.text() == "downloading":
            self.show_response("")
        if not name:
            self.log(f"music download refused: {why}")
            self._chat_append("mira", why)
            self.speak(why)
            return
        self.log(f"music downloaded: {name}")
        self._mirror_music()
        self._chat_append("mira", plain_text(f"selesai. {name} masuk Music"))
        self.speak(plain_text(f"selesai {name} sudah masuk"))

    def _mirror_music(self) -> None:
        """The library as a note, so the graph has a @Music node to show.

        The folder stays the truth — this page is redrawn from it, list and
        all, so writing into it by hand is writing into sand. It only exists
        at all once there is a track to list.
        """
        tracks = self.music.scan()
        if not tracks:
            return
        name = self.notes.name_for_title("Music") or self.notes.create("Music")
        if name is None:
            return
        lines = ["@Music", "",
                 "daftar ini diatur otomatis dari folder Music"]
        lines += [
            f"{index}. {plain_text(path.stem)}"
            for index, path in enumerate(tracks, 1)
        ]
        body = "\n".join(lines) + "\n"
        if self.notes.content(name) != body and self.notes.save(name, body):
            self.after_notes_changed()

    def _music_button(self, action: str) -> None:
        """A click on the player. Buttons act and the screen answers — the
        chat is not told, because the result is already in front of the eyes."""
        if action == "toggle":
            if self.music.playing():
                self.music.pause()
            else:
                self.music.resume()
        elif action == "repeat":
            self.music.repeat = not self.music.repeat
        elif action == "next":
            self.music.next()
        elif action == "previous":
            self.music.previous()
        self._show_music()

    def _on_seek(self) -> None:
        self.music.seek(self.seek.value())
        self._show_music()

    def _show_music(self) -> None:
        """Mira's screen while something plays: the song, where it is, and
        the hands to move it."""
        if not self.music.loaded():
            for widget in self._music_controls:
                widget.hide()
            return
        at, length = self.music.clock()
        clock = (f"\n{at // 60}.{at % 60:02d} / {length // 60}.{length % 60:02d}"
                 if length else "")
        self.show_response(f"{self.music.current()}{clock}", hold=False)
        for widget in self._music_controls:
            widget.show()
        if not self.seek.isSliderDown():
            self.seek.setRange(0, max(length, 1))
            self.seek.setValue(at)
        self.play_button.setText("pause" if self.music.playing() else "play")
        self.repeat_button.setText(
            "repeat on" if self.music.repeat else "repeat off")
        self._music_timer.start()

    # ----------------------------------------------------- mira's own screen

    def show_response(self, text: str, hold: bool = True) -> None:
        """Put something on mira's screen, in her own words and large.

        The chat is the transcript; this is the one thing worth looking up at.
        It falls back to the dots on its own, so the screen is never left
        showing an answer to a question nobody remembers asking.
        """
        self.response.setText(text or RESPONSE_IDLE)
        self._response_token += 1
        token = self._response_token
        if text and hold:
            QTimer.singleShot(RESPONSE_MS, lambda: self._rest_response(token))

    def _rest_response(self, token: int) -> None:
        if token == self._response_token:
            self.response.setText(RESPONSE_IDLE)

    def _set_reminder(self, clock: str, text: str, sentence: str) -> str | None:
        """Keep a reminder, or ask for the one thing that is missing.

        Nothing is written to a note on the way: a reminder is its own kind of
        thing, and reading it as an entry is what put "reminder jam 1035" in
        @Pengeluaran.
        """
        when = read_when(clock) if clock else None
        if when is None:
            self._pending_time = text
            self.log(f'heard "{sentence}" -> reminder without an hour')
            self._say("jam berapa")
            self.speak("jam berapa")
            self._armed_until = monotonic() + ARMED_SECONDS
            # Answered, even though nothing was kept: without this the caller
            # would decide nobody had understood and write "heard ..." over
            # the question that was just asked.
            return "remind"
        if not text:
            text = "pengingat"
        taken = self.booked_at(when)
        if taken:
            # A minute holds one thing. Two meetings at 11.21 is a mistake to
            # refuse, not a list to quietly grow.
            said = f"jam {when.strftime('%H.%M')} udah ada {taken}"
            self.log(f'heard "{sentence}" -> slot taken: {taken}')
            self._say(said)
            self.speak(in_words(said))
            # Handled, even though refused: the refusal is the answer, and
            # the caller must not write "heard ..." over it. It is not
            # "remind" — a refused alarm must not leave a checkbox behind.
            return "refused"
        if not self.add_reminder(when, text):
            self.log(f'heard "{sentence}" -> could not keep the reminder')
            self._say("gagal simpan pengingat")
            return None
        said = f"{when.strftime('%H.%M')} {text}"
        self.log(f'heard "{sentence}" -> reminder {when.strftime(STAMP_FORMAT)}: {text}')
        self._say(f"ok ingetin {said}")
        self.speak(f"ok saya ingetin {in_words(text)} jam {in_words(when.strftime('%H.%M'))}")
        self.show_response(said)
        return "remind"

    def _note_the_reminder(self, title: str, clock: str, text: str) -> None:
        """A reminder asked for with an @: the note it wanted, plus the line.

        The note is made once and appended to after that; the entry is a
        checkbox so a finished meeting can be ticked off by hand.
        """
        name = self.notes.name_for_title(title) or self.notes.create(title)
        if name is None:
            return
        when = read_when(clock)
        line = f"[0] {text} {when.strftime('%H.%M')}" if when else f"[0] {text}"
        if not self.commands.append_line(name, line.strip()):
            self.log(f"could not write the reminder into @{title}")
            return
        self.editor.set_note_names(self.notes.titles())
        self.voice.set_vocabulary(self.notes.titles())
        self._sync_graph(force=True)
        self.open_note(name)
        self._chat_append("mira", f"ok @{self.notes.title_of(name) or title}")

    def reminders(self) -> list[dict]:
        """What is waiting to be said, oldest first."""
        kept = self._memory.get("reminders")
        return [item for item in kept if isinstance(item, dict)] if isinstance(kept, list) else []

    def booked_at(self, when: datetime) -> str:
        """What already holds this minute, or "" when it is free."""
        stamp = when.strftime(STAMP_FORMAT)
        for item in self.reminders():
            if item.get("at") == stamp:
                return item.get("text", "") or "sesuatu"
        return ""

    def add_reminder(self, when: datetime, text: str) -> bool:
        """Keep one reminder on disk. True once it is really there."""
        kept = self.reminders()
        kept.append({"at": when.strftime(STAMP_FORMAT), "text": text})
        kept.sort(key=lambda item: item.get("at", ""))
        self._memory["reminders"] = kept
        self._save_memory()
        return any(item.get("text") == text for item in self.reminders())

    def _check_reminders(self) -> None:
        """Anything due says itself: on the screen, out loud, and in the chat."""
        due, waiting = [], []
        now = datetime.now()
        for item in self.reminders():
            when = _read_stamp(item.get("at", ""))
            (due if when is not None and when <= now else waiting).append(item)
        if not due:
            return
        self._memory["reminders"] = waiting
        self._save_memory()
        for item in due:
            said = f"{item.get('at', '').split(' ')[-1]} {item.get('text', '')}".strip()
            self.log(f"reminder: {said}")
            self.show_response(said, hold=False)
            self._chat_append("mira", said)
            QApplication.beep()
            # Spoken whatever the setting says about typing: a reminder nobody
            # asked for in this moment is the one thing worth interrupting for.
            was, self._heard_it = self._heard_it, True
            self.speak(f"pengingat {in_words(item.get('text', ''))}")
            self._heard_it = was

    def speaking(self) -> str:
        """How much is being read out loud right now."""
        return self._memory.get("speak", "on")

    def set_tts(self, prefer: str) -> str:
        """Change the speaking voice now, and remember it for next time."""
        picked = self.speaker.repick(prefer)
        if picked:
            self._memory["tts_voice"] = picked
            self._save_memory()
        return picked

    def searching(self) -> bool:
        """May a question be looked up on the web? Off means fully offline."""
        return self._memory.get("web", "on") != "off"

    def set_web(self, value: str) -> None:
        """Whether questions may reach the internet. A setting, not a memory.

        Worth being deliberate about: with this on, the question typed or
        spoken here leaves the machine, and each search is billed on top of
        the tokens. Off puts the app back to answering from what it knows.
        """
        self._memory["web"] = "off" if value in ("off", "mati", "matikan") else "on"
        self._save_memory()

    def toggle_speak(self) -> None:
        """The button next to voice: mira's own voice, on or off."""
        self.set_speak("off" if self.speaking() != "off" else "on")

    def _show_speak(self) -> None:
        """The button says what will happen, the same way voice does."""
        want = self.speaking()
        # Both directions, every time: a button that was disabled once when no
        # engine was found must come back the moment one is there.
        self.speak_button.setEnabled(self.speaker.available())
        if not self.speaker.available():
            self.speak_button.setText("no voice")
            return
        self.speak_button.setText({"on": "say", "mic": "say mic"}.get(want, "muted"))

    def _on_transcript(self, sentence: str) -> None:
        """Whatever was heard. "mira" alone answers and waits for the rest."""
        # Speaking over mira stops her: the newest sentence is the one that
        # matters, and hers was only a report of something already done.
        self.speaker.stop()
        self._heard_it = True
        if self._thinking:
            # One thing at a time: while a model is reading, new sentences
            # would race the answer into the same notes.
            self.log(f'heard "{sentence}" -> busy, ignored')
            return
        replying = self._awaiting_command()
        self._armed_until = 0.0

        if not replying:
            body = strip_wake_word(sentence, heard=True)
            if body is None:
                # Not addressed to mira. Stay quiet unless it sounded like an
                # order, in which case say what was missing.
                self.log(f'heard "{sentence}" -> ignored, no wake word')
                self._say("say mira first" if self._sounds_like_an_order(sentence) else "")
                return
            if not body.strip():        # just "mira" / "hi mira"
                self._armed_until = monotonic() + ARMED_SECONDS
                self.log(f'heard "{sentence}" -> waiting for the next sentence')
                self._chat_append("you", f"@voice {sentence}")
                self._say(self._greet(), hold=False)
                return

        # Anything addressed to mira belongs in the chat, marked as having
        # come through the microphone: when whisper mangles a word — "Kekuen"
        # for "ke qwen" — the tag says where the mangling happened.
        self._chat_append("you", f"@voice {sentence}")
        thinking = self._thinking
        done = self.run_command(sentence, heard=True, needs_wake_word=not replying)
        if done is None and self._thinking > thinking:
            return  # a model is reading it; _on_model_answer has the last word
        if done is None:
            # Show what was actually heard: that is the only way to tell a
            # mis-heard word from a command it does not know. Keep listening,
            # so the sentence can simply be said again.
            self._armed_until = monotonic() + ARMED_SECONDS
            body = strip_wake_word(sentence, heard=True) or sentence
            self._say(f'heard "{_shorten(body)}"', hold=False)

    def _sounds_like_an_order(self, sentence: str) -> bool:
        """Did this look like a command that simply forgot the wake word?"""
        command = self.commands.parse(
            sentence, needs_wake_word=False, heard=True
        )
        return command is not None

    def run_command(
        self,
        sentence: str,
        heard: bool = False,
        needs_wake_word: bool = True,
        in_note: bool = True,
    ) -> str | None:
        """File a "mira ..." sentence into a note. Returns the note written to.

        ``in_note`` is False for the chat pane, where there is no command line
        to take back out of the note.
        """
        if not heard and in_note:
            self._drop_command_line(sentence)
        self.save_current()

        # The hour a reminder was missing. Anything else drops the question.
        if self._pending_time:
            text, self._pending_time = self._pending_time, ""
            when = read_when(sentence)
            if when is not None:
                return self._set_reminder(when.strftime(STAMP_FORMAT), text, sentence)

        # An answer to "maksud kamu buat?" — yes runs the sentence as it was
        # meant, no drops it. Only the very next sentence counts as an answer.
        if self._pending_fix:
            fixed, self._pending_fix = self._pending_fix, ""
            said = answered_yes(sentence)
            if said is True:
                self.log(f'heard "{sentence}" -> yes, running "{fixed}"')
                return self.run_command(fixed, heard=True, needs_wake_word=False,
                                        in_note=False)
            if said is False:
                self._say("ok gak jadi")
                return None

        current_title = self.notes.title_of(self._current) if self._current else None

        command = self.commands.parse(
            sentence,
            fallback_note=current_title,
            heard=heard,
            needs_wake_word=needs_wake_word,
        )

        # Sentences about the app itself are answered by the rules first, and
        # never handed to a model: switching reader or turning the microphone
        # off must not depend on the reader currently chosen, or a weak one
        # can trap you — "pake claude" would have to be understood by qwen.
        if command is not None and command.kind in (
            "voice", "speak", "setting", "name", "recall", "clock", "remind",
            "agenda", "music"
        ):
            return self._carry_out(command, sentence)

        # Then the sentences the rules can carry out exactly: "open @X",
        # "buat baru @X", one checkbox into a note named with a literal @.
        # Nothing was guessed in those, so a model would only add a second of
        # waiting and a bill. Claude is the escalation, not the doorman.
        if is_instant(command, sentence) and self._targets_exist(command):
            self.log(f'heard "{sentence}" -> rules, no model needed')
            # Logged under the tool that would have done the same job. The
            # rules got there first, but "batalin" and "yang tadi" must not
            # have to know which door the work came through.
            self.log_action({
                "route": "rules", "intent": command.kind,
                "tool": RULES_TOOLS.get(command.kind, "rules"),
                "note": command.target, "mentions": command.mentions,
                "match": "", "value": "", "ms": 0, "result": [], "success": True,
            })
            return self._carry_out(command, sentence)

        # Everything else goes to the agent when a model can plan: it sees the
        # notes, the amounts and what was said before, so it can tell a
        # question from an instruction. The rules stay for offline and for
        # whatever the agent cannot plan.
        if self._plan_it(sentence, current_title):
            return None
        if command is None:
            # No model is asked on this thread: an answer can take seconds, and
            # a window that stops repainting while someone is talking to it
            # looks broken. The reply arrives in _on_model_answer instead.
            if self._ask_a_model(sentence, current_title):
                return None
            self.log(f'heard "{sentence}" -> not understood')
            return None
        if command.kind == "ask":
            # A question never touches the notes; the answer is chat only.
            if not self._ask_a_question(command.text, sentence):
                self.log(f'heard "{sentence}" -> nobody to ask')
            return None
        if command.kind == "compose":
            if not self._ask_to_compose(command, sentence):
                self.log(f'heard "{sentence}" -> nobody to write it')
            return None
        return self._carry_out(command, sentence)

    def _targets_exist(self, command) -> bool:
        """Do the notes this command names really exist?

        The rules only run alone when they are aiming at something real: a
        creation needs its title free, everything else needs it taken.
        """
        taken = self.notes.name_for_title(command.target) is not None
        if command.kind == "create":
            return not taken
        if not taken:
            return False
        return all(
            self.notes.name_for_title(name) is not None
            for name in command.mentions
        )

    def _carry_out(self, command, sentence: str) -> str | None:
        """Do what the sentence asked for, and answer for it in the chat.

        Every door in — chat, voice, a "mira ..." line in the editor — ends
        here, so this is where the reply is written too: "ok @Note", and under
        it the entry that was filed, so what happened is never a guess.
        """
        if command.kind == "voice":
            want_on = command.text == "on"
            if want_on != self.voice.running:
                self.toggle_voice()
            else:
                self.log(f'heard "{sentence}" -> voice already {command.text}')
            self._say(f"ok voice {command.text}")
            return command.text

        if command.kind == "remind":
            done = self._set_reminder(command.target, command.text, sentence)
            if done == "remind" and command.mentions:
                # "@reminder" written with an @ is a note asked for by name,
                # so the alarm gets a page too: the entry goes in as a
                # checkbox, to be ticked when the meeting is over.
                self._note_the_reminder(command.mentions[0], command.target,
                                        command.text)
            return done

        if command.kind == "music":
            return self._music_command(command.text, command.target, sentence)

        if command.kind == "agenda":
            # What is waiting, from the list itself. A model asked this
            # question invented a product-launch meeting out of thin air.
            waiting = [
                f"{item.get('at', '').split(' ')[-1]} {item.get('text', '')}".strip()
                for item in self.reminders()
            ]
            said = ". ".join(waiting) if waiting else "gak ada jadwal yang nunggu"
            self.log(f'heard "{sentence}" -> agenda: {len(waiting)}')
            self._say(said)
            self.speak(in_words(said))
            return "agenda"

        if command.kind == "clock":
            # The chat gets digits, the ear gets words: "23.00" and
            # "jam dua puluh tiga tepat" are the same fact, read differently.
            said = clock_now(command.text)
            self.log(f'heard "{sentence}" -> {said}')
            self._say(said)
            self.speak(say_clock(command.text))
            return "clock"

        if command.kind == "speak":
            self.set_speak(command.text)
            self.log(f'heard "{sentence}" -> mira speaks: {self.speaking()}')
            self._say(f"ok suara {self.speaking()}")
            return command.text

        if command.kind == "name":
            self.remember("name", command.text)
            self.log(f'heard "{sentence}" -> will call them {command.text}')
            self._say(f"ok {command.text}")
            return command.text

        if command.kind == "recall":
            # Asking never writes: this reads what is on disk and says it.
            name = self.memory().get("name", "")
            self.log(f'heard "{sentence}" -> recalled name {name or "(none)"}')
            self._say(f"nama lu {name}" if name else "gue belum tau nama lu")
            self.speak(f"nama kamu {name}" if name else "saya belum tahu nama kamu")
            return "recall"

        if command.kind == "setting":
            # The same doors the agent's tools use, so both paths agree.
            what, value = command.text.split(" ", 1)
            if what == "reader":
                self.set_reader(value)
                self.log(f'heard "{sentence}" -> reader {value}')
                self._say(f"ok pake {value}")
            elif what == "web":
                self.set_web(value)
                self.log(f'heard "{sentence}" -> web {value}')
                self._say(f"ok internet {value}")
            elif what == "tts":
                picked = self.set_tts(value)
                self.log(f'heard "{sentence}" -> tts voice {picked or "(no match)"}')
                self._say(f"ok suara {picked}" if picked
                          else "gak ada suara yang cocok di mesin ini")
                if picked:
                    self.speak(f"halo saya {picked}")
            else:  # whisper
                self.set_whisper(value)
                self.log(f'heard "{sentence}" -> whisper {value}')
                self._say(f"ok whisper {value}")
            return command.text

        if command.kind == "delete":
            name = self.notes.name_for_title(command.target)
            if name is None:
                self.log(f'heard "{sentence}" -> no note called {command.target}')
                return None
            if self._current == name:
                # Let go of it quietly; saving now would just recreate it.
                self._current = None
                self._loading = True
                self.editor.setPlainText("")
                self._loading = False
                self._dirty = False
                self._pane.setCurrentWidget(self.empty_state)
                self._update_window_title()
            if not self.notes.delete(name):
                self.log(f'heard "{sentence}" -> could not delete @{command.target}')
                return None
            self.editor.set_note_names(self.notes.titles())
            self.voice.set_vocabulary(self.notes.titles())
            self._sync_graph(force=True)
            self._push_selection()
            self.log(f'heard "{sentence}" -> deleted @{command.target}')
            self._say(f"ok hapus @{command.target}")
            self.speak(f"{command.target} sudah dihapus")
            return name

        if command.kind == "link":
            name = self.notes.name_for_title(command.target)
            other = command.mentions[0]
            if name is None or self.notes.name_for_title(other) is None:
                self.log(f'heard "{sentence}" -> cannot link {command.target} and {other}')
                return None
            if not self.commands.append_line(name, f"@{other}"):
                self.log(f'heard "{sentence}" -> could not write to {command.target}')
                return None
            self._sync_graph(force=True)
            self.open_note(name)
            self.log(f'heard "{sentence}" -> linked @{command.target} to @{other}')
            self._say(f"ok @{command.target} @{other}")
            return name

        if command.kind == "create":
            name = (
                self.notes.name_for_title(command.target) if command.target else None
            )
            if name is not None:
                # It already exists; making it again would only mean opening it.
                self.open_note(name)
                self.log(f'heard "{sentence}" -> @{command.target} already exists, opened')
                self._say(f"ok @{self.notes.title_of(name) or command.target}")
                self._then_compose(command, name, sentence)
                return name
            name = self.notes.create(command.target)
            if name is None:
                self.log(f'heard "{sentence}" -> could not create {command.target!r}')
                return None
            self.editor.set_note_names(self.notes.titles())
            self.voice.set_vocabulary(self.notes.titles())
            self._sync_graph(force=True)
            self.open_note(name)
            self.log(f'heard "{sentence}" -> created @{self.notes.title_of(name)}')
            cursor = self.editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            cursor.movePosition(QTextCursor.MoveOperation.EndOfLine)
            self.editor.setTextCursor(cursor)
            self._say(f"ok @{self.notes.title_of(name) or command.target}")
            self._then_compose(command, name, sentence)
            return name

        if command.kind == "open":
            name = self.notes.name_for_title(command.target)
            if name is None:
                self.log(f'heard "{sentence}" -> no note called {command.target}')
                return None
            self.open_note(name)
            self.log(f'heard "{sentence}" -> opened @{command.target}')
            self._say(f"ok @{command.target}")
            self.speak(f"{command.target} sudah dibuka")
            return name

        written = self.commands.apply(command)
        if written is None:
            self.log(f'heard "{sentence}" -> could not write to {command.target}')
            return None
        self.log(f'heard "{sentence}" -> @{command.target}: {command.line()}')
        self.editor.set_note_names(self.notes.titles())
        self._sync_graph(force=True)
        self.open_note(written)
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.editor.setTextCursor(cursor)
        title = self.notes.title_of(written) or command.target
        self._say(f"ok @{title}")
        entry = command.line()
        if entry not in ("[0]", "[0] "):
            # The reply shows what was filed, not just where.
            self._chat_append("mira", entry)
        # Read back from the note, not from the command: what is spoken has to
        # be what landed on the disk. The last line is not it — a note that
        # holds money keeps a "total" line under everything.
        filed = [
            line for line in self.notes.content(written).splitlines()
            if is_entry(line)
        ]
        if filed:
            self.speak(say_entry(title, filed[-1]))
        return written

    # ---------------------------------------------------------- the agent

    def _planners(self) -> list:
        """Who is good enough to plan with tools.

        Claude can hold the whole state and answer with a plan; the 3B local
        model cannot, and measured against the rules it plans worse than they
        parse. So it only gets the job when it is the reader on purpose, and
        otherwise stays what it has always been: the offline fallback.
        """
        if self._reader == "qwen":
            return self._readers()
        return [reader for reader in self._readers() if reader is self.cloud]

    def _plan_it(self, sentence: str, current_title: str | None) -> bool:
        """Let a model plan what this sentence should do to the app."""
        readers = [
            (reader, "claude" if reader is self.cloud else self.brain.model)
            for reader in self._planners()
        ]
        if not readers:
            return False

        body = strip_wake_word(sentence, heard=True) or sentence
        request = self.agent.request(body, current_title or "", list(self._history))
        self._start_thinking()

        def think() -> None:
            started = monotonic()
            for reader, name in readers:
                raw = plan_with(reader, request)
                plan = self.agent.validate(raw, body) if raw else None
                # How long the thinking took, for the action log: it is the
                # only number that says whether a route is worth its wait.
                self._plan_ms = int((monotonic() - started) * 1000)
                if plan is not None:
                    self.planReady.emit(plan, sentence, name)
                    return
            self.planReady.emit(None, sentence, "")

        threading.Thread(target=think, daemon=True).start()
        return True

    def _on_plan(self, plan, sentence: str, who: str) -> None:
        """A plan came back: run it, then decide whether one turn was enough.

        The loop lives here rather than inside the agent because a second turn
        means a second model call, and those may not happen on this thread.
        So one turn runs, and if the state says there is a safe next step, the
        worker is sent out again and this is entered a second time.
        """
        if plan is None:
            # No usable plan. The rules get their turn, on this thread — and
            # our own hold is released only afterwards, so the chat never
            # unlocks for the moment between the two attempts.
            self.log(f'heard "{sentence}" -> no plan, falling back to the rules')
            self._agent_state = None
            self._agent_outcome = None
            self._run_by_rules(sentence)
            self._stop_thinking()
            return

        body = strip_wake_word(sentence, heard=True) or sentence
        state = self._agent_state or AgentState(goal=body, intent=plan["intent"])
        outcome = self._agent_outcome or Outcome()
        self.agent.last_plan = plan   # the last thing a model asked for
        self.agent.route = {"route": who, "ms": self._plan_ms}
        self.log(f'"{sentence}" -> {who}: {plan["intent"]}, '
                 f'{len(plan["steps"])} step(s), turn {state.iterations + 1}, '
                 f'{self._plan_ms}ms')

        self.agent.act(plan, outcome, state)
        # Verified, then mended if it can be mended without asking anyone.
        while self.agent.recover(outcome, state):
            pass
        if outcome.changed:
            self.after_notes_changed()
        if self.agent.carry_on(outcome, state) and self._plan_again(state, sentence):
            self._agent_state = state
            self._agent_outcome = outcome
            self._set_pending("coba lagi")
            return

        self._agent_state = None
        self._agent_outcome = None
        self.agent.settle(plan, outcome, state)
        self._stop_thinking()
        self.log(f'   turn {state.iterations}, stop: {state.stop_reason}'
                 + (f', {state.recoveries} recovered' if state.recoveries else ''))
        if outcome.opened:
            self.open_note(outcome.opened)
            cursor = self.editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self.editor.setTextCursor(cursor)
        for line in outcome.lines:
            self.log(f'   -> {line}')
            self._chat_append("mira", line)
        if not outcome.lines:
            self._say(f'heard "{_shorten(sentence)}"', hold=False)
        else:
            self._say("")
        # Spoken last, and only from what the tools proved: the sentence is
        # built out of the same verified steps the chat lines came from.
        self.speak(say_outcome(state, outcome))
        self.show_response(_short_word(outcome, state))
        if outcome.failed:
            self._armed_until = monotonic() + ARMED_SECONDS

    def _plan_again(self, state, sentence: str) -> bool:
        """Ask for the steps still needed, off this thread. False if nobody can."""
        readers = [
            (reader, "claude" if reader is self.cloud else self.brain.model)
            for reader in self._planners()
        ]
        if not readers:
            state.stop_reason = "gak ada yang bisa mikir lagi"
            return False
        current_title = self.notes.title_of(self._current) if self._current else None
        request = self.agent.next_request(state, current_title or "")

        def think() -> None:
            started = monotonic()
            for reader, name in readers:
                raw = plan_with(reader, request)
                plan = self.agent.validate(raw, state.goal) if raw else None
                self._plan_ms = int((monotonic() - started) * 1000)
                if plan is not None and plan["steps"]:
                    self.planReady.emit(plan, sentence, name)
                    return
            # Nothing more to do, or nobody who could say what: end the turn
            # with what really happened rather than with another guess.
            self.planReady.emit(
                {"intent": state.intent, "reply": "", "steps": [], "asks": [],
                 "dropped": []},
                sentence, "",
            )

        threading.Thread(target=think, daemon=True).start()
        return True

    def _offer_a_fix(self, sentence: str) -> bool:
        """A sentence one slip away from a command becomes a question.

        "buar reminder besok" is not an order and correcting it silently would
        be a guess — one that writes to a note. So it is read back instead,
        and the next word decides.
        """
        near = near_verb(sentence)
        if near is None:
            return False
        typed, meant = near
        body = strip_wake_word(sentence, heard=True) or sentence
        self._pending_fix = body.replace(typed, meant, 1)
        self.log(f'heard "{sentence}" -> asking about "{typed}" as "{meant}"')
        self._say(f"maksud kamu {meant}")
        self.speak(f"maksud kamu {meant}")
        self._armed_until = monotonic() + ARMED_SECONDS
        return True

    def _run_by_rules(self, sentence: str) -> None:
        """The offline path: parse with the rules and carry it out."""
        current_title = self.notes.title_of(self._current) if self._current else None
        command = self.commands.parse(
            sentence, fallback_note=current_title, heard=True, needs_wake_word=False
        )
        if command is None:
            self._armed_until = monotonic() + ARMED_SECONDS
            if self._offer_a_fix(sentence):
                return
            self._say(f'heard "{_shorten(strip_wake_word(sentence, heard=True) or sentence)}"',
                      hold=False)
            return
        if command.kind == "ask":
            if not self._ask_a_question(command.text, sentence):
                self._say(f'heard "{_shorten(sentence)}"', hold=False)
            return
        if command.kind == "compose":
            if not self._ask_to_compose(command, sentence):
                self._say(f'heard "{_shorten(sentence)}"', hold=False)
            return
        if self._carry_out(command, sentence) is None:
            self._armed_until = monotonic() + ARMED_SECONDS
            self._say(f'heard "{_shorten(sentence)}"', hold=False)

    # -- what the agent is allowed to do to the app itself ------------------

    def eventFilter(self, watched, event) -> bool:
        """Keep the graph a little larger than what is shown of it.

        Its holder clips whatever falls outside, and what falls outside is the
        black edge the web engine leaves on its own surface.
        """
        if watched is self._holder and event.type() in (
            QEvent.Type.Resize, QEvent.Type.Show
        ):
            self.web.setGeometry(
                -WEB_BLEED, -WEB_BLEED,
                self._holder.width() + WEB_BLEED * 2,
                self._holder.height() + WEB_BLEED * 2,
            )
        return super().eventFilter(watched, event)

    def release_note(self, name: str) -> None:
        """Let go of a note that is about to be deleted, without saving it."""
        if self._current != name:
            return
        self._current = None
        self._loading = True
        self.editor.setPlainText("")
        self._loading = False
        self._dirty = False
        self._pane.setCurrentWidget(self.empty_state)
        self._update_window_title()

    def after_notes_changed(self) -> None:
        """The notes on disk changed: bring the editor, voice and graph along."""
        self.editor.set_note_names(self.notes.titles())
        self.voice.set_vocabulary(self.notes.titles())
        self._sync_graph(force=True)
        self._push_selection()

    def set_voice(self, on: bool) -> None:
        if on != self.voice.running:
            self.toggle_voice()

    def set_reader(self, value: str) -> None:
        self._reader = value
        self._memory["reader"] = value
        self._save_memory()
        # Say it now from what is already known; the probe only confirms it.
        self.model_status.setText(self._reader_label(self._online, self._brain_ready))
        self._probe_status()

    def set_whisper(self, value: str) -> None:
        self._whisper = value
        self._memory["whisper"] = value
        self._save_memory()
        if self.voice.running:
            self.voice.stop()
            self.voice.start(value)

    def remember_name(self, name: str) -> None:
        self.remember("name", name)

    # Settings live in the same file as what mira remembers, but they are the
    # app's business, not things she was told — so they stay out of memory().
    _SETTINGS = ("reader", "whisper", "speak", "tts_voice", "web", "reminders")

    def memory(self) -> dict:
        """What mira has been told, kept between runs.

        Read from the file rather than from what is held here, so a write
        that never reached the disk cannot be reported as remembered.
        """
        self._memory = self._load_memory() or self._memory
        return {
            key: value for key, value in self._memory.items()
            if key not in self._SETTINGS
        }

    def remember(self, key: str, value: str) -> None:
        self._memory[key] = value
        self._save_memory()

    def forget(self, key: str) -> bool:
        if key not in self._memory or key in self._SETTINGS:
            return False
        del self._memory[key]
        self._save_memory()
        return True

    def _remember(self, who: str, text: str) -> None:
        self._history.append((who, text))
        del self._history[: max(0, len(self._history) - 20)]

    def _ask_a_question(self, question: str, sentence: str) -> bool:
        """Answer "cari tau ..." in the background. Claude first, then the
        local model; the reply is a plain sentence in the chat."""
        askers = self._readers()
        if not askers:
            return False

        self._start_thinking()

        # Only Claude can search, and only if it was left switched on. The
        # local model answers from what it knows, as it always has.
        web = self.searching()

        def ask() -> None:
            for reader in askers:
                try:
                    answer = (
                        reader.answer(question, web=True)
                        if web and reader is self.cloud else reader.answer(question)
                    )
                except TypeError:
                    # A reader that knows nothing about searching still gets
                    # to answer; only Claude has ever been able to look.
                    answer = reader.answer(question)
                except Exception as bad:
                    self.log(f"ask failed: {bad}")
                    answer = ""
                if answer:
                    searched = getattr(reader, "searched", 0)
                    if searched:
                        self.log(f"web: {searched} search(es)")
                    self.questionAnswered.emit(answer, sentence)
                    return
            self.questionAnswered.emit("", sentence)

        threading.Thread(target=ask, daemon=True).start()
        return True

    def _readers(self) -> list:
        """Who reads for mira right now, in order. "pake claude" / "pake qwen"
        pins one; auto asks claude first and the local model after."""
        readers = []
        if self._reader != "qwen" and self._online and self.cloud.available():
            readers.append(self.cloud)
        if self._reader != "claude" and (self._brain_ready or self.brain.available()):
            readers.append(self.brain)
        return readers

    def _on_question_answered(self, answer: str, sentence: str) -> None:
        self._stop_thinking()
        if not answer:
            self.log(f'"{sentence}" -> no answer')
            self._armed_until = monotonic() + ARMED_SECONDS
            body = strip_wake_word(sentence, heard=True) or sentence
            self._say(f'heard "{_shorten(body)}"', hold=False)
            return
        self.log(f'"{sentence}" -> answered')
        self._say("")
        self._chat_append("mira", answer)
        self.speak(answer)

    def _ask_a_model(self, sentence: str, current_title: str | None) -> bool:
        """Hand a sentence the rules refused to a model, in the background.

        Claude is asked first: it is the only one that can also repair what the
        microphone got wrong. The local model answers when there is no key or
        no line out, so the app still understands a little while offline.
        """
        readers = [
            (reader, "claude" if reader is self.cloud else self.brain.model)
            for reader in self._readers()
        ]
        if not readers:
            return False

        # The model never needs to see the wake word.
        body = strip_wake_word(sentence, heard=True) or sentence
        self._start_thinking()

        def ask() -> None:
            for reader, name in readers:
                command = reader.understand(body, fallback_note=current_title)
                if command is not None:
                    self.modelAnswered.emit(command, sentence, name)
                    return
            self.modelAnswered.emit(None, sentence, "")

        threading.Thread(target=ask, daemon=True).start()
        return True

    def _then_compose(self, command, name: str, sentence: str) -> None:
        """"buat note X terus masukan penjelasannya": the second half.

        The note is made by the rules; what goes in it is written by a model,
        which is why this runs only when the sentence asked for content.
        """
        if not command.text:
            return
        title = self.notes.title_of(name) or command.target
        follow_up = type(command)(target=title, text=sentence, sentence=sentence)
        if not self._ask_to_compose(follow_up, sentence):
            self.log(f'heard "{sentence}" -> nobody to write the content')

    def _ask_to_compose(self, command, sentence: str) -> bool:
        """Have a model write the content itself, then file it into the note."""
        writers = self._readers()
        if not writers:
            return False

        self._start_thinking()
        # What was said before is part of the request: "masukan penjelasannya"
        # points at an explanation that is already in the chat.
        talk = "\n".join(f"{who}: {text}" for who, text in self._history[-6:])
        request = (
            f"Note: @{command.target}\n"
            f"Permintaan: {command.text}\n"
            f"Percakapan sebelumnya:\n{talk or '(belum ada)'}"
        )
        target = command.target

        def compose() -> None:
            for writer in writers:
                content = writer.compose(request)
                if content:
                    self.composed.emit(content, target, sentence)
                    return
            self.composed.emit("", target, sentence)

        threading.Thread(target=compose, daemon=True).start()
        return True

    def _on_composed(self, content: str, target: str, sentence: str) -> None:
        self._stop_thinking()
        if not content:
            self.log(f'"{sentence}" -> nothing to write')
            self._armed_until = monotonic() + ARMED_SECONDS
            body = strip_wake_word(sentence, heard=True) or sentence
            self._say(f'heard "{_shorten(body)}"', hold=False)
            return
        name = self.notes.name_for_title(target)
        if name is None:
            self.log(f'"{sentence}" -> no note called {target}')
            return
        if not self.commands.append_line(name, content):
            self.log(f'"{sentence}" -> could not write to {target}')
            return
        self.log(f'"{sentence}" -> @{target}: {_shorten(content, 60)}')
        self._sync_graph(force=True)
        self.open_note(name)
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.editor.setTextCursor(cursor)
        # The text is in the note and the note is now open; saying it again in
        # the chat only makes the same words scroll past twice.
        self._say(f"ok @{self.notes.title_of(name) or target}")

    def _on_model_answer(self, command, sentence: str, who: str) -> None:
        """A model finished reading a sentence, back on the window's own thread."""
        self._stop_thinking()
        if command is None:
            self.log(f'heard "{sentence}" -> not understood')
            self._armed_until = monotonic() + ARMED_SECONDS
            if self._offer_a_fix(sentence):
                return
            body = strip_wake_word(sentence, heard=True) or sentence
            self._say(f'heard "{_shorten(body)}"', hold=False)
            return

        read_as = getattr(self.cloud, "last_heard", "") if who == "claude" else ""
        if read_as and _normalise(read_as) != _normalise(sentence):
            self.log(f'"{sentence}" -> read by {who} as "{read_as}"')
        else:
            self.log(f'"{sentence}" -> understood by {who}')

        written = self._carry_out(command, sentence)
        if written is None:
            self._armed_until = monotonic() + ARMED_SECONDS
            self._say(f'heard "{_shorten(strip_wake_word(sentence, heard=True) or sentence)}"',
                      hold=False)

    def _drop_command_line(self, sentence: str) -> None:
        """Take the typed command back out of the note it was typed in."""
        cursor = self.editor.textCursor()
        if cursor.block().text().strip() != sentence.strip():
            return
        cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
        cursor.removeSelectedText()
        self.editor.setTextCursor(cursor)
        self._dirty = True

    def _update_window_title(self) -> None:
        if self._current is None:
            self.setWindowTitle(TITLE)
            return
        title = self.notes.title_of(self._current) or self._current
        self.setWindowTitle(f"{title} — {TITLE}")

    def _push_selection(self) -> None:
        """Highlight the node of the open note, if it still has one."""
        if self._current is None:
            self.bridge.push_selection("")
            return
        self.bridge.push_selection(self.notes.title_of(self._current))

    def _on_selection_cleared(self) -> None:
        """The node was clicked a second time: close the note as well."""
        self.close_note()

    def close_note(self) -> None:
        """Nothing selected, nothing open: save and show the intro instead."""
        self.save_current()
        self._current = None
        self._loading = True
        self.editor.setPlainText("")
        self._loading = False
        self._dirty = False
        self._pane.setCurrentWidget(self.empty_state)
        self._update_window_title()

    def _on_text_changed(self) -> None:
        if self._loading or self._current is None:
            return
        self._dirty = True
        self._autosave.start()
        if self._drafting == self._current and self.editor.toPlainText().strip() != "@":
            # It has been written in, so it is a note now, not a draft — and
            # "cancel" would no longer mean undoing nothing.
            self._drafting = None
            self._before_draft = None
            self.add_button.setText("add new")

    def save_current(self) -> None:
        self._autosave.stop()
        if not self._dirty or self._current is None:
            return
        self._dirty = False
        self.notes.save(self._current, self.editor.toPlainText())
        # The "@Title" line may have just been typed, changed or deleted.
        self.editor.set_note_names(self.notes.titles())
        self.voice.set_vocabulary(self.notes.titles())
        self._update_window_title()
        self._sync_graph()
        self._push_selection()

    # --------------------------------------------------------------- graph

    def _graph_json(self) -> str:
        self._last_graph_json = self.graph.to_json()
        return self._last_graph_json

    def _sync_graph(self, force: bool = False) -> None:
        payload = self.graph.to_json()
        if force or payload != self._last_graph_json:
            self._last_graph_json = payload
            self.bridge.push_graph(payload)

    def _on_frontend_ready(self) -> None:
        self._push_selection()

    def refresh(self) -> None:
        self.save_current()
        self.notes.scan()
        self.editor.set_note_names(self.notes.titles())
        self.voice.set_vocabulary(self.notes.titles())
        self._sync_graph(force=True)

        if self._current is None:
            # Nothing was open before the rescan, so nothing opens after it.
            self.bridge.push_selection("")
            return

        if self.notes.has(self._current):
            # Re-read from disk in case the file changed outside the app.
            content = self.notes.content(self._current)
            if content != self.editor.toPlainText():
                self._loading = True
                self.editor.setPlainText(content)
                self.editor.move_to_end()
                self._loading = False
                self._dirty = False
            self._update_window_title()
            self._push_selection()
            return

        # The open note is gone from disk: close it.
        self._dirty = False
        self.close_note()
        self.bridge.push_selection("")

    # --------------------------------------------------------------- close

    def closeEvent(self, event) -> None:
        self.voice.shutdown()
        self.save_current()
        super().closeEvent(event)
