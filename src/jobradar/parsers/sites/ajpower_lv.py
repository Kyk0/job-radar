"""AJ Power (LV) career pages."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.fullmatch(r"/lv/karjera/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def scrub(markup: str) -> str:
    """Drop contact e-mails and phone numbers that may appear in the job text."""
    markup = re.sub(r"<a\b[^>]*href=\"(?:mailto|tel):[^>]*>.*?</a>", "", markup, flags=re.S)
    markup = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", markup)
    return re.sub(r"\+371[\s\d-]{8,12}|\b[26]\d{7}\b", "", markup)


def salary(value: str) -> dict:
    # Amounts may be written as "5 000"; the word before EUR excludes turnover figures.
    num = r"(\d{1,2}[ \xa0]?\d{3}|\d{3,5})"
    m = re.search(rf"no {num} līdz {num} (?:EUR|eiro|€)", value)
    if not m:
        return {}
    low, high = (float(re.sub(r"\s", "", g)) for g in m.groups())
    period = "month" if "mēnesī" in value[m.end():m.end() + 40] else None
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": period}


def parse_detail(tree: LexborHTMLParser, body: bytes, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1.sp-vac__title"))
    content = tree.css_first("div.sp-vac__items")
    if not title or content is None:
        raise ParseError("no job title or text")
    plain = text(content)
    published = re.search(rb'"datePublished"\s*:\s*"([^"]+)"', body)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=scrub(content.html),
        published_at=parse_date(published.group(1).decode()) if published else None,
        employment_type="Pilna slodze" if re.search(r"[Pp]ilnas slodzes darb", plain) else None,
        **salary(plain),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, body, ctx)
    box = tree.css_first("section.b-vac")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = []
    cards = box.css("article.vacancy")
    for card in cards:
        link = card.css_first("a.vacancy__more[href]") or card.css_first("a[href]")
        title = text(card.css_first(".vacancy__title"))
        if link is None or not title:
            raise ParseError("vacancy card without link or title")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, title))
    # Job links without recognised cards mean the markup changed.
    if not cards and box.css_first("a[href*='/karjera/']"):
        raise ParseError("unknown vacancy markup")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
