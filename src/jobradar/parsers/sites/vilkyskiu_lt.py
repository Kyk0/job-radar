"""Parser for the Vilkyškių Pieninė career pages (vilvigroup.lt)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# trailing "(City)"; gender markers such as "(-ė)" or "(a)" do not start with a capital
PLACE = re.compile(r"\s*\(\s*([A-ZĄČĘĖĮŠŲŪŽ][^()]*)\)\s*$")
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\+\s?370[\s\d()-]{6,}|\btel\.|\b8[\s-]?6\d{2}[\s-]?\d{5}", re.I)
SALARY = re.compile(r"(\d[\d ]*(?:[.,]\d+)?)(?:\s*(?:-|–|—|iki)\s*(\d[\d ]*(?:[.,]\d+)?))?\s*(?:€|Eur)", re.I)


def clean(s: str) -> str:
    return " ".join(s.split())


def job_id(url: str) -> str:
    m = re.search(r"/karjera/([^/]+)/?$", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def split_title(raw: str) -> tuple[str, str | None]:
    raw = clean(raw)
    m = PLACE.search(raw)
    if m:
        return raw[:m.start()], m.group(1).strip()
    return raw, None


def amount(s: str | None) -> float | None:
    return float(s.replace(" ", "").replace(",", ".")) if s else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    post = tree.css_first("div.single-post, div[data-elementor-type='single-post']")
    content = tree.css_first(".elementor-widget-theme-post-content .elementor-widget-container")
    heading = (post or tree).css_first("span.elementor-divider__text")
    if content is None or heading is None:
        raise ParseError("no job title or text")
    title, place = split_title(heading.text())

    # drop the lines that carry contact details
    for node in content.css("p, li"):
        if CONTACT.search(node.text(separator=" ")):
            node.decompose()
    text = clean(content.text(separator=" "))

    # the "Darbo vieta" paragraph is more exact than the title
    for p in content.css("p"):
        m = re.match(r"Darbo vieta\s*:?\s*(.+)", clean(p.text(separator=" ")))
        if m:
            place = m.group(1)
            break

    job = ParsedJob(job_id(ctx.url), ctx.url, title, location_raw=place,
                    description_html=content.inner_html.strip() if text else None)

    for script in tree.css("script[type='application/ld+json']"):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            job.published_at = parse_date(m.group(1))
            break

    start = text.find("Atlyginimas")
    m = SALARY.search(text, start) if start >= 0 else None
    if m:
        job.salary_min = amount(m.group(1))
        job.salary_max = amount(m.group(2)) or job.salary_min
        job.salary_currency = "EUR"
        tail = text[m.end():m.end() + 12].lower()
        if "mėn" in tail:
            job.salary_period = "month"
        elif "val" in tail:
            job.salary_period = "hour"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    grid = tree.css_first(".elementor-widget-jet-listing-grid .jet-listing-grid")
    if grid is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for a in grid.css(".jet-listing-grid__item a[href*='/karjera/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        label = a.css_first(".jet-listing-dynamic-link__label")
        # share buttons also contain the job address, but not as a path
        if label is None or not re.search(r"/karjera/[^/]+/?$", urlsplit(url).path):
            continue
        title, place = split_title(label.text())
        jobs[url] = ParsedJob(job_id(url), url, title, location_raw=place)
    # an empty grid is valid; items without recognisable links are a redesign
    if not jobs and grid.css_first(".jet-listing-grid__item") is not None:
        raise ParseError("job items without job links")

    items = grid.css_first(".jet-listing-grid__items")
    pages = items.attributes.get("data-pages") if items else None
    # further pages load by script, so they cannot be requested as addresses
    complete = not (pages and pages.isdigit() and int(pages) > 1)
    return ParseResult(list(jobs.values()), complete=complete,
                       next_urls=[(url, "detail") for url in jobs])
