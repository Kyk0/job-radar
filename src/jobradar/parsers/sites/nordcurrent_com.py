"""Parser for the Nordcurrent career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def job_id(url: str) -> str:
    m = re.fullmatch(r"(?:/[a-z]{2})?/careers/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(value: str) -> dict:
    """Reads e.g. 'From 2630 EUR/month (gross)' or '2000-3000 EUR/month'."""
    m = re.search(r"(\d[\d ]*)(?:\s*[-–]\s*(\d[\d ]*))?\s*(?:EUR|€)(?:\s*/\s*(month|hour|year))?", value)
    if not m:
        return {}
    low = float(m.group(1).replace(" ", ""))
    high = float(m.group(2).replace(" ", "")) if m.group(2) else None
    if re.match(r"\s*up to", value, re.I):
        low, high = None, low
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR",
            "salary_period": m.group(3)}


def fields(node: LexborNode, location: str) -> dict:
    """Attributes shared by the list cards and the job page."""
    places = [text(n) for n in node.css(location)]
    return {
        "location_raw": ", ".join(p for p in places if p) or None,
        "department": text(node.css_first(".filters-info__attributes-role span")) or None,
        "employment_type": text(node.css_first(".filters-info__attributes-employment span")) or None,
        **salary(text(node.css_first(".filters-info__attributes-salary span"))),
    }


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        top = tree.css_first(".single-job__title")
        content = tree.css_first("div.single-job__text")
        title = text(top.css_first("h1")) if top else ""
        if content is None or not title:
            raise ParseError("no job title or text")
        return ParseResult([ParsedJob(
            external_id=job_id(ctx.url), url=ctx.url, title=title,
            description_html=content.html if text(content) else None,
            **fields(top, ".single-job__title-location p"),
        )], complete=False)
    box = tree.css_first(".filters-block .grid")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for card in box.css(".element-item"):
        a = card.css_first("a.filters-info__title")
        if a is None:
            raise ParseError("job card without a title link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, text(a),
                              **fields(card, ".filters-info__attributes-locations span")))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
