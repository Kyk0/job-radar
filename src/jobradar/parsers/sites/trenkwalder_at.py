"""Parser for Trenkwalder Austria (at.trenkwalder.com/jobs)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date

VERSION = "1"

# Salesforce record ids; excludes /jobs/map and /jobs/bookmarked
JOB_PATH = re.compile(r"/jobs/([A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?)/?$")
EMPLOYMENT = re.compile(r"Vollzeit|Teilzeit|Geringfügig|Full[- ]?time|Part[- ]?time", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def scrub(html: str) -> str:
    """Drop contact emails and phone numbers that recruiters type into adverts."""
    html = re.sub(r"<a\b[^>]*href=[\"'](?:mailto|tel):.*?</a>", "", html, flags=re.S | re.I)
    html = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", html)
    return re.sub(r"(?:\+|\b00)\d[\d ()/-]{7,}\d|\b0\d{3}[\d ()/-]{5,}\d", "", html)


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("#job-search-content")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for title in box.css("h3 > a[href*='/jobs/']"):
        url = urljoin(ctx.url, title.attributes.get("href") or "")
        if not JOB_PATH.search(urlsplit(url).path):
            continue
        card = title.parent.parent
        fields = [text(p) for p in card.css("span > p")]
        department = card.css_first("span > p[class*='max-w']")
        date = re.search(r"\b\d{4}\.\d{2}\.\d{2}\b", text(card))
        jobs[job_id(url)] = ParsedJob(
            external_id=job_id(url), url=url, title=text(title),
            location_raw=(fields[0] or None) if fields else None,
            employment_type=next((f for f in fields[1:] if EMPLOYMENT.search(f)), None),
            department=text(department) or None,
            published_at=parse_date(date.group(0).replace(".", "-")) if date else None,
        )
    claimed = re.search(r"\d[\d\s.]*", text(box.css_first("#results")))
    total = int(re.sub(r"\D", "", claimed.group(0))) if claimed else None
    if not jobs and total != 0:
        raise ParseError("no job cards found")

    # pagination is rendered as buttons; the page count is in the embedded search state
    state = tree.css_first("script#__NEXT_DATA__")
    pages = re.search(r'"nbPages":(\d+)', state.text() if state else "")
    pages = int(pages.group(1)) if pages else None
    if pages is None and total is not None and jobs:
        pages = -(-total // 30)
    base = ctx.url.split("?")[0]
    next_urls = [(f"{base}?page={n}", "page") for n in range(2, (pages or 1) + 1)]
    next_urls += [(j.url, "detail") for j in jobs.values()]
    return ParseResult(list(jobs.values()), complete=(pages or 1) <= 1,
                       next_urls=next_urls, expected_count=total)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    script = tree.css_first("script#job-details-object")
    if script is None:
        raise ParseError("no job data")
    try:
        data = json.loads(script.text(), strict=False)
    except json.JSONDecodeError as e:
        raise ParseError(f"bad job data: {e}") from e
    place = data.get("jobLocation") or {}
    if isinstance(place, list):
        place = place[0] if place else {}
    address = place.get("address") or {}
    salary = data.get("baseSalary") or {}
    value = salary.get("value") or {}
    low = number(value.get("minValue") or value.get("value")) or None
    high = number(value.get("maxValue") or value.get("value")) or None
    details = [text(p) for p in tree.css("main li > p")]
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url,
        title=" ".join(str(data.get("title") or "").split()) or text(tree.css_first("main h1")),
        description_html=scrub(data.get("description") or "").strip(),
        location_raw=address.get("addressLocality") or None,
        country="AT" if address.get("addressCountry") in ("Österreich", "AT", "Austria") else None,
        employment_type=next((d for d in details if EMPLOYMENT.fullmatch(d.split(",")[0])), None),
        department=text(tree.css_first("main li > p > span.block")) or None,
        requisition_id=(data.get("identifier") or {}).get("value"),
        published_at=parse_date(data.get("datePosted")),
    )
    if low or high:
        job.salary_min, job.salary_max = low, high
        job.salary_currency = salary.get("currency")
        job.salary_period = (value.get("unitText") or "").lower() or None
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
