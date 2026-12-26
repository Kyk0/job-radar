"""Parser for the career pages of Adamov Machine Works (kba-grafitec.cz)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"^/kariera/([^/]+)/?$")
CONTACT = re.compile(r"@|\+420[\s\d]{9,}|\b\d{3}[ \xa0]\d{3}[ \xa0]\d{3}\b|[Kk]ontaktní osob")


def job_id(url: str) -> str | None:
    m = JOB_PATH.match(urlsplit(url).path)
    return m.group(1) if m else None


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = next((h.parent for h in tree.css("h2") if "nabízené pozice" in text(h).lower()), None)
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a[href]"):
        url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
        slug = job_id(url)
        title = text(a)
        if slug and title and urlsplit(url).netloc == urlsplit(ctx.url).netloc:
            jobs.setdefault(slug, ParsedJob(external_id=slug, url=url, title=title))
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def published(tree: LexborHTMLParser):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            graph = json.loads(script.text()).get("@graph", [])
        except (ValueError, AttributeError):
            continue
        for item in graph:
            if isinstance(item, dict) and item.get("@type") == "WebPage":
                return parse_date(item.get("datePublished"))
    return None


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    slug = job_id(ctx.url)
    content = tree.css_first("div.left-col.text-box-left")
    if not slug or content is None:
        raise ParseError("not a job page")
    title = text(tree.css_first(".jumbo-row h1"))
    if not title:  # some job pages have no h1
        meta = tree.css_first('meta[property="og:title"]')
        title = (meta.attributes.get("content") or "").rsplit("|", 1)[0].strip() if meta else ""
    if not title:
        raise ParseError("no job title")
    for node in content.css("script, style, form, img, .blue-button-kariera"):
        node.decompose()
    for node in content.css("p, li"):
        if CONTACT.search(node.text()):
            node.decompose()
    # an image-only advert leaves nothing but blank paragraphs
    description = content.inner_html.strip() if text(content) else None
    job = ParsedJob(external_id=slug, url=ctx.url, title=title,
                    description_html=description, published_at=published(tree))
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    return detail(tree, ctx) if ctx.page_type == "detail" else listing(tree, ctx)
