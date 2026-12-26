"""Parser for the Bolt career site (bolt.eu/en/careers/positions/)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/careers/positions/([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})/?")
PUSH = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')
WORKPLACES = {"on-site": "onsite", "onsite": "onsite", "hybrid": "hybrid", "remote": "remote"}


def job_id(url: str) -> str:
    m = JOB_PATH.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def description(body: bytes) -> str:
    # The job text is not in the markup, only in the Next.js flight data.
    source = body.decode("utf-8", "replace")
    flight = "".join(json.loads(m.group(1)) for m in PUSH.finditer(source))
    m = re.search(r'position-description".*?"__html":("(?:[^"\\]|\\.)*")', flight, re.S)
    if not m:
        raise ParseError("no job description")
    value = json.loads(m.group(1))
    ref = re.fullmatch(r"\$([0-9a-f]+)", value)
    if ref:
        # Text chunk "<id>:T<hex length>,<text>"; the length counts UTF-8 bytes.
        data = flight.encode("utf-8", "replace")
        chunk = re.search(rb"(?<![0-9a-f])" + ref.group(1).encode() + rb":T([0-9a-f]+),", data)
        if not chunk:
            raise ParseError("job description chunk is missing")
        end = chunk.end() + int(chunk.group(1), 16)
        value = data[chunk.end():end].decode("utf-8", "replace")
    if not value.strip():
        raise ParseError("empty job description")
    return value


def parse_detail(body: bytes, tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    side = tree.css_first('aside[data-testid="position-sidebar"]')
    title = text(side.css_first("h1")) if side else ""
    if not title:
        raise ParseError("no job sidebar")
    fields = {}
    for label in side.css("div.rt-Text"):
        box = label.parent
        fields[text(label).upper()] = text(box)[len(text(label)):].strip()
    places = [text(n) for n in side.css('[data-testid="sidebar-location"]')]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description(body),
        location_raw="; ".join(p for p in places if p) or None,
        workplace=WORKPLACES.get(fields.get("WORKPLACE", "").lower()),
        department=fields.get("DEPARTMENT") or None,
        employment_type=fields.get("TYPE") or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(body, tree, ctx)
    box = tree.css_first('[data-testid="Layout/Accordion"]')
    if box is None or tree.css_first("input#positions-search") is None:
        raise ParseError("no list of positions")
    jobs = {}
    for item in box.css('[data-testid="AccordionItem"]'):
        # "Apply now" is the job page with the application tab open.
        link = item.css_first('a[href*="?tab=apply"]')
        head = item.css_first("h3")
        if link is None or head is None:
            raise ParseError("unexpected position item")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        spans = head.css("span.rt-Text")
        title = text(spans[0]) if spans else ""
        if not title:
            raise ParseError("position without title")
        department = text(spans[1]) if len(spans) > 1 else ""
        places = [text(n) for n in head.css("span.rt-truncate")]
        jobs[url] = ParsedJob(job_id(url), url, title,
                              location_raw="; ".join(p for p in places if p) or None,
                              department=department or None)
    pages = {}
    for a in tree.css('a[data-slot="pagination-link"][href]'):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        url = re.sub(r"\?page=1$", "", url)  # page 1 is the list address itself
        if url != ctx.url:
            pages[url] = "page"
    next_urls = list(pages.items()) + [(url, "detail") for url in jobs]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
