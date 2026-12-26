"""Example: a parser for another site (made-up markup)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/vacancy/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        content = tree.css_first("div.vacancy-text")
        if content is None:
            raise ParseError("no job text")
        return ParseResult([ParsedJob(
            external_id=job_id(ctx.url), url=ctx.url, title=text(tree.css_first("h1")),
            description_html=content.html, location_raw=text(tree.css_first(".vacancy-city")) or None,
            published_at=parse_date(text(tree.css_first("time"))),
        )], complete=False)
    box = tree.css_first("ul.vacancies")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = []
    for a in box.css("li a[href*='/vacancy/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, text(a.css_first("h3")),
                              location_raw=text(a.css_first(".city")) or None))
    next_urls = [(urljoin(ctx.url, n.attributes.get("href") or ""), "page") for n in tree.css(".pager a[href]")]
    next_urls += [(j.url, "detail") for j in jobs]
    return ParseResult(jobs, next_urls=next_urls)
