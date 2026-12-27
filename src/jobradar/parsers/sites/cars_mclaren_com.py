"""Parser for McLaren Automotive careers (careers.mclaren.com)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def text(node: LexborNode | None) -> str:
    # no separator: the site wraps "McL" of "McLaren" in its own span
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"[?&]position=(\d+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    sheet = tree.css_first("[class*='_positionSheet']")
    heading = sheet.css_first("h1[class*='_positionTitle']") if sheet else None
    if heading is None:
        raise ParseError("no job sheet")
    department = text(heading.css_first("[class*='_secondaryHeading']")) or None
    for span in heading.css("[class*='_secondaryHeading']"):
        span.decompose()
    parts = []
    for section in sheet.css("[class*='_mainTextBlock'] section"):
        label = text(section.css_first("[class*='_eyebrowTitle']"))
        if label.lower().startswith("who are we"):  # company text, same on every job
            continue
        body = section.css_first("[class*='_bodyMarkdown']")
        if body is not None and text(body):
            parts.append(section.html)
    info = [text(n) for n in sheet.css("[class*='_positionInfoWrapper'] > span")]
    location = info[0] if info else None
    # second line: "Full Time, Permanent, <working hours>"
    terms = [t.strip() for t in info[1].split(",")] if len(info) > 1 else []
    kinds = [t for t in terms if re.search(r"(?i)\b(time|permanent|contract|temporary|placement|intern)", t)
             and not re.search(r"\d", t)]
    ref = re.search(r"Ref\s*#\s*(\w+)", text(sheet.css_first("[class*='_refText']")))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=text(heading),
        description_html="".join(parts) or None, location_raw=location or None,
        department=department, employment_type=", ".join(kinds) or None,
        requisition_id=ref.group(1) if ref else None,
        published_at=parse_date(text(sheet.css_first("[class*='_postedDate']"))),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("section[class*='VacanciesSection'], section[class*='positionsSection']")
    if box is None:
        raise ParseError("no vacancy list")
    count = re.search(r"(\d+)\s+open(?:ed)?\s+positions?", text(box), re.I)
    expected = int(count.group(1)) if count else None
    jobs = {}
    for a in box.css("a[href*='position=']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        key = job_id(url)  # the carousel repeats every card
        location = text(a.css_first("span[class*='_subHeading']")).replace(" · ", ", ")
        jobs[key] = ParsedJob(key, url, text(a.css_first("h2")), location_raw=location or None)
    if not jobs and expected != 0:
        raise ParseError("no job cards, and the page does not say there are none")
    next_urls = [(j.url, "detail") for j in jobs.values()]
    # the home page shows only a selection; /positions is the full list (rest behind "Load more")
    if ctx.page_type == "listing" and urlsplit(ctx.url).path.rstrip("/") != "/positions":
        next_urls.append((urljoin(ctx.url, "/positions"), "page"))
    return ParseResult(list(jobs.values()), complete=expected is not None and len(jobs) >= expected,
                       next_urls=next_urls, expected_count=expected)
