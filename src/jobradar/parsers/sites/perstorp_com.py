"""Parser for the Perstorp AB career site."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+\s?\d|\b0)[\d ()\-–\xa0]{6,}\d")
# sentences that introduce a named contact person, in the languages the adverts use
CONTACT = re.compile(
    r"contact (opnemen met|person\b)|neem contact|kontakta\b|kontakt med|kontaktperson|ansprechpartner|"
    r"(please|you can|feel free to) contact\b|(wende dich|wenden sie sich) an\b|contactpersoon", re.I)


def job_id(url: str) -> str:
    m = re.search(r"/careers/open_positions/([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def private(node: LexborNode) -> bool:
    s = text(node)
    return bool(EMAIL.search(s) or PHONE.search(s) or CONTACT.search(s)
                or node.css_first(".__cf_email__, a[href^='mailto:'], a[href^='tel:'], a[href*='email-protection']"))


def clean(node: LexborNode) -> str:
    # whole blocks are removed so that names go together with the address or number
    for selector in ("p", "li", "h2, h3, h4, h5"):
        for el in node.css(selector):
            if private(el):
                el.decompose()
    if private(node):  # contact data in loose text outside any block: publish nothing
        return ""
    return node.html


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    body = tree.css_first("div.o-article__rte")
    title = text(tree.css_first("main h1"))
    if body is None or not title:
        raise ParseError("no job text")
    location = text(tree.css_first("main div[class*='width-33@md'] > p > span")) or None
    salary = {}
    m = re.search(r"€\s*([\d.]+,\d\d)\s*[–-]\s*€\s*([\d.]+,\d\d)\s*bruto per maand", text(body))
    if m:
        low, high = (float(v.replace(".", "").replace(",", ".")) for v in m.groups())
        salary = {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": "month"}
    preamble = tree.css_first("p.o-article__preamble")
    description = (clean(preamble) if preamble else "") + clean(body)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, location_raw=location,
                    description_html=description, **salary)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.m-open-positions")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for item in box.css("li.m-open-positions__item"):
        link = item.css_first(".m-open-positions__title a[href]")
        if link is None:
            raise ParseError("job without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        location = department = None
        for info in item.css("p.m-open-positions__info"):
            if info.css_first(".m-open-positions__icon"):
                location = text(info) or None
            elif info.css_first("span") is None:  # the due date has a span
                department = text(info) or department
        jobs.append(ParsedJob(job_id(url), url, text(link), location_raw=location, department=department))
    amount = re.match(r"\d+", text(box.css_first(".m-open-positions__amount")))
    expected = int(amount.group()) if amount else None
    if not jobs and expected != 0:
        raise ParseError("empty job list without a zero count")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs], expected_count=expected)
