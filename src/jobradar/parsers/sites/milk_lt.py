import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# trailing "(City, City)"; the gender marks "(-a)" / "(-ė)" start with a dash and are kept
LOCATION = re.compile(r"^(.*\S)\s*\(\s*([^()\-–][^()]*)\)$")
NUM = r"(\d{1,3}(?:[ \xa0]\d{3})+|\d+)(?:[.,](\d{1,2}))?"
SALARY = re.compile(rf"(?:{NUM}\s*(?:€|Eur)?\s*[-–]\s*)?{NUM}\s*(?:€|Eur\b)", re.I)


def clean(value: str) -> str:
    return " ".join(value.split())


def job_id(url: str) -> str:
    m = re.search(r"/karjera/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def split_title(label: str) -> tuple[str, str | None]:
    m = LOCATION.match(label)
    return (m.group(1), clean(m.group(2))) if m else (label, None)


def number(whole: str | None, fraction: str | None) -> float | None:
    if whole is None:
        return None
    return float(re.sub(r"\s", "", whole) + "." + (fraction or "0"))


def add_salary(job: ParsedJob, content: str) -> None:
    # only look after the salary heading, so that bonuses elsewhere are not taken for pay
    head = re.search(r"(Atlyginimas|Darbo užmokestis|Atlygis)\s*:", content, re.I)
    if not head:
        return
    part = content[head.end():head.end() + 250]
    m = SALARY.search(part)
    if not m:
        return
    low, high = number(m[1], m[2]), number(m[3], m[4])
    before = part[:m.start()].lower()
    if low is None:
        if re.search(r"\biki\s*$", before):
            job.salary_max = high
        else:
            job.salary_min = high
            if not re.search(r"\bnuo\s*$", before):
                job.salary_max = high
    else:
        job.salary_min, job.salary_max = low, high
    job.salary_currency = "EUR"
    after = part[m.end():m.end() + 20].lower()
    if "mėn" in after:
        job.salary_period = "month"
    elif "val" in after:
        job.salary_period = "hour"


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    page = tree.css_first("div.elementor-location-single.type-karjera")
    if page is None:
        raise ParseError("no job page")
    heading = page.css_first("span.elementor-divider__text")
    content = page.css_first(".elementor-widget-theme-post-content .elementor-widget-container")
    if heading is None or content is None:
        raise ParseError("no job title or text")
    title, location = split_title(clean(heading.text()))
    published = None
    for script in tree.css('script[type="application/ld+json"]'):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            published = parse_date(m.group(1))
            break
    job = ParsedJob(job_id(ctx.url), ctx.url, title, location_raw=location,
                    description_html=content.inner_html.strip(), published_at=published)
    add_salary(job, clean(content.text(separator=" ")))
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".elementor-widget-jet-listing-grid .jet-listing-grid__items")
    empty = tree.css_first(".elementor-widget-jet-listing-grid .jet-listing-not-found")
    if box is None:
        if empty is None:
            raise ParseError("no vacancy list")
        return ParseResult([])
    jobs = {}
    for item in box.css(".jet-listing-grid__item"):
        a = item.css_first("a.jet-listing-dynamic-link__link[href*='/karjera/']")
        if a is None:
            raise ParseError("vacancy card without a job link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title, location = split_title(clean(a.text()))
        jobs[url] = ParsedJob(job_id(url), url, title, location_raw=location)
    # further pages are loaded by script and have no address, so only flag the list as partial
    pages = box.attributes.get("data-pages") or "1"
    complete = not (pages.isdigit() and int(pages) > 1)
    return ParseResult(list(jobs.values()), complete=complete,
                       next_urls=[(url, "detail") for url in jobs])
