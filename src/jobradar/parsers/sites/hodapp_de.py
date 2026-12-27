"""Parser for the Hodapp (DE) career site (WordPress, Enfold theme)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# Everything from here on in an advert is the "how to apply / contact" part.
CONTACT_START = re.compile(
    r"Bereit für den nächsten|Ansprechpartner|Interesse geweckt|Haben wir (Ihr|Dein)|"
    r"(Dann )?(kontaktieren|bewerben) (Sie|Dich)|(Ihre|Deine) Bewerbung", re.I)
PERSONAL = re.compile(
    r"@|E-Mail\s*:|Telefon\s*:|WhatsApp\s*:|\bTel\.|\b(Frau|Herrn?)\s+[A-ZÄÖÜ]|\+49|\b0\d{3,5}\s*[/–-]?\s*\d{3,}")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/").split("/")[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def location(title: str) -> str | None:
    m = re.search(r"\b(?:Niederlassung|Standort)\s+(?:in\s+)?([A-ZÄÖÜ][\wäöüß-]+)", title)
    return m.group(1) if m else None


def employment(title: str) -> str | None:
    if re.search(r"Voll-?\s*(oder|und|/)\s*Teilzeit", title, re.I):
        return "Vollzeit oder Teilzeit"
    m = re.search(r"Vollzeit|Teilzeit|Minijob|Werkstudent|Praktikum|Ausbildung|Auszubildende", title, re.I)
    return m.group(0) if m else None


def description(content: LexborNode) -> str:
    parts = []
    child = content.child
    while child is not None:
        tag, words = child.tag, text(child)
        # short lines only: a long intro may mention applications without being the contact part
        if tag == "hr" or (len(words) < 250 and CONTACT_START.search(words)):
            break
        if not tag.startswith("-") and words and not PERSONAL.search(words):
            if child.css_first("a.bewerbungslink") is None and "bewerbungslink" not in (child.attributes.get("class") or ""):
                parts.append(child.html)
        child = child.next
    return "\n".join(parts)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("body.single-post main article.post-entry")
    if article is None:
        raise ParseError("not a job page")
    title = text(article.css_first("h1.post-title"))
    content = article.css_first("div.entry-content")
    if not title or content is None:
        raise ParseError("no job title or text")
    time = article.css_first("time[datetime]")
    body = description(content)
    kind = employment(title)
    if kind is None and re.search(r"Vollzeitstelle|in Vollzeit", body):
        kind = "Vollzeit"
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=body, location_raw=location(title), employment_type=kind,
        published_at=parse_date(time.attributes.get("datetime")) if time else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    boxes = tree.css("div.av-alb-blogposts")
    if not boxes:
        raise ParseError("no job list")
    host = urlsplit(ctx.url).netloc
    jobs: dict[str, ParsedJob] = {}
    pages: dict[str, None] = {}
    for box in boxes:
        for article in box.css("article.post-entry"):
            a = article.css_first(".post-title a[href]")
            if a is None:
                continue
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            title = text(a)
            if urlsplit(url).netloc != host or not title:
                continue
            time = article.css_first("time[datetime]")
            jobs[url] = ParsedJob(
                job_id(url), url, title, location_raw=location(title), employment_type=employment(title),
                published_at=parse_date(time.attributes.get("datetime")) if time else None)
    for a in tree.css(".pagination a[href]"):
        pages[urljoin(ctx.url, a.attributes.get("href") or "")] = None
    next_urls = [(u, "page") for u in pages if u != ctx.url]
    next_urls += [(u, "detail") for u in jobs]
    return ParseResult(list(jobs.values()), next_urls=next_urls)
