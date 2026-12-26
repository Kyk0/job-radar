"""Parser for Avion Express office jobs (careers.avionexpress.aero)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

AMOUNT = r"(\d{1,3}(?:[ \u00a0,.]\d{3})+|\d+)"
# "Salary: from 2600 € to 3900 € (gross)"
SALARY = re.compile(
    rf"salary\s*:?\s*(?:from\s+)?{AMOUNT}\s*(?:€|EUR)?\s*(?:to|-|–)\s*{AMOUNT}\s*(?:€|EUR)", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+\d[\d ()-]{6,}\d")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.netloc != "careers.avionexpress.aero":
        return None
    m = re.fullmatch(r"/careers/([^/]+)/?", parts.path)
    return m.group(1) if m else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.asg-careers-container-single")
    content = box.css_first("div.asgc-description") if box else None
    title = text(box.css_first(".single-inner-header h1")) if box else ""
    ident = job_id(ctx.url)
    if content is None or not title or not ident:
        raise ParseError("not a job page")
    for node in content.css("a.elementor-button-link, a[href^='mailto:'], a[href^='tel:'], form, script, style"):
        node.decompose()
    description = PHONE.sub("", EMAIL.sub("", content.html or "")) if text(content) else None
    job = ParsedJob(ident, ctx.url, title, description_html=description)
    # tags are department then location; the location one is the last
    tags = [text(n) for n in box.css(".job-tag .tag-item")]
    if len(tags) >= 2:
        job.department, job.location_raw = tags[0] or None, tags[-1] or None
    m = SALARY.search(text(content))
    if m:
        low, high = (float(re.sub(r"\D", "", g)) for g in m.groups())
        job.salary_min, job.salary_max, job.salary_currency = low, high, "EUR"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#career-list-div")
    listing = box.css_first("div.career-list") if box else None
    if listing is None:
        raise ParseError("no career list")
    jobs: dict[str, ParsedJob] = {}
    rows = listing.css("div.career")
    for row in rows:
        a = row.css_first(".col-title a[href]")
        if a is None:
            raise ParseError("job row without a link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        ident = job_id(url)
        if not ident:
            continue
        jobs[ident] = ParsedJob(
            ident, url, text(a),
            department=text(row.css_first(".asgc-list-col-2")) or None,
            location_raw=text(row.css_first(".asgc-list-col-3")) or None)
    if not rows and listing.css_first("a[href*='/careers/']"):
        raise ParseError("job links present but no job rows")
    next_urls = [(j.url, "detail") for j in jobs.values()]
    pages = []
    for a in listing.css("ul.pagination a[href]"):
        href = a.attributes.get("href") or ""
        url = urljoin(ctx.url, href)
        if not href.startswith(("#", "javascript:")) and url != ctx.url and url not in pages:
            pages.append(url)
    next_urls += [(u, "page") for u in pages]
    return ParseResult(list(jobs.values()), complete=not pages and ctx.page_type == "listing",
                       next_urls=next_urls)
