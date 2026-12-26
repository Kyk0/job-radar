"""Parser for the BNP Paribas (Suisse) career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+|\b00)\d{2}[\d\s().-]{7,}\d|\b0\d{2}[\s.]\d{3}[\s.]\d{2}[\s.]\d{2}\b")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def published(tree: LexborHTMLParser):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            graph = json.loads(script.text()).get("@graph", [])
        except (ValueError, AttributeError):
            continue
        for item in graph:
            if item.get("@type") == "WebPage" and item.get("datePublished"):
                return parse_date(item["datePublished"])
    return parse_date(text(tree.css_first(".single__time")))


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.jobs__content")
    title = text(tree.css_first("h1.single__title"))
    if content is None or not title:
        raise ParseError("no job text or title")
    body = content.css_first(".blocks-container") or content
    description = None
    if text(body):
        description = PHONE.sub("", EMAIL.sub("", body.html))
    specs = [text(li) for li in tree.css(".jobs__details .crd__specs li")]
    specs = [s for s in specs if s]
    # order is contract, location (CH-...), mission
    at = next((i for i, s in enumerate(specs) if re.match(r"[A-Z]{2}-", s)), None)
    kind = location = department = None
    if at is not None:
        location = specs[at]
        kind = specs[0] if at > 0 else None
        department = specs[at + 1] if at + 1 < len(specs) else None
    elif specs:
        kind = specs[0]
    reference = re.sub(r"^(Reference|Référence|Referenz)\s*:?\s*", "",
                       text(tree.css_first(".jobs__details .crd__reference")))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=description,
        location_raw=location, employment_type=kind, department=department,
        requisition_id=reference or None, published_at=published(tree),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    box = tree.css_first("ul.jobs__list:not(.jobs__related)")
    # an empty list has no filter form: the count then sits in a bare .surlist block
    heading = re.match(r"\d+", text(tree.css_first(
        "#form-filters-job .title-wrapper h2, .surlist .title-wrapper h2")))
    count = int(heading.group()) if heading else None
    if box is None and not (count == 0):
        raise ParseError("no job list")
    jobs = []
    for card in box.css("li.block-job") if box else []:
        link = card.css_first("a.crd__link")
        if link is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        jobs.append(ParsedJob(
            job_id(url), url, text(link),
            location_raw=text(card.css_first(".crd__location")) or None,
            employment_type=text(card.css_first(".crd__type")) or None))
    if count and not jobs:
        raise ParseError("jobs announced but none found")
    # each language has its own list of offers
    others = []
    for a in tree.css(".jobs__more a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if url != ctx.url:
            others.append((url, "page"))
    return ParseResult(jobs, complete=not others, expected_count=count,
                       next_urls=others + [(j.url, "detail") for j in jobs])
