"""ASMPT SMT Solutions (DE): Abacus-Umantis career site."""
import re
from datetime import UTC, datetime
from urllib.parse import urldefrag, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/Vacancies/(\d+)/", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def date(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%d.%m.%Y").replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_row(cell: LexborNode, link: LexborNode, base: str) -> ParsedJob:
    url = urljoin(base, link.attributes.get("href") or "")
    fields = {}
    location = None
    # Fields are "| Label: value" spans; only the location has no label.
    for span in cell.css("span.tableaslist_text, span.tableaslist_subtitle"):
        if span.css_first("a"):
            continue
        value = text(span).strip("| ")
        label, sep, rest = value.partition(":")
        if sep:
            fields[label.strip()] = rest.strip()
        elif value and "tableaslist_subtitle" in (span.attributes.get("class") or ""):
            location = value
    return ParsedJob(
        job_id(url), url, text(link),
        location_raw=location,
        department=fields.get("Unternehmensbereich") or None,
        employment_type=fields.get("Art") or fields.get("Einstieg als") or None,
        requisition_id=fields.get("ATR Nummer") or None,
        published_at=date(fields.get("Online seit", "")),
    )


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.content_wrapper div.content") or tree.css_first("div.content")
    title = text(tree.css_first("h1"))
    if content is None or not title:
        raise ParseError("no job text")
    for node in content.css("div.title, h1, script, style, form"):
        node.decompose()
    description = content.html if text(content) else None
    return ParseResult([ParsedJob(job_id(ctx.url), ctx.url, title,
                                  description_html=description)], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    table = tree.css_first("table.tableaslist")
    if table is None:
        raise ParseError("no job table")
    jobs = {}
    for cell in table.css("td.tableaslist_cell"):
        link = cell.css_first("a[href*='/Vacancies/']")
        if link is None:
            continue
        job = parse_row(cell, link, ctx.url)
        if urlsplit(job.url).netloc == urlsplit(ctx.url).netloc and job.title:
            jobs[job.external_id] = job
    if not jobs and table.css_first("a[href]"):
        raise ParseError("job table has links but no jobs")

    next_urls = [(job.url, "detail") for job in jobs.values()]
    pager = tree.css_first("[data-pagination-next-href]")
    href = pager.attributes.get("data-pagination-next-href") if pager else None
    if href:
        next_urls.append((urldefrag(urljoin(ctx.url, href)).url, "page"))
    return ParseResult(list(jobs.values()), next_urls=next_urls,
                       complete=ctx.page_type == "listing" and not href)
