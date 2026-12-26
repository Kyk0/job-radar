"""Parser for the EVS Broadcast Equipment career site (evs.com)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/company/careers/open-positions/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PAY = re.compile(
    r"(?:offered (?:salary|wage)|cash compensation)\s*:\s*(?:from|starting at)\s*"
    r"([€$£])\s?(\d[\d,.]*\d)(\s*(?:hourly|per hour))?", re.I)


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    # slugs end in "-<number>-<locale>"; the number survives a title change
    number = re.search(r"-(\d+)-[a-z]{4}$", m.group(1))
    return number.group(1) if number else m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".job-detail h1"))
    content = tree.css_first(".evs-component--job-text .anim-scroll")
    if not title or content is None:
        raise ParseError("no job title or text")
    # drop the apply button and any contact addresses
    for node in content.css("a.btn, a[href^='mailto:'], a[href^='tel:'], script, style, form"):
        node.decompose()
    html = EMAIL.sub("", content.inner_html or "").strip()
    location = text(tree.css_first(".job-detail .header__description"))
    job = ParsedJob(
        job_id(ctx.url), ctx.url, title,
        location_raw=location or None,
        department=text(tree.css_first(".job-detail .header__baseline")) or None,
        description_html=html if text(content) else None,
    )
    pay = PAY.search(text(content))
    if pay:
        symbol, amount, hourly = pay.groups()
        job.salary_min = float(re.sub(r"[,.](?=\d{3})", "", amount).replace(",", "."))
        # "$" alone is only unambiguous for US jobs
        job.salary_currency = {"€": "EUR", "£": "GBP"}.get(symbol) or (
            "USD" if location.startswith("USA") else None)
        if hourly:
            job.salary_period = "hour"
        elif job.salary_min >= 10000:
            job.salary_period = "year"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".listing__jobs__container")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    items = box.css(".job-item")
    for item in items:
        a = item.css_first("a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.search(parts.path):
            continue
        group = item.parent
        department = group.attributes.get("data-department") if group else None
        jobs[job_id(url)] = ParsedJob(
            job_id(url), url, text(a.css_first(".title")),
            location_raw=text(a.css_first(".description")) or None,
            country=item.attributes.get("data-country") or None,
            department=department or None,
        )
    if items and not jobs:
        raise ParseError("job items without recognised links")
    return ParseResult(list(jobs.values()), next_urls=[(j.url, "detail") for j in jobs.values()])
