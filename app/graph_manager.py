"""Turns the note collection into graph data (nodes + undirected edges)."""

from __future__ import annotations

import json

from .note_manager import NoteManager


class GraphManager:
    """Builds the JSON payload consumed by the Three.js frontend."""

    def __init__(self, note_manager: NoteManager):
        self.notes = note_manager

    def build(self) -> dict:
        # Only notes that declare an "@Title" first line become nodes.
        notes = self.notes.graph_notes()
        degree: dict[str, int] = {note.title: 0 for note in notes}

        # An "A mentions B" and a "B mentions A" collapse into a single edge.
        pairs: set[tuple[str, str]] = set()
        for note in notes:
            for target in note.mentions:
                if target == note.title or target not in degree:
                    continue
                pairs.add(
                    (note.title, target) if note.title < target else (target, note.title)
                )

        for source, target in pairs:
            degree[source] += 1
            degree[target] += 1

        # The declared title is both the node id and its label.
        nodes = [
            {"id": note.title, "title": note.title, "degree": degree[note.title]}
            for note in notes
        ]
        edges = [
            {"source": source, "target": target}
            for source, target in sorted(pairs)
        ]
        return {"nodes": nodes, "edges": edges}

    def to_json(self) -> str:
        return json.dumps(self.build(), ensure_ascii=False, separators=(",", ":"))
