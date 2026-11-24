"""TCP transport between the MCP server and FreeCAD (see docs/rpc-contract.md).

Threading model (the important design decision in this file):

* A ``socketserver.ThreadingTCPServer`` accepts connections on 127.0.0.1 in a daemon
  thread; every connection gets its own handler thread. Handler threads only parse the
  JSON line and check the token. They never touch FreeCAD.
* FreeCAD's document/GUI APIs are not thread-safe, so the actual work is handed to the
  Qt main thread: the handler puts a ``_Job`` on a ``queue.Queue`` and waits on the job's
  ``threading.Event``. A ``QTimer`` (every 30 ms) on the main thread drains the queue and
  calls ``dispatcher.dispatch`` there. This is mode ``"gui"``.
* Mode ``"direct"`` (``HeadlessServer``) skips the queue and dispatches in the handler
  thread under one global lock. Calls are serialised, but they do not run on the main
  thread. That is fine for unit tests and for a ``freecadcmd`` process whose main thread
  is idle, but it must not be used inside the GUI, where the main thread is busy with Qt.
* Mode ``"manual"`` queues like ``"gui"`` but the caller pumps the queue itself
  (``serve_forever`` does this on the main thread of a ``freecadcmd`` run). This keeps
  the thread-safety of ``"gui"`` without needing Qt.

Nothing in this module imports FreeCAD or Qt at import time, so it loads in plain Python.
"""
from __future__ import annotations

import errno
import hmac
import json
import os
import queue
import secrets
import socket
import socketserver
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from . import protocol
from .protocol import BridgeError

GUI_TIMEOUT_S = 120.0
PUMP_INTERVAL_MS = 30
MAX_JOBS_PER_TICK = 10  # keep the GUI responsive when many requests are queued

DispatchFn = Callable[[str, dict], dict]


class ServerStartError(RuntimeError):
    """Raised by start() with a message that can be shown to the user as-is."""


# ---------------------------------------------------------------------------
# dispatch resolution
# ---------------------------------------------------------------------------

def _default_dispatch(method: str, params: dict) -> dict:
    """Import the dispatcher lazily so the transport works even if the ops layer is broken."""
    try:
        from . import dispatcher  # noqa: WPS433 (intentional lazy import)
    except Exception as exc:  # ImportError, or an exception raised while importing ops
        raise BridgeError(
            protocol.INTERNAL,
            "The AI Bridge ops layer is not loaded, so FreeCAD cannot run this request.",
            hint="Check the FreeCAD Report view for an import error in aibridge.dispatcher / aibridge.ops.",
            details={"exception": repr(exc)},
        ) from exc
    return dispatcher.dispatch(method, params)


def ops_layer_available() -> bool:
    """True if aibridge.dispatcher can be imported (shown in the panel)."""
    try:
        from . import dispatcher  # noqa: F401
        return True
    except Exception:
        return False


def _error(code: str, message: str, hint: str = "", details: dict | None = None) -> dict:
    """A response dict without id (the caller adds it)."""
    resp = protocol.error_response(None, BridgeError(code, message, hint, details))
    resp.pop("id", None)
    return resp


# ---------------------------------------------------------------------------
# jobs handed from handler threads to the main thread
# ---------------------------------------------------------------------------

class _Job:
    """One request waiting for the main thread. ``claim``/``abandon`` decide who owns it."""

    def __init__(self, method: str, params: dict) -> None:
        self.method = method
        self.params = params
        self.response: dict | None = None
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._state = "pending"  # pending | running | finished | abandoned

    def claim(self) -> bool:
        with self._lock:
            if self._state != "pending":
                return False
            self._state = "running"
            return True

    def abandon(self) -> bool:
        """Called by the waiting thread on timeout. False if the job already started."""
        with self._lock:
            if self._state == "pending":
                self._state = "abandoned"
                return True
            return False

    def finish(self, response: dict) -> None:
        with self._lock:
            self._state = "finished"
        self.response = response
        self.done.set()


# ---------------------------------------------------------------------------
# socket layer
# ---------------------------------------------------------------------------

class _TCPServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    # SO_REUSEADDR on Windows lets a second process bind the same port; never use it.
    allow_reuse_address = False

    def __init__(self, addr, handler, bridge: "BridgeServer") -> None:
        self.bridge = bridge
        super().__init__(addr, handler)

    def server_bind(self) -> None:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Stops another local process from hijacking the port while we listen.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _Handler(socketserver.StreamRequestHandler):
    """One client connection: read a JSON line, answer with a JSON line, repeat."""

    def handle(self) -> None:
        bridge: BridgeServer = self.server.bridge  # type: ignore[attr-defined]
        bridge._client_opened(self.connection)
        try:
            while not bridge._stopping.is_set():
                line = self.rfile.readline(protocol.MAX_LINE_BYTES + 1)
                if not line:
                    break
                if len(line) > protocol.MAX_LINE_BYTES and not line.endswith(b"\n"):
                    resp = _error(
                        protocol.INVALID_PARAMS,
                        f"Request is larger than {protocol.MAX_LINE_BYTES // (1024 * 1024)} MB.",
                        hint="Send smaller requests; the connection is closed because the stream cannot be resynchronised.",
                    )
                    resp = {"id": None, **resp}
                    self._send(resp)
                    break
                if not line.strip():
                    continue
                self._send(bridge.handle_line(line))
        except (ConnectionError, OSError):
            pass  # client went away or the server is stopping
        finally:
            bridge._client_closed(self.connection)

    def _send(self, resp: dict) -> None:
        try:
            data = protocol.encode(resp)
        except (TypeError, ValueError) as exc:  # result not JSON-serialisable
            data = protocol.encode({"id": resp.get("id"), **_error(
                protocol.INTERNAL, "FreeCAD produced a result that cannot be encoded as JSON.",
                details={"exception": repr(exc)})})
        self.wfile.write(data)
        self.wfile.flush()


# ---------------------------------------------------------------------------
# the bridge server
# ---------------------------------------------------------------------------

class BridgeServer:
    """Listens on host:port and routes requests to ``dispatch_fn`` according to ``mode``."""

    def __init__(self, host: str = protocol.DEFAULT_HOST, port: int | None = None, *,
                 mode: str = "gui", dispatch_fn: DispatchFn | None = None,
                 gui_timeout_s: float = GUI_TIMEOUT_S, write_discovery: bool = True) -> None:
        if mode not in ("gui", "direct", "manual"):
            raise ValueError(f"unknown mode {mode!r}")
        self.host = host
        self.port = protocol.port_from_env() if port is None else int(port)
        self.mode = mode
        self.token = secrets.token_hex(16)
        self.gui_timeout_s = gui_timeout_s
        self.write_discovery = write_discovery
        self._dispatch = dispatch_fn or _default_dispatch
        self._queue: "queue.Queue[_Job]" = queue.Queue()
        self._direct_lock = threading.Lock()
        self._stopping = threading.Event()
        self._clients: set[socket.socket] = set()
        self._clients_lock = threading.Lock()
        self._tcp: _TCPServer | None = None
        self._thread: threading.Thread | None = None
        self._timer = None  # QtCore.QTimer in gui mode
        self._draining = False
        self.discovery_file: Path | None = None
        self.started_at: float | None = None
        self.last_request_time: float | None = None
        self.request_count = 0
        self.unauthorized_count = 0

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> tuple[str, int]:
        try:
            self._tcp = _TCPServer((self.host, self.port), _Handler, self)
        except OSError as exc:
            raise ServerStartError(_bind_error_message(self.host, self.port, exc)) from exc
        self.port = self._tcp.server_address[1]  # resolves port=0 to the real port
        self._stopping.clear()
        self._thread = threading.Thread(target=self._tcp.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="AIBridge-server", daemon=True)
        self._thread.start()
        if self.mode == "gui":
            self._start_pump()
        if self.write_discovery:
            self._write_discovery()
        self.started_at = time.time()
        return self.host, self.port

    def stop(self) -> None:
        self._stopping.set()
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None
        if self._tcp is not None:
            self._tcp.shutdown()  # stops serve_forever; must not run on the server thread
            with self._clients_lock:
                clients = list(self._clients)
            for sock in clients:  # unblock handler threads stuck in readline()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            self._tcp.server_close()
            self._tcp = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        self._fail_pending("The AI Bridge server was stopped before this request ran.")
        self._remove_discovery()
        self.started_at = None

    @property
    def running(self) -> bool:
        return self._tcp is not None and not self._stopping.is_set()

    @property
    def client_count(self) -> int:
        with self._clients_lock:
            return len(self._clients)

    # -- request handling (handler threads) -------------------------------------
    def handle_line(self, line: bytes) -> dict:
        """Parse one request line and return the full response dict (with id)."""
        try:
            req = protocol.decode(line)
        except (ValueError, UnicodeDecodeError) as exc:
            return {"id": None, **_error(protocol.INVALID_PARAMS, "Malformed request: expected one JSON object per line.",
                                         details={"exception": str(exc)})}
        req_id = req.get("id")
        token = req.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(token.encode(), self.token.encode()):
            self.unauthorized_count += 1
            return {"id": req_id, **_error(
                protocol.UNAUTHORIZED, "Missing or wrong token.",
                hint=f"Read the token from {protocol.discovery_path()}; FreeCAD writes a new one every time the bridge starts.")}
        method = req.get("method")
        params = req.get("params", {})
        if params is None:
            params = {}
        if not isinstance(method, str) or not method:
            return {"id": req_id, **_error(protocol.INVALID_PARAMS, "Request has no 'method' string.")}
        if not isinstance(params, dict):
            return {"id": req_id, **_error(protocol.INVALID_PARAMS, "'params' must be a JSON object.")}
        self.last_request_time = time.time()
        self.request_count += 1
        resp = self._submit(method, params)
        resp = {k: v for k, v in resp.items() if k != "id"}
        return {"id": req_id, **resp}

    def _submit(self, method: str, params: dict) -> dict:
        if self.mode == "direct":
            with self._direct_lock:
                return self._execute(method, params)
        job = _Job(method, params)
        self._queue.put(job)
        if job.done.wait(self.gui_timeout_s):
            return job.response or _error(protocol.INTERNAL, "No response was produced.")
        if job.abandon():
            return _error(protocol.INTERNAL, f"FreeCAD is busy: the request waited {int(self.gui_timeout_s)} s and did not start.",
                          hint="Close any open dialog or wait for the current operation in FreeCAD, then retry.")
        return _error(protocol.INTERNAL, f"FreeCAD is busy: '{method}' is still running after {int(self.gui_timeout_s)} s.",
                      hint="Its outcome will appear in the AI Activity panel; check get_design_state before retrying.")

    # -- main-thread side ---------------------------------------------------------
    def process_pending(self, block_timeout: float = 0.0, max_jobs: int = MAX_JOBS_PER_TICK) -> int:
        """Run queued jobs. Call this on the FreeCAD main thread only. Returns jobs run."""
        if self._draining:  # dispatch may spin the Qt event loop; never re-enter
            return 0
        self._draining = True
        ran = 0
        try:
            while ran < max_jobs:
                try:
                    job = self._queue.get(timeout=block_timeout) if (ran == 0 and block_timeout > 0) \
                        else self._queue.get_nowait()
                except queue.Empty:
                    break
                if not job.claim():
                    continue  # waiting thread already gave up
                job.finish(self._execute(job.method, job.params))
                ran += 1
        finally:
            self._draining = False
        return ran

    def _execute(self, method: str, params: dict) -> dict:
        try:
            resp = self._dispatch(method, params)
        except BridgeError as exc:
            return _error(exc.code, exc.message, exc.hint, exc.details)
        except Exception as exc:  # dispatcher should not raise, but never kill the transport
            return _error(protocol.INTERNAL, f"Unexpected error in '{method}': {exc}",
                          details={"traceback": traceback.format_exc()[-2000:]})
        if not isinstance(resp, dict) or "ok" not in resp:
            return _error(protocol.INTERNAL, f"Dispatcher returned an invalid response for '{method}'.",
                          details={"response": repr(resp)[:500]})
        return resp

    def _start_pump(self) -> None:
        from PySide import QtCore  # FreeCAD's PySide shim; only needed in gui mode

        timer = QtCore.QTimer()
        timer.setInterval(PUMP_INTERVAL_MS)
        timer.timeout.connect(lambda: self.process_pending())
        timer.start()
        self._timer = timer

    def _fail_pending(self, message: str) -> None:
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                return
            if job.claim():
                job.finish(_error(protocol.INTERNAL, message))

    # -- bookkeeping -----------------------------------------------------------------
    def _client_opened(self, sock: socket.socket) -> None:
        with self._clients_lock:
            self._clients.add(sock)

    def _client_closed(self, sock: socket.socket) -> None:
        with self._clients_lock:
            self._clients.discard(sock)

    def _write_discovery(self) -> None:
        path = protocol.discovery_path()
        info = {"host": self.host, "port": self.port, "token": self.token, "pid": os.getpid(),
                "freecad": _freecad_version()}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(info, indent=2), encoding="utf-8")
            os.replace(tmp, path)  # atomic: a client never reads a half-written file
            self.discovery_file = path
        except OSError as exc:
            self.stop()
            raise ServerStartError(f"Could not write the discovery file {path}: {exc}") from exc

    def _remove_discovery(self) -> None:
        path = self.discovery_file
        self.discovery_file = None
        if path is None:
            return
        try:  # only delete it if it is still ours (another FreeCAD may have replaced it)
            if json.loads(path.read_text(encoding="utf-8")).get("token") == self.token:
                path.unlink()
        except (OSError, ValueError):
            pass


class HeadlessServer(BridgeServer):
    """Direct-dispatch server for tests and freecadcmd (no Qt). See module docstring."""

    def __init__(self, host: str = protocol.DEFAULT_HOST, port: int | None = None, **kwargs: Any) -> None:
        kwargs.setdefault("mode", "direct")
        super().__init__(host, port, **kwargs)


def _bind_error_message(host: str, port: int, exc: OSError) -> str:
    code = getattr(exc, "winerror", None) or exc.errno
    if code in (errno.EADDRINUSE, 10048):
        return (f"Port {port} is already in use. Another FreeCAD with AI Bridge (or another program) is "
                f"listening on {host}:{port}. Close it, or set the AIBRIDGE_PORT environment variable to a free "
                f"port for both FreeCAD and the MCP server.")
    if code in (errno.EACCES, 10013):
        return (f"Windows refused access to port {port} (it may be reserved by Hyper-V/WSL). "
                f"Set AIBRIDGE_PORT to another port, e.g. 9891, for both FreeCAD and the MCP server.")
    return f"Could not listen on {host}:{port}: {exc}"


def _freecad_version() -> str:
    try:
        import FreeCAD

        return ".".join(FreeCAD.Version()[:3])
    except Exception:
        return "unknown"


# ---------------------------------------------------------------------------
# module-level API used by InitGui and the panel
# ---------------------------------------------------------------------------

_server: BridgeServer | None = None
last_error: str = ""


def _gui_available() -> bool:
    try:
        import FreeCAD

        if not getattr(FreeCAD, "GuiUp", False):
            return False
        from PySide import QtCore

        return QtCore.QCoreApplication.instance() is not None
    except Exception:
        return False


def start(port: int | None = None, *, mode: str = "auto", dispatch_fn: DispatchFn | None = None,
          host: str = protocol.DEFAULT_HOST) -> tuple[str, int]:
    """Start the singleton server (idempotent). Raises ServerStartError with a user-facing message."""
    global _server, last_error
    if _server is not None and _server.running:
        return _server.host, _server.port
    if mode == "auto":
        mode = "gui" if _gui_available() else "direct"
    srv = BridgeServer(host, port, mode=mode, dispatch_fn=dispatch_fn)
    try:
        addr = srv.start()
    except ServerStartError as exc:
        last_error = str(exc)
        raise
    _server = srv
    last_error = ""
    return addr


def stop() -> None:
    global _server
    if _server is not None:
        _server.stop()
        _server = None


def is_running() -> bool:
    return _server is not None and _server.running


def client_count() -> int:
    return _server.client_count if _server is not None else 0


def last_request_time() -> float | None:
    return _server.last_request_time if _server is not None else None


def status() -> dict:
    """Snapshot for the panel header."""
    srv = _server
    if srv is None or not srv.running:
        return {"running": False, "error": last_error}
    return {"running": True, "host": srv.host, "port": srv.port, "mode": srv.mode,
            "clients": srv.client_count, "last_request_time": srv.last_request_time,
            "requests": srv.request_count, "unauthorized": srv.unauthorized_count,
            "discovery_file": str(srv.discovery_file) if srv.discovery_file else "", "error": ""}


def serve_forever(port: int | None = None) -> None:
    """Run the bridge in a freecadcmd process, executing requests on this (main) thread."""
    global _server
    srv = BridgeServer(port=port, mode="manual")
    host, real_port = srv.start()
    _server = srv
    print(f"AI Bridge listening on {host}:{real_port} (Ctrl+C to stop)")
    try:
        while srv.running:
            srv.process_pending(block_timeout=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        stop()
