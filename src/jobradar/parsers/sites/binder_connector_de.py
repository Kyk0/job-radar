"""Parser for the Franz Binder career site (TYPO3)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
# sections about the company, how to apply, and award logos
SKIP = ("joboffer__section--about", "joboffer__section--outro", "joboffer__section--seals")
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\bTel(?:\.|efon)|\+\d{2}[\d ()/–-]{6,}")


def clean(value) -> str:
    return " ".join((value or "").replace("\xad", "").split())


def job_id(url: str) -> str:
    # the full path below /de/, because equal slugs can exist in different categories
    path = urlsplit(url).path.strip("/")
    if not path:
        raise ParseError(f"no job id in {url}")
    return path.removeprefix("de/")


def posting(tree) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return {}


def description(tree) -> str:
    parts = []
    for section in tree.css("div.joboffer__section"):
        if any(c in (section.attributes.get("class") or "") for c in SKIP):
            continue
        for node in section.css(".intro__cta, .avbinder_contactperson, a[href^='mailto:'], a[href^='tel:'], script"):
            node.decompose()
        for node in section.css("p, li"):
            if CONTACT.search(node.text()):
                node.decompose()
        if clean(section.text()):
            parts.append(section.html)
    return "".join(parts)


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    data = posting(tree)
    if not data and tree.css_first("div.joboffer__section") is None:
        raise ParseError("not a job page")
    title = clean(data.get("title"))
    if not title:
        head = tree.css_first("title")
        title = clean(head.text() if head else "").removesuffix(" - Karriere bei binder")
    if not title:
        raise ParseError("no job title")
    place = data.get("jobLocation")
    if isinstance(place, list):
        place = place[0] if place else None
    address = (place or {}).get("address") or {}
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description(tree),
        location_raw=clean(address.get("addressLocality")) or None,
        country=clean(address.get("addressCountry")) or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.jobs__groups")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a.box--job[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        head = a.css_first(".box__headline")
        place = a.css_first(".job__location")
        location = clean(place.text() if place else "").removeprefix("Standort ")
        jobs[url] = ParsedJob(job_id(url), url, clean(head.text() if head else ""),
                              location_raw=location or None)
    counts = [clean(n.text()) for n in box.css(".jobcount__number")]
    expected = sum(int(c) for c in counts if c.isdigit()) if counts else None
    if expected and not jobs:
        raise ParseError("jobs are counted but none found")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs],
                       expected_count=expected, company_name="Franz Binder")
