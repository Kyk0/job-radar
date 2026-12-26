"""Static check of code written by the parser agent. Site parsers may only transform text.

This is the first of two fences. The second is runner.py: limits and an audit hook at run time.
"""

from __future__ import annotations

import ast

ALLOWED_IMPORTS = {
    "__future__", "re", "json", "html", "datetime", "urllib.parse", "selectolax", "selectolax.lexbor",
    "selectolax.parser", "dateutil", "dateutil.parser", "jobradar.parsers.base",
}
FORBIDDEN_NAMES = {
    "eval", "exec", "compile", "open", "__import__", "globals", "locals", "vars", "getattr", "setattr",
    "delattr", "input", "breakpoint", "memoryview", "help", "exit", "quit",
}
# Modules that can be reached as attributes of allowed ones (json.codecs.open and the like).
FORBIDDEN_ATTRIBUTES = {
    "sys", "os", "builtins", "codecs", "modules", "subprocess", "socket", "importlib", "io", "enum",
    "functools", "open", "system", "popen", "loader", "tz", "zoneinfo", "ctypes",
}
MAX_LINES = 400


def problems(code: str) -> list[str]:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError) as e:
        return [f"syntax error: {e}"]
    out = []
    if code.count("\n") > MAX_LINES:
        out.append(f"more than {MAX_LINES} lines")
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            out += [f"line {line}: import of {a.name} is not allowed" for a in node.names
                    if a.name not in ALLOWED_IMPORTS]
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_IMPORTS:
                # `from urllib import parse` is the same module as urllib.parse.
                names = {f"{node.module}.{a.name}" for a in node.names}
                if node.level or not names <= ALLOWED_IMPORTS:
                    out.append(f"line {line}: import from {node.module} is not allowed")
            out += [f"line {line}: {a.name} is not allowed" for a in node.names
                    if a.name in FORBIDDEN_ATTRIBUTES or a.name == "*"]
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            out.append(f"line {line}: {node.id} is not allowed")
        elif isinstance(node, ast.Name) and node.id.startswith("__") and node.id != "__future__":
            out.append(f"line {line}: {node.id} is not allowed")
        elif isinstance(node, ast.Attribute) and (
                node.attr.startswith("__") or node.attr in FORBIDDEN_ATTRIBUTES):
            out.append(f"line {line}: attribute {node.attr} is not allowed")
    top = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assigned = {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets
                if isinstance(t, ast.Name)}
    assigned |= {n.target.id for n in tree.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}
    if "parse" not in top:
        out.append("function parse(body, ctx) is missing")
    if "VERSION" not in assigned:
        out.append("VERSION is missing")
    return out
