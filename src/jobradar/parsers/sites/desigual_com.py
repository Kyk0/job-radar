"""Desigual career site (Mainder)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
WORKPLACES = {
    "híbrido": "hybrid", "hybrid": "hybrid", "híbrid": "hybrid",
    "presencial": "onsite", "on-site": "onsite",
    "remoto": "remote", "remote": "remote", "remot": "remote",
}


def job_id(url: str) -> str:
    m = re.search(r"/positions/([0-9a-fA-F-]{36})(?:[/?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1).lower()


def text(node: LexborNode | None) -> str:
    # U+2060 (word joiner) is inserted around hyphens in titles
    return " ".join(node.text().replace("\u2060", "").split()) if node else ""


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("section#positions")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    # a.jobrow leaves out the "send us your CV" card (a.spon), which is not an opening
    for a in box.css("a.jobrow[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        city = a.css_first(".jobrow-city")
        places = [" ".join(n.text_content.split()) for n in city.iter(include_text=True)
                  if n.tag == "-text"] if city else []
        places += [text(n) for n in city.css("small")] if city else []
        jobs[url] = ParsedJob(
            job_id(url), url, text(a.css_first(".jobrow-name")),
            location_raw=", ".join(p for p in places if p) or None,
            employment_type=text(a.css_first(".jobrow-contract")) or None,
            workplace=WORKPLACES.get(text(a.css_first(".jobrow-sub-full")).lower()),
        )
    shown = re.search(r"\d+", text(box.css_first(".rh-count")))
    count = int(shown.group()) if shown else None
    if not jobs and count != 0:
        raise ParseError("job list without rows")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs],
                       expected_count=count)


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1.offer-title"))
    prose = tree.css_first("div.offer-prose")
    if not title or prose is None:
        raise ParseError("no job title or text")
    data = posting(tree)
    places = []
    locations = data.get("jobLocation") or []
    for loc in locations if isinstance(locations, list) else [locations]:
        address = loc.get("address") or {}
        parts = [address.get("addressLocality"), address.get("addressRegion"), address.get("addressCountry")]
        places.append(", ".join(p for p in parts if p))
    meta = [text(n) for n in tree.css("p.offer-meta span") if n.css_first("span") is None]
    # jobLocationType says TELECOMMUTE for hybrid jobs too, so read the visible label
    workplace = next((WORKPLACES[m.lower()] for m in meta if m.lower() in WORKPLACES), None)
    contract = next((m for m in meta[1:] if m.lower() not in WORKPLACES), None)
    return ParseResult([ParsedJob(
        job_id(ctx.url), ctx.url, title,
        description_html=prose.html,
        location_raw="; ".join(p for p in places if p) or text(tree.css_first(".offer-place")) or None,
        employment_type=contract or data.get("employmentType"),
        workplace=workplace,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    return parse_detail(tree, ctx) if ctx.page_type == "detail" else parse_listing(tree, ctx)
