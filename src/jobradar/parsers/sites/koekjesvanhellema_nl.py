"""Parser for the career site of Hellema-Hallum."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# e-mail addresses and Dutch phone numbers
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(?<!\d)(?:\+31|0)(?:[\s().-]*\d){9}(?!\d)")


def job_id(url: str) -> str | None:
    m = re.fullmatch(r"/vacatures/([^/]+)/?", urlsplit(url).path)
    return m.group(1) if m else None


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def specs(value: str) -> tuple[str | None, str | None]:
    """Split '36 uur - Fulltime - Locatie: X' into (location, employment type)."""
    location, kinds = None, []
    for part in re.split(r"\s+[-–|]\s+", value):
        m = re.match(r"Locatie\s*:\s*(.+)", part, re.I)
        if m:
            location = m.group(1).strip()
        elif part.strip():
            kinds.append(part.strip())
    return location, " - ".join(kinds) or None


def job_posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return {}


def description(article: LexborNode) -> str | None:
    for node in article.css("form, .inline-form, .gform_wrapper, script, style, noscript, iframe"):
        node.decompose()
    # drop whole blocks that name a contact person or how to reach them
    for node in article.css("p, li, h2, h3, h4, h5, h6"):
        if CONTACT.search(text(node)) or node.css_first('a[href^="mailto:"], a[href^="tel:"]'):
            node.decompose()
    if not text(article):
        return None
    return CONTACT.sub("", article.inner_html).strip()


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.vacatures")
    slug = job_id(ctx.url)
    if article is None or slug is None:
        raise ParseError("no job text")
    data = job_posting(tree)
    title = text(tree.css_first(".page-header h1")) or str(data.get("title") or "").strip()
    if not title:
        raise ParseError("no job title")
    place = data.get("jobLocation")
    address = place.get("address") if isinstance(place, dict) else None
    location = address.get("addressLocality") if isinstance(address, dict) else None
    kind = data.get("employmentType")
    if isinstance(kind, list):
        kind = ", ".join(str(k) for k in kind)
    return ParseResult([ParsedJob(
        external_id=slug, url=ctx.url, title=title,
        description_html=description(article),
        location_raw=location or None,
        employment_type=kind or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("main .two-column-grid-left")
    if box is None:
        raise ParseError("no vacancy list")
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    jobs: dict[str, ParsedJob] = {}
    for item in box.css(".vacature-item"):
        link = item.css_first("a.vacature-item-title[href]")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        slug = job_id(url)
        if slug is None or urlsplit(url).netloc.removeprefix("www.") != host:
            continue
        if slug.startswith("open-sollicitatie"):  # an open application is not a job
            continue
        location, kind = specs(text(item.css_first(".vacature-item-specs")))
        jobs[slug] = ParsedJob(slug, url, text(link), location_raw=location, employment_type=kind)
    return ParseResult(list(jobs.values()), next_urls=[(j.url, "detail") for j in jobs.values()])
