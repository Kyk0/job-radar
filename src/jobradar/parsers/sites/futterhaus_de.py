"""Parser for karriere.futterhaus.de (job-shop / Nuxt)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_URL = re.compile(r"/jobs/[^/?#]+/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/?$")
EMAIL = re.compile(r"[\w.+-]+(?:@|\(at\)|\[at\])[\w-]+(?:\.[\w-]+)+", re.I)
PHONE = re.compile(r"(?:\+4[139]|\b(?:Tel|Telefon|Fon|Mobil|Handy|WhatsApp)\b\.?:?)[\s\d()/.\-–]{6,}\d", re.I)


def clean(value: str) -> str:
    return " ".join(value.split())


def job_id(url: str) -> str:
    m = JOB_URL.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_list(body: bytes, ctx: ParseContext) -> ParseResult:
    # The visible list is rendered by scripts; the full list of links sits in <noscript>.
    source = body.decode("utf-8", "replace")
    blocks = [b for b in re.findall(r"<noscript\b[^>]*>(.*?)</noscript>", source, re.S) if "<ul" in b]
    if not blocks:
        raise ParseError("no job list")
    jobs = {}
    for block in blocks:
        for a in LexborHTMLParser(block).css("li a[href]"):
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            m = JOB_URL.search(url)
            title = clean(a.text())
            if m and title:
                jobs[m.group(1)] = ParsedJob(m.group(1), url, title)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        for item in data.get("@graph", [data]) if isinstance(data, dict) else []:
            if item.get("@type") == "JobPosting":
                return item
    return {}


def pills(tree: LexborHTMLParser) -> dict:
    out = {}
    for pill in tree.css(".job-details .pill"):
        label = pill.css_first(".label")
        if label:
            name = clean(label.text())
            value = clean(pill.text(separator=" "))[len(name):]
            out[name.rstrip(":")] = clean(value).replace(" ,", ",").strip(" ,")
    return out


def description(tree: LexborHTMLParser, contact: str) -> str:
    parts = []
    for section in tree.css("section.job-data-section"):
        content = section.css_first(".content")
        if content is None or not clean(content.text()):
            continue
        # application-by-mail links and the sentence introducing them
        for a in content.css("a[href^='mailto:'], a[href^='tel:']"):
            a.decompose()
        header = section.css_first("h2")
        parts.append((header.html if header else "") + content.inner_html)
    text = "\n".join(parts)
    text = re.sub(r"Bewerben Sie sich gerne per Mail unter:(?:\s|&nbsp;|\xa0)*", "", text)
    text = PHONE.sub("", EMAIL.sub("", text))
    if contact:
        text = text.replace(contact, "")
    return text


def parse_detail(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    data = posting(tree)
    heading = tree.css_first("h1")
    title = clean(heading.text()) if heading else clean(data.get("title") or "")
    if not title:
        raise ParseError("no job title")
    info = pills(tree)
    contact = (data.get("applicationContact") or {}).get("name") or ""
    html = description(tree, contact)
    if not html and not data:
        raise ParseError("not a job page")

    location = info.get("Einsatzort")
    country = None
    places = data.get("jobLocation") or []
    places = places if isinstance(places, list) else [places]
    if places:
        address = places[0].get("address") or {}
        country = address.get("addressCountry") or None
        location = location or address.get("addressLocality")
    kind = ", ".join(v for v in (info.get("Arbeitszeit"), info.get("Vertragsart")) if v)
    if not kind:
        raw = data.get("employmentType") or ""
        kind = ", ".join(raw) if isinstance(raw, list) else raw

    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=html or None, location_raw=location or None, country=country,
        department=info.get("Bereich") or None, employment_type=kind or None,
        published_at=parse_date(data.get("datePosted")),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    if ctx.page_type == "detail":
        return parse_detail(body, ctx)
    return parse_list(body, ctx)
