"""Parser for the QLOC career site (https://q-loc.com/career/)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"^/career/job/(\d+)/?$")
EMAIL = re.compile(r"[\w.+-]+(?:@|%40)[\w-]+(?:\.[\w-]+)+")


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def places(nodes: list[LexborNode]) -> tuple[str | None, str | None]:
    names = [text(n) for n in nodes if text(n)]
    remote = len(names) == 1 and names[0].lower() == "remote"
    return ", ".join(names) or None, "remote" if remote else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("main article")
    title = text(tree.css_first("main section#top h2"))
    if article is None or not title:
        raise ParseError("no job article or title")
    # Outlook safelinks in the advert carry a recipient's address, so link targets are dropped.
    for a in article.css("a"):
        a.unwrap()
    parts = [n.html for n in article.css("div.description, div.detail") if text(n)]
    location, workplace = places(tree.css("ul#workplace li"))
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=EMAIL.sub("", "".join(parts)) or None,
        location_raw=location, workplace=workplace,
        published_at=parse_date(text(tree.css_first("div.timestamp p"))),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#job-cards")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    cards = box.css("a.job-card")
    for a in cards:
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        title = text(a.css_first("h4"))
        if not title:
            raise ParseError("job card without title")
        location, workplace = places(a.css("ul.locations li"))
        jobs.append(ParsedJob(
            job_id(url), url, title, location_raw=location, workplace=workplace,
            department=text(a.css_first(".job-card-category")) or None,
        ))
    if not cards and box.css_first("a[href]"):
        raise ParseError("job cards not recognised")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
