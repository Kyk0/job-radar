"""Parser for the Playrix career site (AI category)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"^/job/open/[^/]+/([^/]+)/?$")


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(page: LexborNode) -> str:
    parts = []
    for block in page.css("div.job-single-page__text"):
        # skip the company boilerplate, the share buttons and empty unnamed blocks
        kind = block.attributes.get("class") or ""
        if "__text--" not in kind or "--disclaimer" in kind or block.css_first(".share"):
            continue
        if not text(block):
            continue
        heading = block.prev
        while heading is not None and heading.tag in ("-text", "-comment"):
            heading = heading.prev
        if heading is not None and heading.tag == "h2":
            parts.append(heading.html)
        parts.append(block.html)
    return "".join(parts)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    page = tree.css_first("div.job-single-page")
    if page is None:
        raise ParseError("no job page")
    title = text(page.css_first(".job-vacancy h2.header-block__header")) or (
        page.attributes.get("data-job-name") or "").strip()
    if not title:
        raise ParseError("no job title")
    crumbs = page.css(".breadcrumbs a.breadcrumbs__link")
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description(page),
        location_raw=text(page.css_first(".job-single-page__text--work-format")) or None,
        department=text(crumbs[-1]) if len(crumbs) > 1 else None,
        requisition_id=page.attributes.get("data-job-id") or None,
        updated_at=parse_date(page.attributes.get("data-job-updated")),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("div.job-list")
    if box is None:
        raise ParseError("no job list")
    active = box.css_first(".tags-list__item--active")
    count = text(active.css_first(".tags-list__count")) if active else ""
    expected = int(count) if count.isdigit() else None

    jobs = {}
    for section in box.css("div.jobs-card__section"):
        department = text(section.css_first(".jobs-card__section-name")) or None
        for a in section.css("a.jobs-card__card[href]"):
            url = urljoin(urljoin(ctx.url, "/"), a.attributes.get("href") or "")
            parts = urlsplit(url)
            if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.match(parts.path):
                continue
            title = text(a.css_first(".jobs-card__name"))
            if not title:
                raise ParseError(f"no title for {url}")
            jobs[url] = ParsedJob(job_id(url), url, title, department=department)

    if not box.css_first("a.jobs-card__card"):
        # a category without openings shows its tag with no counter
        if active is None or expected:
            raise ParseError("no job cards")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found], expected_count=expected)
