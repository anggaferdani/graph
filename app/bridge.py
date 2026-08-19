"""QWebChannel bridge: Python (data) <-> JavaScript (3D rendering)."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal, Slot


class Bridge(QObject):
    """Registered on the web channel as ``bridge``.

    Python -> JS : ``graphChanged`` / ``nodeSelected`` signals.
    JS -> Python : ``requestGraph`` / ``openNote`` / ``frontendReady`` slots.
    """

    # Emitted towards JavaScript.
    graphChanged = Signal(str)   # graph JSON
    nodeSelected = Signal(str)   # node id, "" clears the selection

    # Emitted towards the Qt side only.
    openNoteRequested = Signal(str)
    selectionCleared = Signal()
    frontendLoaded = Signal()

    def __init__(self, graph_json_provider, parent: QObject | None = None):
        super().__init__(parent)
        self._graph_json_provider = graph_json_provider

    @Slot(result=str)
    def requestGraph(self) -> str:
        """Called by JS right after the channel is up, to get the first graph."""
        return self._graph_json_provider()

    @Slot(str)
    def openNote(self, node_id: str) -> None:
        if node_id:
            self.openNoteRequested.emit(node_id)

    @Slot()
    def clearSelection(self) -> None:
        """Clicking the selected node again drops the selection."""
        self.selectionCleared.emit()

    @Slot()
    def frontendReady(self) -> None:
        self.frontendLoaded.emit()

    # ------------------------------------------------------------- Python API

    def push_graph(self, graph_json: str) -> None:
        self.graphChanged.emit(graph_json)

    def push_selection(self, node_id: str) -> None:
        self.nodeSelected.emit(node_id or "")
