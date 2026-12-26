"""Parser for the TIGER Coatings (AT) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/job-detail/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+(?:@|\s?\(at\)\s?)[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+|\b00)\d{2}[\d ()/.-]{6,}\d")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"not a job address: {url}")
    slug = m.group(1)
    # the trailing number is the portal's job number; it survives a change of title
    number = re.search(r"-(\d+)$", slug)
    return number.group(1) if number else slug


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    external_id = job_id(ctx.url)
    content = tree.css_first("div.tx-tiger-jobs div.single-job")
    title = text(tree.css_first("h1"))
    if content is None or not title:
        raise ParseError("no job text or title")
    location = text(tree.css_first(".sub-header-wrapper .job-location")) or None
    # drop benefit icons, then the block with the contact person and the buttons
    for node in content.css(".job-benefits"):
        node.decompose()
    for row in content.css("div.row"):
        if row.css_first(".contact-info") or row.css_first("a.btn"):
            row.decompose()
            break
    for node in content.css(".contact-info, a[href^='mailto:'], a[href^='tel:'], a[data-mailto-token]"):
        node.decompose()
    description = None
    if text(content):
        description = PHONE.sub("", EMAIL.sub("", content.html))
    job = ParsedJob(external_id, ctx.url, title, location_raw=location,
                    description_html=description)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.tx-tiger-jobs #job-list")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for a in box.css("a[href*='/job-detail/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".job-title"))
        if not title:
            raise ParseError(f"job without title: {url}")
        external_id = job_id(url)
        jobs[external_id] = ParsedJob(external_id, url, title,
                                      location_raw=text(a.css_first(".job-location")) or None)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
