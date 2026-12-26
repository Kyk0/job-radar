"""Parser for the Olpha (LV) career site."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/vacancies/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".breadcrumb-wrapper .post-vacancies.current-item"))
    main = tree.css_first("main")
    if not title or main is None:
        raise ParseError("not a vacancy page")

    # The advert is usually just an image; drop the apply box and keep any real text.
    for node in main.css(".colored-orange-promo, form, script, style, picture, img, noscript"):
        node.decompose()
    description = main.html if text(main) else None

    published = None
    for script in tree.css('script[type="application/ld+json"]'):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            published = parse_date(m.group(1))
            break

    job = ParsedJob(job_id(ctx.url), ctx.url, title,
                    description_html=description, published_at=published)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("section.vacancy-list div.open-vacancies")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = []
    for item in box.css("div.item"):
        link = item.css_first("a[href*='/vacancies/']")
        title = text(item.css_first("h3"))
        if link is None or not title:
            raise ParseError("vacancy item without link or title")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, title))
    # Links present but no recognised items means the markup changed.
    if not jobs and box.css_first("a[href*='/vacancies/']"):
        raise ParseError("unknown vacancy list markup")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
