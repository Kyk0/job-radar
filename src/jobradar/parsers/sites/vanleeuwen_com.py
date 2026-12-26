import json
import re
from urllib.parse import urlencode, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url):
    # slugs end in "-r<number>"; the whole slug is the fallback
    m = re.search(r"/vacancies/([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    number = re.search(r"-(r\d+)$", m.group(1))
    return number.group(1) if number else m.group(1)


def text(node):
    return " ".join(node.text(separator=" ").split()) if node else ""


def meta(node, kind):
    return text(node.css_first(f"li.{kind} .metadata-text")) or None


def posting(tree):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree, ctx):
    data = posting(tree)
    banner = tree.css_first(".banner-vacancy")
    title = text(banner.css_first("h1")) if banner else ""
    title = title or " ".join(str(data.get("title") or "").split())
    if not title:
        raise ParseError("no job title")
    body = tree.css_first(".vacancy-description .description")
    intro = tree.css_first(".vacancy-appetizer")
    if body is None and not data:
        raise ParseError("no job text")
    parts = [n.html for n in (intro, body) if n is not None and text(n)]
    description = "\n".join(parts) if body is not None else data.get("description")
    place = data.get("jobLocation")
    address = (place.get("address") or {}) if isinstance(place, dict) else {}
    kind = data.get("employmentType")
    if isinstance(kind, list):
        kind = ", ".join(str(k) for k in kind)
    location = (meta(banner, "location") if banner else None) or address.get("addressLocality")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None, location_raw=location or None,
        country=address.get("addressCountry") or None,
        department=meta(banner, "discipline") if banner else None,
        employment_type=kind or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".vacancy-overview-body")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for a in box.css("a.vacancy-item[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs[url] = ParsedJob(
            job_id(url), url, text(a.css_first("h3")),
            location_raw=meta(a, "location"), department=meta(a, "discipline"))
    jobs = list(jobs.values())
    # "1 to 3 of 3": the last number is the total
    numbers = re.findall(r"\d+", text(box.css_first(".vacancy-count")))
    total = int(numbers[-1]) if numbers else None
    if not jobs and (total or box.css_first(".vacancy-list, .vacancy-count") is None):
        raise ParseError("vacancy list not readable")

    # The list is paged by the GET form's offset (o) and page size (n)
    size_input = tree.css_first('#option-filters input[name="n"]')
    size = (size_input.attributes.get("value") or "") if size_input else ""
    size = int(size) if size.isdigit() and int(size) > 0 else 10
    base = ctx.url.split("#")[0].split("?")[0]
    pages = []
    if total and urlsplit(base).path.rstrip("/").endswith("/vacancies"):
        pages = [(f"{base}?{urlencode({'o': o, 'n': size})}", "page")
                 for o in range(size, total, size)]
    return ParseResult(
        jobs, complete=total is None or len(jobs) >= total,
        next_urls=pages + [(j.url, "detail") for j in jobs], expected_count=total)
