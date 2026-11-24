"""Client for the FreeCAD AI Bridge addon (see docs/rpc-contract.md).

Transport: JSON object per line over TCP to 127.0.0.1. Every request carries the token the addon
wrote into its discovery file, so other local processes cannot drive FreeCAD.

WHY a hand-written client instead of importing ``aibridge.protocol``: the MCP server runs in its own
uv environment (not FreeCAD's embedded Python) and must stay installable on its own, so the few
protocol constants are duplicated here and kept in sync with the contract document.
"""
from __future__ import annotations

import itertools
import json
import os
import socket
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9890
MAX_LINE_BYTES = 16 * 1024 * 1024  # base64 screenshots can be a few MB

CONNECT_TIMEOUT = 3.0
# Longer than the addon's 120 s wait for the FreeCAD main thread, so the client never gives up on a
# request that FreeCAD will still execute.
DEFAULT_TIMEOUT = 130.0
# Methods that may legitimately take long inside FreeCAD (file I/O, rendering, user code).
LONG_TIMEOUT = 180.0
LONG_METHODS = frozenset({"export", "save_document", "get_view", "execute_code"})
# Safe to resend after a dropped connection; anything else might already have changed the model.
READ_ONLY_METHODS = frozenset({"ping", "get_design_state", "get_object_info", "get_selection",
                               "list_requirements", "check_requirements", "get_view", "get_activity_log"})

INSTALL_HINT = (
    "Start FreeCAD with the AI Bridge addon enabled (install it once with "
    "`powershell -ExecutionPolicy Bypass -File scripts/install_addon.ps1`, then restart FreeCAD; "
    "the 'AI Activity' panel shows the bridge status)."
)
BUSY_HINT = (
    "FreeCAD may be busy (a modal dialog is open or a long recompute is running). Check the FreeCAD "
    "window, then try again; the request may still complete, so call get_design_state before retrying "
    "a modification."
)


def discovery_path() -> Path:
    """Same rule as ``aibridge.protocol.discovery_path()`` in the addon."""
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "FreeCAD" / "aibridge.json"
    return Path.home() / ".freecad" / "aibridge.json"


@dataclass(frozen=True)
class Discovery:
    """Where and how to reach the addon. ``source`` says where the values came from (for --check)."""

    host: str
    port: int
    token: str | None
    freecad: str | None = None
    pid: int | None = None
    source: str = "defaults"


def load_discovery(path: Path | None = None) -> Discovery:
    """Read the discovery file, then apply env overrides (AIBRIDGE_HOST/PORT/TOKEN).

    Called again on every reconnect, because the addon writes a fresh token each time FreeCAD starts.
    """
    path = path or discovery_path()
    data: dict[str, Any] = {}
    source = "defaults"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
            source = str(path)
    except (OSError, ValueError):
        pass  # missing/half-written file: fall back to defaults + env, connect() reports the problem

    host = os.environ.get("AIBRIDGE_HOST") or data.get("host") or DEFAULT_HOST
    port: Any = os.environ.get("AIBRIDGE_PORT") or data.get("port") or DEFAULT_PORT
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    token = os.environ.get("AIBRIDGE_TOKEN") or data.get("token")
    if any(os.environ.get(k) for k in ("AIBRIDGE_HOST", "AIBRIDGE_PORT", "AIBRIDGE_TOKEN")):
        source = f"{source} + env"
    return Discovery(
        host=str(host),
        port=port,
        token=str(token) if token else None,
        freecad=data.get("freecad"),
        pid=data.get("pid"),
        source=source,
    )


class BridgeUnavailable(Exception):
    """FreeCAD (with the addon) cannot be reached. ``message``/``hint`` are meant for the end user."""

    def __init__(self, message: str, hint: str = INSTALL_HINT):
        super().__init__(f"{message} {hint}".strip())
        self.message = message
        self.hint = hint


class BridgeCallError(Exception):
    """The addon answered ``{ok: false}``. Carries the structured error from the contract."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str = "",
        details: dict | None = None,
        action_id: int | None = None,
        method: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}
        self.action_id = action_id
        self.method = method


@dataclass
class BridgeResponse:
    result: Any
    action_id: int | None = None


class BridgeClient:
    """Keeps one TCP connection to the addon; one request at a time (the contract requires it).

    Thread-safe: MCP tool functions run in worker threads, so calls are serialised by a lock.
    """

    def __init__(self, discovery_file: Path | None = None, timeout: float | None = None):
        self._discovery_file = discovery_file
        self._timeout_override = timeout
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._buf = b""
        self._ids = itertools.count(1)
        self.discovery: Discovery = load_discovery(discovery_file)

    @property
    def discovery_file(self) -> Path:
        return self._discovery_file or discovery_path()

    # -- connection management -------------------------------------------------------------
    def _connect(self) -> None:
        self.discovery = load_discovery(self._discovery_file)  # token may have changed
        d = self.discovery
        try:
            self._sock = socket.create_connection((d.host, d.port), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            self._sock = None
            raise BridgeUnavailable(
                f"FreeCAD is not reachable at {d.host}:{d.port} ({exc.strerror or exc})."
            ) from exc
        self._buf = b""

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._buf = b""

    def _timeout_for(self, method: str, timeout: float | None) -> float:
        if timeout is not None:
            return timeout
        if self._timeout_override is not None:
            return self._timeout_override
        return LONG_TIMEOUT if method in LONG_METHODS else DEFAULT_TIMEOUT

    def _read_line(self) -> bytes:
        assert self._sock is not None
        while b"\n" not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionResetError("connection closed by FreeCAD")
            self._buf += chunk
            if len(self._buf) > MAX_LINE_BYTES:
                raise ConnectionError("response too large")
        line, _, self._buf = self._buf.partition(b"\n")
        return line

    def _exchange(self, method: str, params: dict, timeout: float) -> dict:
        if self._sock is None:
            self._connect()
        assert self._sock is not None
        req_id = next(self._ids)
        req = {"id": req_id, "token": self.discovery.token, "method": method, "params": params}
        self._sock.settimeout(timeout)
        self._sock.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))
        while True:
            resp = json.loads(self._read_line().decode("utf-8"))
            # Skip a stale answer to an earlier, timed-out request on the same connection.
            if isinstance(resp, dict) and resp.get("id") in (req_id, None):
                return resp

    # -- public API ------------------------------------------------------------------------
    def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> BridgeResponse:
        """Send one request; return the result or raise BridgeCallError / BridgeUnavailable.

        Reconnects (re-reading the discovery file) once if the connection dropped, e.g. because
        FreeCAD was restarted, and once on UNAUTHORIZED when the token on disk has changed.
        Timeouts are NOT retried: FreeCAD may still be executing the first request.
        """
        params = {k: v for k, v in (params or {}).items() if v is not None}
        t = self._timeout_for(method, timeout)
        with self._lock:
            resp = self._call_with_reconnect(method, params, t)
            if _is_unauthorized(resp):
                old_token = self.discovery.token
                if load_discovery(self._discovery_file).token != old_token:
                    self.close()
                    resp = self._call_with_reconnect(method, params, t)
        return _unwrap(resp, method)

    def _call_with_reconnect(self, method: str, params: dict, timeout: float) -> dict:
        if method not in READ_ONLY_METHODS and self._sock is not None:
            # A mutating request must never be sent twice. Prove a reused connection is alive with a
            # cheap ping first (FreeCAD may have restarted); if it is dead, reconnect before sending.
            try:
                self._exchange("ping", {}, CONNECT_TIMEOUT)
            except (OSError, ValueError):
                self.close()
        try:
            return self._exchange(method, params, timeout)
        except TimeoutError as exc:  # socket.timeout is TimeoutError on 3.10+
            self.close()
            raise BridgeUnavailable(
                f"FreeCAD did not answer '{method}' within {timeout:.0f} s.",
                hint=BUSY_HINT,
            ) from exc
        except BridgeUnavailable:
            raise
        except (OSError, ValueError) as exc:
            self.close()
            if method not in READ_ONLY_METHODS:
                raise BridgeUnavailable(
                    f"The connection to FreeCAD dropped while '{method}' was running ({exc}).",
                    hint="It may or may not have been applied. Call get_design_state before retrying.",
                ) from exc
            # Read-only: reconnect once and retry.
        try:
            return self._exchange(method, params, timeout)
        except BridgeUnavailable:
            raise
        except TimeoutError as exc:
            self.close()
            raise BridgeUnavailable(f"FreeCAD did not answer '{method}' within {timeout:.0f} s.", hint=BUSY_HINT) from exc
        except (OSError, ValueError) as exc:
            self.close()
            d = self.discovery
            raise BridgeUnavailable(
                f"Lost the connection to FreeCAD at {d.host}:{d.port} ({exc})."
            ) from exc


def _is_unauthorized(resp: dict) -> bool:
    return not resp.get("ok") and (resp.get("error") or {}).get("code") == "UNAUTHORIZED"


def _unwrap(resp: dict, method: str) -> BridgeResponse:
    if resp.get("ok"):
        return BridgeResponse(result=resp.get("result"), action_id=resp.get("action_id"))
    err = resp.get("error") or {}
    code = err.get("code", "INTERNAL")
    hint = err.get("hint", "")
    if code == "UNAUTHORIZED" and not hint:
        hint = (
            "The bridge token did not match. Restart this MCP server (or FreeCAD) so the current token "
            f"is read from {discovery_path()}."
        )
    raise BridgeCallError(
        code=code,
        message=err.get("message") or f"'{method}' failed",
        hint=hint,
        details=err.get("details") or {},
        action_id=resp.get("action_id"),
        method=method,
    )
