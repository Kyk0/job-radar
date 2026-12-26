"""Parser for kariera.heluz.cz (HELUZ cihlářský průmysl)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
PHONE = r"(?:\+\s?\d{3}\s*)?(?<!\d)\d{3}\s*\d{3}\s*\d{3}(?!\d)"
# adverts end with contact persons inside the job text, so whole such blocks are dropped
CONTACT = re.compile(
    rf"{EMAIL}|{PHONE}|\btel\s*[.:]|\b(?:Ing|Mgr|Bc)\.\s|kontaktujte|kontaktní osob|personální referent",
    re.I,
)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/cs/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def place(node: LexborNode | None) -> str | None:
    value = text(node)
    return None if value.lower() in ("", "nezadáno") else value


def description(box: LexborNode) -> str | None:
    for node in box.css("p, li, h1, h2, h3, h4, h5, h6, tr"):
        if CONTACT.search(text(node)):
            node.decompose()
    if not text(box):
        return None
    # contacts written outside of any block element
    return re.sub(rf"{EMAIL}|{PHONE}", "", box.html)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".section__job h2"))
    content = tree.css_first("div.section__text")
    if not title or content is None:
        raise ParseError("not a job page")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=place(tree.css_first(".section__job .section__place")),
        description_html=description(content),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#career-list")
    if box is None:
        raise ParseError("no job list")
    host = urlsplit(ctx.url).netloc
    jobs: dict[str, ParsedJob] = {}
    for a in box.css("a.jobs__item[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != host:
            continue
        title = text(a.css_first(".jobs__title"))
        if not title:
            raise ParseError(f"job without title: {url}")
        jobs[url] = ParsedJob(job_id(url), url, title,
                              location_raw=place(a.css_first(".jobs__place")))
    if not jobs and not box.css_first(".empty") and not box.css_first(".jobs__items"):
        raise ParseError("job list has unknown structure")
    pages = [urljoin(ctx.url, a.attributes.get("href") or "") for a in box.css(".xpager a[href]")]
    next_urls = [(url, "page") for url in dict.fromkeys(pages)]
    next_urls += [(url, "detail") for url in jobs]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
