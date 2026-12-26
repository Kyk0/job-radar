"""VTG (DE) career site. The list shows only some cards; all jobs are in the Next.js flight data."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = "/karriere/stellenangebote/"


def clean(value) -> str:
    return " ".join(str(value or "").split())


def listed_jobs(tree: LexborHTMLParser) -> list:
    chunks = []
    for script in tree.css("script"):
        m = re.match(r"\s*self\.__next_f\.push\((\[1,.*\])\)\s*;?\s*$", script.text(), re.S)
        if m:
            chunks.append(json.loads(m.group(1))[1])
    flight = "".join(chunks)
    m = re.search(r'"defaultJobs":\s*(?=\[)', flight)
    if not m:
        raise ParseError("no job list")
    return json.JSONDecoder().raw_decode(flight, m.end())[0]


def from_list(item: dict, base: str) -> ParsedJob:
    job_id = str(item["id"])
    kinds = [clean((item.get(k) or {}).get("name")) for k in ("classification", "schedule")]
    return ParsedJob(
        external_id=job_id,
        url=urljoin(base, JOB_PATH + job_id),
        title=clean(item["title"]),
        location_raw=clean(item.get("locationLabel")) or None,
        department=clean((item.get("category") or {}).get("name")) or None,
        employment_type=", ".join(k for k in kinds if k) or None,
        published_at=parse_date(item.get("publishedAt")),
    )


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        data = json.loads(script.text())
        for node in data.get("@graph", [data]):
            if node.get("@type") == "JobPosting":
                return node
    return {}


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParsedJob:
    m = re.search(JOB_PATH + r"(\d+)", ctx.url)
    body = tree.css_first('[data-ce="job-detail-body"]')
    if not m or body is None:
        raise ParseError("not a job page")
    ld = posting(tree)
    h1 = tree.css_first('[data-ce="job-detail-hero"] h1')
    title = clean(h1.text() if h1 else ld.get("title"))
    if not title:
        raise ParseError("no title")
    facts = {}
    for dt in tree.css('[data-ce="job-detail-sidebar"] dt'):
        dd = dt.parent.css_first("dd")
        if dd:
            facts[clean(dt.text())] = clean(dd.text())
    places = ld.get("jobLocation") or []
    if isinstance(places, dict):
        places = [places]
    cities = [clean((p.get("address") or {}).get("addressLocality")) for p in places]
    kinds = [facts.get("Anstellungsart"), facts.get("Zeitmodell")]
    # keep contact addresses and phone numbers out of the advert text
    html = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", body.html)
    html = re.sub(r"(\+49|\b0)[\d ()/.-]{7,}\d", "", html)
    return ParsedJob(
        external_id=m.group(1),
        url=ctx.url,
        title=title,
        description_html=html,
        location_raw=facts.get("Standort") or ", ".join(c for c in cities if c) or None,
        department=facts.get("Bereich") or None,
        employment_type=", ".join(k for k in kinds if k) or None,
        published_at=parse_date(ld.get("datePosted")),
    )


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return ParseResult([detail(tree, ctx)], complete=False)
    jobs = [from_list(item, ctx.url) for item in listed_jobs(tree)]
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
