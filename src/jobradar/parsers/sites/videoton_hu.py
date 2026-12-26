"""Videoton (HU) career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# e-mail addresses and Hungarian / international phone numbers
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|(?:\+36|\b06)[\s/()-]*\d(?:[\s/()-]*\d){6,9}")


def job_id(url: str) -> str:
    m = re.fullmatch(r"/allaslehetosegek/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("section.career-list")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    # The list is grouped: a heading (kind of work), then a group of links.
    kind = None
    for node in box.css(".career-list__subtitle, a.filtered-item"):
        if node.tag != "a":
            kind = text(node) or None
            continue
        url = urljoin(ctx.url, node.attributes.get("href") or "")
        slug = job_id(url)
        jobs[slug] = ParsedJob(
            external_id=slug, url=url,
            title=text(node.css_first(".career-list__item__title")),
            location_raw=text(node.css_first(".career-list__item__place")) or None,
            department=text(node.css_first(".career-list__item__company")) or None,
            employment_type=kind,
        )
    if not jobs and box.css_first(".empty-group") is None:
        raise ParseError("job list has neither jobs nor the empty notice")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def published(tree: LexborHTMLParser):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        for item in data.get("@graph", []) if isinstance(data, dict) else []:
            if item.get("@type") == "WebPage" and item.get("datePublished"):
                return parse_date(item["datePublished"])
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    section = tree.css_first("section.career-meta")
    if section is None:
        raise ParseError("no job section")
    meta = {}
    for label in section.css(".career__box__meta-title"):
        value = label.next
        while value is not None and value.tag != "div":
            value = value.next
        meta[text(label)] = text(value) or None

    parts = []
    for box in section.css("div.career__box:not(.small)"):
        # drop contact details, innermost blocks first
        for node in reversed(box.css("p, li, h3, h4")):
            if CONTACT.search(node.text()):
                node.decompose()
        if text(box) and not CONTACT.search(box.text()):
            parts.append(box.html)

    title = text(section.css_first("h2.title"))
    if not title:
        raise ParseError("no job title")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="".join(parts) or None,
        location_raw=meta.get("Helyszín"),
        department=meta.get("Vállalat"),
        employment_type=meta.get("Munkakör jellege"),
        published_at=published(tree),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
