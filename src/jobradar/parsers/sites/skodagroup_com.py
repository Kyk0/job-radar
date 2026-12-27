"""Parser for the Škoda Group career site (skodagroup.com/fi/urat)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/yksityiskohta/(\d+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"\+\d[\d ()-]{7,}\d|\b\d{3}[ \xa0]\d{3}[ \xa0]\d{3}\b")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first(".wysiwyg--position")
    title = text(box.css_first("h1")) if box else ""
    if not title:
        raise ParseError("no job block")
    parts = []
    node = box.child
    while node is not None:
        # skip the title and the company-wide benefits carousel
        if node.tag not in ("h1", "-text", "-comment") and not node.css_first(".benefits, .switcher"):
            if text(node):
                parts.append(node.html)
        node = node.next
    description = PHONE.sub("", EMAIL.sub("", "".join(parts)))

    table = {}
    for row in tree.css(".value-table__row"):
        key = text(row.css_first(".value-table__cell--title")).lower()
        value = row.css_first(".value-table__cell:not(.value-table__cell--title)")
        table[key] = text(value)

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        location_raw=table.get("workplace") or None,
        employment_type=table.get("contract type") or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    if tree.css_first(".career-filter") is None:
        raise ParseError("no job list")
    links = tree.css("a.career-link[href]")
    if not links and tree.css_first(".career-list__item") is not None:
        raise ParseError("job list without job links")

    jobs: dict[str, ParsedJob] = {}
    for a in links:
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.search(parts.path):
            continue
        title = text(a.css_first(".career-link__title"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=title,
            location_raw=text(a.css_first(".career-link__city")) or None,
            department=text(a.css_first(".career-link__field")) or None,
        )
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
