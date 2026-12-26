"""Parser for the career blog of Leserkreis Daheim (Shopify blog)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"^/blogs/karriere-und-jobs/(?!tagged/)([^/]+)/?$")
CONTACT = re.compile(r"Ansprechpartner|Ansprechperson|Kontaktperson|[\w.+-]+@[\w-]+\.\w+|"
                     r"\b(?:Tel|Telefon|Fon|Mobil)\b\.?\s*:?\s*[+(\d]|\b(?:Herrn?|Frau) [A-ZÄÖÜ]")


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def split_title(full: str) -> tuple[str, str | None]:
    """Titles end in ' - CITY'; the place is the part written in capitals."""
    for m in re.finditer(r"\s+[-–—]\s+", full):
        place = full[m.end():]
        if place == place.upper() and re.search(r"[A-ZÄÖÜ]{3}", place):
            return full[:m.start()], place
    return full, None


def employment(value: str) -> str | None:
    found = [name for name, pattern in (("Vollzeit", r"Vollzeit"), ("Teilzeit", r"Teilzeit"),
                                        ("Minijob", r"Minijob|geringfügig"))
             if re.search(pattern, value, re.I)]
    return ", ".join(found) or None


def parse_detail(tree: LexborHTMLParser, body: bytes, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("article .article__content")
    heading = tree.css_first("article h1")
    if content is None or heading is None:
        raise ParseError("no job article")
    title, place = split_title(text(heading))
    # drop apply buttons and anything naming a contact person
    for node in content.css("a.button, a[href^='mailto:'], a[href^='tel:'], script, style"):
        node.decompose()
    for node in content.css("p, li, h2, h3, h4"):
        if CONTACT.search(text(node)):
            node.decompose()
    html = content.html if text(content) else None
    if html and CONTACT.search(text(content)):
        html = CONTACT.sub("", html)
    date = re.search(rb'"datePublished"\s*:\s*"([^"]+)"', body)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, location_raw=place,
        description_html=html, employment_type=employment(f"{title} {text(content)}"),
        published_at=parse_date(date.group(1).decode()) if date else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, body, ctx)
    box = tree.css_first("section[data-section-type='blog']")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for a in box.css(".article-item__title a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        title, place = split_title(text(a))
        if re.search(r"Initiativbewerbung", title, re.I):
            continue
        slug = job_id(url)
        jobs[slug] = ParsedJob(slug, url, title, location_raw=place, employment_type=employment(title))
    if not jobs and box.css_first(".article-item") is not None:
        raise ParseError("list items without job links")
    pages = [urljoin(ctx.url, a.attributes.get("href") or "") for a in box.css(".pagination a[href]")]
    next_urls = [(url, "page") for url in dict.fromkeys(pages)]
    next_urls += [(job.url, "detail") for job in jobs.values()]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
