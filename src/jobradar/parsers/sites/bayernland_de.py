"""Parser for the Bayernland (DE) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/stellenangebote/details/job/([^/?#]+)/?$")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def location(node: LexborNode | None) -> str | None:
    parts = [p.strip() for p in text(node).split(",")]
    return ", ".join(p for p in parts if p) or None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first(".tx-triebwerk-jobs .job-container")
    title = text(tree.css_first(".tx-triebwerk-jobs h1"))
    if box is None or not title:
        raise ParseError("no job text")
    # The contact block heading ("... für <city>") names the site; only the city is taken.
    place = None
    heading = text(tree.css_first(".contact-description h2"))
    m = re.search(r"\bfür\s+(.+)$", heading)
    if m:
        place = m.group(1).strip()
    for node in box.css("h1, a, img, script, style, i"):
        node.decompose()
    description = box.html if text(box) else None
    if description:
        description = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", description)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description, location_raw=place,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".tx-triebwerk-jobs .job-list-container")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for item in box.css(".job-item"):
        a = item.css_first(".job-title a[href]")
        if a is None:
            raise ParseError("job item without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        key = job_id(url)
        jobs[key] = ParsedJob(key, url, text(a),
                              location_raw=location(item.css_first(".job-location")))
    if not jobs and box.css_first("a[href*='/details/job/']"):
        raise ParseError("job links present but no job items")
    return ParseResult(list(jobs.values()),
                       next_urls=[(j.url, "detail") for j in jobs.values()])
