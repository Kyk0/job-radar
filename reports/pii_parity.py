"""Does cleaning a raw response change what the parsers read from it?

    python reports/pii_parity.py --n 2400 --seed 1

Takes random captures of every parser, parses the stored body and its cleaned copy and compares every
field of the resulting rows. Titles, ids, addresses, places, dates, salaries and departments must be
equal. Descriptions are compared after scrubbing. Run it on bodies that were saved before cleaning
existed: on cleaned bodies it only shows that cleaning twice changes nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from jobradar import db, pii, pii_body, rawstore
from jobradar.parsers.base import ParseContext
from jobradar.parsers.registry import get_parser
from jobradar.pipeline.normalize import to_row

SOFT = {"description", "desc_hash", "simhash", "skills"}
MARKS = re.compile(r"(?:\[(?:email|phone|name|link) removed\]|[\s,;:/|()&.-])+")


def rows(body: bytes, cap: dict[str, Any]) -> tuple[Any, ...]:
    fn, _ = get_parser(cap["parser"])
    ctx = ParseContext(cap["url"], cap["page_type"], cap["token"], cap["captured_at"], cap["meta"])
    try:
        r = fn(body, ctx)
    except Exception as e:  # as the pipeline does; the error itself must be equal too
        return f"{type(e).__name__}: {e}", {}, None, None, None
    out = [to_row(j, cap["captured_at"]) for j in r.jobs]
    return None, {x["external_id"]: x for x in out if x}, r.next_urls, r.complete, r.company_name


def compare(cap: dict[str, Any]) -> dict[str, Any]:
    body = rawstore.load(cap["sha256"])
    t = time.perf_counter()
    clean = pii_body.clean_body(body)
    took = time.perf_counter() - t
    a, b = rows(body, cap), rows(clean, cap)
    diff: Counter[str] = Counter()
    examples: list[Any] = []
    for name, x, y in zip(("error", "ids", "next_urls", "complete", "company"),
                          (a[0], list(a[1]), *a[2:]), (b[0], list(b[1]), *b[2:]), strict=True):
        if x != y:
            diff[name] += 1
            examples.append((name, str(x)[:300], str(y)[:300]))
    for key, x in a[1].items():
        y = b[1].get(key)
        if y is None:
            continue
        for f in x:
            if f not in SOFT and x[f] != y[f]:
                diff[f] += 1
                examples.append((f, x[f], y[f]))
        dx, dy = x["description"] or "", y["description"] or ""
        if dx != dy:
            # The body shows more context than one description, so it may find a name the text alone hides.
            more = len(pii.MARK.findall(dy)) >= len(pii.MARK.findall(dx))
            diff["description: more removed" if more else "description: less removed"] += 1
            examples.append(("description", dx, dy))
        if x["skills"] != y["skills"]:
            diff["skills"] += 1
    return {"parser": cap["parser"], "sha": cap["sha256"], "bytes": len(body), "changed": clean != body,
            "seconds": took, "jobs": len(a[1]), "diff": diff, "examples": examples[:20]}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=2400)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--dump", help="write the differences here (holds personal data, never commit)")
    a = p.parse_args()
    results = asyncio.run(run(a.n, a.seed))
    if a.dump:
        Path(a.dump).write_text(json.dumps([r for r in results if r["diff"]], default=str))


async def run(n: int, seed: int) -> list[dict[str, Any]]:
    conn = await db.connect()
    caps = [dict(r) for r in await conn.fetch(
        """SELECT * FROM (SELECT c.sha256, c.url, c.page_type, c.captured_at, c.meta, s.token,
             coalesce(c.meta->>'parser', s.parser) AS parser, row_number() OVER (
               PARTITION BY regexp_replace(coalesce(c.meta->>'parser', s.parser), '^site:.*', 'site')
               ORDER BY md5(c.id::text || $2::text)) AS n
           FROM captures c JOIN sources s ON s.id=c.source_id WHERE s.status<>'disabled'
             AND c.parse_status IN ('ok','error')) x
           ORDER BY n, parser LIMIT $1""", n, str(seed))]
    with ProcessPoolExecutor(20) as ex:
        results = list(ex.map(compare, caps, chunksize=4))
    total: Counter[str] = Counter()
    per: dict[str, Counter[str]] = {}
    for r in results:
        name = "site:*" if r["parser"].startswith("site:") else r["parser"]
        c = per.setdefault(name, Counter())
        c.update(captures=1, jobs=r["jobs"], changed=r["changed"])
        total.update(r["diff"])
        c.update(r["diff"])
    slowest = max(r["seconds"] for r in results)
    print(f"{len(results)} captures, {sum(r['jobs'] for r in results)} jobs, "
          f"{sum(r['changed'] for r in results)} bodies changed, {sum(r['bytes'] for r in results) / 1e6:.0f} MB "
          f"in {sum(r['seconds'] for r in results):.0f} CPU seconds, slowest {slowest:.1f} s")
    print("differences:", dict(total) or "none")
    for name, c in sorted(per.items()):
        print(f"  {name:20}", dict(c))
    return results


if __name__ == "__main__":
    main()
