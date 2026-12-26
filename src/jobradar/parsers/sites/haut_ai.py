"""Parser for the Haut.AI career site (Webflow CMS)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def job_id(url: str) -> str:
    m = re.fullmatch(r"/careers/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("section.head div.w-richtext")
    data = job_posting(tree)
    title = text(tree.css_first("section.head h1")) or str(data.get("title") or "").strip()
    if content is None or not title:
        raise ParseError("no job text or title")
    # "Location: X" is followed by <br> inside the first paragraph
    found = re.search(r"Location:\s*(?:</strong>|</b>)?\s*([^<]+)", content.html or "")
    location = " ".join(LexborHTMLParser(found.group(1)).text().split()) if found else ""
    if not location:
        place = data.get("jobLocation")
        address = place.get("address") if isinstance(place, dict) else None
        if isinstance(address, dict):
            parts = (address.get("addressLocality"), address.get("addressCountry"))
            location = ", ".join(p for p in parts if p)
    employment = data.get("employmentType")
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=EMAIL.sub("[email]", content.html or "") if text(content) else "",
        location_raw=location or None,
        workplace="remote" if location.lower() == "remote" else None,
        employment_type=employment if isinstance(employment, str) else None,
        published_at=parse_date(data.get("datePosted")),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    boxes = tree.css("div.w-dyn-list")
    if not boxes:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    for box in boxes:
        for item in box.css("div.w-dyn-item"):
            link = item.css_first("a[href*='/careers/']")
            if link is None:
                raise ParseError("list item without job link")
            url = urljoin(ctx.url, link.attributes.get("href") or "")
            title = text(item.css_first("h3"))
            if not title:
                raise ParseError(f"no title for {url}")
            jobs[url] = ParsedJob(job_id(url), url, title)
    if not jobs and tree.css_first("div.w-dyn-list div.w-dyn-empty") is None:
        raise ParseError("vacancy list has neither jobs nor an empty notice")
    pages = [(urljoin(ctx.url, a.attributes.get("href") or ""), "page")
             for a in tree.css("a.w-pagination-next[href]")]
    next_urls = [(url, "detail") for url in jobs] + pages
    return ParseResult(list(jobs.values()), complete=not pages and ctx.page_type == "listing",
                       next_urls=next_urls)
