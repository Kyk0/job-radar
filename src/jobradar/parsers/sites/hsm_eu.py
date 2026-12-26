import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/offene-stellen/([^/]+)/?$")
# blocks or lines that may name a contact person
CONTACT = re.compile(r"mailto:|tel:|Ansprechpartner|Ihre? Kontakt|[\w.+-]+@[\w-]+\.\w|\b(Herrn?|Frau) [A-ZÄÖÜ]|Tel(\.|efon)", re.I)


def text(node) -> str:
    return " ".join(node.text().split()) if node else ""


def parse_listing(zones, ctx: ParseContext) -> ParseResult:
    # each location is one block: an h3 heading followed by a list of links
    if zones.css_first("h3.h1") is None:
        raise ParseError("no location sections")
    jobs = {}
    host = urlsplit(ctx.url).netloc
    for block in zones.css(".landing-page__block"):
        location = text(block.css_first("h3.h1")) or None
        for a in block.css("li a[href]"):
            url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
            parts = urlsplit(url)
            m = JOB_PATH.search(parts.path)
            title = text(a)
            if not m or parts.netloc != host or not title or m.group(1) == "initiativbewerbung":
                continue
            job = jobs.get(m.group(1))
            if job is None:
                jobs[m.group(1)] = ParsedJob(m.group(1), url, title, location_raw=location)
            elif location and location not in (job.location_raw or ""):
                job.location_raw = f"{job.location_raw}, {location}" if job.location_raw else location
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def parse_detail(zones, ctx: ParseContext) -> ParseResult:
    m = JOB_PATH.search(urlsplit(ctx.url).path)
    title = text(zones.css_first("h1"))
    if not m or not title:
        raise ParseError("no job id or title")
    blocks = [n for n in zones.css(".modRichtext") if text(n) and not CONTACT.search(n.html)]
    description = "\n".join(n.html for n in blocks) or None
    plain = " ".join(text(n) for n in blocks)
    loc = re.search(r"Standort(?:e)? in (?:\d{5} )?([^:.]+):", plain)
    kind = re.search(r"\b(Vollzeit|Teilzeit)\b", title)
    job = ParsedJob(
        m.group(1), ctx.url, title, description_html=description,
        location_raw=loc.group(1).strip() if loc else None,
        employment_type=kind.group(1) if kind else None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    zones = tree.css_first("main .landing-page__zones")
    if zones is None:
        raise ParseError("no content container")
    if ctx.page_type == "detail":
        return parse_detail(zones, ctx)
    return parse_listing(zones, ctx)
