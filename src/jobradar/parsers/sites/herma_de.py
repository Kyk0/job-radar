"""Parser for the HERMA career site (apprenticeships and dual studies)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/karriere/job/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for v in value.values() if isinstance(value, dict) else value:
            yield from strings(v)


def markup(body: bytes) -> str:
    """Further pages come from jobsjax.json; take the HTML strings out of it."""
    raw = body.decode("utf-8", "replace")
    if raw.lstrip()[:1] not in ("{", "["):
        return raw
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise ParseError("bad JSON") from e
    return "".join(s for s in strings(data) if "<" in s)


def parse_listing(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(markup(body))
    box = tree.css_first("div.advertisement-list") or tree.css_first("div.advertisments-wrapper")
    cards = (box or tree).css("a.detail-page[href]")
    if box is None and not cards:
        raise ParseError("no job list")
    jobs = {}
    for a in cards:
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if not url.startswith("https://www.herma.de/"):
            continue
        parts = [text(n) for n in a.css(".department__name")]
        places = [p.removeprefix("Standort ") for p in parts if p.startswith("Standort ")]
        departments = [p for p in parts if p and not p.startswith("Standort ")]
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=text(a.css_first(".jobname")),
            location_raw=", ".join(places) or None,
            department=", ".join(departments) or None,
        )
    pages = []
    for button in tree.css(".bJS_pagination[data-uri]"):
        uri = (button.attributes.get("data-uri") or "").strip()
        url = urljoin(ctx.url, uri)
        if uri and url != ctx.url and (url, "page") not in pages:
            pages.append((url, "page"))
    found = list(jobs.values())
    return ParseResult(found, complete=ctx.page_type == "listing" and not pages,
                       next_urls=pages + [(j.url, "detail") for j in found])


def posting(tree) -> dict:
    for node in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    content = tree.css_first("#advertisement-description")
    title = text(tree.css_first("h1.teaser-headline"))
    if content is None or not title:
        raise ParseError("no job advert")
    summary = {}
    for head in tree.css(".advertisement-summary h5"):
        node = head.next
        while node is not None and node.tag != "p":
            node = node.next
        summary[text(head)] = text(node)
    # drop the summary box, apply buttons and share links nested in the text block
    for node in content.css(".hide-for-large, .b_job-application__main-cta-container, a.arrow-right"):
        node.decompose()
    data = posting(tree)
    place = data.get("jobLocation")
    if isinstance(place, list):
        place = place[0] if place else None
    address = (place or {}).get("address") or {}
    pay = [float(a.replace(".", "").replace(",", ".")) for a in
           re.findall(r"(?:Lehr|Studien|Ausbildungs)jahr\W+(\d[\d.]*,\d\d)\s*€", text(content))]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=content.html,
        location_raw=address.get("addressLocality") or None,
        country=address.get("addressCountry") or None,
        department=summary.get("Fachbereich") or None,
        employment_type=summary.get("Art der Anstellung") or data.get("employmentType"),
        published_at=parse_date(data.get("datePosted")),
        salary_min=min(pay) if pay else None,
        salary_max=max(pay) if pay else None,
        salary_currency="EUR" if pay else None,
        salary_period="month" if pay else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    if ctx.page_type == "detail":
        return parse_detail(body, ctx)
    return parse_listing(body, ctx)
