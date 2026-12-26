"""Runs one parser over saved pages in its own process: `python -I runner.py <parser.py> < job.json`.

Input: {"pages": [{"path", "url", "type", "token", "captured_at", "meta"}]}. Output: one JSON list on
stdout with the result or the error of each page. The process has CPU and memory limits, and an audit
hook stops file writes, sockets and new processes even if the static check missed something.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import resource
import sys
import sysconfig
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

CPU_SECONDS = 40
MEMORY = 2 * 1024**3
_BLOCKED = ("socket.", "subprocess.", "os.", "shutil.", "ctypes.", "pty.", "ftplib.", "urllib.Request",
            "http.client.", "tempfile.", "webbrowser.", "sqlite3.")
_HARMLESS = {"os.listdir", "os.scandir"}  # used by the import system
_READABLE = tuple({sys.prefix, sys.base_prefix, sysconfig.get_paths()["stdlib"], "/usr/share/zoneinfo",
                   str(Path(__file__).resolve().parents[1]), "/etc/localtime"})


def _fence(event: str, args: tuple[Any, ...]) -> None:
    if event == "open":
        path, mode = str(args[0]), str(args[1] or "r")
        if not path.startswith(_READABLE) or any(c in mode for c in "wax+"):
            raise PermissionError(f"file access is not allowed: {path}")
    elif event.startswith(_BLOCKED) and event not in _HARMLESS:
        raise PermissionError(f"{event} is not allowed")


def main() -> None:
    from jobradar.parsers.base import ParseContext

    job = json.load(sys.stdin)
    pages = [(p, Path(p["path"]).read_bytes()) for p in job["pages"]]
    spec = importlib.util.spec_from_file_location("site_parser", sys.argv[1])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    source = Path(sys.argv[1]).read_text()
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    sys.dont_write_bytecode = True
    sys.addaudithook(_fence)
    out: list[dict[str, Any]] = []
    with contextlib.redirect_stdout(sys.stderr):
        # Compile from the text we read: the loader would touch the cache next to the file.
        exec(compile(source, "parser.py", "exec"), module.__dict__)  # noqa: S102
        for p, body in pages:
            ctx = ParseContext(p["url"], p["type"], p["token"], datetime.fromisoformat(p["captured_at"]),
                               dict(p.get("meta") or {}))
            try:
                r = module.parse(body, ctx)
                out.append({"jobs": [asdict(j) for j in r.jobs], "complete": bool(r.complete),
                            "next_urls": [list(u) for u in r.next_urls],
                            "expected_count": r.expected_count})
            except Exception as e:  # noqa: BLE001 - reported to the agent
                tb, line = e.__traceback__, 0
                while tb:
                    line = tb.tb_lineno if tb.tb_frame.f_code.co_filename == "parser.py" else line
                    tb = tb.tb_next
                out.append({"error": f"{type(e).__name__}: {e} (parser.py line {line})"[:500]})
    sys.stdout.write(json.dumps(out, default=str))


if __name__ == "__main__":
    main()
