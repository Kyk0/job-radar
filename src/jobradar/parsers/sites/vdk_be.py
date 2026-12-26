"""Parser for the vdk bank (BE) career site (Drupal)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"^/nl/overzicht-vacatures/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<!\w)(?:\+32|0)(?:[ ./-]?\(?\d\)?){8,9}(?!\w)")


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    node = tree.css_first(".node--vacancy.node--full")
    title = text(tree.css_first("h1.c-hero__title"))
    if node is None or not title:
        raise ParseError("not a vacancy page")
    body = node.css_first(".field--name-body")
    description = None
    if body is not None:
        # contact details must never leave the parser
        description = PHONE.sub("", EMAIL.sub("", body.html))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description,
        location_raw=text(node.css_first(".field--name-field-location .field__item")) or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    views = tree.css(".view-jobs-mpleo")
    if not views:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    for view in views:
        for item in view.css(".node--type-vacancy"):
            a = item.css_first("h3 a[href]")
            if a is None:  # some teasers are rendered empty
                continue
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            parts = urlsplit(url)
            if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.match(parts.path):
                continue
            slug = job_id(url)
            if slug.startswith("spontane-sollicitatie"):  # open application, not a job
                continue
            jobs[slug] = ParsedJob(
                slug, url, text(a),
                location_raw=text(item.css_first(".field--name-field-location")) or None,
            )
    next_urls = [(urljoin(ctx.url, a.attributes.get("href") or ""), "page")
                 for view in views for a in view.css(".pager a[href]")]
    next_urls += [(j.url, "detail") for j in jobs.values()]
    return ParseResult(list(jobs.values()), next_urls=next_urls)
