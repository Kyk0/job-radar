"""Parser for the Škoda Auto (CZ) career site, skoda-career.com."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/job-detail/(\d+)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+\d{3}(?:[ \u00a0.-]?\d{3}){3}")


def job_id(url: str) -> str:
    m = JOB_PATH.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def field_of(anchor: LexborNode) -> str | None:
    """The professional field is only in the analytics attribute, under 'brand'."""
    try:
        data = json.loads(anchor.attributes.get("data-ecommerce") or "")
        return data["products"][0]["brand"] or None
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1.detail-header__title"))
    content = tree.css_first("div.detail__richtext")
    if not title or content is None:
        raise ParseError("no job title or text")
    places = [text(n) for n in tree.css(".detail-header__location .label")]
    tags = {"categories": [], "fields": []}
    for a in tree.css(".detail-header__tags a.tag"):
        href = a.attributes.get("href") or ""
        for key, values in tags.items():
            if key in href:
                values.append(text(a))
    description = None
    if text(content):  # an image-only advert stays empty
        description = PHONE.sub("", EMAIL.sub("", content.html))
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description,
        location_raw=", ".join(p for p in places if p) or None,
        department=", ".join(tags["fields"]) or None,
        employment_type=", ".join(tags["categories"]) or None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    wrappers = tree.css("div.l-jobs-list div.jobs-list__wrapper")
    if not wrappers:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}  # the tabs repeat the same jobs
    for wrapper in wrappers:
        for a in wrapper.css("a.jobs-list__position"):
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            key = job_id(url)
            title = text(a.css_first(".jobs-list__name"))
            if not title:
                raise ParseError(f"no title for job {key}")
            jobs.setdefault(key, ParsedJob(
                external_id=key, url=url, title=title,
                location_raw=text(a.css_first(".jobs-list__location")) or None,
                department=field_of(a),
                employment_type=text(a.css_first(".jobs-list__category")) or None,
            ))
    found = list(jobs.values())
    # The home page shows only the latest jobs, so it is never the full set.
    return ParseResult(found, complete=False, next_urls=[(j.url, "detail") for j in found])
