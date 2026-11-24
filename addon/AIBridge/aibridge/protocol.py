"""Wire protocol shared by the FreeCAD addon and (by copy of the contract) the MCP server.

See docs/rpc-contract.md. No FreeCAD imports here, so this module is importable anywhere.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9890
MAX_LINE_BYTES = 16 * 1024 * 1024  # screenshots are base64 PNGs; keep generous

# Error codes (keep in sync with docs/rpc-contract.md)
UNAUTHORIZED = "UNAUTHORIZED"
UNKNOWN_METHOD = "UNKNOWN_METHOD"
INVALID_PARAMS = "INVALID_PARAMS"
NOT_FOUND = "NOT_FOUND"
NO_DOCUMENT = "NO_DOCUMENT"
GEOMETRY_FAILED = "GEOMETRY_FAILED"
REQUIREMENT_VIOLATED = "REQUIREMENT_VIOLATED"
GUI_REQUIRED = "GUI_REQUIRED"
AI_PAUSED = "AI_PAUSED"
CODE_EXECUTION_DISABLED = "CODE_EXECUTION_DISABLED"
IO_ERROR = "IO_ERROR"
INTERNAL = "INTERNAL"


class BridgeError(Exception):
    """An error that is reported to the AI as a structured, human-readable failure."""

    def __init__(self, code: str, message: str, hint: str = "", details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "hint": self.hint, "details": self.details}


def port_from_env() -> int:
    try:
        return int(os.environ.get("AIBRIDGE_PORT", DEFAULT_PORT))
    except ValueError:
        return DEFAULT_PORT


def discovery_path() -> Path:
    """Where the addon writes {host, port, token, pid, freecad}."""
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "FreeCAD" / "aibridge.json"
    return Path.home() / ".freecad" / "aibridge.json"


def encode(obj: dict) -> bytes:
    return (json.dumps(obj, separators=(",", ":"), default=_json_default) + "\n").encode("utf-8")


def decode(line: bytes) -> dict:
    obj = json.loads(line.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("message must be a JSON object")
    return obj


def ok_response(req_id: Any, result: Any, action_id: int | None = None) -> dict:
    resp = {"id": req_id, "ok": True, "result": result}
    if action_id is not None:
        resp["action_id"] = action_id
    return resp


def error_response(req_id: Any, err: BridgeError, action_id: int | None = None) -> dict:
    resp = {"id": req_id, "ok": False, "error": err.to_dict()}
    if action_id is not None:
        resp["action_id"] = action_id
    return resp


def _json_default(o: Any) -> Any:
    # FreeCAD Vector / Quantity and similar objects
    for attr in ("x", "y", "z"):
        if not hasattr(o, attr):
            break
    else:
        return [float(o.x), float(o.y), float(o.z)]
    if hasattr(o, "Value"):
        return float(o.Value)
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)
