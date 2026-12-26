"""Parser for the Tournaire (FR) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/offres-emploi/([^/?#]+)/?$")
SALARY = re.compile(
    r"Rémunération\s*:?[^€]{0,40}?(\d[\d ]*)\s*€\s*(?:et|à|-)\s*(\d[\d ]*)\s*€\s*(?:bruts?)?\s*(?:/|par )\s*(an|mois)",
    re.I,
)
# contact details must never end up in the output
CONTACT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?:\+33|\b0)\s?[1-9](?:[ .-]?\d\d){4}\b")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node, selector: str) -> str | None:
    found = node.css_first(selector)
    return (" ".join(found.text(separator=" ").split()) or None) if found else None


def parse_detail(tree: LexborHTMLParser, url: str) -> ParseResult:
    title = text(tree, "h1.page-job-offer__header-title")
    content = tree.css_first("div.page-job-offer__content")
    if not title or content is None:
        raise ParseError("no job title or text")
    job = ParsedJob(
        external_id=job_id(url), url=url, title=title,
        description_html=CONTACT.sub("", content.html),
        location_raw=text(tree, ".page-job-offer__header-geolocation-text"),
        employment_type=text(tree, ".page-job-offer__header-type-text"),
    )
    plain = " ".join(content.text(separator=" ").split())
    m = SALARY.search(plain)
    if m:
        low, high = (float(m.group(i).replace(" ", "")) for i in (1, 2))
        job.salary_min, job.salary_max, job.salary_currency = low, high, "EUR"
        job.salary_period = "year" if m.group(3).lower() == "an" else "month"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx.url)

    box = tree.css_first("div.block-job-offer")
    if box is None:
        raise ParseError("no job offer block")
    jobs = {}
    cards = box.css(".card-job-offer")
    for card in cards:
        link = card.css_first("a[href]")
        if link is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        title = text(card, ".card-job-offer__title")
        if not title:
            raise ParseError("job card without title")
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=title,
            location_raw=text(card, ".card-job-offer__geolocation-text"),
            employment_type=text(card, ".card-job-offer__type-text"),
        )
    # offer links without any recognised card mean the markup changed
    if not cards and box.css_first("a[href*='/offres-emploi/']"):
        raise ParseError("job cards not recognised")
    result = list(jobs.values())
    return ParseResult(result, next_urls=[(j.url, "detail") for j in result])
