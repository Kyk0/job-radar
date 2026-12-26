"""Parser for the job portal of Cusanus Trägergesellschaft Trier."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
# The site uses this template name where no real facility is set.
PLACEHOLDER = "Stellenvorlage-Gesellschaft"


def job_id(url: str) -> str:
    # Slugs contain "m/w/d", so only the trailing number is taken.
    m = re.search(r"/detail/job/[^?#]*-(\d+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def by_icon(box: LexborNode | None, row: str, icon: str) -> str | None:
    """Value next to a Font Awesome icon, in list items or dt/dd pairs."""
    if box is None:
        return None
    for node in box.css(row):
        if node.css_first(f"i.{icon}") is None:
            continue
        if node.tag == "dt":
            node = node.next
            while node is not None and node.tag != "dd":
                node = node.next
        value = text(node)
        return value if value and value != PLACEHOLDER else None
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.jobs-detail")
    title = text(article.css_first("h1")) if article else ""
    if not title:
        raise ParseError("no job article")
    facts = article.css_first(".hero-item__content dl")
    description = "".join(n.html for n in article.css("#section-content [id^='jobproperty']"))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        location_raw=by_icon(facts, "dt", "fa-location-dot"),
        department=by_icon(facts, "dt", "fa-clipboard-medical"),
        employment_type=by_icon(facts, "dt", "fa-clock"),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("[data-jobs-list]")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for item in box.css(".job-item"):
        a = item.css_first(".title a[href]")
        if a is None:
            raise ParseError("job item without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs.append(ParsedJob(
            external_id=job_id(url), url=url, title=text(a),
            location_raw=by_icon(item, "li", "fa-location-dot"),
            department=by_icon(item, "li", "fa-clipboard-medical"),
            employment_type=by_icon(item, "li", "fa-clock"),
        ))
    count = text(tree.css_first("[data-jobs-count]"))
    expected = int(count) if count.isdigit() else None
    if not jobs and expected != 0:
        raise ParseError("job list is empty but no zero count")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs],
                       expected_count=expected)
