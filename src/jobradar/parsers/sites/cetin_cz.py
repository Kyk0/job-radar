"""Parser for the CETIN (CZ) career site."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+420[\s\xa0]*)?(?<!\d)\d{3}[\s\xa0]*\d{3}[\s\xa0]*\d{3}(?!\d)")


def job_id(url: str) -> str:
    value = parse_qs(urlsplit(url).query).get("id", [""])[0]
    if not value.isdigit():
        raise ParseError(f"no job id in {url}")
    return value


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.career-detail__texts")
    if content is None:
        raise ParseError("no job text")
    title = text(content.css_first("h1")) or text(tree.css_first("h1.cover__title"))
    if not title:
        raise ParseError("no job title")
    facts = {
        text(box.css_first(".career-benefits__name")): text(box.css_first(".career-benefits__text"))
        for box in tree.css(".career-benefits__box")
    }
    description = None
    parts = [n for n in content.css("div.career-detail-inner") if text(n)]
    if parts:
        description = PHONE.sub("", EMAIL.sub("", "".join(n.html for n in parts)))
    employment = ", ".join(v for v in (facts.get("Typ spolupráce"), facts.get("Úvazek")) if v)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description,
        location_raw=facts.get("Lokalita") or None,
        department=facts.get("Obor") or None,
        employment_type=employment or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.career-positions")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    items = box.css("div.career-list__item")
    for item in items:
        link = item.css_first("a.career-list__position")
        if link is None:
            raise ParseError("job item without a link")
        # list links encode spaces as %20, the job pages' own addresses use +
        url = urljoin(ctx.url, link.attributes.get("href") or "").replace("%20", "+")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        jobs.append(ParsedJob(
            external_id=job_id(url), url=url, title=text(link),
            location_raw=text(item.css_first(".career-list__city")) or None,
            department=text(item.css_first(".career-list__department")) or None,
            employment_type=text(item.css_first(".career-list__workship")) or None,
        ))
    # job links outside the known item markup mean a redesign, not an empty list
    if not items and box.css_first("a[href*='detail?id=']"):
        raise ParseError("unknown job list markup")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
