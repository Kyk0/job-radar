"""Schweizer Salinen (salz.ch) job list and job pages."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"^/(?:de|fr|en|it)/jobs/([^/]+)/?$")
EMAIL_OR_PHONE = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(?:\+41|\b0\d{2})[\d ()/.-]{7,}\d")
NO_JOBS = re.compile(r"(aucun|pas de) (poste|offre)s? (vacant|disponible|ouvert|à pourvoir)", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def description(main: LexborNode) -> str | None:
    box = main.css_first(".jobhead ~ .wrap")
    if box is None:
        raise ParseError("no job body")
    # the placeholder only says that the full text is on the application portal
    for node in box.css(".placeholder, .apply, form, script, style, a[href^='mailto:'], a[href^='tel:']"):
        node.decompose()
    # contact persons must never be returned
    for node in box.css("p, li, address"):
        if EMAIL_OR_PHONE.search(text(node)):
            node.decompose()
    return box.html if text(box) else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("main")
    title = text(main.css_first(".jobhead h1")) if main else ""
    if not title:
        raise ParseError("no job title")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=text(main.css_first(".jobhead .loc")) or None,
        description_html=description(main),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    section = tree.css_first("section.positions")
    box = tree.css_first("ul.joblist")
    if box is None:
        if section is not None and NO_JOBS.search(text(section)):
            return ParseResult([])
        raise ParseError("no job list")
    jobs = []
    for a in box.css("li a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.match(parts.path):
            continue
        title = text(a.css_first(".title"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs.append(ParsedJob(job_id(url), url, title, location_raw=text(a.css_first(".loc")) or None))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
