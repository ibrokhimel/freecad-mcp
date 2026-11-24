"""The "AI Activity" dock panel: what the AI is doing in FreeCAD, and the user's controls over it.

Layout (top to bottom):
  header      AI Bridge + status pill (Running / Paused / Stopped / Error), address, clients, last request
  controls    Start/Stop server, Pause AI, Allow code execution
  activity    live list, newest first; badge colour + symbol + status word (never colour alone)
  details     full record of the selected entry: params, error message and hint
  requirements the stored design requirements and whether each one currently holds
  footer      Undo last AI step, Clear list, feedback line

Threading: activity.log listeners may be called from a server thread in headless/direct mode,
so the listener only emits a Qt signal; all widget updates happen on the GUI thread.
"""
from __future__ import annotations

import html
import json
import time
from pathlib import Path

from PySide import QtCore, QtGui

try:  # FreeCAD 1.x shim exposes QtWidgets; older shims put the widgets in QtGui
    from PySide import QtWidgets
except ImportError:  # pragma: no cover
    QtWidgets = QtGui

from . import activity, protocol, registry, server

RESOURCES = Path(__file__).resolve().parent / "resources"
DOCK_OBJECT_NAME = "AIBridge_ActivityDock"

# status -> (symbol, word, colour). Mid-tone colours stay readable on light and dark themes.
STATUS = {
    "running": ("…", "Running", "#3b82f6"),
    "ok": ("✓", "Done", "#16a34a"),
    "error": ("✗", "Failed", "#dc2626"),
    "rejected": ("⊘", "Rejected", "#d97706"),
}
MUTED = "#8b93a1"  # secondary text, readable on light and dark themes
SPINNER = ["◐", "◓", "◑", "◒"]
PILL = {
    "running": ("#16a34a", "● Running"),
    "paused": ("#d97706", "❚❚ Paused"),
    "stopped": ("#6b7280", "○ Stopped"),
    "error": ("#dc2626", "✗ Not running"),
}


def icon(name: str) -> QtGui.QIcon:
    return QtGui.QIcon(str(RESOURCES / f"{name}.svg"))


def _badge(colour: str, symbol: str, size: int = 22) -> QtGui.QIcon:
    """A coloured circle with a white symbol: status is readable by colour AND shape."""
    pm = QtGui.QPixmap(size, size)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setBrush(QtGui.QColor(colour))
    p.setPen(QtCore.Qt.NoPen)
    p.drawEllipse(1, 1, size - 2, size - 2)
    font = p.font()
    font.setBold(True)
    font.setPixelSize(int(size * 0.62))
    p.setFont(font)
    p.setPen(QtGui.QColor("white"))
    p.drawText(QtCore.QRect(0, 0, size, size), QtCore.Qt.AlignCenter, symbol)
    p.end()
    return QtGui.QIcon(pm)


def _fmt_duration(ms: int) -> str:
    return f"{ms} ms" if ms < 1000 else f"{ms / 1000:.1f} s"


def _ago(ts: float | None) -> str:
    if not ts:
        return "no requests yet"
    secs = int(time.time() - ts)
    when = time.strftime("%H:%M:%S", time.localtime(ts))
    if secs < 60:
        return f"last request {when} ({secs} s ago)"
    return f"last request {when} ({secs // 60} min ago)"


def _dispatch(method: str, params: dict) -> dict:
    """Go through the dispatcher so panel-triggered actions are logged like AI ones."""
    from . import dispatcher  # lazy: the panel must load even if the ops layer is broken

    return dispatcher.dispatch(method, params)


# ---------------------------------------------------------------------------
# server control helpers (shared with the toolbar commands in InitGui)
# ---------------------------------------------------------------------------

def _console(msg: str, error: bool = False) -> None:
    try:
        import FreeCAD

        (FreeCAD.Console.PrintError if error else FreeCAD.Console.PrintMessage)(f"AI Bridge: {msg}\n")
    except Exception:
        print(f"AI Bridge: {msg}")


def start_server() -> str:
    """Start the bridge; returns '' on success or a user-facing error message."""
    try:
        host, port = server.start()
    except server.ServerStartError as exc:
        _console(str(exc), error=True)
        return str(exc)
    _console(f"listening on {host}:{port} (discovery file {protocol.discovery_path()})")
    return ""


def stop_server() -> None:
    server.stop()
    _console("server stopped")


# ---------------------------------------------------------------------------
# the panel widget
# ---------------------------------------------------------------------------

class ActivityPanel(QtWidgets.QWidget):
    entry_changed = QtCore.Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("AIBridgeActivityPanel")
        self._items: dict[int, QtWidgets.QListWidgetItem] = {}
        self._entries: dict[int, activity.ActivityEntry] = {}
        self._spin = 0
        self._ops_ok = server.ops_layer_available()
        self._build()
        self.entry_changed.connect(self._on_entry)
        activity.log.subscribe(self._listener)
        for entry in activity.log.entries:
            self._on_entry(entry)

        self._status_timer = QtCore.QTimer(self)
        self._status_timer.timeout.connect(self.refresh_status)
        self._status_timer.start(1000)
        self._spin_timer = QtCore.QTimer(self)
        self._spin_timer.timeout.connect(self._tick_spinner)
        self._spin_timer.start(150)
        self.refresh_status()
        QtCore.QTimer.singleShot(0, self.refresh_requirements)

    # -- construction -------------------------------------------------------------------
    def _build(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # header
        head = QtWidgets.QHBoxLayout()
        logo = QtWidgets.QLabel()
        logo.setPixmap(icon("aibridge").pixmap(24, 24))
        title = QtWidgets.QLabel("AI Bridge")
        f = title.font()
        f.setPointSizeF(f.pointSizeF() + 2)
        f.setBold(True)
        title.setFont(f)
        self.pill = QtWidgets.QLabel()
        self.pill.setAlignment(QtCore.Qt.AlignCenter)
        head.addWidget(logo)
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(self.pill)
        root.addLayout(head)

        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        root.addWidget(self.info)

        self.banner = QtWidgets.QLabel()
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        root.addWidget(self.banner)

        # controls
        ctl = QtWidgets.QHBoxLayout()
        self.btn_server = QtWidgets.QPushButton()
        self.btn_server.clicked.connect(self._toggle_server)
        self.btn_pause = QtWidgets.QPushButton(icon("pause"), "Pause AI")
        self.btn_pause.setCheckable(True)
        self.btn_pause.setToolTip("While paused, every AI request is rejected (AI_PAUSED) and the model is "
                                  "left untouched. Use it to work by hand without interference.")
        self.btn_pause.toggled.connect(self._set_paused)
        ctl.addWidget(self.btn_server)
        ctl.addWidget(self.btn_pause)
        ctl.addStretch(1)
        root.addLayout(ctl)

        self.chk_code = QtWidgets.QCheckBox("Allow code execution")
        self.chk_code.setToolTip("Lets the AI run arbitrary Python inside FreeCAD (execute_code).\n"
                                 "Warning: code can read/write any file your user account can. "
                                 "Off by default; normal modelling never needs it.")
        # Explicit indicator: FreeCAD's dark stylesheets draw the default box almost invisible.
        self.chk_code.setStyleSheet(
            "QCheckBox::indicator { width: 13px; height: 13px; border: 1px solid #9ca3af; border-radius: 3px; }"
            "QCheckBox::indicator:checked { background: #dc2626; border-color: #dc2626; }")
        self.chk_code.toggled.connect(self._set_code_execution)
        root.addWidget(self.chk_code)

        split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        split.setChildrenCollapsible(False)

        # activity list
        act_box = QtWidgets.QWidget()
        act_lay = QtWidgets.QVBoxLayout(act_box)
        act_lay.setContentsMargins(0, 0, 0, 0)
        self.act_header = QtWidgets.QLabel("<b>Activity</b>")
        act_lay.addWidget(self.act_header)
        self.list = QtWidgets.QListWidget()
        self.list.setIconSize(QtCore.QSize(22, 22))
        self.list.setWordWrap(True)
        self.list.setAlternatingRowColors(True)
        self.list.setUniformItemSizes(False)
        self.list.setAccessibleName("AI activity log")
        self.list.currentItemChanged.connect(lambda cur, prev: self._show_details())
        act_lay.addWidget(self.list, 1)
        self.empty_hint = QtWidgets.QLabel(
            "No AI actions yet. Connect an MCP client (e.g. Claude Desktop) and ask it to create a part; "
            "each step will appear here.")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setStyleSheet(f"color: {MUTED}; padding: 4px;")
        act_lay.addWidget(self.empty_hint)
        split.addWidget(act_box)

        # details
        self.details = QtWidgets.QTextBrowser()
        self.details.setOpenLinks(False)
        self.details.setAccessibleName("Selected activity details")
        self.details.setPlaceholderText("Select an entry to see its parameters and any error message.")
        split.addWidget(self.details)

        # requirements
        req_box = QtWidgets.QWidget()
        req_lay = QtWidgets.QVBoxLayout(req_box)
        req_lay.setContentsMargins(0, 0, 0, 0)
        req_head = QtWidgets.QHBoxLayout()
        req_head.addWidget(QtWidgets.QLabel("<b>Requirements</b>"))
        req_head.addStretch(1)
        btn_req = QtWidgets.QToolButton()
        btn_req.setText("⟳ Refresh")
        btn_req.setToolTip("Re-check the stored design requirements against the current model.")
        btn_req.clicked.connect(self.refresh_requirements)
        req_head.addWidget(btn_req)
        req_lay.addLayout(req_head)
        self.req_list = QtWidgets.QListWidget()
        self.req_list.setIconSize(QtCore.QSize(18, 18))
        self.req_list.setWordWrap(True)
        self.req_list.setAccessibleName("Design requirements")
        req_lay.addWidget(self.req_list, 1)
        split.addWidget(req_box)
        split.setSizes([300, 160, 110])
        root.addWidget(split, 1)

        # footer
        foot = QtWidgets.QHBoxLayout()
        self.btn_undo = QtWidgets.QPushButton("↶ Undo last AI step")
        self.btn_undo.setToolTip("Undo the most recent step on FreeCAD's undo stack (logged like an AI action).")
        self.btn_undo.clicked.connect(self._undo)
        btn_clear = QtWidgets.QPushButton("Clear list")
        btn_clear.setToolTip("Hide the entries shown here. The model and the AI's log are not changed.")
        btn_clear.clicked.connect(self._clear)
        foot.addWidget(self.btn_undo)
        foot.addStretch(1)
        foot.addWidget(btn_clear)
        root.addLayout(foot)
        self.feedback = QtWidgets.QLabel()
        self.feedback.setWordWrap(True)
        root.addWidget(self.feedback)

        if not self._ops_ok:
            self.btn_undo.setEnabled(False)
            self.btn_undo.setToolTip("Unavailable: the ops layer (aibridge.dispatcher) is not loaded.")

    # -- activity log --------------------------------------------------------------------
    def _listener(self, entry: activity.ActivityEntry) -> None:
        """May run on any thread; hop to the GUI thread via a queued signal."""
        try:
            self.entry_changed.emit(entry)
        except RuntimeError:  # widget already deleted by Qt
            activity.log.unsubscribe(self._listener)

    def _on_entry(self, entry: activity.ActivityEntry) -> None:
        self._entries[entry.id] = entry
        item = self._items.get(entry.id)
        if item is None:
            item = QtWidgets.QListWidgetItem()
            item.setData(QtCore.Qt.UserRole, entry.id)
            self.list.insertItem(0, item)
            self._items[entry.id] = item
        self._render_item(item, entry)
        self.empty_hint.setVisible(False)
        self._update_counts()
        if self.list.currentItem() is item:
            self._show_details()
        if entry.status != "running":
            spec = registry.get(entry.method)
            if (spec is not None and spec.mutating) or entry.method in ("undo", "redo"):
                QtCore.QTimer.singleShot(0, self.refresh_requirements)

    def _render_item(self, item: QtWidgets.QListWidgetItem, e: activity.ActivityEntry) -> None:
        sym, word, colour = STATUS.get(e.status, ("?", e.status, "#6b7280"))
        if e.status == "running":
            sym = SPINNER[self._spin % len(SPINNER)]
        item.setIcon(_badge(colour, sym))
        when = time.strftime("%H:%M:%S", time.localtime(e.time))
        who = "  [manual]" if e.source == "manual" else ""
        line1 = f"{e.label}{who}  —  {word}"
        if e.status != "running":
            line1 += f" · {_fmt_duration(e.duration_ms)}"
        if e.status == "running":
            line2 = "working…"
        elif e.error:
            line2 = e.error.get("message", "") or e.summary
        else:
            line2 = e.summary or e.method
        item.setText(f"{line1}\n{when}  {line2}")
        tip = f"{word}: {e.label} ({e.method})"
        if e.error and e.error.get("hint"):
            tip += f"\nHint: {e.error['hint']}"
        item.setToolTip(tip)

    def _tick_spinner(self) -> None:
        running = [i for i, e in self._entries.items() if e.status == "running" and i in self._items]
        if not running:
            return
        self._spin += 1
        for i in running:
            self._render_item(self._items[i], self._entries[i])

    def _update_counts(self) -> None:
        shown = [self._entries[i] for i in self._items]
        failed = sum(1 for e in shown if e.status in ("error", "rejected"))
        txt = f"<b>Activity</b> &nbsp;<span style='color:{MUTED}'>{len(shown)} actions"
        if failed:
            txt += f" · {failed} failed/rejected"
        self.act_header.setText(txt + "</span>")

    def _clear(self) -> None:
        self.list.clear()
        self._items.clear()
        self.details.clear()
        self.empty_hint.setVisible(True)
        self._update_counts()

    def _show_details(self) -> None:
        item = self.list.currentItem()
        if item is None:
            self.details.clear()
            return
        e = self._entries.get(item.data(QtCore.Qt.UserRole))
        if e is None:
            return
        sym, word, colour = STATUS.get(e.status, ("?", e.status, "#6b7280"))
        esc = html.escape
        parts = [
            f"<p style='margin:0'><big><b>{esc(e.label)}</b></big> &nbsp;"
            f"<span style='color:{colour}'><b>{sym} {word}</b></span></p>",
            f"<p style='margin:2px 0'><code>{esc(e.method)}</code> · action #{e.id} · "
            f"{time.strftime('%H:%M:%S', time.localtime(e.time))}"
            + (f" · {_fmt_duration(e.duration_ms)}" if e.status != "running" else "")
            + f" · source: {esc(e.source)}</p>",
        ]
        if e.summary:
            parts.append(f"<p>{esc(e.summary)}</p>")
        if e.error:
            err = e.error
            parts.append(
                f"<table width='100%' cellpadding='6' style='background:{colour}22; border-left:3px solid {colour}'>"
                f"<tr><td><b>{esc(str(err.get('code', '')))}</b>: {esc(str(err.get('message', '')))}"
                + (f"<br><i>Hint:</i> {esc(str(err['hint']))}" if err.get("hint") else "")
                + "</td></tr></table>")
            if err.get("details"):
                parts.append("<p style='margin-bottom:0'><b>Error details</b></p>"
                             f"<pre>{esc(_pretty(err['details']))}</pre>")
        parts.append("<p style='margin-bottom:0'><b>Parameters</b></p>"
                     f"<pre>{esc(_pretty(e.params) if e.params else '(none)')}</pre>")
        if e.extra:
            parts.append(f"<p style='margin-bottom:0'><b>Extra</b></p><pre>{esc(_pretty(e.extra))}</pre>")
        self.details.setHtml("".join(parts))

    # -- requirements -----------------------------------------------------------------------
    def refresh_requirements(self) -> None:
        """Read requirements via the registered handler directly.

        WHY not the dispatcher: this refresh runs after every AI action; going through the
        dispatcher would add a "List requirements" entry to the log each time (noise, and a
        feedback loop risk). Reading is side-effect free, so skipping the pipeline is safe.
        """
        self.req_list.clear()
        spec = registry.get("list_requirements")
        if spec is None:
            self._req_message("Requirements unavailable: the ops layer is not loaded.")
            return
        try:
            result = spec.fn({}) or {}
        except protocol.BridgeError as exc:
            msg = "Open a document to see its requirements." if exc.code == protocol.NO_DOCUMENT else exc.message
            self._req_message(msg)
            return
        except Exception as exc:  # a broken document must not break the panel
            self._req_message(f"Could not read requirements: {exc}")
            return
        reqs = result.get("requirements", []) if isinstance(result, dict) else []
        if not reqs:
            self._req_message("No requirements stored. Ask the AI to remember one, e.g. "
                              "“keep the holes at least 5 mm from the edge”.")
            return
        for r in reqs:
            ok = bool(r.get("ok"))
            text = f"{r.get('id', '?')} · {r.get('part', '')}: {r.get('description') or r.get('expr', '')}"
            vs = r.get("value_summary")
            text += f"\n{'OK' if ok else 'VIOLATED'}" + (f" — {vs}" if vs else "")
            it = QtWidgets.QListWidgetItem(_badge("#16a34a" if ok else "#dc2626", "✓" if ok else "✗", 18), text)
            it.setToolTip(f"Expression: {r.get('expr', '')}")
            self.req_list.addItem(it)

    def _req_message(self, msg: str) -> None:
        it = QtWidgets.QListWidgetItem(msg)
        it.setFlags(QtCore.Qt.NoItemFlags)
        self.req_list.addItem(it)

    # -- header / controls ---------------------------------------------------------------------
    def refresh_status(self) -> None:
        st = server.status()
        paused = activity.log.paused
        if st["running"]:
            key = "paused" if paused else "running"
            clients = st.get("clients", 0)
            self.info.setText(f"Listening on <b>{st['host']}:{st['port']}</b> · "
                              f"{clients} client{'s' if clients != 1 else ''} connected · {_ago(st.get('last_request_time'))}")
            self.btn_server.setText("Stop server")
            self.btn_server.setIcon(icon("stop"))
            self.btn_server.setToolTip("Stop listening. Connected AI clients lose access until you start it again.")
        else:
            key = "error" if st.get("error") else "stopped"
            self.info.setText(html.escape(st["error"]) if st.get("error")
                              else "The AI cannot reach FreeCAD until the server is started.")
            self.btn_server.setText("Start server")
            self.btn_server.setIcon(icon("start"))
            self.btn_server.setToolTip(f"Listen on 127.0.0.1:{protocol.port_from_env()} for the MCP server.")
        colour, text = PILL[key]
        if key == "running":
            text += f" on {st['host']}:{st['port']}"
        self.pill.setText(text)
        self.pill.setStyleSheet(f"background:{colour}; color:white; border-radius:10px; padding:2px 10px; font-weight:bold;")
        self.pill.setToolTip({"running": "The AI can read and change the model.",
                              "paused": "Server is up but every AI request is rejected until you resume.",
                              "stopped": "Server is off.", "error": "The server failed to start."}[key])

        # keep toggles in sync with changes made from toolbar commands
        if self.btn_pause.isChecked() != paused:
            self.btn_pause.blockSignals(True)
            self.btn_pause.setChecked(paused)
            self.btn_pause.blockSignals(False)
        self.btn_pause.setText("Resume AI" if paused else "Pause AI")
        if self.chk_code.isChecked() != activity.log.code_execution_enabled:
            self.chk_code.blockSignals(True)
            self.chk_code.setChecked(activity.log.code_execution_enabled)
            self.chk_code.blockSignals(False)

        if not self._ops_ok:
            self._show_banner("Ops layer not loaded — AI requests will fail. See the Report view for the import error.",
                              "#dc2626")
        elif paused:
            self._show_banner("AI is paused: requests are rejected until you press Resume AI.", "#d97706")
        elif activity.log.code_execution_enabled:
            self._show_banner("Code execution is ON: the AI may run arbitrary Python in FreeCAD.", "#d97706")
        else:
            self.banner.setVisible(False)

    def _show_banner(self, text: str, colour: str) -> None:
        self.banner.setText(text)
        self.banner.setStyleSheet(f"background:{colour}22; border-left:3px solid {colour}; padding:4px 6px;")
        self.banner.setVisible(True)

    def _toggle_server(self) -> None:
        if server.is_running():
            stop_server()
            self._say("Server stopped.")
        else:
            err = start_server()
            self._say(err or "Server started.", error=bool(err))
        self.refresh_status()

    def _set_paused(self, on: bool) -> None:
        activity.log.paused = on
        self._say("AI paused. You can edit the model by hand; the AI will see your changes."
                  if on else "AI resumed.")
        self.refresh_status()

    def _set_code_execution(self, on: bool) -> None:
        if on:
            answer = QtWidgets.QMessageBox.warning(
                self, "Allow code execution?",
                "The AI will be able to run arbitrary Python code inside FreeCAD, with access to your files.\n\n"
                "Only enable this if you trust the connected AI client. You can turn it off at any time.",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel, QtWidgets.QMessageBox.Cancel)
            if answer != QtWidgets.QMessageBox.Yes:
                self.chk_code.blockSignals(True)
                self.chk_code.setChecked(False)
                self.chk_code.blockSignals(False)
                return
        activity.log.code_execution_enabled = on
        self._say("Code execution enabled." if on else "Code execution disabled.")
        self.refresh_status()

    def _undo(self) -> None:
        try:
            resp = _dispatch("undo", {"steps": 1})
        except Exception as exc:
            self._say(f"Undo failed: {exc}", error=True)
            return
        if resp.get("ok"):
            res = resp.get("result") or {}
            self._say(f"Undone. {res.get('available_undo', '?')} more undo step(s) available.")
        else:
            err = resp.get("error") or {}
            self._say(f"Undo failed: {err.get('message', 'unknown error')}", error=True)

    def _say(self, msg: str, error: bool = False) -> None:
        self.feedback.setText(msg)
        self.feedback.setStyleSheet("color:#dc2626;" if error else "color: palette(text);")


def _pretty(obj) -> str:
    try:
        return json.dumps(obj, indent=2, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(obj)


# ---------------------------------------------------------------------------
# dock management
# ---------------------------------------------------------------------------

_dock = None


def show_panel():
    """Create (once) and show the AI Activity dock on the right side of the main window."""
    global _dock
    import FreeCADGui

    mw = FreeCADGui.getMainWindow()
    if _dock is None or not _is_valid(_dock):
        existing = mw.findChild(QtWidgets.QDockWidget, DOCK_OBJECT_NAME)
        if existing is not None:
            _dock = existing
        else:
            _dock = QtWidgets.QDockWidget("AI Activity", mw)
            _dock.setObjectName(DOCK_OBJECT_NAME)
            _dock.setWidget(ActivityPanel(_dock))
            _dock.setMinimumWidth(300)
            mw.addDockWidget(QtCore.Qt.RightDockWidgetArea, _dock)
    _dock.show()
    _dock.raise_()
    return _dock


def panel() -> ActivityPanel | None:
    if _dock is None or not _is_valid(_dock):
        return None
    w = _dock.widget()
    return w if isinstance(w, ActivityPanel) else None


def _is_valid(obj) -> bool:
    try:
        import shiboken6 as shiboken
    except ImportError:  # pragma: no cover
        try:
            import shiboken2 as shiboken
        except ImportError:
            return True
    return shiboken.isValid(obj)
