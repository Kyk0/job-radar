"""Parser for the Makita Werkzeug (DE) career pages."""
import re
from urllib.parse import unquote, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# buttons in the content area that do not lead to a job
NOT_JOBS = re.compile(r"^(bewerbungsformular|initiativbewerbung|arbeitgeber|stellenangebote|kontakt|privacy-policy)")
REGION = re.compile(r"(?:Gro(?:ß|ss)raum|Region|Raum)\s+.+$")
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|Ansprechpartner|(?:Tel\.|Telefon)\s*:?\s*[+0(]", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str:
    # slugs may contain slashes ("m/w/d"), so the whole path after the language is the id
    m = re.match(r"/de/(.+?)/?$", unquote(urlsplit(url).path))
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def region(title: str) -> str | None:
    m = REGION.search(title)
    return m.group(0) if m else None


def parse_detail(main: LexborNode, tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    boxes = main.css(".component-paragraph")
    title = next((t for box in boxes for h in box.css("h1") if (t := text(h))), "")
    if not title:
        meta = tree.css_first("meta[property='og:title']")
        title = (meta.attributes.get("content") or "") if meta else ""
        title = re.sub(r"\s+-\s+Makita$", "", title).strip()
    if not title:
        raise ParseError("no job title")

    parts = []
    for box in boxes:
        for node in box.css("p, li"):
            if CONTACT.search(node.text()) or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
                node.decompose()
        if text(box):
            parts.append(box.inner_html.strip())
    description = "\n".join(parts) or None

    location = region(title)
    if location is None:
        m = re.search(r"Team\s+in\s+([A-ZÄÖÜ][\wäöüß-]+)", " ".join(text(b) for b in boxes))
        location = m.group(1) if m else None
    job = ParsedJob(job_id(ctx.url), ctx.url, title, location_raw=location, description_html=description)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    main = tree.css_first("#main-content")
    if main is None:
        raise ParseError("no main content")
    if ctx.page_type == "detail":
        return parse_detail(main, tree, ctx)

    if not any("Stellenangebote" in text(h) for h in main.css("h1")):
        raise ParseError("not the job list")
    host = urlsplit(ctx.url).netloc
    jobs: dict[str, ParsedJob] = {}
    group = ""
    # headings and buttons in document order: each heading names the group below it
    for node in main.css("h2, .component-button a[href]"):
        if node.tag == "h2":
            group = re.sub(r"^Makita\s+", "", text(node))
            continue
        href = (node.attributes.get("href") or "").strip()
        url = urljoin(ctx.url, href)
        parts = urlsplit(url)
        if href.startswith("#") or parts.netloc != host or not parts.path.startswith("/de/"):
            continue
        key, title = job_id(url), text(node)
        if NOT_JOBS.match(key) or not title:
            continue
        # field staff are grouped by team, office jobs by site
        area = region(title)
        jobs[key] = ParsedJob(key, url, title, location_raw=area or group or None,
                              department=group if area and group else None)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
