"""Parser for the Röben Tonbaustoffe career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# blocks naming a contact person or giving an address to write or call
CONTACT = re.compile(
    r"[\w.+-]+@[\w-]+\.\w+|Ansprechpartner|Werkleiter|\b(Herrn?|Frau)\s+[A-ZÄÖÜ]|"
    r"\b(Telefon|Tel\.|Fon|Mobil)|(\+49|\b0\d{2,4})[\s/()-]*\d[\d\s/()-]{3,}\d"
)
TYPES = {"FULL_TIME": "Vollzeit", "PART_TIME": "Teilzeit", "INTERN": "Praktikum"}


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def field_value(node: LexborNode | None) -> str | None:
    """Text of a labelled field without its label."""
    if node is None:
        return None
    label = text(node.css_first(".field-label"))
    return text(node).removeprefix(label).strip() or None


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def description(body: LexborNode | None) -> str | None:
    if body is None:
        return None
    for node in body.css("p, li, h2, h3, h4"):
        if CONTACT.search(text(node)) or node.css_first('a[href^="mailto:"], a[href^="tel:"]'):
            node.decompose()
    return body.html if text(body) else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.node--type-job.node--view-mode-full")
    if article is None:
        raise ParseError("no job article")
    title = text(article.css_first("h1"))
    if not title:
        raise ParseError("no job title")
    data = posting(tree)
    location = field_value(article.css_first(".field_filter_standort"))
    if not location:
        places = data.get("jobLocation") or []
        places = places if isinstance(places, list) else [places]
        location = ", ".join(
            p["address"]["addressLocality"] for p in places
            if isinstance(p, dict) and (p.get("address") or {}).get("addressLocality")) or None
    employment = field_value(article.css_first(".field_job_employment_type"))
    if not employment and isinstance(data.get("employmentType"), str):
        employment = TYPES.get(data["employmentType"], data["employmentType"])
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description(article.css_first("div.body")),
        location_raw=location, employment_type=employment,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".paragraph--type--job-uebersicht")
    if box is None:
        raise ParseError("no job list")
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    jobs: dict[str, ParsedJob] = {}
    for card in box.css("article.node--type-job"):
        link = card.css_first(".field_headline a[href]")
        if link is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc.removeprefix("www.") != host:
            continue
        places = [text(n) for n in card.css(".field_job_locality")]
        jobs[url] = ParsedJob(job_id(url), url, text(link),
                              location_raw=", ".join(dict.fromkeys(filter(None, places))) or None)
    count = re.search(r"(\d+)\s+Stellen?\b", text(box.css_first(".jobs-headline")))
    expected = int(count.group(1)) if count else None
    if not jobs and expected:
        raise ParseError("page claims jobs but none found")
    next_urls = [(urljoin(ctx.url, a.attributes.get("href") or ""), "page")
                 for a in box.css(".pager a[href]")]
    next_urls += [(url, "detail") for url in jobs]
    return ParseResult(list(jobs.values()), next_urls=list(dict.fromkeys(next_urls)),
                       expected_count=expected)
