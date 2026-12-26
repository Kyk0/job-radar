"""Parser for the Bembé Parkett career site (bembe.de)."""
import html
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    # "stelle/<slug>" is one role offered at several locations; keep the prefix so ids cannot collide
    m = re.search(r"/karriere/stellenangebote/((?:stelle/)?[^/?#]+)/?(?:[?#]|$)", url)
    if not m or m.group(1) == "stelle":
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def list_title(value: str) -> str:
    # list cards may append a slogan ("– Der ...") that the job title lacks; other dash suffixes stay
    return re.sub(r"\s+[–—-]\s+(?:Der|Die|Das|Dein|Deine|Ihr|Ihre)\s.*$", "", value)


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    data = posting(tree)
    # JSON-LD holds the plain job title; the h1 may append a slogan in any wording
    title = " ".join(html.unescape(data.get("title") or "").split()) or text(tree.css_first("h1"))
    content = tree.css_first(".bembe-job-content")
    if not title or (content is None and not data):
        raise ParseError("not a job page")
    if content is not None:
        description = content.html
    else:
        description = data.get("description")

    place = data.get("jobLocation")
    address = place.get("address") if isinstance(place, dict) else None
    address = address if isinstance(address, dict) else {}
    location = text(tree.css_first(".bembe-job-header__meta .is-location")) or ", ".join(
        v for v in (address.get("addressLocality"), address.get("addressRegion")) if v)
    if re.fullmatch(r"\d+ Standorte", location):
        location = ""

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description,
        location_raw=location or None,
        country=address.get("addressCountry") or None,
        department=text(tree.css_first(".bembe-job-header__field")) or None,
        employment_type=text(tree.css_first(".bembe-job-header__meta .is-type")) or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first(".bembe-jobs-app")
    if box is None or box.css_first("article.bembe-job-card") is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for card in box.css("article.bembe-job-card"):
        link = card.css_first(".bembe-job-card__title a[href]")
        if link is None:  # the "speculative application" card has no title link
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        location = text(card.css_first(".is-location"))
        if re.fullmatch(r"\d+ Standorte", location):
            location = ""
        key = job_id(url)
        jobs[key] = ParsedJob(
            external_id=key, url=url, title=list_title(text(link)),
            location_raw=location or None,
            department=card.attributes.get("data-berufsfeld") or None,
            employment_type=text(card.css_first(".bembe-job-card__field")) or None,
        )
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
