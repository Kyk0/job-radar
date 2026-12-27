"""Parser for the KOMA Modular career pages."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+\d{3}[\s\xa0]*)?(?<!\d)\d{3}[\s\xa0]*\d{3}[\s\xa0]*\d{3}(?!\d)")
# Blocks of the job text that point to a contact person are dropped whole.
CONTACT = re.compile(r"kontaktní osob|kontaktujte|email hidden|mailto:|tel:", re.I)


def job_id(url: str) -> str:
    m = re.fullmatch(r"(?:/[a-z]{2})?/svet-koma/kariera/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(node: LexborNode) -> str | None:
    for block in node.css("p, li"):
        raw = block.html or ""
        if CONTACT.search(raw) or EMAIL.search(raw) or PHONE.search(text(block)):
            block.decompose()
    if not text(node):
        return None
    return PHONE.sub("", EMAIL.sub("", node.html or ""))


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.kariera-article")
    title = text(tree.css_first("h1"))
    if content is None or not title:
        raise ParseError("no job text or title")
    location = text(tree.css_first("p.small-textnote strong"))
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=location or None, description_html=description(content),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("#open-positions")
    if box is None:
        raise ParseError("no list of open positions")
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    jobs: dict[str, ParsedJob] = {}
    articles = box.css("article")
    for article in articles:
        link = article.css_first("h3 a[href]")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc.removeprefix("www.") != host:
            continue
        # The briefcase line is the kind of work (office or manual).
        icon = article.css_first("header i.fa-briefcase")
        kind = text(icon.parent) if icon else ""
        key = job_id(url)
        jobs[key] = ParsedJob(
            external_id=key, url=url, title=text(link),
            location_raw=text(article.css_first(".job-location")) or None,
            department=kind or None,
        )
    if articles and not jobs and not all(a.css_first("h3 a[href]") for a in articles):
        raise ParseError("job cards have changed")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
