"""Parser for the Planetel S.p.A. career site."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def job_id(url: str) -> str | None:
    m = re.fullmatch(r"/posizione/([^/]+)/?", urlsplit(url).path)
    return m.group(1) if m else None


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator="").split()) if node else ""


def location(node: LexborNode | None) -> str | None:
    return re.sub(r"^Sede\s*:\s*", "", text(node), flags=re.I) or None


def area(nodes: list[LexborNode]) -> str | None:
    for span in nodes:
        m = re.match(r"Area\s*:\s*(.+)", text(span))
        if m:
            return m.group(1)
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.is-position")
    slug = job_id(ctx.url)
    title = text(box.css_first("h1")) if box else ""
    if not slug or not title:
        raise ParseError("not a job page")
    parts = [n.html for n in box.css("div.body-container, div.informations-container")]
    description = "".join(parts) or None
    published = None
    m = re.search(r"\b\d{2}/\d{2}/\d{4}\b", text(box.css_first(".news-meta.justify-content-end")))
    if m:
        published = datetime.strptime(m.group(), "%d/%m/%Y").replace(tzinfo=UTC)
    hours = " ".join(text(n) for n in box.css("div.single-info li"))
    kind = re.search(r"\b(full|part)[ -]?time\b", hours, flags=re.I)
    job = ParsedJob(
        external_id=slug, url=ctx.url, title=title, description_html=description,
        # the first .news-meta holds only the office line
        location_raw=location(box.css_first("div.news-meta > strong")),
        department=area(box.css("div.news-meta span")),
        employment_type=f"{kind.group(1).title()} Time" if kind else None,
        published_at=published,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.block-list-positions")
    if box is None:
        raise ParseError("no position list")
    jobs: dict[str, ParsedJob] = {}
    host = urlsplit(ctx.url).netloc
    for card in box.css("div.card-position"):
        link = card.css_first("a[href]")
        if link is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc != host:
            continue
        slug = job_id(url)
        title = text(card.css_first(".section-title"))
        if not slug or not title:
            raise ParseError(f"unexpected job card: {url}")
        jobs[slug] = ParsedJob(
            external_id=slug, url=url, title=title,
            location_raw=location(card.css_first(".position-meta .area")),
            department=area(card.css(".position-meta span")),
        )
    pages = [urljoin(ctx.url, a.attributes.get("href") or "")
             for a in tree.css("a.page-numbers[href], .pagination a[href]")]
    next_urls = [(u, "page") for u in dict.fromkeys(pages) if u != ctx.url]
    next_urls += [(j.url, "detail") for j in jobs.values()]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
