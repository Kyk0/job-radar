"""Parser for jobs.clarebout.com (Drupal)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[\w%.\-]+", slug):
        raise ParseError(f"no job id in {url}")
    return slug


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        for item in data.get("@graph", [data]):
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.node--type-vacancy")
    if article is None:
        raise ParseError("no vacancy on page")
    data = posting(tree)
    title = text(article.css_first("h1")) or str(data.get("title") or "").strip()
    if not title:
        raise ParseError("no job title")
    # The job text is split over several fields; skip the generic intro and the location.
    skip = ("field--name-field-vacancy-location", "field--name-field-vacancy-detail-intro")
    parts = []
    for field in article.css(".node__content__inner > .field"):
        if not any(name in (field.attributes.get("class") or "") for name in skip):
            parts.append(field.html)
    places = [text(n) for n in article.css(".field--name-field-vacancy-location .field__item")]
    employment = data.get("employmentType")
    if isinstance(employment, list):
        employment = ", ".join(str(e) for e in employment)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(parts) or None,
        location_raw="; ".join(p for p in places if p) or None,
        employment_type=employment or None,
        published_at=parse_date(data.get("datePosted")),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    view = tree.css_first("div.view-vacancies")
    if view is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for a in view.css("a.vacancy-teaser--wrapper[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=text(a.css_first("h3")),
            location_raw=", ".join(text(n) for n in a.css(".locations .item")) or None,
            department=text(a.css_first(".specs .departments")) or None,
        )
    # Rows without any recognisable teaser mean the markup changed.
    if not jobs and view.css_first(".views-rows") and not view.css_first(".view-empty"):
        raise ParseError("vacancy list has rows but no jobs")
    pages = [urljoin(ctx.url, a.attributes.get("href") or "") for a in view.css("ul.pager a[href]")]
    next_urls = [(url, "page") for url in dict.fromkeys(pages)]
    next_urls += [(url, "detail") for url in jobs]
    complete = ctx.page_type == "listing" and not pages
    return ParseResult(list(jobs.values()), complete=complete, next_urls=next_urls)
