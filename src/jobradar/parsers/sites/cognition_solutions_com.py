"""Parser for the Cognition Solutions career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str | None:
    parts = urlsplit(url)
    if (parts.hostname or "").removeprefix("www.") != "cognition-solutions.com":
        return None
    m = re.fullmatch(r"/Job/([^/]+)/?", parts.path, re.IGNORECASE)
    return m.group(1) if m else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.about_job_desc")
    title = text(tree.css_first(".job_main_title h1"))
    slug = job_id(ctx.url)
    if content is None or not title or not slug:
        raise ParseError("not a job page")
    location = re.sub(r"^Location\s*:\s*", "", text(tree.css_first("p.job_location")), flags=re.IGNORECASE)
    employment = text(tree.css_first(".job_icon_text p"))
    # the apply popup (with its form) is nested inside the job text
    for node in content.css(".apply_now_popup, form, script, style"):
        node.decompose()
    description = content.html if text(content) else None
    return ParseResult([ParsedJob(
        external_id=slug, url=ctx.url, title=title, description_html=description,
        location_raw=location or None, employment_type=employment or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    table = tree.css_first("tbody.getdata")
    if table is None:
        raise ParseError("no job table")
    jobs: dict[str, ParsedJob] = {}
    rows = table.css("tr")
    for row in rows:
        cells = row.css("td")
        link = row.css_first("a[href]")
        if link is None:
            continue
        if len(cells) < 6:
            raise ParseError("job table columns changed")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        slug = job_id(url)
        if not slug:
            continue
        # columns: ID, Opportunity, Function, Team, Location, Opportunity Type
        jobs[slug] = ParsedJob(
            external_id=slug, url=url, title=text(link),
            requisition_id=text(cells[0]) or None, department=text(cells[2]) or None,
            location_raw=text(cells[4]) or None, employment_type=text(cells[5]) or None,
        )
    found = re.search(r"(\d+)\s+openings?\s+found", text(tree.css_first(".forund-text")), re.IGNORECASE)
    expected = int(found.group(1)) if found else None
    # rows without usable links, while openings are claimed, mean the markup changed
    if not jobs and expected and not table.css("a[href]"):
        raise ParseError("openings claimed but no job links")
    return ParseResult(
        list(jobs.values()),
        next_urls=[(j.url, "detail") for j in jobs.values()],
        expected_count=expected,
    )
