"""Parser for the BORSIG career site."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/stellenangebote-details/([^/?#]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+49|\b0\d{2,5})\s?[/-]\s?\d[\d\s/-]{4,}\d|\+49[\d\s()/-]{7,}\d")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def fact(root: LexborNode, selector: str, icon: str) -> str | None:
    """The facts are told apart only by their icon."""
    for item in root.css(selector):
        if item.css_first(f"i.{icon}"):
            return text(item) or None
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.cc_job_details")
    heading = box.css_first("h1") if box else None
    if heading is None:
        raise ParseError("no job on the page")
    body = heading.parent
    while body is not None and "cc_contentgroup" not in (body.attributes.get("class") or ""):
        body = body.parent
    if body is None:
        raise ParseError("no job text container")
    content = body.css_first("div.row_flex")
    description = None
    if content is not None:
        for link in content.css("a[href^='mailto:'], a[href^='tel:']"):
            link.decompose()
        if text(content):
            description = PHONE.sub("", EMAIL.sub("", content.html))
    facts = "div.cc_job_facts div.cc_button_grey, div.cc_job_facts div.cc_button_grey2"
    job_number = re.search(r"Job ID\s+([\w-]+)", fact(box, facts, "cc-basic-icon-qrcode-1") or "")
    published = None
    for small in box.css("small"):
        m = re.search(r"veröffentlicht am\s+(?:(\d{1,2})\.)?(\d{1,2})[./](\d{4})", text(small))
        if m:  # usually only month/year is given
            published = datetime(int(m[3]), int(m[2]), int(m[1] or 1), tzinfo=UTC)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=text(heading),
        description_html=description,
        location_raw=fact(box, facts, "cc-basic-icon-glyph-12"),
        department=fact(box, facts, "cc-basic-icon-glyph-9"),
        employment_type=fact(box, facts, "cc-basic-icon-clock-2"),
        requisition_id=job_number[1] if job_number else None,
        published_at=published,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    results = tree.css_first("#cc_job_results")
    if results is None:
        raise ParseError("no job list")
    count = re.search(r"(\d+)\s+Stellen?\b", text(results))
    expected = int(count[1]) if count else None
    jobs = {}
    host = urlsplit(ctx.url).netloc
    for a in tree.css("a.cc_jobs[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != host or not JOB_PATH.search(urlsplit(url).path):
            continue
        jobs[url] = ParsedJob(
            job_id(url), url, text(a.css_first("h2")),
            location_raw=fact(a, "span.cc_item", "cc-basic-icon-glyph-12"),
            department=fact(a, "span.cc_item", "cc-basic-icon-glyph-9"),
            employment_type=fact(a, "span.cc_item", "cc-basic-icon-clock-2"),
        )
    if not jobs and expected != 0:
        raise ParseError("no jobs found, but the page does not say there are none")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs],
                       expected_count=expected)
