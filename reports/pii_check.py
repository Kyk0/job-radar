"""How much contact data is left? Measured with other patterns than the cleaning uses.

    python reports/pii_check.py scan                      # all descriptions, short columns and raw files
    python reports/pii_check.py sample --seed 1 --out F   # texts for a person to read (never commit F)
    python reports/pii_check.py report                    # writes reports/pii_check.md

`scan` shares no pattern with jobradar.pii: any word with an @, spelled-out addresses, and the phone
number library `phonenumbers` (Google's rules for each country). Its hits are candidates; a person
judges a sample of them. The verdicts, without any personal data, are in reports/pii_check_verdicts.json.
"""

# ruff: noqa: E501, ASYNC240
from __future__ import annotations

import argparse
import asyncio
import html
import json
import re
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import phonenumbers

from jobradar import db, rawstore
from jobradar.config import VAR

HERE = Path(__file__).parent
STATE = VAR / "pii_check.json"
# Both patterns start at the @ or "at" and look back a bounded way: on minified scripts a pattern that
# starts with "any word" would try every start and never finish.
AT = re.compile(r"(?<=[^\s<>\"'(){}\[\],;:|@])@[^\s<>\"'(){}\[\],;:|@]{1,80}\.[A-Za-z]{2,}")
# "Apply at example.com" is only a web address, so a plain "at" counts only with a spelled "dot".
_TLD = r"(?:com|de|org|net|eu|io|co|fr|nl|se|no|dk|fi|pl|cz|lt|lv|ee)\b"
SPELLED = re.compile(r"(?<=[\w)])(?:\s?[(\[{]\s?(?:at|ät|arroba|æt|zavináč|kukac|a)\s?[)\]}]\s?[\w-]{1,40}\s?"
                     r"(?:[(\[{]\s?(?:dot|punkt|punto|point|\.)\s?[)\]}]|\s(?:dot|punkt|punto)\s|\.)\s?" + _TLD +
                     r"|\s(?:at|ät|arroba)\s[\w-]{1,40}\s(?:dot|punkt|punto)\s" + _TLD + ")", re.I)
# logo@2x.png, swiper@10, @media, a TikTok page, the key of an error tracker: counted apart, nobody can be mailed there.
NOT_MAIL = re.compile(r"@(?:\d[\w-]*\.|media|next\b|latest|import|font-face|[^@]*\.(?:png|jpe?g|gif|svg|webp|avif|css|m?js|html?|ico|pdf|tsx?|vue)\b|"
                      r"[^@]*(?:sentry|ingest))", re.I)
# "jane.doe@company": a dot before the @, no ending after it. A reader found the first one, no pattern had.
NO_END = re.compile(r"(?<![\w.@/-])[a-z][\w-]*\.[\w.-]{1,40}[ ]?@[ ]?[a-z][\w-]{2,40}(?![\w@-]|\.[a-z]{2})", re.I)
MAILTO = re.compile(r"mailto:(?!\?|\[|removed)[^\"'\\<>\s?]{1,80}|(?:href=\\?[\"']|:\\?\")(?:tel|sms|callto):\+?[\d(]", re.I)
DIGITS = re.compile(r"[+(\d][\d\s().\-/\u2010-\u2015]{6,24}\d")
NEAR = ("AT AU BE BG BR CA CH CZ DE DK EE ES FI FR GB GR HR HU IE IN IT LT LU LV NL NO PL PT RO SE SI SK TR US ZA").split()
CALL = re.compile(r"\b(?:tel\w*|tél\w*|phone\w*|mob\w*|call|whats\s?app|cell|gsm|puh\w*|handy|fax|anruf\w*|bel|ring|kontakt\w*|contact\w*)\b", re.I)


def phones(text: str, country: str | None) -> Iterator[tuple[int, int, str]]:
    """(start, end, kind). `certain`: written internationally; `local`: valid in the country of the job;
    `near`: valid somewhere in Europe or America and beside a word like phone or contact."""
    for m in DIGITS.finditer(text):
        raw = m[0].strip()
        n = sum(c.isdigit() for c in raw)
        if not 7 <= n <= 15 or (m.start() and text[m.start() - 1] in "/=_&%#.-" + "abcdefghijklmnopqrstuvwxyz0123456789"):
            continue
        around = text[max(0, m.start() - 50):m.start()]
        regions: list[str | None] = [None] if raw[0] == "+" or raw.startswith("00") else [country] if country else []
        if CALL.search(around):
            regions += [r for r in NEAR if r != country]
        if len(set(raw)) < 5 or not regions:
            continue
        for region in regions:
            value = "+" + raw[2:] if region is None and raw.startswith("00") else raw
            try:
                number = phonenumbers.parse(value, region)
            except phonenumbers.NumberParseException:
                continue
            if phonenumbers.is_valid_number(number):
                yield m.start(), m.end(), "certain" if region is None else "local" if region == country else "near"
                break


def look(text: str, country: str | None) -> list[tuple[str, str]]:
    """[(kind, text around)]"""
    out = []
    for kind, pattern in (("email", AT), ("email without ending", NO_END), ("email spelled out", SPELLED), ("contact link", MAILTO)):
        out += [(kind, text[max(0, m.start() - 60):m.end() + 30]) for m in pattern.finditer(text)]
    out = [("@ of a file or package" if k == "email" and NOT_MAIL.match(c[min(60, len(c)):] if len(c) > 90 else c[c.find("@"):]) else k, c)
           for k, c in out]
    out += [(f"phone, {kind}", text[max(0, a - 60):b + 30]) for a, b, kind in phones(text, country)]
    return out


def _descriptions(rows: list[tuple[int, str, str | None]]) -> list[tuple[str, str, str]]:
    return [(kind, str(i), ctx) for i, text, country in rows for kind, ctx in look(text, country)]


def _raw(shas: list[str]) -> tuple[int, int, list[tuple[str, str, str]]]:
    out: list[tuple[str, str, str]] = []
    size = n = 0
    for sha in shas:
        try:
            body = rawstore.load(sha)
        except FileNotFoundError:
            continue
        n += 1
        size += len(body)
        text = body.decode("utf-8", "replace")
        # Both layers of escaping, so that jane&#64;example.com and \\u0040 are seen.
        text = html.unescape(re.sub(r"\\+u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)).replace("%40", "@")
        out += [(kind, sha, ctx) for kind, ctx in look(text, None)]
    return n, size, out


async def scan(workers: int, dump: str | None) -> None:
    pool = await db.create_pool(8)
    loop = asyncio.get_running_loop()
    top = await pool.fetchval("SELECT max(id) FROM jobs")
    gate = asyncio.Semaphore(workers * 2)
    state: dict[str, Any] = {}
    hits: dict[str, list[tuple[str, str, str]]] = {"descriptions": [], "raw files": [], "short columns": []}
    read = Counter[str]()
    with ProcessPoolExecutor(workers) as ex:
        async def part(low: int) -> None:
            async with gate:
                rows = [tuple(r) for r in await pool.fetch(
                    "SELECT id, description, country FROM jobs WHERE id>=$1 AND id<$1+1000 AND description IS NOT NULL", low)]
                hits["descriptions"] += await loop.run_in_executor(ex, _descriptions, rows)
                read["descriptions"] += len(rows)

        await asyncio.gather(*[part(low) for low in range(0, top + 1, 1000)])
        shas = sorted(p.stem for p in rawstore.RAW.glob("??/??/*.zst"))
        for n, size, found in await asyncio.gather(*[
                loop.run_in_executor(ex, _raw, shas[i:i + 40]) for i in range(0, len(shas), 40)]):
            read["raw files"] += n
            read["raw bytes"] += size
            hits["raw files"] += found
    for name, query in SHORT.items():
        rows = await pool.fetch(query)
        read[name] = len(rows)
        hits["short columns"] += [(kind, name, ctx) for r in rows for kind, ctx in look(r[0], None)]
    for where, found in hits.items():
        kinds = Counter(k for k, _, _ in found)
        state[where] = {"hits": dict(kinds), "with_hits": {k: len({i for q, i, _ in found if q == k}) for k in kinds}}
    state["read"] = dict(read)
    state["at"] = str(await pool.fetchval("SELECT now()"))[:16]
    await pool.close()
    STATE.write_text(json.dumps(state, indent=1))
    print(json.dumps(state, indent=1))
    if dump:
        Path(dump).write_text(json.dumps(hits))


SHORT = {
    "jobs.title": "SELECT DISTINCT title FROM jobs",
    "jobs.location_raw": "SELECT DISTINCT location_raw FROM jobs WHERE location_raw IS NOT NULL",
    "jobs.department": "SELECT DISTINCT department FROM jobs WHERE department IS NOT NULL",
    "job_snapshots.title": "SELECT DISTINCT title FROM job_snapshots",
    "companies.name": "SELECT name FROM companies",
    "requests.error": "SELECT DISTINCT error FROM requests WHERE error IS NOT NULL",
    "requests.url": "SELECT DISTINCT url FROM requests",
    "captures.meta": "SELECT DISTINCT meta::text FROM captures",
    "captures.parse_error": "SELECT DISTINCT parse_error FROM captures WHERE parse_error IS NOT NULL",
    "career_checks": "SELECT to_jsonb(c)::text FROM career_checks c",
    "parser_attempts": "SELECT to_jsonb(c)::text FROM parser_attempts c",
    "quality_issues.detail": "SELECT DISTINCT detail::text FROM quality_issues WHERE detail IS NOT NULL",
    "robots.body": "SELECT body FROM robots WHERE body<>''",
}

# ---- the sample that a person reads --------------------------------------------------------------------------

STOP = {"en": "the and with for you our", "de": "und der die mit für wir", "fr": "les des une pour vous nous", "nl": "het een voor met jij van",
        "es": "los las para una con del", "it": "che per una con gli sono", "sv/no/da": "och att til med som och", "pl": "się oraz pracy dla nie do",
        "pt": "você uma com para não os"}


def language(text: str) -> str:
    words = Counter(re.findall(r"\w+", text.lower()))
    best = max(STOP, key=lambda k: sum(words[w] for w in set(STOP[k].split())))
    return best if sum(words[w] for w in STOP[best].split()) >= 5 else "other"


async def sample(n: int, raw: int, seed: int, out: str) -> None:
    con = await db.connect()
    where = "FROM jobs j JOIN sources s ON s.id=j.source_id WHERE j.description IS NOT NULL"
    plain = [dict(r) for r in await con.fetch(
        f"SELECT j.id, s.kind, j.description AS text {where} ORDER BY md5(j.id::text||$1) LIMIT $2", f"plain{seed}", n)]
    # The plain sample gives the estimate. Small platforms and rare languages would hardly be in it,
    # so a second one takes the same number from every platform and language.
    pool = [dict(r) for r in await con.fetch(
        f"SELECT * FROM (SELECT j.id, s.kind, j.description AS text, row_number() OVER (PARTITION BY s.kind "
        f"ORDER BY md5(j.id::text||$1)) AS n {where}) x WHERE n<=400", f"strata{seed}")]
    cells: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in pool:
        cells.setdefault((r["kind"], language(r["text"])), []).append(r)
    strata = [r for k in sorted(cells) for r in cells[k][:3]]
    shas = [r[0] for r in await con.fetch(
        "SELECT sha256 FROM (SELECT DISTINCT ON (c.sha256) c.sha256, s.kind FROM captures c JOIN sources s ON s.id=c.source_id "
        "WHERE c.parse_status IN ('ok','empty','error')) x ORDER BY row_number() OVER (PARTITION BY kind ORDER BY md5(sha256||$1)), kind LIMIT $2",
        str(seed), raw)]
    await con.close()
    data = {"plain": [{**r, "lang": language(r["text"])} for r in plain],
            "strata": [{**r, "lang": language(r["text"])} for r in strata], "raw": shas}
    Path(out).write_text(json.dumps(data, default=str))
    print({k: len(v) for k, v in data.items()}, Counter(r["lang"] for r in data["strata"]))


def wilson(k: int, n: int) -> tuple[float, float]:
    """95% confidence interval of a share."""
    z = 1.96
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * ((p * (1 - p) + z * z / (4 * n)) / n) ** 0.5 / d
    return max(0.0, mid - half), min(1.0, mid + half)


def _share(k: int, n: int) -> str:
    low, high = wilson(k, n)
    return f"{k} of {n} ({100 * k / n:.1f} %, 95 % interval {100 * low:.1f} to {100 * high:.1f} %)"


def report() -> None:
    """Numbers come from the scan and from the verdicts file; nothing is typed in here."""
    state, seen = json.loads(STATE.read_text()), json.loads((HERE / "pii_check_verdicts.json").read_text())
    read = state["read"]
    out = ["# Contact data that is left", "", f"Written by `python reports/pii_check.py report`. Scan of {state['at']}.", "",
           "## 1. Full scan with other patterns than the cleaning uses", "",
           f"Read: {read['descriptions']:,} descriptions, {read['raw files']:,} raw files "
           f"({read['raw bytes'] / 1e9:.1f} GB unpacked) and {len(SHORT)} groups of short columns.",
           "A hit is a candidate, not a finding: `x@media` in a style sheet is a hit too. "
           "A random sample of the hits was judged one by one.", "",
           "| Where | Kind | Hits | Rows or files with a hit | Judged | Really a person's contact data |", "|---|---|--:|--:|--:|--:|"]
    for where in ("descriptions", "raw files", "short columns"):
        for kind, n in sorted(state[where]["hits"].items()):
            j = seen["hits"].get(where, {}).get(kind, {"judged": 0, "real": 0})
            out.append(f"| {where} | {kind} | {n:,} | {state[where]['with_hits'][kind]:,} | {j['judged']} | {j['real']} |")
    out += ["", *seen["hit_notes"], "", "## 2. Samples that were read", "",
            "The reader saw every place of a text with an @, a long number or a capitalised word that is a first name or no "
            "common word, with its surroundings. In raw files only names with a first name of the list were shown, and very long "
            "files were cut. Text without any of these was not read. The reader was the AI agent that wrote "
            "the cleaning, not a second person.", "",
            "| Sample | Emails | Phones | Names of contacts, recruiters, managers | Names of other people |", "|---|--:|--:|--:|--:|"]
    for s in seen["samples"]:
        out.append(f"| {s['name']} | {s['email']} | {s['phone']} | {s['contact']} | {s['other']} |")
    out += ["", "Share with contact data left, from the last sample of each kind. Only the plain sample estimates all descriptions. "
            "The other two take about the same number from every platform, so small platforms weigh more than in the data:", ""]
    for s in seen["samples"]:
        if s.get("final"):
            out.append(f"* {s['name']}: contact data left in {_share(s['any_contact'], s['read'])}.")
    out += ["", "## 3. Did cleaning change anything else?", "", *seen["parity"], "", "## 4. What can still be there", "", *seen["left"], ""]
    (HERE / "pii_check.md").write_text("\n".join(out))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=["scan", "sample", "report"])
    p.add_argument("--workers", type=int, default=20)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--n", type=int, default=300)
    p.add_argument("--raw", type=int, default=100)
    p.add_argument("--out", help="holds personal data: keep it out of the repo")
    a = p.parse_args()
    if a.what == "scan":
        asyncio.run(scan(a.workers, a.out))
    elif a.what == "sample":
        asyncio.run(sample(a.n, a.raw, a.seed, a.out))
    else:
        report()


if __name__ == "__main__":
    main()
