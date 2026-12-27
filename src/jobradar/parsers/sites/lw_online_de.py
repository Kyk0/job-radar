import re
from urllib.parse import urljoin, urlsplit

from dateutil import parser as dateparser
from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParsedJob, ParseContext, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/karriere/stellenangebote/.*job-(\d+)/?$")
# speculative applications are listed like jobs but are not open positions
SPECULATIVE = re.compile(r"initiativ\s*-?\s*bewerbung", re.I)
TYPES = {"FULL_TIME": "Vollzeit", "PART_TIME": "Teilzeit"}


def clean(node) -> str | None:
    if node is None:
        return None
    text = node.text().replace("\xad", "")
    return " ".join(text.split()) or None


def date(value):
    try:
        return dateparser.isoparse(value) if value else None
    except ValueError:
        return None


def parse_list(tree, ctx: ParseContext) -> ParseResult:
    views = tree.css("div.news-list-view")
    if not views:
        raise ParseError("job list container not found")
    jobs: dict[str, ParsedJob] = {}
    pages: list[str] = []
    host = urlsplit(ctx.url).netloc
    for view in views:
        heading = clean(view.css_first(".job-articles b"))
        if heading == "Stellenbezeichnung":
            heading = None
        # the column header says whether the third column is workload or start date
        has_workload = "Umfang" in (clean(view.css_first(".job-articles")) or "")
        for item in view.css("div.jobs.article"):
            link = item.css_first("a[href]")
            if link is None:
                continue
            url = urljoin(ctx.url, link.attributes.get("href") or "")
            parts = urlsplit(url)
            match = JOB_PATH.search(parts.path)
            title = clean(item.css_first(".headline")) or clean(link)
            if parts.netloc != host or not match or not title or SPECULATIVE.search(title):
                continue
            columns = item.css("div.row.job > div")
            time = item.css_first("time[datetime]")
            jobs[match[1]] = ParsedJob(
                external_id=match[1],
                url=url,
                title=title,
                location_raw=clean(columns[1]) if len(columns) > 1 else None,
                department=heading,
                employment_type=clean(columns[2]) if has_workload and len(columns) > 2 else None,
                published_at=date(time.attributes.get("datetime")) if time else None,
            )
        for link in view.css(".page-navigation a[href]"):
            url = urljoin(ctx.url, link.attributes.get("href") or "")
            if urlsplit(url).netloc == host and url != ctx.url and url not in pages:
                pages.append(url)
    next_urls = [(job.url, "detail") for job in jobs.values()]
    next_urls += [(url, "page") for url in pages]
    return ParseResult(jobs=list(jobs.values()), complete=not pages, next_urls=next_urls)


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    match = JOB_PATH.search(urlsplit(ctx.url).path)
    posting = tree.css_first('[itemtype$="schema.org/JobPosting"]')
    if not match or posting is None:
        raise ParseError("job advert not found")
    title = clean(posting.css_first('[itemprop="headline"]'))
    if not title:
        raise ParseError("job title not found")
    description = "".join(node.html for node in posting.css(".headertext .teaser, div.facts"))
    published = clean(posting.css_first('[itemprop="datePosted"]'))
    employment = clean(posting.css_first('[itemprop="employmentType"]'))
    return ParseResult(jobs=[ParsedJob(
        external_id=match[1],
        url=ctx.url,
        title=title,
        description_html=description or None,
        location_raw=clean(posting.css_first('[itemprop="addressLocality"]')),
        employment_type=TYPES.get(employment, employment),
        published_at=date(published),
    )])


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", errors="replace"))
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
