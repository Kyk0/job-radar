"""Parser for the cBrain career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# The open application is a standing invitation, not a job.
UNSOLICITED = re.compile(r"unsolicited|uopfordret|initiativbewerbung", re.I)
# Paragraphs naming a contact person or giving an email or phone number.
CONTACT = re.compile(
    r"[\w.+-]+@[\w-]+\.\w+|mailto:|tel:|\+\d{2}[\d ]{7,}|\b(?:tlf|tel|telefon|phone)\b\.?:?\s*\+?\d"
    r"|(?:spørgsmål|questions|Fragen)\b.*(?:kontakt|contact|wende|reach)"
    r"|(?:kontakt|contact)\w*\b.*(?:spørgsmål|questions|Fragen)", re.I | re.S)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/jobs/([^/?#]+)/?$", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def location(city: str | None, country: str | None) -> str | None:
    return ", ".join(p.strip() for p in (city, country) if p and p.strip()) or None


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1"))
    body = tree.css_first(".career-body .w-richtext")
    if not title or body is None:
        raise ParseError("no job title or text")
    for node in body.css("p, li, h2, h3, h4, h5, h6"):
        if CONTACT.search(node.html or ""):
            node.decompose()
    data = posting(tree)
    place = data.get("jobLocation")
    address = place.get("address") if isinstance(place, dict) else None
    address = address if isinstance(address, dict) else {}
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=body.html if text(body) else None,
        location_raw=location(address.get("addressLocality"), address.get("addressCountry")),
        department=text(tree.css_first(".name-of-analytics")) or None,
        employment_type=data.get("employmentType") or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".careers-list-wrapper")
    if box is None:
        raise ParseError("no job list")
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    jobs = {}
    for a in box.css("a.job[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".job-title-link-wrapper .heading-four"))
        if urlsplit(url).netloc.removeprefix("www.") != host or "/jobs/" not in url:
            continue
        if not title or UNSOLICITED.search(url) or UNSOLICITED.search(title):
            continue
        meta = [text(n) for n in a.css(".button-flex .small-text")]
        parts = [text(n).strip(" ,") for n in a.css(".job-city-country-wrapper .small-text")]
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=title,
            location_raw=", ".join(p for p in parts if p) or None,
            employment_type=(meta[0] if meta else None) or None,
            department=(meta[1] if len(meta) > 1 else None) or None,
        )
    next_urls = [(url, "detail") for url in jobs]
    # Webflow pagination links, if the list ever grows past one page.
    next_urls += [(urljoin(ctx.url, a.attributes.get("href") or ""), "page")
                  for a in box.css("a.w-pagination-next[href]")]
    return ParseResult(list(jobs.values()), next_urls=next_urls)
