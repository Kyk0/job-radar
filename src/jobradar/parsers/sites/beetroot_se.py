"""Parser for career.beetroot.co (Beetroot AB)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/job_opening/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def terms(card: LexborNode, selector: str) -> str | None:
    values = [text(n).rstrip(" ,") for n in card.css(selector)]
    return ", ".join(v for v in values if v) or None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("section.single-opening__main-content")
    title = text(tree.css_first("h1.single-opening__title"))
    if content is None or not title:
        raise ParseError("no job title or text")
    for node in content.css("form, script, style, a[href^='mailto:'], a[href^='tel:']"):
        node.decompose()
    description = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", content.html or "")
    published = None
    for script in tree.css("script[type='application/ld+json']"):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            published = parse_date(m.group(1))
            break
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=description,
        location_raw=text(tree.css_first(".single-opening__location")) or None,
        published_at=published,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".openings-archive__posts")
    if box is None:
        raise ParseError("no vacancy list")
    host = urlsplit(ctx.url).netloc
    jobs: dict[str, ParsedJob] = {}
    for card in box.css(".post-preview--opening"):
        link = card.css_first("a[href*='/job_opening/']")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc != host:
            continue
        jobs[url] = ParsedJob(
            job_id(url), url, text(card.css_first(".post-preview__title")),
            location_raw=terms(card, ".post-preview__locations .terms-list__item"),
            department=terms(card, ".post-preview__teams .terms-list__item"),
        )
    # the page shows only the first few cards; the rest load by script
    claimed = re.search(r"Offers you can't resist:\s*(\d+)",
                        text(tree.css_first(".jobs-hero__quantity")).replace("\u2019", "'"))
    expected = int(claimed.group(1)) if claimed else None
    if not jobs and expected != 0:
        raise ParseError("no job cards found")
    more = box.parent is not None and box.parent.css_first(".openings-archive__load-more-button") is not None
    complete = len(jobs) >= expected if expected is not None else not more
    return ParseResult(list(jobs.values()), complete=complete, expected_count=expected,
                       next_urls=[(url, "detail") for url in jobs])
