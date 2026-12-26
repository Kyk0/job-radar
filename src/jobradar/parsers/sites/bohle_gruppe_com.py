"""Parser for karriere.bohle-gruppe.com (Ernst Bohle GmbH)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"(?:/en)?/jobs/([^/:]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def meta_values(node) -> list[str]:
    return [text(n) for n in node.css(".job__meta")] if node else []


def posting(tree) -> dict:
    for node in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    data = posting(tree)
    title = text(tree.css_first("main h1"))
    # A list page also has an h1, so require the job header or the JobPosting data
    if not title or not (data or tree.css_first("main .job__meta")) or tree.css_first(".jobs-listing"):
        raise ParseError("not a job page")

    # The intro is only in the JSON-LD; the rest is in the page's text blocks
    parts = [data.get("description") or ""]
    for section in tree.css("main section.layout-columns"):
        # skip the application box, form and contact person
        if section.css_first(".block-box, .block-contact-form, .block-person") or not section.css_first(".block-text"):
            continue
        for block in section.css(".block-heading, .block-text"):
            parts.append(block.html)
    description = EMAIL.sub("", "".join(parts))

    meta = meta_values(tree.css_first("main .job__meta__container"))
    place = data.get("jobLocation") or {}
    if isinstance(place, list):
        place = place[0] if place else {}
    address = place.get("address") or {}
    location = meta[1] if len(meta) == 3 else address.get("addressLocality")
    kind = data.get("employmentType")
    if isinstance(kind, list):
        kind = ", ".join(kind)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        location_raw=location or None,
        country=address.get("addressCountry") or None,
        department=meta[0] if len(meta) == 3 else None,
        employment_type=kind or None,
        published_at=parse_date(data.get("datePosted")),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first(".jobs-listing__items")
    count = re.search(r"\d+", text(tree.css_first(".jobs-listing__count")))
    expected = int(count.group()) if count else None
    if box is None:
        raise ParseError("no job list")

    jobs = {}
    for a in box.css("a.jobs-listing__item__link[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        meta = meta_values(a)
        full = len(meta) == 3
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url,
            title=text(a.css_first(".jobs-listing__item__title")),
            department=meta[0] if full else None,
            location_raw=meta[1] if full else None,
        )
    if not jobs and expected:
        raise ParseError("job count shown but no jobs found")

    pages = []
    for a in tree.css(".jobs-listing__pagination a[href]"):
        href = a.attributes.get("href") or ""
        url = urljoin(ctx.url, href)
        if href and url != ctx.url and re.search(r"/jobs/page:\d+$", url) and url not in pages:
            pages.append(url)
    next_urls = [(u, "page") for u in pages] + [(u, "detail") for u in jobs]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls,
                       expected_count=expected)
