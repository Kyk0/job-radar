"""The test script the agent may run: `./check` in its sandbox. It knows only the train pages."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    from jobradar.parser_agent.evaluate import SavedPage, evaluate
    from jobradar.parser_agent.static_check import problems

    box = Path(sys.argv[1]).resolve()
    parser = box / "parser.py"
    if not parser.exists():
        print("parser.py does not exist yet")
        return 1
    bad = problems(parser.read_text())
    if bad:
        print("STATIC CHECK FAILED\n" + "\n".join(bad))
        return 1
    job = json.loads((box / "train.json").read_text())
    pages = [SavedPage(**{**p, "path": str(box / p["path"])}) for p in job["pages"]]
    r = evaluate(parser, pages, {p.url for p in pages}, set(job["menu"]), [])
    print("PASSED" if r.ok else "FAILED")
    print("\n".join(r.messages[:15]))
    print(json.dumps({k: v for k, v in r.numbers.items() if not k.startswith("sitemap")}))
    return 0 if r.ok else 1


if __name__ == "__main__":
    sys.exit(main())
