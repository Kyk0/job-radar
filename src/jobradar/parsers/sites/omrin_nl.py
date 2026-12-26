import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w.,])(?:\+31|0)(?:[ ()-]{0,2}\d){9}(?!\d)")


def job_id(url):
    m = re.search(r"/vacature/(\d+)(?:/|$)", urlsplit(url).path)
    return m.group(1) if m else None


def text(node):
    return " ".join(node.text(separator=" ").split()) if node else ""


def amount(node):
    # Dutch notation: "€2852", "- €3.642,00"
    m = re.search(r"\d[\d.]*(?:,\d+)?", text(node))
    return float(m.group().replace(".", "").replace(",", ".")) if m else None


def published(tree):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            graph = json.loads(script.text()).get("@graph", [])
            for item in graph:
                if item.get("@type") == "WebPage":
                    return parse_date(item.get("datePublished"))
        except (ValueError, AttributeError, TypeError):
            continue
    return None


def detail(tree, ctx):
    wrapper = tree.css_first("div.vacancy-wrapper")
    content = wrapper.css_first("div.vacancy--content article.page-content") if wrapper else None
    title = text(wrapper.css_first("h1")) if wrapper else ""
    ident = job_id(ctx.url)
    if content is None or not title or not ident:
        raise ParseError("not a job page")
    for node in content.css(".apply-now, script, style, form, a[href^='mailto:'], a[href^='tel:']"):
        node.decompose()
    description = PHONE.sub("", EMAIL.sub("", content.html))
    data = wrapper.css_first(".vacancy-data")
    low = high = None
    location = hours = None
    if data:
        low = amount(data.css_first(".salary.min"))
        high = amount(data.css_first(".salary.max"))
        location = text(data.css_first(".location")) or None
        hours = text(data.css_first(".hours")) or None
    has_salary = low is not None or high is not None
    monthly = has_salary and re.search(r"per\s+maand", text(content), re.I)
    job = ParsedJob(
        external_id=ident, url=ctx.url, title=title, description_html=description,
        location_raw=location, employment_type=hours, published_at=published(tree),
        salary_min=low, salary_max=high, salary_currency="EUR" if has_salary else None,
        salary_period="month" if monthly else None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    # The SEO rel=next URL (/hoursperweek/.../page/2/) answers with a 0-byte body
    if ctx.page_type == "page" and not body.strip():
        return ParseResult([], complete=False)
    box = tree.css_first("div.vacancies-list")
    if box is None:
        raise ParseError("no vacancy list")
    host = urlsplit(ctx.url).netloc
    jobs = {}
    for a in box.css("a.vacancy[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != host:
            continue
        ident = job_id(url)
        title = text(a.css_first(".title-location strong"))
        if not ident or not title:
            raise ParseError(f"unreadable job card: {url}")
        jobs[ident] = ParsedJob(
            ident, url, title,
            location_raw=text(a.css_first(".location")) or None,
            department=text(a.css_first(".category")) or None,
            employment_type=text(a.css_first(".hours")) or None,
        )
    pages = []
    for node in tree.css("a.page-numbers[href]"):
        url = urljoin(ctx.url, node.attributes.get("href") or "")
        if urlsplit(url).netloc == host and url != ctx.url and url not in pages:
            pages.append(url)
    found = list(jobs.values())
    next_urls = [(j.url, "detail") for j in found] + [(u, "page") for u in pages]
    return ParseResult(found, complete=ctx.page_type == "listing" and not pages,
                       next_urls=next_urls)
