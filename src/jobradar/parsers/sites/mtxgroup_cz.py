"""Parser for the MTX Group career site (www.mtxcareer.cz)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\+\d{2,3}(?:\s?\d){8,}|\b\d{3}\s?\d{3}\s?\d{3}\b")
AMOUNT = r"(\d{1,3}[. \xa0]\d{3})"
SALARY = re.compile(AMOUNT + r"\s*(?:Kč)?\s*(?:až|–|-)\s*" + AMOUNT + r"\s*(?:Kč)?\s*/\s*měsíc")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/")
    if not slug or "/" in slug:
        raise ParseError(f"no job id in {url}")
    return slug


def field(node: LexborNode, selector: str, label: str) -> str | None:
    """Value of a '<p><small>Label</small> value</p>' block."""
    for p in node.css(selector):
        value = text(p)
        if value.startswith(label):
            return value[len(label):].strip() or None
    return None


def make_job(url: str, title: str, location: str | None, company: str | None) -> ParsedJob:
    job = ParsedJob(job_id(url), url, title, location_raw=location, department=company)
    m = SALARY.search(title)
    if m:
        job.salary_min, job.salary_max = (float(re.sub(r"\D", "", v)) for v in m.groups())
        job.salary_currency, job.salary_period = "CZK", "month"
    return job


def description(tree: LexborHTMLParser, body: LexborNode) -> str | None:
    for node in body.css(".article-detail__cta, .form, form, script, style"):
        node.decompose()
    # Czech declines names ("Romaně Bulové"), so compare stems of the contact person's name
    stems = [w[:max(3, len(w) - 2)]
             for w in text(tree.css_first(".article-detail__sidebar strong")).split() if len(w) > 2]
    name = re.compile(r"\b(?:" + "|".join(map(re.escape, stems)) + r")\w{0,4}\b") if stems else None
    for node in body.css("li, p, h2, h3, h4"):
        value = text(node)
        if CONTACT.search(value) or (name and len(name.findall(value)) >= min(2, len(stems))):
            node.decompose()
    return body.html if text(body) else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.article-detail")
    title = text(article.css_first("h1")) if article else ""
    body = article.css_first(".article-detail__body") if article else None
    if not title or body is None:
        raise ParseError("not a job page")
    meta = ".article-detail__meta p"
    job = make_job(ctx.url, title, field(article, meta, "Místo"), field(article, meta, "Společnost"))
    published = tree.css_first('meta[property="article:published_time"]')
    if published:
        job.published_at = parse_date(published.attributes.get("content"))
    job.description_html = description(tree, body)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("section#pozice")
    if box is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    # "Load more" only unhides entries (.is-hidden); they are all in the HTML
    for item in box.css("article.article"):
        a = item.css_first(".article__title a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        for label in a.css("small"):
            label.decompose()
        info = ".article__info p"
        job = make_job(url, text(a), field(item, info, "Místo"), field(item, info, "Společnost"))
        jobs[job.external_id] = job
    count = re.search(r"\((\d+)\)", text(box.css_first(".section__title em")))
    expected = int(count.group(1)) if count else None
    if not jobs and expected != 0:
        raise ParseError("vacancy list has no readable entries")
    return ParseResult(list(jobs.values()), expected_count=expected,
                       next_urls=[(j.url, "detail") for j in jobs.values()])
