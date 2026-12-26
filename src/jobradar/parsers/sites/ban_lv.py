import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str | None:
    m = re.fullmatch(r"/karjera/([^/]+)/?", urlsplit(url).path)
    return m.group(1) if m else None


def salary(value: str) -> dict:
    num = r"(\d{1,2}[ \u00a0]?\d{3}|\d{3,5})"
    m = re.search(num + r"\s*(?:EUR|€)?\s*(?:-|–|—|līdz)\s*" + num + r"\s*(?:EUR|€|eiro)", value)
    if not m:
        return {}
    low, high = (float(re.sub(r"\s", "", g)) for g in m.groups())
    period = "month" if re.search(r"mēne[sš]|mēnesī", value, re.I) else None
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": period}


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    section = tree.css_first("div.careers-current-section")
    if section is None:
        raise ParseError("no vacancy section")
    title = text(section.css_first("h1"))
    # the "how to apply" block holds the contact e-mail, so it is left out
    blocks = [b for b in section.css("div.table-block")
              if "careers-how" not in (b.attributes.get("class") or "").split()]
    description = "".join(b.html for b in blocks if text(b))
    description = re.sub(r"<a\b[^>]*mailto:[^>]*>.*?</a>", "", description, flags=re.S)
    description = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", description)
    if not title or not description:
        raise ParseError("no job title or text")
    pay = {}
    for item in section.css(".vacancy-listing li, .vacancy-listing p"):
        value = text(item)
        if re.search(r"atalgojum|alga|bruto", value, re.I):
            pay = salary(value)
            if pay:
                break
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description, **pay,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        if not job_id(ctx.url):
            raise ParseError("not a job address")
        return parse_detail(tree, ctx)
    box = tree.css_first("div.careers-hero-right")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = {}
    department = None
    for node in box.css("h2.table-descriptor, a[href]"):
        if node.tag == "h2":
            # "Citas vakances" (other vacancies) is a catch-all, not a department
            name = text(node)
            department = None if name.lower() == "citas vakances" else name or None
            continue
        url = urljoin(ctx.url, node.attributes.get("href") or "")
        slug = job_id(url)
        title = text(node.css_first("b")) or text(node)
        if slug and title:
            jobs[slug] = ParsedJob(slug, url, title, department=department)
    if not jobs and box.css_first("a[href]"):
        raise ParseError("links in the list, but none is a job")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
