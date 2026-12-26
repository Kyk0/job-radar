"""Companies with an official website from Wikidata (CC0): the Baltics first, then large European employers.

Run with `python -m jobradar.discovery.wikidata`. Answers are saved to var/discovery/wikidata.csv and
loaded into `companies`. One query at a time, one every 2 seconds or slower (see SOURCES.md, 12a).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import db
from ..config import VAR, settings
from ..text import norm_company

log = logging.getLogger("jobradar.wikidata")

ENDPOINT = "https://query.wikidata.org/sparql"
OUT = VAR / "discovery" / "wikidata.csv"
FIELDS = ("qid", "name", "country", "website", "employees", "industries")

BALTICS = {"LT": "Q37", "LV": "Q211", "EE": "Q191"}
EUROPE = {
    "PL": "Q36", "FI": "Q33", "SE": "Q34", "DK": "Q35", "NO": "Q20", "DE": "Q183", "NL": "Q55",
    "BE": "Q31", "FR": "Q142", "ES": "Q29", "IT": "Q38", "AT": "Q40", "CH": "Q39", "CZ": "Q213",
    "IE": "Q27", "PT": "Q45", "GB": "Q145", "SK": "Q214", "HU": "Q28", "RO": "Q218", "SI": "Q215",
    "HR": "Q224", "IS": "Q189", "LU": "Q32", "BG": "Q219", "GR": "Q41",
}
# Direct classes only: walking all subclasses times out. The second group is asked for the Baltics,
# where the general classes alone miss many employers.
CLASSES = ("Q4830453", "Q6881511", "Q783794", "Q891723")  # business, enterprise, company, public company
MORE_CLASSES = (
    "Q22687", "Q46970", "Q507619", "Q18043413", "Q1589009", "Q658255", "Q270791", "Q210167",
    "Q1331793", "Q2085381", "Q740752", "Q249556", "Q219577", "Q3918", "Q16917", "Q1616075",
    "Q11032", "Q1110794", "Q265852", "Q161726", "Q837171", "Q1058914", "Q131734", "Q1137109",
)

# Not employers' own pages, or they publish other companies' jobs.
BAD_INDUSTRY = re.compile(r"recruit|employment|staffing|temporary work|human resource|job board|outsourcing", re.I)
BAD_NAME = re.compile(
    r"\b(jobs?|recruit\w*|recruitment|staffing|adecco|manpower\w*|randstad|personal(?:service)?|"
    r"cv[- ]?online|cvbankas|headhunt\w*|zeitarbeit|interim|hays|kelly services|gi group|trenkwalder|synergie|brunel|persol\w*|start people|proman|crit|samsic|leasing pracown\w*)\b", re.I)
BAD_HOST = re.compile(
    r"(^|\.)(facebook|linkedin|instagram|twitter|x|youtube|wikipedia|web\.archive|archive|google|"
    r"github|blogspot|wordpress|cvonline|cv|cvbankas|cvmarket|indeed|glassdoor|stepstone|monster)"
    r"\.[a-z.]+$", re.I)


def query(country: str, classes: tuple[str, ...], min_employees: int) -> str:
    employees = (
        f"?c wdt:P1128 ?e. FILTER(?e >= {min_employees})" if min_employees
        else "OPTIONAL {?c wdt:P1128 ?e}"
    )
    return f"""
SELECT ?c (SAMPLE(?w) AS ?web) (SAMPLE(?en) AS ?name) (SAMPLE(?any) AS ?name2) (MAX(?e) AS ?emp)
       (GROUP_CONCAT(DISTINCT ?il; separator="|") AS ?ind) WHERE {{
  VALUES ?cls {{ {" ".join("wd:" + q for q in classes)} }}
  ?c wdt:P31 ?cls; wdt:P17 wd:{country}; wdt:P856 ?w.
  {employees}
  FILTER NOT EXISTS {{ ?c wdt:P576 ?gone }}
  OPTIONAL {{ ?c rdfs:label ?en FILTER(LANG(?en)="en") }}
  OPTIONAL {{ ?c rdfs:label ?any FILTER(LANG(?any) IN ("lt","lv","et","de","mul")) }}
  OPTIONAL {{ ?c wdt:P452 ?i. ?i rdfs:label ?il FILTER(LANG(?il)="en") }}
}} GROUP BY ?c"""


def usable(row: dict[str, str]) -> bool:
    host = (urlsplit(row["website"]).hostname or "").lower()
    return bool(
        row["name"] and "." in host and not BAD_HOST.search(host)
        and not BAD_NAME.search(row["name"]) and not BAD_INDUSTRY.search(row["industries"]))


def to_rows(country: str, answer: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for b in answer["results"]["bindings"]:
        v = {k: x["value"] for k, x in b.items()}
        out.append({
            "qid": v["c"].rsplit("/", 1)[1], "name": v.get("name") or v.get("name2") or "",
            "country": country, "website": v["web"], "industries": v.get("ind", ""),
            "employees": str(int(float(v["emp"]))) if v.get("emp") else "",
        })
    return out


def ask(client: httpx.Client, text: str) -> dict[str, Any] | None:
    """One query. A timeout on the server costs that country, not the whole list."""
    for attempt in range(3):
        time.sleep(2.5)
        try:
            r = client.get(ENDPOINT, params={"query": text, "format": "json"})
        except httpx.HTTPError as e:
            log.warning("wikidata: %s", e)
            continue
        if r.status_code == 200:
            data: dict[str, Any] = r.json()
            return data
        log.warning("wikidata: HTTP %d", r.status_code)
        time.sleep(float(r.headers.get("retry-after") or 20 * (attempt + 1)))
    return None


def download(path: Path = OUT, min_employees: int = 1000) -> int:
    rows: dict[str, dict[str, str]] = {}
    with httpx.Client(headers={"User-Agent": settings.user_agent}, timeout=90) as client:
        jobs = [(cc, q, cls, 0) for cc, q in BALTICS.items() for cls in (CLASSES, MORE_CLASSES)]
        jobs += [(cc, q, CLASSES, min_employees) for cc, q in EUROPE.items()]
        for cc, qid, classes, minimum in jobs:
            answer = ask(client, query(qid, classes, minimum))
            found = to_rows(cc, answer) if answer else []
            for row in found:
                rows.setdefault(row["qid"], row)
            log.info("%s: %d entities%s", cc, len(found), "" if answer else " (query failed)")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows.values())
    tmp.replace(path)
    return len(rows)


def read(path: Path = OUT) -> list[dict[str, str]]:
    """Usable companies in the order of work: the Baltics, then by number of employees. One per host."""
    with path.open() as f:
        rows = [r for r in csv.DictReader(f) if usable(r)]
    rows.sort(key=lambda r: (r["country"] not in BALTICS, -int(r["employees"] or 0), r["qid"]))
    seen: set[str] = set()
    out = []
    for r in rows:
        host = (urlsplit(r["website"]).hostname or "").lower().removeprefix("www.")
        if host not in seen:
            seen.add(host)
            out.append(r)
    return out


async def load(path: Path = OUT) -> int:
    conn = await db.connect()
    added = 0
    try:
        async with conn.transaction():
            known = {r["website"] for r in await conn.fetch(
                "SELECT website FROM companies WHERE origin='wikidata'")}
            for r in read(path):
                if r["website"] in known:
                    continue
                await conn.execute(
                    "INSERT INTO companies(name, name_norm, website, country, origin) "
                    "VALUES ($1,$2,$3,$4,'wikidata')",
                    r["name"], norm_company(r["name"]), r["website"], r["country"])
                added += 1
    finally:
        await conn.close()
    return added


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--no-download", action="store_true", help="load the saved file again")
    p.add_argument("--min-employees", type=int, default=1000, help="outside the Baltics")
    a = p.parse_args()
    if not a.no_download:
        log.info("%d entities saved", download(min_employees=a.min_employees))
    log.info("%d companies added", asyncio.run(load()))


if __name__ == "__main__":
    main()
