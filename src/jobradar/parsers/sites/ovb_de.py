"""OVB Holding (DE): TYPO3 news-based job list."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_PATH = re.compile(r"/stellenangebote/stelle/([^/?#]+?)\.html$")
# Paragraphs about how to apply name the HR contact and the postal address.
CONTACT = re.compile(
    r"Ansprechpartner|Kontakt mit|Bei (Rück)?[Ff]ragen|interessiert\?|Karriereportal|Bewerbung|"
    r"Personalabteilung|@|Jetzt bewerben|Telefon:|Tel\.|^OVB [\w ]{0,40}AG$")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator="").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("div.news-single")
    title = text(article.css_first("h1")) if article else ""
    if not title:
        raise ParseError("no job article")

    # The address block under the advert gives the place of work.
    city = re.search(r"\b\d{5}\s+([A-ZÄÖÜ][\wäöüß-]+)", text(article.css_first("section.careerOutry")))
    time = article.css_first("time[datetime]")

    # section.blogText is the general company intro; the advert is in the content sections.
    parts = []
    for section in article.css("section.text"):
        for p in section.css("p, h4, h5"):
            if CONTACT.search(text(p)) or p.css_first("a[href^='mailto:'], a[href^='tel:']"):
                p.decompose()
        for box in section.css("article div.row > div"):
            if text(box):
                parts.append(box.inner_html.strip())

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(parts) or None,
        location_raw=city.group(1) if city else None,
        published_at=parse_date(time.attributes.get("datetime")) if time else None,
    )], complete=False)


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    sections = tree.css("section.newsSection")
    if not sections:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for section in sections:
        for card in section.css("div.card"):
            a = card.css_first("a.h4[href]")
            if a is None:
                continue
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            m = JOB_PATH.search(urlsplit(url).path)
            # "Initiativbewerbung" is an open application, not a job.
            if not m or urlsplit(url).netloc != urlsplit(ctx.url).netloc or "initiativ" in m.group(1):
                continue
            time = card.css_first("time[datetime]")
            jobs[m.group(1)] = ParsedJob(
                m.group(1), url, text(a),
                published_at=parse_date(time.attributes.get("datetime")) if time else None)

    pages = [urljoin(ctx.url, a.attributes.get("href") or "")
             for a in tree.css("section.blogNewsWidgetPaginator a[href]")]
    next_urls = [(u, "page") for u in dict.fromkeys(pages) if u != ctx.url]
    next_urls += [(j.url, "detail") for j in jobs.values()]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
