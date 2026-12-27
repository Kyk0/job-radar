"""Parser for the Škoda JS career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# e-mail address or Czech/Slovak phone number
CONTACT = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.-]+|(?:\+|\b00)42[01](?:\s?\d{3}){3}|\b[2-9]\d{2}\s\d{3}\s\d{3}\b"
)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.netloc not in ("www.skoda-js.cz", "skoda-js.cz"):
        return None
    m = re.fullmatch(r"/jobs/([^/]+)/?", parts.path)
    return m.group(1) if m else None


def description(tree: LexborHTMLParser) -> str:
    blocks = []
    # intro text and the left column; the right column holds promo cards
    for node in tree.css("section.section div.lead, section.section div.row > div.col-md-7"):
        for junk in node.css("script, style, iframe, blockquote, form, img"):
            junk.decompose()
        for part in node.css("p, li"):
            if CONTACT.search(text(part)) or part.css_first("a[href^='mailto:'], a[href^='tel:']"):
                part.decompose()
        if text(node):
            # the lead is bare text, so mask anything left outside p/li
            blocks.append(CONTACT.sub("", node.html or ""))
    return "".join(blocks)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    slug = job_id(ctx.url)
    title = text(tree.css_first("div.content h1"))
    if not slug or not title:
        raise ParseError("not a job page")
    if tree.css_first("div.content div.lead, div.content div.col-md-7") is None:
        raise ParseError("no job text")
    department = None
    for crumb in tree.css("ol.breadcrumb a[href*='/kariera/']"):
        m = re.match(r"Volné pozice\s*[–-]\s*(.+)", text(crumb))
        if m:
            department = m.group(1)
    location = text(tree.css_first("div.content ul.list-params li strong"))
    return ParseResult([ParsedJob(
        external_id=slug, url=ctx.url, title=title,
        description_html=description(tree) or None,
        location_raw=location or None, department=department,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#jobs-list")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for item in box.css(".career__item"):
        a = item.css_first("a.career__link")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        slug = job_id(url)
        title = text(a)
        if slug and title:
            location = text(item.css_first("div.ml-md-auto span.text-sm"))
            jobs[slug] = ParsedJob(slug, url, title, location_raw=location or None)
    if not jobs and box.css_first("a[href*='/jobs/']"):
        raise ParseError("job list markup changed")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
