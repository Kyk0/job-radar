"""Parser for the KPM Berlin career page (Shopify theme sections, no job markup)."""
import html
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def clean(value: str) -> str:
    return " ".join(value.split())


def job_id(url: str) -> str:
    m = re.search(r"/pages/([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def clean_title(value: str) -> str:
    # some titles start with a slogan such as "... WILLKOMMEN!"
    return clean(re.sub(r"^.*!\s*(?=\S)", "", clean(value)))


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    # job blocks are text+media sections with their own heading (PRODUKTION, ...)
    boxes = [
        box for box in tree.css("main .shopify-section--text-with-media .prose")
        if box.css_first("p.h4, p.h5, p.h6, h2, h3") is not None
    ]
    if not boxes:
        raise ParseError("no job list")
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    jobs: dict[str, ParsedJob] = {}
    for box in boxes:
        for a in box.css("p a[href], li a[href]"):
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            parts = urlsplit(url)
            if parts.netloc.removeprefix("www.") != host or not parts.path.startswith("/pages/"):
                continue
            title = clean_title(a.text())
            if title and "button" not in (a.attributes.get("class") or ""):
                jobs.setdefault(url, ParsedJob(job_id(url), url, title))
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])


# e-mail, phone or a named contact person
PRIVATE = re.compile(r"@|\+49|\b(?:Tel\.|Telefon:)|Ansprechpartner|\b(?:Frau|Herrn?) [A-ZÄÖÜ]")
META = re.compile(r"(BESCHÄFTIGUNGSART|ORT|ABTEILUNG|STARTZEITPUNKT)\s*:", re.I)
BLOCKS = {"p", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6"}


def description(tree: LexborHTMLParser, title: str) -> str | None:
    """All text of the page body: the editors build each advert from freely arranged sections."""
    for node in tree.css("main form, main nav, main script, main style, main button, main a.button"):
        node.decompose()
    for br in tree.css("main br"):
        br.replace_with("\n")
    main = tree.css_first("main")
    parts, paragraphs, lists = [], 0, 0
    for node in main.traverse():
        if node.tag not in BLOCKS:
            continue
        parent = node.parent
        while parent is not None and parent.tag not in ("ul", "ol", "li", "p"):
            parent = parent.parent
        if parent is not None:  # already part of an outer block
            continue
        if node.tag in ("ul", "ol"):
            items = [clean(li.text()) for li in node.css("li")]
            items = "".join(f"<li>{html.escape(t)}</li>" for t in items if t and not PRIVATE.search(t))
            if items:
                parts.append(f"<{node.tag}>{items}</{node.tag}>")
                lists += 1
            continue
        lines = [clean(line) for line in node.text().split("\n")]
        text = " ".join(x for x in lines if x and not META.match(x) and not PRIVATE.search(x))
        if not text or clean_title(text) == title:
            continue
        tag = "p" if node.tag == "p" else "h3"
        parts.append(f"<{tag}>{html.escape(text)}</{tag}>")
        paragraphs += len(text) > 80
    # a lone paragraph is only the company intro, e.g. when the advert is an image or file
    if not lists and paragraphs < 2:
        return None
    return "".join(parts)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    heading = tree.css_first("main p.h4, main h1, main p.h3")
    if heading is None:
        raise ParseError("no job title")
    fields = {}
    for p in tree.css("main .prose p"):
        for line in p.text(separator="\n").split("\n"):
            m = re.match(r"\s*(BESCHÄFTIGUNGSART|ORT|ABTEILUNG)\s*:\s*(.+)", line, re.I)
            if m:
                fields.setdefault(m.group(1).upper(), clean(m.group(2)))
    title = clean_title(heading.text())
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description(tree, title),
        location_raw=fields.get("ORT"),
        department=fields.get("ABTEILUNG"),
        employment_type=fields.get("BESCHÄFTIGUNGSART"),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
