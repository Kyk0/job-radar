"""Parser for the Agrostroj Pelhřimov career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.fullmatch(r"/kariera/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def title_of(node) -> str:
    # the list's h3 also holds the label badges
    for badge in node.css(".karieraStitkyRada"):
        badge.decompose()
    return text(node)


def json_ld(tree) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def description(column) -> str | None:
    for node in column.css("h2.karieraH2, .karieraStitkyRada, script, style, form"):
        node.decompose()
    html = column.inner_html or ""
    # drop contact details that an advert may carry in its text
    html = re.sub(r"<a\b[^>]*href=[\"'](?:mailto|tel):[^>]*>.*?</a>", "", html, flags=re.S | re.I)
    html = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", html)
    html = re.sub(r"(?:\+420[\s\xa0]*)?\b\d{3}(?:[\s\xa0]|&nbsp;)*\d{3}(?:[\s\xa0]|&nbsp;)*\d{3}\b", "", html)
    return html.strip() if text(column) else None


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.CareerDetail")
    column = box.css_first("div.row > div") if box else None
    if column is None:
        raise ParseError("no job text")
    data = json_ld(tree)
    title = text(tree.css_first("h1")) or str(data.get("title") or "").strip()
    if not title:
        raise ParseError("no title")
    address = as_dict(as_dict(data.get("jobLocation")).get("address"))
    salary = as_dict(data.get("baseSalary"))
    value = as_dict(salary.get("value"))
    low = number(value.get("minValue")) or None
    high = number(value.get("maxValue")) or None
    paid = low is not None or high is not None
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description(column),
        location_raw=address.get("addressLocality") or None,
        country=address.get("addressCountry") or None,
        published_at=parse_date(data.get("datePosted")),
        employment_type=data.get("employmentType") if isinstance(data.get("employmentType"), str) else None,
        salary_min=low, salary_max=high,
        salary_currency=(salary.get("currency") or None) if paid else None,
        salary_period=(value.get("unitText") or None) if paid else None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#karieraPoziceList")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for a in box.css("a.karieraPoziceItem[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        heading = a.css_first("h3")
        if heading is None:
            raise ParseError("job without a title")
        location = None
        for p in a.css("p"):
            m = re.search(r"Lokalita:\s*([^\n<]+)", p.text(separator="\n"))
            if m:
                location = m.group(1).strip()
        jobs.append(ParsedJob(job_id(url), url, title_of(heading), location_raw=location,
                              department=(a.attributes.get("data-sekce") or "").strip() or None))
    if not jobs and box.css_first("a[href]") is not None:
        raise ParseError("job items not recognised")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
