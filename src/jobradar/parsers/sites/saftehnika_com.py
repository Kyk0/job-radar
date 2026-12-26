"""Parser for SAF Tehnika careers (Webflow site)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# "salary of 3,000–3,700 EUR", optionally with "from" or a single figure
SALARY = re.compile(
    r"salary\b[^.\d€]{0,40}?(?:EUR|€)?\s*(\d[\d ,]*\d)"
    r"(?:\s*(?:EUR|€)?\s*(?:[-–—]|to)\s*(?:EUR|€)?\s*(\d[\d ,]*\d))?\s*(EUR|€)?", re.I)
EMAIL_OR_PHONE = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\+\s?\d[\d ()-]{6,}\d")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/careers/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def salary(body: str) -> dict:
    m = SALARY.search(body)
    if not m or not (m.group(3) or re.search(r"EUR|€", m.group(0))):
        return {}
    low, high = (float(re.sub(r"[ ,]", "", v)) if v else None for v in m.group(1, 2))
    period = "month" if re.search(r"month", body[max(0, m.start() - 40):m.end() + 30], re.I) else None
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": period}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("article.article-block .w-richtext")
    title = text(tree.css_first("header h2") or tree.css_first("h2.heading-4"))
    if content is None or not title:
        raise ParseError("no job title or text")
    plain = text(content)
    # drop blocks naming a contact person's email or phone
    for node in content.css("p, li, h5, h6"):
        if EMAIL_OR_PHONE.search(node.html or ""):
            node.decompose()
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=content.html,
        published_at=parse_date(text(tree.css_first(".article-date"))),
        **salary(plain),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".jobs_wrapper")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for a in box.css("a[href*='/careers/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".jobs_heading"))
        if not title:
            raise ParseError(f"job card without title: {url}")
        jobs[url] = ParsedJob(job_id(url), url, title,
                              published_at=parse_date(text(a.css_first(".jobs_date"))))
    # Webflow shows .w-dyn-empty when the collection has no items
    if not jobs and box.css_first(".w-dyn-empty") is None:
        raise ParseError("job list has no cards and no empty notice")
    pages = [(urljoin(ctx.url, a.attributes.get("href") or ""), "page")
             for a in box.css("a.w-pagination-next[href]")]
    details = [(url, "detail") for url in jobs]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=details + pages)
