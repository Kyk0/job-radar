import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_URL = re.compile(r"/kariera/(\d+)-[^/?#]+/?$")
EMPLOYMENT = re.compile(r"úvazek|brigád|stáž|dohod|DPP|DPČ|IČO|full.?time|part.?time", re.I)
# The selection process section names recruiters and managers, so it is cut out.
PROCESS = re.compile(r"jak (probíhá|bude probíhat)|výběrk|výběrov[éý]|^\W*VŘ|(hiring|selection|recruitment) process", re.I)
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\+420|\bz HR\b|\bz náboru\b")


def text(node) -> str:
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_URL.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def is_heading(node) -> bool:
    if node.tag in ("h1", "h2", "h3", "h4"):
        return True
    strong = node.css_first("strong")  # some adverts use a bold paragraph as a heading
    return node.tag == "p" and strong is not None and text(strong) == text(node) != ""


def clean(source: str) -> str:
    root = LexborHTMLParser(source).body
    out, skipping = [], False
    for node in list(root.iter()):
        if is_heading(node) and len(text(node)) < 100:
            skipping = bool(PROCESS.search(text(node)))
        if skipping:
            continue
        for item in node.css("li, p"):
            if CONTACT.search(item.text()):
                item.decompose()
        if not CONTACT.search(node.text()) and text(node):
            out.append(node.html)
    return "\n".join(out)


def posting(tree) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        for item in data.get("@graph", [data]):
            if item.get("@type") == "JobPosting":
                return item
    return {}


def detail(tree, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("main h1"))
    if not title:
        raise ParseError("no job title")
    data = posting(tree)
    source = data.get("description") or "".join(n.inner_html for n in tree.css("main div[class*='space-y-h2']"))
    if not source:
        raise ParseError("no job text")
    spans = [text(s) for s in tree.css("main h1 ~ div span")]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=clean(source),
        location_raw=text(tree.css_first("main h1 ~ p.text-complement")) or None,
        employment_type=next((s for s in spans if EMPLOYMENT.search(s)), None),
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    # The job cards are siblings of the filter block, not inside it.
    box = tree.css_first("main .entry-content")
    if box is None or box.css_first(".search-and-filter-jobs-container") is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        heading = a.css_first("h2, h3")
        if not JOB_URL.search(url) or heading is None:
            continue
        parts = [p.strip() for p in text(a.css_first("p")).split("•")]
        jobs[url] = ParsedJob(
            job_id(url), url, text(heading),
            location_raw=text(a.css_first("span.text-complement")) or None,
            employment_type=next((p for p in parts if EMPLOYMENT.search(p)), None),
        )
    if not jobs and not re.match(r"(0|žádn)", text(tree.css_first("main h1")), re.I):
        raise ParseError("job list has no recognised jobs")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
