"""Parser for the Irado career site (NL)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# blocks that name a contact person, e-mail address or phone number
CONTACT = re.compile(
    r"@|\b0\d(?:[\s().-]*\d){8}|\+31|contact\s+(?:op|opnemen)|neem\b.{0,60}\bcontact|\bbel(?:len)?\s+(?:dan\s+|gerust\s+)?(?:met|naar)\b",
    re.I | re.S)
SALARY = re.compile(r"€\s*(\d{1,2}\.?\d{3})(?:,-|,\d\d)?[^€]{0,30}€\s*(\d{1,2}\.?\d{3})")


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/vacature/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def meta(node, name: str) -> str | None:
    value = text(node.css_first(f".meta_data-item-job-{name}"))
    return value if value.strip("–- ") else None


def fields(node) -> dict:
    return {"location_raw": meta(node, "location"), "department": meta(node, "department"),
            "employment_type": meta(node, "hours")}


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("main article")
    title = text(article.css_first("h1")) if article else ""
    if not title:
        raise ParseError("no job article")
    info = fields(article)
    for node in article.css("h1, .job_offer-meta_data, .gform_wrapper, form, script, style, figure, img, iframe"):
        node.decompose()
    for node in article.css("p, li"):
        value = text(node)
        # the second test catches the caption of the embedded video
        if CONTACT.search(value) or value.startswith("Video van"):
            node.decompose()
    body = (article.inner_html or "").strip()
    job = ParsedJob(job_id(ctx.url), ctx.url, title,
                    description_html=body if text(article) else "", **info)
    stamp = tree.css_first('script[type="application/ld+json"]')
    found = re.search(r'"datePublished"\s*:\s*"([^"]+)"', stamp.text()) if stamp else None
    if found:
        job.published_at = parse_date(found.group(1))
    pay = SALARY.search(text(article))
    if pay:
        job.salary_min, job.salary_max = (float(v.replace(".", "")) for v in pay.groups())
        job.salary_currency = "EUR"
        # amounts of this size are monthly wages
        if 1000 <= job.salary_min <= job.salary_max < 15000:
            job.salary_period = "month"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("nav.block-links-jobs")
    if box is None:
        if re.search(r"geen (openstaande )?vacatures", text(tree.css_first("main")), re.I):
            return ParseResult([])
        raise ParseError("no vacancy list")
    jobs = {}
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    for a in box.css("a.block-link-item[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc.removeprefix("www.") != host or "/vacature/" not in url:
            continue
        title = text(a.css_first(".block-link-item-title"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(job_id(url), url, title, **fields(a))
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
