"""Parser for the Pininfarina career page."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.fullmatch(r"/careers/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    section = tree.css_first("section.section--job-content")
    title = text(tree.css_first("h1.hero-title"))
    if section is None or not title:
        raise ParseError("no job content")
    meta = {}
    for item in section.css("li.job-meta-item"):
        label = text(item.css_first(".job-meta-label")).lower()
        meta[label] = text(item.css_first(".job-meta-info"))
    content = section.css_first("div.content-text")
    has_text = content is not None and text(content)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=content.html if has_text else None,
        location_raw=meta.get("location") or None,
        published_at=parse_date(meta["date"]) if meta.get("date") else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("section.section--open-positions")
    if box is None:
        raise ParseError("no open positions section")
    host = (urlsplit(ctx.url).hostname or "").removeprefix("www.")
    jobs = {}
    for a in box.css("a.job-item[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        # Other hosts are the external job board.
        if (parts.hostname or "").removeprefix("www.") != host:
            continue
        if not re.fullmatch(r"/careers/[^/]+/?", parts.path):
            continue
        slug = job_id(url)
        # Catch-all entries such as "All German Vacancies" are not single jobs.
        if re.search(r"(^|-)(all-.*vacancies|spontaneous|open-application)", slug):
            continue
        heading = a.css_first(".job-item-title")
        if heading is None:
            raise ParseError(f"no title for {url}")
        for badge in heading.css(".job-item-new"):
            badge.decompose()
        jobs[slug] = ParsedJob(
            slug, url, text(heading),
            location_raw=text(a.css_first(".job-item-location")) or None,
        )
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
