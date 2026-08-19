"""The reader that also repairs what the microphone got wrong.

Whisper hands over what it thinks it heard — "Open Pungging", "Mira, allora" —
and the rules have no way back from that. Claude is given the same sentence
together with the list of notes that exist, so it can answer two questions at
once: what was this person most likely saying, and what should happen because
of it.

This is the only part of the app that talks to the internet, and it only ever
runs when the rules and the local model have both given up. The sentence and
the note titles are what leave the machine; the notes themselves never do.

The key is read from the ANTHROPIC_API_KEY environment variable, or from a file
called ``claude.key`` next to main.py. It is never written to voice.log.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .commands import Command, SPENDING_NOTE, plain_text
from .understanding import ANSWER_SCHEMA, shape

MODEL = "claude-opus-5"
TIMEOUT = 20.0        # a voice command that takes longer has lost the moment
MAX_TOKENS = 2000     # thinking is on by default and shares this budget
KEY_FILE = "claude.key"

INSTRUCTIONS = """You read one sentence spoken in Indonesian to a note-taking \
app and say what it asked for.

The sentence comes from speech recognition, so names are often mangled:
"Open Pungging" is someone asking for the note "Pengeluaran", "buka hedar" is
"buka Badar". Work out which note was meant from the list you are given, and
put the sentence as you understand it in "heard", spelling every note the way
the list spells it. If nothing in the list plausibly fits, leave "note" empty
rather than picking the nearest one.

action "open" only moves to a note. action "write" adds one entry to it.
action "none" is for anything that was not an instruction — chatter, half a
sentence, noise.

Money always goes in "amount" as a plain number of rupiah, never inside "text";
"sepuluh ribu" and "10rb" are both 10000. Anything bought, paid or spent goes
to the note "%SPENDING%", with the shop or the person in "mentions". People and
projects that are only talked about belong in "mentions", not "note". Leave
filler out of "text": tadi, saya, gue, sudah, tolong, catat.

Notes that exist: %NOTES%"""

# For "mira cari tau ..." questions. The answer lands in a narrow chat pane,
# so it has to read like one spoken sentence, not a page. The whole app allows
# only letters, digits, "." and "@" — the answers follow the same rule.
ANSWER_INSTRUCTIONS = """You are mira, the assistant inside a note-taking app.
Answer the question in the language it was asked in (usually Indonesian).
One short paragraph, two sentences at most, straight to the point.
Plain sentences only: no lists, no headings, no markdown, no preamble.
Use only letters, digits, spaces, periods and @. No commas, hyphens,
parentheses or quotes anywhere."""

# Searching runs on Anthropic's servers, not here: no browser is installed, no
# second key is needed, and the results arrive with their sources attached.
# Billed per search on top of tokens, so it is capped and only ever offered to
# questions — never to a plan that is about to change a note.
WEB_TOOL = "web_search_20250305"
MAX_SEARCHES = 3
WEB_INSTRUCTIONS = """
You can search the web. Search when the answer depends on something current,
local or changing: prices, hours, news, the weather, where something is. Answer
from what you know when it is settled knowledge. Never say you have no internet
access when this tool is here. Keep the answer to two sentences even after
searching."""

# For "di note X kasi penjelasan ..." — content written into the note itself.
COMPOSE_INSTRUCTIONS = """You write a short piece of note content for a
note-taking app. The user tells you which note it is for and what it should
say. Answer with the content only, in the language of the request (usually
Indonesian): two to four short sentences, no lists, no headings, no markdown,
no preamble. Use only letters, digits, spaces, periods and @. No commas,
hyphens, parentheses or quotes anywhere."""


def _sources(reply) -> list[str]:
    """The sites an answer leaned on, newest first, without repeats.

    Only the host: "bbc.com". Everything shown in this app goes through
    plain_text(), which keeps letters, digits, "." and "@" — a whole link
    would come out as rubble.
    """
    found: list[str] = []
    for block in getattr(reply, "content", []):
        for citation in getattr(block, "citations", None) or []:
            url = getattr(citation, "url", "") or ""
            host = url.split("//")[-1].split("/")[0].removeprefix("www.")
            if host and host not in found:
                found.append(host)
    return found[:3]


def _api_key(project_dir: Path | None = None) -> str:
    """The key, from the environment or from a file kept next to the app."""
    key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    if key:
        return key
    if project_dir is not None:
        try:
            return (project_dir / KEY_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return ""


class Cloud:
    """Asks Claude, and stays quiet when there is no key or no line out."""

    def __init__(self, notes, project_dir: Path | None = None, model: str = MODEL):
        self.notes = notes
        self.model = model
        self.project_dir = project_dir
        self.last_error = ""
        self.last_heard = ""
        self._client = None
        self._broken = False   # a bad key is not worth retrying every sentence

    # ------------------------------------------------------------- plumbing

    def available(self) -> bool:
        return bool(_api_key(self.project_dir)) and not self._broken

    def _connect(self):
        if self._client is not None:
            return self._client
        try:
            import anthropic
        except ImportError:
            self.last_error = "the anthropic package is not installed"
            self._broken = True
            return None
        key = _api_key(self.project_dir)
        if not key:
            return None
        self._client = anthropic.Anthropic(
            api_key=key, timeout=TIMEOUT, max_retries=1
        )
        return self._client

    def _ask(self, sentence: str) -> dict | None:
        client = self._connect()
        if client is None:
            return None
        titles = self.notes.titles()
        system = (
            INSTRUCTIONS
            .replace("%SPENDING%", SPENDING_NOTE)
            .replace("%NOTES%", ", ".join(titles) or "(none yet)")
        )
        try:
            import anthropic
            reply = client.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=system,
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
                },
                messages=[{"role": "user", "content": sentence}],
            )
        except Exception as error:  # no network, bad key, rate limit, refusal
            self.last_error = str(error)
            try:
                if isinstance(error, anthropic.AuthenticationError):
                    self._broken = True  # the key is wrong; stop asking
            except Exception:
                pass
            print(f"cloud: {error}", file=sys.stderr)
            return None

        if reply.stop_reason == "refusal":
            self.last_error = "refused"
            return None
        text = next((b.text for b in reply.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except (ValueError, json.JSONDecodeError) as error:
            self.last_error = str(error)
            return None

    # --------------------------------------------------------------- public

    def plan(self, instructions: str, request: str, schema: dict) -> dict | None:
        """Answer a request with a structured plan. See :mod:`app.agent`."""
        client = self._connect()
        if client is None:
            return None
        try:
            reply = client.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=instructions,
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": schema},
                },
                messages=[{"role": "user", "content": request}],
            )
        except Exception as error:
            self.last_error = str(error)
            print(f"cloud: {error}", file=sys.stderr)
            return None
        if reply.stop_reason == "refusal":
            self.last_error = "refused"
            return None
        text = next((b.text for b in reply.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except (ValueError, json.JSONDecodeError) as error:
            self.last_error = str(error)
            return None

    def answer(self, question: str, web: bool = False) -> str:
        """A short spoken-style answer for the chat, or "" when there is none.

        With ``web``, Claude may search the internet for it. The searching
        happens on Anthropic's side, so nothing new is installed here and no
        second key is needed — but the question does leave this machine, and
        each search is billed, so it is only ever offered on the asking path.
        """
        return self._say_plainly(ANSWER_INSTRUCTIONS, question, web=web)

    def compose(self, request: str) -> str:
        """A few sentences of note content, or "" when none could be written."""
        return self._say_plainly(COMPOSE_INSTRUCTIONS, request)

    def _say_plainly(self, instructions: str, request: str, web: bool = False) -> str:
        client = self._connect()
        if client is None:
            return ""
        call = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": instructions + (WEB_INSTRUCTIONS if web else ""),
            "output_config": {"effort": "low"},
        }
        if web:
            call["tools"] = [{
                "type": WEB_TOOL, "name": "web_search", "max_uses": MAX_SEARCHES,
            }]
        talk = [{"role": "user", "content": request}]
        self.searched = 0
        try:
            for _ in range(2):
                reply = client.messages.create(messages=talk, **call)
                self.searched += getattr(
                    getattr(reply.usage, "server_tool_use", None),
                    "web_search_requests", 0,
                ) or 0
                if reply.stop_reason != "pause_turn":
                    break
                # A long search was paused mid-turn: hand the whole assistant
                # message back untouched and let it carry on.
                talk = talk + [{"role": "assistant", "content": reply.content}]
        except Exception as error:
            self.last_error = str(error)
            print(f"cloud: {error}", file=sys.stderr)
            return ""
        if reply.stop_reason == "refusal":
            return ""
        text = " ".join(
            block.text for block in reply.content if block.type == "text"
        )
        where = _sources(reply)
        if where:
            # Where it came from, in the only shape this app can hold: the
            # site's name. A full link would lose its slashes to plain_text.
            text += " sumber " + " ".join(where)
        # The instructions already ask for the app's characters only; this
        # makes it a guarantee rather than a hope.
        return plain_text(text)

    def understand(self, sentence: str, fallback_note: str | None = None) -> Command | None:
        """One sentence in, one Command out, or None when it made no sense."""
        raw = self._ask(sentence)
        if not isinstance(raw, dict):
            return None
        self.last_heard = " ".join(str(raw.get("heard") or "").split())
        return shape(
            raw,
            self.notes,
            sentence,
            fallback_note=fallback_note,
            spoken=self.last_heard,
        )
