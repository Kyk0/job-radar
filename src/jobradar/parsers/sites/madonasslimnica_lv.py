"""Parser for the vacancies of Madona hospital (madonasslimnica.lv)."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str | None:
    """Jobs have two URL forms: ?lbu=<number> or /vakances/<slug>."""
    parts = urlsplit(url)
    lbu = parse_qs(parts.query).get("lbu")
    if lbu and parts.path.rstrip("/") == "/vakances":
        return lbu[0]
    m = re.fullmatch(r"/vakances/([^/]+)/?", parts.path)
    return m.group(1) if m else None


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def date(node: LexborNode | None):
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", text(node))
    return parse_date(f"{m[3]}-{m[2]}-{m[1]}") if m else None


def decode(body: bytes) -> str:
    # the site declares windows-1257
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("cp1257", errors="replace")


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("#printet")
    ident = job_id(ctx.url)
    if box is None or ident is None:
        raise ParseError("not a job page")
    title_node = box.css_first(".atvertsv")
    title = text(title_node)
    if not title:
        raise ParseError("no job title")
    published = date(box.css_first(".blog_datums"))
    for node in box.css(".atvertsv, .blog_datums, script, style, form"):
        node.decompose()
    description = None
    if text(box):  # image-only adverts have no text
        for node in box.css("img, hr"):
            node.decompose()
        description = box.html
    job = ParsedJob(ident, ctx.url, title, description_html=description, published_at=published)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(decode(body))
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#public_forum")
    if box is None or box.css_first("#printet") is not None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    for item in box.css(".newsitem"):
        link = item.css_first("h4 a[href]")
        if link is None:
            raise ParseError("list item without a link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        ident = job_id(url)
        if ident is None:
            raise ParseError(f"no job id in {url}")
        jobs[ident] = ParsedJob(ident, url, text(link),
                                published_at=date(item.css_first(".blog-layout-post__detail-list")))
    # items without the expected markup would otherwise look like "no jobs"
    if not jobs and box.css_first("a[href*='lbu='], a[href*='/vakances/']") is not None:
        raise ParseError("job links found but no list items")
    pages = []
    # pager, if any; the yearly archive (?gads=) is left out on purpose
    for a in box.css(".tematu_saraksts a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).path == "/vakances" and job_id(url) is None and "gads=" not in url:
            if url != ctx.url and url not in pages:
                pages.append(url)
    next_urls = [(j.url, "detail") for j in jobs.values()] + [(u, "page") for u in pages]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
