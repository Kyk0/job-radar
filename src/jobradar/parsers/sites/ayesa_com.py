"""Parser for the Ayesa (ES) career site."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre")
DATE = re.compile(r"(\d{1,2})\s+(?:de\s+)?([a-z]+),?\s+(?:de\s+)?(\d{4})", re.I)
WORKPLACES = {"presencial": "onsite", "híbrido": "hybrid", "hibrido": "hybrid",
              "remoto": "remote", "teletrabajo": "remote", "en remoto": "remote"}


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/ofertas-trabajo/oferta/(?:[^/?#]+/)?([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def spanish_date(value: str) -> datetime | None:
    m = DATE.search(value)
    if not m:
        return None
    name = m.group(2).lower().replace("setiembre", "septiembre")
    if name not in MONTHS:
        return None
    try:
        return datetime(int(m.group(3)), MONTHS.index(name) + 1, int(m.group(1)), tzinfo=UTC)
    except ValueError:
        return None


def bracket(info: str, label: str) -> str | None:
    """Adverts usually open with 'Ubicación [X] - Modalidad [Y] - Contrato [Z]'."""
    m = re.search(label + r"\s*:?\s*\[([^\]]*)\]", info, re.I)
    return (m.group(1).strip() or None) if m else None


def make_job(url: str, title: str, info: str, **fields) -> ParsedJob:
    mode = bracket(info, "Modalidad")
    return ParsedJob(
        external_id=job_id(url), url=url, title=title,
        workplace=WORKPLACES.get(mode.lower()) if mode else None,
        employment_type=bracket(info, "Contrato"),
        department=bracket(info, "Secci[óo]n"),
        **fields)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("section.job-details-hero .hero-title"))
    if not title:
        raise ParseError("no job title")
    parts = []
    for block in tree.css("section.job-details-description .description-text, "
                          "section.job-details-description .requirements-text"):
        if text(block):
            parts.append(block.html)
    if tree.css_first("section.job-details-description") is None:
        raise ParseError("no job text")
    # contact data must never be returned
    description = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?<![\w.])(?:\+34[ .-]?)?[6789]\d{2}(?:[ .-]?\d{2,3}){2,3}(?!\w)",
                         "", "\n".join(parts))
    location, published = None, None
    for span in tree.css("section.job-details-hero .hero-date .date-info"):
        value = text(span)
        if DATE.search(value):
            published = spanish_date(value)
        elif value.strip("| "):
            location = value.strip("| ")
    info = text(tree.css_first("section.job-details-description .description-text"))
    job = make_job(ctx.url, title, info, location_raw=location, published_at=published,
                   description_html=description or None)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("section.job-offers-placeholder")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for card in box.css(".offer-individual"):
        link = card.css_first("a[href*='/ofertas-trabajo/oferta/']")
        title = text(card.css_first(".title-offer"))
        if link is None or not title:
            raise ParseError("job card without link or title")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        place = card.css_first(".location-offer")
        # the location is the paragraph's own text; the date sits in a child span
        location = place.text(deep=False).strip(" |\n\t\r") if place else ""
        jobs.append(make_job(
            url, title, text(card.css_first(".info-offer")),
            location_raw=" ".join(location.split()) or None,
            published_at=spanish_date(text(card.css_first(".date-offer")))))
    pages = [urljoin(ctx.url, a.attributes.get("href") or "")
             for a in box.css(".job-pagination a.page-numbers[href]")]
    next_urls = [(u, "page") for u in dict.fromkeys(pages)]
    next_urls += [(j.url, "detail") for j in jobs]
    return ParseResult(jobs, complete=not pages, next_urls=next_urls)
