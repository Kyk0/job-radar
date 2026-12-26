"""Parser for the GEOFIT (FR) career site."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import (ParseContext, ParsedJob, ParseError, ParseResult,
                                   number, parse_date)

VERSION = "1"
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
          "août", "septembre", "octobre", "novembre", "décembre"]
CONTRACT = re.compile(r"^(CDI|CDD|Stage|Contrat|Alternance|Apprentissage|Int[ée]rim|Freelance|VIE\b)", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/job/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def french_date(value: str):
    m = re.search(r"(\d{1,2})(?:er)?\s+(\w+)\s+(\d{4})", value)
    if not m or m.group(2).lower() not in MONTHS:
        return None
    return parse_date(f"{m.group(3)}-{MONTHS.index(m.group(2).lower()) + 1:02d}-{int(m.group(1)):02d}")


def salary(value: str) -> dict:
    # thousands are separated by (non-breaking) spaces
    joined = re.sub(r"(?<=\d)\s(?=\d{3})", "", value)
    amounts = [number(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", joined)]
    if not amounts:
        return {}
    low, high = amounts[0], amounts[1] if len(amounts) > 1 else None
    if high is None and re.match(r"\s*(jusqu|maximum)", value, re.I):
        low, high = None, low
    period = re.search(r"par\s+(an|mois|jour|heure|semaine)", value)
    periods = {"an": "year", "mois": "month", "jour": "day", "heure": "hour", "semaine": "week"}
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR",
            "salary_period": periods[period.group(1)] if period else None}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    header = tree.css_first(".job-overview__wrapper")
    if header is None:
        raise ParseError("no job header")
    title = text(header.css_first("h1"))
    if not title:
        raise ParseError("no job title")
    fields = {}
    contract, hours = None, None
    for node in header.css(".job-overview__value:not(.kcj-overview__entity)"):
        value = text(node)
        if "€" in value:
            fields.update(salary(value))
        elif value.lower().startswith("temps"):
            hours = value
        elif CONTRACT.match(value):
            contract = value
        elif value:
            fields["location_raw"] = value
    # the company tab is general text and names the local manager, so it is left out
    parts = []
    for node in tree.css(".kcj-acf-field:not(.kcj-acf-field__label-entreprise)"):
        if text(node.css_first(".kcj-acf-field__value")):
            parts.append(node.html)
    description = "\n".join(parts)
    description = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", description)
    description = re.sub(r"(?<![\d\w])(?:\+33\s?|0)[1-9](?:[\s.\-]?\d{2}){4}(?!\d)", "", description)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        employment_type=", ".join(v for v in (contract, hours) if v) or None,
        published_at=french_date(text(header.css_first(".published"))),
        **fields,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", "replace"))
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".kcj-search-engine__results")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a.kcj-card[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".kcj-card__title"))
        if not title:
            raise ParseError(f"card without title: {url}")
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=title,
            location_raw=text(a.css_first(".kcj-card__locality")) or None,
            employment_type=text(a.css_first(".kcj-card__contract-type")) or None,
        )
    counter = tree.css_first(".kcj-search-engine__counter[data-total]")
    total = number(counter.attributes.get("data-total")) if counter else None
    if not jobs and total != 0:
        raise ParseError("no job cards and no zero counter")
    expected = int(total) if total is not None else None
    return ParseResult(list(jobs.values()),
                       complete=expected is None or len(jobs) >= expected,
                       next_urls=[(url, "detail") for url in jobs],
                       expected_count=expected)
