"""Parser for https://www.icomtransport.cz/kariera/"""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def job_id(url: str) -> str:
    m = re.fullmatch(r"/kariera/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(tree: LexborHTMLParser) -> str:
    # contact blocks hold phones and e-mails
    for node in tree.css(".b-accordion__answer--contact, .b-contact, .b-accordion__toggle"):
        node.decompose()
    parts = []
    selector = (".b-intro-position__content, .b-intro-position__benefits, "
                ".b-accordion__question, .b-accordion__answer")
    for node in tree.css(selector):
        if text(node):
            parts.append(node.html)
    out = "\n".join(parts)
    out = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", out)
    return re.sub(r"(\+420[\s\xa0]*)?\b\d{3}[\s\xa0]\d{3}[\s\xa0]\d{3}\b", "", out)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    heading = tree.css_first("h1.b-intro-position__title")
    if heading is None:
        raise ParseError("no position heading")
    title = re.sub(r"^chci být\s+", "", text(heading), flags=re.I)
    job = ParsedJob(job_id(ctx.url), ctx.url, title)
    pay = re.search(r"plat\D{0,20}?(\d{1,3}(?:[ .]?\d{3})+)(?:\s*\+[\d .]+)?\s*Kč",
                    text(tree.css_first(".b-intro-position__benefits")), flags=re.I)
    if pay:
        job.salary_min = float(re.sub(r"\D", "", pay.group(1)))
        job.salary_currency = "CZK"
        job.salary_period = "month"
    job.description_html = description(tree) or None
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    cards = tree.css("article.b-bnr--position")
    if not cards:
        raise ParseError("no position list")
    jobs = {}
    for card in cards:
        link = card.css_first("a.b-bnr__btn[href]")
        if link is None:
            raise ParseError("position card without link")
        # "Práce v ..." cards are whole work areas (they link to a job board), not one job
        if text(card.css_first("h2")).lower().startswith("práce v"):
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        jobs[url] = ParsedJob(job_id(url), url, text(link))
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
