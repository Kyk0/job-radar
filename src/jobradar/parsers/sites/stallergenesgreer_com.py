"""Parser for the Stallergenes Greer career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<!\w)(?:\+\d{1,3}|0)[\s.()-]*\d(?:[\s.()-]*\d){7,11}(?!\w)")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/jobs/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def facts(box: LexborNode | None) -> dict:
    """Read category, type, contract and location; the filter link's query names each one."""
    found: dict[str, list[str]] = {}
    for a in box.css("a[href*='explore-job-opportunities?']") if box else []:
        key = urlsplit(a.attributes.get("href") or "").query.split("=")[0]
        if text(a):
            found.setdefault(key, []).append(text(a))
    joined = {k: ", ".join(v) for k, v in found.items()}
    kinds = [joined[k] for k in ("type", "type_contract") if k in joined]
    return {
        "department": joined.get("category"),
        "location_raw": joined.get("location"),
        "employment_type": ", ".join(kinds) or None,
    }


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    job = tree.css_first("div.node-job div.job")
    if job is None:
        raise ParseError("no job block")
    title = text(job.css_first("h1"))
    if not title:
        raise ParseError("no job title")
    parts = []
    for block in job.css("div.fields-block"):
        classes = (block.attributes.get("class") or "").split()
        # the company presentation and the facts list are not the job text
        if "indication" in classes or block.css_first(".field-name-field-stallergenes-description"):
            continue
        if text(block.css_first(".field")):
            parts.append(block.html)
    description = PHONE.sub("", EMAIL.sub("", "".join(parts)))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        **facts(job.css_first("div.indication")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)

    box = tree.css_first("div.jobs-wrapper")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    host = urlsplit(ctx.url).netloc
    for card in box.css("div.job"):
        a = card.css_first("h2 a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != host or "/jobs/" not in url:
            continue
        jobs.append(ParsedJob(job_id(url), url, text(a), **facts(card.css_first("ul.indication"))))

    pages = []
    for a in tree.css("ul.pager a[href], ul.pagination a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if "page=" in url and url != ctx.url and url not in pages:
            pages.append(url)

    total = re.search(r"Total jobs\s*:\s*(\d+)", text(tree.css_first(".filters-details")))
    expected = int(total.group(1)) if total else None
    complete = not pages and (expected is None or len(jobs) >= expected)
    next_urls = [(j.url, "detail") for j in jobs] + [(u, "page") for u in pages]
    return ParseResult(jobs, complete=complete, next_urls=next_urls, expected_count=expected)
