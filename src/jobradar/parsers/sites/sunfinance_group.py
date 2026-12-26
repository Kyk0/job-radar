"""Parser for the Sun Finance (LV) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/career/vacancies/([^/]+)/?$")
AMOUNT = r"(\d{1,3}(?:[ ,\xa0]\d{3})+|\d+)"
SALARY = re.compile(
    rf"salary[^\d€]{{0,40}}?(?:€|EUR)?\s*{AMOUNT}(?:\s*(?:EUR|€))?"
    rf"(?:\s*(?:[-–—]|to)\s*(?:€|EUR)?\s*{AMOUNT})?\s*(EUR|€)?",
    re.IGNORECASE,
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+\d[\d ()-]{6,}\d")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(content: str) -> dict:
    m = SALARY.search(content)
    if not m or not re.search(r"EUR|€", m.group(0), re.IGNORECASE):
        return {}
    first, second = (float(re.sub(r"\D", "", g)) if g else None for g in m.group(1, 2))
    if second is None and re.search(r"up to", m.group(0), re.IGNORECASE):
        first, second = None, first
    return {"salary_min": first, "salary_max": second, "salary_currency": "EUR"}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".single-vacancy-hero h1"))
    blocks = tree.css(".single-vacancy-view div.description")
    if not title or not blocks:
        raise ParseError("no job title or job text")
    description = "\n".join(b.html for b in blocks)
    description = PHONE.sub("", EMAIL.sub("", description))
    content = " ".join(text(b) for b in blocks)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=description,
                    **salary(content))
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".vacancies-list-block .list")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for a in box.css("a.item[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".title"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(job_id(url), url, title,
                              location_raw=text(a.css_first(".location")) or None)
    # Links that no longer match the item markup mean a redesign, not an empty list.
    if not jobs and box.css_first("a[href]"):
        raise ParseError("unrecognised vacancy items")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
