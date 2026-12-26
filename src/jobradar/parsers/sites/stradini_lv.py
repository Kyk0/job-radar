"""Parser for the vacancies of Pauls Stradins Clinical University Hospital."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

CONTACT = re.compile(r"__cf_email__|mailto:|email-protection|[\w.+-]+@[\w-]+\.\w+|[Tt]ālr")


def job_id(url: str) -> str:
    # jobs without a URL alias are linked as /node/<number>
    m = re.search(r"/(?:content/|(?=node/\d))(node/\d+|[^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def value(box: LexborNode, cls: str) -> str | None:
    """Text of a labelled field, without its label."""
    node = box.css_first(f".{cls} > div:not(.field-label__grey)")
    return text(node) or None


def salary(job: ParsedJob, box: LexborNode) -> None:
    node = box.css_first(".vacancy__remuneration[content]")
    if node is None:
        return
    try:
        amount = float(node.attributes.get("content") or "")
    except ValueError:
        return
    if amount > 0:
        job.salary_min = job.salary_max = amount
        job.salary_currency = "EUR"
        # small amounts are hourly rates, large ones monthly pay
        job.salary_period = "month" if amount >= 200 else "hour"


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.block-vacancyblock")
    title = text(box.css_first(".vacancy-title h1")) if box else ""
    if box is None or not title:
        raise ParseError("not a vacancy page")
    parts = []
    for block in box.css("div.vacancy-info-block"):
        desc = block.css_first(".vacancy-info-desc")
        heading = text(block.css_first(".vacancy-info-title"))
        # the application block holds contact details, not job text
        if desc is None or not text(desc) and desc.css_first("img") is None or heading.startswith("CV"):
            continue
        for p in desc.css("p, li"):
            if CONTACT.search(p.html or ""):
                p.decompose()
        if not CONTACT.search(desc.html or "") and text(desc):
            parts.append((block.css_first(".vacancy-info-title"), desc))
    html = "".join((h.html if h else "") + d.html for h, d in parts)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=html or None,
                    department=value(box, "vacancy__vacancy-department"))
    salary(job, box)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.job-opportunities")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = []
    for row in box.css("div.job-opportunity"):
        a = row.css_first(".vacancy__meta-title a[href]")
        if a is None:
            raise ParseError("vacancy row without a title link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        job = ParsedJob(job_id(url), url, text(a),
                        department=value(row, "vacancy__vacancy-department"))
        salary(job, row)
        jobs.append(job)

    # the pager shows only a window of pages, so fill in everything up to the highest number
    last = 0
    for a in box.css("nav.pager a[href]"):
        query = parse_qs(urlsplit(a.attributes.get("href") or "").query)
        number = query.get("page", ["0"])[0]
        if number.isdigit():
            last = max(last, int(number))
    base = ctx.url.split("?")[0]
    next_urls = [(j.url, "detail") for j in jobs]
    next_urls += [(f"{base}?page={n}", "page") for n in range(1, last + 1)]
    return ParseResult(jobs, complete=last == 0, next_urls=next_urls)
