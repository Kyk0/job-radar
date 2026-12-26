"""Parser for the Vlantana (LT) career page."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+\s*(?:@|\(at\)|\[at\])\s*[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+\s?\d[\d\s()\-]{6,}\d|\b8[\s\-]?6\d{2}[\s\-]?\d{5}\b")
CONTACT = re.compile(r"^\W*(contact (us|me|person)|contacts?\b|for more information)", re.I)
NUM = r"(\d{1,2}[ \u00a0]\d{3}|\d{3,6})"
SALARY = re.compile(
    rf"(?:{NUM}\s*(?:€|EUR)?\s*(?:[-–—]|to)\s*)?{NUM}\s*(?:€|EUR\b|Eur\b)(?:\s*/\s*|\s+per\s+)(month|hour|year|mon\.)",
    re.I)


def job_id(url: str) -> str:
    m = re.search(r"/job/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def labelled(node: LexborNode | None) -> str:
    """Text without the leading 'Job position:' style label."""
    return re.sub(r"^\s*job\s+(position|location)\s*:\s*", "", text(node), flags=re.I)


def amount(value: str | None) -> float | None:
    return float(re.sub(r"\s", "", value)) if value else None


def description(box: LexborNode) -> str:
    # Contact block (name, email, phone) closes the text: drop it and everything after
    cut = False
    for child in list(box.iter()):
        line = text(child)
        cut = cut or bool(len(line) < 80 and CONTACT.search(line))
        if cut:
            child.decompose()
    for node in box.css("p, li, h2, h3, h4, h5, h6, a[href^='mailto:'], a[href^='tel:']"):
        href = node.attributes.get("href") or ""
        if href.startswith(("mailto:", "tel:")) or EMAIL.search(text(node)) or PHONE.search(text(node)):
            node.decompose()
    out = box.html or ""
    return PHONE.sub("", EMAIL.sub("", out))


def parse_detail(tree: LexborHTMLParser, body: bytes, ctx: ParseContext) -> ParseResult:
    section = tree.css_first("section.joblisting")
    box = section.css_first("div.jobdetails") if section else None
    title = labelled(section.css_first("h1")) if section else ""
    if box is None or not title:
        raise ParseError("no job text or title")
    location = None
    for div in section.css("div.jobtitle div"):
        if re.match(r"job location\s*:", text(div), re.I):
            location = labelled(div) or None
    published = re.search(rb'"datePublished"\s*:\s*"([^"]+)"', body)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, location_raw=location,
        published_at=parse_date(published.group(1).decode()) if published else None,
    )
    pay = SALARY.search(text(box))
    if pay:
        low, high = amount(pay.group(1)), amount(pay.group(2))
        if low is None:
            before = text(box)[max(0, pay.start() - 12):pay.start()].lower()
            if "up to" in before:
                job.salary_max = high
            else:
                job.salary_min = high
        else:
            job.salary_min, job.salary_max = low, high
        job.salary_currency = "EUR"
        job.salary_period = {"mon.": "month"}.get(pay.group(3).lower(), pay.group(3).lower())
    job.description_html = description(box)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, body, ctx)
    section = tree.css_first("section.joblistings")
    if section is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for a in section.css("a[href*='/job/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = labelled(a.css_first("span div") or a.css_first("span") or a)
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(job_id(url), url, title)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
