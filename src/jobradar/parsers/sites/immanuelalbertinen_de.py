"""Parser for the career site of Immanuel Albertinen Diakonie."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_PATH = re.compile(r"/karriere/stellenangebot/[^/?#]+/(\d{4}-\d+)/?(?:[?#]|$)")
CONTACT = re.compile(r"@|Telefon|Tel\.|data-mailto|mailto:|tel:|Ansprech|record-detail__copy", re.I)


def job_id(url: str) -> str:
    m = JOB_PATH.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def tags(node: LexborNode) -> list[str]:
    # tags are: date, (career levels,) department, city
    return [text(li) for li in node.css("ul.tags li") if li.css_first("time") is None and text(li)]


def published(node: LexborNode):
    time = node.css_first("ul.tags time")
    return parse_date(time.attributes.get("datetime")) if time else None


def employment(node: LexborNode) -> str | None:
    for li in node.css("ul.list-icon li"):
        if li.css_first("i.icon-time"):
            return text(li.css_first(".list-icon__content")) or None
    return None


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    jobs = {}
    for card in tree.css("article"):
        link = card.css_first("h2 a[href], h3 a[href]")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if not JOB_PATH.search(url):
            continue
        labels = tags(card)
        jobs[job_id(url)] = ParsedJob(
            job_id(url), url, text(link),
            location_raw=labels[-1] if len(labels) > 1 else None,
            department=labels[-2] if len(labels) > 1 else None,
            employment_type=employment(card), published_at=published(card))
    if not jobs:
        # The job search is filled by JavaScript only, so it is never requested;
        # an already queued visit yields nothing instead of an error
        if ctx.page_type == "page" and tree.css_first("section#search-app[data-endpoint]"):
            return ParseResult([], complete=False)
        raise ParseError("no job list")
    # only the newest jobs are in the HTML, hence complete=False
    next_urls = [(j.url, "detail") for j in jobs.values()]
    return ParseResult(list(jobs.values()), complete=False, next_urls=next_urls)


def description(tree: LexborHTMLParser) -> str | None:
    article = tree.css_first("article.record-detail")
    parts = []
    intro = tree.css_first("section.pageheader .pageheader__text > p")
    if intro and not CONTACT.search(intro.html):
        parts.append(intro.html)
    # direct children only: this leaves out the video about the company
    for block in article.css("article.record-detail > div"):
        classes = (block.attributes.get("class") or "").split()
        if "ce-text" not in classes and "grid-container" not in classes:
            continue
        if text(block.css_first("h2")).startswith("Mehr Informationen"):
            continue
        if "record-detail__copy" in block.html:  # contact persons
            continue
        for node in block.css("p, li"):
            if node.css_first("li") is None and CONTACT.search(node.html):
                node.decompose()
        parts.append(block.html)
    return "\n".join(parts) or None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    header = tree.css_first("section.pageheader")
    article = tree.css_first("article.record-detail")
    title = text(tree.css_first("section.pageheader h1"))
    if header is None or article is None or not title:
        raise ParseError("no job text")
    labels = tags(header)
    return ParseResult([ParsedJob(
        job_id(ctx.url), ctx.url, title,
        location_raw=labels[-1] if labels else None,
        department=labels[-2] if len(labels) > 1 else None,
        employment_type=employment(article), published_at=published(header),
        description_html=description(tree))], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
