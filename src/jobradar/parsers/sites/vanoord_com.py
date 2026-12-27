"""Parser for careers.vanoord.com (Van Oord, NL)."""
import re
from urllib.parse import urldefrag, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"\+\s?\d[\d ()\-]{7,}\d|\b0\d[\d \-]{7,}\d")


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/(?:vacancies|vacatures)/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    slug = m.group(1)
    number = re.search(r"-(\d+[a-z]{0,2})$", slug)  # the title part of a slug may be edited
    return number.group(1) if number else slug


def meta(node) -> dict:
    def get(cls):
        return text(node.css_first(f"li.{cls} .metadata-text")) or None if node else None
    return {"location_raw": get("custom-filter01"), "department": get("discipline"),
            "employment_type": get("custom-filter05")}


def parse_detail(tree, ctx) -> ParseResult:
    title = text(tree.css_first(".banner-vacancy h1"))
    if not title:
        raise ParseError("no job title")
    parts = []
    intro = tree.css_first(".vacancy-appetizer")
    if intro:
        parts.append(intro.html)
    # the accordions are repeated for mobile and desktop: take one group
    group = tree.css_first(".vacancy-accordion-group")
    if group:
        for item in group.css(".vacancy-accordion"):
            content = item.css_first(".accordion-content")
            if content and text(content):
                parts.append(f"<h2>{text(item.css_first('.accordion-title'))}</h2>{content.html}")
    if not parts and group is None:
        raise ParseError("no job text")
    description = PHONE.sub("", EMAIL.sub("", "".join(parts)))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        **meta(tree.css_first(".banner-bottom")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("ul.vacancy-list")
    count = text(tree.css_first(".vacancy-count"))
    total = re.search(r"(?:\bof\s+|\bvan\s+|^)(\d+)\b(?!\s*(?:to|tot)\b)", count)
    expected = int(total.group(1)) if total else None
    if box is None and not (tree.css_first(".vacancy-overview") and expected == 0):
        raise ParseError("no vacancy list")
    jobs = {}
    for a in box.css("a.vacancy-item[href]") if box else []:
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        title = text(a.css_first("h3"))
        if title:
            jobs[url] = ParsedJob(job_id(url), url, title, **meta(a))
    if box and box.css_first("a.vacancy-item") is None and expected != 0:
        raise ParseError("vacancy list without recognisable items")
    pages = []
    for a in tree.css(".pagination-block a[href]"):
        url = urldefrag(urljoin(ctx.url, a.attributes.get("href") or "")).url
        if url != ctx.url and (url, "page") not in pages:
            pages.append((url, "page"))
    return ParseResult(
        list(jobs.values()), complete=not pages, expected_count=expected,
        next_urls=[(u, "detail") for u in jobs] + pages,
    )
