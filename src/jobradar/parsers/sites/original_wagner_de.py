"""Parser for the Wagner Pizza career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+\s*(@|\(at\)|\[at\])\s*[\w-]+\.\w+")
PHONE = re.compile(r"(\+49|\b0\d{2,5}\s*[/-])[\s\d/-]{4,}\d|\b(Tel\.|Telefon)")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/karriere/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def location(value: str) -> str | None:
    m = re.search(r"\b(?:am|an den) Standort(?:en)?\s+(.+)", value, re.I)
    return (m.group(1) if m else value).strip() or None


def employment(value: str) -> str | None:
    """Header line looks like 'Unbefristet, in Vollzeit – am Standort X'."""
    head = re.split(r"\s*[–—|-]?\s*\b(?:am|an den) Standort", value, flags=re.I)[0]
    if re.search(r"befristet|vollzeit|teilzeit|minijob|werkstudent|praktik", head, re.I):
        return head.strip(" ,–—-·")
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.job-offer")
    if article is None:
        raise ParseError("no job article")
    title = text(article.css_first("h1"))
    body = article.css_first(".job-offer__body")
    if not title or body is None:
        raise ParseError("no job title or text")
    # drop paragraphs that carry contact data
    for node in body.css("p, li"):
        value = node.text(separator=" ")
        if EMAIL.search(value) or PHONE.search(value):
            node.decompose()
    header = text(article.css_first(".job-offer__header .wagner-title__description"))
    has_location = re.search(r"Standort", header, re.I)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=body.html if text(body) else None,
        location_raw=location(header) if has_location else None,
        employment_type=employment(header),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    view = tree.css_first("div.view-jobs")
    if view is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    teasers = view.css("article.job-offer-teaser")
    for teaser in teasers:
        link = teaser.css_first(".job-offer-teaser__title a[href]")
        if link is None:
            raise ParseError("job teaser without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        title = text(link)
        if not title:
            raise ParseError("job teaser without title")
        jobs[url] = ParsedJob(
            job_id(url), url, title,
            location_raw=location(text(teaser.css_first(".job-offer-teaser__location"))),
        )
    # rows without the expected teaser markup mean a redesign, not an empty list
    if not teasers and view.css_first(".views-row, a[href*='/karriere/']"):
        raise ParseError("unknown job list markup")
    pages = [urljoin(ctx.url, a.attributes.get("href") or "") for a in view.css(".pager a[href]")]
    next_urls = [(url, "page") for url in dict.fromkeys(pages)]
    next_urls += [(url, "detail") for url in jobs]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
