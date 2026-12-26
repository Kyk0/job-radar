"""Print the Common Crawl crawls that started in a month: python -m jobradar.archive.months 2026-11"""

from __future__ import annotations

import re
import sys
from datetime import date

from ..config import VAR


def crawl_month(crawl: str) -> str:
    """CC-MAIN-2026-47 is named after its ISO week; use the month of that week's Monday."""
    m = re.fullmatch(r"CC-MAIN-(\d{4})-(\d{2})", crawl)
    if not m:
        raise ValueError(crawl)
    return date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1).strftime("%Y-%m")


def crawls_of(month: str) -> list[str]:
    names = sorted(p.name.split(".")[0] for p in (VAR / "discovery" / "parts").glob("CC-MAIN-*"))
    return [n for n in names if crawl_month(n) == month]


if __name__ == "__main__":
    print(" ".join(crawls_of(sys.argv[1])))
