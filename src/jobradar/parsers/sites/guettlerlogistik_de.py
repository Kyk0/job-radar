import html
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
PREFIX = "/karriere/stellenangebote/"
APPLY = re.compile(r"Interesse geweckt|Jetzt bewerben|Ihre Bewerbung|Ansprechpartner", re.I)
CONTACT = re.compile(r"@|(?:Tel\.|Telefon|Fon)\s*:?\s*[+\d(]|\+49")
TYPES = re.compile(r"Vollzeit|Teilzeit|Minijob|geringfügig\w*(?: Basis)?|Aushilfe", re.I)


def clean(text: str) -> str:
    return " ".join(text.split())


def job_id(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.hostname not in ("www.guettlerlogistik.de", "guettlerlogistik.de"):
        return None
    if not parts.path.startswith(PREFIX):
        return None
    # slugs contain slashes ("...-m/w/d"), so the whole rest of the path is the id
    return parts.path[len(PREFIX):].strip("/") or None


def parse_listing(content, ctx: ParseContext) -> ParseResult:
    if content.css_first(".frame") is None:
        raise ParseError("job list container is empty")
    jobs: dict[str, ParsedJob] = {}

    def add(link, department):
        url = urljoin(ctx.url, (link.attributes.get("href") or "").strip()).split("#")[0]
        ident = job_id(url)
        title = clean(link.text())
        if ident and title and ident not in jobs:
            jobs[ident] = ParsedJob(external_id=ident, url=url, title=title, department=department)

    # each column of the list has its category as heading
    for column in content.css(".contentcontainer-column"):
        heading = column.css_first("h2")
        department = clean(heading.text()) if heading else None
        for link in column.css("a[href]"):
            add(link, department or None)
    for link in content.css("a[href]"):
        add(link, None)

    return ParseResult(jobs=list(jobs.values()), next_urls=[(j.url, "detail") for j in jobs.values()])


def parse_detail(content, ctx: ParseContext) -> ParseResult:
    ident = job_id(ctx.url)
    heading = content.css_first("h1, h2, h3")
    title = clean(heading.text()) if heading else ""
    if not ident or not title:
        raise ParseError("not a job page")

    blocks: list[str] = []
    texts: list[str] = []
    title_seen = False
    for node in content.traverse():
        tag = node.tag
        if tag not in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol"):
            continue
        parent = node.parent
        while parent is not None and parent.tag not in ("li", "ul", "ol"):
            parent = parent.parent
        if parent is not None:
            continue  # already part of its list
        text = clean(node.text(separator=" "))
        if not text:
            continue
        if not title_seen and tag[0] == "h" and text == title:
            title_seen = True
            continue
        if APPLY.search(text):
            break  # the application and contact section ends the advert
        if CONTACT.search(text):
            continue
        texts.append(text)
        if tag in ("ul", "ol"):
            items = "".join(
                f"<li>{html.escape(t)}</li>"
                for li in node.css("li")
                if (t := clean(li.text(separator=" "))) and not CONTACT.search(t)
            )
            blocks.append(f"<{tag}>{items}</{tag}>")
        else:
            name = "p" if tag == "p" else "h3"
            blocks.append(f"<{name}>{html.escape(text)}</{name}>")

    employment = None
    for li in content.css("li"):
        match = re.match(r"Art der Stelle\s*:\s*(.+)", clean(li.text(separator=" ")))
        if match:
            employment = match.group(1)
            break
    if employment is None:
        found = TYPES.search(title + " " + " ".join(texts[:3]))
        employment = found.group(0) if found else None

    job = ParsedJob(
        external_id=ident,
        url=ctx.url,
        title=title,
        description_html="".join(blocks) or None,
        employment_type=employment,
    )
    return ParseResult(jobs=[job])


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", errors="replace"))
    content = tree.css_first("#page-content")
    if content is None:
        raise ParseError("#page-content missing")
    if ctx.page_type == "detail":
        return parse_detail(content, ctx)
    return parse_listing(content, ctx)
