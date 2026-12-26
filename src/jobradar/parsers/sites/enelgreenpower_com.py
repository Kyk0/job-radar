"""Parser for the Enel careers site (jobs.enel.com)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"[?&]jobId=(\d+)|/JobDetail/(?:[^/?#]+/)?(\d+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1) or m.group(2)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    # The job page is the application form: it has the title but no advert text.
    meta = tree.css_first('meta[property="og:title"]')
    title = (meta.attributes.get("content") or "") if meta else ""
    title = re.sub(r"\s*-\s*ENEL\s*-\s*Careers\s*$", "", title).strip()
    if not title or tree.css_first("section.section--methods") is None:
        raise ParseError("not a job page")
    job = ParsedJob(job_id(ctx.url), ctx.url, title)
    return ParseResult([job], complete=False)


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("section.section--results-list")
    if box is None:
        raise ParseError("no results list")
    count = re.search(r"([\d.,]+)\s+results?\b", text(box.css_first(".section__header")))
    expected = int(re.sub(r"\D", "", count.group(1))) if count else None
    jobs = []
    for card in box.css("div.article--result"):
        link = card.css_first(".article__header__text__title a[href]")
        if link is None:
            raise ParseError("job card without a link")
        number = job_id(link.attributes.get("href") or "")
        apply = card.css_first("a[href*='ApplicationMethods?jobId=']")
        href = (apply.attributes.get("href") if apply else None) or f"ApplicationMethods?jobId={number}"
        posted = re.sub(r"^Posted:\s*", "", text(card.css_first(".article__header__text__subtitle--date")))
        jobs.append(ParsedJob(
            external_id=number,
            url=urljoin(ctx.url, href),
            title=text(link),
            location_raw=text(card.css_first(".article__header__text__subtitle--location")) or None,
            department=text(card.css_first(".article__header__text__subtitle--team")) or None,
            employment_type=text(card.css_first(".article__header__text__subtitle--type")) or None,
            published_at=parse_date(posted),
        ))
    if not jobs and expected != 0:
        raise ParseError("no job cards in the results list")

    pages = []
    for a in box.css(".list-controls__pagination a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if "jobOffset=" in url and url != ctx.url and url not in pages:
            pages.append(url)
    next_urls = [(j.url, "detail") for j in jobs] + [(u, "page") for u in pages]
    return ParseResult(jobs, complete=not pages, next_urls=next_urls, expected_count=expected)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
