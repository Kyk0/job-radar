"""Parser for the Top! (etop.lv) vacancy pages."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"^/lv/vakances/([^/]+)/?$")


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(value: str) -> dict:
    # Forms seen: "no 1180 - 1230€ (bruto)", "no 10,00€/h (bruto)"
    m = re.search(r"(\d+(?:[.,]\d+)?)(?:\s*€?\s*[-–]\s*(\d+(?:[.,]\d+)?))?\s*(€|EUR)", value)
    if not m:
        return {}
    low = float(m[1].replace(",", "."))
    high = float(m[2].replace(",", ".")) if m[2] else None
    # "no" means "from", so a single number has no upper bound
    if high is None and not re.search(r"\bno\b", value):
        high = low
    hourly = re.search(r"/\s*(h\b|st)", value)
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR",
            "salary_period": "hour" if hourly else "month"}


def location(city: str, address: str) -> str | None:
    parts = [p for p in (address, city) if p]
    if len(parts) == 2 and city.lower() in address.lower():
        parts = [address]
    return ", ".join(parts) or None


def state_city(tree, slug: str) -> str:
    """The detail page shows only the street; the city is in the embedded app state."""
    script = tree.css_first("script#ng-state")
    try:
        stack = [json.loads(script.text())] if script else []
    except ValueError:
        return ""
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if item.get("url") == slug and isinstance(item.get("city"), str):
                return item["city"].strip()
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return ""


def detail(tree, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("#vacancy-details")
    title = text(box.css_first("h1")) if box else ""
    if not title:
        raise ParseError("no vacancy details")
    facts = {text(li.css_first("h5")): text(li.css_first("p")) for li in box.css("li")}
    description = None
    content = box.css_first(".jodit-container")
    if content is not None and text(content):  # image-only adverts stay empty
        description = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+|\+?\d[\d ]{6,}\d", "", content.html)
    slug = job_id(ctx.url)
    return ParseResult([ParsedJob(
        external_id=slug, url=ctx.url, title=title, description_html=description,
        location_raw=location(state_city(tree, slug), facts.get("Darba vieta", "")),
        employment_type=facts.get("Darba laiks") or None,
        **salary(facts.get("Darba alga", "")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    container = tree.css_first("#vacancyListPage")
    if container is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for card in container.css("app-vacancy-list-item"):
        link = card.css_first(".about-vacancy a[href]")
        if link is None:
            raise ParseError("vacancy card without a link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        city = text(card.css_first(".rs-marker + span strong"))
        place = text(card.css_first(".rs-marker + span"))
        address = place.split("|", 1)[1].strip() if "|" in place else ""
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=text(card.css_first(".card-title")),
            location_raw=location(city, address),
            employment_type=text(card.css_first(".working-time + span")) or None,
            **salary(text(card.css_first(".salary"))),
        )
    # An empty list is only trusted if the page's own data is empty too
    if not jobs and not re.search(rb'GetPublicList[^:]*":\[\]', body):
        raise ParseError("no vacancy cards")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
