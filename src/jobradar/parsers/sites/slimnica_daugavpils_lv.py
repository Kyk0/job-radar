"""Parser for the vacancies of Daugavpils regional hospital (care staff list)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"[Tt]ālr(?:unis|\.)|\+371[\s\d]{8,}")
AMOUNT = r"(\d(?:[\d \xa0]*\d)?(?:[.,]\d{1,2})?)"
SALARY = re.compile(AMOUNT + r"(?:\s*(?:[-–—]|līdz)\s*" + AMOUNT + r")?\s*(?:EUR|€|eiro)")


def job_id(url: str) -> str:
    m = re.search(r"/vakances/[^/?#]+/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def number(value: str) -> float:
    return float(re.sub(r"\s", "", value).replace(",", "."))


def description(article: LexborNode) -> str:
    # phone lines go entirely; e-mail addresses are cut out of the text that is kept
    for node in article.css("p, li"):
        if PHONE.search(text(node)):
            node.decompose()
    for node in article.css("a[href^='mailto:'], a[href^='tel:'], script, style, form, .back-btn"):
        node.decompose()
    parts = []
    for item in article.css(".vacancy-data-item"):
        title, content = item.css_first(".item-title"), item.css_first(".item-content")
        if content is not None and text(content):
            parts.append((f"<h4>{text(title)}</h4>" if text(title) else "") + content.html)
    extra = article.css_first(".entry-content")
    if extra is not None and text(extra):
        parts.append(extra.html)
    return EMAIL.sub("", "".join(parts))


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("main article.type-vacancies")
    if article is None:
        raise ParseError("no vacancy article")
    title = text(article.css_first(".entry-title"))
    if not title:
        raise ParseError("no job title")
    body_html = description(article)
    plain = text(LexborHTMLParser(body_html).body)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=body_html,
                    location_raw="Daugavpils")
    for script in tree.css("script[type='application/ld+json']"):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            job.published_at = parse_date(m.group(1))
            break
    term = re.search(r"uz (?:ne)?noteiktu laiku", plain)
    if term:
        job.employment_type = term.group(0)
    pay = re.search(r"(?:alg|atalgojum)[^;.]{0,60}?" + SALARY.pattern, plain)
    if pay:
        job.salary_min = number(pay.group(1))
        job.salary_max = number(pay.group(2)) if pay.group(2) else job.salary_min
        job.salary_currency = "EUR"
        if "mēneš" in plain[max(0, pay.start() - 30):pay.end() + 30]:
            job.salary_period = "month"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    box = tree.css_first("main#main")
    if box is None or box.css_first(".entry-title, article.type-vacancies") is None:
        raise ParseError("no vacancy list")
    department = text(box.css_first("header .entry-title")) or None
    jobs = []
    for article in box.css("article.type-vacancies"):
        a = article.css_first("h5 a[href], h4 a[href], h3 a[href], h2 a[href], a[href]")
        if a is None:
            raise ParseError("vacancy without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, text(a), department=department))
    pages = [urljoin(ctx.url, a.attributes.get("href") or "")
             for a in tree.css("#primary a.page-numbers[href], #primary .nav-links a[href]")]
    next_urls = [(url, "page") for url in dict.fromkeys(pages)]
    next_urls += [(j.url, "detail") for j in jobs]
    return ParseResult(jobs, next_urls=next_urls)
