"""The layer that lets a model *act* on the app instead of guessing at it.

The rules in :mod:`app.commands` read a sentence one word at a time, which is
why they answered "total pengeluaran berapa" with a new checkbox: nothing in
them knows that @Pengeluaran is a note full of amounts, or that a question is
not an instruction. This module gives a model what it was missing:

* **State** — every note, its entries, their amounts, their timestamps, the
  links between them, and which note is open right now.
* **Tools** — a fixed list of things that may happen, each one a Python
  function that really touches the notes.
* **A plan** — the model answers with an intent and a list of tool calls, and
  never with prose that pretends to be an action.

Everything the model asks for is checked here before it runs::

    sentence -> plan (model) -> validate -> tools -> notes -> reply

Two rules are enforced rather than requested. A plan whose intent is a
question may not carry a single writing tool, so asking can never change a
note; and every note named in a plan must already exist, except for the one
tool whose whole job is to create one. Numbers are never taken from the model
either: totals are computed here, from the note, so a reported total is the
note's own arithmetic and not something that sounded right.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .commands import (
    STAMP_FORMAT,
    TASK_MARK as _TASK_MARK,
    clock_now,
    read_when,
    entry_amount,
    entry_date,
    entry_text,
    is_entry,
    is_ticked,
    plain_text,
    total_of,
)
from .commands import _normalise as _word
from .understanding import grounded, known_title

# Tools that only look. A plan that claims to be a question may use these and
# nothing else.
READ_TOOLS = {
    "open_note", "read_note", "sum_amounts", "list_open", "search_notes",
    "recall", "related_notes", "close_note", "list_capabilities", "where",
}
# Tools that change notes on disk.
WRITE_TOOLS = {
    "create_note", "append_content", "append_entry", "append_checkbox",
    "delete_note", "delete_lines", "replace_lines", "link_notes", "unlink_notes",
    "undo_last",
    "delete_notes", "delete_notes_except", "restore_note", "tick",
    "append_list_item", "rename_note",
}
# Tools that change the app rather than the notes.
APP_TOOLS = {
    "set_voice", "set_reader", "set_whisper", "set_speak", "set_tts",
    "remember_name", "remember", "forget", "remind", "music",
}
ALL_TOOLS = sorted(READ_TOOLS | WRITE_TOOLS | APP_TOOLS)

# Steps that change what a note *is* rather than what it holds. The note has
# to be named in the sentence itself, not merely inferred, and a name that
# fits several notes becomes a question instead of a guess.
NEEDS_NAMING = {"delete_note", "rename_note"}
# Sweeping several notes away at once needs the sentence to say so. A model
# that decides on its own that "everything" was meant does not get to act on
# it; these are the words that make a bulk delete a bulk delete.
BULK_WORDS = {
    "semua", "semuanya", "seluruh", "sisanya", "all", "everything", "kecuali",
    "selain", "except", "lain", "lainnya",
}
# A match this short would sweep away half a note.
SHORTEST_MATCH = 4
# Tools whose effect can be taken back, and how: deleting moves a note to the
# trash, making one can be undone by trashing it again. Everything else edits
# words inside a note and has no single undo.
UNDOABLE = {"delete_note": "restore", "create_note": "trash"}
# How many turns of the loop one sentence may take. Each turn past the first
# costs a model call, and in practice the useful ones finish in two — this is
# the runaway guard, not the working budget.
MAX_ITERATIONS = 4
# "3. beli galon" — the list markup the editor writes with @list.
_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s")

# How much of the notes is shown to the planner. Enough to reason over, small
# enough to stay cheap on every sentence.
MAX_NOTES = 60
MAX_LINES = 14
MAX_LINE = 120
MAX_HISTORY = 8

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": ["query", "create", "update", "delete", "open", "app", "chat"],
            "description": "What the person wants. \"query\" is any question.",
        },
        "mutation": {
            "type": "boolean",
            "description": "True only when a note is to be changed.",
        },
        "reply": {
            "type": "string",
            "description": (
                "One short sentence for the chat, in the language of the "
                "request. Never invent numbers; a total is filled in by the app."
            ),
        },
        "steps": {
            "type": "array",
            "description": "The tool calls to run, in order.",
            "items": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "enum": ALL_TOOLS},
                    "note": {
                        "type": "string",
                        "description": "Exact note title, or \"\" when unused.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Content, item text, or a filter word.",
                    },
                    "amount": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                    "mentions": {"type": "array", "items": {"type": "string"}},
                    "match": {
                        "type": "string",
                        "description": "For delete_lines: the text to remove.",
                    },
                    "value": {
                        "type": "string",
                        "description": "For the app tools: on, off, claude, small...",
                    },
                },
                "required": ["tool", "note", "text", "amount", "mentions", "match", "value"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["intent", "mutation", "reply", "steps"],
    "additionalProperties": False,
}

INSTRUCTIONS = """You are mira, the agent inside a 3D note-taking app. You are \
given the app's whole state and a sentence, and you answer with a plan: what \
the person meant, and which tools should run.

The app: one Markdown file is one note and one node in a graph. The first line
"@Title" is the note's identity. Notes link to each other with @mentions, and
every @mention that names a real note draws an edge in the graph. Lines that
start with [0] are unticked checkbox entries and [1] are ticked ones; an entry
can carry a number, which is money in rupiah, and a date like 15.08.2026 10.44.

Tools that only look:
- open_note(note): show a note in the editor.
- read_note(note): read a note's content back to the person.
- sum_amounts(note, text, value): add up the money in a note. "text" is an
  optional filter: only entries mentioning or containing it are counted.
  "value" is an optional period, and the app works out the days it covers:
  "hari ini", "kemarin", "minggu ini", "bulan ini", "tahun ini", or one month
  written like a date, "08.2026". Leave "value" empty for everything.
- list_open(note): the entries in a note that are not ticked yet.
- search_notes(text): find notes whose title or content contains something.
- related_notes(note): the notes linked to this one, both ways.
- close_note(): put the editor away when the person is done looking.
- list_capabilities(text): the tools this app really has. Use it when asked
  what you can do, and before saying something cannot be done: "text" narrows
  the list to the ones whose name or description contains it.
- where(text): the real folders on this machine — the app, the notes, the
  music, the trash — as full paths. Use it whenever a path or a location is
  asked for; never guess a path and never say you cannot see them.

Tools that change notes:
- create_note(note): make a note. Use the plain name only: "laravel", never
  "laravel dan penjelasannya". If it already exists this just opens it.
- append_content(note, text): add plain sentences to a note. This is how an
  explanation, a summary or a description is written.
- append_entry(note, text, mentions, amount): add one [0] entry, for a purchase
  or anything with a number or a link.
- append_checkbox(note, text): add one [0] entry with no number, for a task.
- append_list_item(note, text): add one numbered item, carrying on from the
  numbers already in the note. Use this for an ordered list, not checkboxes.
- rename_note(note, text): give a note a new title. Every @mention of the old
  title elsewhere is rewritten too, so the links survive the rename.
- delete_note(note): delete one whole note, named in the sentence.
- delete_notes(mentions): delete several notes at once. Put every title in
  "mentions".
- delete_notes_except(mentions): delete every note *except* the ones in
  "mentions". Use this for "hapus semua note kecuali @X" — do not try to list
  the victims yourself, the app works out which notes those are and counts
  them. "mentions" is the keep list, never the delete list. For "hapus semua
  note" with nothing spared, use this same tool with an empty "mentions".
- delete_lines(note, match): remove the lines of a note that contain "match".
  This is how content, an explanation or one checkbox is removed while the
  note itself stays.
- replace_lines(note, match, text): rewrite the lines that contain "match" as
  "text". The tick and the date on an entry are kept, so this is how a wrong
  price or a mistyped word is corrected: "yang jelly latte harusnya 18000" is
  replace_lines with match "jelly latte" and text "jelly latte 18000".
- tick(note, match, value): tick or untick an entry. "match" is a few words
  from the item, "value" is "1" for done and "0" for not done. This is the
  only way to mark something finished; never rewrite the whole line for it.
- restore_note(note): bring a deleted note back. Deleting only moves a note
  out of the way, and what is waiting to come back is listed under Trash
  below. Use this for "balikin @X" or "batal hapus".
- undo_last(): take back the last thing that changed a note, when the app can
  work out what that was — a note that was deleted comes back, a note that was
  just made goes away. Use this for "batalin", "undo", "gak jadi", when no
  note is named. The app reads its own action log to find it; only deleting
  and creating can be undone, and anything else is said so plainly.
- link_notes(note, mentions): write @mentions into a note, which links them.
- unlink_notes(note, mentions): remove those @mentions from a note.

Tools that change the app:
- set_voice(value): "on" or "off" for the microphone.
- set_reader(value): "claude", "qwen" or "auto".
- set_whisper(value): "small" or "large-v3-turbo".
- set_speak(value): how much is read out loud. "on" is every answer, "mic" is
  only what was asked out loud, "off" is nothing.
- set_tts(value): which voice does the talking. "value" is cewe, cowo, or a
  voice name like Zira. Use this for "ganti suara ke cewe".
- music(value, text): the music player. "value" is play, pause, resume, stop,
  next, previous, list, rename or download; "text" is the song asked for when
  playing, or "old name|new name" when renaming. The library is the Music
  folder next to the notes — renaming a song renames its file, so use this
  and never rename_note for music. Download takes a link from the sentence or
  the clipboard; DRM platforms are refused honestly.
- remember_name(value): remember what to call the person.
- remember(text, value): keep a fact for later, under the name "text". What
  is already remembered is listed under Memory below.
- forget(text): drop the fact kept under that name.
- remind(text, value): say something back at a time. "value" is the clock in
  the app's own writing, "14.00", with a date in front of it when it is not
  today: "17.08.2026 09.30", or the word besok for tomorrow. "text" is what to
  say, without the time in it. A time already gone today means tomorrow. Use
  this for "ingetin jam 2 ada meeting" — and use it *instead* of writing a
  note, unless a note was also asked for.
- recall(text): read back what is remembered under that name, or everything
  when "text" is empty. A name that is not kept exactly is searched for, so
  "kopi" finds the fact that holds it. Answering a question about something
  remembered is a query, never a write: "siapa nama gue" reads, it does not
  save the word "siapa".

Rules:
- A question is intent "query" with mutation false, and may only use the
  looking tools. Asking how much was spent, what a note says, or what a word
  means never writes anything. When the question is about a note, add
  open_note so the person can see it.
- A question about the world, with no note behind it, is intent "chat" with no
  steps: answer it in "reply", two sentences at most.
- Never invent a total, a count or a date. Call the tool and let the app fill
  the number into your reply; write the reply without the number when a tool
  will produce it.
- The clock is given above as "Now:". You do know what day and time it is, so
  answer that from it and never say you have no access to it. You have no
  internet, no browser and no location — say that plainly if it is asked for,
  and never pretend to have looked something up.
- "Reminders waiting" is the whole agenda. Asked what is coming up, answer
  from that line word for word — a meeting that is not in it does not exist,
  and inventing one is the worst answer you can give.
- Every "note" must be a title from the list below, copied exactly. The only
  exception is create_note, which may carry a new name.
- "buat note X dan penjelasannya" means create_note("X") and then
  append_content("X", <the explanation you write>). Write the explanation
  itself into "text"; never write the request back.
- When the person refers to something said before, look at the conversation,
  at what was done just before, and at the state to find what they mean, and
  put the real text in "match". "balikin yang tadi" means the note named in
  the last delete, which is in that list and in the Trash line.
- Use only letters, digits, spaces, periods and @ in every field. No commas,
  hyphens, quotes or markdown anywhere.
- When you are not sure enough to act, use intent "chat" and say what you need.
- Asked for something none of these tools can do, say so plainly. Call
  list_capabilities first rather than guessing at what the app has, and never
  answer as if a thing was done. There is no export, no printing, no email and
  no calendar in this app; a tool that is not in the list does not exist.
"""


def _renumbered(lines: list[str]) -> list[str]:
    """Number the list lines again, 1..n in the order they appear.

    Taking item 2 out of "1 2 3 4 5" leaves 1 3 4 5 sitting on the disk, and
    the next "tambahin" carries on from the highest number it can see — so the
    gap never closes on its own and the list ends up with two number fours.
    Numbering is one sequence per note here, the same way append_list_item
    reads it.
    """
    counter = 0
    fresh: list[str] = []
    for line in lines:
        match = _NUMBERED.match(line)
        if not match:
            fresh.append(line)
            continue
        counter += 1
        fresh.append(f"{counter}. {line[match.end():]}")
    return fresh


def _period(value: str) -> tuple[date | None, date | None, str]:
    """Turn "hari ini" or "08.2026" into the days it covers.

    Python does this, not the model: a month boundary answered by a language
    model is a month boundary that is right most of the time.
    """
    wanted = _word(value.strip().replace(" ", ""))
    if not wanted:
        return None, None, ""
    today = date.today()
    if wanted in ("hariini", "today", "sekarang"):
        return today, today, "hari ini"
    if wanted in ("kemarin", "yesterday"):
        past = today - timedelta(days=1)
        return past, past, "kemarin"
    if wanted in ("mingguini", "week", "sepekan", "7hari"):
        return today - timedelta(days=6), today, "minggu ini"
    if wanted in ("bulanini", "month", "sebulan", "30hari"):
        return today.replace(day=1), today, "bulan ini"
    if wanted in ("tahunini", "year", "setahun"):
        return today.replace(month=1, day=1), today, "tahun ini"
    match = re.fullmatch(r"(\d{2})\.(\d{4})", value.strip())
    if match:
        # "08.2026" — one named month, the same way a date is written here.
        month, year = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12:
            start = date(year, month, 1)
            end = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
            return start, end, value.strip()
    return None, None, ""


def _registry() -> dict[str, str]:
    """Every tool and what it does, read out of the instructions above.

    One source, not two. A tool documented for the planner is a tool the app
    can list back to the person, so the two can never drift apart — and the
    test that compares this with ALL_TOOLS fails the moment one is added
    without a word of explanation.
    """
    found: dict[str, str] = {}
    name = ""
    for line in INSTRUCTIONS.splitlines():
        opening = re.match(r"- (\w+)\(([^)]*)\):\s*(.*)", line)
        if opening:
            name = opening.group(1)
            found[name] = opening.group(3).strip()
        elif name and line.startswith("  ") and line.strip():
            found[name] += " " + line.strip()
        else:
            name = ""
    return found


CAPABILITIES = _registry()


@dataclass
class Outcome:
    """What actually happened, in the app's own words."""

    lines: list[str] = field(default_factory=list)
    opened: str | None = None      # note name to show
    changed: bool = False          # notes on disk changed
    ran: bool = False              # at least one tool did something
    failed: bool = False


@dataclass
class StepResult:
    """One tool run, as data rather than as a sentence.

    The chat gets words; the loop gets this. A loop that decides what to do
    next by reading its own prose is a loop that can be talked into anything.
    """

    tool: str
    note: str = ""
    match: str = ""
    value: str = ""
    turn: int = 1
    ok: bool = True
    lines: list[str] = field(default_factory=list)
    affected: list[str] = field(default_factory=list)
    reversible: bool = False
    # Where this step's words sit in Outcome.lines, so a failure that is later
    # recovered can have its complaint taken back out of the answer.
    span: tuple[int, int] = (0, 0)

    def signature(self) -> str:
        return f"{self.tool}|{self.note}|{','.join(self.affected)}"


@dataclass
class AgentState:
    """What the agent is doing, kept outside the model's head.

    Every field here is written by Python from what really happened. The
    model may read a summary of it; it never gets to author it.
    """

    goal: str = ""
    intent: str = ""
    iterations: int = 0
    steps: list[StepResult] = field(default_factory=list)
    last_steps: int = 0        # how many steps the turn just run held
    recoveries: int = 0
    tried: set = field(default_factory=set)   # step signatures already run
    stop_reason: str = ""

    def failures(self) -> list[StepResult]:
        return [step for step in self.steps if not step.ok]

    def worked(self) -> list[StepResult]:
        return [step for step in self.steps if step.ok]


class Agent:
    """Plans with a model, acts with tools, and answers with what it did."""

    def __init__(self, notes, commands, app):
        self.notes = notes
        self.commands = commands
        self.app = app            # the window: opens notes, runs app settings
        self.last_plan: dict | None = None
        self.last_error = ""
        # Who planned the sentence being run, and how long they took. Written
        # into every action so the log can answer "what is this costing".
        self.route: dict = {"route": "", "ms": 0}

    # ---------------------------------------------------------------- state

    def snapshot(self, current_title: str = "") -> str:
        """The app as text: what exists, what is in it, what is open."""
        lines: list[str] = []
        every = self.notes.graph_notes()
        if len(every) > MAX_NOTES:
            # Say what is not shown, so a plan is never built on the belief
            # that these are all the notes there are.
            lines.append(
                f"({len(every)} notes in all; the {MAX_NOTES} below are shown. "
                f"Bulk tools work on every one of them, not only these.)"
            )
        for note in every[:MAX_NOTES]:
            body = self.notes.body(note.content).splitlines()
            entries = [line for line in body if is_entry(line)]
            head = f"@{note.title}"
            marks = []
            if note.title == current_title:
                marks.append("open now")
            twins = self.notes.names_for_title(note.title)
            if len(twins) > 1:
                # One node, several files. Worth saying: it explains why a
                # note can come back after being deleted.
                marks.append(f"{len(twins)} files: " + ", ".join(twins))
            if entries:
                marks.append(f"{len(entries)} entries")
                total = total_of(note.content)
                if total:
                    marks.append(f"total {total}")
            if note.mentions:
                marks.append("links " + " ".join(f"@{name}" for name in sorted(note.mentions)))
            if marks:
                head += "  (" + "; ".join(marks) + ")"
            lines.append(head)
            written = [line.rstrip()[:MAX_LINE] for line in body if line.strip()]
            if len(written) > MAX_LINES:
                # Keep both ends: a note's oldest lines say what it is, and its
                # newest ones are what "yang tadi" usually points at. Showing
                # only the head would hide every entry just added.
                half = MAX_LINES // 2
                written = written[:half] + [f"... {len(written) - MAX_LINES} baris"] + written[-half:]
            for line in written:
                lines.append("    " + line)
        if not lines:
            lines.append("(no notes yet)")
        return "\n".join(lines)

    def request(self, sentence: str, current_title: str, history: list[tuple[str, str]]) -> str:
        """Everything the planner is given for one sentence."""
        talk = "\n".join(
            f"{who}: {text}" for who, text in history[-MAX_HISTORY:]
        ) or "(nothing yet)"
        kept = self.app.memory()
        remembered = "\n".join(
            f"{key}: {value}" for key, value in sorted(kept.items())
        ) or "(nothing remembered yet)"
        binned = self.notes.trashed()
        # What was said is not what was done: "yang tadi" often points at a
        # tool that ran, not at a sentence that was typed.
        done = "\n".join(self.app.recent_actions()) or "(nothing yet)"
        waiting = "; ".join(
            f"{item.get('at', '')} {item.get('text', '')}".strip()
            for item in self.app.reminders()
        ) or "(none)"
        return (
            f"State of the app:\n{self.snapshot(current_title)}\n\n"
            f"Now: {clock_now()}\n"
            f"Reminders waiting: {waiting}\n"
            f"Note titles: {', '.join(self.notes.titles()) or '(none)'}\n"
            f"Open note: {current_title or '(none)'}\n"
            f"Trash, can be restored: {', '.join(binned[-20:]) or '(empty)'}\n\n"
            f"Memory (kept between runs):\n{remembered}\n\n"
            f"What was done just before, newest last:\n{done}\n\n"
            f"Conversation so far:\n{talk}\n\n"
            f"Sentence: {sentence}"
        )

    # ----------------------------------------------------------- validation

    def validate(self, plan, sentence: str) -> dict | None:
        """Drop a plan that may not run, and every step that may not either."""
        if not isinstance(plan, dict):
            return None
        intent = str(plan.get("intent") or "").lower()
        if intent not in ("query", "create", "update", "delete", "open", "app", "chat"):
            return None
        reply = plain_text(str(plan.get("reply") or ""))
        raw_steps = plan.get("steps")
        raw_steps = raw_steps if isinstance(raw_steps, list) else []

        steps: list[dict] = []
        asks: list[str] = []
        # Why a step was refused. Nothing here is shown when work did happen,
        # but a plan that loses every step must say so instead of letting the
        # model's "sudah dihapus" stand in for a deletion that never ran.
        dropped: list[str] = []
        # A plan may write into a note it is about to create, so titles made
        # earlier in the same plan count as existing for the steps after them.
        coming: dict[str, str] = {}
        for raw in raw_steps:
            if not isinstance(raw, dict):
                continue
            tool = str(raw.get("tool") or "")
            if tool not in ALL_TOOLS:
                continue
            # A question never writes. This is the whole read/write split, and
            # it is enforced here rather than asked for in the prompt.
            if intent in ("query", "chat") and tool in WRITE_TOOLS:
                dropped.append(f"{tool}: itu pertanyaan, bukan perintah nulis")
                continue
            step = {
                "tool": tool,
                "note": str(raw.get("note") or "").strip(),
                "text": plain_text(str(raw.get("text") or "")),
                "match": plain_text(str(raw.get("match") or "")),
                "value": str(raw.get("value") or "").strip().lower(),
                "amount": raw.get("amount") if isinstance(raw.get("amount"), int) else None,
                "mentions": [],
            }
            for name in raw.get("mentions") or []:
                title = known_title(self.notes, name)
                if title and title not in step["mentions"]:
                    step["mentions"].append(title)

            if tool == "create_note":
                step["note"] = plain_text(step["note"]) or step["text"]
                if not step["note"]:
                    continue
                coming[step["note"].lower()] = step["note"]
            elif tool == "restore_note":
                # Its note is in the trash, so it is not a title that exists.
                wanted = plain_text(step["note"] or step["text"]).lower()
                found = [
                    stem for stem in self.notes.trashed()
                    if stem.lower() == wanted
                ]
                if not found:
                    continue
                step["note"] = found[0]
            elif (
                tool in ("search_notes", "delete_notes", "delete_notes_except",
                         "close_note", "list_capabilities", "undo_last",
                         "where")
                or tool in APP_TOOLS
            ):
                pass  # these carry no single note: they work on a set, or none
            else:
                title = known_title(self.notes, step["note"])
                if title is None:
                    title = coming.get(step["note"].strip().lower())
                if title is None and tool == "delete_note":
                    # A delete aimed at a note that is not there is not a step
                    # to throw away: whether it was already deleted is the
                    # answer, and only the tool can look. It fails honestly,
                    # and recover() turns that into the truth.
                    title = plain_text(step["note"]).strip() or None
                if title is None:
                    dropped.append(f"{tool}: gak ada note {step['note'] or '?'}")
                    continue  # a note nobody has is not a target
                step["note"] = title

            if tool in NEEDS_NAMING and not grounded(step["note"], sentence):
                # Deleting a whole note has to be asked for by name.
                dropped.append(f"{tool}: @{step['note']} gak kamu sebut")
                continue
            if tool in NEEDS_NAMING:
                # "@Project" when @Project Lama and @Project Baru also exist
                # is not a target, it is a question. Guessing here throws away
                # someone's note to save them a sentence.
                rivals = [
                    title for title in self.notes.titles()
                    if title != step["note"]
                    and title.lower().startswith(step["note"].lower() + " ")
                ]
                if rivals:
                    named = " ".join(f"@{title}" for title in [step["note"], *rivals])
                    asks.append(f"ada beberapa yang cocok. {named}. yang mana")
                    continue
            if (
                tool in ("delete_lines", "replace_lines")
                and len(step["match"]) < SHORTEST_MATCH
            ):
                dropped.append(f"{tool}: {step['match']!r} terlalu pendek")
                continue
            if tool in ("link_notes", "unlink_notes") and not step["mentions"]:
                continue
            if tool in ("delete_notes", "delete_notes_except"):
                # Sweeping notes away needs the sentence to have asked for a
                # sweep. Every title named must also really be in there, so a
                # keep-list cannot quietly become someone else's.
                spoken = {_word(part) for part in sentence.split()}
                if not spoken & BULK_WORDS:
                    dropped.append(f"{tool}: kalimatnya gak bilang semua")
                    continue
                if tool == "delete_notes" and not step["mentions"]:
                    dropped.append("delete_notes: gak ada note yang disebut")
                    continue
                # "hapus semua" cannot name its targets, so a hit-list holding
                # every note there is stays whole. A shorter one is a subset,
                # and every name in it has to have been said out loud.
                everything = (
                    tool == "delete_notes"
                    and {title.lower() for title in step["mentions"]}
                    == {title.lower() for title in self.notes.titles()}
                )
                if not everything and not all(
                    grounded(title, sentence) for title in step["mentions"]
                ):
                    dropped.append(f"{tool}: ada nama yang gak disebut di kalimat")
                    continue
                # An empty keep-list is not a mistake: it means keep nothing.
            if tool in APP_TOOLS and not step["value"] and not step["text"]:
                continue
            if tool == "remind" and not step["value"]:
                dropped.append("remind: gak ada jamnya")
                continue
            steps.append(step)

        if not steps and not reply and not asks:
            return None
        return {"intent": intent, "reply": reply, "steps": steps, "asks": asks,
                "dropped": dropped}

    # -------------------------------------------------------------- running

    def run(self, plan: dict, state: AgentState | None = None) -> Outcome:
        """Do the plan once and answer for it — the whole turn, in one call."""
        outcome = Outcome()
        state = state or AgentState(intent=plan["intent"])
        self.act(plan, outcome, state)
        self.settle(plan, outcome, state)
        return outcome

    def act(self, plan: dict, outcome: Outcome, state: AgentState) -> None:
        """Run the steps of one plan, recording what each one really did."""
        state.iterations += 1
        state.last_steps = len(plan["steps"])
        for step in plan["steps"]:
            handler = getattr(self, f"_do_{step['tool']}")
            before = len(outcome.lines)
            failed_before = outcome.failed
            # Each step is judged on its own: comparing against a flag that a
            # previous step already set would score a second failure as a
            # success, because nothing about it changed.
            outcome.failed = False
            handler(step, outcome)
            worked = not outcome.failed
            outcome.failed = failed_before or not worked
            result = StepResult(
                tool=step["tool"],
                note=step["note"],
                match=step["match"],
                value=step["value"],
                turn=state.iterations,
                ok=worked,
                lines=outcome.lines[before:],
                affected=[step["note"]] if step["note"] else list(step["mentions"]),
                reversible=step["tool"] in UNDOABLE,
                span=(before, len(outcome.lines)),
            )
            state.steps.append(result)
            state.tried.add(result.signature())
            # One line in the log per tool, with what it was given and what it
            # actually did — so "cuma dua yang kehapus" can be traced later.
            self.app.log_action({
                **self.route,
                "intent": plan["intent"],
                "iteration": state.iterations,
                "tool": step["tool"],
                "note": step["note"],
                "mentions": step["mentions"],
                "match": step["match"],
                "value": step["value"],
                "result": result.lines,
                "verified": worked,
                "success": worked,
            })

    def settle(self, plan: dict, outcome: Outcome, state: AgentState) -> Outcome:
        """The words for a turn that is over, and why it is over."""
        for question in plan.get("asks", ()):
            # A step that could not be aimed safely becomes a question.
            outcome.lines.append(question)
        # The model writes its reply before anything runs, so it always reads
        # like it worked. When a plan meant to change something ran nothing,
        # that sentence is a lie — say what was refused instead of echoing it.
        if plan["intent"] in ("create", "update", "delete", "app") and not plan["steps"]:
            if not outcome.lines:
                outcome.failed = True
                why = ". ".join(plan.get("dropped", ())) or "gak jelas maksudnya"
                outcome.lines.append(f"gak ada yang gue kerjain: {why}")
                # A refusal is an event too: without this the log would show
                # nothing at all for the sentence that seemed to do nothing.
                self.app.log_action({
                    **self.route,
                    "intent": plan["intent"],
                    "tool": "(refused)",
                    "note": "", "mentions": [], "match": "", "value": "",
                    "result": plan.get("dropped", []),
                    "success": False,
                })
                state.stop_reason = "ditolak"
        elif plan["reply"] and not outcome.lines:
            outcome.lines.append(plan["reply"])
        elif plan["reply"] and plan["intent"] in ("create", "update", "delete", "app"):
            outcome.lines.insert(0, plan["reply"])
        # Two tools touching one note say "ok @X" twice; once is the news.
        seen: set[str] = set()
        outcome.lines = [
            line for line in outcome.lines
            if line and not (line in seen or seen.add(line))
        ]
        if not state.stop_reason:
            state.stop_reason = "gagal" if outcome.failed else "selesai"
        return outcome

    # ---------------------------------------------------------------- loop

    def carry_on(self, outcome: Outcome, state: AgentState) -> bool:
        """Is there a safe next turn, and is it worth taking?

        Answering yes costs a model call, so every reason to stop is checked
        first. Guessing is not one of the ways this returns True.
        """
        if state.stop_reason:
            return False
        # Only what the *last* turn left broken is a reason to take another.
        # The earlier failures were the question this turn was asked; if its
        # answer worked, asking the same question again just spends money.
        if not [step for step in state.failures() if step.turn == state.iterations]:
            state.stop_reason = "gagal" if state.failures() else "selesai"
            return False
        if state.iterations >= MAX_ITERATIONS:
            state.stop_reason = "batas putaran"
            return False
        if state.iterations > 1 and not state.last_steps:
            # The turn just taken had nothing in it: there is no next step to
            # be had, and asking again would only ask the same question.
            state.stop_reason = "gak ada langkah lain"
            return False
        if state.intent not in ("create", "update", "delete"):
            # A question that came back empty is an answer, not a job half
            # done. Looking again would only spend money on the same look.
            state.stop_reason = "gagal"
            return False
        return True

    def recover(self, outcome: Outcome, state: AgentState) -> bool:
        """Fix a failed step without asking anyone, when the fix is certain.

        Two failures have a deterministic answer, and both came from real use:
        a match that misses because the words in the note are not quite the
        words that were said, and a delete aimed at a note that is already
        gone. Everything else is left to the loop or to the truth.
        """
        for failed in state.failures():
            if failed.tool in ("delete_lines", "replace_lines", "tick"):
                if self._retry_match(failed, outcome, state):
                    return True
            if failed.tool == "delete_note":
                if self._already_gone(failed, outcome, state):
                    state.recoveries += 1
                    return True
        return False

    def _retry_match(self, failed: StepResult, outcome: Outcome,
                     state: AgentState) -> bool:
        """Aim the same tool again with a word from the match that is there.

        "hapus penjelasan tambahannya" misses when the note says only
        "penjelasan". The words come from what was asked for, never from the
        note — picking a word out of the note would be choosing a victim.
        """
        name = self.notes.name_for_title(failed.note)
        if name is None or not failed.match:
            return False
        content = self.notes.content(name).lower()
        words = [plain_text(word).lower() for word in failed.match.split()]
        # Longest first: the more of the request a word carries, the less it
        # can take away by accident.
        for word in sorted(set(words), key=len, reverse=True):
            if len(word) < SHORTEST_MATCH or word not in content:
                continue
            key = f"{failed.tool}|{failed.note}|{word}"
            if key in state.tried:
                continue
            state.tried.add(key)
            self._forget(outcome, failed, state)
            before = len(outcome.lines)
            failed_before = outcome.failed
            getattr(self, f"_do_{failed.tool}")({
                "tool": failed.tool, "note": failed.note, "text": "",
                "match": word, "value": failed.value, "amount": None,
                "mentions": [],
            }, outcome)
            worked = outcome.failed == failed_before
            state.steps.append(StepResult(
                tool=failed.tool, note=failed.note, match=word, ok=worked,
                turn=state.iterations, lines=outcome.lines[before:],
                affected=[failed.note], span=(before, len(outcome.lines)),
            ))
            self.app.log_action({
                **self.route, "intent": state.intent, "iteration": state.iterations,
                "tool": failed.tool, "note": failed.note, "mentions": [],
                "match": word, "value": failed.value, "recovery": True,
                "result": outcome.lines[before:], "verified": worked,
                "success": worked,
            })
            if not worked:
                return False        # no better than the first try; leave it
            failed.ok = True
            state.recoveries += 1
            self._settle_failed(outcome, state)
            return True
        return False

    def _already_gone(self, failed: StepResult, outcome: Outcome,
                      state: AgentState) -> bool:
        """A delete that found nothing: say which of the two truths it is."""
        title = failed.note
        if not title or self.notes.name_for_title(title) is not None:
            return False
        binned = [stem for stem in self.notes.trashed() if title.lower() in stem.lower()]
        self._forget(outcome, failed, state)
        failed.ok = True
        outcome.ran = True
        outcome.lines.append(
            f"@{title} udah kehapus sebelumnya, ada di trash" if binned
            else f"gak ada note @{title}"
        )
        self._settle_failed(outcome, state)
        return True

    def _forget(self, outcome: Outcome, failed: StepResult,
                state: AgentState) -> None:
        """Take a complaint back out once it stops being true."""
        start, end = failed.span
        for index in range(start, min(end, len(outcome.lines))):
            outcome.lines[index] = ""
        failed.lines = []
        self._settle_failed(outcome, state)

    @staticmethod
    def _settle_failed(outcome: Outcome, state: AgentState) -> None:
        """The turn has failed only while a step of it still has."""
        outcome.failed = any(not step.ok for step in state.steps)

    def next_request(self, state: AgentState, current_title: str) -> str:
        """What the planner is told for a second turn: the state, not a story."""
        done = "\n".join(
            f"{'ok  ' if step.ok else 'GAGAL'} {step.tool} {step.note} "
            f"-> {' '.join(step.lines) or '(nothing)'}"
            for step in state.steps
        ) or "(nothing ran)"
        return (
            f"State of the app:\n{self.snapshot(current_title)}\n\n"
            f"Note titles: {', '.join(self.notes.titles()) or '(none)'}\n"
            f"Open note: {current_title or '(none)'}\n\n"
            f"This is turn {state.iterations + 1} of the same request. What has "
            f"run so far:\n{done}\n\n"
            "Answer with the steps still needed to finish, and nothing that "
            "already worked. If the goal is done, or cannot be reached with "
            "these tools, answer with no steps at all and say so in reply.\n\n"
            f"Sentence: {state.goal}"
        )

    # -- reading -----------------------------------------------------------

    def _do_open_note(self, step, outcome: Outcome) -> None:
        name = self.notes.name_for_title(step["note"])
        if name is None:
            return
        outcome.opened = name
        outcome.ran = True

    def _do_read_note(self, step, outcome: Outcome) -> None:
        name = self.notes.name_for_title(step["note"])
        if name is None:
            return
        body = [
            line.strip()
            for line in self.notes.body(self.notes.content(name)).splitlines()
            if line.strip()
        ]
        outcome.opened = name
        outcome.ran = True
        outcome.lines.append(
            f"@{step['note']} " + (" ".join(body[:MAX_LINES]) if body else "masih kosong")
        )

    def _do_sum_amounts(self, step, outcome: Outcome) -> None:
        """The number comes from the note, never from the model."""
        name = self.notes.name_for_title(step["note"])
        if name is None:
            return
        wanted = step["text"].lower()
        since, until, period = _period(step["value"])
        total = 0
        counted = 0
        for line in self.notes.content(name).splitlines():
            amount = entry_amount(line)
            if amount is None:
                continue
            if wanted and wanted not in line.lower():
                continue
            if since is not None:
                day = entry_date(line)
                if day is None or not since <= day <= until:
                    continue
            total += amount
            counted += 1
        outcome.ran = True
        outcome.opened = self.notes.name_for_title(step["note"])
        what = f" {step['text']}" if step["text"] else ""
        what += f" {period}" if period else ""
        outcome.lines.append(
            f"total @{step['note']}{what} {total} dari {counted} entri"
        )

    def _do_list_open(self, step, outcome: Outcome) -> None:
        name = self.notes.name_for_title(step["note"])
        if name is None:
            return
        open_items = [
            entry_text(line)
            for line in self.notes.content(name).splitlines()
            if is_entry(line) and not is_ticked(line)
        ]
        open_items = [item for item in open_items if item]
        outcome.ran = True
        outcome.opened = name
        if not open_items:
            outcome.lines.append(f"@{step['note']} tidak ada yang belum selesai")
            return
        outcome.lines.append(
            f"@{step['note']} belum selesai. " + ". ".join(open_items[:MAX_LINES])
        )

    def _do_related_notes(self, step, outcome: Outcome) -> None:
        """What this note is tied to — the links it makes and the ones to it."""
        name = self.notes.name_for_title(step["note"])
        if name is None:
            return
        note = self.notes.get(name)
        outward = set(note.mentions) if note else set()
        inward = {
            other.title for other in self.notes.graph_notes()
            if step["note"] in other.mentions
        }
        outcome.ran = True
        both = sorted(outward | inward)
        outcome.lines.append(
            f"@{step['note']} terhubung ke " + " ".join(f"@{title}" for title in both)
            if both else f"@{step['note']} belum terhubung ke mana mana"
        )

    def _do_close_note(self, step, outcome: Outcome) -> None:
        self.app.close_note()
        outcome.ran = True
        outcome.lines.append("ok tutup")

    def _do_search_notes(self, step, outcome: Outcome) -> None:
        wanted = step["text"].lower()
        if not wanted:
            return
        found = [
            note.title
            for note in self.notes.graph_notes()
            if wanted in note.title.lower() or wanted in note.content.lower()
        ]
        outcome.ran = True
        outcome.lines.append(
            ("ketemu " + " ".join(f"@{title}" for title in found[:12]))
            if found else f"tidak ada note yang menyebut {step['text']}"
        )

    def _do_where(self, step, outcome: Outcome) -> None:
        """The real paths, from the app itself.

        Built here rather than by the model: a path the model writes goes
        through plain_text() and loses its slashes, and a path it remembers
        is a guess. These lines skip neither truth — they are read from the
        folders that actually exist.
        """
        base = self.app.project_dir
        places = {
            "app": base,
            "notes": base / "notes",
            "music": base / "Music",
            "trash": base / "notes" / ".trash",
            "memory": base / "mira.json",
        }
        wanted = step["text"].strip().lower()
        outcome.ran = True
        for name, path in places.items():
            if wanted and wanted not in name and name not in wanted:
                continue
            outcome.lines.append(f"{name}: {path}")
        if not outcome.lines:
            outcome.lines.append(f"app: {base}")

    def _do_list_capabilities(self, step, outcome: Outcome) -> None:
        """What this app can really do, from the tool table itself.

        The answer to "bisa ekspor pdf gak" has to come from here and not from
        the model's imagination: a tool that is not in the registry is a thing
        the app cannot do, and saying so is the honest answer.
        """
        wanted = step["text"].strip().lower()
        names = sorted(CAPABILITIES)
        if wanted:
            names = [
                name for name in names
                if wanted in name or wanted in CAPABILITIES[name].lower()
            ]
            if not names:
                outcome.ran = True
                outcome.lines.append(f"gak ada tool buat {step['text']}")
                return
            outcome.ran = True
            outcome.lines.append("ada " + " ".join(names))
            return
        outcome.ran = True
        outcome.lines.append(f"{len(names)} tool. " + " ".join(names))

    # -- writing -----------------------------------------------------------

    def _do_create_note(self, step, outcome: Outcome) -> None:
        existing = self.notes.name_for_title(step["note"])
        if existing is not None:
            outcome.opened = existing
            outcome.ran = True
            outcome.lines.append(f"@{self.notes.title_of(existing)} sudah ada")
            return
        name = self.notes.create(step["note"])
        if name is None or self.notes.name_for_title(step["note"]) is None:
            # Asked for, but not there: say so rather than report a note that
            # the folder does not have.
            outcome.failed = True
            outcome.lines.append(f"gagal membuat note {step['note']}")
            return
        outcome.opened = name
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(f"ok @{self.notes.title_of(name)}")

    def _append(self, step, outcome: Outcome, line: str, said: str) -> None:
        name = self.notes.name_for_title(step["note"])
        if name is None:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        if not self.commands.append_line(name, line):
            outcome.failed = True
            outcome.lines.append(f"gagal menulis ke @{step['note']}")
            return
        outcome.opened = name
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(said)

    def _do_append_content(self, step, outcome: Outcome) -> None:
        """Content goes into the note, and the chat only says that it did.

        Repeating a whole explanation in the chat says nothing new — it is
        already on screen in the note that just opened.
        """
        if not step["text"]:
            return
        self._append(step, outcome, step["text"], f"ok @{step['note']}")

    def _do_append_entry(self, step, outcome: Outcome) -> None:
        from datetime import datetime

        parts = [f"[0] {step['text']}".rstrip()]
        parts.extend(f"@{name}" for name in step["mentions"])
        if step["amount"] is not None:
            parts.append(str(step["amount"]))
        parts.append(datetime.now().strftime(STAMP_FORMAT))
        line = " ".join(parts)
        self._append(step, outcome, line, " ".join(line.split()[:-2]))

    def _do_append_checkbox(self, step, outcome: Outcome) -> None:
        line = f"[0] {step['text']}".rstrip()
        if line == "[0]":
            line = "[0] "
        self._append(step, outcome, line, line.strip())

    def _do_append_list_item(self, step, outcome: Outcome) -> None:
        """Add a numbered item, carrying on from the numbers already there."""
        if not step["text"]:
            return
        name = self.notes.name_for_title(step["note"])
        if name is None:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        highest = 0
        for line in self.notes.content(name).splitlines():
            match = _NUMBERED.match(line)
            if match:
                highest = max(highest, int(match.group(1)))
        line = f"{highest + 1}. {step['text']}"
        self._append(step, outcome, line, line)

    def _do_rename_note(self, step, outcome: Outcome) -> None:
        """A new title, and every link to the old one carried across.

        Mentions resolve by title, so renaming without rewriting them would
        quietly cut the note out of the graph while looking like it worked.
        """
        name = self.notes.name_for_title(step["note"])
        title = plain_text(step["text"])
        if name is None or not title:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        if self.notes.name_for_title(title) is not None:
            outcome.failed = True
            outcome.lines.append(f"@{title} sudah dipakai")
            return

        old = step["note"]
        content = self.notes.content(name)
        lines = content.splitlines()
        for index, line in enumerate(lines):
            if line.strip():
                lines[index] = f"@{title}"
                break
        if not self.notes.save(name, "\n".join(lines).rstrip("\n") + "\n"):
            outcome.failed = True
            outcome.lines.append(f"gagal menulis ke @{old}")
            return

        # Now the links pointing at the old name, everywhere else.
        pattern = re.compile(r"@" + re.escape(old) + r"(?![\w])")
        moved = 0
        for other in list(self.notes.all_notes()):
            if other.name == name:
                continue
            fresh, hits = pattern.subn(f"@{title}", other.content)
            if hits and self.notes.save(other.name, fresh):
                moved += hits

        self.notes.scan()
        if self.notes.name_for_title(title) is None:
            outcome.failed = True
            outcome.lines.append(f"gagal ganti nama @{old}")
            return
        outcome.opened = self.notes.name_for_title(title)
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(
            f"ok @{old} jadi @{title}"
            + (f" dan {moved} link ikut pindah" if moved else "")
        )

    def _do_delete_note(self, step, outcome: Outcome) -> None:
        """Delete the node, which means every file that declares its title."""
        names = self.notes.names_for_title(step["note"])
        if not names:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        for name in names:
            self.app.release_note(name)
            self.notes.delete(name)
        self.notes.scan()
        if self.notes.name_for_title(step["note"]) is not None:
            outcome.failed = True
            outcome.lines.append(f"gagal menghapus @{step['note']}")
            return
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(
            f"ok hapus @{step['note']}"
            + (f" ({len(names)} file)" if len(names) > 1 else "")
        )

    def _sweep(self, titles: list[str], outcome: Outcome) -> None:
        """Delete a set of notes and then go back to the folder to check.

        The count reported is the one the disk agrees with: whatever survived
        is named, and a sweep that did not finish says so instead of claiming
        it did.
        """
        # Every file behind each title, not only the one the index picked:
        # leaving a twin behind brings the node back on the next scan.
        names = [
            name for title in titles for name in self.notes.names_for_title(title)
        ]
        if not names:
            outcome.failed = True
            outcome.lines.append("tidak ada note yang cocok")
            return
        for name in names:
            self.app.release_note(name)
            self.notes.delete(name)

        # Ask the folder itself what is left rather than trusting the loop.
        self.notes.scan()
        left = [
            title for title in titles
            if self.notes.name_for_title(title) is not None
        ]
        gone = len(names) - len(left)
        outcome.changed = True
        outcome.ran = True
        remaining = self.notes.titles()
        if left:
            # Say which files are still holding the title. Without that the
            # only answer to "kenapa gagal" is a guess, and a guess is what
            # this whole layer exists to avoid.
            outcome.failed = True
            stuck = []
            for title in left[:8]:
                files = " ".join(self.notes.names_for_title(title))
                stuck.append(f"@{title} ({files})" if files else f"@{title}")
            outcome.lines.append(
                f"hapus {gone} note tapi {len(left)} gagal. masih ada filenya: "
                + " ".join(stuck)
            )
            return
        outcome.lines.append(
            f"ok hapus {gone} note."
            + (" sisa " + " ".join(f"@{title}" for title in remaining[:8])
               if remaining else " tidak ada note tersisa")
            + (f" dan {len(remaining) - 8} lagi" if len(remaining) > 8 else "")
        )

    def _do_delete_notes(self, step, outcome: Outcome) -> None:
        self._sweep(step["mentions"], outcome)

    def _do_delete_notes_except(self, step, outcome: Outcome) -> None:
        """Every note but the ones named. The app works out which those are."""
        keep = {title.lower() for title in step["mentions"]}
        targets = [
            note.title for note in self.notes.graph_notes()
            if note.title.lower() not in keep
        ]
        if not targets:
            outcome.ran = True
            outcome.lines.append("tidak ada yang perlu dihapus")
            return
        self._sweep(targets, outcome)

    def _do_restore_note(self, step, outcome: Outcome) -> None:
        name = self.notes.restore(step["note"])
        if name is None:
            outcome.failed = True
            outcome.lines.append(f"gagal balikin {step['note']}")
            return
        outcome.opened = name
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(f"ok balikin @{self.notes.title_of(name) or name}")

    def _do_undo_last(self, step, outcome: Outcome) -> None:
        """Take back the last thing that changed a note, from the action log.

        The log is the record of what happened, so undo aims at that and not
        at what the sentence before it seemed to say. Only the two operations
        with an exact opposite can be undone; everything else says so.
        """
        record = self.app.last_action(tuple(UNDOABLE))
        if record is None:
            outcome.ran = True
            outcome.failed = True
            outcome.lines.append("gak ada yang bisa dibatalin")
            return
        title = record.get("note", "")
        how = UNDOABLE.get(record.get("tool", ""), "")
        if how == "restore":
            name = self.notes.restore(title)
            if name is None:
                outcome.failed = True
                outcome.lines.append(f"gagal balikin @{title}")
                return
            outcome.opened = name
            outcome.changed = True
            outcome.ran = True
            outcome.lines.append(f"ok balikin @{self.notes.title_of(name) or title}")
            return
        # It was a note being made: undoing that is moving it to the trash,
        # where it can still be brought back again.
        names = self.notes.names_for_title(title)
        if not names:
            outcome.ran = True
            outcome.failed = True
            outcome.lines.append(f"gak ada note @{title}")
            return
        for name in names:
            self.app.release_note(name)
            self.notes.delete(name)
        self.notes.scan()
        if self.notes.name_for_title(title) is not None:
            outcome.failed = True
            outcome.lines.append(f"gagal batalin @{title}")
            return
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(f"ok batal buat @{title}")

    def _do_tick(self, step, outcome: Outcome) -> None:
        """Mark an entry done or not done, without touching its words."""
        name = self.notes.name_for_title(step["note"])
        if name is None:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        wanted = step["match"].lower()
        if len(wanted) < SHORTEST_MATCH:
            return
        mark = "1" if step["value"] in ("1", "done", "selesai", "true") else "0"
        lines, changed = [], 0
        for line in self.notes.content(name).splitlines():
            if is_entry(line) and wanted in plain_text(line).lower():
                lines.append(_TASK_MARK.sub(f"[{mark}]", line, count=1))
                changed += 1
            else:
                lines.append(line)
        if not changed:
            outcome.failed = True
            outcome.lines.append(f"tidak ketemu {step['match']} di @{step['note']}")
            return
        if not self.notes.save(name, "\n".join(lines).rstrip("\n") + "\n"):
            outcome.failed = True
            outcome.lines.append(f"gagal menulis ke @{step['note']}")
            return
        outcome.opened = name
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(
            f"ok {'centang' if mark == '1' else 'buka centang'} "
            f"{changed} baris di @{step['note']}"
        )

    def _do_delete_lines(self, step, outcome: Outcome) -> None:
        """Remove the lines that carry some text, and say how many went."""
        name = self.notes.name_for_title(step["note"])
        if name is None:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        wanted = step["match"].lower()
        content = self.notes.content(name)
        kept, gone, numbered = [], 0, False
        for line in content.splitlines():
            plain = plain_text(line).lower()
            if line.strip() and wanted in plain and not line.lstrip().startswith("@"):
                gone += 1
                numbered = numbered or _NUMBERED.match(line) is not None
                continue
            kept.append(line)
        if not gone:
            outcome.failed = True
            outcome.lines.append(f"tidak ketemu {step['match']} di @{step['note']}")
            return
        tidied = False
        if numbered:
            # Only when a numbered line was the thing removed. Deleting an
            # ordinary sentence must not quietly renumber a list nobody asked
            # about — hand-typed numbers are the owner's, not ours.
            renumbered = _renumbered(kept)
            tidied = renumbered != kept
            kept = renumbered
        body = "\n".join(kept).rstrip("\n") + "\n"
        if not self.notes.save(name, body):
            outcome.failed = True
            outcome.lines.append(f"gagal menulis ke @{step['note']}")
            return
        outcome.opened = name
        outcome.changed = True
        outcome.ran = True
        said = f"ok hapus {gone} baris dari @{step['note']}"
        outcome.lines.append(said + (". nomornya dirapikan" if tidied else ""))

    def _do_replace_lines(self, step, outcome: Outcome) -> None:
        """Rewrite the lines that carry some text, keeping box and date.

        A correction is not a deletion followed by a new entry: redoing it
        that way would move a purchase to today and lose whether it was
        ticked. The tick and the stamp belong to the thing, not to the edit.
        """
        name = self.notes.name_for_title(step["note"])
        if name is None:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        wanted = step["match"].lower()
        fresh = plain_text(step["text"]).strip()
        if not fresh:
            return
        written, changed = [], 0
        for line in self.notes.content(name).splitlines():
            plain = plain_text(line).lower()
            if (
                not line.strip() or wanted not in plain
                or line.lstrip().startswith("@")
            ):
                written.append(line)
                continue
            mark = _TASK_MARK.search(line)
            stamp = ""
            if entry_date(line) is not None:
                stamp = " " + " ".join(line.split()[-2:])
            box = f"[{mark.group(1)}] " if mark else ""
            written.append(f"{box}{fresh}{stamp}")
            changed += 1
        if not changed:
            outcome.failed = True
            outcome.lines.append(f"tidak ketemu {step['match']} di @{step['note']}")
            return
        body = "\n".join(written).rstrip("\n") + "\n"
        if not self.notes.save(name, body):
            outcome.failed = True
            outcome.lines.append(f"gagal menulis ke @{step['note']}")
            return
        if fresh.lower() not in self.notes.content(name).lower():
            # Read back before saying it happened.
            outcome.failed = True
            outcome.lines.append(f"gagal ganti di @{step['note']}")
            return
        outcome.opened = name
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(f"ok ganti {changed} baris di @{step['note']}")

    def _do_link_notes(self, step, outcome: Outcome) -> None:
        name = self.notes.name_for_title(step["note"])
        if name is None:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        added = [
            title for title in step["mentions"]
            if title != step["note"] and title not in self.notes.get(name).mentions
        ]
        if not added:
            outcome.ran = True
            outcome.opened = name
            outcome.lines.append(f"@{step['note']} sudah terhubung")
            return
        if not self.commands.append_line(name, " ".join(f"@{title}" for title in added)):
            outcome.failed = True
            outcome.lines.append(f"gagal menulis ke @{step['note']}")
            return
        # An edge is only real once the note says so: read it back.
        self.notes.scan()
        missed = [
            title for title in added
            if title not in (self.notes.get(name).mentions if self.notes.get(name) else ())
        ]
        if missed:
            outcome.failed = True
            outcome.lines.append(
                "gagal menghubungkan " + " ".join(f"@{title}" for title in missed)
            )
            return
        outcome.opened = name
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(
            f"ok @{step['note']} " + " ".join(f"@{title}" for title in added)
        )

    def _do_unlink_notes(self, step, outcome: Outcome) -> None:
        name = self.notes.name_for_title(step["note"])
        if name is None:
            outcome.failed = True
            outcome.lines.append(f"tidak ada note @{step['note']}")
            return
        content = self.notes.content(name)
        removed = 0
        for title in step["mentions"]:
            pattern = re.compile(r"@" + re.escape(title) + r"(?![\w])")
            content, count = pattern.subn("", content)
            removed += count
        if not removed:
            outcome.failed = True
            outcome.lines.append(f"@{step['note']} tidak menyebut itu")
            return
        cleaned = "\n".join(
            " ".join(line.split()) if line.strip() else "" for line in content.splitlines()
        )
        if not self.notes.save(name, cleaned.rstrip("\n") + "\n"):
            outcome.failed = True
            outcome.lines.append(f"gagal menulis ke @{step['note']}")
            return
        outcome.opened = name
        outcome.changed = True
        outcome.ran = True
        outcome.lines.append(
            f"ok lepas " + " ".join(f"@{title}" for title in step["mentions"])
        )

    # -- the app itself ----------------------------------------------------

    def _do_set_voice(self, step, outcome: Outcome) -> None:
        if step["value"] not in ("on", "off"):
            return
        self.app.set_voice(step["value"] == "on")
        outcome.ran = True
        outcome.lines.append(f"ok voice {step['value']}")

    def _do_set_reader(self, step, outcome: Outcome) -> None:
        if step["value"] not in ("claude", "qwen", "auto"):
            return
        self.app.set_reader(step["value"])
        outcome.ran = True
        outcome.lines.append(f"ok pake {step['value']}")

    def _do_set_whisper(self, step, outcome: Outcome) -> None:
        if step["value"] not in ("small", "large-v3-turbo", "turbo"):
            return
        value = "large-v3-turbo" if step["value"] == "turbo" else step["value"]
        self.app.set_whisper(value)
        outcome.ran = True
        outcome.lines.append(f"ok whisper {value}")

    def _do_set_tts(self, step, outcome: Outcome) -> None:
        wanted = (step["value"] or step["text"]).strip()
        if not wanted:
            return
        picked = self.app.set_tts(wanted)
        outcome.ran = True
        if not picked:
            outcome.failed = True
            outcome.lines.append("gak ada suara yang cocok di mesin ini")
            return
        outcome.lines.append(f"ok suara {picked}")

    def _do_music(self, step, outcome: Outcome) -> None:
        """The player, driven through the same door the rules use."""
        action = step["value"]
        if action not in ("play", "pause", "resume", "stop", "next",
                          "previous", "list", "download", "rename"):
            return
        outcome.ran = True
        said = self.app.run_music(action, step["text"])
        if said is None:
            outcome.failed = True
            outcome.lines.append("gak bisa muter di mesin ini")
            return
        outcome.lines.append(said)

    def _do_set_speak(self, step, outcome: Outcome) -> None:
        if step["value"] not in ("on", "off", "mic", "nyala", "mati", "hidup"):
            return
        self.app.set_speak(step["value"])
        outcome.ran = True
        outcome.lines.append(f"ok suara {self.app.speaking()}")

    def _do_remind(self, step, outcome: Outcome) -> None:
        """Set something to be said later, and read it back to be sure."""
        text = plain_text(step["text"])
        when = read_when(step["value"] or step["match"])
        if not text or when is None:
            outcome.failed = True
            outcome.lines.append("jam nya belum jelas")
            return
        outcome.ran = True
        if not self.app.add_reminder(when, text):
            outcome.failed = True
            outcome.lines.append(f"gagal simpan pengingat {text}")
            return
        outcome.lines.append(
            f"ok ingetin {text} {when.strftime(STAMP_FORMAT)}"
        )

    def _do_remember(self, step, outcome: Outcome) -> None:
        """Keep a fact under a name of its own, on disk, for good."""
        key = plain_text(step["text"]).lower().replace(" ", "_")
        value = plain_text(step["value"])
        if not key or not value:
            return
        self.app.remember(key, value)
        outcome.ran = True
        # Read it back from the file that was just written: a memory that did
        # not survive the write is not a memory.
        if self.app.memory().get(key) != value:
            outcome.failed = True
            outcome.lines.append(f"gagal inget {key.replace('_', ' ')}")
            return
        outcome.lines.append(f"ok inget {key.replace('_', ' ')} {value}")

    def _do_forget(self, step, outcome: Outcome) -> None:
        key = plain_text(step["text"] or step["value"]).lower().replace(" ", "_")
        if not key:
            return
        outcome.ran = True
        if self.app.forget(key):
            outcome.lines.append(f"ok lupakan {key.replace('_', ' ')}")
        else:
            outcome.failed = True
            outcome.lines.append(f"tidak ada yang diingat tentang {key}")

    def _do_recall(self, step, outcome: Outcome) -> None:
        """Read memory back. A question about it must never write to it."""
        kept = self.app.memory()
        key = plain_text(step["text"] or step["value"]).lower().replace(" ", "_")
        outcome.ran = True
        if key:
            value = kept.get(key)
            if value:
                outcome.lines.append(f"{key.replace('_', ' ')} {value}")
                return
            # Not that name exactly: search what is kept, so "minuman" finds
            # "minuman_favorit" and "kopi" finds whatever holds it.
            near = [
                f"{name.replace('_', ' ')} {held}"
                for name, held in sorted(kept.items())
                if key in name or key in held.lower()
            ]
            outcome.lines.append(
                ". ".join(near) if near
                else f"gue belum inget {key.replace('_', ' ')}"
            )
            return
        outcome.lines.append(
            ". ".join(f"{name.replace('_', ' ')} {value}"
                      for name, value in sorted(kept.items()))
            or "gue belum inget apa apa"
        )

    def _do_remember_name(self, step, outcome: Outcome) -> None:
        name = plain_text(step["value"] or step["text"]).title()
        if not name:
            return
        self.app.remember_name(name)
        outcome.ran = True
        outcome.lines.append(f"ok {name}")


def plan_with(reader, request: str) -> dict | None:
    """Ask one model for a plan. Returns the raw answer, unvalidated."""
    raw = reader.plan(INSTRUCTIONS, request, PLAN_SCHEMA)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return None
    return raw if isinstance(raw, dict) else None
