"""Parser for the Fosfa career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# pay at the end of a title, e.g. "– 33.000 Kč – 42.000 Kč" or "60.000 Kč až 100.000 Kč"
AMOUNT = r"(\d{1,3}(?:[. ]\d{3})+|\d+)"
PAY = re.compile(rf"\s*(?:[–—-]\s*)?{AMOUNT}\s*(?:Kč)?\s*(?:[–—-]|až)\s*{AMOUNT}\s*Kč.*$")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator="").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def make_job(url: str, heading: str) -> ParsedJob:
    job = ParsedJob(job_id(url), url, PAY.sub("", heading).strip())
    pay = PAY.search(heading)
    if pay:
        low, high = (float(re.sub(r"\D", "", v)) for v in pay.groups())
        job.salary_min, job.salary_max, job.salary_currency = low, high, "CZK"
        job.salary_period = "hour" if high < 1000 else "month"
    return job


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("main div.entry-content")
    title = text(tree.css_first("h1.entry-title"))
    if content is None or not title:
        raise ParseError("no job text")
    # the second column holds the menu of sibling jobs
    box = content.css_first("div.wp-block-column") or content
    for node in box.css("script, style, form, .wp-block-fosfa-theme-siblingsmenu, "
                        ".wp-block-kadence-advancedbtn"):
        node.decompose()
    for node in box.css("p, li"):
        value = text(node)
        # drop the back link and anything with contact details
        if (value.startswith("Zpět na") or re.search(r"[\w.+-]+@[\w-]+\.\w+", value)
                or re.search(r"(?:\+420\s*)?\b\d{3} \d{3} \d{3}\b", value)):
            node.decompose()
    job = make_job(ctx.url, title)
    job.description_html = box.html
    for p in box.css("p"):
        if text(p).startswith("Místo výkonu práce"):
            value = text(p).partition(":")[2].strip()
            sibling = p.next
            while not value and sibling is not None:
                if sibling.tag in ("ul", "p"):
                    value = text(sibling.css_first("li") or sibling)
                sibling = sibling.next
            job.location_raw = value or None
            break
    if "zkrácený úvazek" in title.lower():
        job.employment_type = "zkrácený úvazek"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("main div.entry-content div.kt-tabs-content-wrap")
    if box is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    department = None
    # headings and links in document order
    for node in box.css("h4, a[href]"):
        if node.tag == "h4":
            department = text(node) or None
            continue
        url = urljoin(ctx.url, node.attributes.get("href") or "").split("#")[0]
        heading = text(node)
        parts = urlsplit(url)
        # empty links are leftovers of removed jobs; some jobs live outside /volne-pozice/
        if not heading or parts.netloc != urlsplit(ctx.url).netloc:
            continue
        if "/volne-pozice/" not in parts.path and not PAY.search(heading):
            continue
        job = make_job(url, heading)
        job.department = department
        if job.title and url != ctx.url:
            jobs.setdefault(job.external_id, job)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
