"""BKS GmbH career site (bks.de)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
WORKPLACES = {"präsenz": "onsite", "vor ort": "onsite", "hybrid": "hybrid", "remote": "remote",
              "mobiles arbeiten": "hybrid", "homeoffice": "remote"}


def job_id(url: str) -> str:
    m = re.search(r"/jobs/[^/?#]+/(\d+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.jobs-detail")
    title = text(box.css_first("h1")) if box else ""
    if not title:
        raise ParseError("no job detail")
    facts = {}
    for key, icon in (("location", "location"), ("department", "business"), ("workplace", "work-place")):
        span = box.css_first(f"#jobs-sticky span.{icon}")
        # the value is the text next to the icon's wrapper div
        cell = span.parent.parent if span else None
        facts[key] = text(cell) or None
    content = box.css_first("div.pimcore_area_content div.container")
    description = content.html if content and text(content) else None
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=description,
        location_raw=facts["location"], department=facts["department"],
        workplace=WORKPLACES.get((facts["workplace"] or "").lower()),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    table = tree.css_first("#job-list-table")
    if table is None:
        raise ParseError("no job list")
    # all rows are in the page; the pager only hides them with JavaScript
    rows = table.css("div.job-ad")
    jobs = []
    skipped = 0
    for row in rows:
        link = row.css_first("a[href*='/jobs/']")
        if link is None:
            skipped += 1
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        title = text(row.css_first("div.fw-semibold"))
        # the speculative application is not an open position
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc or title.lower().startswith("initiativbewerbung"):
            skipped += 1
            continue
        # columns: company, title, location, department, button
        cols = row.css("div.row > div")
        jobs.append(ParsedJob(
            external_id=job_id(url), url=url, title=title,
            location_raw=(text(cols[2]) if len(cols) > 3 else "") or None,
            department=(text(cols[3]) if len(cols) > 3 else "") or None,
        ))
    hits = text(tree.css_first("#jobHitsCount"))
    total = int(hits) if hits.isdigit() else None
    if not rows and total != 0:
        raise ParseError("job list without rows")
    return ParseResult(
        jobs,
        complete=total is None or len(rows) >= total,
        next_urls=[(j.url, "detail") for j in jobs],
        company_name="BKS GmbH",
        expected_count=None if total is None else total - skipped,
    )
