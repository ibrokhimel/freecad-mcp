"""Design requirements: small boolean expressions over a part's parameters and derived values.

Stored as JSON in a hidden ``AIRequirements`` string property on the part they constrain. Being a
normal object property means they are saved inside the .FCStd file, follow FreeCAD's own undo/redo
(including Ctrl+Z in the GUI), and disappear / come back together with the part on delete / undo.
(``doc.Meta`` was tried first, but Meta changes are not recorded in undo transactions.) Expressions are evaluated with a whitelisted AST walker — never ``eval`` — because
they come from an AI client and must not be able to run code.
"""
from __future__ import annotations

import ast
import json
import operator

from . import parts
from .protocol import INVALID_PARAMS, NOT_FOUND, REQUIREMENT_VIOLATED, BridgeError


_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
        ast.Eq: operator.eq, ast.NotEq: operator.ne}
_CMP_SYMBOL = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!="}
_FUNCS = {"min": min, "max": max, "abs": abs}
# Tolerance for == / != so that 8.000000001 == 8 holds after floating-point maths.
_TOL = 1e-6


# ---------------------------------------------------------------------------------------------
# Safe expression evaluation
# ---------------------------------------------------------------------------------------------

def parse(expr: str) -> ast.Expression:
    """Parse and whitelist-check ``expr``; raises ValueError with a readable reason."""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("expr must be a non-empty string such as 'hole_edge_clearance >= 5'")
    if len(expr) > 300:  # requirements are one-liners; also bounds parser recursion depth
        raise ValueError("expression is too long (max 300 characters); split it into several requirements")
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except (SyntaxError, RecursionError, MemoryError) as exc:
        raise ValueError(f"cannot parse expression '{expr}': {exc.msg}") from None
    for node in ast.walk(tree):
        _check_node(node)
    return tree


def _check_node(node: ast.AST) -> None:
    allowed = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd,
               ast.BinOp, ast.Compare, ast.Name, ast.Load, ast.Constant, ast.Call, *_BIN, *_CMP)
    if not isinstance(node, allowed):
        raise ValueError(f"'{type(node).__name__}' is not allowed; use numbers, names, + - * / ( ), "
                         f"comparisons, and/or/not and min/max/abs")
    if isinstance(node, ast.Constant) and (isinstance(node.value, bool) or
                                          not isinstance(node.value, (int, float))):
        raise ValueError(f"only numeric constants are allowed, got {node.value!r}")
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS or node.keywords:
            raise ValueError("only min(...), max(...) and abs(...) calls are allowed")


def names(tree: ast.Expression) -> set[str]:
    """Variable names used by the expression (function names excluded)."""
    funcs = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and id(n) not in funcs}


def evaluate(tree: ast.Expression, variables: dict[str, float]):
    return _eval(tree.body, variables)


def _eval(node: ast.AST, v: dict):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return v[node.id]
    if isinstance(node, ast.BinOp):
        return _BIN[type(node.op)](_eval(node.left, v), _eval(node.right, v))
    if isinstance(node, ast.UnaryOp):
        x = _eval(node.operand, v)
        return (not x) if isinstance(node.op, ast.Not) else (-x if isinstance(node.op, ast.USub) else +x)
    if isinstance(node, ast.BoolOp):
        vals = [_eval(x, v) for x in node.values]
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.Compare):
        left = _eval(node.left, v)
        for op, right_node in zip(node.ops, node.comparators):
            right = _eval(right_node, v)
            if not _compare(op, left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Call):
        return _FUNCS[node.func.id](*[_eval(a, v) for a in node.args])
    raise ValueError(f"unsupported expression element {type(node).__name__}")


def _compare(op: ast.cmpop, a, b) -> bool:
    if isinstance(op, ast.Eq):
        return abs(a - b) <= _TOL
    if isinstance(op, ast.NotEq):
        return abs(a - b) > _TOL
    if isinstance(op, (ast.GtE, ast.LtE)):  # tolerate rounding noise at the boundary
        return _CMP[type(op)](a + _TOL, b) if isinstance(op, ast.GtE) else _CMP[type(op)](a - _TOL, b)
    return _CMP[type(op)](a, b)


# ---------------------------------------------------------------------------------------------
# Variables and status
# ---------------------------------------------------------------------------------------------

def variables(obj) -> dict[str, float]:
    """Parameters + derived values of a part — the names an expression may use."""
    out = dict(parts.read_params(obj)) if parts.is_ai_part(obj) else {}
    out.update(parts.derived(obj))
    return out


def _fmt(x) -> str:
    if isinstance(x, bool):
        return str(x)
    return f"{x:.3f}".rstrip("0").rstrip(".") if isinstance(x, float) else str(x)


def _value_summary(tree: ast.Expression, values: dict) -> str:
    """e.g. 'hole_edge_clearance=4.7 (needs >= 5)' — the numbers the AI needs to explain a failure."""
    used = sorted(names(tree))
    vals = ", ".join(f"{n}={_fmt(values[n])}" for n in used) or "no variables"
    body = tree.body
    if isinstance(body, ast.Compare) and len(body.ops) == 1 and isinstance(body.left, ast.Name):
        return f"{vals} (needs {_CMP_SYMBOL[type(body.ops[0])]} {ast.unparse(body.comparators[0])})"
    return f"{vals} (needs {ast.unparse(body)})"


def status(doc, req: dict) -> dict:
    """ReqStatus for one stored requirement."""
    out = {"id": req["id"], "part": req["part"], "expr": req["expr"], "description": req.get("description", "")}
    obj = doc.getObject(req["part"])
    if obj is None:
        return {**out, "ok": False, "value_summary": f"part '{req['part']}' no longer exists"}
    try:
        tree = parse(req["expr"])
        values = variables(obj)
        missing = names(tree) - values.keys()
        if missing:
            return {**out, "ok": False, "value_summary": f"unknown name(s) {', '.join(sorted(missing))} "
                                                          f"for this part"}
        ok = bool(evaluate(tree, values))
        return {**out, "ok": ok, "value_summary": _value_summary(tree, values)}
    except (ValueError, ArithmeticError, TypeError, RecursionError) as exc:
        return {**out, "ok": False, "value_summary": f"cannot evaluate: {exc}"}


# ---------------------------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------------------------

PROP = "AIRequirements"


def _holders(doc):
    return [o for o in doc.Objects if PROP in o.PropertiesList]


def _read(obj) -> list[dict]:
    try:
        data = json.loads(getattr(obj, PROP) or "[]")
        return data if isinstance(data, list) else []
    except ValueError:
        return []


def load(doc) -> list[dict]:
    """All requirements in the document, ordered by id number."""
    reqs = [r for o in _holders(doc) for r in _read(o)]
    return sorted(reqs, key=lambda r: int(r["id"][1:]) if r["id"][1:].isdigit() else 0)


def save(doc, reqs: list[dict]) -> None:
    """Write requirements back onto their parts; only properties that change are touched."""
    by_part: dict[str, list[dict]] = {}
    for r in reqs:
        by_part.setdefault(r["part"], []).append(r)
    names = {o.Name for o in _holders(doc)} | set(by_part)
    for name in names:
        obj = doc.getObject(name)
        if obj is None:
            continue
        value = json.dumps(by_part.get(name, []), ensure_ascii=False) if by_part.get(name) else ""
        if PROP not in obj.PropertiesList:
            if not value:
                continue
            obj.addProperty("App::PropertyString", PROP, "AI", "Design requirements (managed by AI Bridge)")
            obj.setEditorMode(PROP, 2)  # hidden in the Property editor
        if getattr(obj, PROP) != value:
            setattr(obj, PROP, value)


def raw(doc) -> str:
    """All requirements as JSON (the dispatcher restores this if a rollback misses anything)."""
    return json.dumps(load(doc), ensure_ascii=False, sort_keys=True)


def restore_raw(doc, value: str) -> None:
    if raw(doc) != value:
        save(doc, json.loads(value or "[]"))


def list_status(doc, part: str | None = None) -> list[dict]:
    return [status(doc, r) for r in load(doc) if part is None or r["part"] == part]


def violations(doc, part_names) -> list[dict]:
    """Failing ReqStatus for requirements of the given parts (None = all parts)."""
    wanted = None if part_names is None else set(part_names)
    return [s for s in (status(doc, r) for r in load(doc) if wanted is None or r["part"] in wanted)
            if not s["ok"]]


def add(doc, obj, expr: str, description: str = "") -> dict:
    """Validate, check against the current design and store a requirement; returns its ReqStatus."""
    try:
        tree = parse(expr)
    except ValueError as exc:
        raise BridgeError(INVALID_PARAMS, str(exc), hint="Example: 'hole_edge_clearance >= 5 and thickness >= 6'")
    available = variables(obj)
    unknown = names(tree) - available.keys()
    if unknown:
        raise BridgeError(INVALID_PARAMS, f"unknown name(s) in expr: {', '.join(sorted(unknown))}",
                          hint="Available for this part: " + ", ".join(sorted(available)),
                          details={"available": sorted(available)})
    reqs = load(doc)
    next_no = max((int(r["id"][1:]) for r in reqs if r["id"][1:].isdigit()), default=0) + 1
    req = {"id": f"R{next_no}", "part": obj.Name, "expr": expr.strip(), "description": description or ""}
    st = status(doc, req)
    if not st["ok"]:
        raise BridgeError(REQUIREMENT_VIOLATED, f"requirement '{req['expr']}' is already false for {obj.Label}: "
                          f"{st['value_summary']}",
                          hint="Change the design first, or state a requirement the design meets.",
                          details={"violations": [st]})
    reqs.append(req)
    save(doc, reqs)
    return st


def remove(doc, req_id: str) -> dict:
    reqs = load(doc)
    keep = [r for r in reqs if r["id"] != req_id]
    if len(keep) == len(reqs):
        raise BridgeError(NOT_FOUND, f"no requirement with id '{req_id}'",
                          hint="Known ids: " + (", ".join(r["id"] for r in reqs) or "none"))
    save(doc, keep)
    return next(r for r in reqs if r["id"] == req_id)


def remove_for_part(doc, part_name: str) -> list[dict]:
    """Drop the requirements of a deleted part so they don't block every later change."""
    reqs = load(doc)
    gone = [r for r in reqs if r["part"] == part_name]
    if gone:
        save(doc, [r for r in reqs if r["part"] != part_name])
    return gone
