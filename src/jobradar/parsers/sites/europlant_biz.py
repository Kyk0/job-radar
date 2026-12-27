"""Parser for the career pages of Europlant (europlant.biz)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
# paragraphs holding contact data or file links
CONTACT = re.compile(r"\(at\)|@|\bTel\b|Telefon|\bMail\b|data-mailto|mailto:|\.pdf", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator="").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def hours(value: str) -> str | None:
    found = re.findall(r"Vollzeit|Teilzeit|Minijob|Ausbildung(?=\s*$)", value)
    return ", ".join(dict.fromkeys(found)) or None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("main.l-main")
    title = text(main.css_first("h1")) if main else ""
    blocks = main.css("div.xtra-text, div.ce-bodytext") if main else []
    if not title or not blocks:
        raise ParseError("no job text")
    parts = []
    for block in blocks:
        for p in block.css("p"):
            if CONTACT.search(p.html or ""):
                p.decompose()
        parts.append(block.html or "")
    first = blocks[0].css_first("p")
    place = text(first.css_first("strong, em, i")) if first else ""
    if re.search(r"Vollzeit|Teilzeit|w/m/d", place):
        place = ""
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="".join(parts), location_raw=place or None,
        employment_type=hours(text(first)),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    main = tree.css_first("main.l-main")
    if main is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    department = None
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    for node in main.traverse():
        if node.tag == "h1":
            department = text(node) or None
        if node.tag != "h3":
            continue
        link = node.css_first("a[href]")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "").split("#")[0]
        parts = urlsplit(url)
        if (parts.netloc.removeprefix("www.") != host or not parts.path.startswith("/karriere/")
                or parts.path.lower().endswith(".pdf")):
            continue
        frame = node.parent
        while frame is not None and "frame" not in (frame.attributes.get("class") or "").split():
            frame = frame.parent
        meta = next((text(p) for p in (frame.css("p") if frame else []) if "|" in text(p)), "")
        place = re.search(r"Standorte?\b([^|]+)", meta)
        key = job_id(url)
        jobs.setdefault(key, ParsedJob(
            external_id=key, url=url, title=text(link), department=department,
            location_raw=place.group(1).strip() if place else None,
            employment_type=hours(meta),
        ))
    if not jobs and not re.search(r"(keine|derzeit nicht)[^.]{0,60}(Stellen|Vakanz)", text(main), re.I):
        raise ParseError("no job links and no 'no openings' notice")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
