"""The fallback that reads sentences the rules could not.

A small language model runs locally through Ollama and turns one sentence into
the same :class:`~app.commands.Command` the rule parser produces. It is only
asked when the rules give up, so ordinary commands stay instant and the model
never gets a say in what it already understands.

Nothing leaves the machine: Ollama listens on localhost only.
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from .commands import Command, SPENDING_NOTE, plain_text
from .understanding import shape

HOST = "http://127.0.0.1:11434"
MODEL = "qwen2.5:3b"
TIMEOUT = 30

# Where the standalone Ollama was unpacked, so the app can start it itself.
SERVER = Path.home() / "AppData" / "Local" / "ollama-standalone" / "ollama.exe"

INSTRUCTIONS = """You turn one Indonesian sentence into a note action.

Answer with JSON only, no prose:
{"action": "write" | "open" | "none",
 "note": "<exact note title>",
 "text": "<what to write, without the amount>",
 "mentions": ["<note title>", ...],
 "amount": <number or null>}

Rules:
- "note" must be copied exactly from the list of notes below, or be "" when
  none fits. Never invent a note.
- action "open" means only move to that note. action "write" adds one entry.
- Money always goes in "amount" as digits, never inside "text". Spelled out
  amounts count too: "sepuluh ribu" is 10000.
- Anything bought, paid or spent goes to the note "%SPENDING%", and the shop
  goes in "mentions".
- People or projects that are only talked about go in "mentions", not "note".
- Leave out filler words: tadi, saya, gue, sudah, tolong, catat.
- If the sentence is not an instruction, answer {"action": "none"}.

Examples with notes [Angga, Fikri, Family Mart, Personal Project, %SPENDING%]:
"aku abis jajan di family mart sepuluh ribu"
{"action":"write","note":"%SPENDING%","text":"jajan","mentions":["Family Mart"],"amount":10000}
"ingetin besok follow up invoice ke fikri"
{"action":"write","note":"Angga","text":"besok follow up invoice","mentions":["Fikri"],"amount":null}
"lihat personal project dong"
{"action":"open","note":"Personal Project","text":"","mentions":[],"amount":null}
"besok kita jalan jalan ya"
{"action":"none"}
"""


class Brain:
    """Asks the local model, and knows when it cannot be reached."""

    def __init__(self, notes, model: str = MODEL, host: str = HOST):
        self.notes = notes
        self.model = model
        self.host = host
        self.last_error = ""

    # ------------------------------------------------------------- plumbing

    def available(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.host}/api/tags", timeout=2) as reply:
                names = [m["name"] for m in json.load(reply).get("models", [])]
        except (urllib.error.URLError, OSError, ValueError):
            return False
        return any(name.startswith(self.model.split(":")[0]) for name in names)

    def start_server(self) -> bool:
        """Launch Ollama in the background if it is installed but not running."""
        if self.available():
            return True
        if not SERVER.exists():
            return False
        try:
            subprocess.Popen(
                [str(SERVER), "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as error:
            print(f"brain: could not start ollama ({error})", file=sys.stderr)
            return False
        return True

    def _ask(self, sentence: str) -> dict | None:
        titles = self.notes.titles()
        prompt = (
            INSTRUCTIONS.replace("%SPENDING%", SPENDING_NOTE)
            + "\nNotes: "
            + ", ".join(titles)
            + f"\n\nSentence: {sentence}"
        )
        body = json.dumps(
            {
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0, "num_predict": 200},
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{self.host}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as reply:
                answer = json.load(reply).get("response", "")
            return json.loads(answer)
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as error:
            self.last_error = str(error)
            return None

    # --------------------------------------------------------------- public

    def answer(self, question: str) -> str:
        """A short answer for the chat. A 3B model knows less than it sounds
        like it does, so this is the fallback when Claude cannot be reached."""
        body = json.dumps(
            {
                "model": self.model,
                "prompt": (
                    "Jawab pertanyaan berikut dalam satu paragraf pendek, "
                    "paling banyak dua kalimat, tanpa daftar dan tanpa "
                    f"markdown.\n\nPertanyaan: {question}\n\nJawaban:"
                ),
                "stream": False,
                "options": {"temperature": 0.2, "num_predict": 160},
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{self.host}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as reply:
                text = json.load(reply).get("response", "")
        except (urllib.error.URLError, OSError, ValueError) as error:
            self.last_error = str(error)
            return ""
        return plain_text(text)

    def compose(self, request: str) -> str:
        """Note content from the local model: same door as answer()."""
        return self.answer(request)

    def plan(self, instructions: str, request: str, schema: dict) -> dict | None:
        """A plan from the local model. It is weaker at this than Claude, so
        the guards in :mod:`app.agent` matter more here, not less."""
        body = json.dumps(
            {
                "model": self.model,
                "prompt": f"{instructions}\n\n{request}\n\nJSON:",
                "stream": False,
                "format": schema,
                "options": {"temperature": 0, "num_predict": 700},
            }
        ).encode("utf-8")
        request_out = urllib.request.Request(
            f"{self.host}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request_out, timeout=TIMEOUT) as reply:
                answer = json.load(reply).get("response", "")
            return json.loads(answer)
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as error:
            self.last_error = str(error)
            return None

    def understand(self, sentence: str, fallback_note: str | None = None) -> Command | None:
        """One sentence in, one Command out, or None when it made no sense.

        A small model guesses more than it knows, so the answer goes through
        the same guards as every other model's: see :mod:`app.understanding`.
        """
        raw = self._ask(sentence)
        return shape(raw, self.notes, sentence, fallback_note=fallback_note)
