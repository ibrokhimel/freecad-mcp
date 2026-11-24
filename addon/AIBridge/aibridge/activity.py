"""Activity log + user-control flags shared by dispatcher (writer) and panel (reader).

All calls happen on the FreeCAD main thread, so no locking is needed.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

MAX_ENTRIES = 500


@dataclass
class ActivityEntry:
    id: int
    time: float
    method: str
    label: str
    params: dict
    status: str = "running"  # running | ok | error | rejected
    summary: str = ""
    error: dict | None = None
    duration_ms: int = 0
    source: str = "ai"  # ai | manual
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["time"] = time.strftime("%H:%M:%S", time.localtime(self.time))
        return d


class _State:
    def __init__(self) -> None:
        self.entries: list[ActivityEntry] = []
        self._next_id = 1
        self._listeners: list[Callable[[ActivityEntry], None]] = []
        # User control flags (set from the panel)
        self.paused = False
        self.code_execution_enabled = False

    # -- log ---------------------------------------------------------------
    def start(self, method: str, label: str, params: dict, source: str = "ai") -> ActivityEntry:
        entry = ActivityEntry(id=self._next_id, time=time.time(), method=method, label=label,
                              params=_short_params(params), source=source)
        self._next_id += 1
        self.entries.append(entry)
        del self.entries[:-MAX_ENTRIES]
        self._emit(entry)
        return entry

    def finish(self, entry: ActivityEntry, status: str, summary: str = "", error: dict | None = None) -> None:
        entry.status = status
        entry.summary = summary
        entry.error = error
        entry.duration_ms = int((time.time() - entry.time) * 1000)
        self._emit(entry)

    def recent(self, limit: int = 20) -> list[dict]:
        return [e.to_dict() for e in self.entries[-limit:]]

    # -- listeners (panel) ---------------------------------------------------
    def subscribe(self, fn: Callable[[ActivityEntry], None]) -> None:
        if fn not in self._listeners:
            self._listeners.append(fn)

    def unsubscribe(self, fn: Callable[[ActivityEntry], None]) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _emit(self, entry: ActivityEntry) -> None:
        for fn in list(self._listeners):
            try:
                fn(entry)
            except Exception:  # a broken listener must never break the bridge
                pass


def _short_params(params: dict) -> dict:
    out = {}
    for k, v in (params or {}).items():
        if isinstance(v, str) and len(v) > 200:
            v = v[:200] + "…"
        out[k] = v
    return out


log = _State()
