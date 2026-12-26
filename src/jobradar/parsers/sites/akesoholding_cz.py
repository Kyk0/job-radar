"""Parser for the AKESO holding career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(?<!\d)(\+420[\s\xa0]*)?\d{3}[\s\xa0]?\d{3}[\s\xa0]?\d{3}(?!\d)")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/kariera/([^/]+-\d+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.career-detail-columns__left")
    title = text(tree.css_first("h1.career-detail-title"))
    if content is None or not title:
        raise ParseError("no job title or text")
    # the mobile copy of the title is not part of the job text
    for node in content.css(".career-detail-title-mobile, script, style, form"):
        node.decompose()
    description = None
    if text(content):
        description = PHONE.sub("", EMAIL.sub("", content.html))
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=description)
    return ParseResult([job], complete=False)


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("#snippet--career")
    body = box.css_first("table tbody") if box else None
    if body is None:
        raise ParseError("no job table")
    jobs = {}
    for row in body.css("tr"):
        link = row.css_first("td a[href*='/kariera/']")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        cells = row.css("td")
        jobs[url] = ParsedJob(
            job_id(url), url, text(link),
            location_raw=(text(cells[1]) or None) if len(cells) > 1 else None,
            department=(text(cells[2]) or None) if len(cells) > 2 else None,
        )
    # the paginator shows only some numbers, so fill the gaps up to the highest one
    numbers = []
    for a in box.css("a.btn-paginator[data-page]"):
        value = a.attributes.get("data-page") or ""
        if value.isdigit():
            numbers.append(int(value))
    last = max(numbers, default=1)
    base = ctx.url.split("?")[0]
    next_urls = [(j.url, "detail") for j in jobs.values()]
    next_urls += [(f"{base}?page={n}", "page") for n in range(2, last + 1)
                  if f"{base}?page={n}" != ctx.url]
    return ParseResult(list(jobs.values()), complete=last == 1, next_urls=next_urls)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
