"""Parser for the UPB (Latvia) career site, https://www.upb.lv/karjera"""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

FULL_LIST = "/karjera/vakances"
JOB_PATH = re.compile(r"/karjera/vakances/([^/?#]+)/?$")
AMOUNT = r"(\d{1,3}(?:[ \u00a0]\d{3})+|\d+)(?:[.,](\d{1,2}))?"
SALARY = re.compile(
    rf"{AMOUNT}(?:\s*(?:EUR|€))?(?:\s*(?:līdz|-|–|—)\s*{AMOUNT})?\s*(?:EUR\b|€|eiro\b)", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def amount(whole: str | None, cents: str | None) -> float | None:
    if whole is None:
        return None
    return float(re.sub(r"\s", "", whole) + "." + (cents or "0"))


def add_salary(job: ParsedJob, content: LexborNode) -> None:
    for node in content.css("li, p"):
        line = text(node)
        low = line.lower()
        if not any(word in low for word in ("atalgojum", "alga", "algu", "likme")):
            continue
        m = SALARY.search(line)
        if not m:
            continue
        first, second = amount(m[1], m[2]), amount(m[3], m[4])
        upper_only = second is None and re.search(r"līdz\s*$", line[:m.start()], re.I)
        job.salary_min = None if upper_only else first
        job.salary_max = first if upper_only else second
        job.salary_currency = "EUR"
        if "stund" in low:
            job.salary_period = "hour"
        elif "mēne" in low:
            job.salary_period = "month"
        return


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("main h1"))
    content = tree.css_first("main div.text-content")
    if not title or content is None:
        raise ParseError("no job title or text")
    attrs = {}
    for item in tree.css("li.reference-article--attribute"):
        name = text(item.css_first(".reference-article--attribute-name"))
        attrs[name] = text(item.css_first(".reference-article--attribute-value"))
    # drop any block with contact details
    for node in content.css("p, li"):
        if re.search(r"@|\(abols\)|\+371|(?:tālr|tel)\.", node.html or "", re.I):
            node.decompose()
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=content.html if text(content) else None,
        location_raw=attrs.get("Lokācija") or None,
        department=attrs.get("Kategorija") or None,
    )
    add_salary(job, content)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    cards = tree.css("main a.vacancy[href]")
    if not cards and tree.css_first("main .vacancies-list") is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    for a in cards:
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        key = job_id(url)
        title = text(a.css_first(".vacancy--title"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[key] = ParsedJob(key, url, title,
                              location_raw=text(a.css_first(".vacancy--place")) or None)
    # /karjera is only a teaser: the full list is on /karjera/vakances
    full = urlsplit(ctx.url).path.rstrip("/") == FULL_LIST
    next_urls = [] if full else [(urljoin(ctx.url, FULL_LIST), "page")]
    next_urls += [(job.url, "detail") for job in jobs.values()]
    return ParseResult(list(jobs.values()), complete=full, next_urls=next_urls)
