"""Parser for the HARIBO (US) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/career/job-opportunities/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w$,.])(?:\+?1[ .-]?)?(?:\(\d{3}\)\s?|\d{3}[ .-])\d{3}[ .-]\d{4}(?!\d)")
AMOUNT = r"\$\s?(\d[\d,]*(?:\.\d+)?)"
PAY = re.compile(
    r"(?:Pay|Salary|Wage|Rate)[^$]{0,60}" + AMOUNT + r"(?:\s*(?:-|–|—|to)\s*" + AMOUNT + r")?"
    r"(?:\s*(annually|per year|per annum|per hour|hourly|an hour|/\s?hour|/\s?hr))?", re.I)


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    slug = m.group(1)
    number = re.match(r"(\d+)(?:-|$)", slug)
    return number.group(1) if number else slug


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(description: str) -> dict:
    m = PAY.search(description)
    if not m:
        return {}
    low = float(m.group(1).replace(",", ""))
    high = float(m.group(2).replace(",", "")) if m.group(2) else low
    unit = (m.group(3) or "").lower()
    if "h" in unit:  # "per hour", "hourly", "/hr"
        period = "hour"
    elif unit or low >= 10000:
        period = "year"
    else:
        period = "hour"
    return {"salary_min": low, "salary_max": high, "salary_currency": "USD", "salary_period": period}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article#e-sfdescription")
    if article is None:
        raise ParseError("no job article")
    title = text(article.css_first("h1"))
    if not title:
        raise ParseError("no job title")
    # "Start: immediately in Rosemont, IL / United States"
    start = text(article.css_first(".m-section-text__date"))
    place = re.search(r"\bin\s+(.+)$", start)
    location = place.group(1).replace(" / ", ", ") if place else None
    body = article.css_first(".m-section-text__body .c-rich-text")
    description, plain = None, ""
    if body is not None and text(body):
        description = PHONE.sub("", EMAIL.sub("", body.html))
        plain = text(body)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=location, description_html=description,
        employment_type=text(article.css_first(".m-section-text__subline")) or None,
        **salary(plain),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".m-text-list .m-text-list__results")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    items = box.css(".m-text-list__item")
    for item in items:
        a = item.css_first("a.m-text-list__link[href]")
        if a is None:
            raise ParseError("job entry without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs[url] = ParsedJob(
            job_id(url), url, text(a),
            location_raw=text(item.css_first(".m-text-list__location")) or None)
    if not items and box.css_first("a[href]") is not None:
        raise ParseError("unknown job list markup")
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
