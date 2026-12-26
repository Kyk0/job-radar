"""Parser for the vacancies of Riga Maternity hospital (rdn.lv)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/lv/vakances/(\d+)-[^/?#]*/?$")
EMAIL = re.compile(r"[\w.+-]+(?:@|\(at\)|\[at\])[\w-]+(?:\.[\w-]+)+")
# Latvian numbers: 8 digits starting with 2 or 6, optionally grouped and prefixed
PHONE = re.compile(r"(?<![\w.,/-])(?:\+\s?371(?:\s|&nbsp;|-)*)?[26]\d(?:(?:[ \xa0-]|&nbsp;)?\d){6}(?!\d)")
AMOUNT = r"(\d{1,3}(?:[ \xa0]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
SALARY = re.compile(
    AMOUNT + r"(?:\s*(?:-|–|—|līdz)\s*" + AMOUNT + r")?\s*(?:EUR|eiro|euro|€)"
    r"\s*(?:/|par\s+)?\s*(stund|st\.|h\b|mēnes|mēn)?", re.I)


def job_id(url: str) -> str:
    m = JOB_PATH.search(url.split("?")[0].split("#")[0])
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(plain: str) -> dict:
    for m in SALARY.finditer(plain):
        unit = (m.group(3) or "").lower()
        # without a period, accept only if the text just before talks about pay
        if not unit and not re.search(r"alg|atalgojum", plain[max(0, m.start() - 60):m.start()], re.I):
            continue
        low, high = (float(re.sub(r"[ \xa0]", "", v).replace(",", ".")) if v else None
                     for v in (m.group(1), m.group(2)))
        period = ("month" if unit.startswith("mēn") else "hour") if unit else None
        return {"salary_min": low, "salary_max": high or low,
                "salary_currency": "EUR", "salary_period": period}
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.vacancies-details")
    title = text(tree.css_first("h1.mheading"))
    if content is None or not title:
        raise ParseError("no job text")
    pay = salary(text(content))
    # contact links, addresses and numbers are removed from the job text
    for a in content.css("a[href^='mailto:'], a[href^='tel:']"):
        a.decompose()
    description = PHONE.sub("", EMAIL.sub("", content.html))
    job = ParsedJob(external_id=job_id(ctx.url), url=ctx.url, title=title,
                    description_html=description, **pay)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.vacancies-list")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for a in box.css("a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a)
        if JOB_PATH.search(url) and title:
            jobs.setdefault(job_id(url), ParsedJob(job_id(url), url, title))
    # list items that are not recognised as jobs mean the markup or URLs changed
    if not jobs and box.css_first("li a[href]"):
        raise ParseError("list has links but no job links")
    next_urls = [(j.url, "detail") for j in jobs.values()]
    pages = []
    for a in tree.css("div#body a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if re.search(r"/lv/vakances/(?:\?(?:page|lapa)=\d+|(?:page|lapa)/\d+/?)$", url) and url != ctx.url:
            pages.append((url, "page"))
    return ParseResult(list(jobs.values()), next_urls=next_urls + list(dict.fromkeys(pages)))
