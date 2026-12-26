"""Parser for the Maag Latvija (miesnieks.lv) career pages."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date

VERSION = "1"


def clean(value: str) -> str:
    return " ".join(value.split())


def slug(url: str) -> str:
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if not parts:
        raise ParseError(f"no job id in {url}")
    return parts[-1]


def split_title(value: str) -> tuple[str, str | None]:
    """'TITLE (CITY)' -> title, city."""
    value = clean(value)
    m = re.match(r"(.+?)\s*\(([^()]+)\)$", value)
    return (m.group(1), m.group(2)) if m else (value, None)


def vacancy_menu(tree: LexborHTMLParser, base: str):
    """The sidebar item 'Vakances', whose submenu holds the open jobs."""
    for li in tree.css("ul.page-menu li.menu-item"):
        a = li.css_first("a")
        url = urljoin(base, (a.attributes.get("href") or "") if a else "")
        if re.match(r"vakances(-\d+)?$", urlsplit(url).path.strip("/").split("/")[-1]):
            return li, url
    raise ParseError("no vacancy menu")


def published(tree: LexborHTMLParser):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            graph = json.loads(script.text()).get("@graph", [])
        except (ValueError, AttributeError):
            continue
        for item in graph:
            if item.get("@type") == "WebPage":
                return parse_date(item.get("datePublished"))
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.page__content")
    heading = content.css_first("h1") if content else None
    if heading is None:
        raise ParseError("no job text")
    # the overview page shares the template but is not a job
    active_parent = tree.css_first("ul.page-menu li.menu-item--parent.menu-item--active")
    if active_parent or re.match(r"vakances(-\d+)?$", slug(ctx.url)):
        raise ParseError("overview page, not a job")
    title, city = split_title(heading.text())
    for node in content.css("h1, .gform_wrapper, form, script, style"):
        node.decompose()
    text = clean(content.text().replace("\xa0", " "))
    for p in content.css("p"):  # the full address is better than the city in the heading
        m = re.match(r"Darba vieta:\s*(.+?)\.?$", clean(p.text()))
        if m:
            city = m.group(1)
            break
    job = ParsedJob(
        external_id=slug(ctx.url), url=ctx.url, title=title, location_raw=city,
        description_html=re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", content.html),
        published_at=published(tree),
    )
    pay = re.search(r"\bno\s+(\d[\d ]*?)\s*(?:EUR\s*)?līdz\s+(\d[\d ]*?)\s*EUR", text)
    if pay:
        job.salary_min, job.salary_max = (number(v.replace(" ", "")) for v in pay.groups())
        job.salary_currency = "EUR"
        if "mēnesī" in text[pay.end():pay.end() + 40]:
            job.salary_period = "month"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", "replace"))
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    menu, overview = vacancy_menu(tree, ctx.url)
    jobs = {}
    for a in menu.css("ul.sub-menu a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if url == overview:
            continue
        title, city = split_title(a.text())
        jobs[url] = ParsedJob(slug(url), url, title, location_raw=city)
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
