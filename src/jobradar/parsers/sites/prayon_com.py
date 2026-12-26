"""Parser for the Prayon (BE) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# e-mail addresses, international (+..) and Belgian/French (0x xx xx xx) phone numbers
CONTACT = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|\+\d[\d\s()./-]{7,}\d"
    r"|\b0\d{1,3}[\s./-]\d{2,3}(?:[\s./-]?\d{2}){2}\b"
)


def job_id(url: str) -> str:
    m = re.search(r"/jobs/([^/]+)/?$", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(node: LexborNode) -> str | None:
    for junk in node.css("script, style, form, img, iframe"):
        junk.decompose()
    # drop whole blocks with contact data, so the contact person's name goes too
    for block in node.css("p, li"):
        if CONTACT.search(text(block)) or block.css_first("a[href^='mailto:'], a[href^='tel:']"):
            block.decompose()
    if not text(node):
        return None
    return CONTACT.sub("", node.html or "")


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", errors="replace"))
    if ctx.page_type == "detail":
        title = text(tree.css_first("h1.hero__title"))
        content = tree.css_first("#description .wysiwyg")
        if not title or content is None:
            raise ParseError("no job title or job text")
        return ParseResult([ParsedJob(
            external_id=job_id(ctx.url), url=ctx.url, title=title,
            location_raw=text(tree.css_first(".hero .location__label")) or None,
            description_html=description(content),
        )], complete=False)

    # "Related Jobs" on job pages uses the same list class, hence the #jobs scope
    box = tree.css_first("#jobs ul.job-listing")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for item in box.css("li.job-listing__item"):
        a = item.css_first("a[href]")
        title = text(item.css_first(".job-listing__entry__title"))
        if a is None or not title:
            raise ParseError("job entry without link or title")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, title,
                              location_raw=text(item.css_first(".category")) or None))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
