"""Parser for Aker BP's career site (akerbp.com)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"(?:\+47[\s\xa0]*)?(?<![\d.])(?:\d{8}|\d{3}[\s\xa0]\d{2}[\s\xa0]\d{3}|(?:\d{2}[\s\xa0]){3}\d{2})(?![\d.])")
CONTACT = re.compile(r"^\W*(kontaktinformasjon|kontaktperson|kontakt\b|contact)", re.I)


def job_id(url: str) -> str:
    m = re.search(r"/available-positions/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(wrapper: LexborNode) -> str | None:
    # The job text sits in the class-less div(s) next to the title and side widgets
    parts = []
    for box in wrapper.iter():
        if box.tag != "div" or box.attributes.get("class"):
            continue
        for node in box.css(".wp-block-headspin-buttons, form, script, style"):
            node.decompose()
        # drop contact persons, addresses and phone numbers
        for node in box.css("p, li, h2, h3, h4, h5, h6"):
            line = text(node)
            if CONTACT.search(line) or EMAIL.search(line) or PHONE.search(line):
                node.decompose()
        if text(box):
            parts.append(box.html)
    html = EMAIL.sub("", "".join(parts))
    return html or None


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.available-position")
    wrapper = article.css_first(".entry-content .wrapper") if article else None
    title = text(article.css_first("h1")) if article else ""
    if wrapper is None or not title:
        raise ParseError("no job article")
    location = None
    for block in article.css(".icon-block__wrapper"):
        bodies = block.css(".icon-block__body")
        if len(bodies) > 1 and text(bodies[0]).lower().startswith(("arbeidssted", "location", "place of work")):
            location = text(bodies[1]) or None
    published = None
    for script in tree.css("script[type='application/ld+json']"):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            published = parse_date(m.group(1))
            break
    job = ParsedJob(job_id(ctx.url), ctx.url, title, location_raw=location,
                    description_html=description(wrapper), published_at=published)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    box = tree.css_first("div.available-positions-block")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for item in box.css(".available-position-item"):
        link = item.css_first("a[href*='/available-positions/']")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        location = None
        for row in item.css("tr"):
            if text(row.css_first("th")).lower().startswith(("arbeidssted", "location", "place of work")):
                location = text(row.css_first("td")) or None
        jobs[url] = ParsedJob(job_id(url), url, text(item.css_first(".available-position-item__title")),
                              location_raw=location)
    if not jobs and box.css_first("a[href*='/available-positions/']"):
        raise ParseError("job items not recognised")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
