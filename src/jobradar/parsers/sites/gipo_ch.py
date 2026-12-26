"""Parser for the career site of GIPO GISLER POWER AG (WordPress + Elementor)."""
import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/offene_stellen/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    data = posting(tree)
    title = text(tree.css_first(".elementor-location-single h1"))
    content = tree.css_first('[data-widget_type="theme-post-content.default"]')
    if not title or content is None:
        raise ParseError("no job title or job text")
    box = content.css_first(".elementor-widget-container") or content
    # the text ends with a contact section: drop it and everything after it
    body = re.split(r"<(?:h[1-6]|p|strong)\b[^>]*>(?:\s|<[^>]+>)*Kontakt\b", box.inner_html or "")[0]
    body = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "", body).strip()

    place = data.get("jobLocation")
    if isinstance(place, list):
        place = place[0] if place else None
    address = (place or {}).get("address") or {}
    # the site URL-encodes the locality, e.g. "%206462%20Seedorf"
    location = unquote(address.get("addressLocality") or "").strip()
    kind = data.get("employmentType")
    if isinstance(kind, list):
        kind = ", ".join(kind)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=body or None, location_raw=location or None,
        employment_type=kind or None, published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    grid = tree.css_first('[data-widget_type="loop-grid.post"]')
    if grid is None:
        raise ParseError("no job list")
    jobs = {}
    cards = grid.css(".e-loop-item.type-offene_stellen")
    for card in cards:
        a = card.css_first('a[href*="/offene_stellen/"]')
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        title = text(card.css_first('[data-widget_type="theme-post-title.default"]'))
        # the other heading reads "80 - 100%, Seedorf"
        info = text(card.css_first('[data-widget_type="heading.default"]'))
        workload, _, location = info.rpartition(",")
        jobs[url] = ParsedJob(job_id(url), url, title, location_raw=location.strip() or None,
                              employment_type=workload.strip() or None)
    if cards and not jobs:
        raise ParseError("job cards without job links")
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
