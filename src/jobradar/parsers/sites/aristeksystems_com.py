"""Parser for the Aristek Systems career pages."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
HOSTS = {"aristeksystems.com", "www.aristeksystems.com"}


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str | None:
    parts = urlsplit(url)
    m = re.fullmatch(r"/career/([^/]+)/?", parts.path)
    return m.group(1) if m and parts.hostname in HOSTS else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    slug = job_id(ctx.url)
    title = text(tree.css_first('h1[class*="heroVacancy-module--section-title"]'))
    body = tree.css_first('[class*="vacancyPageContent-module--wrap-description"]')
    if not slug or not title or body is None:
        raise ParseError("not a vacancy page")
    html = body.html
    # benefits sit in a sibling block that also holds a "all vacancies" button
    for node in tree.css('[class*="vacancyPageContent-module--title-benefits"], '
                         '[class*="vacancyPageContent-module--text-benefits"]'):
        html += node.html
    job = ParsedJob(slug, ctx.url, title, description_html=html)
    # tags mix seniority, workplace, schedule and experience
    for tag in map(text, tree.css('[class*="heroVacancy-module--tag--"]')):
        low = tag.lower()
        if low in ("remote", "hybrid", "onsite", "on-site", "office"):
            job.workplace = "onsite" if low in ("onsite", "on-site", "office") else low
            job.location_raw = tag
        elif re.search(r"\b(full|part)[ -]?time\b|\bintern(ship)?\b|\bcontract\b", low):
            job.employment_type = tag
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    row = tree.css_first('[class*="sectionVacancies-module--row"]')
    if row is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    for a in row.css('a[class*="sectionVacancies-module--link"][href]'):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        slug = job_id(url)
        title = text(a.css_first('[class*="sectionVacancies-module--title"]'))
        if slug and title:
            jobs[slug] = ParsedJob(slug, url, title)
    # an empty result is only trusted when the page itself says the list is empty
    if not jobs and row.attributes.get("data-empty") != "true":
        raise ParseError("vacancy list not recognised")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
