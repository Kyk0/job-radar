"""Find duplicate job ads: `python -m jobradar.pipeline.dedupe`.

Definition: a duplicate is the same ad published more than once for the same place.

Two open jobs are a pair if they have the same normalised title and
  same_text   within one source: identical normalised text (300+ characters), same location and
              same department (chains put the store number there: another store is another job).
              Two different requisition ids on one board are two openings, even with equal texts
  same_text   between sources: identical text (600+ characters) and a matching location. The company
              name does not have to match: groups publish one ad on the boards of several
              subsidiaries, and 600 identical characters are better evidence than a name
  near_text   the same company, location and department, simhash distance <= 3, and the words that differ
              contain no digit and no capitalised word. A different pay, shift, store or
              requisition number means a different opening, however similar the text is

NOT a duplicate: the same text for another city. That is one opening offered in several places
(or several openings); a person searching for a city needs each of them, so they stay separate.
It is counted in reports/duplicates.sql as "multi-location".

No all-pairs step: jobs are grouped by title and text hash, and near matches by title, company,
location and one of four 16-bit bands of the simhash (3 different bits leave one band equal).
A group of identical jobs stores pairs to its lowest id only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import asyncpg

from .. import db
from ..text import fold

log = logging.getLogger("jobradar.dedupe")

MIN_CHARS_WITHIN = 300
MIN_CHARS_CROSS = 600
MAX_DISTANCE = 3

JOBS_SQL = """
SELECT j.id, j.source_id, s.company_id, j.title_norm, j.location_norm, j.country, j.desc_hash,
       coalesce(lower(j.department), '') AS department,
       j.simhash, length(j.description) AS chars, coalesce(j.requisition_id, '') AS requisition
FROM jobs j JOIN sources s ON s.id=j.source_id
WHERE j.is_open AND j.desc_hash IS NOT NULL AND j.title_norm <> ''
ORDER BY j.id
"""


class Pair(NamedTuple):
    a: int
    b: int
    rule: str
    scope: str
    score: float


Job = Mapping[str, Any]


def make_pair(x: Job, y: Job, rule: str, score: float) -> Pair:
    scope = "within_source" if x["source_id"] == y["source_id"] else "cross_source"
    return Pair(min(x["id"], y["id"]), max(x["id"], y["id"]), rule, scope, score)


def location_matches(x: Job, y: Job) -> bool:
    """'Chicago, IL' and 'Chicago, IL, US' match; Berlin and Munich do not. Unknown matches nothing
    but unknown."""
    a, b = set(x["location_norm"].split()), set(y["location_norm"].split())
    if x["country"] and y["country"] and x["country"] != y["country"]:
        return False
    return a == b or bool(a and b and (a <= b or b <= a))


def other_opening(x: Job, y: Job) -> bool:
    """One board gave both ads a requisition id, and the ids differ."""
    return bool(x["source_id"] == y["source_id"] and x["requisition"] and y["requisition"]
                and x["requisition"] != y["requisition"])


def exact_pairs(jobs: Iterable[Job]) -> tuple[list[Pair], list[Job]]:
    """Pairs with identical text, and one representative per group of identical jobs."""
    groups: dict[tuple[str, str], dict[tuple[int, str, str, str], list[Job]]] = defaultdict(
        lambda: defaultdict(list))
    for j in jobs:
        groups[j["title_norm"], j["desc_hash"]][
            j["source_id"], j["location_norm"], j["department"], j["requisition"]].append(j)
    pairs: list[Pair] = []
    reps: list[Job] = []
    for cells in groups.values():
        first: list[Job] = []
        for same in cells.values():
            first.append(same[0])
            if same[0]["chars"] >= MIN_CHARS_WITHIN:
                pairs += [make_pair(same[0], j, "same_text", 1.0) for j in same[1:]]
            else:
                first += same[1:]
        reps += first
        if len({j["source_id"] for j in first}) > 1 and first[0]["chars"] >= MIN_CHARS_CROSS:
            pairs += _across_sources(first)
    return pairs, reps


def _across_sources(jobs: list[Job]) -> list[Pair]:
    pairs = []
    by_location: dict[str, list[Job]] = defaultdict(list)
    for j in jobs:
        by_location[j["location_norm"]].append(j)
    rest: list[Job] = []
    for same in by_location.values():
        boards: dict[int, list[Job]] = defaultdict(list)
        for j in sorted(same, key=lambda j: (j["department"], j["id"])):
            boards[j["source_id"]].append(j)
        base, *others = boards.values()
        # One to one: two ads for two stores on one board stay two groups.
        pairs += [make_pair(x, y, "same_text", 1.0) for o in others
                  for x, y in zip(base, o, strict=False)]
        if len(same) == 1:
            rest.append(same[0])
    if len(rest) > 200:  # one text in hundreds of places: only equal locations are safe
        return pairs
    # Differently written places. Only a unique match counts: "Berlin; Munich" on one board must
    # not glue the separate Berlin and Munich ads of another board together.
    options = {j["id"]: [k for k in rest if k["source_id"] != j["source_id"]
                         and location_matches(j, k)] for j in rest}
    for j in rest:
        if len(options[j["id"]]) == 1:
            k = options[j["id"]][0]
            if j["id"] < k["id"] and len(options[k["id"]]) == 1:
                pairs.append(make_pair(j, k, "same_text", 1.0))
    return pairs


def near_candidates(jobs: Iterable[Job], company: Mapping[int, int]) -> list[tuple[Job, Job, int]]:
    buckets: dict[tuple[Any, ...], list[Job]] = defaultdict(list)
    for j in jobs:
        if j["simhash"] is None or j["chars"] < MIN_CHARS_WITHIN:
            continue
        for band in range(4):
            bits = (j["simhash"] >> (16 * band)) & 0xFFFF
            buckets[company[j["company_id"]], j["title_norm"], j["location_norm"],
                    j["department"], band, bits].append(j)
    found: dict[tuple[int, int], tuple[Job, Job, int]] = {}
    for group in buckets.values():
        for i, x in enumerate(group[:200]):  # a guard against a degenerate board
            for y in group[i + 1 : 200]:
                distance = ((x["simhash"] ^ y["simhash"]) & (2**64 - 1)).bit_count()
                if x["desc_hash"] != y["desc_hash"] and distance <= MAX_DISTANCE and not other_opening(x, y):
                    found[x["id"], y["id"]] = (x, y, distance)
    return list(found.values())


def _tokens(text: str) -> dict[str, str]:
    """Folded word -> word as written. Tracking hashtags (#LI-Remote) and list numbers are noise."""
    text = re.sub(r"#\S+|(?m:^\s*\d+\.\s)", " ", text)
    return {fold(w): w for w in re.findall(r"\w+", text)}


def same_opening(a: str, b: str) -> bool:
    """Do the words that differ leave the meaning alone?"""
    x, y = _tokens(a), _tokens(b)
    changed = [x[k] for k in x.keys() - y.keys()] + [y[k] for k in y.keys() - x.keys()]
    return not any(w[0].isupper() or any(c.isdigit() for c in w) for w in changed)


def components(pairs: Iterable[tuple[int, int]]) -> dict[int, int]:
    """Union-find: member -> lowest id of its group."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        ra, rb = find(a), find(b)
        parent[max(ra, rb)] = min(ra, rb)
    return {x: find(x) for x in list(parent)}


async def company_groups(conn: Any) -> dict[int, int]:
    """Companies with the same normalised name, website host or tenant name on one platform (a
    Personio tenant answers under .de and .com)."""
    rows = await conn.fetch(
        "SELECT c.id, c.name_norm, c.website, s.kind, s.token FROM companies c "
        "JOIN sources s ON s.company_id=c.id")
    first: dict[tuple[str, str], int] = {}
    links = []
    for r in rows:
        keys = [("name", r["name_norm"])] if r["name_norm"] else []
        if r["website"]:
            host = (urlsplit(r["website"]).hostname or "").removeprefix("www.")
            keys += [("site", host)] if host else []
        if r["kind"] == "personio":
            keys.append(("personio", re.sub(r"(\.jobs\.personio)?\.(de|com)$", "", r["token"])))
        links += [(r["id"], first.setdefault(k, r["id"])) for k in keys]
        links.append((r["id"], r["id"]))
    return components(links)


async def find_pairs(conn: Any) -> list[Pair]:
    jobs = await conn.fetch(JOBS_SQL)
    pairs, reps = exact_pairs(jobs)
    near = near_candidates(reps, await company_groups(conn))
    ids = list({j["id"] for x, y, _ in near for j in (x, y)})
    text = {r["id"]: r["description"] for r in await conn.fetch(
        "SELECT id, description FROM jobs WHERE id = ANY($1::bigint[])", ids)}
    pairs += [make_pair(x, y, "near_text", 1 - d / 64) for x, y, d in near
              if same_opening(text.get(x["id"]) or "", text.get(y["id"]) or "")]
    log.info("%d jobs, %d near candidates, %d pairs", len(jobs), len(near), len(pairs))
    return pairs


async def save(conn: Any, pairs: list[Pair]) -> int:
    """Replace the result in one transaction. Only rows that changed are written."""
    groups = components((p.a, p.b) for p in pairs)
    async with conn.transaction():
        await conn.execute("CREATE TEMP TABLE new_pairs (LIKE duplicate_pairs) ON COMMIT DROP")
        await conn.execute("CREATE TEMP TABLE new_groups (id bigint PRIMARY KEY, g bigint) ON COMMIT DROP")
        await conn.copy_records_to_table("new_pairs", records=pairs)
        await conn.copy_records_to_table("new_groups", records=list(groups.items()))
        await conn.execute("DELETE FROM duplicate_pairs d WHERE NOT EXISTS "
                           "(SELECT 1 FROM new_pairs n WHERE n.job_a=d.job_a AND n.job_b=d.job_b)")
        await conn.execute(
            "INSERT INTO duplicate_pairs SELECT * FROM new_pairs ON CONFLICT (job_a, job_b) "
            "DO UPDATE SET rule=EXCLUDED.rule, scope=EXCLUDED.scope, score=EXCLUDED.score")
        tag = await conn.execute(
            "UPDATE jobs j SET dup_group=c.g FROM (SELECT j.id, n.g FROM jobs j "
            "LEFT JOIN new_groups n USING (id) WHERE (j.dup_group IS NOT NULL OR n.g IS NOT NULL) "
            "AND j.dup_group IS DISTINCT FROM n.g ORDER BY j.id) c WHERE j.id=c.id")
    return int(tag.split()[-1])


async def run(pool: asyncpg.Pool) -> dict[str, int]:
    async with pool.acquire() as conn:
        pairs = await find_pairs(conn)
        for attempt in range(5):
            try:
                changed = await save(conn, pairs)
                break
            except asyncpg.DeadlockDetectedError:  # the parser was updating the same jobs
                if attempt == 4:
                    raise
                await asyncio.sleep(2)
    groups = components((p.a, p.b) for p in pairs)
    return {
        "pairs_within_source": sum(p.scope == "within_source" for p in pairs),
        "pairs_cross_source": sum(p.scope == "cross_source" for p in pairs),
        "near_text": sum(p.rule == "near_text" for p in pairs),
        "groups": len(set(groups.values())), "jobs_in_groups": len(groups),
        "surplus_jobs": len(groups) - len(set(groups.values())), "jobs_updated": changed,
    }


async def _main() -> None:
    pool = await db.create_pool(2)
    print(json.dumps(await run(pool)))
    await pool.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(_main())
