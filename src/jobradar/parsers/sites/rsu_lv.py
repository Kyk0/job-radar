"""Parser for the vacancies of Riga Stradins University (rsu.lv)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date

VERSION = "1"

JOB_PATH = re.compile(r"^/(?:en/)?(?:vakances|vacancies|jobs-rsu)/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+\s*(?:@|\[at\])\s*[\w-]+(?:\s*(?:\.|\[dot\])\s*[\w-]+)+")
PHONE = re.compile(r"(?:\+371[\s-]*)?\b[26]\d{3}[\s-]?\d{4}\b")


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(article: LexborNode) -> str:
    # the whole advert, whatever its fields are called; .subtitle-grey is the privacy notice
    for junk in article.css(".share-icons-wrapper, .share-icons, .subtitle-grey, img, script, style, form, svg"):
        junk.decompose()
    contacts = ".spamspan, a[href^='mailto:'], a[href^='tel:']"
    for node in article.css("p, li"):
        # short contact lines go whole (names); long blocks only lose the address
        if len(text(node)) < 200 and node.css_first(contacts):
            node.decompose()
    for node in article.css(contacts):
        node.decompose()
    if not text(article):
        return ""
    return PHONE.sub("", EMAIL.sub("", article.html or ""))


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.node--type-vacancies")
    title = text(tree.css_first("h1"))
    if article is None or not title:
        raise ParseError("no vacancy article")
    job = ParsedJob(external_id=job_id(ctx.url), url=ctx.url, title=title)
    job.department = text(article.css_first(".field-department-or-project .field-label + div")) or None
    salary = text(article.css_first(".field-salary-gross .field-label + div"))
    amounts = [number(a.replace(" ", "").replace(",", "."))
               for a in re.findall(r"\d[\d ]*(?:[.,]\d{1,2})?", salary)]
    amounts = [a for a in amounts if a]
    if amounts:
        job.salary_min, job.salary_max = min(amounts), max(amounts)
        if re.search(r"EUR|€", salary, re.I):
            job.salary_currency = "EUR"
    published = tree.css_first("meta[property='article:published_time']")
    if published:
        job.published_at = parse_date(published.attributes.get("content"))
    job.description_html = description(article) or None
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    boxes = tree.css("div.vacancies")
    if not boxes:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    for box in boxes:
        rows = box.css("tbody tr")
        for row in rows:
            a = row.css_first("td.views-field-title a[href]")
            if a is None:
                raise ParseError("vacancy row without a link")
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            jobs[url] = ParsedJob(
                job_id(url), url, text(a),
                department=text(row.css_first("td.views-field-field-department-or-project")) or None)
    # an empty tab holds only a "no vacancies" note; anything else unknown is a redesign
    if not jobs and not all("nav izsludinātu" in text(b) for b in boxes):
        raise ParseError("vacancy list has no rows")
    next_urls = [(url, "detail") for url in jobs]
    return ParseResult(list(jobs.values()), next_urls=next_urls)
